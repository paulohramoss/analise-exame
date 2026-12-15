"""
Contas institucionais: uma universidade contrata o acesso para os alunos e
professores dos campi dela.

- Membro ativo de instituição ativa e dentro da vigência entra pelo mesmo login
  do app (senha ou link por e-mail); o "pagamento" da sessão é o contrato
  (payment_id "inst:<id da instituição>").
- A franquia de laudos é somada: alunos ativos × franquia por aluno, por mês.
  Professores e coordenadores entram de graça e não somam franquia, mas os
  laudos deles contam no uso.
- Cada laudo concluído soma 1 no uso do mês, no campus do membro, com o custo
  de IA. Acabada a franquia, segue analisando (excedente cobrado) ou para,
  conforme o contrato (bloquear_excedente).

Sem dependência do Flask: as rotas passam e-mail e payment_id da sessão.
"""

import csv
import io
import logging
import os
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from core import db
from core.email_validation import validar_email_cadastro
from core.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

PAPEIS = ("aluno", "professor", "coordenador")
PAPEL_ROTULO = {"aluno": "Aluno", "professor": "Professor", "coordenador": "Coordenação"}
PLANO = "institucional"
PID_PREFIXO = "inst:"
MAX_MEMBROS_POR_ENVIO = 5000

try:
    from zoneinfo import ZoneInfo

    _TZ = ZoneInfo("America/Sao_Paulo")
except Exception:  # pragma: no cover - sem tzdata
    _TZ = timezone(timedelta(hours=-3))

# Vínculo da sessão e resumo do mês em cache: 2.000 alunos navegando não podem
# virar uma consulta ao banco por requisição. Removido ou contrato encerrado,
# o acesso cai em até este tempo.
_CACHE_TTL = float(os.environ.get("INSTITUICAO_CACHE_TTL_SECONDS", "60"))
_contexto_cache = TTLCache(maxsize=8192, ttl_seconds=_CACHE_TTL)
_resumo_cache = TTLCache(maxsize=256, ttl_seconds=_CACHE_TTL)
_SEM_VALOR = object()


def limpar_caches() -> None:
    _contexto_cache.clear()
    _resumo_cache.clear()


# ── Datas ─────────────────────────────────────────────────────────────────────

def hoje() -> date:
    return datetime.now(_TZ).date()


def mes_de(dia: date) -> date:
    return dia.replace(day=1)


def mes_corrente() -> date:
    return mes_de(hoje())


def ler_mes(texto: str | None) -> date | None:
    """'2026-12' → date(2026, 12, 1). None se vazio ou inválido."""
    try:
        ano, mes = str(texto or "").strip()[:7].split("-")
        return date(int(ano), int(mes), 1)
    except ValueError:
        return None


def meses_recentes(quantidade: int = 12, ate: date | None = None) -> list[date]:
    atual = mes_de(ate or hoje())
    meses = []
    for _ in range(quantidade):
        meses.append(atual)
        atual = mes_de(atual - timedelta(days=1))
    return meses


def ler_data(valor) -> date | None:
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


def em_vigencia(instituicao: dict, dia: date | None = None) -> bool:
    dia = dia or hoje()
    inicio, fim = ler_data(instituicao.get("vigencia_inicio")), ler_data(instituicao.get("vigencia_fim"))
    return bool(instituicao.get("ativa")) and fim is not None and (inicio is None or inicio <= dia) and dia <= fim


def validade_epoch(instituicao: dict) -> float:
    """Fim do último dia da vigência (meia-noite seguinte, horário de Brasília)."""
    fim = ler_data(instituicao.get("vigencia_fim")) or hoje()
    return datetime.combine(fim + timedelta(days=1), datetime.min.time(), tzinfo=_TZ).timestamp()


# ── Acesso ────────────────────────────────────────────────────────────────────

def payment_id(instituicao_id: str) -> str:
    return f"{PID_PREFIXO}{instituicao_id}"


def instituicao_do_payment_id(pid: str | None) -> str | None:
    pid = str(pid or "")
    return pid[len(PID_PREFIXO):] or None if pid.startswith(PID_PREFIXO) else None


def vinculo_ativo(email: str) -> dict | None:
    """Vínculo que dá acesso ao e-mail: membro ativo, instituição ativa e em vigência.

    Com mais de um, vale o de vigência mais longa. Retorna o membro com a
    instituição em "instituicao", ou None.
    """
    vinculos = db.buscar_vinculos_institucionais(email) or []
    validos = [
        {**membro, "instituicao": membro["instituicoes"]}
        for membro in vinculos
        if membro.get("ativo") and isinstance(membro.get("instituicoes"), dict) and em_vigencia(membro["instituicoes"])
    ]
    if not validos:
        return None
    return max(validos, key=lambda m: str(m["instituicao"].get("vigencia_fim") or ""))


