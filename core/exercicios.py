"""
Prescrição de exercícios: programa domiciliar que o fisioterapeuta monta e o
paciente acompanha por um link.

A biblioteca traz só exercícios com base nos principais estudos de cada
articulação (joelho, quadril, coluna, ombro, tornozelo, cotovelo, punho e mão).
Cada exercício cita os estudos que o sustentam por PMID. Os dados de cada
estudo (título, revista, ano, DOI) foram conferidos no PubMed — nada aqui é
referência inventada; tests/test_exercicios.py trava a lista.

O profissional pode escrever exercícios fora da biblioteca: eles entram no
programa sem referência (o paciente vê só o exercício e a dose).

O paciente abre o programa por um link com token (sem login), marca "fiz
hoje" e a dor do dia. O profissional vê a adesão dos últimos 14 dias.
"""

import re
import secrets
from datetime import date, timedelta

# ── Estudos (conferidos no PubMed) ────────────────────────────────────────────

REFERENCIAS = {
    "39625083": {"autor": "Lawford BJ et al.", "titulo": "Exercise for osteoarthritis of the knee",
                 "revista": "Cochrane Database Syst Rev", "ano": 2024, "doi": "10.1002/14651858.CD004376.pub4",
                 "tipo": "Revisão sistemática Cochrane"},
    "31475628": {"autor": "Willy RW et al.", "titulo": "Patellofemoral Pain (clinical practice guideline)",
                 "revista": "J Orthop Sports Phys Ther", "ano": 2019, "doi": "10.2519/jospt.2019.0302",
                 "tipo": "Diretriz clínica"},
    "19793213": {"autor": "Kongsgaard M et al.",
                 "titulo": "Corticosteroid injections, eccentric decline squat training and heavy slow resistance "
                           "training in patellar tendinopathy",
                 "revista": "Scand J Med Sci Sports", "ano": 2009, "doi": "10.1111/j.1600-0838.2009.00949.x",
                 "tipo": "Ensaio clínico randomizado"},
    "30808663": {"autor": "van Dyk N et al.",
                 "titulo": "Including the Nordic hamstring exercise in injury prevention programmes halves the rate "
                           "of hamstring injuries: a systematic review and meta-analysis of 8459 athletes",
                 "revista": "Br J Sports Med", "ano": 2019, "doi": "10.1136/bjsports-2018-100045",
                 "tipo": "Revisão sistemática e meta-análise"},
    "42486497": {"autor": "Hall M et al.", "titulo": "Exercise for osteoarthritis of the hip",
                 "revista": "Cochrane Database Syst Rev", "ano": 2026, "doi": "10.1002/14651858.CD007912.pub3",
                 "tipo": "Revisão sistemática Cochrane"},
    "29720374": {"autor": "Mellor R et al.",
                 "titulo": "Education plus exercise versus corticosteroid injection use versus a wait and see "
                           "approach on global outcome and pain from gluteal tendinopathy",
                 "revista": "BMJ", "ano": 2018, "doi": "10.1136/bmj.k1662", "tipo": "Ensaio clínico randomizado"},
    "34580864": {"autor": "Hayden JA et al.", "titulo": "Exercise therapy for chronic low back pain",
                 "revista": "Cochrane Database Syst Rev", "ano": 2021, "doi": "10.1002/14651858.CD009790.pub2",
                 "tipo": "Revisão sistemática Cochrane"},
    "25629215": {"autor": "Gross A et al.", "titulo": "Exercises for mechanical neck disorders",
                 "revista": "Cochrane Database Syst Rev", "ano": 2015, "doi": "10.1002/14651858.CD004250.pub5",
                 "tipo": "Revisão sistemática Cochrane"},
    "38848304": {"autor": "Lafrance S et al.",
                 "titulo": "The Efficacy of Exercise Therapy for Rotator Cuff-Related Shoulder Pain According to the "
                           "FITT Principle: A Systematic Review With Meta-analyses",
                 "revista": "J Orthop Sports Phys Ther", "ano": 2024, "doi": "10.2519/jospt.2024.12453",
                 "tipo": "Revisão sistemática e meta-análise"},
    "22507359": {"autor": "Littlewood C et al.", "titulo": "Exercise for rotator cuff tendinopathy: a systematic review",
                 "revista": "Physiotherapy", "ano": 2012, "doi": "10.1016/j.physio.2011.08.002",
                 "tipo": "Revisão sistemática"},
    "33789434": {"autor": "Martin RL et al.",
                 "titulo": "Ankle Stability and Movement Coordination Impairments: Lateral Ankle Ligament Sprains "
                           "Revision 2021",
                 "revista": "J Orthop Sports Phys Ther", "ano": 2021, "doi": "10.2519/jospt.2021.0302",
                 "tipo": "Diretriz clínica"},
    "39611662": {"autor": "Chimenti RL et al.",
                 "titulo": "Achilles Pain, Stiffness, and Muscle Power Deficits: Midportion Achilles Tendinopathy "
                           "Revision - 2024",
                 "revista": "J Orthop Sports Phys Ther", "ano": 2024, "doi": "10.2519/jospt.2024.0302",
                 "tipo": "Diretriz clínica"},
    "34501416": {"autor": "Yoon SY et al.",
                 "titulo": "The Beneficial Effects of Eccentric Exercise in the Management of Lateral Elbow "
                           "Tendinopathy: A Systematic Review and Meta-Analysis",
                 "revista": "J Clin Med", "ano": 2021, "doi": "10.3390/jcm10173968",
                 "tipo": "Revisão sistemática e meta-análise"},
    "29032354": {"autor": "Østerås N et al.", "titulo": "Exercise for Hand Osteoarthritis: A Cochrane Systematic Review",
                 "revista": "J Rheumatol", "ano": 2017, "doi": "10.3899/jrheum.170424",
                 "tipo": "Revisão sistemática Cochrane"},
}

