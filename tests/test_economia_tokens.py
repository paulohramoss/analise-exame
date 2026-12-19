"""
Economia de tokens sem mudar o laudo.

- Triagem ("é exame?") com imagens reduzidas: ~1/5 dos tokens de imagem.
- Marcação dos achados só com as seções 0 e 3 do laudo, e nenhuma chamada
  quando não há achado para localizar (exame normal).
- Gemini sem crédito (402) abre o circuito: as etapas seguintes não chamam o
  Gemini à toa.
"""

import io
from unittest.mock import MagicMock

from PIL import Image

from core import analyzer, annotations

LAUDO_NORMAL = """## 0. SINAIS DE ALERTA E ENCAMINHAMENTO
**Nenhum sinal de alerta identificado nas imagens analisadas.**
Isso não exclui alterações fora das imagens enviadas.

## 1. IDENTIFICAÇÃO DO EXAME
- Modalidade: Raio-X — ombro esquerdo

## 2. ANÁLISE ESTRUTURAL — COMPARAÇÃO COM PADRÃO NORMAL
Alinhamento preservado.

## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA
Estruturas ósseas sem alterações significativas.

> **Achados descartados por evidência insuficiente:** Nenhum achado descartado.

## 4. IMPRESSÃO DE IMAGEM — HIPÓTESES
Exame dentro da normalidade.

## 6. CONDUTA, ENCAMINHAMENTO E REABILITAÇÃO
CONDUTA-LONGA-QUE-NAO-INTERESSA-A-MARCACAO
"""

LAUDO_COM_ACHADO = LAUDO_NORMAL.replace(
    "Estruturas ósseas sem alterações significativas.",
    "- **[FORTE]** Parafusos de fixação na glenoide, sem soltura.",
)


def _png(width, height):
    buffer = io.BytesIO()
    Image.new("L", (width, height), 128).save(buffer, format="PNG")
    return buffer.getvalue()


# ── Triagem com imagens reduzidas ─────────────────────────────────────────────

def test_triagem_envia_imagens_reduzidas(monkeypatch):
    enviado = {}

    def fake_generate(gemini_client, model_name, anthropic_api_key, exam_images, prompt, deadline, **kwargs):
        enviado["imagens"] = exam_images
        return '{"imagens": [{"numero": 1, "tipo": "exame"}, {"numero": 2, "tipo": "documento"}]}', None, "m"

    monkeypatch.setattr(analyzer, "_generate_structured_text", fake_generate)
    grande = _png(1568, 1200)
    pdf = (b"%PDF-1.4 conteudo", "application/pdf")

    analyzer.screen_exam_images(object(), "gemini", "sk", [(grande, "image/png"), pdf], None)

    (reduzida, mime), pdf_enviado = enviado["imagens"]
    assert mime == "image/jpeg"
    assert max(Image.open(io.BytesIO(reduzida)).size) <= analyzer._SCREENING_IMAGE_EDGE_PX
    assert pdf_enviado == pdf  # PDF segue como está


def test_imagem_pequena_nao_e_reprocessada():
    pequena = _png(400, 300)
    assert analyzer._downscaled_for_screening([(pequena, "image/png")]) == [(pequena, "image/png")]


def test_reducao_da_triagem_pode_ser_desligada(monkeypatch):
    monkeypatch.setattr(analyzer, "_SCREENING_IMAGE_EDGE_PX", 0)
    grande = [(_png(1568, 1200), "image/png")]
    assert analyzer._downscaled_for_screening(grande) is grande


# ── Marcação: só o necessário do laudo ────────────────────────────────────────

def test_trecho_da_marcacao_tem_so_alertas_e_achados():
    trecho = annotations.findings_excerpt(LAUDO_COM_ACHADO)
    assert "## 0." in trecho and "## 3." in trecho and "[FORTE]" in trecho
    assert "Achados descartados" in trecho
    assert "## 1." not in trecho and "## 4." not in trecho and "CONDUTA-LONGA" not in trecho


def test_laudo_fora_do_formato_vai_inteiro():
    texto = "Laudo livre sem cabeçalhos numerados, com [MODERADO] tendinopatia."
    assert annotations.findings_excerpt(texto) == texto


def test_quando_ha_ou_nao_algo_para_marcar():
    assert not annotations.has_localizable_findings(annotations.findings_excerpt(LAUDO_NORMAL))
    assert annotations.has_localizable_findings(annotations.findings_excerpt(LAUDO_COM_ACHADO))
    com_descartado = LAUDO_NORMAL.replace(
        "Nenhum achado descartado.", "possível edema subcondral descartado por artefato."
    )
    assert annotations.has_localizable_findings(annotations.findings_excerpt(com_descartado))
    sem_linha_padrao = LAUDO_NORMAL.replace("> **Achados descartados por evidência insuficiente:** Nenhum achado descartado.", "")
    assert annotations.has_localizable_findings(annotations.findings_excerpt(sem_linha_padrao))


def test_exame_normal_nao_paga_a_chamada_de_marcacao(monkeypatch):
    gerar = MagicMock(side_effect=AssertionError("não deveria chamar o Gemini"))
    claude = MagicMock(side_effect=AssertionError("não deveria chamar o Claude"))
    monkeypatch.setattr(analyzer, "_generate_with_retry", gerar)
    monkeypatch.setattr(analyzer, "_make_anthropic_client", claude)

    marcacoes, uso = analyzer._locate_findings(object(), "gemini", "sk", [(_png(800, 600), "image/png")], LAUDO_NORMAL)

    assert (marcacoes, uso) == ([], [])


def test_prompt_da_marcacao_nao_leva_as_secoes_4_a_6(monkeypatch):
    client = MagicMock()
    client.messages.create.return_value = MagicMock(content=[MagicMock(text='{"achados": []}')], usage=None)
    monkeypatch.setattr(analyzer, "_make_anthropic_client", lambda *a, **k: client)

    analyzer._locate_findings(None, "gemini", "sk", [(_png(800, 600), "image/png")], LAUDO_COM_ACHADO)

    prompt = client.messages.create.call_args.kwargs["messages"][0]["content"][-1]["text"]
    assert "[FORTE] Parafusos" in prompt or "**[FORTE]** Parafusos" in prompt
    assert "CONDUTA-LONGA" not in prompt


# ── Gemini sem crédito abre o circuito ────────────────────────────────────────

class _ClientError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code} {message}")
        self.code = code


def test_gemini_sem_credito_abre_o_circuito(monkeypatch):
    monkeypatch.setattr(analyzer, "_gemini_circuit_open_until", 0.0)
    client = MagicMock()
    client.models.generate_content.side_effect = _ClientError(402, "Payment Required")

    try:
        analyzer._generate_with_retry(client, "gemini-2.5-flash", ["x"])
    except _ClientError:
        pass

    assert analyzer._gemini_circuit_is_open()
    assert client.models.generate_content.call_count == 1  # sem retry nem modelo reserva
    monkeypatch.setattr(analyzer, "_gemini_circuit_open_until", 0.0)


def test_erro_passageiro_nao_abre_o_circuito(monkeypatch):
    monkeypatch.setattr(analyzer, "_gemini_circuit_open_until", 0.0)
    assert not analyzer._is_gemini_unusable(_ClientError(503, "UNAVAILABLE"))
    assert not analyzer._is_gemini_unusable(_ClientError(429, "RESOURCE_EXHAUSTED"))
    assert analyzer._is_gemini_unusable(_ClientError(400, "API key not valid"))