def _contexto(instituicao: dict, membro: dict) -> dict:
    return {
        "instituicao_id": instituicao.get("id") or membro.get("instituicao_id"),
        "instituicao_nome": instituicao.get("nome") or "",
        "papel": membro.get("papel") or "aluno",
        "campus": membro.get("campus") or "",
        "bloquear_excedente": bool(instituicao.get("bloquear_excedente")),
    }


def contexto_da_sessao(pid: str | None, email: str) -> dict | None:
    """Vínculo de uma sessão institucional, conferido a cada requisição (com cache).

    None = o acesso acabou (membro removido, instituição desativada, vigência
    encerrada): a sessão deve ser derrubada. Se o banco falhar, não derruba
    ninguém: devolve um contexto mínimo e o uso conta sem campus.
    """
    instituicao_id = instituicao_do_payment_id(pid)
    if not instituicao_id or not email:
        return None
    chave = (instituicao_id, email)
    em_cache = _contexto_cache.get(chave, _SEM_VALOR)
    if em_cache is not _SEM_VALOR:
        return em_cache

    instituicao = db.buscar_instituicao(instituicao_id)
    membro = db.buscar_membro_institucional(instituicao_id, email) if instituicao is not None else None
    if instituicao is None or membro is None:
        logger.warning("Vínculo institucional não conferido (banco indisponível); acesso mantido.")
        return _contexto({"id": instituicao_id}, {})

    contexto = _contexto(instituicao, membro) if membro.get("ativo") and em_vigencia(instituicao) else None
    _contexto_cache.set(chave, contexto)
    return contexto


def esquecer_contexto(instituicao_id: str, email: str | None = None) -> None:
    """Descarta o vínculo em cache (este processo vê a remoção na hora)."""
    if email:
        _contexto_cache.pop((instituicao_id, email))
    else:
        _contexto_cache.clear()
    _resumo_cache.pop(instituicao_id)


# ── Franquia e uso ────────────────────────────────────────────────────────────

def resumo_mes(instituicao: dict, mes: date | None = None) -> dict:
    """Números do mês: membros, franquia somada, laudos por campus, excedente e valores."""
    mes = mes or mes_corrente()
    instituicao_id = instituicao["id"]
    membros = db.contar_membros_institucionais(instituicao_id) or []
    uso = db.buscar_uso_institucional(instituicao_id, mes.isoformat()) or []

    por_papel = Counter(m.get("papel") for m in membros)
    alunos = por_papel.get("aluno", 0)
    franquia_por_aluno = int(instituicao.get("franquia_por_aluno") or 0)
    franquia = alunos * franquia_por_aluno

    campi: dict[str, dict] = {}

    def _campus(nome: str) -> dict:
        return campi.setdefault(nome, {"campus": nome, "alunos": 0, "professores": 0, "laudos": 0, "custo_usd": 0.0})

    for membro in membros:
        linha = _campus(membro.get("campus") or "")
        if membro.get("papel") == "aluno":
            linha["alunos"] += 1
        else:
            linha["professores"] += 1
    for item in uso:
        linha = _campus(item.get("campus") or "")
        linha["laudos"] += int(item.get("laudos") or 0)
        linha["custo_usd"] += float(item.get("custo_usd") or 0)
    for linha in campi.values():
        linha["franquia"] = linha["alunos"] * franquia_por_aluno

    laudos = sum(linha["laudos"] for linha in campi.values())
    excedente = max(0, laudos - franquia)
    preco_aluno = float(instituicao.get("preco_aluno_mes") or 0)
    preco_excedente = float(instituicao.get("preco_excedente") or 0)
    return {
        "mes": mes,
        "alunos": alunos,
        "professores": por_papel.get("professor", 0),
        "coordenadores": por_papel.get("coordenador", 0),
        "franquia": franquia,
        "laudos": laudos,
        "excedente": excedente,
        "percentual": round(100 * laudos / franquia, 1) if franquia else (100.0 if laudos else 0.0),
        "custo_usd": round(sum(linha["custo_usd"] for linha in campi.values()), 4),
        "valor_alunos": round(alunos * preco_aluno, 2),
        "valor_excedente": round(excedente * preco_excedente, 2),
        "valor_total": round(alunos * preco_aluno + excedente * preco_excedente, 2),
        "campi": sorted(campi.values(), key=lambda linha: (linha["campus"] == "", linha["campus"].lower())),
    }


def franquia_esgotada(contexto: dict | None) -> bool:
    """True se o contrato bloqueia o excedente e a franquia do mês acabou."""
    if not contexto or not contexto.get("bloquear_excedente"):
        return False
    instituicao_id = contexto["instituicao_id"]
    resumo = _resumo_cache.get(instituicao_id)
    if resumo is None or resumo["mes"] != mes_corrente():
        instituicao = db.buscar_instituicao(instituicao_id)
        if not instituicao:
            return False  # sem como conferir: não bloqueia a aula por falha do banco
        resumo = resumo_mes(instituicao)
        _resumo_cache.set(instituicao_id, resumo)
    return resumo["laudos"] >= resumo["franquia"]