ARTICULACOES = ("Joelho", "Quadril", "Coluna", "Ombro", "Tornozelo", "Cotovelo", "Punho e mão")

# ── Biblioteca ────────────────────────────────────────────────────────────────
# dose: séries, repetições (ou tempo) e vezes por semana de partida; o profissional ajusta.

def _ex(id_, articulacao, nome, como, series, reps, freq, refs, indicacao):
    return {"id": id_, "articulacao": articulacao, "nome": nome, "como": como, "series": series,
            "repeticoes": reps, "frequencia": freq, "refs": refs, "indicacao": indicacao}


BIBLIOTECA = [
    # Joelho
    _ex("agachamento", "Joelho", "Agachamento até a cadeira",
        "Pés na largura dos ombros, desça como quem vai sentar, joelhos na direção dos pés, e suba sem usar as mãos.",
        3, "10–15", "3x/semana", ["39625083", "31475628"], "Artrose de joelho; dor patelofemoral"),
    _ex("extensao_joelho", "Joelho", "Extensão de joelho sentado (com caneleira)",
        "Sentado, estique o joelho até a perna ficar reta, segure 2 s e desça devagar.",
        3, "10–12", "3x/semana", ["39625083", "31475628"], "Artrose de joelho; dor patelofemoral"),
    _ex("step_down", "Joelho", "Descida de degrau controlada",
        "Em pé no degrau, desça o outro pé até tocar o chão com o joelho alinhado ao pé, sem deixar cair para dentro.",
        3, "8–12", "3x/semana", ["31475628"], "Dor patelofemoral"),
    _ex("leg_press_lento", "Joelho", "Leg press lento com carga (carga pesada e lenta)",
        "Carga que permita poucas repetições; 3 s para descer e 3 s para subir. Dor até 3/10 é aceitável.",
        4, "15 → 6 (aumentar a carga ao longo das semanas)", "3x/semana", ["19793213"], "Tendinopatia patelar"),
    _ex("agachamento_declinado", "Joelho", "Agachamento unipodal em prancha declinada (excêntrico)",
        "Em uma prancha inclinada (~25°), desça devagar em uma perna só e suba com as duas.",
        3, "15", "2x/dia", ["19793213"], "Tendinopatia patelar"),
    _ex("nordico", "Joelho", "Nórdico de isquiotibiais",
        "Ajoelhado com os tornozelos presos, incline o tronco à frente devagar, freando com a parte de trás da coxa.",
        2, "5–8 (progredir até 12)", "1–2x/semana", ["30808663"], "Prevenção de lesão de isquiotibiais"),
    # Quadril
    _ex("ponte", "Quadril", "Ponte de glúteo",
        "Deitado de costas, joelhos dobrados, eleve o quadril até alinhar com o tronco, segure 2 s e desça.",
        3, "10–15", "3x/semana", ["42486497"], "Artrose de quadril"),
    _ex("sentar_levantar", "Quadril", "Sentar e levantar da cadeira",
        "Levante-se da cadeira sem apoiar as mãos e sente devagar, controlando a descida.",
        3, "10", "3x/semana", ["42486497"], "Artrose de quadril"),
    _ex("caminhada", "Quadril", "Caminhada progressiva",
        "Caminhe em ritmo confortável, aumentando o tempo aos poucos a cada semana.",
        1, "20–30 min", "3–5x/semana", ["42486497", "39625083"], "Artrose de quadril e de joelho"),
    _ex("abducao_isometrica", "Quadril", "Abdução isométrica de quadril em pé",
        "Em pé, de lado para a parede, empurre a perna de fora contra a parede (sem mover) e segure.",
        5, "30–45 s", "diariamente", ["29720374"], "Tendinopatia glútea (dor lateral do quadril)"),
    _ex("abducao_lateral", "Quadril", "Abdução de quadril deitado de lado",
        "Deitado de lado, eleve a perna de cima um pouco para trás, sem girar o quadril, e desça devagar.",
        3, "10–15", "3x/semana", ["31475628"], "Dor patelofemoral (fortalecimento de quadril)"),
    # Coluna
    _ex("perdigueiro", "Coluna", "Perdigueiro (quatro apoios)",
        "De quatro apoios, estique um braço e a perna oposta, mantendo a coluna estável, e alterne.",
        3, "8–10 cada lado", "3x/semana", ["34580864"], "Dor lombar crônica"),
    _ex("prancha", "Coluna", "Prancha frontal",
        "Apoie antebraços e pontas dos pés (ou joelhos), corpo alinhado, sem afundar a lombar.",
        3, "20–40 s", "3x/semana", ["34580864"], "Dor lombar crônica"),
    _ex("caminhada_lombar", "Coluna", "Caminhada ou atividade aeróbia leve",
        "Caminhe ou pedale em ritmo confortável, aumentando o tempo aos poucos.",
        1, "20–30 min", "3–5x/semana", ["34580864"], "Dor lombar crônica"),
    _ex("flexao_craniocervical", "Coluna", "Flexão craniocervical (queixo para dentro)",
        "Deitado de costas, faça um 'sim' pequeno com a cabeça, sem tirá-la do apoio, e segure.",
        3, "10 x 10 s", "diariamente", ["25629215"], "Dor cervical crônica; cefaleia cervicogênica"),
    _ex("remada_escapular", "Coluna", "Remada com elástico (retração escapular)",
        "Puxe o elástico na altura do peito aproximando as escápulas, sem elevar os ombros.",
        3, "10–15", "3x/semana", ["25629215", "38848304"], "Dor cervical crônica; dor no ombro"),
    # Ombro
    _ex("rotacao_externa", "Ombro", "Rotação externa com elástico",
        "Cotovelo junto ao corpo dobrado a 90°, gire o antebraço para fora contra o elástico e volte devagar.",
        3, "10–15", "3x/semana", ["38848304", "22507359"], "Dor no ombro ligada ao manguito rotador"),
    _ex("elevacao_escapular", "Ombro", "Elevação do braço no plano da escápula",
        "Com peso leve, eleve o braço a ~30° à frente da linha do corpo até a altura do ombro e desça devagar.",
        3, "10–12", "3x/semana", ["38848304", "22507359"], "Dor no ombro ligada ao manguito rotador"),
    # Tornozelo
    _ex("equilibrio_unipodal", "Tornozelo", "Equilíbrio em uma perna",
        "Fique em uma perna só; progrida de olhos abertos para fechados e para superfície instável.",
        3, "30–60 s", "diariamente", ["33789434"], "Entorse de tornozelo (tratamento e prevenção)"),
    _ex("eversao_elastico", "Tornozelo", "Eversão de tornozelo com elástico",
        "Sentado, com o elástico em volta do pé, vire a planta do pé para fora e volte devagar.",
        3, "10–15", "3x/semana", ["33789434"], "Entorse de tornozelo"),
    _ex("elevacao_calcanhar", "Tornozelo", "Elevação de calcanhar (panturrilha)",
        "Suba na ponta dos pés e desça devagar; progrida de duas pernas para uma e depois com carga.",
        3, "15", "diariamente", ["39611662"], "Tendinopatia de Aquiles"),
    _ex("excentrico_panturrilha", "Tornozelo", "Excêntrico de panturrilha no degrau",
        "Na borda do degrau, suba com as duas pernas e desça devagar só com a perna afetada (joelho reto e dobrado).",
        3, "15", "diariamente", ["39611662"], "Tendinopatia de Aquiles"),
    # Cotovelo
    _ex("excentrico_punho", "Cotovelo", "Extensão de punho excêntrica com halter",
        "Antebraço apoiado, palma para baixo: levante o halter com a outra mão e desça devagar só com o punho afetado.",
        3, "15", "diariamente", ["34501416"], "Epicondilalgia lateral (cotovelo de tenista)"),
    # Punho e mão
    _ex("preensao", "Punho e mão", "Fortalecimento de preensão",
        "Aperte uma bola macia ou massinha, segure alguns segundos e solte.",
        3, "10", "diariamente", ["29032354"], "Artrose de mão"),
    _ex("mobilidade_dedos", "Punho e mão", "Mobilidade dos dedos (abrir, fechar e oponência)",
        "Feche a mão sem forçar, abra bem os dedos e toque a ponta do polegar em cada dedo.",
        2, "10", "diariamente", ["29032354"], "Artrose de mão"),
]

