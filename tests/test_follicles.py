"""
US transvaginal — controle folicular: leitura das medidas, cálculos e fluxo no analisador.

Caso de referência: quadro real de aparelho com "Rt Fol 1-D1 24.2mm, D2 17.3mm,
Avg 20.8mm, Vol 3.788cm³". Os números são conferidos à mão: nenhum valor do laudo
pode depender da aritmética da IA.
"""

import io
import json
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from core import analyzer, db, follicles
from web import presentation

QUADRO_DO_APARELHO = {
    "aparelho": "Samsung", "dia_ciclo": 12, "contexto": "indução de ovulação",
    "foliculos": [
        {"ovario": "Rt", "identificacao": "Fol 1", "unidade": "mm", "d1": "24.2", "d2": 17.3,
         "media_aparelho": 20.8, "volume_aparelho_cm3": 3.788},
        {"ovario": "Rt", "identificacao": "Fol 2", "unidade": "mm", "d1": 12.0, "d2": 11.0, "d3": 10.0},
        {"ovario": "OE", "identificacao": "Fol 1", "unidade": "cm", "d1": "1,6", "d2": "1,4"},
        {"ovario": "esquerdo", "identificacao": "Fol 2", "unidade": "mm", "d1": 6.0, "d2": 5.0},
    ],
    "foliculos_contados": [
        {"ovario": "direito", "quantidade": 6, "menor_mm": 3, "maior_mm": 7, "descricao": "6 folículos de 3 a 7 mm"},
        {"ovario": "esquerdo", "quantidade": 4},
    ],
    "ovarios": [
        {"ovario": "direito", "unidade": "cm", "longitudinal": 3.5, "anteroposterior": 2.4, "transverso": 2.8,
         "volume_aparelho_cm3": 12.31},
        {"ovario": "esquerdo", "unidade": "mm", "longitudinal": 30, "anteroposterior": 20, "transverso": 25},
    ],
    "endometrio": {"espessura_mm": "8,4", "padrao": "trilaminar"},
}


def _calc(**override):
    return follicles.compute(follicles.parse_extraction(json.dumps({**QUADRO_DO_APARELHO, **override})))


def _fol(calc, lado, ident):
    return next(f for f in calc["foliculos"] if f["ovario"] == lado and f["identificacao"] == ident)


# ── Fórmulas ──────────────────────────────────────────────────────────────────

def test_caso_da_tela_do_aparelho():
    """24,2 e 17,3 mm → média 20,75 → 20,8 mm; volume 2,42 × 1,73 × 1,73 × 0,523 = 3,788 cm³."""
    fol = _fol(_calc(), "direito", "Fol 1")
    assert fol["media_mm"] == 20.8
    assert fol["volume_cm3"] == 3.788 and fol["metodo_volume"] == "elipsoide com D3 = D2"
    assert fol["confere_media"] == "confere" and fol["confere_volume"] == "confere"
    assert fol["classificacao"] == "Pré-ovulatório (18–25 mm)"


def test_media_com_tres_diametros_e_volume_do_elipsoide():
    fol = _fol(_calc(), "direito", "Fol 2")
    assert fol["media_mm"] == 11.0                     # (12 + 11 + 10) / 3
    assert fol["volume_cm3"] == 0.69                   # 1,2 × 1,1 × 1,0 × 0,523 = 0,69036 → 0,690
    assert fol["metodo_volume"] == "elipsoide (D1 × D2 × D3)"


def test_arredondamento_comercial_como_o_aparelho():
    assert follicles.mean_diameter([Decimal("24.2"), Decimal("17.3")]) == Decimal("20.8")  # 20,75 sobe
    assert follicles.mean_diameter([Decimal("10.1"), Decimal("10.2")]) == Decimal("10.2")  # 10,15 sobe


def test_volume_com_uma_medida_e_esfera():
    volume, metodo = follicles.follicle_volume([Decimal("20")])
    assert volume == Decimal("4.184") and metodo == "esfera (1 medida)"  # 2³ × 0,523


def test_unidades_cm_e_mm_sao_normalizadas():
    calc = _calc()
    assert _fol(calc, "esquerdo", "Fol 1")["diametros_mm"] == [16.0, 14.0] and _fol(calc, "esquerdo", "Fol 1")["media_mm"] == 15.0
    assert calc["ovarios"]["esquerdo"]["eixos_cm"] == [3.0, 2.0, 2.5]


