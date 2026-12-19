"""
Operação só com o Claude (GEMINI_ENABLED=false).

- A chave do Gemini é ignorada sem precisar apagá-la.
- A região do exame vem da própria triagem (mesma chamada, sem custo extra):
  antes, sem Gemini, não havia detecção visual e tudo sem pista no nome do
  arquivo virava "geral" — um US transvaginal ia para o laudo ortopédico.
"""

from unittest.mock import MagicMock

import pytest

from core import analyzer
from web import config


@pytest.fixture()
def so_claude(monkeypatch):
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GEMINI_API_KEY", "chave-gemini-real")
    monkeypatch.setattr(analyzer, "_EXAM_SCREENING_ENABLED", True)
    gemini = MagicMock(side_effect=AssertionError("Gemini desligado não pode ser usado"))
    monkeypatch.setattr(analyzer, "_make_gemini_client", gemini)
    monkeypatch.setattr(analyzer, "detect_exam_type_from_image", MagicMock(side_effect=AssertionError("detecção Gemini")))
    return gemini


def _triagem_com_regiao(regiao):
    def fake(*args, detected=None, **kwargs):
        if detected is not None:
            detected["regiao"] = regiao
        return [{"model": "triagem"}]

    return fake


def test_gemini_desligado_ignora_a_chave(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "chave-gemini-real")
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    assert config.get_api_key() == ""
    monkeypatch.setenv("GEMINI_ENABLED", "true")
    assert config.get_api_key() == "chave-gemini-real"


def test_so_claude_usa_a_regiao_da_triagem(so_claude, monkeypatch):
    monkeypatch.setattr(analyzer, "screen_exam_images", _triagem_com_regiao("ombro"))
    laudo = MagicMock(return_value=("## 3. ACHADOS\n[FORTE] x", "claude-sonnet-4-6", []))
    monkeypatch.setattr(analyzer, "_produce_final_analysis", laudo)
    monkeypatch.setattr(analyzer, "_locate_findings", lambda *a, **k: ([], []))

    result = analyzer.analyze_exam_from_bytes(
        [(b"rx-ombro", "image/png")], "IMG_0001.png", "chave-gemini", anthropic_api_key="sk-ant",
    )

    assert result["exam_type"] == "ombro"
    assert laudo.call_args.args[0] is None  # sem cliente Gemini
    so_claude.assert_not_called()


def test_so_claude_desvia_pelve_feminina_para_foliculos(so_claude, monkeypatch):
    monkeypatch.setattr(analyzer, "screen_exam_images", _triagem_com_regiao("pelve_feminina"))
    structured = MagicMock(return_value={"exam_type": "folicular", "analysis": "x", "usage": []})
    monkeypatch.setattr(analyzer, "_analyze_structured_exam", structured)
    monkeypatch.setattr(analyzer, "_produce_final_analysis", MagicMock(side_effect=AssertionError("laudo ortopédico")))

    result = analyzer.analyze_exam_from_bytes(
        [(b"us-pelvico", "image/png")], "captura.png", "", anthropic_api_key="sk-ant",
    )

    assert structured.call_args.args[0] == "folicular" and result["exam_type"] == "folicular"


def test_palavra_chave_do_nome_continua_valendo(so_claude, monkeypatch):
    monkeypatch.setattr(analyzer, "screen_exam_images", _triagem_com_regiao("ombro"))
    monkeypatch.setattr(analyzer, "_produce_final_analysis", MagicMock(return_value=("laudo", "m", [])))
    monkeypatch.setattr(analyzer, "_locate_findings", lambda *a, **k: ([], []))

    result = analyzer.analyze_exam_from_bytes(
        [(b"rm-joelho-2", "image/png")], "rm_joelho_direito.png", "", anthropic_api_key="sk-ant",
    )

    assert result["exam_type"] == "joelho"


@pytest.mark.parametrize(
    ("texto", "regiao"),
    [
        ('{"imagens": [{"numero": 1, "tipo": "exame"}], "regiao": "Ombro"}', "ombro"),
        ('{"imagens": [], "regiao": "cabeça"}', None),
        ("resposta sem json", None),
        ('{"imagens": [{"numero": 1, "tipo": "exame"}]}', None),
    ],
)
def test_le_a_regiao_da_resposta_da_triagem(texto, regiao):
    assert analyzer._screened_region(texto) == regiao


def test_prompt_da_triagem_pede_a_regiao():
    assert '"regiao"' in analyzer._SCREENING_PROMPT
    assert "pelve_feminina" in analyzer._SCREENING_PROMPT
