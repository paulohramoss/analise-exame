"""
Ultrassonografia transvaginal: monitorização folicular e contagem de folículos antrais.

Como na dinamometria, a IA só LÊ as medidas: os valores dos calipers impressos
na tela do aparelho (ex.: "Rt Fol 1-D1 24.2mm"), o laudo ou o que o profissional
digitou. O sistema NÃO mede na imagem — sem escala calibrada, um diâmetro
estimado por pixels não serve para decidir conduta. Toda conta é feita aqui:

- diâmetro médio do folículo = (D1 + D2) / 2  ou  (D1 + D2 + D3) / 3;
- volume do elipsoide (cm³) = D1 × D2 × D3 × 0,523 (0,523 ≈ π/6). Com só duas
  medidas, D3 = D2 — mesma aproximação dos aparelhos (ex.: 24,2 × 17,3 × 17,3 ×
  0,523 = 3,788 cm³). Com uma medida só, esfera;
- volume ovariano pela mesma fórmula, com os três eixos do ovário em cm;
- contagem de folículos antrais (CFA): folículos de 2 a 10 mm, por ovário e total;
- conferência: o diâmetro médio e o volume calculados são comparados com os que
  o aparelho mostrou — divergência indica leitura errada ou caliper mal posto.

Referências de leitura (o laudo diz que dependem do contexto do ciclo/protocolo).
PENDENTE DE REVISÃO POR GINECOLOGISTA — as fontes divergem em vários cortes:
- 2–10 mm antral; > 10 mm em crescimento; 14–17 mm intermediário; 18–25 mm
  pré-ovulatório (NICHD 2021 descreve 16–28 mm); > 25 mm acima do habitual;
  ≥ 30 mm formação cística provável (Radiopaedia/Springer: cisto folicular > 25–30 mm,
  e o critério também é a persistência sem colapso, que um exame só não mostra);
- CFA < 5: reserva baixa (POSEIDON, grupos 3–4); 5–6: zona cinzenta (Bologna usa
  "< 5–7"; POSEIDON considera ≥ 5 suficiente). Só no início da fase folicular
  (dia 2–5) ou em exame pedido como CFA/reserva — ver reserve_phase;
- ≥ 20 folículos em um ovário ou volume ovariano ≥ 10 cm³: morfologia ovariana
  policística (diretriz internacional de SOP 2018, mantida em 2023 — conferir o texto
  de 2023). A diretriz conta 2–9 mm; aqui a CFA é 2–10 mm;
- endométrio < 7 mm: definição mais usada de endométrio fino (alguns estudos usam
  < 8 mm em ciclo a fresco de FIV).
"""

import json
import re
from decimal import ROUND_HALF_UP, Decimal

ELLIPSOID_FACTOR = Decimal("0.523")

# (limite inferior inclusivo do diâmetro médio em mm, rótulo) — do maior para o menor.
_CLASSES = [
    (Decimal("30"), "Formação cística provável (≥ 30 mm)"),
    (Decimal("25.01"), "Acima da faixa pré-ovulatória habitual"),
    (Decimal("18"), "Pré-ovulatório (18–25 mm)"),
    (Decimal("14"), "Intermediário (14–17 mm)"),
    (Decimal("10.01"), "Em crescimento (> 10 mm)"),
    (Decimal("2"), "Antral (2–10 mm)"),
]
CFA_MIN_MM, CFA_MAX_MM = Decimal("2"), Decimal("10")
PCOM_FOLLICLES_PER_OVARY = 20
PCOM_OVARY_VOLUME_CM3 = Decimal("10")
LOW_RESERVE_CFA = 5          # POSEIDON: CFA < 5 = reserva baixa (grupos 3 e 4)
BORDERLINE_RESERVE_CFA = 7   # Bologna: CFA < 5–7 é teste de reserva alterado → 5 e 6 são zona cinzenta
RESERVE_DAYS = (2, 5)        # CFA mede reserva no início da fase folicular
THIN_ENDOMETRIUM_MM = Decimal("7")
# Conferência com o aparelho: ele arredonda a 0,1 mm e a 0,001 cm³.
_MEAN_TOLERANCE_MM = Decimal("0.11")
_VOLUME_TOLERANCE_REL = Decimal("0.015")