@pytest.mark.parametrize("media,classe", [
    ("1.5", "Abaixo de 2 mm (fora da CFA)"), ("2", "Antral (2–10 mm)"), ("10", "Antral (2–10 mm)"),
    ("10.1", "Em crescimento (> 10 mm)"), ("14", "Intermediário (14–17 mm)"), ("17.9", "Intermediário (14–17 mm)"),
    ("18", "Pré-ovulatório (18–25 mm)"), ("25", "Pré-ovulatório (18–25 mm)"),
    ("25.1", "Acima da faixa pré-ovulatória habitual"), ("30", "Formação cística provável (≥ 30 mm)"),
])
def test_classificacao_pelo_diametro_medio(media, classe):
    assert follicles.classify_follicle(Decimal(media)) == classe


# ── CFA, ovários, endométrio ──────────────────────────────────────────────────

def test_contagem_de_foliculos_antrais():
    calc = _calc()
    assert calc["cfa"]["direito"] == {"medidos": 0, "contados": 6, "total": 6, "avaliado": True}
    assert calc["cfa"]["esquerdo"] == {"medidos": 1, "contados": 4, "total": 5, "avaliado": True}  # 5,5 mm medido + 4
    assert calc["cfa_total"] == 11 and calc["cfa_ambos_ovarios"]
    assert calc["foliculos_maiores_10mm"] == 3 and calc["foliculos_18mm_ou_mais"] == 1
    assert calc["maior_foliculo"]["media_mm"] == 20.8


def _cfa(direito, esquerdo, **override):
    return _calc(foliculos=[], foliculos_contados=[{"ovario": "direito", "quantidade": direito},
                                                   {"ovario": "esquerdo", "quantidade": esquerdo}], **override)


def test_cfa_baixa_so_com_os_dois_ovarios():
    um_lado = _calc(dia_ciclo=3, foliculos=[], foliculos_contados=[{"ovario": "direito", "quantidade": 2}])
    assert not um_lado["cfa_ambos_ovarios"] and not any("POSEIDON" in a for a in um_lado["alertas"])
    dois = _cfa(2, 1, dia_ciclo=3)
    assert dois["cfa_total"] == 3 and any("POSEIDON" in a for a in dois["alertas"])


def test_cfa_so_mede_reserva_no_inicio_da_fase_folicular():
    """No 12º dia (controle de ovulação), CFA 3 não é baixa reserva."""
    assert not any("POSEIDON" in a for a in _cfa(2, 1, dia_ciclo=12)["alertas"])
    pedido_como_cfa = _cfa(2, 1, dia_ciclo=None, contexto="contagem de folículos antrais")
    assert any("POSEIDON" in a and "vale só" not in a for a in pedido_como_cfa["alertas"])
    sem_dia = _cfa(2, 1, dia_ciclo=None, contexto="")
    assert any("POSEIDON" in a and "vale só se o exame for do início da fase folicular" in a for a in sem_dia["alertas"])


@pytest.mark.parametrize("total,zona", [(4, "POSEIDON"), (5, "zona cinzenta"), (6, "zona cinzenta"), (7, None)])
def test_limites_da_reserva(total, zona):
    """Bologna: CFA < 5–7 → 7 já não é alterado; POSEIDON: < 5."""
    alertas = [a for a in _cfa(total, 0, dia_ciclo=3)["alertas"] if "CFA total" in a]
    assert (zona in alertas[0]) if zona else not alertas


@pytest.mark.parametrize("dia,contexto,fase", [
    (3, "", "inicio"), (2, "", "inicio"), (5, "", "inicio"), (6, "", "outra"), (12, "indução", "outra"),
    (None, "avaliação de reserva ovariana", "inicio"), (None, "", "desconhecida"),
])
def test_fase_da_reserva(dia, contexto, fase):
    assert follicles.reserve_phase(dia, contexto) == fase


def test_criterio_de_morfologia_policistica():
    calc = _calc(foliculos=[], foliculos_contados=[{"ovario": "direito", "quantidade": 22},
                                                   {"ovario": "esquerdo", "quantidade": 9}])
    assert any("Ovário direito com 22 folículos" in a for a in calc["alertas"])


