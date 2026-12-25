"""
Integração com Supabase — Three Health Platform.

Todas as operações são fire-and-forget: erros são logados mas nunca propagados
para não bloquear o fluxo principal da aplicação.

As consultas assumem o schema de supabase_migrations/schema.sql completo (sem
"tentar de novo sem as colunas novas"): rode as migrations antes do deploy.
"""

import hashlib
import importlib
import logging
import os
import time
from datetime import datetime, timezone
from functools import lru_cache

from core import patient_crypto
from core.asaas import CONFIRMED_STATUSES
from core.ttl_cache import TTLCache
from collections import Counter

logger = logging.getLogger(__name__)

# Cache em memória do melhor caso validado por tipo de exame, usado como
# exemplo de calibração no prompt de análise. TTL curto para não bater no
# Supabase a cada análise, mas ainda refletir novas validações em minutos.
_VALIDATED_CASE_CACHE_TTL_SECONDS = 900
_validated_case_cache = TTLCache(maxsize=64, ttl_seconds=_VALIDATED_CASE_CACHE_TTL_SECONDS)
_NO_CASE = object()


@lru_cache(maxsize=1)
def _get_client():
    """Retorna cliente Supabase (singleton). None se não configurado."""
    from core.env import configured

    url = configured(os.environ.get("SUPABASE_URL", ""))
    key = configured(os.environ.get("SUPABASE_SERVICE_KEY", ""))
    if not url or not key:
        logger.warning("SUPABASE_URL ou SUPABASE_SERVICE_KEY não configurados — persistência desativada.")
        return None
    try:
        supabase_module = importlib.import_module("supabase")
        create_client = getattr(supabase_module, "create_client")
        client = create_client(url, key)
        logger.info("Conectado ao Supabase.")
        return client
    except Exception:
        logger.exception("Falha ao criar cliente Supabase")
        return None


def is_configured() -> bool:
    """True se há cliente Supabase (persistência ativa)."""
    return _get_client() is not None


def health_check() -> bool:
    """True se o Supabase está configurado e responde a uma query mínima agora."""
    client = _get_client()
    if not client:
        return False
    try:
        client.table("clientes").select("id").limit(1).execute()
        return True
    except Exception:
        logger.warning("Health check do Supabase falhou.", exc_info=True)
        return False


# ─────────────────────────────────────────────────────────────────────────────
# CLIENTES
# ─────────────────────────────────────────────────────────────────────────────

def upsert_cliente(nome: str, email: str, cpf_cnpj: str = "", asaas_customer_id: str = "") -> str | None:
    """Cria ou atualiza cliente pelo e-mail. Retorna UUID ou None."""
    db = _get_client()
    if not db:
        return None
    try:
        data: dict = {"nome": nome, "email": email}
        if cpf_cnpj:
            data["cpf_cnpj"] = cpf_cnpj
        if asaas_customer_id:
            data["asaas_customer_id"] = asaas_customer_id
        res = db.table("clientes").upsert(data, on_conflict="email").execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em upsert_cliente")
        return None


def buscar_cliente_id_por_email(email: str) -> str | None:
    """Retorna UUID do cliente pelo e-mail, ou None se não encontrado."""
    db = _get_client()
    if not db or not email:
        return None
    try:
        res = db.table("clientes").select("id").eq("email", email).limit(1).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em buscar_cliente_id_por_email")
        return None


