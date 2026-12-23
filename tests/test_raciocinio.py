"""Raciocínio clínico: exame + avaliação (áudio ou texto) do profissional → raciocínio pronto."""

import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core import analyzer, db, raciocinio

ROOT = Path(__file__).resolve().parents[1]

BLOCO = """## RACIOCÍNIO CLÍNICO — EXAME × AVALIAÇÃO
### Resumo do caso
Corredor de 34 anos com dor anterior no joelho direito; compatível com dor patelofemoral.
### O que o exame mostra
- **[MODERADO]** Condropatia patelar grau II.
### O exame bate com a clínica?
**Parcialmente concordante**: a condropatia pode contribuir, mas é comum em pessoas sem dor.
### Sinais de alerta
Nenhum sinal de alerta no relato.
### O que ainda considerar
Tendinopatia patelar; avaliar força de abdutores do quadril.
### Conduta baseada em evidências
Exercício de quadril e joelho combinado (PMID 12345678), educação e manejo de carga.
### Para explicar ao paciente
Seu joelho está irritado na parte da frente. Isso é comum em quem corre e melhora com exercício."""

LAUDO = """## 1. IDENTIFICAÇÃO DO EXAME
Ressonância do joelho direito.

## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA
- **[MODERADO]** Condropatia patelar grau II.

## 7. REFERÊNCIAS CIENTÍFICAS (PubMed)
- artigo"""

REFERENCIAS = [{"tema": "Dor patelofemoral", "artigos": [
    {"pmid": "12345678", "titulo": "Exercise therapy for patellofemoral pain", "ano": "2023", "foco": "tratamento"},
    {"pmid": "", "titulo": "sem pmid"},
]}]


# ── Módulo ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("content_type,filename,esperado", [
    ("audio/wav", "avaliacao.wav", "audio/wav"),
    ("audio/x-wav", "a.wav", "audio/wav"),
    ("audio/mpeg", "a.mp3", "audio/mp3"),
    ("audio/ogg; codecs=opus", "PTT-20261210.ogg", "audio/ogg"),
    ("application/octet-stream", "PTT-20261210.opus", "audio/ogg"),
    ("audio/x-m4a", "gravacao.m4a", "audio/mp4"),
    ("application/octet-stream", "gravacao.M4A", "audio/mp4"),
    ("image/png", "foto.png", None),
    ("", "", None),
])
def test_mime_do_audio(content_type, filename, esperado):
    assert raciocinio.mime_do_audio(content_type, filename) == esperado


def test_avaliacao_sem_identificadores():
    texto = raciocinio.juntar_avaliacao("Paciente CPF 123.456.789-09, dor no joelho", "Lachman positivo   à direita")
    assert "123.456.789-09" not in texto and "dor no joelho" in texto
    assert "(áudio transcrito) Lachman positivo à direita" in texto
    assert raciocinio.juntar_avaliacao("", "") == ""
    assert len(raciocinio.limpar_avaliacao("x" * 20000)) == raciocinio.AVALIACAO_MAX_CHARS


def test_descricao_com_avaliacao():
    assert raciocinio.descricao_com_avaliacao("Paciente: 34 anos", "dor") == "Paciente: 34 anos | Avaliação do profissional: dor"
    assert raciocinio.descricao_com_avaliacao("", "dor") == "Avaliação do profissional: dor"
    assert raciocinio.descricao_com_avaliacao("x", "") == "x"


def test_prompt_traz_laudo_avaliacao_e_so_os_artigos_do_laudo():
    prompt = raciocinio.build_prompt("LAUDO AQUI", "Clarke positivo, quer voltar a correr", REFERENCIAS)
    assert "LAUDO AQUI" in prompt and "Clarke positivo, quer voltar a correr" in prompt
    assert "PMID 12345678" in prompt and "sem pmid" not in prompt
    assert all(sub in prompt for sub in raciocinio.SUBSECOES) and raciocinio.TITULO in prompt
    assert "(nenhum artigo encontrado" in raciocinio.build_prompt("L", "a", [])


