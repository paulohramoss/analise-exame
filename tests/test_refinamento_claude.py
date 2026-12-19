"""
Refinamento das marcações com zoom pelo Claude (quando o Gemini está fora).

Antes só o Gemini fazia a segunda passada; sem ele, as caixas ficavam com a
primeira estimativa. Agora o Claude revê cada achado num recorte ampliado —
todos numa chamada só, com a caixa em pixels do recorte.
"""

import io
import json
from unittest.mock import MagicMock

from PIL import Image

from core import analyzer, annotations

LAUDO = """## 0. SINAIS DE ALERTA E ENCAMINHAMENTO
**Nenhum sinal de alerta identificado nas imagens analisadas.**

## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA
- **[FORTE]** Rotura do supraespinal, inserção no tubérculo maior.
- **[MODERADO]** Edema ósseo na cabeça umeral.

> **Achados descartados por evidência insuficiente:** Nenhum achado descartado.

## 4. IMPRESSÃO DE IMAGEM — HIPÓTESES
x
"""


def _png(width=1000, height=1000):
    buffer = io.BytesIO()
    Image.new("L", (width, height), 100).save(buffer, format="PNG")
    return buffer.getvalue()


def _message(payload):
    return MagicMock(content=[MagicMock(text=json.dumps(payload))], usage=None)


LOCALIZACAO = {"achados": [
    {"imagem": 1, "estrutura": "Supraespinal", "local": "inserção", "certeza": "forte", "box_2d": [400, 400, 500, 500]},
    {"imagem": 1, "estrutura": "Cabeça umeral", "local": "subcondral", "certeza": "moderado", "box_2d": [100, 600, 200, 700]},
]}


# ── Conversão pixel do recorte → imagem inteira ───────────────────────────────

def test_caixa_em_pixels_vira_escala_0_1000_do_recorte():
    boxes = annotations.parse_batch_refinement(
        '{"recortes": [{"recorte": 1, "caixa_px": [384, 384, 576, 576]}, {"recorte": 2, "caixa_px": null}]}',
        [(768, 768), (768, 768)],
    )
    assert boxes == {1: [500, 500, 750, 750], 2: None}


def test_caixa_fora_do_recorte_ou_invertida_e_descartada():
    boxes = annotations.parse_batch_refinement(
        '{"recortes": [{"recorte": 1, "caixa_px": [100, 100, 2000, 300]}, {"recorte": 2, "caixa_px": [300, 300, 100, 100]}]}',
        [(768, 768), (768, 768)],
    )
    assert boxes == {1: None, 2: None}


def test_resposta_ilegivel_nao_quebra():
    assert annotations.parse_batch_refinement("não sei", [(768, 768)]) == {}


# ── Fluxo da marcação só com o Claude ─────────────────────────────────────────

def _claude(monkeypatch, *respostas):
    client = MagicMock()
    client.messages.create.side_effect = list(respostas)
    monkeypatch.setattr(analyzer, "_make_anthropic_client", lambda *a, **k: client)
    return client


def test_sem_gemini_o_claude_refina_todas_numa_chamada(monkeypatch):
    client = _claude(
        monkeypatch,
        _message(LOCALIZACAO),
        _message({"recortes": [{"recorte": 1, "caixa_px": [384, 384, 576, 576]}, {"recorte": 2, "caixa_px": None}]}),
    )

    marcacoes, _ = analyzer._locate_findings(None, "gemini", "sk", [(_png(), "image/png")], LAUDO)

    assert client.messages.create.call_count == 2  # localização + UM refinamento em lote
    refino = client.messages.create.call_args_list[1].kwargs["messages"][0]["content"]
    assert sum(1 for parte in refino if parte["type"] == "image") == 2
    por_estrutura = {m["estrutura"]: m["box_2d"] for m in marcacoes}
    # janela [310, 310, 590, 590]; caixa local 500–750 → 450–520 na imagem inteira
    assert por_estrutura["Supraespinal"] == [450, 450, 520, 520]
    assert por_estrutura["Cabeça umeral"] == [100, 600, 200, 700]  # "null": fica a 1ª estimativa


def test_falha_no_refinamento_mantem_as_caixas_da_primeira_passada(monkeypatch):
    _claude(monkeypatch, _message(LOCALIZACAO), RuntimeError("timeout"))

    marcacoes, _ = analyzer._locate_findings(None, "gemini", "sk", [(_png(), "image/png")], LAUDO)

    assert [m["box_2d"] for m in marcacoes] == [[400, 400, 500, 500], [100, 600, 200, 700]]


def test_refinamento_desligado_faz_so_a_localizacao(monkeypatch):
    monkeypatch.setattr(analyzer, "_ANNOTATION_REFINE", False)
    client = _claude(monkeypatch, _message(LOCALIZACAO))

    analyzer._locate_findings(None, "gemini", "sk", [(_png(), "image/png")], LAUDO)

    assert client.messages.create.call_count == 1


def test_caixa_que_so_devolve_o_recorte_inteiro_nao_substitui(monkeypatch):
    _claude(
        monkeypatch,
        _message(LOCALIZACAO),
        _message({"recortes": [{"recorte": 1, "caixa_px": [0, 0, 768, 768]}]}),
    )

    marcacoes, _ = analyzer._locate_findings(None, "gemini", "sk", [(_png(), "image/png")], LAUDO)

    assert {m["estrutura"]: m["box_2d"] for m in marcacoes}["Supraespinal"] == [400, 400, 500, 500]