def listar_clientes(limite: int = 1000) -> list[dict]:
    """Lista clientes (id, nome, email, created_at) para auditoria. [] em erro."""
    db = _get_client()
    if not db:
        return []
    try:
        res = (
            db.table("clientes")
            .select("id,nome,email,created_at")
            .order("created_at", desc=False)
            .limit(limite)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_clientes")
        return []


def buscar_sessao_cliente(email: str) -> dict | None:
    """Retorna {"id", "sessao_versao"} do cliente, ou None se não encontrado/sem banco.

    sessao_versao é gravada no cookie premium; incrementá-la (troca de senha,
    estorno) invalida todos os cookies já emitidos para o cliente.
    """
    db = _get_client()
    if not db or not email:
        return None
    try:
        res = db.table("clientes").select("id, sessao_versao").eq("email", email).limit(1).execute()
    except Exception:
        # Banco sem a migration 2026-10-13-sessao-versao.sql: ainda resolve o id.
        logger.warning("Coluna clientes.sessao_versao indisponível; revogação de sessão desativada.", exc_info=True)
        cliente_id = buscar_cliente_id_por_email(email)
        return {"id": cliente_id, "sessao_versao": 0} if cliente_id else None
    if not res.data:
        return None
    row = res.data[0]
    return {"id": row["id"], "sessao_versao": int(row.get("sessao_versao") or 0)}


def revogar_sessoes_cliente(email: str) -> bool:
    """Invalida todos os cookies premium do cliente (incrementa sessao_versao)."""
    db = _get_client()
    if not db or not email:
        return False
    try:
        sessao = buscar_sessao_cliente(email)
        if not sessao:
            return False
        db.table("clientes").update({"sessao_versao": sessao["sessao_versao"] + 1}).eq("email", email).execute()
        return True
    except Exception:
        logger.exception("Erro em revogar_sessoes_cliente")
        return False


def salvar_senha_cliente(email: str, senha_hash: str) -> bool:
    """Salva o hash bcrypt da senha de acesso do cliente. Retorna True se bem-sucedido."""
    db = _get_client()
    if not db or not email:
        return False
    try:
        db.table("clientes").update({"senha_hash": senha_hash}).eq("email", email).execute()
        return True
    except Exception:
        logger.exception("Erro em salvar_senha_cliente")
        return False


def buscar_senha_hash_cliente(email: str) -> str | None:
    """Retorna o hash bcrypt da senha do cliente, ou None se não definida."""
    db = _get_client()
    if not db or not email:
        return None
    try:
        res = (
            db.table("clientes")
            .select("senha_hash")
            .eq("email", email)
            .limit(1)
            .execute()
        )
        if res.data:
            return res.data[0].get("senha_hash")
        return None
    except Exception:
        logger.exception("Erro em buscar_senha_hash_cliente")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# PAGAMENTOS
# ─────────────────────────────────────────────────────────────────────────────

def salvar_pagamento(
    asaas_payment_id: str,
    valor: float,
    descricao: str = "",
    invoice_url: str = "",
    external_reference: str = "",
    cliente_id: str | None = None,
    payload: dict | None = None,
    plano: str | None = None,
    forma_pagamento: str | None = None,
) -> str | None:
    """Insere ou atualiza pagamento pelo ID Asaas. Retorna UUID ou None."""
    db = _get_client()
    if not db:
        return None
    try:
        data: dict = {
            "asaas_payment_id": asaas_payment_id,
            "valor": valor,
            "descricao": descricao or None,
            "invoice_url": invoice_url or None,
            "external_reference": external_reference or None,
            "cliente_id": cliente_id,
            "payload_asaas": payload,
            "plano": plano or None,
            "forma_pagamento": forma_pagamento or None,
        }
        res = db.table("pagamentos").upsert(data, on_conflict="asaas_payment_id").execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_pagamento")
        return None


def buscar_pagamento_confirmado_por_email(
    email: str,
    planos: tuple[str, ...] = ("mensal", "semestral", "anual"),
) -> tuple[str, str, str | None] | None:
    """Retorna (asaas_payment_id, external_reference, inicio_iso) do pagamento confirmado
    mais recente do e-mail, ou None.
    Suporta external_reference no formato 'email' (legado) ou 'email|plano' (atual).
    `inicio_iso` é a data a partir da qual o plano conta (ver _inicio_do_plano).

    Compara por igualdade exata contra as referências possíveis. Um `ilike`
    com prefixo deixava `%` e `_` digitados pelo usuário agirem como curinga
    (ex.: `%@%` casava com qualquer pagamento confirmado).
    """
    db = _get_client()
    if not db or not email:
        return None
    referencias = [email] + [f"{email}|{plano}" for plano in planos]
    try:
        res = (
            db.table("pagamentos")
            .select("asaas_payment_id, external_reference, created_at, payload_asaas")
            .in_("external_reference", referencias)
            .in_("status", sorted(CONFIRMED_STATUSES))
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        if res.data:
            row = res.data[0]
            return row["asaas_payment_id"], row.get("external_reference", ""), _inicio_do_plano(row)
        return None
    except Exception:
        logger.exception("Erro em buscar_pagamento_confirmado_por_email")
        return None


def _inicio_do_plano(row: dict) -> str | None:
    """Data de confirmação do pagamento (Asaas), com fallback para a criação da cobrança.

    payload_asaas é o objeto da cobrança (gravado no checkout) ou o corpo do
    webhook ({"event", "payment": {...}}), conforme o que chegou por último.
    """
    payload = row.get("payload_asaas") or {}
    if isinstance(payload, dict):
        payment = payload.get("payment") if isinstance(payload.get("payment"), dict) else payload
        for campo in ("confirmedDate", "clientPaymentDate", "paymentDate"):
            if payment.get(campo):
                return str(payment[campo])
    return row.get("created_at")


def buscar_validade_premium(email: str) -> tuple[bool, str | None] | None:
    """(premium, premium_expira_iso) do cliente — a validade oficial do plano.

    clientes.premium_expira é mantida pelo trigger trg_premium_ao_confirmar
    (supabase_migrations/2026-11-17-premium-fonte-unica.sql): soma a duração do
    plano a cada pagamento confirmado e desconta no reembolso/chargeback.

    None = não foi possível consultar (sem banco, erro, cliente inexistente);
    quem chama decide o fallback.
    """
    db = _get_client()
    if not db or not email:
        return None
    try:
        res = db.table("clientes").select("premium, premium_expira").eq("email", email).limit(1).execute()
    except Exception:
        logger.exception("Erro em buscar_validade_premium")
        return None
    if not res.data:
        return None
    row = res.data[0]
    return bool(row.get("premium")), row.get("premium_expira")


def buscar_pagamento_id(asaas_payment_id: str) -> str | None:
    """Retorna UUID interno do pagamento pelo ID do Asaas, ou None."""
    db = _get_client()
    if not db or not asaas_payment_id:
        return None
    try:
        res = db.table("pagamentos").select("id").eq("asaas_payment_id", asaas_payment_id).limit(1).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em buscar_pagamento_id")
        return None


def atualizar_status_pagamento(asaas_payment_id: str, status: str, payload: dict | None = None) -> None:
    """Atualiza o status de um pagamento pelo ID do Asaas."""
    db = _get_client()
    if not db:
        return
    try:
        data: dict = {"status": status}
        if payload:
            data["payload_asaas"] = payload
        db.table("pagamentos").update(data).eq("asaas_payment_id", asaas_payment_id).execute()
    except Exception:
        logger.exception("Erro em atualizar_status_pagamento")


# ─────────────────────────────────────────────────────────────────────────────
# SESSÕES DE ACESSO
# ─────────────────────────────────────────────────────────────────────────────

def salvar_sessao(
    cliente_id: str | None,
    pagamento_id: str | None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> str | None:
    """Registra sessão premium emitida (cookie). Retorna UUID ou None."""
    db = _get_client()
    if not db:
        return None
    try:
        res = db.table("sessoes_acesso").insert({
            "cliente_id": cliente_id,
            "pagamento_id": pagamento_id,
            "ip_address": ip_address,
            "user_agent": user_agent,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_sessao")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# ANÁLISES
# ─────────────────────────────────────────────────────────────────────────────

def salvar_analise(
    tipo_exame: str,
    analise_completa: str,
    modelo_ia: str,
    referencias_usadas: int,
    num_imagens: int,
    modo: str,
    descricao_usuario: str = "",
    modalidade: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    tempo_ms: int | None = None,
    cliente_id: str | None = None,
    sessao_id: str | None = None,
    responsavel: dict | None = None,
    paciente_id: str | None = None,
    marcacoes: list[dict] | None = None,
    dados_estruturados: dict | None = None,
    idioma: str | None = None,
) -> str | None:
    """Persiste resultado de análise da IA. Retorna UUID da análise ou None.

    paciente_id já deve ter sido conferido como do mesmo cliente_id (rota).
    idioma: "en" para laudo traduzido; português é o padrão da coluna e não é enviado.
    """
    db = _get_client()
    if not db:
        return None
    try:
        data = {
            "tipo_exame": tipo_exame,
            "analise_completa": analise_completa,
            "modelo_ia": modelo_ia,
            "referencias_usadas": referencias_usadas,
            "num_imagens": num_imagens,
            "modo": modo,
            "descricao_usuario": descricao_usuario or None,
            "modalidade": modalidade,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "tempo_processamento_ms": tempo_ms,
            "cliente_id": cliente_id,
            "sessao_id": sessao_id,
        }
        if paciente_id:
            data["paciente_id"] = paciente_id
        if marcacoes:
            data["marcacoes"] = marcacoes
        if dados_estruturados:
            data["dados_estruturados"] = dados_estruturados
        if idioma == "en":
            data["idioma"] = "en"
        if responsavel:
            data.update({
                "responsavel_nome": responsavel.get("name") or None,
                "responsavel_perfil": responsavel.get("role") or None,
                "responsavel_registro": responsavel.get("register") or None,
                "responsavel_instituicao": responsavel.get("organization") or None,
            })
        try:
            res = db.table("analises").insert(data).execute()
        except Exception as exc:
            # Migration 2026-11-25-idioma-laudo.sql ainda não aplicada: o laudo
            # em inglês é gravado sem o campo, em vez de se perder.
            if "idioma" not in data or "idioma" not in str(exc):
                raise
            logger.warning("Coluna analises.idioma ausente; laudo gravado sem o idioma.")
            data.pop("idioma")
            res = db.table("analises").insert(data).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_analise")
        return None


def listar_analises(
    cliente_id: str | None = None,
    limit: int = 50,
    include_all: bool = False,
) -> list[dict]:
    """Lista análises salvas para o cliente atual. Admin pode listar todas."""
    db = _get_client()
    if not db:
        return []
    if not include_all and not cliente_id:
        return []

    columns = (
        "id, created_at, tipo_exame, modelo_ia, referencias_usadas, num_imagens, "
        "modo, descricao_usuario, modalidade, tempo_processamento_ms, paciente_id, "
        "responsavel_nome, responsavel_perfil, responsavel_registro, responsavel_instituicao"
    )
    try:
        query = db.table("analises").select(columns)
        # Admin (include_all) também tem cliente_id próprio, mas vê os laudos de todos.
        if cliente_id and not include_all:
            query = query.eq("cliente_id", cliente_id)
        res = query.order("created_at", desc=True).limit(limit).execute()
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_analises")
        return []


def buscar_analise(
    analise_id: str,
    cliente_id: str | None = None,
    include_all: bool = False,
) -> dict | None:
    """Busca uma análise, respeitando o vínculo com o cliente quando não for admin."""
    db = _get_client()
    if not db or not analise_id:
        return None
    if not include_all and not cliente_id:
        return None

    columns = (
        "id, created_at, tipo_exame, analise_completa, modelo_ia, referencias_usadas, "
        "num_imagens, modo, descricao_usuario, modalidade, tempo_processamento_ms, cliente_id, paciente_id, marcacoes, "
        "responsavel_nome, responsavel_perfil, responsavel_registro, responsavel_instituicao"
    )
    try:
        query = db.table("analises").select(columns).eq("id", analise_id)
        if cliente_id and not include_all:
            query = query.eq("cliente_id", cliente_id)
        res = query.limit(1).execute()
        return res.data[0] if res.data else None
    except Exception:
        logger.exception("Erro em buscar_analise")
        return None


def buscar_idioma_analise(analise_id: str) -> str:
    """Idioma do laudo ('pt-BR' ou 'en'). Consulta à parte: sem a migration
    2026-11-25-idioma-laudo.sql (ou em qualquer erro) o laudo abre em português.
    O acesso ao laudo já deve ter sido conferido pela rota."""
    db = _get_client()
    if not db or not analise_id:
        return "pt-BR"
    try:
        res = db.table("analises").select("idioma").eq("id", analise_id).limit(1).execute()
        valor = (res.data[0] or {}).get("idioma") if res.data else None
    except Exception:
        logger.debug("Idioma do laudo indisponível (migration pendente?)", exc_info=True)
        return "pt-BR"
    return "en" if valor == "en" else "pt-BR"


def buscar_laudos_por_texto(cliente_id: str | None, termo: str, limit: int = 30) -> list[dict]:
    """Laudos do profissional cujo texto contém o termo (achado, exame, região)."""
    db = _get_client()
    termo = (termo or "").strip()
    if not db or not cliente_id or len(termo) < 3:
        return []
    padrao = "%" + termo.replace("%", "").replace("_", " ") + "%"
    try:
        res = (
            db.table("analises").select("id, created_at, tipo_exame, paciente_id, analise_completa")
            .eq("cliente_id", cliente_id).ilike("analise_completa", padrao)
            .order("created_at", desc=True).limit(limit).execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em buscar_laudos_por_texto")
        return []


# ── Relatório para o paciente e marca da clínica ──────────────────────────────
# Consultas próprias (e não colunas a mais em buscar_analise): se a migration
# 2026-10-27-relatorio-paciente.sql ainda não rodou, só o relatório fica
# indisponível — o laudo e o histórico continuam abrindo.

def buscar_relatorio_paciente(analise_id: str, cliente_id: str) -> str | None:
    """Texto do relatório já gerado para o laudo do cliente, ou None."""
    db = _get_client()
    if not db or not analise_id or not cliente_id:
        return None
    try:
        res = (
            db.table("analises").select("relatorio_paciente")
            .eq("id", analise_id).eq("cliente_id", cliente_id).limit(1).execute()
        )
        return (res.data[0].get("relatorio_paciente") or None) if res.data else None
    except Exception:
        logger.exception("Erro em buscar_relatorio_paciente")
        return None


def salvar_relatorio_paciente(analise_id: str, cliente_id: str, texto: str) -> bool:
    db = _get_client()
    if not db or not analise_id or not cliente_id:
        return False
    try:
        res = (
            db.table("analises")
            .update({"relatorio_paciente": texto, "relatorio_paciente_em": datetime.now(timezone.utc).isoformat()})
            .eq("id", analise_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em salvar_relatorio_paciente")
        return False


# ── Edição do laudo pelo profissional (core/laudo_edicao) ─────────────────────
# Consultas próprias, como o relatório: sem a migration 2026-11-23, o laudo
# continua abrindo e só a edição fica indisponível.

def buscar_edicao_laudo(analise_id: str, cliente_id: str | None, include_all: bool = False) -> dict | None:
    """{analise_ia, editado_em, edicao_resumo} do laudo, ou None (sem edição / sem coluna)."""
    db = _get_client()
    if not db or not analise_id or (not cliente_id and not include_all):
        return None
    try:
        query = db.table("analises").select("analise_ia, editado_em, edicao_resumo").eq("id", analise_id)
        if cliente_id and not include_all:
            query = query.eq("cliente_id", cliente_id)
        res = query.limit(1).execute()
        row = res.data[0] if res.data else None
        return row if row and row.get("editado_em") else None
    except Exception:
        logger.exception("Erro em buscar_edicao_laudo")
        return None


def salvar_edicao_laudo(analise_id: str, cliente_id: str, texto: str, texto_ia: str, resumo: dict) -> bool:
    """Grava a versão do profissional; a da IA só é escrita se ainda não existe."""
    db = _get_client()
    if not db or not analise_id or not cliente_id:
        return False
    try:
        atual = (
            db.table("analises").select("analise_ia")
            .eq("id", analise_id).eq("cliente_id", cliente_id).limit(1).execute()
        )
        if not atual.data:
            return False
        update = {
            "analise_completa": texto,
            "editado_em": datetime.now(timezone.utc).isoformat(),
            "edicao_resumo": resumo,
        }
        if not atual.data[0].get("analise_ia"):
            update["analise_ia"] = texto_ia
        res = db.table("analises").update(update).eq("id", analise_id).eq("cliente_id", cliente_id).execute()
        return bool(res.data)
    except Exception:
        logger.exception("Erro em salvar_edicao_laudo")
        return False


def listar_resumos_edicao(cliente_id: str | None, include_all: bool = False, limit: int = 500) -> list[dict]:
    """Resumos das edições (sem texto clínico) para as métricas do painel."""
    db = _get_client()
    if not db or (not cliente_id and not include_all):
        return []
    try:
        query = db.table("analises").select("edicao_resumo").not_.is_("editado_em", "null")
        if cliente_id and not include_all:
            query = query.eq("cliente_id", cliente_id)
        res = query.order("editado_em", desc=True).limit(limit).execute()
        return [row.get("edicao_resumo") for row in res.data or [] if row.get("edicao_resumo")]
    except Exception:
        logger.exception("Erro em listar_resumos_edicao")
        return []


def buscar_marca_clinica(cliente_id: str) -> dict:
    """Nome, contato e logo da clínica do cliente ({} se não houver ou se falhar)."""
    db = _get_client()
    if not db or not cliente_id:
        return {}
    try:
        res = (
            db.table("clientes").select("clinica_nome, clinica_contato, clinica_logo")
            .eq("id", cliente_id).limit(1).execute()
        )
        return {k: v for k, v in (res.data[0] if res.data else {}).items() if v}
    except Exception:
        logger.exception("Erro em buscar_marca_clinica")
        return {}


def salvar_marca_clinica(cliente_id: str, campos: dict) -> bool:
    """Atualiza só os campos informados (clinica_nome, clinica_contato, clinica_logo)."""
    db = _get_client()
    permitidos = {"clinica_nome", "clinica_contato", "clinica_logo"}
    campos = {k: v for k, v in campos.items() if k in permitidos}
    if not db or not cliente_id or not campos:
        return False
    try:
        res = db.table("clientes").update(campos).eq("id", cliente_id).execute()
        return bool(res.data)
    except Exception:
        logger.exception("Erro em salvar_marca_clinica")
        return False


_PERFIL_PROFISSIONAL_CAMPOS = (
    "profissional_nome", "profissional_perfil", "profissional_registro", "profissional_instituicao",
    "termo_aceito_em", "termo_versao",
)


def buscar_perfil_profissional(cliente_id: str) -> dict | None:
    """Perfil profissional e aceite do termo do cliente.

    None quando o banco não responde (ou falta a migration
    2026-11-14-perfil-profissional-termo-erros-ia.sql): quem chama trata como
    "termo não aceito" e pede o aceite de novo, sem travar a análise.
    """
    db = _get_client()
    if not db or not cliente_id:
        return None
    try:
        res = (
            db.table("clientes").select(", ".join(_PERFIL_PROFISSIONAL_CAMPOS))
            .eq("id", cliente_id).limit(1).execute()
        )
        return {k: v for k, v in (res.data[0] if res.data else {}).items() if v}
    except Exception:
        logger.exception("Erro em buscar_perfil_profissional")
        return None


def salvar_perfil_profissional(cliente_id: str, campos: dict) -> bool:
    """Atualiza só os campos do perfil profissional informados."""
    db = _get_client()
    campos = {k: v for k, v in campos.items() if k in _PERFIL_PROFISSIONAL_CAMPOS}
    if not db or not cliente_id or not campos:
        return False
    try:
        res = db.table("clientes").update(campos).eq("id", cliente_id).execute()
        return bool(res.data)
    except Exception:
        logger.exception("Erro em salvar_perfil_profissional")
        return False


def registrar_aceite_termo(cliente_id: str, versao: str) -> bool:
    """Grava a data e a versão do termo de responsabilidade aceito."""
    return salvar_perfil_profissional(cliente_id, {
        "termo_aceito_em": datetime.now(timezone.utc).isoformat(),
        "termo_versao": versao,
    })


def buscar_dados_estruturados(analise_id: str, cliente_id: str | None = None, include_all: bool = False) -> dict | None:
    """Valores lidos/calculados de um exame estruturado (dinamometria, laboratoriais).

    Consulta separada de buscar_analise: sem a migration 2026-10-31-tipos-de-exame.sql
    só o painel visual fica indisponível, o laudo continua abrindo.
    """
    db = _get_client()
    if not db or not analise_id or (not include_all and not cliente_id):
        return None
    try:
        query = db.table("analises").select("dados_estruturados").eq("id", analise_id)
        if cliente_id:
            query = query.eq("cliente_id", cliente_id)
        res = query.limit(1).execute()
        return (res.data[0].get("dados_estruturados") if res.data else None) or None
    except Exception:
        logger.warning("dados_estruturados indisponível (migration 2026-10-31 aplicada?)", exc_info=True)
        return None


def salvar_imagem_exame(
    analise_id: str,
    mime_type: str,
    tamanho_bytes: int,
    hash_md5: str,
    ordem: int = 1,
    origem: str = "upload",
    arquivo_original: str = "",
    dicom_metadata: dict | None = None,
) -> None:
    """Persiste metadados de imagem de exame vinculada a uma análise."""
    db = _get_client()
    if not db:
        return
    try:
        db.table("imagens_exame").insert({
            "analise_id": analise_id,
            "mime_type": mime_type,
            "tamanho_bytes": tamanho_bytes,
            "hash_md5": hash_md5,
            "ordem": ordem,
            "origem": origem or "upload",
            "arquivo_original": arquivo_original or None,
            "dicom_metadata": dicom_metadata or None,
        }).execute()
    except Exception:
        logger.exception("Erro em salvar_imagem_exame")


def salvar_analise_com_imagens(
    result: dict,
    modo: str,
    images: list[tuple[bytes, str]],
    image_meta: list[dict],
    tempo_ms: int | None = None,
    **persist,
) -> str | None:
    """Persiste o resultado de analyze_exam_from_bytes e os metadados de cada imagem.

    Ponto único usado pelas rotas síncronas e pelo worker da fila (antes eram
    quatro cópias do mesmo bloco). `persist` são os campos opcionais de
    salvar_analise (descricao_usuario, modalidade, ip_address, user_agent,
    cliente_id, responsavel, sessao_id). Retorna o UUID da análise ou None.
    """
    if result.get("avaliacao"):
        # A avaliação do profissional (escrita ou transcrita do áudio) fica no histórico do laudo.
        descricao = persist.get("descricao_usuario") or ""
        bloco = f"Avaliação do profissional: {result['avaliacao']}"
        persist = {**persist, "descricao_usuario": f"{descricao} | {bloco}" if descricao else bloco}
    analise_id = salvar_analise(
        tipo_exame=result["exam_type"],
        analise_completa=result["analysis"],
        modelo_ia=result["model_used"],
        referencias_usadas=result["references_used"],
        num_imagens=result.get("num_images", len(images)),
        modo=modo,
        tempo_ms=tempo_ms,
        marcacoes=result.get("annotations") or None,
        dados_estruturados=result.get("structured") or None,
        idioma=result.get("idioma"),
        **persist,
    )
    if not analise_id:
        return None
    # Raciocínio clínico (core/raciocinio.py): o texto ao paciente já deixa
    # pronto o "Relatório para o paciente" deste laudo.
    if result.get("texto_paciente") and persist.get("cliente_id"):
        salvar_relatorio_paciente(analise_id, persist["cliente_id"], result["texto_paciente"])
    for ordem, (raw_bytes, mime) in enumerate(images, 1):
        meta = image_meta[ordem - 1] if ordem - 1 < len(image_meta) else {}
        salvar_imagem_exame(
            analise_id=analise_id,
            mime_type=mime,
            tamanho_bytes=len(raw_bytes),
            hash_md5=hashlib.md5(raw_bytes).hexdigest(),
            ordem=ordem,
            origem=meta.get("origem") or "upload",
            arquivo_original=meta.get("arquivo_original") or "",
            dicom_metadata=meta.get("dicom_metadata") or None,
        )
    return analise_id


def listar_feedbacks_por_analises(analise_ids: list[str]) -> list[dict]:
    """Lista feedbacks vinculados às análises informadas."""
    db = _get_client()
    if not db or not analise_ids:
        return []
    try:
        res = (
            db.table("feedbacks_ia")
            .select("id, analise_id, tipo, secao, fonte, fonte_nome, created_at")
            .in_("analise_id", analise_ids)
            .order("created_at", desc=True)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_feedbacks_por_analises")
        return []


def listar_validacoes_clinicas(analise_ids: list[str]) -> list[dict]:
    """Lista validações clínicas formais vinculadas às análises informadas."""
    db = _get_client()
    if not db or not analise_ids:
        return []
    try:
        res = (
            db.table("diagnosticos_validados")
            .select(
                "id, analise_id, tipo_exame, modalidade, concordancia, grau_concordancia, "
                "achados_corretos, achados_perdidos, achados_incorretos, validado_por, created_at"
            )
            .in_("analise_id", analise_ids)
            .order("created_at", desc=True)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_validacoes_clinicas")
        return []


def buscar_caso_validado_referencia(tipo_exame: str, min_concordancia: int = 80) -> dict | None:
    """
    Retorna o diagnóstico validado mais recente do tipo de exame com
    grau_concordancia >= min_concordancia e aprovado_para_referencia = true,
    para uso como exemplo de calibração no prompt de análise. Cacheado em
    memória por _VALIDATED_CASE_CACHE_TTL_SECONDS (inclusive resultados vazios).

    A aprovação é manual (admin, direto no Supabase): o texto da validação é
    livre e escrito por qualquer cliente premium, e entra no prompt das
    análises de TODOS os clientes — sem curadoria, abria espaço para injeção
    de instruções no modelo e vazava dados clínicos entre clientes.
    """
    cached = _validated_case_cache.get(tipo_exame, _NO_CASE)
    if cached is not _NO_CASE:
        return cached

    case = None
    db = _get_client()
    if db:
        try:
            res = (
                db.table("diagnosticos_validados")
                .select(
                    "diagnostico_final, achados_corretos, achados_perdidos, "
                    "achados_incorretos, grau_concordancia, created_at"
                )
                .eq("tipo_exame", tipo_exame)
                .eq("aprovado_para_referencia", True)
                .gte("grau_concordancia", min_concordancia)
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            if res.data:
                case = res.data[0]
        except Exception:
            logger.exception("Erro em buscar_caso_validado_referencia")

    _validated_case_cache.set(tipo_exame, case)
    return case


def montar_metricas_dashboard(
    analises: list[dict],
    validacoes: list[dict],
    feedbacks: list[dict],
) -> dict:
    """Calcula métricas simples para dashboard de clínica."""
    total_analises = len(analises)
    total_validacoes = len(validacoes)
    validados = {v.get("analise_id") for v in validacoes if v.get("analise_id")}
    pendentes = max(total_analises - len(validados), 0)
    consenso_dual = sum(
        1
        for item in analises
        if "claude" in (item.get("modelo_ia") or "").lower()
        and "consenso" in (item.get("modelo_ia") or "").lower()
    )
    feedback_count = len(feedbacks)
    concordancias = [
        int(v.get("grau_concordancia") or 0)
        for v in validacoes
        if v.get("grau_concordancia") is not None
    ]
    media_concordancia = round(sum(concordancias) / len(concordancias)) if concordancias else 0
    concordancia_plena = sum(1 for v in validacoes if v.get("concordancia") is True)
    exames_por_tipo = Counter(item.get("tipo_exame") or "geral" for item in analises)
    modalidades = Counter(item.get("modalidade") or "Não informada" for item in analises)

    return {
        "total_analises": total_analises,
        "total_validacoes": total_validacoes,
        "pendentes_validacao": pendentes,
        "feedbacks": feedback_count,
        "consenso_dual": consenso_dual,
        "consenso_percentual": round((consenso_dual / total_analises) * 100) if total_analises else 0,
        "media_concordancia": media_concordancia,
        "concordancia_plena": concordancia_plena,
        "exames_por_tipo": exames_por_tipo.most_common(6),
        "modalidades": modalidades.most_common(6),
    }


# ─────────────────────────────────────────────────────────────────────────────
# FEEDBACK / APRENDIZADO DA IA
# ─────────────────────────────────────────────────────────────────────────────

def salvar_feedback(
    analise_id: str,
    tipo: str,
    comentario: str = "",
    achado_original: str = "",
    achado_corrigido: str = "",
    secao: str | None = None,
    fonte: str = "paciente",
    fonte_nome: str = "",
) -> str | None:
    """
    Salva feedback/correção de um diagnóstico da IA.
    tipo: 'correcao' | 'validacao' | 'comentario' | 'falso_positivo' | 'falso_negativo'
    fonte: 'paciente' | 'medico' | 'radiologista' | 'sistema' | 'admin'
    """
    db = _get_client()
    if not db:
        return None
    try:
        res = db.table("feedbacks_ia").insert({
            "analise_id": analise_id,
            "tipo": tipo,
            "secao": secao,
            "achado_original": achado_original or None,
            "achado_corrigido": achado_corrigido or None,
            "comentario": comentario or None,
            "fonte": fonte,
            "fonte_nome": fonte_nome or None,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_feedback")
        return None


# Prefixo do comentário quando o erro apontado é gravado sem a migration
# 2026-11-14 (sem a coluna categoria_erro nem a seção 'erro_ia'). O
# evals/import_feedback.py reconhece os dois formatos.
ERRO_IA_PREFIXO = "[erro_ia:"


def salvar_erro_ia(
    analise_id: str,
    categoria: str,
    tipo: str,
    comentario: str = "",
    autoriza_avaliacao: bool = False,
    fonte: str = "medico",
    fonte_nome: str = "",
) -> str | None:
    """Grava um "a IA errou isso" (secao = 'erro_ia').

    Se o banco ainda não tem a migration, grava como feedback comum com a
    categoria no início do comentário — o sinal não se perde por ordem de deploy.
    """
    db = _get_client()
    if not db or not analise_id:
        return None
    base = {
        "analise_id": analise_id,
        "tipo": tipo,
        "fonte": fonte,
        "fonte_nome": fonte_nome or None,
    }
    try:
        res = db.table("feedbacks_ia").insert({
            **base,
            "secao": "erro_ia",
            "categoria_erro": categoria,
            "autoriza_avaliacao": bool(autoriza_avaliacao),
            "comentario": comentario or None,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.warning("salvar_erro_ia: gravando no formato antigo (migration 2026-11-14 pendente?)", exc_info=True)
    try:
        # Sem a coluna autoriza_avaliacao não há como registrar a autorização:
        # o caso fica como não autorizado.
        res = db.table("feedbacks_ia").insert({
            **base,
            "secao": "validacao_medica",
            "comentario": f"{ERRO_IA_PREFIXO}{categoria}] {comentario}".strip(),
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_erro_ia")
        return None


def salvar_diagnostico_validado(
    analise_id: str,
    tipo_exame: str,
    diagnostico_ia: str,
    diagnostico_final: str,
    concordancia: bool,
    grau_concordancia: int = 0,
    achados_corretos: list | None = None,
    achados_perdidos: list | None = None,
    achados_incorretos: list | None = None,
    validado_por: str = "",
    modalidade: str | None = None,
) -> str | None:
    """
    Registra diagnóstico validado por médico — base de treino supervisionado.
    grau_concordancia: 0-100 (% de concordância com a IA)
    """
    db = _get_client()
    if not db:
        return None
    try:
        res = db.table("diagnosticos_validados").insert({
            "analise_id": analise_id,
            "tipo_exame": tipo_exame,
            "modalidade": modalidade,
            "diagnostico_ia": diagnostico_ia,
            "diagnostico_final": diagnostico_final,
            "concordancia": concordancia,
            "grau_concordancia": grau_concordancia,
            "achados_corretos": achados_corretos or [],
            "achados_perdidos": achados_perdidos or [],
            "achados_incorretos": achados_incorretos or [],
            "validado_por": validado_por or None,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_diagnostico_validado")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# PRONTUÁRIO — pacientes, tratamentos e evolução
#
# Todo acesso filtra por cliente_id: cada profissional só enxerga os próprios
# pacientes (não há visão admin). Nome e CPF ficam cifrados (core/patient_crypto).
# ─────────────────────────────────────────────────────────────────────────────

_PACIENTE_COLUMNS = (
    "id, cliente_id, nome_cifrado, cpf_cifrado, data_nascimento, sexo, observacoes, "
    "consentimento_em, created_at, updated_at"
)

PACIENTE_DUPLICADO = "duplicado"
PACIENTE_INDISPONIVEL = "indisponivel"


# ── Chave do prontuário fixada no banco ───────────────────────────────────────
# Na primeira gravação, a impressão digital da chave em uso vai para
# config_seguranca. Depois disso, uma chave diferente (colada errada na Vercel)
# bloqueia a gravação de pacientes em vez de misturar cifras: metade do
# prontuário ficaria ilegível. Uma troca legítima (chave antiga ainda em
# PRONTUARIO_ENCRYPTION_KEYS_ANTIGAS) atualiza a impressão digital sozinha.

_PIN_KEY = "prontuario_fingerprint"
_pin_cache: dict = {}
_PIN_CACHE_SECONDS = 300


def _pin_enabled() -> bool:
    return os.environ.get("PRONTUARIO_PIN_ENABLED", "1").strip().lower() not in {"0", "false", "no"}


def _dados_existentes_abrem(db) -> bool:
    """Antes de fixar a 1ª impressão digital: os pacientes já gravados abrem com a chave atual?"""
    rows = db.table("pacientes").select("nome_cifrado").limit(3).execute().data or []
    return all(patient_crypto.decrypt(r.get("nome_cifrado")) for r in rows if r.get("nome_cifrado"))


def estado_chave_fixada() -> dict:
    """{'estado': 'ok'|'fixada_agora'|'atualizada'|'divergente'|'dados_ilegiveis'|'indisponivel', 'fixada': fp}."""
    db = _get_client()
    atual = patient_crypto.fingerprint()
    if not db or not atual:
        return {"estado": "indisponivel", "fixada": ""}
    try:
        rows = db.table("config_seguranca").select("valor").eq("chave", _PIN_KEY).limit(1).execute().data or []
        fixada = (rows[0].get("valor") or "").strip().lower() if rows else ""
        agora = datetime.now(timezone.utc).isoformat()
        if not fixada:
            if not _dados_existentes_abrem(db):
                logger.error("Chave do prontuário não abre os pacientes já gravados: não será fixada.")
                return {"estado": "dados_ilegiveis", "fixada": ""}
            db.table("config_seguranca").upsert(
                {"chave": _PIN_KEY, "valor": atual, "updated_at": agora}, on_conflict="chave"
            ).execute()
            logger.info("Impressão digital da chave do prontuário fixada no banco (%s).", atual)
            return {"estado": "fixada_agora", "fixada": atual}
        if fixada == atual:
            return {"estado": "ok", "fixada": fixada}
        if fixada in {patient_crypto.fingerprint(k) for k in patient_crypto._old_keys()}:
            # Rotação: a chave fixada continua configurada como antiga, nada fica ilegível.
            db.table("config_seguranca").update({"valor": atual, "updated_at": agora}).eq("chave", _PIN_KEY).execute()
            logger.warning("Chave do prontuário trocada com a antiga em rotação: impressão digital atualizada.")
            return {"estado": "atualizada", "fixada": atual}
        logger.error(
            "PRONTUARIO_ENCRYPTION_KEY (%s) diferente da fixada no banco (%s): gravação de pacientes bloqueada.",
            atual, fixada,
        )
        return {"estado": "divergente", "fixada": fixada}
    except Exception:
        # Sem a tabela (migration pendente) ou banco fora: não trava o app por isso.
        logger.warning("config_seguranca indisponível: chave do prontuário não conferida.", exc_info=True)
        return {"estado": "indisponivel", "fixada": ""}


def _chave_confere() -> bool:
    if not _pin_enabled():
        return True
    atual = patient_crypto.fingerprint()
    cached = _pin_cache.get(atual)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    ok = estado_chave_fixada()["estado"] in {"ok", "fixada_agora", "atualizada", "indisponivel"}
    _pin_cache.clear()
    _pin_cache[atual] = (time.monotonic() + _PIN_CACHE_SECONDS, ok)
    return ok


def _prontuario_gravavel() -> bool:
    return patient_crypto.is_configured() and _chave_confere()


def _paciente_from_row(row: dict) -> dict:
    """Linha do banco → paciente com nome/CPF em claro (as colunas cifradas saem)."""
    cpf = patient_crypto.decrypt(row.get("cpf_cifrado"))
    paciente = {k: v for k, v in row.items() if k not in {"nome_cifrado", "cpf_cifrado"}}
    paciente.update({
        "nome": patient_crypto.decrypt(row.get("nome_cifrado")),
        "cpf": patient_crypto.format_cpf(cpf),
        "cpf_mascarado": patient_crypto.mask_cpf(cpf),
    })
    return paciente


def _cpf_ja_cadastrado(db, cliente_id: str, cpf: str, exceto_id: str | None = None) -> bool:
    """Duplicado com a chave atual ou com uma antiga (linhas ainda não recifradas na rotação)."""
    hashes = patient_crypto.cpf_hash_candidates(cpf)
    query = db.table("pacientes").select("id").eq("cliente_id", cliente_id)
    query = query.eq("cpf_hash", hashes[0]) if len(hashes) == 1 else query.in_("cpf_hash", hashes)
    if exceto_id:
        query = query.neq("id", exceto_id)
    return bool(query.limit(1).execute().data)


def criar_paciente(
    cliente_id: str,
    nome: str,
    cpf: str,
    data_nascimento: str | None = None,
    sexo: str | None = None,
    observacoes: str = "",
) -> tuple[str | None, str | None]:
    """Cadastra o paciente. Retorna (id, None) ou (None, PACIENTE_DUPLICADO | PACIENTE_INDISPONIVEL)."""
    db = _get_client()
    if not db or not cliente_id or not _prontuario_gravavel():
        return None, PACIENTE_INDISPONIVEL
    try:
        cpf_hash = patient_crypto.cpf_hash(cpf)
        if _cpf_ja_cadastrado(db, cliente_id, cpf):
            return None, PACIENTE_DUPLICADO
        res = db.table("pacientes").insert({
            "cliente_id": cliente_id,
            "nome_cifrado": patient_crypto.encrypt(nome),
            "cpf_cifrado": patient_crypto.encrypt(patient_crypto.cpf_digits(cpf)),
            "cpf_hash": cpf_hash,
            "data_nascimento": data_nascimento or None,
            "sexo": sexo or None,
            "observacoes": observacoes or None,
        }).execute()
        if not res.data:
            return None, PACIENTE_INDISPONIVEL
        return res.data[0]["id"], None
    except Exception:
        logger.exception("Erro em criar_paciente")
        return None, PACIENTE_INDISPONIVEL


def atualizar_paciente(
    paciente_id: str,
    cliente_id: str,
    nome: str,
    cpf: str,
    data_nascimento: str | None = None,
    sexo: str | None = None,
    observacoes: str = "",
) -> str | None:
    """Atualiza o cadastro. Retorna None se deu certo, ou o código do erro."""
    db = _get_client()
    if not db or not cliente_id or not _prontuario_gravavel():
        return PACIENTE_INDISPONIVEL
    try:
        cpf_hash = patient_crypto.cpf_hash(cpf)
        if _cpf_ja_cadastrado(db, cliente_id, cpf, exceto_id=paciente_id):
            return PACIENTE_DUPLICADO
        res = (
            db.table("pacientes").update({
                "nome_cifrado": patient_crypto.encrypt(nome),
                "cpf_cifrado": patient_crypto.encrypt(patient_crypto.cpf_digits(cpf)),
                "cpf_hash": cpf_hash,
                "data_nascimento": data_nascimento or None,
                "sexo": sexo or None,
                "observacoes": observacoes or None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            .eq("id", paciente_id).eq("cliente_id", cliente_id).execute()
        )
        return None if res.data else PACIENTE_INDISPONIVEL
    except Exception:
        logger.exception("Erro em atualizar_paciente")
        return PACIENTE_INDISPONIVEL


def listar_pacientes(cliente_id: str | None, limit: int = 1000) -> list[dict]:
    """Pacientes do profissional, em ordem alfabética (o nome só existe decifrado)."""
    db = _get_client()
    if not db or not cliente_id:
        return []
    try:
        res = (
            db.table("pacientes").select(_PACIENTE_COLUMNS)
            .eq("cliente_id", cliente_id).order("created_at", desc=True).limit(limit).execute()
        )
        pacientes = [_paciente_from_row(row) for row in res.data or []]
        return sorted(pacientes, key=lambda p: p["nome"].casefold())
    except Exception:
        logger.exception("Erro em listar_pacientes")
        return []


def buscar_paciente(paciente_id: str, cliente_id: str | None) -> dict | None:
    """Paciente do profissional, ou None (inexistente ou de outro profissional)."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return None
    try:
        res = (
            db.table("pacientes").select(_PACIENTE_COLUMNS)
            .eq("id", paciente_id).eq("cliente_id", cliente_id).limit(1).execute()
        )
        return _paciente_from_row(res.data[0]) if res.data else None
    except Exception:
        logger.exception("Erro em buscar_paciente")
        return None


def excluir_paciente(paciente_id: str, cliente_id: str) -> bool:
    """Apaga o paciente, tratamentos e evoluções (cascata). Os laudos ficam, sem vínculo."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return False
    try:
        res = db.table("pacientes").delete().eq("id", paciente_id).eq("cliente_id", cliente_id).execute()
        return bool(res.data)
    except Exception:
        logger.exception("Erro em excluir_paciente")
        return False


def listar_analises_paciente(paciente_id: str, cliente_id: str) -> list[dict]:
    """Laudos vinculados ao paciente, do mais antigo para o mais recente."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return []
    try:
        res = (
            db.table("analises")
            .select("id, created_at, tipo_exame, modalidade, modelo_ia, num_imagens, descricao_usuario")
            .eq("paciente_id", paciente_id).eq("cliente_id", cliente_id)
            .order("created_at").execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_analises_paciente")
        return []


def listar_laudos_para_correlacao(paciente_id: str, cliente_id: str, limit: int = 10) -> list[dict]:
    """Texto completo dos laudos do paciente (mais recentes primeiro), sem pareceres de correlação."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return []
    try:
        res = (
            db.table("analises")
            .select("id, created_at, tipo_exame, modalidade, analise_completa")
            .eq("paciente_id", paciente_id).eq("cliente_id", cliente_id).neq("tipo_exame", "correlacao")
            .order("created_at", desc=True).limit(limit).execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_laudos_para_correlacao")
        return []


def vincular_analise_paciente(analise_id: str, paciente_id: str | None, cliente_id: str) -> bool:
    """Liga (ou, com paciente_id=None, desliga) um laudo do profissional a um paciente dele."""
    db = _get_client()
    if not db or not analise_id or not cliente_id:
        return False
    try:
        res = (
            db.table("analises").update({"paciente_id": paciente_id})
            .eq("id", analise_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em vincular_analise_paciente")
        return False


def salvar_tratamento(
    paciente_id: str,
    cliente_id: str,
    tipo: str,
    data_inicio: str,
    descricao: str = "",
    regiao: str = "",
    data_fim: str | None = None,
) -> str | None:
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return None
    try:
        res = db.table("tratamentos").insert({
            "paciente_id": paciente_id,
            "cliente_id": cliente_id,
            "tipo": tipo,
            "descricao": descricao or None,
            "regiao": regiao or None,
            "data_inicio": data_inicio,
            "data_fim": data_fim or None,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_tratamento")
        return None


def encerrar_tratamento(tratamento_id: str, paciente_id: str, cliente_id: str, data_fim: str) -> bool:
    db = _get_client()
    if not db or not tratamento_id or not cliente_id:
        return False
    try:
        res = (
            db.table("tratamentos").update({"data_fim": data_fim, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", tratamento_id).eq("paciente_id", paciente_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em encerrar_tratamento")
        return False


def listar_tratamentos(paciente_id: str, cliente_id: str) -> list[dict]:
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return []
    try:
        res = (
            db.table("tratamentos")
            .select("id, tipo, descricao, regiao, data_inicio, data_fim, created_at")
            .eq("paciente_id", paciente_id).eq("cliente_id", cliente_id)
            .order("data_inicio").execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_tratamentos")
        return []


def salvar_evolucao(
    paciente_id: str,
    cliente_id: str,
    data: str,
    dor_eva: int | None = None,
    funcao: int | None = None,
    nota: str = "",
) -> str | None:
    """Registro de evolução: dor (EVA 0-10), função (0-100, maior = melhor) e nota livre."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return None
    try:
        res = db.table("evolucoes").insert({
            "paciente_id": paciente_id,
            "cliente_id": cliente_id,
            "data": data,
            "dor_eva": dor_eva,
            "funcao": funcao,
            "nota": nota or None,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_evolucao")
        return None


def listar_evolucoes(paciente_id: str, cliente_id: str) -> list[dict]:
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return []
    try:
        res = (
            db.table("evolucoes")
            .select("id, data, dor_eva, funcao, nota, created_at")
            .eq("paciente_id", paciente_id).eq("cliente_id", cliente_id)
            .order("data").order("created_at").execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_evolucoes")
        return []


# ── Metas e lembretes (core/acompanhamento) ──────────────────────────────────
# Tabelas da migration 2026-11-23: sem ela, as listas vêm vazias e o resto do
# prontuário segue funcionando.

_META_COLUMNS = "id, paciente_id, item, operador, valor, unidade, prazo, concluida_em, created_at"
_LEMBRETE_COLUMNS = "id, paciente_id, texto, data, concluido_em, created_at"


def listar_metas(cliente_id: str | None, paciente_id: str | None = None) -> list[dict]:
    """Metas do profissional (de um paciente, ou de todos para a tela "Hoje")."""
    db = _get_client()
    if not db or not cliente_id:
        return []
    try:
        query = db.table("metas_paciente").select(_META_COLUMNS).eq("cliente_id", cliente_id)
        if paciente_id:
            query = query.eq("paciente_id", paciente_id)
        return query.order("created_at").limit(1000).execute().data or []
    except Exception:
        logger.warning("metas_paciente indisponível (migration 2026-11-23 aplicada?)", exc_info=True)
        return []


def salvar_meta(paciente_id: str, cliente_id: str, campos: dict) -> str | None:
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return None
    try:
        res = db.table("metas_paciente").insert({
            "paciente_id": paciente_id, "cliente_id": cliente_id,
            "item": campos["item"], "operador": campos.get("operador"), "valor": campos.get("valor"),
            "unidade": campos.get("unidade") or None, "prazo": campos.get("prazo") or None,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_meta")
        return None


def atualizar_meta(meta_id: str, paciente_id: str, cliente_id: str, campos: dict) -> bool:
    """Só concluida_em (meta livre cumprida/reaberta)."""
    db = _get_client()
    if not db or not meta_id or not cliente_id:
        return False
    try:
        permitidos = {k: v for k, v in campos.items() if k in {"concluida_em"}}
        res = (
            db.table("metas_paciente").update(permitidos)
            .eq("id", meta_id).eq("paciente_id", paciente_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em atualizar_meta")
        return False


def excluir_meta(meta_id: str, paciente_id: str, cliente_id: str) -> bool:
    db = _get_client()
    if not db or not meta_id or not cliente_id:
        return False
    try:
        res = (
            db.table("metas_paciente").delete()
            .eq("id", meta_id).eq("paciente_id", paciente_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em excluir_meta")
        return False


def listar_dados_estruturados_pacientes(cliente_id: str | None, paciente_id: str | None = None,
                                        limit: int = 400) -> list[dict]:
    """Laboratoriais e dinamometrias ligados a pacientes: [{id, paciente_id, created_at, tipo_exame, dados}]."""
    db = _get_client()
    if not db or not cliente_id:
        return []
    try:
        query = (
            db.table("analises").select("id, paciente_id, created_at, tipo_exame, dados_estruturados")
            .eq("cliente_id", cliente_id).in_("tipo_exame", ["laboratorial", "dinamometria"])
        )
        query = query.eq("paciente_id", paciente_id) if paciente_id else query.not_.is_("paciente_id", "null")
        rows = query.order("created_at", desc=True).limit(limit).execute().data or []
        return [
            {k: v for k, v in {**row, "dados": row.get("dados_estruturados")}.items() if k != "dados_estruturados"}
            for row in rows
        ]
    except Exception:
        logger.warning("dados_estruturados indisponível para as metas", exc_info=True)
        return []


def listar_lembretes(cliente_id: str | None, paciente_id: str | None = None,
                     incluir_concluidos: bool = False, limit: int = 500) -> list[dict]:
    db = _get_client()
    if not db or not cliente_id:
        return []
    try:
        query = db.table("lembretes").select(_LEMBRETE_COLUMNS).eq("cliente_id", cliente_id)
        if paciente_id:
            query = query.eq("paciente_id", paciente_id)
        if not incluir_concluidos:
            query = query.is_("concluido_em", "null")
        return query.order("data").limit(limit).execute().data or []
    except Exception:
        logger.warning("lembretes indisponível (migration 2026-11-23 aplicada?)", exc_info=True)
        return []


def salvar_lembrete(cliente_id: str, paciente_id: str | None, texto: str, data: str) -> str | None:
    db = _get_client()
    if not db or not cliente_id:
        return None
    try:
        res = db.table("lembretes").insert({
            "cliente_id": cliente_id, "paciente_id": paciente_id or None, "texto": texto, "data": data,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_lembrete")
        return None


def concluir_lembrete(lembrete_id: str, cliente_id: str, concluido: bool = True) -> bool:
    db = _get_client()
    if not db or not lembrete_id or not cliente_id:
        return False
    try:
        valor = datetime.now(timezone.utc).isoformat() if concluido else None
        res = (
            db.table("lembretes").update({"concluido_em": valor})
            .eq("id", lembrete_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em concluir_lembrete")
        return False


def listar_lembretes_para_email(ate_dia: str, limit: int = 2000) -> list[dict]:
    """Lembretes vencidos ainda sem e-mail, com o e-mail do profissional: [{id, cliente_id, email, nome}]."""
    db = _get_client()
    if not db:
        return []
    try:
        rows = (
            db.table("lembretes").select("id, cliente_id, clientes(email, nome)")
            .is_("concluido_em", "null").is_("email_enviado_em", "null").lte("data", ate_dia)
            .limit(limit).execute().data or []
        )
        saida = []
        for row in rows:
            cliente = row.get("clientes") or {}
            if isinstance(cliente, list):
                cliente = cliente[0] if cliente else {}
            if cliente.get("email"):
                saida.append({"id": row["id"], "cliente_id": row["cliente_id"],
                              "email": cliente["email"], "nome": cliente.get("nome") or ""})
        return saida
    except Exception:
        logger.exception("Erro em listar_lembretes_para_email")
        return []


def marcar_lembretes_email(ids: list[str]) -> bool:
    db = _get_client()
    if not db or not ids:
        return False
    try:
        db.table("lembretes").update({"email_enviado_em": datetime.now(timezone.utc).isoformat()}) \
            .in_("id", ids).execute()
        return True
    except Exception:
        logger.exception("Erro em marcar_lembretes_email")
        return False


def _exportar_acompanhamento(db, cliente_id: str) -> dict:
    """Metas e lembretes (vazio se a migration ainda não rodou)."""
    try:
        return {
            "metas": db.table("metas_paciente").select(_META_COLUMNS).eq("cliente_id", cliente_id).execute().data or [],
            "lembretes": db.table("lembretes").select(_LEMBRETE_COLUMNS).eq("cliente_id", cliente_id).execute().data or [],
        }
    except Exception:
        logger.warning("Exportação sem metas/lembretes (migration 2026-11-23 aplicada?)", exc_info=True)
        return {"metas": [], "lembretes": []}


def registrar_acesso_prontuario(cliente_id: str | None, paciente_id: str | None, acao: str) -> None:
    """Trilha de auditoria: quem abriu ou alterou qual prontuário, e quando."""
    db = _get_client()
    if not db or not cliente_id:
        return
    try:
        db.table("acessos_prontuario").insert({
            "cliente_id": cliente_id,
            "paciente_id": paciente_id,
            "acao": acao,
        }).execute()
    except Exception:
        logger.exception("Erro em registrar_acesso_prontuario")


# ─────────────────────────────────────────────────────────────────────────────
# DIREITOS DO TITULAR (LGPD art. 18)
# ─────────────────────────────────────────────────────────────────────────────

def exportar_dados_cliente(cliente_id: str) -> dict | None:
    """Todos os dados pessoais do cliente, para entrega ao titular (portabilidade/acesso).

    Fica de fora só o que é segredo do sistema (hash de senha, versão de sessão)
    e o payload bruto das cobranças (dados do gateway, não do titular).
    """
    db = _get_client()
    if not db or not cliente_id:
        return None
    try:
        cliente = (
            db.table("clientes").select("id, nome, email, cpf_cnpj, created_at")
            .eq("id", cliente_id).limit(1).execute().data
        )
        if not cliente:
            return None
        perfil = buscar_perfil_profissional(cliente_id)
        if perfil:
            cliente = [{**cliente[0], **perfil}]
        analises = (
            db.table("analises").select(
                "id, created_at, tipo_exame, modalidade, descricao_usuario, analise_completa, modelo_ia, "
                "num_imagens, responsavel_nome, responsavel_perfil, responsavel_registro, responsavel_instituicao"
            ).eq("cliente_id", cliente_id).order("created_at", desc=True).execute().data or []
        )
        ids = [a["id"] for a in analises]
        return {
            "cliente": cliente[0],
            "pagamentos": (
                db.table("pagamentos").select(
                    "asaas_payment_id, valor, descricao, plano, forma_pagamento, status, created_at"
                ).eq("cliente_id", cliente_id).order("created_at", desc=True).execute().data or []
            ),
            "analises": analises,
            "imagens_exame": (
                db.table("imagens_exame").select(
                    "analise_id, mime_type, tamanho_bytes, ordem, origem, arquivo_original, created_at"
                ).in_("analise_id", ids).execute().data or []
            ) if ids else [],
            "feedbacks": (
                db.table("feedbacks_ia").select("analise_id, tipo, comentario, fonte_nome, created_at")
                .in_("analise_id", ids).execute().data or []
            ) if ids else [],
            "validacoes_clinicas": (
                db.table("diagnosticos_validados").select(
                    "analise_id, diagnostico_final, grau_concordancia, validado_por, created_at"
                ).in_("analise_id", ids).execute().data or []
            ) if ids else [],
            "sessoes": (
                db.table("sessoes_acesso").select("ip_address, user_agent, created_at")
                .eq("cliente_id", cliente_id).order("created_at", desc=True).execute().data or []
            ),
            "pacientes": _exportar_prontuarios(db, cliente_id),
            "programas_exercicio": _exportar_programas(db, cliente_id),
            "clinica": buscar_marca_clinica(cliente_id),
            "relatorios_paciente": _exportar_relatorios_paciente(db, cliente_id),
            **_exportar_acompanhamento(db, cliente_id),
        }
    except Exception:
        logger.exception("Erro em exportar_dados_cliente")
        return None


def _exportar_relatorios_paciente(db, cliente_id: str) -> list[dict]:
    """Relatórios para o paciente já gerados (vazio se a migration ainda não rodou)."""
    try:
        return (
            db.table("analises").select("id, relatorio_paciente, relatorio_paciente_em")
            .eq("cliente_id", cliente_id).not_.is_("relatorio_paciente", "null").execute().data or []
        )
    except Exception:
        logger.exception("Erro em _exportar_relatorios_paciente")
        return []


def _exportar_prontuarios(db, cliente_id: str) -> list[dict]:
    """Pacientes do profissional (nome/CPF em claro), cada um com tratamentos e evoluções."""
    pacientes = [
        _paciente_from_row(row) for row in (
            db.table("pacientes").select(_PACIENTE_COLUMNS).eq("cliente_id", cliente_id).execute().data or []
        )
    ]
    tratamentos = db.table("tratamentos").select(
        "paciente_id, tipo, descricao, regiao, data_inicio, data_fim, created_at"
    ).eq("cliente_id", cliente_id).execute().data or []
    evolucoes = db.table("evolucoes").select(
        "paciente_id, data, dor_eva, funcao, nota, created_at"
    ).eq("cliente_id", cliente_id).execute().data or []
    for paciente in pacientes:
        paciente.pop("cliente_id", None)
        paciente.pop("cpf_mascarado", None)
        paciente["tratamentos"] = [t for t in tratamentos if t["paciente_id"] == paciente["id"]]
        paciente["evolucoes"] = [e for e in evolucoes if e["paciente_id"] == paciente["id"]]
    return pacientes


_LOTE_PROGRAMAS = 100  # ids por consulta, para o filtro caber na URL


def _todas_as_linhas(consulta) -> list[dict]:
    """Lê todas as páginas: o Supabase devolve no máximo 1000 linhas por consulta."""
    linhas: list[dict] = []
    while True:
        pagina = consulta().range(len(linhas), len(linhas) + 999).execute().data or []
        if not pagina:
            return linhas
        linhas.extend(pagina)


def _exportar_programas(db, cliente_id: str) -> list[dict]:
    """Programas de exercícios com os registros do paciente (sem o token, que é o segredo do link).

    Sem try: se a leitura falhar, a exportação inteira falha. Uma cópia
    incompleta marcada como em dia faria o profissional perder dados ao excluir a conta.
    """
    programas = _todas_as_linhas(lambda: (
        db.table("programas_exercicio")
        .select("id, paciente_id, titulo, orientacoes, itens, ativo, created_at, updated_at")
        .eq("cliente_id", cliente_id).order("id")
    ))
    por_programa: dict[str, list[dict]] = {p["id"]: [] for p in programas}
    ids = list(por_programa)
    for inicio in range(0, len(ids), _LOTE_PROGRAMAS):
        lote = ids[inicio:inicio + _LOTE_PROGRAMAS]
        for registro in _todas_as_linhas(lambda lote=lote: (
            db.table("programa_registros").select("programa_id, data, dor_eva, created_at")
            .in_("programa_id", lote).order("programa_id").order("data")
        )):
            por_programa[registro.pop("programa_id")].append(registro)
    return [{**p, "registros": por_programa[p["id"]]} for p in programas]


def _ultima_mudanca_programas(db, cliente_id: str) -> list[str]:
    """Datas mais recentes de programas e de registros do paciente."""
    programas = _todas_as_linhas(lambda: (
        db.table("programas_exercicio").select("id, updated_at").eq("cliente_id", cliente_id).order("id")
    ))
    datas = [p["updated_at"] for p in programas]
    for inicio in range(0, len(programas), _LOTE_PROGRAMAS):
        lote = [p["id"] for p in programas[inicio:inicio + _LOTE_PROGRAMAS]]
        datas += [r["created_at"] for r in (
            db.table("programa_registros").select("created_at").in_("programa_id", lote)
            .order("created_at", desc=True).limit(1).execute().data or []
        )]
    return datas


def marcar_exportacao_dados(cliente_id: str) -> None:
    """Registra quando o profissional baixou a cópia dos dados (inclui os prontuários)."""
    db = _get_client()
    if not db or not cliente_id:
        return
    try:
        db.table("clientes").update(
            {"dados_exportados_em": datetime.now(timezone.utc).isoformat()}
        ).eq("id", cliente_id).execute()
    except Exception:
        logger.exception("Erro em marcar_exportacao_dados")


def _mais_recente(db, tabela: str, coluna: str, cliente_id: str) -> str | None:
    rows = (
        db.table(tabela).select(coluna).eq("cliente_id", cliente_id)
        .order(coluna, desc=True).limit(1).execute().data or []
    )
    return rows[0][coluna] if rows else None


def resumo_backup_prontuarios(cliente_id: str) -> dict | None:
    """Quantos pacientes o profissional tem e se a última cópia baixada cobre tudo.

    `copia_em_dia` é False quando nunca houve exportação ou quando algum
    prontuário mudou depois dela: excluir a conta nesse estado apaga dados
    que o profissional não tem guardados. None se o banco não respondeu.
    """
    db = _get_client()
    if not db or not cliente_id:
        return None
    try:
        pacientes = len(
            db.table("pacientes").select("id").eq("cliente_id", cliente_id).execute().data or []
        )
        cliente = (
            db.table("clientes").select("dados_exportados_em").eq("id", cliente_id).limit(1).execute().data or [{}]
        )[0]
        exportado_em = cliente.get("dados_exportados_em")
        alteracoes = [
            _mais_recente(db, "pacientes", "updated_at", cliente_id),
            _mais_recente(db, "tratamentos", "updated_at", cliente_id),
            _mais_recente(db, "evolucoes", "created_at", cliente_id),
            *_ultima_mudanca_programas(db, cliente_id),
        ]
        ultima = max((_parse_ts(a) for a in alteracoes if a), default=None)
        exportado = _parse_ts(exportado_em) if exportado_em else None
        return {
            "pacientes": pacientes,
            "exportado_em": exportado_em,
            "copia_em_dia": pacientes == 0 or (exportado is not None and (ultima is None or exportado >= ultima)),
        }
    except Exception:
        logger.exception("Erro em resumo_backup_prontuarios")
        return None


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def excluir_dados_cliente(cliente_id: str) -> bool:
    """Elimina os dados pessoais do cliente (LGPD art. 18, VI).

    Apaga laudos (e, em cascata, imagens, feedbacks e validações), prontuários
    dos pacientes (com tratamentos e evoluções), sessões, logs de acesso e o
    cadastro. As cobranças em `pagamentos` permanecem — sem
    vínculo com o cadastro (cliente_id vira NULL pela FK) — porque registros
    fiscais têm guarda obrigatória por lei (LGPD art. 16, I).
    """
    db = _get_client()
    if not db or not cliente_id:
        return False
    try:
        db.table("analises").delete().eq("cliente_id", cliente_id).execute()
        db.table("pacientes").delete().eq("cliente_id", cliente_id).execute()
        db.table("acessos_prontuario").delete().eq("cliente_id", cliente_id).execute()
        db.table("sessoes_acesso").delete().eq("cliente_id", cliente_id).execute()
        db.table("logs_acesso").delete().eq("cliente_id", cliente_id).execute()
        db.table("clientes").delete().eq("id", cliente_id).execute()
        return True
    except Exception:
        logger.exception("Erro em excluir_dados_cliente")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# CONTADORES DIÁRIOS (orçamento de custo, cota do trial)
# ─────────────────────────────────────────────────────────────────────────────

def somar_gasto_diario(escopo: str, dia: str, valor: float) -> float | None:
    """Soma `valor` ao contador (escopo, dia) de forma atômica no banco. Retorna o total ou None."""
    db = _get_client()
    if not db:
        return None
    try:
        res = db.rpc("somar_gasto_diario", {"p_escopo": escopo, "p_dia": dia, "p_valor": valor}).execute()
        return float(res.data) if res.data is not None else None
    except Exception:
        logger.warning("Erro em somar_gasto_diario (migration aplicada?)", exc_info=True)
        return None


def buscar_gasto_diario(escopo: str, dia: str) -> float | None:
    """Total do contador (escopo, dia); 0.0 se ainda não houver linha; None sem banco/erro."""
    db = _get_client()
    if not db:
        return None
    try:
        res = (
            db.table("gastos_diarios")
            .select("total")
            .eq("escopo", escopo)
            .eq("dia", dia)
            .limit(1)
            .execute()
        )
        return float(res.data[0]["total"]) if res.data else 0.0
    except Exception:
        logger.warning("Erro em buscar_gasto_diario (migration aplicada?)", exc_info=True)
        return None


# ─────────────────────────────────────────────────────────────────────────────
# CONTAS INSTITUCIONAIS — universidades (2026-12-15-contas-institucionais.sql)
# ─────────────────────────────────────────────────────────────────────────────
# Convenção das buscas: None = sem banco ou erro (não dá para afirmar nada);
# {} / [] = consultou e não achou. Quem confere o acesso precisa distinguir os
# dois: uma falha do Supabase não pode deslogar 2.000 alunos de uma vez.

_CAMPOS_INSTITUICAO = (
    "id, nome, cnpj, franquia_por_aluno, preco_aluno_mes, preco_excedente, "
    "bloquear_excedente, vigencia_inicio, vigencia_fim, ativa, created_at"
)
_CAMPOS_MEMBRO = "id, instituicao_id, email, nome, papel, campus, ativo, created_at, convite_enviado_em"
_LOTE_MEMBROS = 500


def listar_instituicoes() -> list[dict]:
    db = _get_client()
    if not db:
        return []
    try:
        return db.table("instituicoes").select(_CAMPOS_INSTITUICAO).order("nome").execute().data or []
    except Exception:
        logger.exception("Erro em listar_instituicoes (migration aplicada?)")
        return []


def buscar_instituicao(instituicao_id: str) -> dict | None:
    db = _get_client()
    if not db or not instituicao_id:
        return None
    try:
        res = db.table("instituicoes").select(_CAMPOS_INSTITUICAO).eq("id", instituicao_id).limit(1).execute()
        return res.data[0] if res.data else {}
    except Exception:
        logger.exception("Erro em buscar_instituicao")
        return None


def salvar_instituicao(dados: dict, instituicao_id: str | None = None) -> str | None:
    """Cria (sem id) ou atualiza a instituição. Retorna o id, ou None se falhou."""
    db = _get_client()
    if not db:
        return None
    try:
        if instituicao_id:
            db.table("instituicoes").update(dados).eq("id", instituicao_id).execute()
            return instituicao_id
        res = db.table("instituicoes").insert(dados).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_instituicao")
        return None


def buscar_vinculos_institucionais(email: str) -> list[dict] | None:
    """Vínculos ativos do e-mail, cada um com a instituição em "instituicoes"."""
    db = _get_client()
    if not db or not email:
        return None
    try:
        res = (
            db.table("instituicao_membros")
            .select(f"{_CAMPOS_MEMBRO}, instituicoes({_CAMPOS_INSTITUICAO})")
            .eq("email", email)
            .eq("ativo", True)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em buscar_vinculos_institucionais")
        return None


def buscar_membro_institucional(instituicao_id: str, email: str) -> dict | None:
    db = _get_client()
    if not db or not instituicao_id or not email:
        return None
    try:
        res = (
            db.table("instituicao_membros")
            .select(_CAMPOS_MEMBRO)
            .eq("instituicao_id", instituicao_id)
            .eq("email", email)
            .limit(1)
            .execute()
        )
        return res.data[0] if res.data else {}
    except Exception:
        logger.exception("Erro em buscar_membro_institucional")
        return None


def listar_membros_institucionais(instituicao_id: str, somente_ativos: bool = False) -> list[dict]:
    db = _get_client()
    if not db or not instituicao_id:
        return []
    try:
        query = db.table("instituicao_membros").select(_CAMPOS_MEMBRO).eq("instituicao_id", instituicao_id)
        if somente_ativos:
            query = query.eq("ativo", True)
        return query.order("campus").order("nome").execute().data or []
    except Exception:
        logger.exception("Erro em listar_membros_institucionais")
        return []


def contar_membros_institucionais(instituicao_id: str) -> list[dict] | None:
    """Papel e campus de cada membro ativo (só essas colunas: serve para somar)."""
    db = _get_client()
    if not db or not instituicao_id:
        return None
    try:
        res = (
            db.table("instituicao_membros")
            .select("papel, campus")
            .eq("instituicao_id", instituicao_id)
            .eq("ativo", True)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em contar_membros_institucionais")
        return None


def salvar_membros_institucionais(instituicao_id: str, membros: list[dict]) -> int:
    """Inclui ou atualiza membros (por e-mail) e os reativa. Retorna quantos foram gravados."""
    db = _get_client()
    if not db or not instituicao_id or not membros:
        return 0
    agora = datetime.now(timezone.utc).isoformat()
    linhas = [
        {
            "instituicao_id": instituicao_id,
            "email": m["email"],
            "nome": m.get("nome") or None,
            "papel": m["papel"],
            "campus": m.get("campus") or "",
            "ativo": True,
            "updated_at": agora,
        }
        for m in membros
    ]
    gravados = 0
    try:
        for inicio in range(0, len(linhas), _LOTE_MEMBROS):
            lote = linhas[inicio:inicio + _LOTE_MEMBROS]
            db.table("instituicao_membros").upsert(lote, on_conflict="instituicao_id,email").execute()
            gravados += len(lote)
    except Exception:
        logger.exception("Erro em salvar_membros_institucionais (gravados=%d)", gravados)
    return gravados


def alterar_membro_institucional(instituicao_id: str, membro_id: str, ativo: bool) -> dict | None:
    """Ativa/desativa um membro desta instituição. Retorna o membro alterado, ou None."""
    db = _get_client()
    if not db or not instituicao_id or not membro_id:
        return None
    try:
        res = (
            db.table("instituicao_membros")
            .update({"ativo": ativo, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", membro_id)
            .eq("instituicao_id", instituicao_id)
            .execute()
        )
        return res.data[0] if res.data else None
    except Exception:
        logger.exception("Erro em alterar_membro_institucional")
        return None


def listar_convites_pendentes(limite: int, instituicao_id: str | None = None, hoje: str | None = None) -> list[dict] | None:
    """Membros ativos que ainda não receberam o convite por e-mail, com o contrato da instituição.

    Com `hoje` ('AAAA-MM-DD'), só de instituição ativa e em vigência — filtrado no
    banco, antes do limite: senão os pendentes de um contrato encerrado ocupariam
    o lote do cron todo dia e os das outras instituições nunca sairiam.
    """
    db = _get_client()
    if not db or limite <= 0:
        return None
    try:
        query = (
            db.table("instituicao_membros")
            .select(f"{_CAMPOS_MEMBRO}, instituicoes!inner(nome, ativa, vigencia_inicio, vigencia_fim)")
            .eq("ativo", True)
            .is_("convite_enviado_em", "null")
        )
        if hoje:
            query = (
                query.eq("instituicoes.ativa", True)
                .lte("instituicoes.vigencia_inicio", hoje)
                .gte("instituicoes.vigencia_fim", hoje)
            )
        if instituicao_id:
            query = query.eq("instituicao_id", instituicao_id)
        return query.order("created_at").limit(limite).execute().data or []
    except Exception:
        logger.exception("Erro em listar_convites_pendentes (migration de convites aplicada?)")
        return None


def marcar_convites_enviados(membro_ids: list[str]) -> bool:
    db = _get_client()
    if not db or not membro_ids:
        return False
    agora = datetime.now(timezone.utc).isoformat()
    try:
        for inicio in range(0, len(membro_ids), _LOTE_MEMBROS):
            lote = membro_ids[inicio:inicio + _LOTE_MEMBROS]
            db.table("instituicao_membros").update({"convite_enviado_em": agora}).in_("id", lote).execute()
        return True
    except Exception:
        logger.exception("Erro em marcar_convites_enviados")
        return False


def registrar_uso_institucional(instituicao_id: str, mes: str, campus: str, laudos: int, custo_usd: float) -> bool:
    db = _get_client()
    if not db or not instituicao_id:
        return False
    try:
        db.rpc("registrar_uso_institucional", {
            "p_instituicao": instituicao_id, "p_mes": mes, "p_campus": campus or "",
            "p_laudos": int(laudos), "p_custo": round(float(custo_usd), 6),
        }).execute()
        return True
    except Exception:
        logger.exception("Erro em registrar_uso_institucional (migration aplicada?)")
        return False


def buscar_uso_institucional(instituicao_id: str, mes: str) -> list[dict] | None:
    """Laudos e custo por campus no mês (mes = 'AAAA-MM-01')."""
    db = _get_client()
    if not db or not instituicao_id:
        return None
    try:
        res = (
            db.table("uso_institucional")
            .select("campus, laudos, custo_usd")
            .eq("instituicao_id", instituicao_id)
            .eq("mes", mes)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em buscar_uso_institucional")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# MARKETING — leads do trial, descadastro e recuperação de checkout
#
# Tabelas da migration 2026-11-09-leads-recuperacao-checkout.sql. Toda função
# falha fechada: sem banco (ou sem a migration), nada é enviado a ninguém.
# ─────────────────────────────────────────────────────────────────────────────

# Status do Asaas de cobrança que ainda pode ser paga. Cobranças recém-criadas
# ficam com status vazio até o primeiro webhook chegar.
STATUS_COBRANCA_EM_ABERTO = ("PENDING", "OVERDUE")


def salvar_lead(email: str, origem: str, consentimento_texto: str) -> bool:
    """Grava (ou renova) o opt-in de marketing. Um novo opt-in explícito desfaz o descadastro."""
    db = _get_client()
    if not db or not email:
        return False
    try:
        db.table("leads").upsert(
            {
                "email": email,
                "origem": origem,
                "consentimento_texto": consentimento_texto,
                "consentimento_em": datetime.now(timezone.utc).isoformat(),
            },
            on_conflict="email",
        ).execute()
        db.table("email_descadastros").delete().eq("email", email).execute()
        return True
    except Exception:
        logger.exception("Erro em salvar_lead")
        return False


def registrar_descadastro(email: str, origem: str = "") -> bool:
    db = _get_client()
    if not db or not email:
        return False
    try:
        db.table("email_descadastros").upsert(
            {"email": email, "origem": origem or None}, on_conflict="email"
        ).execute()
        # Minimização: sem opt-in vigente, o lead não tem mais por que existir.
        db.table("leads").delete().eq("email", email).execute()
        return True
    except Exception:
        logger.exception("Erro em registrar_descadastro")
        return False


def emails_descadastrados(emails: list[str]) -> set[str] | None:
    """Quais destes e-mails pediram para não receber mais nada. None = não foi possível consultar."""
    db = _get_client()
    if not db:
        return None
    if not emails:
        return set()
    try:
        res = db.table("email_descadastros").select("email").in_("email", emails).execute()
        return {row["email"] for row in (res.data or [])}
    except Exception:
        logger.exception("Erro em emails_descadastrados")
        return None


def listar_checkouts_abandonados(criado_depois_de: str, criado_antes_de: str, limite: int) -> list[dict]:
    """Cobranças em aberto, criadas na janela, que ainda não receberam lembrete (com nome/e-mail do cliente)."""
    db = _get_client()
    if not db:
        return []
    em_aberto = ",".join(STATUS_COBRANCA_EM_ABERTO)
    try:
        res = (
            db.table("pagamentos")
            .select("asaas_payment_id, invoice_url, plano, created_at, clientes(nome, email)")
            .is_("lembrete_enviado_em", "null")
            .or_(f"status.is.null,status.in.({em_aberto})")
            .gte("created_at", criado_depois_de)
            .lte("created_at", criado_antes_de)
            .order("created_at")
            .limit(limite)
            .execute()
        )
        return res.data or []
    except Exception:
        logger.exception("Erro em listar_checkouts_abandonados")
        return []


def marcar_lembrete_enviado(asaas_payment_id: str) -> bool:
    """Tira a cobrança da fila sem enviar (descadastrado, já pago, duplicada)."""
    db = _get_client()
    if not db:
        return False
    try:
        db.table("pagamentos").update(
            {"lembrete_enviado_em": datetime.now(timezone.utc).isoformat()}
        ).eq("asaas_payment_id", asaas_payment_id).execute()
        return True
    except Exception:
        logger.exception("Erro em marcar_lembrete_enviado")
        return False


def reservar_lembrete(asaas_payment_id: str) -> bool:
    """Reserva atômica do lembrete ANTES de enviar: só um processo consegue.

    O UPDATE só pega a linha se lembrete_enviado_em ainda está vazio; duas
    execuções simultâneas do cron não mandam o mesmo lembrete. Falha = não reservou.
    """
    db = _get_client()
    if not db:
        return False
    try:
        res = (
            db.table("pagamentos")
            .update({"lembrete_enviado_em": datetime.now(timezone.utc).isoformat()})
            .eq("asaas_payment_id", asaas_payment_id)
            .is_("lembrete_enviado_em", "null")
            .execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em reservar_lembrete")
        return False


def liberar_lembrete(asaas_payment_id: str) -> None:
    """Desfaz a reserva quando o e-mail não saiu, para tentar de novo no dia seguinte."""
    db = _get_client()
    if not db:
        return
    try:
        db.table("pagamentos").update({"lembrete_enviado_em": None}).eq("asaas_payment_id", asaas_payment_id).execute()
    except Exception:
        logger.exception("Erro em liberar_lembrete (a cobrança fica sem lembrete)")


def cliente_tem_plano_pago(email: str, planos: tuple[str, ...] = ("mensal", "semestral", "anual")) -> bool | None:
    """True/False se o e-mail tem cobrança confirmada; None se não foi possível consultar.

    Diferente de buscar_pagamento_confirmado_por_email (que devolve None também
    no erro): aqui quem chama precisa distinguir "não pagou" de "banco fora".
    """
    db = _get_client()
    if not db or not email:
        return None
    try:
        res = (
            db.table("pagamentos")
            .select("asaas_payment_id")
            .in_("external_reference", [email] + [f"{email}|{plano}" for plano in planos])
            .in_("status", sorted(CONFIRMED_STATUSES))
            .limit(1)
            .execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em cliente_tem_plano_pago")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# LOGS E WEBHOOKS
# ─────────────────────────────────────────────────────────────────────────────

def salvar_log(
    endpoint: str,
    metodo: str,
    status_code: int,
    ip_address: str | None = None,
    user_agent: str | None = None,
    modo: str | None = None,
    tempo_ms: int | None = None,
    cliente_id: str | None = None,
    analise_id: str | None = None,
    erro: str | None = None,
) -> None:
    """Insere log de acesso HTTP (fire-and-forget, ignora erros silenciosamente)."""
    db = _get_client()
    if not db:
        return
    try:
        db.table("logs_acesso").insert({
            "endpoint": endpoint,
            "metodo": metodo,
            "status_code": status_code,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "modo": modo,
            "tempo_resposta_ms": tempo_ms,
            "cliente_id": cliente_id,
            "analise_id": analise_id,
            "erro": erro,
        }).execute()
    except Exception:
        pass  # Logs nunca quebram a aplicação


def salvar_webhook(
    evento: str,
    asaas_payment_id: str,
    status_pagamento: str,
    payload: dict,
) -> None:
    """Persiste evento de webhook recebido do Asaas."""
    db = _get_client()
    if not db:
        return
    try:
        db.table("webhooks_asaas").insert({
            "evento": evento,
            "asaas_payment_id": asaas_payment_id,
            "status_pagamento": status_pagamento,
            "payload": payload,
        }).execute()
    except Exception:
        logger.exception("Erro em salvar_webhook")


# ── Prescrição de exercícios (core/exercicios.py; migration 2026-12-24) ──────

_PROGRAMA_COLUMNS = "id, paciente_id, cliente_id, titulo, orientacoes, itens, token, ativo, created_at, updated_at"


def buscar_programa(paciente_id: str, cliente_id: str) -> dict | None:
    """Programa ativo do paciente (do profissional atual), ou None."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return None
    try:
        res = (
            db.table("programas_exercicio").select(_PROGRAMA_COLUMNS)
            .eq("paciente_id", paciente_id).eq("cliente_id", cliente_id).eq("ativo", True)
            .order("updated_at", desc=True).limit(1).execute()
        )
        return res.data[0] if res.data else None
    except Exception:
        logger.warning("programas_exercicio indisponível (migration 2026-12-24 aplicada?)", exc_info=True)
        return None


def salvar_programa(paciente_id: str, cliente_id: str, titulo: str, orientacoes: str, itens: list[dict],
                    token: str) -> str | None:
    """Cria o programa ou atualiza o ativo (o link do paciente continua o mesmo)."""
    db = _get_client()
    if not db or not paciente_id or not cliente_id:
        return None
    try:
        atual = buscar_programa(paciente_id, cliente_id)
        campos = {"titulo": titulo, "orientacoes": orientacoes or None, "itens": itens,
                  "updated_at": datetime.now(timezone.utc).isoformat()}
        if atual:
            res = (
                db.table("programas_exercicio").update(campos)
                .eq("id", atual["id"]).eq("cliente_id", cliente_id).execute()
            )
            return atual["id"] if res.data else None
        res = db.table("programas_exercicio").insert({
            **campos, "paciente_id": paciente_id, "cliente_id": cliente_id, "token": token,
        }).execute()
        return res.data[0]["id"] if res.data else None
    except Exception:
        logger.exception("Erro em salvar_programa")
        return None


def trocar_token_programa(programa_id: str, cliente_id: str, token: str) -> bool:
    """Novo link do paciente; o anterior deixa de abrir."""
    db = _get_client()
    if not db or not programa_id or not cliente_id:
        return False
    try:
        res = (
            db.table("programas_exercicio").update({"token": token})
            .eq("id", programa_id).eq("cliente_id", cliente_id).execute()
        )
        return bool(res.data)
    except Exception:
        logger.exception("Erro em trocar_token_programa")
        return False


def buscar_programa_por_token(token: str) -> dict | None:
    """Programa ativo pelo link do paciente (página pública, sem login)."""
    db = _get_client()
    if not db or not token:
        return None
    try:
        res = (
            db.table("programas_exercicio").select(_PROGRAMA_COLUMNS)
            .eq("token", token).eq("ativo", True).limit(1).execute()
        )
        return res.data[0] if res.data else None
    except Exception:
        logger.warning("Programa por token indisponível", exc_info=True)
        return None


def registrar_execucao_programa(programa_id: str, data: str, dor_eva: int | None) -> bool:
    """O paciente marcou "fiz hoje" (um registro por dia; marcar de novo atualiza a dor)."""
    db = _get_client()
    if not db or not programa_id or not data:
        return False
    try:
        res = db.table("programa_registros").upsert(
            {"programa_id": programa_id, "data": data, "dor_eva": dor_eva}, on_conflict="programa_id,data",
        ).execute()
        return bool(res.data)
    except Exception:
        logger.exception("Erro em registrar_execucao_programa")
        return False


def listar_registros_programa(programa_id: str, desde: str) -> list[dict]:
    db = _get_client()
    if not db or not programa_id:
        return []
    try:
        res = (
            db.table("programa_registros").select("data, dor_eva")
            .eq("programa_id", programa_id).gte("data", desde).order("data").execute()
        )
        return res.data or []
    except Exception:
        logger.warning("programa_registros indisponível", exc_info=True)
        return []
