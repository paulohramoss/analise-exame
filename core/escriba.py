"""
Escriba da sessão: o ditado da sessão vira a evolução do prontuário.

O fisioterapeuta dita o que aconteceu na sessão (pelo ditado do navegador, sem
custo de IA para ouvir) e pede para organizar. A IA devolve a evolução no
formato SOAP — Subjetivo, Objetivo, Avaliação, Plano — e preenche a dor (EVA)
e o escore funcional só quando foram ditos com número. O profissional confere,
corrige e salva pelo formulário de sempre: nada é gravado sem ele.

Privacidade: o texto chega aqui sem nome, CPF ou telefone (privacy.redact_identifiers
e o nome do paciente, que a rota conhece, são removidos antes).
"""

import json
import re

NOTA_MAX_CHARS = 3000  # mesmo limite do campo "nota" da evolução (web/prontuario.py)
DITADO_MAX_CHARS = 8000

_CAMPOS = (("subjetivo", "S"), ("objetivo", "O"), ("avaliacao", "A"), ("plano", "P"))


def build_prompt(ditado: str, contexto: dict | None = None) -> str:
    contexto = contexto or {}
    perfil = ", ".join(p for p in [
        f"{contexto['idade']} anos" if contexto.get("idade") else "",
        contexto.get("sexo") or "",
    ] if p) or "não informado"
    tratamentos = "; ".join(contexto.get("tratamentos") or []) or "nenhum registrado"
    return f"""Você organiza a evolução de uma sessão de fisioterapia (ou de consulta) a partir do que o
profissional ditou. Escreva como ele escreveria no prontuário: frases curtas, termos técnicos corretos,
sem floreio. Use só o que foi ditado: não invente teste, medida, número nem conduta.

PACIENTE: {perfil}
TRATAMENTOS EM ANDAMENTO: {tratamentos}

DITADO DA SESSÃO:
{ditado[:DITADO_MAX_CHARS]}

Responda APENAS com este JSON:
{{
  "subjetivo": "o que o paciente relatou (queixa, dor, sono, adesão aos exercícios, objetivo)",
  "objetivo": "o que foi medido e observado (testes, amplitude, força, escalas, marcha, condutas feitas na sessão)",
  "avaliacao": "a leitura clínica do profissional sobre a evolução (melhora, piora, estável e por quê)",
  "plano": "o que fica para a próxima sessão e para casa (progressão, exercícios, encaminhamento)",
  "dor_eva": número de 0 a 10 ou null,
  "funcao": número de 0 a 100 ou null,
  "faltou": ["o que valeria registrar e não foi dito, em até 3 itens curtos"]
}}

Regras:
- Campo sem informação no ditado: "" (string vazia). Não preencha com suposições.
- "dor_eva": só se uma nota de dor de 0 a 10 foi dita (ex.: "dor 4", "EVA 6"). Senão, null.
- "funcao": só se um escore funcional de 0 a 100 foi dito (ex.: "KOOS 72", "Lysholm 85"). Senão, null.
- Mantenha lados, graus, números e nomes de testes exatamente como foram ditos.
- Português do Brasil."""


def _texto(valor, limite: int = 1200) -> str:
    if not isinstance(valor, str):
        return ""
    return re.sub(r"\s+", " ", valor).strip()[:limite]


def _inteiro(valor, minimo: int, maximo: int) -> int | None:
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        numero = float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if numero != int(numero) or not minimo <= numero <= maximo:
        return None
    return int(numero)


def parse(resposta: str) -> dict | None:
    """JSON da IA → campos limpos, ou None se não houver evolução aproveitável."""
    texto = (resposta or "").strip()
    texto = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", texto)
    inicio, fim = texto.find("{"), texto.rfind("}")
    if inicio < 0 or fim <= inicio:
        return None
    try:
        dados = json.loads(texto[inicio:fim + 1])
    except ValueError:
        return None
    if not isinstance(dados, dict):
        return None
    campos = {nome: _texto(dados.get(nome)) for nome, _ in _CAMPOS}
    if not any(campos.values()):
        return None
    faltou = [_texto(item, 140) for item in (dados.get("faltou") or []) if isinstance(item, str) and item.strip()]
    return {
        **campos,
        "dor_eva": _inteiro(dados.get("dor_eva"), 0, 10),
        "funcao": _inteiro(dados.get("funcao"), 0, 100),
        "faltou": faltou[:3],
    }


def montar_nota(campos: dict) -> str:
    """S/O/A/P em linhas, dentro do limite do campo de nota da evolução."""
    linhas = [f"{letra}: {campos[nome]}" for nome, letra in _CAMPOS if campos.get(nome)]
    nota = "\n".join(linhas)
    if len(nota) > NOTA_MAX_CHARS:
        nota = nota[:NOTA_MAX_CHARS - 1].rstrip() + "…"
    return nota


def sem_nome(texto: str, nome: str | None) -> str:
    """Tira o nome do paciente (e cada parte dele com 3+ letras) do ditado.

    Uma passada só: trocar parte por parte fazia a troca seguinte achar a palavra
    dentro de "[paciente]" ("[[paciente]]"). Partes vizinhas ("Maria da Silva")
    viram uma marcação só.
    """
    partes = sorted({p for p in re.split(r"\s+", (nome or "").strip()) if len(p) >= 3}, key=len, reverse=True)
    if not partes:
        return texto
    padrao = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in partes) + r")\b", re.IGNORECASE)
    texto = padrao.sub("[paciente]", texto)
    return re.sub(r"\[paciente\](?:\s+(?:(?:d[aeo]s?|e)\s+)?\[paciente\])+", "[paciente]", texto, flags=re.IGNORECASE)