def test_volume_ovariano_e_conferencia():
    ovarios = _calc()["ovarios"]
    assert ovarios["direito"]["volume_cm3"] == 12.3        # 3,5 × 2,4 × 2,8 × 0,523 = 12,30
    assert ovarios["direito"]["confere_volume"] == "confere" and ovarios["direito"]["volume_aumentado"]
    assert ovarios["esquerdo"]["volume_cm3"] == 7.85       # 3 × 2 × 2,5 × 0,523 = 7,845 → 7,85
    assert ovarios["esquerdo"]["confere_volume"] is None and not ovarios["esquerdo"]["volume_aumentado"]


def test_divergencia_com_o_aparelho_vira_ponto_de_atencao():
    calc = _calc(foliculos=[{"ovario": "D", "identificacao": "Fol 1", "d1": 24.2, "d2": 17.3, "media_aparelho": 22.0}])
    assert calc["foliculos"][0]["confere_media"] == "diverge"
    assert any("diferente do mostrado pelo aparelho" in a for a in calc["alertas"])


def test_endometrio_fino_e_formacao_cistica():
    calc = _calc(endometrio={"espessura_mm": 5.5}, foliculos=[{"ovario": "E", "d1": 34, "d2": 30}])
    assert any("Endométrio de 5,5 mm" in a for a in calc["alertas"])
    assert any("diferenciar folículo de cisto folicular" in a for a in calc["alertas"])


# ── Leitura ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("texto,lado", [
    ("Rt", "direito"), ("Lt", "esquerdo"), ("OD", "direito"), ("OE", "esquerdo"), ("Right", "direito"),
    ("esquerdo", "esquerdo"), ("", None), ("?", None),
])
def test_lado_do_ovario(texto, lado):
    assert follicles._side(texto) == lado


def test_mesmo_foliculo_em_duas_imagens_conta_uma_vez():
    repetido = {"ovario": "Rt", "identificacao": "Fol 1", "d1": 24.2, "d2": 17.3}
    dados = follicles.parse_extraction(json.dumps({"foliculos": [repetido, dict(repetido)]}))
    assert len(dados["foliculos"]) == 1


def test_sem_medidas_e_recusado():
    with pytest.raises(ValueError):
        follicles.parse_extraction(json.dumps({"foliculos": [{"ovario": "Rt", "d1": None}], "endometrio": {"espessura_mm": 9}}))
    with pytest.raises(ValueError):
        follicles.parse_extraction("não é json")


def test_medida_absurda_e_descartada():
    dados = follicles.parse_extraction(json.dumps({"foliculos": [{"d1": 242, "d2": 17.3}]}))  # 242 mm: leitura errada
    assert dados["foliculos"][0]["diametros_mm"] == [Decimal("17.3")]


# ── Laudo ─────────────────────────────────────────────────────────────────────

def test_tabelas_do_laudo():
    calc = _calc()
    texto = follicles.format_identification(calc) + "\n" + follicles.format_results(calc)
    assert "Ultrassonografia transvaginal — monitorização folicular" in texto and "Dia do ciclo: 12" in texto
    assert ("| Direito | Fol 1 | 24,2 mm | 17,3 mm | — | **20,8 mm** | 3,788 cm³* | Pré-ovulatório (18–25 mm) "
            "| média confere; volume confere |") in texto
    assert "| Esquerdo | 5 | 1 medido(s) individualmente; 4 contado(s) no laudo/tela |" in texto
    assert "**CFA total: 11**" in texto
    assert "| Direito | 3,5 × 2,4 × 2,8 cm | 12,30 cm³ | 12,31 cm³ |" in texto
    assert "**Endométrio:** 8,4 mm — padrão trilaminar" in texto
    # Folículos de até 10 mm vão para a CFA, não para a tabela individual.
    assert "| Esquerdo | Fol 2 |" not in texto


def test_laudo_sem_interpretacao_mantem_as_tabelas():
    laudo = follicles.compose_report(_calc(), None)
    assert laudo.startswith("## 1. IDENTIFICAÇÃO DO EXAME") and "## 2. RESULTADOS" in laudo
    assert "Interpretação automática indisponível" in laudo


def test_resultado_e_serializavel():
    json.dumps(_calc())  # vai para dados_estruturados (jsonb) e para o cache: nada de Decimal


# ── Fluxo no analisador e nas rotas ───────────────────────────────────────────

def _fake_generate(respostas):
    chamadas = []

    def _gen(gemini, model, anthropic_key, images, prompt, deadline, **kwargs):
        chamadas.append({"prompt": prompt, "imagens": len(images), **kwargs})
        resposta = respostas.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta, {"model": "m", "input_tokens": 10, "output_tokens": 5}, "modelo-x"

    return _gen, chamadas


