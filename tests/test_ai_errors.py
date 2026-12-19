"""
Falhas dos provedores de IA: causa real na tela e no log.

Regressão do caso de produção (2026-12-19): Gemini respondia 402 Payment
Required e o Claude "credit balance is too low" em menos de 1 s, mas o
analyzer levantava TimeoutError("excedeu o limite de tempo") e a tela
mostrava só "Não foi possível processar o exame. Tente novamente."
"""

import io
import logging
import threading
from unittest.mock import MagicMock

import pytest

from core import ai_errors, ai_monitor, analyzer, db
from core.ai_errors import AIProvidersUnavailable
from core.logging_config import bind_trace_id, current_trace_id, unbind_trace_id
from web import presentation


class _GeminiClientError(Exception):
    """Formato do google.genai.errors.ClientError (atributo .code)."""

    def __init__(self, code, message):
        super().__init__(f"{code} {message}")
        self.code = code


class _AnthropicStatusError(Exception):
    """Formato do anthropic.APIStatusError (atributo .status_code)."""

    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


GEMINI_402 = _GeminiClientError(402, "Payment Required")
CLAUDE_SEM_CREDITO = _AnthropicStatusError(
    400, "Error code: 400 - Your credit balance is too low to access the Anthropic API."
)


# ── Classificação ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (GEMINI_402, "sem_credito"),
        (CLAUDE_SEM_CREDITO, "sem_credito"),
        (_AnthropicStatusError(401, "invalid x-api-key"), "chave_invalida"),
        (_GeminiClientError(400, "API key not valid. Please pass a valid API key."), "chave_invalida"),
        (_GeminiClientError(403, "PERMISSION_DENIED"), "permissao"),
        (_GeminiClientError(429, "RESOURCE_EXHAUSTED quota"), "limite"),
        (_AnthropicStatusError(529, "Overloaded"), "sobrecarga"),
        (TimeoutError("Claude: análise excedeu o prazo."), "tempo"),
        (RuntimeError("boom"), "desconhecido"),
    ],
)
def test_classifica_falhas_dos_provedores(exc, kind):
    assert ai_errors.classify(exc) == kind


def test_causa_mais_acionavel_vence_quando_provedores_divergem():
    exc = AIProvidersUnavailable({"Gemini": TimeoutError("lento"), "Claude": CLAUDE_SEM_CREDITO})
    assert exc.kind == "sem_credito"
    assert "Gemini: tempo" in str(exc) and "Claude: sem_credito" in str(exc)


# ── Analyzer: sem laudo de nenhum provedor ────────────────────────────────────

def _fail_fast_providers(monkeypatch):
    monkeypatch.setattr(analyzer, "_generate_with_retry", MagicMock(side_effect=GEMINI_402))
    client = MagicMock()
    client.messages.stream.side_effect = CLAUDE_SEM_CREDITO
    monkeypatch.setattr(analyzer, "_make_anthropic_client", lambda *a, **k: client)


def _produce(gemini_client):
    return analyzer._produce_final_analysis(
        gemini_client, "gemini-2.5-flash", ["parte"], "sk-ant-teste", [(b"img", "image/png")],
        "ombro", "", [], None, None,
    )


def test_dois_provedores_sem_credito_nao_viram_timeout(monkeypatch):
    _fail_fast_providers(monkeypatch)

    with pytest.raises(AIProvidersUnavailable) as info:
        _produce(gemini_client=object())

    assert info.value.kind == "sem_credito"
    assert set(info.value.causes) == {"Gemini", "Claude"}


def test_so_claude_sem_credito_mostra_a_causa(monkeypatch):
    _fail_fast_providers(monkeypatch)

    with pytest.raises(AIProvidersUnavailable) as info:
        _produce(gemini_client=None)

    assert info.value.causes == {"Claude": CLAUDE_SEM_CREDITO}


def test_log_da_falha_e_uma_linha_com_a_causa(monkeypatch, caplog):
    _fail_fast_providers(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="core.analyzer"), pytest.raises(AIProvidersUnavailable):
        _produce(gemini_client=object())

    falhas = [r for r in caplog.records if "análise falhou" in r.getMessage()]
    assert {r.getMessage().split(":")[0] for r in falhas} == {"Gemini", "Claude"}
    assert all("sem_credito" in r.getMessage() and r.exc_info is None for r in falhas)


def test_threads_herdam_o_trace_id():
    visto = {}
    token = bind_trace_id("trace-abc")
    try:
        worker = threading.Thread(target=analyzer._with_trace(lambda: visto.setdefault("id", current_trace_id())))
    finally:
        unbind_trace_id(token)
    worker.start()
    worker.join()
    assert visto["id"] == "trace-abc"


# ── Mensagem para o usuário e alerta ──────────────────────────────────────────

@pytest.fixture()
def monitor(monkeypatch):
    contadores: dict[str, int] = {}

    def incrementar(chave):
        contadores[chave] = contadores.get(chave, 0) + 1
        return contadores[chave]

    from core import cost_tracking

    monkeypatch.setattr(cost_tracking, "increment_daily_counter", incrementar)
    alertas = MagicMock()
    monkeypatch.setattr(ai_monitor, "_alertar", alertas)
    return alertas


def test_sem_credito_alerta_na_primeira_ocorrencia(monitor):
    ai_monitor.registrar_falha_provedor("sem_credito", "Claude: credit balance is too low")

    monitor.assert_called_once()
    assert monitor.call_args.args[0] == "conta_provedor"


def test_erro_passageiro_nao_alerta_na_primeira_ocorrencia(monitor):
    ai_monitor.registrar_falha_provedor("sobrecarga", "Gemini: 503")
    monitor.assert_not_called()


def test_mensagem_explica_a_causa_e_traz_codigo_do_erro(monitor, monkeypatch):
    import app as flask_app_module

    monkeypatch.setattr(presentation.config, "is_local_runtime", lambda: False)
    exc = AIProvidersUnavailable({"Gemini": GEMINI_402, "Claude": CLAUDE_SEM_CREDITO})
    with flask_app_module.app.test_request_context("/analyze"):
        from flask import g

        g.trace_id = "f62b10463e4847b1"
        message, status = presentation.ai_error_response(exc)
        g.is_admin = True
        admin_message, _ = presentation.ai_error_response(exc)

    assert status == 503
    assert "conta do provedor" in message and "código do erro: f62b1046" in message
    assert "[admin]" not in message and "credit balance" not in message
    assert "[admin]" in admin_message and "credit balance" in admin_message and "402" in admin_message


# ── Rota ──────────────────────────────────────────────────────────────────────

def test_rota_mostra_a_causa_em_vez_de_tente_novamente(client, monitor, monkeypatch):
    from web import config

    monkeypatch.setattr(config, "is_local_runtime", lambda: False)
    monkeypatch.setattr(
        analyzer, "analyze_exam_from_bytes",
        MagicMock(side_effect=AIProvidersUnavailable({"Gemini": GEMINI_402, "Claude": CLAUDE_SEM_CREDITO})),
    )
    monkeypatch.setattr(db, "salvar_analise_com_imagens", MagicMock())
    client.post("/admin/entrar", data={"key": config.get_admin_key()})

    resp = client.post(
        "/analyze",
        data={"exam_image": (io.BytesIO(b"img"), "ombro.jpg"), "privacy_consent": "accepted"},
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    html = resp.get_data(as_text=True)
    assert "conta do provedor" in html
    assert "código do erro:" in html
    assert "[admin]" in html  # admin vê o detalhe técnico