def test_parse_aceita_o_bloco_completo_e_tira_introducao():
    assert raciocinio.parse("Claro! Segue:\n\n" + BLOCO) == BLOCO


@pytest.mark.parametrize("estragado", [
    BLOCO.replace("### Sinais de alerta", "### Alertas"),        # subtítulo faltando
    BLOCO.replace("## RACIOCÍNIO CLÍNICO — EXAME × AVALIAÇÃO", "## Raciocínio"),  # sem o título
    "",
])
def test_parse_recusa_bloco_incompleto(estragado):
    assert raciocinio.parse(estragado) is None


def test_parse_recusa_ordem_trocada():
    trocado = BLOCO.replace("### Resumo do caso", "### TEMP").replace("### Para explicar ao paciente", "### Resumo do caso")
    trocado = trocado.replace("### TEMP", "### Para explicar ao paciente")
    assert raciocinio.parse(trocado) is None


def test_texto_para_paciente_em_portugues_e_depois_da_traducao():
    laudo = raciocinio.com_raciocinio(LAUDO, BLOCO)
    assert laudo.startswith(raciocinio.TITULO) and laudo.endswith("- artigo")
    assert raciocinio.texto_para_paciente(laudo).startswith("Seu joelho está irritado")
    traduzido = laudo.replace("## RACIOCÍNIO CLÍNICO — EXAME × AVALIAÇÃO", "## CLINICAL REASONING — EXAM × ASSESSMENT")
    traduzido = traduzido.replace("### Para explicar ao paciente\nSeu joelho", "### Explaining it to the patient\nYour knee")
    assert raciocinio.texto_para_paciente(traduzido).startswith("Your knee")
    assert raciocinio.texto_para_paciente(LAUDO) is None  # laudo sem o bloco


# ── Transcrição do áudio ──────────────────────────────────────────────────────

def test_transcricao_do_audio(monkeypatch):
    chamada = MagicMock(return_value=SimpleNamespace(text="Dor no joelho, paciente CPF 123.456.789-09. Lachman positivo."))
    monkeypatch.setattr(analyzer, "_generate_with_retry", chamada)
    texto, _, aviso = analyzer._transcribe_evaluation(object(), "gemini-x", (b"RIFFwav", "audio/wav"), None)
    assert aviso is None and "Lachman positivo" in texto and "123.456.789-09" not in texto
    partes = chamada.call_args.args[2]
    assert partes[0].inline_data.mime_type == "audio/wav" and partes[0].inline_data.data == b"RIFFwav"


@pytest.mark.parametrize("resposta,erro", [
    (SimpleNamespace(text="[inaudível]"), None),
    (None, RuntimeError("503")),
])
def test_transcricao_que_falha_avisa(monkeypatch, resposta, erro):
    monkeypatch.setattr(analyzer, "_generate_with_retry", MagicMock(return_value=resposta, side_effect=erro))
    texto, _, aviso = analyzer._transcribe_evaluation(object(), "gemini-x", (b"x", "audio/wav"), None)
    assert texto == "" and aviso


def test_sem_gemini_nao_ha_transcricao():
    texto, uso, aviso = analyzer._transcribe_evaluation(None, "gemini-x", (b"x", "audio/wav"), None)
    assert texto == "" and uso is None and "indisponível" in aviso


# ── Fluxo da análise ──────────────────────────────────────────────────────────

LAB = {"laboratorio": "Lab", "resultados": [
    {"exame": "Ferritina", "valor": 12, "unidade": "ng/mL", "referencia_min": 30, "referencia_max": 400},
]}
INTERPRETACAO = "## 3. ACHADOS — CLASSIFICADOS POR FORÇA DE EVIDÊNCIA\n- **[MODERADO]** Ferritina baixa."