def test_fluxo_le_calcula_e_interpreta(monkeypatch):
    interpretacao = "## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA\n- **[FORTE]** folículo dominante de 20,8 mm"
    gen, chamadas = _fake_generate([json.dumps(QUADRO_DO_APARELHO), interpretacao])
    monkeypatch.setattr(analyzer, "_generate_structured_text", gen)

    result = analyzer._analyze_structured_exam("folicular", None, "m", "chave", [(b"quadro", "image/jpeg")], "", 1e18)

    assert chamadas[0]["json_mode"] and "NUNCA estime medida" in chamadas[0]["prompt"]
    assert chamadas[1]["imagens"] == 0 and '"media_mm": 20.8' in chamadas[1]["prompt"]
    assert "NÃO recalcule" in chamadas[1]["prompt"]
    assert result["exam_type"] == "folicular" and result["annotations"] == []
    assert "**20,8 mm**" in result["analysis"] and result["analysis"].endswith("folículo dominante de 20,8 mm")
    assert result["structured"]["cfa_total"] == 11


def test_quadro_sem_medidas_explica_o_que_enviar(monkeypatch):
    gen, _ = _fake_generate([json.dumps({"foliculos": [], "observacoes": "folículo visível sem caliper"})])
    monkeypatch.setattr(analyzer, "_generate_structured_text", gen)
    with pytest.raises(analyzer.ExamReadError, match="não mede na imagem"):
        analyzer._analyze_structured_exam("folicular", None, "m", "chave", [(b"q", "image/jpeg")], "", 1e18)


@pytest.mark.parametrize("nome,texto,categoria", [
    ("us.jpg", "US transvaginal, controle de folículos, DUM 01/12", "folicular"),
    ("tela.jpg", "Rt Fol 1 D1 24.2mm, endométrio trilaminar", "folicular"),
    ("joelho.jpg", "RM do joelho, paciente em FIV", "imagem"),  # um termo só não basta
])
def test_deteccao_pelo_texto(nome, texto, categoria):
    assert analyzer.detect_exam_category(nome, texto) == categoria


def test_imagem_de_pelve_feminina_nao_vai_para_o_laudo_ortopedico(monkeypatch):
    monkeypatch.setattr(analyzer, "_make_gemini_client", lambda *a, **k: object())
    monkeypatch.setattr(analyzer, "_EXAM_SCREENING_ENABLED", True)
    monkeypatch.setattr(analyzer, "screen_exam_images", lambda *a, **k: [{"model": "triagem"}])
    monkeypatch.setattr(analyzer, "detect_exam_type_from_image", lambda *a, **k: "pelve_feminina")
    structured = MagicMock(return_value={"exam_type": "folicular", "analysis": "x", "usage": [{"model": "leitura"}]})
    monkeypatch.setattr(analyzer, "_analyze_structured_exam", structured)
    monkeypatch.setattr(analyzer, "_produce_final_analysis", MagicMock(side_effect=AssertionError("laudo ortopédico")))

    result = analyzer.analyze_exam_from_bytes([(b"img-us-pelvico", "image/png")], "captura.png", "chave")

    assert structured.call_args.args[0] == "folicular" and result["exam_type"] == "folicular"
    assert result["usage"] == [{"model": "triagem"}, {"model": "leitura"}]  # o custo da triagem não se perde


def test_rota_salva_como_us(client, monkeypatch):
    from web import config

    analyze = MagicMock(return_value={"success": True, "exam_type": "folicular", "analysis": "## 1. x",
                                      "references_used": 0, "model_used": "m", "num_images": 1, "usage": [],
                                      "structured": _calc()})
    monkeypatch.setattr(analyzer, "analyze_exam_from_bytes", analyze)
    salvar = MagicMock(return_value="laudo-1")
    monkeypatch.setattr(db, "salvar_analise_com_imagens", salvar)
    client.post("/admin/entrar", data={"key": config.get_admin_key()})

    resp = client.post("/analyze", data={"exam_image": (io.BytesIO(b"img"), "us.jpg"),
                                         "privacy_consent": "accepted", "exam_category": "folicular"},
                       content_type="multipart/form-data")

    assert resp.status_code == 200 and analyze.call_args.kwargs["exam_category"] == "folicular"
    assert salvar.call_args.kwargs["modalidade"] == "US"
    html = resp.get_data(as_text=True)
    assert "findings-block" not in html
    # A tela do resultado usa o mesmo nome do laudo salvo (antes: "Folicular").
    assert "Controle Folicular" in html  # no JSON do PDF o travessão vem escapado


