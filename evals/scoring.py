"""
Pontuação objetiva de um laudo gerado contra um caso de referência.

Não substitui a revisão de um especialista: mede o que dá para medir sem
ele — estrutura do laudo, região detectada, achados esperados presentes e
achados que NÃO deveriam estar na impressão diagnóstica. Serve para comparar
duas versões (prompt, modelo, orçamento de tempo) no mesmo conjunto de casos.

Formato do caso (evals/cases/*.json):
    {
      "id": "joelho-lca-01",
      "images": ["images/joelho-lca-01.jpg"],        # relativo a evals/
      "description": "RM joelho direito, 28 anos, trauma em pivô",
      "expected_region": "joelho",
      "expected_findings": [                          # cada item: sinônimos aceitos
        ["rotura do lca", "ruptura do ligamento cruzado anterior"],
        ["edema osseo", "contusao ossea"]
      ],
      "forbidden_findings": [["rotura do menisco medial"]],   # não pode na impressão
      "expected_red_flags": [["fratura", "traco de fratura"]],  # opcional: devem estar na seção 0
      "pass_score": 0.7                               # opcional (padrão 0.7)
    }

Sinais de alerta (seção 0): um sinal esperado que não aparece na seção 0 é um
falso negativo grave e reprova o caso, qualquer que seja a nota. Num caso com
"expected_red_flags": [] (exame sem sinal de alerta), um alerta emitido mesmo
assim é registrado como "false_alarm" — informativo, não reduz a nota, porque
alertar demais é o lado seguro do erro.

Controle folicular ("exam_category": "folicular"): o laudo tem outra estrutura
(seções 1–6, sem seção 0; alertas como linhas [ALERTA] na seção 3) e o que mais
importa são os números. "expected_values" lista valores que o sistema deve ter
calculado, por caminho em result["structured"]:
    "expected_values": {
      "maior_foliculo.media_mm": 20.8,           # número: tolerância de 0,05
      "foliculos.media_mm": [20.8],              # caminho que passa por lista → lista (ordem do laudo)
      "cfa_total": 0
    }
Um valor errado reprova o caso, como um alerta perdido: diâmetro ou CFA errados
mudam a conduta.
"""

import re
import unicodedata

REQUIRED_SECTIONS = {
    0: "sinais de alerta",
    1: "identificacao",
    2: "analise estrutural",
    3: "achados",
    4: "impressao",
    5: "impacto",
    6: "conduta",
}
# Controle folicular (core/follicles.py): seções do laudo estruturado.
FOLLICULAR_SECTIONS = {
    1: "identificacao",
    2: "resultados",
    3: "achados",
    4: "impressao",
    5: "correlacao",
    6: "conduta",
}
DEFAULT_PASS_SCORE = 0.7
WEIGHTS = {
    "findings_recall": 0.35, "red_flags": 0.15, "sections": 0.15, "region": 0.15,
    "evidence_labels": 0.1, "no_forbidden": 0.1,
}
FOLLICULAR_WEIGHTS = {
    "values": 0.35, "findings_recall": 0.15, "red_flags": 0.15, "sections": 0.1, "region": 0.1,
    "evidence_labels": 0.05, "no_forbidden": 0.1,
}
VALUE_TOLERANCE = 0.05
NO_ALERT_PHRASE = "nenhum sinal de alerta"


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", (text or "").lower())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^a-z0-9\[\]]+", " ", plain).split())


_HEADING = re.compile(r"^\s*#{1,4}\s*(\d)\s*[.)]?\s*(.*)$", re.MULTILINE)


def split_sections(report: str, required: dict[int, str] = REQUIRED_SECTIONS) -> dict[int, str]:
    """{número da seção: texto} a partir dos títulos "## N. TÍTULO" do laudo."""
    matches = list(_HEADING.finditer(report or ""))
    sections = {}
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(report)
        number = int(match.group(1))
        if number in required and normalize(match.group(2)).startswith(required[number].split()[0]):
            sections[number] = report[match.end():end]
    return sections


def _mentions(text_norm: str, alternatives: list[str]) -> bool:
    return any(f" {normalize(alt)} " in f" {text_norm} " for alt in alternatives)


# Linha da seção 0 que NEGA um sinal ("sem evidência de fratura", "fratura
# descartada", "ausência de lesão agressiva") não é um alerta emitido.
_NEGATION = re.compile(r"\b(nenhum|nenhuma|sem|nao|ausencia|ausente|ausentes|descartad[oa]s?|afastad[oa]s?|exclui\w*)\b")


def _affirmative_alerts(section_zero: str) -> str:
    """Texto normalizado só das linhas que afirmam um alerta.

    Com a marca [ALERTA] (formato pedido no prompt), valem só as linhas marcadas;
    sem nenhuma marca, valem as linhas que não negam.
    """
    lines = [normalize(line) for line in (section_zero or "").splitlines() if line.strip()]
    tagged = [line for line in lines if "[alerta]" in line]
    kept = tagged or [line for line in lines if not _NEGATION.search(line)]
    return " ".join(kept)


