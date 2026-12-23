"""A resposta inteira cabe no orçamento (90 s): laudo, marcações e referências."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from core import analyzer
from core.env import configured, is_placeholder


def test_env_example_values_count_as_not_configured():
    assert is_placeholder("sua_chave_gemini_aqui")
    assert is_placeholder("https://SEU-PROJETO.supabase.co")
    assert configured("  sua_service_role_key ") == ""
    assert configured("AIzaSyRealKey") == "AIzaSyRealKey"
    assert configured("https://tjbiitmextikphjhzfcf.supabase.co").endswith(".supabase.co")


def test_partial_laudo_cuts_at_last_paragraph_and_warns():
    body = "## 1. ACHADOS\n" + "texto do laudo. " * 120 + "\n\n## 2. CONCLUSÃO\nconclusão pela met"
    partial = analyzer._partial_laudo(body)
    assert "conclusão pela met" not in partial
    assert partial.endswith(analyzer._DEADLINE_NOTICE)
    assert analyzer._partial_laudo("curto demais") is None


class _FakeStream:
    """Stream do Claude que nunca termina a tempo: o relógio avança a cada trecho."""

    def __init__(self, clock, chunks):
        self._clock, self._chunks = clock, chunks
        self.current_message_snapshot = SimpleNamespace(usage=SimpleNamespace(input_tokens=900, output_tokens=1))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        for chunk in self._chunks:
            self._clock[0] += 10
            yield chunk


def _claude_only(monkeypatch, chunks, keep_partial):
    clock = [0.0]
    monkeypatch.setattr(analyzer.time, "monotonic", lambda: clock[0])
    client = MagicMock()
    client.messages.stream.return_value = _FakeStream(clock, chunks)
    monkeypatch.setattr(analyzer, "_make_anthropic_client", lambda *a, **k: client)
    monkeypatch.setattr(analyzer, "_build_claude_content", lambda *a, **k: [])
    return analyzer._analyze_with_claude(
        "key", [], "joelho", "", [], stop_at=lambda: 35.0, keep_partial=keep_partial,
    )


def test_claude_only_returns_partial_laudo_at_deadline(monkeypatch):
    paragraph = "achado relevante descrito em detalhe. " * 20 + "\n\n"
    text, usage = _claude_only(monkeypatch, [paragraph] * 6, keep_partial=True)
    assert text.endswith(analyzer._DEADLINE_NOTICE)
    assert usage["input_tokens"] == 900
    assert usage["output_tokens"] > 1  # estimado pelo texto recebido


def test_dual_mode_still_drops_late_claude(monkeypatch):
    paragraph = "achado relevante descrito em detalhe. " * 20 + "\n\n"
    assert _claude_only(monkeypatch, [paragraph] * 6, keep_partial=False) is None


def test_annotations_are_skipped_without_time_and_partial_is_not_cached(monkeypatch):
    monkeypatch.setattr(analyzer, "_ANNOTATIONS_ENABLED", True)
    monkeypatch.setattr(analyzer, "get_reference_images_as_bytes", lambda exam_type: [])
    monkeypatch.setattr(analyzer, "_process_image_bytes", lambda raw: (raw, "image/jpeg"))
    monkeypatch.setattr(analyzer, "_format_validated_case_reference", lambda case: None)
    monkeypatch.setattr(analyzer.db, "buscar_caso_validado_referencia", lambda t: None)
    clock = [1000.0]
    monkeypatch.setattr(analyzer.time, "monotonic", lambda: clock[0])

    def _slow_laudo(*args, **kwargs):
        # Só Claude (chave do Gemini de exemplo): laudo terminou a 1 s do prazo desse modo.
        clock[0] += analyzer._CLAUDE_ONLY_BUDGET_SECONDS - analyzer._RESPONSE_MARGIN_SECONDS - 1
        return "laudo" + analyzer._DEADLINE_NOTICE, analyzer._CLAUDE_MODEL, []

    monkeypatch.setattr(analyzer, "_produce_final_analysis", _slow_laudo)
    locate = MagicMock()
    monkeypatch.setattr(analyzer, "_locate_findings", locate)
    store = MagicMock()
    monkeypatch.setattr(analyzer, "_store_cached_analysis", store)

    result = analyzer.analyze_exam_from_bytes(
        (b"rm", "image/jpeg"), "joelho.jpg", api_key="sua_chave_gemini_aqui", anthropic_api_key="sk-ant-real",
    )

    assert result["success"] is True
    locate.assert_not_called()
    store.assert_not_called()


def _deadline_passado_ao_laudo(monkeypatch, api_key):
    monkeypatch.setattr(analyzer, "get_reference_images_as_bytes", lambda exam_type: [])
    monkeypatch.setattr(analyzer, "_process_image_bytes", lambda raw: (raw, "image/jpeg"))
    monkeypatch.setattr(analyzer, "_format_validated_case_reference", lambda case: None)
    monkeypatch.setattr(analyzer.db, "buscar_caso_validado_referencia", lambda t: None)
    monkeypatch.setattr(analyzer, "_EXAM_SCREENING_ENABLED", False)
    monkeypatch.setattr(analyzer, "_ANNOTATIONS_ENABLED", False)
    monkeypatch.setattr(analyzer, "_make_gemini_client", lambda *a, **k: object())
    monkeypatch.setattr(analyzer, "_build_content_parts", lambda *a, **k: ([], 0))
    monkeypatch.setattr(analyzer, "detect_exam_type_from_image", lambda *a, **k: None)
    monkeypatch.setattr(analyzer.time, "monotonic", lambda: 1000.0)
    produce = MagicMock(return_value=("laudo completo", "m", []))
    monkeypatch.setattr(analyzer, "_produce_final_analysis", produce)
    analyzer.analyze_exam_from_bytes((b"rm-" + api_key.encode(), "image/jpeg"), "joelho.jpg",
                                     api_key=api_key, anthropic_api_key="sk-ant-real")
    return produce.call_args.args[8] - 1000.0  # deadline


def test_so_com_o_claude_o_laudo_tem_orcamento_maior(monkeypatch):
    """Sem outro provedor, cortar por tempo entregava "Laudo resumido" na seção 6."""
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    prazo = _deadline_passado_ao_laudo(monkeypatch, "chave-gemini")
    assert prazo == analyzer._CLAUDE_ONLY_BUDGET_SECONDS - analyzer._RESPONSE_MARGIN_SECONDS
    assert prazo > analyzer._ANALYSIS_BUDGET_SECONDS


def test_com_gemini_o_orcamento_continua_o_mesmo(monkeypatch):
    monkeypatch.setenv("GEMINI_ENABLED", "true")
    monkeypatch.setattr(analyzer, "_gemini_circuit_is_open", lambda: False)
    prazo = _deadline_passado_ao_laudo(monkeypatch, "chave-gemini-real")
    assert prazo == analyzer._ANALYSIS_BUDGET_SECONDS - analyzer._RESPONSE_MARGIN_SECONDS


def test_limites_cobrem_o_laudo_so_com_o_claude():
    import json
    from pathlib import Path

    from core import jobs

    assert analyzer._CLAUDE_ANALYSIS_MAX_TOKENS >= 8000
    assert jobs._JOB_TIMEOUT_SECONDS > analyzer._CLAUDE_ONLY_BUDGET_SECONDS + 120  # + marcação, raciocínio, tradução
    vercel = json.loads((Path(__file__).resolve().parents[1] / "vercel.json").read_text())
    assert vercel["functions"]["api/index.py"]["maxDuration"] >= analyzer._CLAUDE_ONLY_BUDGET_SECONDS + 60
