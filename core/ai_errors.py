"""
Classificação das falhas dos provedores de IA (Gemini, Claude).

Antes, quando os dois provedores falhavam, o analyzer levantava
`TimeoutError("excedeu o limite de tempo")` mesmo com os dois recusando em
menos de 1 s (ex.: conta sem crédito) — e a tela mostrava "Tente novamente".
Aqui a causa real vira um tipo estável, usado em:
- mensagem para o usuário (site, trial, API e fila: mesmo texto);
- log de uma linha legível no Vercel (o traceback longo chega truncado);
- alerta imediato quando é problema de conta (sem crédito / chave inválida),
  porque aí todas as análises falham até alguém agir.
"""

from __future__ import annotations

# Do mais acionável ao menos: com causas diferentes por provedor, a mensagem
# fala da primeira desta lista.
KINDS = ("sem_credito", "chave_invalida", "permissao", "limite", "sobrecarga", "tempo", "desconhecido")

# Problemas de conta: não passam sozinhos, nenhuma análise funciona até corrigir.
ACCOUNT_KINDS = {"sem_credito", "chave_invalida", "permissao"}

_MESSAGES = {
    "sem_credito": (
        "O serviço de IA está indisponível no momento por um problema na conta do provedor. "
        "A equipe já foi avisada; tente novamente mais tarde.",
        503,
    ),
    "chave_invalida": ("Serviço de análise temporariamente indisponível. A equipe já foi notificada.", 503),
    "permissao": ("Erro de permissão na API de IA. A equipe já foi notificada.", 503),
    "limite": ("Limite de requisições atingido. Aguarde alguns instantes e tente novamente.", 429),
    "sobrecarga": (
        "O serviço de IA está temporariamente sobrecarregado. Aguarde alguns segundos e tente novamente.",
        503,
    ),
    "tempo": (
        "A análise demorou mais que o limite e foi interrompida. Tente novamente; "
        "se continuar, envie menos imagens por vez.",
        504,
    ),
    "desconhecido": ("Não foi possível processar o exame. Tente novamente.", 500),
}


def _status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def classify(exc: BaseException) -> str:
    """Tipo da falha (um de KINDS) a partir da exceção do SDK ou do texto dela."""
    kind = getattr(exc, "kind", None)
    if kind in KINDS:
        return kind
    text = str(exc).lower()
    code = _status_code(exc)
    if (
        code == 402
        or "credit balance" in text
        or "payment required" in text
        or "billing" in text
        or "insufficient_quota" in text
        or "prepayment" in text
    ):
        return "sem_credito"
    if (
        code == 401
        or "api key not valid" in text
        or "invalid api key" in text
        or "api_key_invalid" in text
        or "invalid x-api-key" in text
        or "authentication_error" in text
    ):
        return "chave_invalida"
    if code == 403 or "permission_denied" in text or "permission denied" in text:
        return "permissao"
    if code == 429 or "quota" in text or "rate limit" in text or "resource_exhausted" in text:
        return "limite"
    if code in (500, 502, 503, 529) or "unavailable" in text or "overloaded" in text:
        return "sobrecarga"
    if isinstance(exc, TimeoutError) or "timed out" in text or "timeout" in text or "deadline" in text:
        return "tempo"
    if code == 404 or "not found" in text:
        return "sobrecarga"  # modelo fora do ar/renomeado: para o usuário, indisponibilidade temporária
    return "desconhecido"


def describe(exc: BaseException, limit: int = 220) -> str:
    """Uma linha para log/admin: tipo, classe e mensagem curta (sem quebras de linha)."""
    text = " ".join(str(exc).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return f"{classify(exc)} · {type(exc).__name__}: {text}" if text else f"{classify(exc)} · {type(exc).__name__}"


class AIProvidersUnavailable(RuntimeError):
    """Nenhum provedor gerou o laudo. `causes` = {"Gemini": exc, "Claude": exc}."""

    def __init__(self, causes: dict[str, BaseException]):
        self.causes = dict(causes)
        kinds = [classify(e) for e in self.causes.values()] or ["desconhecido"]
        self.kind = min(kinds, key=KINDS.index)
        detalhe = "; ".join(f"{provider}: {describe(e)}" for provider, e in self.causes.items())
        super().__init__(f"Nenhum provedor de IA gerou o laudo — {detalhe or 'sem detalhe'}")

    def technical_detail(self) -> str:
        return "; ".join(f"{provider}: {describe(e, 140)}" for provider, e in self.causes.items())


def user_message(exc: BaseException, *, trace_id: str | None = None, is_admin: bool = False) -> tuple[str, int]:
    """(mensagem, status HTTP) para o usuário.

    Sempre com o código do erro (início do trace_id) para o suporte achar o log;
    admins veem também o detalhe técnico de cada provedor.
    """
    kind = classify(exc)
    message, status = _MESSAGES[kind]
    if is_admin:
        detail = exc.technical_detail() if isinstance(exc, AIProvidersUnavailable) else describe(exc, 160)
        message = f"{message} [admin] {detail}"
    if trace_id:
        message = f"{message} (código do erro: {trace_id[:8]})"
    return message, status