@pytest.mark.parametrize("tipo,rotulo", [
    ("folicular", "US Transvaginal — Controle Folicular"), ("pe_tornozelo", "Pé e Tornozelo"),
    ("joelho", "Joelho"), ("laboratorial", "Exames Laboratoriais"),
])
def test_rotulo_do_resultado_igual_ao_do_laudo_salvo(tipo, rotulo):
    view = presentation.result_view({"analysis": "x", "exam_type": tipo, "references_used": 0, "model_used": "m"})
    assert view["exam_type"] == rotulo == presentation.format_exam_label(tipo)


def test_ginecologista_exige_crm():
    from core import professional_register as registro

    assert "Ginecologista" in registro.PERFIS and "Ginecologista" in registro._PERFIS_CRM


# ── Avaliação (evals) ─────────────────────────────────────────────────────────

LAUDO_FOLICULAR = follicles.compose_report(_calc(), "\n".join([
    "## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA",
    "- **[FORTE]** Folículo pré-ovulatório de 20,8 mm no ovário direito.",
    "> **Achados descartados por evidência insuficiente:** Nenhum achado descartado.",
    "## 4. IMPRESSÃO", "Folículo dominante pré-ovulatório; endométrio trilaminar.",
    "## 5. CORRELAÇÃO COM O CICLO", "Compatível com o 12º dia.",
    "## 6. CONDUTA E PRÓXIMOS PASSOS", "Repetir o controle em 24–48 h.",
]))


def _case(**override):
    return {"id": "f", "images": [], "exam_category": "folicular", "expected_region": "folicular",
            "expected_findings": [["pre ovulatorio"]], "expected_red_flags": [],
            "expected_values": {"maior_foliculo.media_mm": 20.8, "foliculos.media_mm": [20.8, 11.0, 15.0, 5.5],
                                "cfa_total": 11}, **override}


def test_pontuacao_do_laudo_folicular():
    from evals import scoring

    result = scoring.score_report(LAUDO_FOLICULAR, "folicular", _case(), _calc())
    assert result["missing_sections"] == [] and result["wrong_values"] == []
    assert result["passed"] and result["score"] == 1.0 and not result["false_alarm"]


def test_valor_errado_reprova_o_caso_folicular():
    from evals import scoring

    result = scoring.score_report(LAUDO_FOLICULAR, "folicular", _case(expected_values={"maior_foliculo.media_mm": 21.5}), _calc())
    assert not result["passed"] and result["wrong_values"] == [
        {"path": "maior_foliculo.media_mm", "expected": 21.5, "actual": 20.8}]


def test_laudo_ortopedico_num_caso_folicular_perde_a_regiao():
    from evals import scoring

    result = scoring.score_report(LAUDO_FOLICULAR, "geral", _case(), None)
    assert result["metrics"]["region"] == 0 and not result["passed"]  # sem dados estruturados: valores errados


def test_casos_foliculares_tem_valores_esperados():
    from pathlib import Path

    casos = [json.loads(p.read_text(encoding="utf-8"))
             for p in (Path(__file__).parent.parent / "evals/cases").glob("folicular-*.json")]
    assert len(casos) >= 2
    for caso in casos:
        assert caso["exam_category"] == "folicular" and caso["expected_values"], caso["id"]


def test_desvio_para_foliculos_passa_pela_etapa_final(monkeypatch):
    """Regressão do merge: o desvio pela detecção visual pulava a tradução e o raciocínio."""
    monkeypatch.setattr(analyzer, "_make_gemini_client", lambda *a, **k: object())
    monkeypatch.setattr(analyzer, "detect_exam_type_from_image", lambda *a, **k: "pelve_feminina")
    monkeypatch.setattr(analyzer, "_analyze_structured_exam", MagicMock(return_value={
        "exam_type": "folicular", "analysis": "## 1. x", "usage": []}))
    traduzir = MagicMock()
    monkeypatch.setattr(analyzer, "_translate_result", traduzir)

    result = analyzer.analyze_exam_from_bytes([(b"img-us-en", "image/png")], "captura.png", "chave", laudo_idioma="en")

    assert traduzir.called and result["exam_type"] == "folicular" and result["idioma"] == "pt-BR"