_POR_ID = {e["id"]: e for e in BIBLIOTECA}
MAX_ITENS = 20
_URL_VIDEO = re.compile(r"^https://[^\s<>\"']{4,300}$")


def biblioteca_por_articulacao() -> list[dict]:
    """[{articulacao, exercicios: [... com as referências completas]}] na ordem de ARTICULACOES."""
    grupos = []
    for articulacao in ARTICULACOES:
        exercicios = [{**e, "referencias": [{"pmid": p, **REFERENCIAS[p]} for p in e["refs"]]}
                      for e in BIBLIOTECA if e["articulacao"] == articulacao]
        if exercicios:
            grupos.append({"articulacao": articulacao, "exercicios": exercicios})
    return grupos


def exercicio(id_: str) -> dict | None:
    return _POR_ID.get(id_)


def _texto(valor, limite: int) -> str:
    return re.sub(r"\s+", " ", str(valor or "")).strip()[:limite]


def itens_from_form(form) -> tuple[list[dict], list[str]]:
    """Linhas do formulário (listas paralelas) → itens do programa, ou erros.

    Um item da biblioteca leva o id (e com ele as referências); um item livre
    leva só o nome. Séries 1–10; o resto é texto curto.
    """
    ids = form.getlist("ex_id")
    nomes = form.getlist("ex_nome")
    series = form.getlist("ex_series")
    reps = form.getlist("ex_repeticoes")
    freqs = form.getlist("ex_frequencia")
    obs = form.getlist("ex_obs")
    videos = form.getlist("ex_video")
    itens, erros = [], []
    for i in range(max(len(nomes), len(ids))):
        pick = lambda lista: lista[i] if i < len(lista) else ""  # noqa: E731
        id_ = _texto(pick(ids), 40)
        base = _POR_ID.get(id_)
        nome = _texto(pick(nomes), 120) or (base["nome"] if base else "")
        if not nome:
            continue
        try:
            n_series = int(pick(series)) if pick(series) else (base["series"] if base else None)
        except ValueError:
            n_series = None
        if n_series is not None and not 1 <= n_series <= 10:
            erros.append(f"{nome}: séries vão de 1 a 10.")
            continue
        video = _texto(pick(videos), 300)
        if video and not _URL_VIDEO.match(video):
            erros.append(f"{nome}: o link do vídeo precisa começar com https://")
            continue
        itens.append({
            "id": id_ if base else "",
            "nome": nome,
            "series": n_series,
            "repeticoes": _texto(pick(reps), 60) or (base["repeticoes"] if base else ""),
            "frequencia": _texto(pick(freqs), 40) or (base["frequencia"] if base else ""),
            "obs": _texto(pick(obs), 300),
            "video": video,
        })
    if not itens and not erros:
        erros.append("Inclua pelo menos um exercício no programa.")
    if len(itens) > MAX_ITENS:
        erros.append(f"Até {MAX_ITENS} exercícios por programa.")
    return itens[:MAX_ITENS], erros