LADOS = ("direito", "esquerdo")


# ── Extração ──────────────────────────────────────────────────────────────────

def build_extraction_prompt() -> str:
    return """Você recebeu imagens de uma ULTRASSONOGRAFIA TRANSVAGINAL (controle de folículos / monitorização
folicular / contagem de folículos antrais): quadros da tela do aparelho, fotos da tela ou o laudo.

TAREFA: transcreva em JSON as MEDIDAS que estão ESCRITAS na imagem (caixa de medidas do aparelho, ex.:
"Rt Fol 1-D1 24.2mm", "Lt Ov Vol", "Endo 8.1mm"), no laudo ou no contexto clínico. Não interprete e não
calcule nada: copie os números como estão (ponto como separador decimal). Campo ausente = null.

NUNCA estime medida pelo tamanho da estrutura na imagem: se um folículo aparece mas não tem medida
escrita, não invente diâmetro — no máximo registre-o em "observacoes".

Formato (responda APENAS com o JSON):
{
  "aparelho": "nome/modelo, se aparecer",
  "data_exame": "AAAA-MM-DD ou null",
  "dia_ciclo": número ou null,
  "contexto": "ciclo natural, indução de ovulação, estimulação para FIV, contagem de folículos antrais etc., se informado",
  "foliculos": [
    {"ovario": "direito" | "esquerdo" | null, "identificacao": "ex.: Fol 1",
     "unidade": "mm" | "cm", "d1": número, "d2": número ou null, "d3": número ou null,
     "media_aparelho": número ou null, "volume_aparelho_cm3": número ou null}
  ],
  "foliculos_contados": [
    {"ovario": "direito" | "esquerdo" | null, "quantidade": número,
     "menor_mm": número ou null, "maior_mm": número ou null, "descricao": "texto como no laudo"}
  ],
  "ovarios": [
    {"ovario": "direito" | "esquerdo", "unidade": "cm" | "mm",
     "longitudinal": número ou null, "anteroposterior": número ou null, "transverso": número ou null,
     "volume_aparelho_cm3": número ou null}
  ],
  "endometrio": {"espessura_mm": número ou null, "padrao": "trilaminar, hiperecogênico/secretor, homogêneo etc., ou null"},
  "liquido_livre": "descrição, se citado, ou null",
  "observacoes": "qualquer outra informação relevante (cistos, corpo lúteo, achados do laudo, qualidade da imagem)"
}

Regras:
- Lado: "Rt", "R", "Right", "OD", "Dir" = direito; "Lt", "L", "Left", "OE", "Esq" = esquerdo.
- Uma entrada em "foliculos" por folículo medido. D1, D2, D3 na ordem do aparelho; "Avg"/"Média" vai em
  "media_aparelho" e "Vol" do folículo em "volume_aparelho_cm3" (converta mm³ para cm³ só dividindo por 1000).
- "foliculos_contados": só folículos contados SEM medida individual (ex.: "OD: 8 folículos de 3 a 7 mm").
  Não repita ali folículos que já estão em "foliculos".
- O mesmo folículo em mais de uma imagem (mesma identificação e mesmas medidas) entra uma vez só.
- Ignore nome, documento e qualquer dado que identifique a paciente."""


def _decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip().replace("−", "-")
    text = text.replace(",", ".")
    match = re.search(r"-?\d+(\.\d+)?", text)
    return Decimal(match.group(0)) if match else None


