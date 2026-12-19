"""Plano ativo do cliente e emissão da sessão premium."""

import logging
import os
import time
from datetime import datetime, timezone
from typing import NamedTuple

from flask import g, request

from core import db, institucional
from web import config, security

logger = logging.getLogger(__name__)


class ActivePlan(NamedTuple):
    payment_id: str
    plan_key: str
    valid_until: float | None  # epoch; None = data de início desconhecida


# O acesso admin não vem de uma compra, mas precisa de um cliente_id para ter
# prontuário e laudos próprios. Usa uma conta fixa, criada no primeiro acesso.
# O domínio .interno não passa na validação de e-mail do checkout (sem DNS),
# então ninguém compra um plano com este e-mail.
ADMIN_EMAIL_PADRAO = "admin@threehealth.interno"
_admin_cliente_id: str | None = None


def admin_cliente_id() -> str | None:
    """cliente_id da conta do admin (criada se não existir). None sem banco."""
    global _admin_cliente_id
    if _admin_cliente_id is None:
        email = os.environ.get("ADMIN_PRONTUARIO_EMAIL", "").strip().lower() or ADMIN_EMAIL_PADRAO
        _admin_cliente_id = db.buscar_cliente_id_por_email(email) or db.upsert_cliente("Administrador", email)
    return _admin_cliente_id


def plan_key_from_reference(ext_ref: str | None) -> str:
    """external_reference é 'email|plano' (atual) ou só 'email' (legado)."""
    plan_key = ext_ref.split("|", 1)[1] if ext_ref and "|" in ext_ref else config.DEFAULT_PLAN
    return plan_key if plan_key in config.PLANS else config.DEFAULT_PLAN


def email_from_reference(ext_ref: str | None) -> str:
    return str(ext_ref or "").split("|", 1)[0].strip().lower()


def _to_epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("Data de plano ilegível: %r", iso)
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=config.LOCAL_TZ or timezone.utc)
    return dt.timestamp()


def plan_valid_until(plan_key: str, inicio_iso: str | None) -> float | None:
    """Validade calculada pelo pagamento (início + duração do plano).

    Só é usada quando a validade oficial (clientes.premium_expira) não pode ser
    lida — banco fora ou ambiente sem banco (testes, local).
    """
    inicio = _to_epoch(inicio_iso)
    if inicio is None:
        return None
    return inicio + config.PLANS[plan_key]["cookie_max_age"]


def find_active_plan(email: str) -> ActivePlan | None:
    """Plano que dá acesso ao e-mail: o pago (se ativo) ou o da instituição.

    Quem tem plano próprio e também é membro de uma instituição entra pelo
    plano próprio: os laudos dele não contam na franquia da instituição.
    """
    return _find_paid_plan(email) or _find_institutional_plan(email)


def _find_institutional_plan(email: str) -> ActivePlan | None:
    """Membro ativo de instituição ativa, dentro da vigência do contrato.

    O cadastro em `clientes` (senha, sessões, laudos) é criado no primeiro
    acesso: a coordenação sobe a lista, e cada aluno define a senha pelo link
    enviado ao próprio e-mail (/acesso).
    """
    vinculo = institucional.vinculo_ativo(email)
    if not vinculo:
        return None
    if not db.buscar_cliente_id_por_email(email):
        db.upsert_cliente(vinculo.get("nome") or email.split("@", 1)[0], email)
    instituicao = vinculo["instituicao"]
    return ActivePlan(
        institucional.payment_id(instituicao["id"]), institucional.PLANO, institucional.validade_epoch(instituicao)
    )


def _find_paid_plan(email: str) -> ActivePlan | None:
    """Plano ativo do e-mail: pagamento confirmado E dentro da validade do plano.

    A validade oficial é clientes.premium_expira, mantida no banco pelo trigger
    de pagamentos (soma renovações, desconta reembolsos). É a mesma fonte que a
    view clientes_premium_ativos usa, então app e relatórios não divergem.
    O cálculo pelo pagamento (plan_valid_until) fica só como fallback quando o
    banco não responde.
    """
    result = db.buscar_pagamento_confirmado_por_email(email, planos=tuple(config.PLANS))
    if not result:
        return None
    payment_id, ext_ref, *rest = result
    plan_key = plan_key_from_reference(ext_ref)

    validade = db.buscar_validade_premium(email)
    if validade is not None:
        premium, expira_iso = validade
        valid_until = _to_epoch(expira_iso)
        if not premium or valid_until is None or valid_until <= time.time():
            logger.info("Plano inativo no banco (payment_id=%s, plano=%s)", payment_id, plan_key)
            return None
        return ActivePlan(payment_id, plan_key, valid_until)

    valid_until = plan_valid_until(plan_key, rest[0] if rest else None)
    if valid_until is not None and valid_until <= time.time():
        logger.info("Plano expirado (payment_id=%s, plano=%s)", payment_id, plan_key)
        return None
    return ActivePlan(payment_id, plan_key, valid_until)


def start_premium_session(resp, *, email: str, payment_id: str, plan_key: str, valid_until: float | None = None):
    """Emite o cookie premium (até o fim do plano) e registra a sessão no banco."""
    now = time.time()
    # Com a validade oficial em mãos (renovações somadas no banco), o cookie vai
    # até ela; sem, dura um ciclo do plano.
    expires_at = valid_until if valid_until is not None else now + config.PLANS[plan_key]["cookie_max_age"]
    max_age = max(int(expires_at - now), 0)

    sessao = db.buscar_sessao_cliente(email)
    token = security.generate_premium_token(
        payment_id, email, max_age, session_version=sessao["sessao_versao"] if sessao else 0
    )
    security.set_signed_cookie(resp, security.PREMIUM_COOKIE, token, max_age)

    cliente_id = sessao["id"] if sessao else None
    db.salvar_sessao(
        cliente_id=cliente_id,
        pagamento_id=db.buscar_pagamento_id(payment_id),
        ip_address=security.get_ip(),
        user_agent=request.headers.get("User-Agent"),
    )
    g.cliente_id = cliente_id

    # A requisição começou sem cookie premium: associa o UUID do cliente assim
    # que o login dá certo. Só o UUID vai ao PostHog — nunca e-mail ou nome.
    if cliente_id:
        from web.posthog import posthog_client

        if posthog_client is not None:
            posthog_client.identify_context(str(cliente_id))
            posthog_client.capture("premium_session_started", properties={"plan_key": plan_key})
    return resp


def app_base_url() -> str:
    """URL pública do app para links enviados por e-mail.

    Nunca derivada do cabeçalho Host em produção: um Host forjado faria o link
    (com token de acesso) apontar para o domínio do atacante.
    """
    configured = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    if config.is_local_runtime():
        return request.host_url.rstrip("/")
    return ""