def _fake_generation(raciocinio_ok=True):
    chamadas = []

    def gen(gemini, model, key, images, prompt, deadline, **kw):
        chamadas.append({"prompt": prompt, **kw})
        uso = {"model": "m", "input_tokens": 1, "output_tokens": 1}
        if prompt.startswith("Você é fisioterapeuta e médico do esporte"):
            if not raciocinio_ok:
                return "texto solto, sem as partes", uso, "claude"
            return "Segue o raciocínio:\n" + BLOCO, uso, "claude"
        if prompt.startswith("You are a medical translator"):
            laudo = prompt.split("REPORT:\n", 1)[1]
            return (laudo.replace("## RACIOCÍNIO CLÍNICO — EXAME × AVALIAÇÃO", "## CLINICAL REASONING")
                    .replace("Seu joelho está irritado", "Your knee is irritated")
                    .replace("[MODERADO]", "[MODERATE]")), uso, "claude"
        if kw.get("json_mode"):
            return json.dumps(LAB), uso, "gemini"
        return INTERPRETACAO, uso, "claude"

    return gen, chamadas


@pytest.fixture()
def fake_ai(monkeypatch):
    gen, chamadas = _fake_generation()
    monkeypatch.setattr(analyzer, "_generate_structured_text", gen)
    monkeypatch.setattr(analyzer, "_make_gemini_client", lambda *a, **k: object())
    return chamadas


def test_avaliacao_escrita_vira_raciocinio_no_topo(fake_ai):
    stages = []
    result = analyzer.analyze_exam_from_bytes(
        [(b"lab-r1", "image/png")], "exames.pdf", "chave", exam_category="laboratorial",
        avaliacao_texto="Atleta cansada, quer voltar a correr. CPF 123.456.789-09", on_progress=stages.append,
    )
    assert result["analysis"].startswith(raciocinio.TITULO) and "## 1. IDENTIFICAÇÃO" in result["analysis"]
    assert result["raciocinio"] and result["texto_paciente"].startswith("Seu joelho está irritado")
    assert "raciocinio" in stages
    # A avaliação entrou também na leitura do exame (contexto clínico), já sem o CPF.
    assert "Avaliação do profissional: Atleta cansada" in fake_ai[0]["prompt"]
    assert all("123.456.789-09" not in c["prompt"] for c in fake_ai)
    assert result["avaliacao"].startswith("Atleta cansada") and "123.456.789-09" not in result["avaliacao"]
    assert fake_ai[-1]["prefer_claude"] and "Atleta cansada" in fake_ai[-1]["prompt"]


def test_sem_avaliacao_nada_muda(fake_ai):
    result = analyzer.analyze_exam_from_bytes([(b"lab-r2", "image/png")], "exames.pdf", "chave",
                                              exam_category="laboratorial")
    assert not result["analysis"].startswith("## RACIOCÍNIO") and "texto_paciente" not in result
    assert len(fake_ai) == 2


def test_raciocinio_que_falha_mantem_o_laudo_e_nao_vai_para_o_cache(monkeypatch):
    gen, chamadas = _fake_generation(raciocinio_ok=False)
    monkeypatch.setattr(analyzer, "_generate_structured_text", gen)
    monkeypatch.setattr(analyzer, "_make_gemini_client", lambda *a, **k: object())
    args = ([(b"lab-r3", "image/png")], "exames.pdf", "chave")
    result = analyzer.analyze_exam_from_bytes(*args, exam_category="laboratorial", avaliacao_texto="dor")
    assert result["raciocinio_falhou"] and result["analysis"].startswith("## 1. IDENTIFICAÇÃO")
    analyzer.analyze_exam_from_bytes(*args, exam_category="laboratorial", avaliacao_texto="dor")
    assert len(chamadas) == 6  # tentou de novo


def test_audio_transcrito_entra_no_raciocinio_e_aparece_para_conferir(fake_ai, monkeypatch):
    monkeypatch.setattr(analyzer, "_generate_with_retry",
                        MagicMock(return_value=SimpleNamespace(text="McMurray positivo medial, agacha com dor 7")))
    result = analyzer.analyze_exam_from_bytes(
        [(b"lab-r4", "image/png")], "exames.pdf", "chave", exam_category="laboratorial",
        avaliacao_texto="dor medial", avaliacao_audio=(b"RIFF...", "audio/wav"),
    )
    assert result["avaliacao_transcrita"] == "McMurray positivo medial, agacha com dor 7"
    assert "(áudio transcrito) McMurray positivo medial" in fake_ai[-1]["prompt"]
    assert "dor medial" in fake_ai[-1]["prompt"] and result["raciocinio"]