def _lookup(data, path: str):
    """Valor em data por caminho com pontos; ao passar por uma lista, aplica o resto a cada item."""
    current = data
    parts = path.split(".")
    for i, key in enumerate(parts):
        if isinstance(current, list):
            rest = ".".join(parts[i:])
            return [_lookup(item, rest) for item in current]
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _same_value(actual, expected) -> bool:
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _same_value(a, e) for a, e in zip(actual, expected))
    if isinstance(expected, bool) or not isinstance(expected, (int, float)):
        return actual == expected
    return isinstance(actual, (int, float)) and not isinstance(actual, bool) and abs(actual - expected) <= VALUE_TOLERANCE


def check_values(structured: dict | None, expected: dict) -> list[dict]:
    """Valores esperados que não batem: [{"path", "expected", "actual"}]."""
    wrong = []
    for path, value in (expected or {}).items():
        actual = _lookup(structured or {}, path)
        if not _same_value(actual, value):
            wrong.append({"path": path, "expected": value, "actual": actual})
    return wrong


def score_report(report: str, exam_type: str, case: dict, structured: dict | None = None) -> dict:
    # A seção de referências do PubMed (core/pubmed.py) lista títulos de artigos:
    # um achado citado ali não pode contar como achado do laudo.
    report = re.split(r"(?m)^##\s*7\.\s*REFER", report)[0]
    follicular = case.get("exam_category") == "folicular"
    required = FOLLICULAR_SECTIONS if follicular else REQUIRED_SECTIONS
    weights = FOLLICULAR_WEIGHTS if follicular else WEIGHTS
    sections = split_sections(report, required)
    report_norm = normalize(report)
    impression_norm = normalize(sections.get(4, ""))

    expected = case.get("expected_findings") or []
    found = [alts[0] for alts in expected if _mentions(report_norm, alts)]
    missing = [alts[0] for alts in expected if alts[0] not in found]
    forbidden = [alts[0] for alts in case.get("forbidden_findings") or [] if _mentions(impression_norm, alts)]

    # No controle folicular os alertas são linhas [ALERTA] no começo da seção 3.
    alert_text = sections.get(3 if follicular else 0, "")
    if follicular:
        alert_text = "\n".join(line for line in alert_text.splitlines() if "[ALERTA]" in line.upper())
    alerts_norm = normalize(alert_text)
    affirmative_norm = _affirmative_alerts(alert_text)
    expected_alerts = case.get("expected_red_flags") or []
    found_alerts = [alts[0] for alts in expected_alerts if _mentions(affirmative_norm, alts)]
    missed_alerts = [alts[0] for alts in expected_alerts if alts[0] not in found_alerts]
    alert_emitted = "[alerta]" in alerts_norm or (bool(alerts_norm) and NO_ALERT_PHRASE not in alerts_norm)
    false_alarm = "expected_red_flags" in case and not expected_alerts and alert_emitted

    wrong_values = check_values(structured, case.get("expected_values")) if follicular else []
    expected_values = case.get("expected_values") or {}

    metrics = {
        "findings_recall": len(found) / len(expected) if expected else 1.0,
        "sections": len(sections) / len(required),
        "region": 1.0 if not case.get("expected_region") or exam_type == case["expected_region"] else 0.0,
        "evidence_labels": 1.0 if ("[FORTE]" in report or "[MODERADO]" in report) else 0.0,
        "no_forbidden": 0.0 if forbidden else 1.0,
        "red_flags": len(found_alerts) / len(expected_alerts) if expected_alerts else 1.0,
    }
    if follicular:
        metrics["values"] = 1 - len(wrong_values) / len(expected_values) if expected_values else 1.0
    score = sum(weights[name] * value for name, value in metrics.items())
    return {
        "score": round(score, 3),
        # Sinal de alerta perdido reprova o caso: é o erro que machuca paciente.
        # Valor calculado errado (controle folicular) também reprova: muda a conduta.
        "passed": score >= case.get("pass_score", DEFAULT_PASS_SCORE) and not missed_alerts and not wrong_values,
        "metrics": {name: round(value, 3) for name, value in metrics.items()},
        "missing_sections": [n for n in required if n not in sections],
        "wrong_values": wrong_values,
        "found_findings": found,
        "missing_findings": missing,
        "forbidden_in_impression": forbidden,
        "expected_red_flags": [alts[0] for alts in expected_alerts],
        "missed_red_flags": missed_alerts,
        "false_alarm": false_alarm,
        "weak_label_present": "[FRACO]" in report,
        "words": len(report_norm.split()),
    }


def compare(current: dict, baseline: dict, max_mean_drop: float = 0.05) -> dict:
    """Compara duas execuções ({"cases": {id: {"score", "passed"}}}). Regressão = queda da média
    acima de max_mean_drop ou caso que passava e agora falha."""
    shared = sorted(set(current["cases"]) & set(baseline["cases"]))
    if not shared:
        return {"shared_cases": 0, "mean_delta": 0.0, "newly_failing": [], "regressed": False}
    mean = lambda run: sum(run["cases"][cid]["score"] for cid in shared) / len(shared)  # noqa: E731
    delta = mean(current) - mean(baseline)
    newly_failing = [cid for cid in shared if baseline["cases"][cid]["passed"] and not current["cases"][cid]["passed"]]
    return {
        "shared_cases": len(shared),
        "mean_delta": round(delta, 3),
        "newly_failing": newly_failing,
        "regressed": delta < -max_mean_drop or bool(newly_failing),
    }