def _text(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def _side(value) -> str | None:
    text = re.sub(r"[^a-zà-ú]", "", _text(value).lower())
    if text in {"d", "r", "rt", "od"} or text.startswith(("dir", "right")):
        return "direito"
    if text in {"e", "l", "lt", "oe"} or text.startswith(("esq", "left")):
        return "esquerdo"
    return None


def _to_mm(value, unit: str) -> Decimal | None:
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    if unit == "cm":
        number *= 10
    return number if number <= 150 else None  # > 15 cm não é folículo: leitura errada


def _to_cm(value, unit: str) -> Decimal | None:
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    if unit == "mm":
        number /= 10
    return number if number <= 15 else None


def _unit(value, default: str) -> str:
    text = _text(value, 5).lower()
    return "cm" if text.startswith("cm") else "mm" if text.startswith("mm") else default


def parse_extraction(text: str) -> dict:
    """JSON da IA → dados limpos. Levanta ValueError se não há medida nem contagem de folículos."""
    from core.annotations import _extract_json  # mesmo leitor tolerante (bloco ```json, texto ao redor)

    data = _extract_json(text)
    if not isinstance(data, dict):
        raise ValueError("Resposta da extração não é um objeto JSON.")

    foliculos, vistos = [], set()
    for item in data.get("foliculos") or []:
        if not isinstance(item, dict):
            continue
        unidade = _unit(item.get("unidade"), "mm")
        diametros = [d for d in (_to_mm(item.get(k), unidade) for k in ("d1", "d2", "d3")) if d is not None]
        if not diametros:
            continue
        folic = {
            "ovario": _side(item.get("ovario")),
            "identificacao": _text(item.get("identificacao"), 30),
            "diametros_mm": diametros,
            "media_aparelho_mm": _to_mm(item.get("media_aparelho"), unidade),
            "volume_aparelho_cm3": _decimal(item.get("volume_aparelho_cm3")),
        }
        chave = (folic["ovario"], folic["identificacao"].lower(), tuple(diametros))
        if chave in vistos:  # o mesmo folículo em duas imagens
            continue
        vistos.add(chave)
        foliculos.append(folic)

    contados = []
    for item in data.get("foliculos_contados") or []:
        if not isinstance(item, dict):
            continue
        quantidade = _decimal(item.get("quantidade"))
        if quantidade is None or quantidade < 0 or quantidade != quantidade.to_integral_value() or quantidade > 200:
            continue
        contados.append({
            "ovario": _side(item.get("ovario")),
            "quantidade": int(quantidade),
            "menor_mm": _to_mm(item.get("menor_mm"), "mm"),
            "maior_mm": _to_mm(item.get("maior_mm"), "mm"),
            "descricao": _text(item.get("descricao"), 160),
        })

    ovarios = {}
    for item in data.get("ovarios") or []:
        if not isinstance(item, dict) or not _side(item.get("ovario")):
            continue
        unidade = _unit(item.get("unidade"), "cm")
        ovarios[_side(item.get("ovario"))] = {
            "eixos_cm": [_to_cm(item.get(k), unidade) for k in ("longitudinal", "anteroposterior", "transverso")],
            "volume_aparelho_cm3": _decimal(item.get("volume_aparelho_cm3")),
        }

    if not foliculos and not contados:
        raise ValueError("Nenhuma medida ou contagem de folículos encontrada.")

    endometrio = data.get("endometrio") if isinstance(data.get("endometrio"), dict) else {}
    espessura = _to_mm(endometrio.get("espessura_mm"), "mm")
    dia = _decimal(data.get("dia_ciclo"))
    return {
        "aparelho": _text(data.get("aparelho"), 80),
        "data_exame": _text(data.get("data_exame"), 10) or None,
        "dia_ciclo": int(dia) if dia is not None and 1 <= dia <= 60 else None,
        "contexto": _text(data.get("contexto"), 200),
        "foliculos": foliculos,
        "foliculos_contados": contados,
        "ovarios": ovarios,
        "endometrio": {
            "espessura_mm": espessura if espessura is not None and espessura <= 40 else None,
            "padrao": _text(endometrio.get("padrao"), 80),
        },
        "liquido_livre": _text(data.get("liquido_livre"), 200),
        "observacoes": _text(data.get("observacoes"), 800),
    }


# ── Cálculos ──────────────────────────────────────────────────────────────────

def _round(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def mean_diameter(diametros: list[Decimal]) -> Decimal:
    """(D1 + D2) / 2 ou (D1 + D2 + D3) / 3, em mm, com 1 casa (arredondamento comercial, como o aparelho)."""
    return _round(sum(diametros) / len(diametros), 1)


def ellipsoid_volume_cm3(d1: Decimal, d2: Decimal, d3: Decimal) -> Decimal:
    """D1 × D2 × D3 × 0,523, com os eixos em cm."""
    return d1 * d2 * d3 * ELLIPSOID_FACTOR


def follicle_volume(diametros: list[Decimal]) -> tuple[Decimal, str]:
    """Volume do folículo em cm³ e o método. Com 2 medidas, D3 = D2 (como os aparelhos)."""
    cm = [d / 10 for d in diametros]
    if len(cm) >= 3:
        return _round(ellipsoid_volume_cm3(cm[0], cm[1], cm[2]), 3), "elipsoide (D1 × D2 × D3)"
    if len(cm) == 2:
        return _round(ellipsoid_volume_cm3(cm[0], cm[1], cm[1]), 3), "elipsoide com D3 = D2"
    return _round(ellipsoid_volume_cm3(cm[0], cm[0], cm[0]), 3), "esfera (1 medida)"


def classify_follicle(media_mm: Decimal) -> str:
    for limite, rotulo in _CLASSES:
        if media_mm >= limite:
            return rotulo
    return "Abaixo de 2 mm (fora da CFA)"


def _check(calculado: Decimal, aparelho: Decimal | None, *, tolerancia_abs: Decimal | None = None,
           tolerancia_rel: Decimal | None = None) -> str | None:
    """"confere", "diverge" ou None (aparelho não mostrou o valor)."""
    if aparelho is None:
        return None
    diferenca = abs(calculado - aparelho)
    limite = tolerancia_abs if tolerancia_abs is not None else max(abs(aparelho) * tolerancia_rel, Decimal("0.005"))
    return "confere" if diferenca <= limite else "diverge"


def reserve_phase(dia_ciclo: int | None, contexto: str | None) -> str:
    """Se a CFA deste exame mede reserva ovariana.

    "inicio": dia 2–5 do ciclo, ou exame pedido como contagem de folículos antrais /
    reserva; "outra": dia do ciclo conhecido fora disso (controle de ovulação);
    "desconhecida": sem dia nem contexto — o alerta sai com ressalva.
    """
    if dia_ciclo is not None and RESERVE_DAYS[0] <= dia_ciclo <= RESERVE_DAYS[1]:
        return "inicio"
    if re.search(r"\bcfa\b|\bafc\b|antra(l|is)|reserva", contexto or "", re.I):
        return "inicio"
    return "outra" if dia_ciclo is not None else "desconhecida"


def compute(dados: dict) -> dict:
    """Acrescenta aos dados extraídos todos os valores derivados (números como Decimal → float no fim)."""
    foliculos = []
    for folic in dados["foliculos"]:
        media = mean_diameter(folic["diametros_mm"])
        volume, metodo = follicle_volume(folic["diametros_mm"])
        foliculos.append({
            **folic,
            "media_mm": media,
            "volume_cm3": volume,
            "metodo_volume": metodo,
            "classificacao": classify_follicle(media),
            "na_cfa": CFA_MIN_MM <= media <= CFA_MAX_MM,
            "confere_media": _check(media, folic["media_aparelho_mm"], tolerancia_abs=_MEAN_TOLERANCE_MM),
            "confere_volume": _check(volume, folic["volume_aparelho_cm3"], tolerancia_rel=_VOLUME_TOLERANCE_REL),
        })
    # Laudo: por ovário, do maior para o menor.
    ordem_lado = {"direito": 0, "esquerdo": 1, None: 2}
    foliculos.sort(key=lambda f: (ordem_lado[f["ovario"]], -f["media_mm"]))

    cfa = {}
    for lado in (*LADOS, None):
        medidos = [f for f in foliculos if f["ovario"] == lado and f["na_cfa"]]
        contados = [c for c in dados["foliculos_contados"] if c["ovario"] == lado]
        if not medidos and not contados and lado is None:
            continue
        total = len(medidos) + sum(c["quantidade"] for c in contados)
        avaliado = bool(medidos or contados or any(f["ovario"] == lado for f in foliculos))
        cfa[lado or "sem_lado"] = {"medidos": len(medidos), "contados": sum(c["quantidade"] for c in contados),
                                   "total": total, "avaliado": avaliado}
    cfa_total = sum(v["total"] for v in cfa.values())
    ambos = all(cfa.get(lado, {}).get("avaliado") for lado in LADOS)

    ovarios = {}
    for lado, ovario in dados["ovarios"].items():
        eixos = ovario["eixos_cm"]
        volume = _round(ellipsoid_volume_cm3(*eixos), 2) if all(e is not None for e in eixos) else None
        referencia = volume if volume is not None else ovario["volume_aparelho_cm3"]
        ovarios[lado] = {
            **ovario,
            "volume_cm3": volume,
            "confere_volume": _check(volume, ovario["volume_aparelho_cm3"], tolerancia_rel=Decimal("0.02"))
            if volume is not None else None,
            "volume_aumentado": referencia is not None and referencia >= PCOM_OVARY_VOLUME_CM3,
        }

    alertas = []
    for lado in LADOS:
        if cfa.get(lado, {}).get("total", 0) >= PCOM_FOLLICLES_PER_OVARY:
            alertas.append(f"Ovário {lado} com {cfa[lado]['total']} folículos de 2–10 mm (≥ {PCOM_FOLLICLES_PER_OVARY}: "
                           "critério de morfologia ovariana policística)")
        if ovarios.get(lado, {}).get("volume_aumentado"):
            alertas.append(f"Volume do ovário {lado} ≥ {PCOM_OVARY_VOLUME_CM3} cm³ (critério de morfologia ovariana "
                           "policística; em estimulação, também ovário aumentado)")
    # A CFA só mede reserva ovariana no início da fase folicular: num controle de
    # ovulação (ex.: 12º dia) ela não é baixa reserva.
    fase = reserve_phase(dados.get("dia_ciclo"), dados.get("contexto"))
    ressalva = "" if fase == "inicio" else " — vale só se o exame for do início da fase folicular (dia 2–5)"
    if ambos and fase != "outra" and cfa_total < LOW_RESERVE_CFA:
        alertas.append(f"CFA total {cfa_total} (< {LOW_RESERVE_CFA}: baixa reserva ovariana pelo critério POSEIDON){ressalva}")
    elif ambos and fase != "outra" and cfa_total < BORDERLINE_RESERVE_CFA:
        alertas.append(f"CFA total {cfa_total} (5–6: zona cinzenta — Bologna usa < 5–7; POSEIDON considera ≥ 5 "
                       f"reserva suficiente){ressalva}")
    for f in foliculos:
        if f["media_mm"] >= 30:
            alertas.append(f"Formação de {_fmt(f['media_mm'])} mm no ovário {f['ovario'] or '(lado não informado)'}: "
                           "diferenciar folículo de cisto folicular")
    espessura = dados["endometrio"]["espessura_mm"]
    if espessura is not None and espessura < THIN_ENDOMETRIUM_MM:
        alertas.append(f"Endométrio de {_fmt(espessura)} mm (< {THIN_ENDOMETRIUM_MM} mm)")
    if any("diverge" in (f["confere_media"], f["confere_volume"]) for f in foliculos) or any(
            o["confere_volume"] == "diverge" for o in ovarios.values()):
        alertas.append("Valor calculado diferente do mostrado pelo aparelho: confira as medidas lidas")

    dominantes = [f for f in foliculos if f["media_mm"] > CFA_MAX_MM]
    calc = {
        **dados,
        "foliculos": foliculos,
        "cfa": cfa,
        "cfa_total": cfa_total,
        "cfa_ambos_ovarios": ambos,
        "maior_foliculo": max(foliculos, key=lambda f: f["media_mm"]) if foliculos else None,
        "foliculos_maiores_10mm": len(dominantes),
        "foliculos_18mm_ou_mais": sum(1 for f in dominantes if f["media_mm"] >= 18),
        "ovarios": ovarios,
        "alertas": alertas,
    }
    return _plain(calc)


def _plain(value):
    """Decimal → float (o resultado vai para JSON, banco e template)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


# ── Laudo ─────────────────────────────────────────────────────────────────────

def _fmt(value, decimals: int = 1, suffix: str = "") -> str:
    if value is None:
        return "—"
    text = f"{float(value):.{decimals}f}".replace(".", ",")
    return f"{text}{suffix}"


def _cell(text) -> str:
    return str(text).replace("|", "/")


def _lado(value: str | None) -> str:
    return value.capitalize() if value else "Não informado"


def format_identification(dados: dict) -> str:
    linhas = ["## 1. IDENTIFICAÇÃO DO EXAME",
              "- Tipo: Ultrassonografia transvaginal — monitorização folicular"]
    if dados.get("aparelho"):
        linhas.append(f"- Equipamento: {_cell(dados['aparelho'])}")
    if dados.get("data_exame"):
        linhas.append(f"- Data do exame: {dados['data_exame']}")
    linhas.append(f"- Dia do ciclo: {dados['dia_ciclo'] if dados.get('dia_ciclo') else 'não informado'}")
    if dados.get("contexto"):
        linhas.append(f"- Contexto: {_cell(dados['contexto'])}")
    linhas.append("- **Base da análise:** medidas lidas da tela do aparelho, do laudo ou do contexto informado. "
                  "O sistema não mede na imagem: folículo sem medida escrita não entra nos cálculos.")
    return "\n".join(linhas)


def _conferencia(f: dict) -> str:
    partes = []
    if f.get("confere_media"):
        partes.append(f"média {'confere' if f['confere_media'] == 'confere' else f'**diverge** (aparelho: {_fmt(f['media_aparelho_mm'])} mm)'}")
    if f.get("confere_volume"):
        partes.append(f"volume {'confere' if f['confere_volume'] == 'confere' else f'**diverge** (aparelho: {_fmt(f['volume_aparelho_cm3'], 3)} cm³)'}")
    return "; ".join(partes) or "—"


def format_results(calc: dict) -> str:
    """Tabelas com as medidas lidas e os valores calculados pelo sistema."""
    partes = ["## 2. RESULTADOS — MEDIDAS E CÁLCULOS",
              "> Diâmetro médio, volume, contagem de folículos antrais e volume ovariano calculados pelo sistema "
              "a partir das medidas lidas. Média = (D1 + D2) / 2 ou (D1 + D2 + D3) / 3; volume = D1 × D2 × D3 × 0,523."]

    grandes = [f for f in calc["foliculos"] if f["media_mm"] > 10]
    if grandes:
        partes += ["", "### Folículos > 10 mm (por ovário, do maior para o menor)", "",
                   "| Ovário | Folículo | D1 | D2 | D3 | Diâmetro médio | Volume | Classificação | Conferência com o aparelho |",
                   "|---|---|---|---|---|---|---|---|---|"]
        for f in grandes:
            d = f["diametros_mm"] + [None] * (3 - len(f["diametros_mm"]))
            volume = _fmt(f["volume_cm3"], 3, " cm³") + ("*" if f["metodo_volume"] != "elipsoide (D1 × D2 × D3)" else "")
            partes.append(
                f"| {_lado(f['ovario'])} | {_cell(f['identificacao']) or '—'} | {_fmt(d[0], 1, ' mm')} "
                f"| {_fmt(d[1], 1, ' mm')} | {_fmt(d[2], 1, ' mm')} | **{_fmt(f['media_mm'], 1, ' mm')}** "
                f"| {volume} | {f['classificacao']} | {_conferencia(f)} |"
            )
        if any(f["metodo_volume"] != "elipsoide (D1 × D2 × D3)" for f in grandes):
            partes.append("\n\\* Volume com menos de três medidas: com duas, D3 = D2 (mesma aproximação dos aparelhos); "
                          "com uma, esfera. É estimativa — o diâmetro médio é a referência para a conduta.")

    if calc["cfa"]:
        partes += ["", "### Contagem de folículos antrais (2–10 mm)", "",
                   "| Ovário | Folículos 2–10 mm | Detalhe |", "|---|---|---|"]
        for lado, cont in calc["cfa"].items():
            detalhe = []
            if cont["medidos"]:
                detalhe.append(f"{cont['medidos']} medido(s) individualmente")
            if cont["contados"]:
                detalhe.append(f"{cont['contados']} contado(s) no laudo/tela")
            if not cont["avaliado"]:
                detalhe.append("sem informação deste ovário")
            nome = "Lado não informado" if lado == "sem_lado" else lado.capitalize()
            partes.append(f"| {nome} | {cont['total'] if cont['avaliado'] else '—'} | {'; '.join(detalhe) or 'nenhum na faixa'} |")
        total = f"**CFA total: {calc['cfa_total']}**"
        if not calc["cfa_ambos_ovarios"]:
            total += " (parcial: falta informação de um dos ovários)"
        partes += ["", total]
        menores = [f for f in calc["foliculos"] if f["media_mm"] < 2]
        if menores:
            partes.append(f"{len(menores)} folículo(s) com média < 2 mm não entram na CFA.")

    if calc["ovarios"]:
        partes += ["", "### Ovários", "", "| Ovário | Eixos (L × AP × T) | Volume calculado | Volume do aparelho |",
                   "|---|---|---|---|"]
        for lado in LADOS:
            o = calc["ovarios"].get(lado)
            if not o:
                continue
            eixos = " × ".join(_fmt(e, 1) for e in o["eixos_cm"]) + " cm"
            aparelho = _fmt(o["volume_aparelho_cm3"], 2, " cm³")
            if o.get("confere_volume") == "diverge":
                aparelho += " (**diverge**)"
            partes.append(f"| {lado.capitalize()} | {eixos} | {_fmt(o['volume_cm3'], 2, ' cm³')} | {aparelho} |")

    endo = calc["endometrio"]
    if endo.get("espessura_mm") is not None or endo.get("padrao"):
        partes += ["", f"**Endométrio:** {_fmt(endo.get('espessura_mm'), 1, ' mm')}"
                       f"{' — padrão ' + _cell(endo['padrao']) if endo.get('padrao') else ''}"]
    if calc.get("liquido_livre"):
        partes.append(f"**Líquido livre:** {_cell(calc['liquido_livre'])}")
    if calc.get("observacoes"):
        partes += ["", f"Observações lidas: {_cell(calc['observacoes'])}"]
    if calc["alertas"]:
        partes += ["", "**Pontos de atenção calculados:**"] + [f"- {a}" for a in calc["alertas"]]

    partes += ["", "Referências de leitura: 2–10 mm antral; 14–17 mm intermediário; 18–25 mm pré-ovulatório; "
               "≥ 30 mm formação cística provável. CFA no início da fase folicular (dia 2–5): < 5 baixa reserva "
               "(POSEIDON), 5–6 zona cinzenta (Bologna); ≥ 20 folículos em um ovário ou volume ≥ 10 cm³ é critério de morfologia "
               "ovariana policística. Os pontos de corte dependem do contexto (ciclo natural ou estimulação) e do protocolo."]
    return "\n".join(partes)


def build_interpretation_prompt(calc: dict, description: str) -> str:
    resumo = json.dumps(calc, ensure_ascii=False, default=str)[:30000]
    return f"""Você é o sistema de apoio em ultrassonografia ginecológica e reprodução humana da plataforma Three Health.
Não se apresente como médico nem como outro profissional humano: este é um documento de apoio gerado por IA.
Abaixo estão as medidas de uma ultrassonografia transvaginal de controle folicular. Diâmetro médio, volume,
classificação de cada folículo, contagem de folículos antrais (CFA), volume ovariano e pontos de atenção JÁ
FORAM CALCULADOS pelo sistema. NÃO recalcule nem altere nenhum número: cite-os como estão. Você não recebeu
as imagens: não descreva ecotextura, forma ou achado que não esteja nos dados abaixo.

HISTÓRICO CLÍNICO (pode estar vazio): {description or "Não informado"}

RESULTADOS (JSON): {resumo}

Escreva SOMENTE as seções abaixo, com estes títulos exatos, em português, sem introdução:

## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA
Comece pelos sinais de alerta, se houver, no formato `- **[ALERTA]** <achado> — <por que preocupa> —
**Encaminhar:** <especialidade> (<urgente / prioritário>)`: líquido livre em quantidade relevante, ovário
aumentado com muitos folículos em estimulação (risco de síndrome de hiperestímulo ovariano), formação ≥ 30 mm,
achado descrito no laudo que precise de investigação. Depois os achados: **[FORTE]** para medidas diretas e
coerentes com o aparelho; **[MODERADO]** quando a leitura é parcial (um ovário só, volume estimado com menos de
três medidas, dia do ciclo desconhecido) ou o cálculo diverge do aparelho. Cite ovário, folículo e o número.
Termine com "> **Achados descartados por evidência insuficiente:** ..." (ou "Nenhum achado descartado.").

## 4. IMPRESSÃO
Síntese: folículo(s) dominante(s) e seu estágio, número de folículos ≥ 18 mm, CFA e o que ela sugere sobre a
reserva ovariana (só se o exame for do início da fase folicular), endométrio. Hipóteses sempre como hipóteses.

## 5. CORRELAÇÃO COM O CICLO
Como os achados se encaixam no dia do ciclo e no contexto (ciclo natural, indução, estimulação). Se o dia do
ciclo ou o contexto não foram informados, diga o que mudaria na interpretação. Crescimento folicular esperado
de cerca de 1–2 mm/dia na fase folicular tardia, como referência para o próximo controle.

## 6. CONDUTA E PRÓXIMOS PASSOS
Quando repetir o controle e o que observar nele. Decidir indução da ovulação, momento do gatilho (hCG/agonista),
coito programado, inseminação, punção ou cancelamento de ciclo é ato médico: descreva os dados que pesam nessa
decisão, sem tomá-la. Não prescreva medicamentos nem doses.

Seja objetivo (até 600 palavras)."""


def compose_report(calc: dict, interpretation: str | None) -> str:
    partes = [format_identification(calc), "", format_results(calc), ""]
    texto = (interpretation or "").strip()
    if texto:
        inicio = texto.find("## 3.")
        partes.append(texto[inicio:] if inicio >= 0 else texto)
    else:
        partes.append("## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA\n"
                      "> Interpretação automática indisponível no momento. As medidas e os cálculos acima "
                      "estão completos; revise-os diretamente.")
    return "\n".join(partes).strip()