def test_audio_diferente_nao_reaproveita_o_cache(fake_ai, monkeypatch):
    monkeypatch.setattr(analyzer, "_generate_with_retry", MagicMock(return_value=SimpleNamespace(text="dor lateral")))
    args = ([(b"lab-r5", "image/png")], "exames.pdf", "chave")
    analyzer.analyze_exam_from_bytes(*args, exam_category="laboratorial", avaliacao_audio=(b"audio-1", "audio/wav"))
    n = len(fake_ai)
    analyzer.analyze_exam_from_bytes(*args, exam_category="laboratorial", avaliacao_audio=(b"audio-1", "audio/wav"))
    assert len(fake_ai) == n  # mesmo áudio: cache
    analyzer.analyze_exam_from_bytes(*args, exam_category="laboratorial", avaliacao_audio=(b"audio-2", "audio/wav"))
    assert len(fake_ai) > n


def test_audio_sem_gemini_avisa_e_segue_sem_raciocinio(monkeypatch):
    gen, chamadas = _fake_generation()
    monkeypatch.setattr(analyzer, "_generate_structured_text", gen)
    result = analyzer.analyze_exam_from_bytes(
        [(b"lab-r6", "image/png")], "exames.pdf", "", anthropic_api_key="chave-claude",
        exam_category="laboratorial", avaliacao_audio=(b"x", "audio/wav"),
    )
    assert "indisponível" in result["avaliacao_aviso"] and "raciocinio" not in result


def test_raciocinio_antes_da_traducao_e_texto_ao_paciente_em_ingles(fake_ai):
    result = analyzer.analyze_exam_from_bytes(
        [(b"lab-r7", "image/png")], "exames.pdf", "chave", exam_category="laboratorial",
        avaliacao_texto="dor", laudo_idioma="en",
    )
    assert result["idioma"] == "en" and result["analysis"].startswith("## CLINICAL REASONING")
    assert result["texto_paciente"].startswith("Your knee is irritated")


# ── Banco ─────────────────────────────────────────────────────────────────────

def test_texto_ao_paciente_e_avaliacao_vao_para_o_laudo_salvo(monkeypatch):
    salvar = MagicMock(return_value="laudo-1")
    relatorio = MagicMock(return_value=True)
    monkeypatch.setattr(db, "salvar_analise", salvar)
    monkeypatch.setattr(db, "salvar_relatorio_paciente", relatorio)
    monkeypatch.setattr(db, "salvar_imagem_exame", MagicMock())
    result = {"exam_type": "joelho", "analysis": BLOCO, "model_used": "m", "references_used": 0, "num_images": 1,
              "texto_paciente": "Seu joelho…", "avaliacao": "Clarke positivo"}
    db.salvar_analise_com_imagens(result, "premium", [(b"img", "image/png")], [{}],
                                  cliente_id="cli-1", descricao_usuario="Paciente: 34 anos")
    assert salvar.call_args.kwargs["descricao_usuario"] == "Paciente: 34 anos | Avaliação do profissional: Clarke positivo"
    relatorio.assert_called_once_with("laudo-1", "cli-1", "Seu joelho…")


def test_sem_cliente_nao_grava_relatorio(monkeypatch):
    monkeypatch.setattr(db, "salvar_analise", MagicMock(return_value="laudo-1"))
    relatorio = MagicMock()
    monkeypatch.setattr(db, "salvar_relatorio_paciente", relatorio)
    monkeypatch.setattr(db, "salvar_imagem_exame", MagicMock())
    db.salvar_analise_com_imagens({"exam_type": "joelho", "analysis": "x", "model_used": "m", "references_used": 0,
                                   "texto_paciente": "t"}, "trial", [], [])
    relatorio.assert_not_called()