def com_detalhes(itens: list[dict]) -> list[dict]:
    """Itens salvos + como fazer e referências da biblioteca (para as telas)."""
    saida = []
    for item in itens or []:
        base = _POR_ID.get(item.get("id") or "")
        saida.append({
            **item,
            "como": base["como"] if base else "",
            "referencias": [{"pmid": p, **REFERENCIAS[p]} for p in base["refs"]] if base else [],
        })
    return saida


def novo_token() -> str:
    """Segredo do link do paciente: 32 caracteres, não adivinhável."""
    return secrets.token_urlsafe(24)


def token_valido(token: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{20,64}", token or ""))


def adesao(registros: list[dict], hoje: date | None = None, dias: int = 14) -> dict:
    """Últimos `dias` dias: quais foram feitos, quantos e a dor média relatada."""
    hoje = hoje or date.today()
    por_dia = {str(r.get("data"))[:10]: r for r in registros or []}
    linha = []
    for k in range(dias - 1, -1, -1):
        dia = (hoje - timedelta(days=k)).isoformat()
        r = por_dia.get(dia)
        linha.append({"data": dia, "feito": bool(r), "dor": r.get("dor_eva") if r else None})
    feitos = [d for d in linha if d["feito"]]
    dores = [d["dor"] for d in feitos if d["dor"] is not None]
    return {
        "dias": linha,
        "feitos": len(feitos),
        "total": dias,
        "dor_media": round(sum(dores) / len(dores), 1) if dores else None,
        "fez_hoje": linha[-1]["feito"],
    }