def registrar_uso(contexto: dict | None, custo_usd: float, laudos: int = 1) -> bool:
    """Soma o laudo (e o custo de IA) ao mês corrente, no campus do membro."""
    if not contexto or not contexto.get("instituicao_id"):
        return False
    instituicao_id = contexto["instituicao_id"]
    ok = db.registrar_uso_institucional(
        instituicao_id, mes_corrente().isoformat(), contexto.get("campus") or "", laudos, max(0.0, custo_usd or 0.0)
    )
    if ok and laudos:
        resumo = _resumo_cache.get(instituicao_id)
        if resumo is not None and resumo["mes"] == mes_corrente():
            resumo["laudos"] += laudos  # o bloqueio vê o laudo sem esperar o cache vencer
    return ok


# ── Lista de membros (CSV) ────────────────────────────────────────────────────

def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)).lower().strip()


_PAPEL_SINONIMOS = {
    "aluno": "aluno", "aluna": "aluno", "estudante": "aluno", "academico": "aluno", "academica": "aluno",
    "discente": "aluno",
    "professor": "professor", "professora": "professor", "docente": "professor", "preceptor": "professor",
    "preceptora": "professor", "supervisor": "professor", "supervisora": "professor",
    "coordenador": "coordenador", "coordenadora": "coordenador", "coordenacao": "coordenador",
}
_COLUNAS = {
    "email": "email", "e-mail": "email", "e_mail": "email", "mail": "email",
    "nome": "nome", "nome completo": "nome", "aluno": "nome",
    "papel": "papel", "perfil": "papel", "funcao": "papel", "tipo": "papel",
    "campus": "campus", "unidade": "campus", "cidade": "campus", "polo": "campus",
}


def normalizar_papel(texto: str | None, padrao: str = "aluno") -> str | None:
    """Papel a partir do que a planilha traz ("Professora", "docente"…). None se não reconhecer."""
    valor = _sem_acento(str(texto or ""))
    if not valor:
        return padrao
    return _PAPEL_SINONIMOS.get(valor)


def ler_lista_membros(texto: str, papel_padrao: str = "aluno", campus_padrao: str = "") -> tuple[list[dict], list[str]]:
    """Lê a lista colada ou o CSV exportado do sistema acadêmico.

    Aceita ; , ou tab; cabeçalho opcional (email, nome, papel, campus, em qualquer
    ordem). Sem cabeçalho, as colunas são e-mail, nome, papel, campus. Linha com
    papel ou campus vazio usa o padrão do formulário. E-mail repetido: vale a
    última linha. Retorna (membros, erros por linha).
    """
    papel_padrao = papel_padrao if papel_padrao in PAPEIS else "aluno"
    campus_padrao = " ".join(str(campus_padrao or "").split())[:80]
    texto = (texto or "").lstrip("﻿")
    linhas = [linha for linha in texto.splitlines() if linha.strip()]
    if not linhas:
        return [], ["A lista está vazia."]

    # Separador pela primeira linha que tem algum (a 1ª pode ser só um e-mail).
    amostra = next((linha for linha in linhas[:50] if any(d in linha for d in ";,\t")), "")
    delimitador = max((";", ",", "\t"), key=amostra.count) if amostra else ";"
    registros = list(csv.reader(io.StringIO("\n".join(linhas)), delimiter=delimitador))

    cabecalho = [_COLUNAS.get(_sem_acento(c)) for c in registros[0]]
    if "email" in cabecalho:
        colunas, registros, deslocamento = cabecalho, registros[1:], 2
    else:
        colunas, deslocamento = ["email", "nome", "papel", "campus"], 1

    membros: dict[str, dict] = {}
    erros: list[str] = []
    for indice, registro in enumerate(registros):
        numero = indice + deslocamento
        campos = {coluna: (registro[i].strip() if i < len(registro) else "") for i, coluna in enumerate(colunas) if coluna}
        bruto = campos.get("email", "")
        if not bruto:
            erros.append(f"Linha {numero}: sem e-mail.")
            continue
        email, erro = validar_email_cadastro(bruto, verificar_dns=False)
        if erro:
            erros.append(f"Linha {numero}: e-mail inválido ({bruto[:80]}).")
            continue
        papel = normalizar_papel(campos.get("papel"), papel_padrao)
        if papel is None:
            erros.append(f"Linha {numero}: papel não reconhecido ({campos.get('papel', '')[:40]}). Use aluno, professor ou coordenador.")
            continue
        membros[email] = {
            "email": email,
            "nome": " ".join(campos.get("nome", "").split())[:120],
            "papel": papel,
            "campus": " ".join(campos.get("campus", "").split())[:80] or campus_padrao,
        }
        if len(membros) > MAX_MEMBROS_POR_ENVIO:
            return [], [f"No máximo {MAX_MEMBROS_POR_ENVIO} pessoas por envio. Divida a lista."]
    return list(membros.values()), erros