# ── Rotas ─────────────────────────────────────────────────────────────────────

def _login_as_admin(client):
    from web import config

    client.post("/admin/entrar", data={"key": config.get_admin_key()})


def _analyze_mock(monkeypatch, **extra):
    analyze = MagicMock(return_value={"success": True, "exam_type": "joelho", "analysis": BLOCO + "\n\n" + LAUDO,
                                      "references_used": 0, "model_used": "m", "num_images": 1, "usage": [],
                                      "raciocinio": True, **extra})
    monkeypatch.setattr(analyzer, "analyze_exam_from_bytes", analyze)
    monkeypatch.setattr(db, "salvar_analise_com_imagens", MagicMock(return_value="laudo-1"))
    return analyze


def test_rota_envia_avaliacao_e_audio(client, monkeypatch):
    analyze = _analyze_mock(monkeypatch, avaliacao_transcrita="McMurray positivo")
    _login_as_admin(client)
    resp = client.post("/analyze", data={
        "exam_image": (io.BytesIO(b"img"), "joelho.jpg"), "privacy_consent": "accepted",
        "clinical_evaluation": "Dor medial, quer voltar ao futebol",
        "evaluation_audio": (io.BytesIO(b"RIFFdados"), "avaliacao.wav", "audio/wav"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 200
    kwargs = analyze.call_args.kwargs
    assert kwargs["avaliacao_texto"] == "Dor medial, quer voltar ao futebol"
    assert kwargs["avaliacao_audio"] == (b"RIFFdados", "audio/wav")
    html = resp.get_data(as_text=True)
    assert "O que entendemos do seu áudio" in html and "McMurray positivo" in html


def test_rota_recusa_arquivo_que_nao_e_audio(client, monkeypatch):
    analyze = _analyze_mock(monkeypatch)
    _login_as_admin(client)
    resp = client.post("/analyze", data={
        "exam_image": (io.BytesIO(b"img"), "joelho.jpg"), "privacy_consent": "accepted",
        "evaluation_audio": (io.BytesIO(b"%PDF"), "laudo.pdf", "application/pdf"),
    }, content_type="multipart/form-data", follow_redirects=True)
    assert "Formato de áudio não aceito" in resp.get_data(as_text=True) and not analyze.called


def test_rota_recusa_audio_grande_demais(client, monkeypatch):
    analyze = _analyze_mock(monkeypatch)
    monkeypatch.setattr(raciocinio, "AUDIO_MAX_BYTES", 10)
    _login_as_admin(client)
    resp = client.post("/analyze", data={
        "exam_image": (io.BytesIO(b"img"), "joelho.jpg"), "privacy_consent": "accepted",
        "evaluation_audio": (io.BytesIO(b"x" * 50), "avaliacao.wav", "audio/wav"),
    }, content_type="multipart/form-data", follow_redirects=True)
    assert "passou de" in resp.get_data(as_text=True) and not analyze.called


def test_rota_sem_avaliacao_continua_igual(client, monkeypatch):
    analyze = _analyze_mock(monkeypatch)
    _login_as_admin(client)
    client.post("/analyze", data={"exam_image": (io.BytesIO(b"img"), "joelho.jpg"), "privacy_consent": "accepted"},
                content_type="multipart/form-data")
    assert analyze.call_args.kwargs["avaliacao_texto"] == "" and analyze.call_args.kwargs["avaliacao_audio"] is None


def test_aviso_do_audio_aparece_no_resultado(client, monkeypatch):
    _analyze_mock(monkeypatch, avaliacao_aviso="Não foi possível ouvir o áudio da avaliação.", raciocinio=False)
    _login_as_admin(client)
    resp = client.post("/analyze", data={"exam_image": (io.BytesIO(b"img"), "joelho.jpg"),
                                         "privacy_consent": "accepted"}, content_type="multipart/form-data")
    assert "Não foi possível ouvir o áudio da avaliação." in resp.get_data(as_text=True)


def test_formulario_tem_a_etapa_da_avaliacao_com_ditado(client):
    _login_as_admin(client)
    html = client.get("/").get_data(as_text=True)
    assert 'name="clinical_evaluation"' in html and "data-eval-dictate" in html and "avaliacao-ditado.js" in html
    # Com o Gemini desligado não há transcrição de áudio no servidor: o formulário não envia áudio.
    assert 'name="evaluation_audio"' not in html and "avaliacao-audio.js" not in html


def test_api_aceita_avaliacao(client, monkeypatch):
    from web import config

    monkeypatch.setenv("API_ACCESS_KEYS", "chave-api")
    analyze = _analyze_mock(monkeypatch)
    monkeypatch.setattr(config, "has_ai_provider", lambda: True)
    resp = client.post("/api/analyze", headers={"X-API-Key": "chave-api"}, data={
        "exam_image": (io.BytesIO(b"img"), "joelho.jpg"), "clinical_evaluation": "dor medial",
    }, content_type="multipart/form-data")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert analyze.call_args.kwargs["avaliacao_texto"] == "dor medial"


# ── Navegador ─────────────────────────────────────────────────────────────────

def test_renderizador_destaca_o_raciocinio_ate_a_proxima_secao():
    script = (
        "global.window = {}; require(process.argv[1]);"
        "process.stdout.write(window.renderLaudoMarkdown(process.argv[2]));"
    )
    html = subprocess.run(["node", "-e", script, str(ROOT / "static" / "laudo-ui.js"), BLOCO + "\n\n" + LAUDO],
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout
    inicio, fim = html.index('<section class="laudo-raciocinio">'), html.index("</section>")
    bloco = html[inicio:fim]
    assert "Para explicar ao paciente" in bloco and "Sinais de alerta" in bloco
    assert "1. IDENTIFICAÇÃO DO EXAME" not in bloco and "1. IDENTIFICAÇÃO DO EXAME" in html[fim:]


def _ditado(cenario):
    saida = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "ditado_harness.js"), str(ROOT / "static" / "avaliacao-ditado.js"), cenario],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    return json.loads(saida)


def test_ditado_escreve_no_campo_e_reinicia_nas_pausas():
    d = _ditado("normal")
    assert d["suporte"] and d["lang"] == "pt-BR" and d["continuo"] and d["parcial"]
    assert d["rotuloGravando"] == "Parar ditado"
    assert d["previa"] == 'Ouvindo… "dor anterior no joelho direito"' and d["campoDuranteParcial"] == ""
    assert d["campo"] == "Dor anterior no joelho direito Clarke positivo"
    assert d["reinicios"] == 2  # o navegador encerrou numa pausa e o ditado voltou sozinho
    assert not d["ativo"] and d["parou"] and d["reiniciosDepoisDeParar"] == 2  # parado de propósito: não reinicia
    assert d["rotuloFinal"] == "Ditar avaliação" and "Confira o texto" in d["status"]
    assert d["limite"] == 6000


def test_ditado_soma_ao_texto_ja_escrito():
    assert _ditado("texto_existente")["campo"] == "Dor medial. dor anterior no joelho direito Clarke positivo"


def test_ditado_segue_o_idioma_do_laudo():
    assert _ditado("ingles")["lang"] == "en-US"


def test_ditado_sem_permissao_do_microfone():
    d = _ditado("sem_permissao")
    assert not d["ativo"] and d["erroMarcado"] and "Sem acesso ao microfone" in d["erro"]


def test_navegador_sem_ditado_mostra_a_dica_do_teclado():
    d = _ditado("sem_suporte")
    assert not d["suporte"] and d["botaoEscondido"] and d["dicaVisivel"]


def test_microfone_liberado_so_para_o_proprio_site(client):
    politica = client.get("/health").headers["Permissions-Policy"]
    assert "microphone=(self)" in politica and "camera=()" in politica and "geolocation=()" in politica


def test_botao_de_ditado_some_de_verdade_sem_suporte():
    """O botão tem display próprio: sem esta regra, o atributo hidden não o escondia."""
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".eval-recorder [hidden] { display: none !important; }" in css
