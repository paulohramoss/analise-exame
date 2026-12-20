"""Contas institucionais: lista de membros, franquia somada, acesso e uso por campus.

core.db fica sem banco nos testes (ver conftest.py): aqui um banco falso em
memória substitui as funções de core.db que a conta institucional usa.
"""

import io
import re
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from werkzeug.security import generate_password_hash

from core import analyzer, db, institucional, jobs
from web import accounts, config, professional, security

MIGRATION = Path(__file__).resolve().parent.parent / "supabase_migrations" / "2026-12-15-contas-institucionais.sql"
INST = "11111111-1111-1111-1111-111111111111"
OUTRA = "22222222-2222-2222-2222-222222222222"


class BancoFalso:
    def __init__(self):
        hoje = institucional.hoje()
        self.instituicoes = {
            INST: {
                "id": INST, "nome": "Unoesc Fisioterapia", "cnpj": None, "franquia_por_aluno": 10,
                "preco_aluno_mes": 14.90, "preco_excedente": 1.50, "bloquear_excedente": False,
                "vigencia_inicio": (hoje - timedelta(days=30)).isoformat(),
                "vigencia_fim": (hoje + timedelta(days=335)).isoformat(), "ativa": True,
            },
            OUTRA: {
                "id": OUTRA, "nome": "Outra", "cnpj": None, "franquia_por_aluno": 10, "preco_aluno_mes": 10,
                "preco_excedente": 1, "bloquear_excedente": False, "vigencia_inicio": hoje.isoformat(),
                "vigencia_fim": (hoje + timedelta(days=10)).isoformat(), "ativa": True,
            },
        }
        self.membros: list[dict] = []
        self.uso: dict[tuple, dict] = {}
        self.clientes: dict[str, dict] = {}
        self.disponivel = True

    def membro(self, email, papel="aluno", campus="Joaçaba", instituicao_id=INST, ativo=True):
        m = {"id": f"m{len(self.membros) + 1}", "instituicao_id": instituicao_id, "email": email, "nome": email.split("@")[0],
             "papel": papel, "campus": campus, "ativo": ativo}
        self.membros.append(m)
        return m

    # ── funções de core.db ──
    def buscar_instituicao(self, instituicao_id):
        if not self.disponivel:
            return None
        return dict(self.instituicoes.get(instituicao_id, {}))

    def listar_instituicoes(self):
        return [dict(i) for i in self.instituicoes.values()]

    def salvar_instituicao(self, dados, instituicao_id=None):
        instituicao_id = instituicao_id or f"nova-{len(self.instituicoes)}"
        self.instituicoes.setdefault(instituicao_id, {"id": instituicao_id}).update(dados)
        return instituicao_id

    def buscar_vinculos_institucionais(self, email):
        return [{**m, "instituicoes": dict(self.instituicoes[m["instituicao_id"]])}
                for m in self.membros if m["email"] == email and m["ativo"]]

    def buscar_membro_institucional(self, instituicao_id, email):
        if not self.disponivel:
            return None
        return next((dict(m) for m in self.membros if m["instituicao_id"] == instituicao_id and m["email"] == email), {})

    def listar_membros_institucionais(self, instituicao_id, somente_ativos=False):
        return [dict(m) for m in self.membros if m["instituicao_id"] == instituicao_id and (m["ativo"] or not somente_ativos)]

    def contar_membros_institucionais(self, instituicao_id):
        return [{"papel": m["papel"], "campus": m["campus"]} for m in self.membros
                if m["instituicao_id"] == instituicao_id and m["ativo"]]

    def salvar_membros_institucionais(self, instituicao_id, membros):
        for novo in membros:
            atual = next((m for m in self.membros if m["instituicao_id"] == instituicao_id and m["email"] == novo["email"]), None)
            if atual:
                atual.update({**novo, "ativo": True})
            else:
                self.membro(novo["email"], novo["papel"], novo["campus"], instituicao_id)["nome"] = novo["nome"]
        return len(membros)

    def alterar_membro_institucional(self, instituicao_id, membro_id, ativo):
        for m in self.membros:
            if m["id"] == membro_id and m["instituicao_id"] == instituicao_id:
                m["ativo"] = ativo
                return dict(m)
        return None

    def registrar_uso_institucional(self, instituicao_id, mes, campus, laudos, custo_usd):
        linha = self.uso.setdefault((instituicao_id, mes, campus), {"campus": campus, "laudos": 0, "custo_usd": 0.0})
        linha["laudos"] += laudos
        linha["custo_usd"] += custo_usd
        return True

    def buscar_uso_institucional(self, instituicao_id, mes):
        return [dict(v) for (i, m, _), v in self.uso.items() if i == instituicao_id and m == mes]

    def listar_convites_pendentes(self, limite, instituicao_id=None, hoje=None):
        if not self.disponivel:
            return None
        dia = date.fromisoformat(hoje) if hoje else None
        pendentes = [m for m in self.membros if m["ativo"] and not m.get("convite_enviado_em")
                     and (instituicao_id is None or m["instituicao_id"] == instituicao_id)
                     and (dia is None or institucional.em_vigencia(self.instituicoes[m["instituicao_id"]], dia))]
        return [{**m, "instituicoes": dict(self.instituicoes[m["instituicao_id"]])} for m in pendentes[:limite]]

    def marcar_convites_enviados(self, ids):
        for m in self.membros:
            if m["id"] in ids:
                m["convite_enviado_em"] = "2026-12-16T12:00:00+00:00"
        return True

    def buscar_cliente_id_por_email(self, email):
        return self.clientes.get(email, {}).get("id")

    def upsert_cliente(self, nome, email, *args):
        self.clientes.setdefault(email, {"id": f"c-{email}", "nome": nome, "sessao_versao": 0})
        return self.clientes[email]["id"]

    def buscar_sessao_cliente(self, email):
        c = self.clientes.get(email)
        return {"id": c["id"], "sessao_versao": c["sessao_versao"]} if c else None


@pytest.fixture()
def banco(monkeypatch):
    falso = BancoFalso()
    for nome in (
        "buscar_instituicao", "listar_instituicoes", "salvar_instituicao", "buscar_vinculos_institucionais",
        "buscar_membro_institucional", "listar_membros_institucionais", "contar_membros_institucionais",
        "salvar_membros_institucionais", "alterar_membro_institucional", "registrar_uso_institucional",
        "buscar_uso_institucional", "buscar_cliente_id_por_email", "upsert_cliente", "buscar_sessao_cliente",
        "listar_convites_pendentes", "marcar_convites_enviados",
    ):
        monkeypatch.setattr(db, nome, getattr(falso, nome))
    monkeypatch.setattr(db, "buscar_pagamento_confirmado_por_email", lambda email, **_: None)
    monkeypatch.setattr(db, "salvar_sessao", lambda **_: None)
    monkeypatch.setattr(db, "buscar_pagamento_id", lambda _pid: None)
    institucional.limpar_caches()
    yield falso
    institucional.limpar_caches()


def _sessao(client, banco, email):
    """Cookie de sessão institucional, como o login emitiria."""
    banco.upsert_cliente(email, email)
    plan = accounts.find_active_plan(email)
    assert plan is not None
    client.set_cookie(security.PREMIUM_COOKIE, security.generate_premium_token(plan.payment_id, email, 3600))
    return plan


# ── Lista de membros ──────────────────────────────────────────────────────────

def test_lista_com_cabecalho_em_qualquer_ordem_e_sinonimos():
    texto = "﻿Campus;E-mail;Nome;Função\nJoaçaba;ANA@Uni.edu.br;Ana  Souza;Aluna\nChapecó;carlos@uni.edu.br;Carlos;Docente\n"
    membros, erros = institucional.ler_lista_membros(texto)
    assert erros == []
    assert membros == [
        {"email": "ana@uni.edu.br", "nome": "Ana Souza", "papel": "aluno", "campus": "Joaçaba"},
        {"email": "carlos@uni.edu.br", "nome": "Carlos", "papel": "professor", "campus": "Chapecó"},
    ]


def test_lista_sem_cabecalho_usa_padroes_e_aponta_linhas_ruins():
    texto = "a@uni.edu.br\nnao-e-email\nb@uni.edu.br,Bia,reitor\na@uni.edu.br,Ana de novo\n"
    membros, erros = institucional.ler_lista_membros(texto, papel_padrao="professor", campus_padrao="Videira")
    assert membros == [{"email": "a@uni.edu.br", "nome": "Ana de novo", "papel": "professor", "campus": "Videira"}]
    assert any("Linha 2" in e and "inválido" in e for e in erros)
    assert any("Linha 3" in e and "papel" in e for e in erros)


def test_lista_vazia():
    assert institucional.ler_lista_membros("  \n") == ([], ["A lista está vazia."])


# ── Franquia ──────────────────────────────────────────────────────────────────

def test_resumo_soma_franquia_so_dos_alunos_e_calcula_excedente(banco):
    for i in range(3):
        banco.membro(f"a{i}@uni.edu.br", campus="Joaçaba")
    banco.membro("b@uni.edu.br", campus="Chapecó")
    banco.membro("prof@uni.edu.br", papel="professor", campus="Chapecó")
    banco.membro("saiu@uni.edu.br", ativo=False)
    mes = institucional.mes_corrente().isoformat()
    banco.registrar_uso_institucional(INST, mes, "Joaçaba", 38, 3.0)
    banco.registrar_uso_institucional(INST, mes, "Chapecó", 5, 0.5)

    resumo = institucional.resumo_mes(banco.instituicoes[INST])

    assert (resumo["alunos"], resumo["professores"], resumo["franquia"]) == (4, 1, 40)
    assert (resumo["laudos"], resumo["excedente"]) == (43, 3)
    assert resumo["valor_alunos"] == pytest.approx(59.60)
    assert resumo["valor_excedente"] == pytest.approx(4.50)
    campi = {c["campus"]: c for c in resumo["campi"]}
    assert campi["Joaçaba"]["franquia"] == 30 and campi["Chapecó"]["laudos"] == 5


def test_coordenador_tem_coluna_propria_e_campi_fecham_com_o_total(banco):
    banco.membro("a@uni.edu.br", campus="Chapecó")
    banco.membro("prof@uni.edu.br", papel="professor", campus="Chapecó")
    banco.membro("coord@uni.edu.br", papel="coordenador", campus="Chapecó")

    resumo = institucional.resumo_mes(banco.instituicoes[INST])

    campus = {c["campus"]: c for c in resumo["campi"]}["Chapecó"]
    assert (campus["alunos"], campus["professores"], campus["coordenadores"]) == (1, 1, 1)
    assert sum(c["professores"] for c in resumo["campi"]) == resumo["professores"] == 1
    assert sum(c["coordenadores"] for c in resumo["campi"]) == resumo["coordenadores"] == 1


def test_franquia_esgotada_so_quando_o_contrato_bloqueia(banco):
    banco.membro("a@uni.edu.br")
    banco.registrar_uso_institucional(INST, institucional.mes_corrente().isoformat(), "Joaçaba", 10, 1.0)
    contexto = {"instituicao_id": INST, "campus": "Joaçaba", "bloquear_excedente": False}
    assert institucional.franquia_esgotada(contexto) is False
    assert institucional.franquia_esgotada({**contexto, "bloquear_excedente": True}) is True


# ── Acesso ────────────────────────────────────────────────────────────────────

def test_membro_ativo_ganha_plano_institucional_e_cadastro(banco):
    banco.membro("ana@uni.edu.br")
    plan = accounts.find_active_plan("ana@uni.edu.br")
    assert plan.payment_id == f"inst:{INST}"
    assert plan.plan_key == "institucional"
    fim = date.fromisoformat(banco.instituicoes[INST]["vigencia_fim"])
    assert plan.valid_until == institucional.validade_epoch({"vigencia_fim": fim.isoformat()})
    assert banco.buscar_cliente_id_por_email("ana@uni.edu.br")  # cadastro criado no 1º acesso


@pytest.mark.parametrize("ajuste", [
    lambda b: b.instituicoes[INST].update(ativa=False),
    lambda b: b.instituicoes[INST].update(vigencia_fim=(institucional.hoje() - timedelta(days=1)).isoformat()),
    lambda b: b.membros[0].update(ativo=False),
])
def test_sem_acesso_fora_do_contrato(banco, ajuste):
    banco.membro("ana@uni.edu.br")
    ajuste(banco)
    assert accounts.find_active_plan("ana@uni.edu.br") is None


def test_plano_pago_tem_prioridade(banco, monkeypatch):
    banco.membro("ana@uni.edu.br")
    monkeypatch.setattr(db, "buscar_pagamento_confirmado_por_email", lambda email, **_: ("pay_1", f"{email}|anual", None))
    monkeypatch.setattr(db, "buscar_validade_premium", lambda email: (True, "2999-01-01T00:00:00+00:00"))
    assert accounts.find_active_plan("ana@uni.edu.br").payment_id == "pay_1"


def test_login_com_senha_de_membro(client, banco, monkeypatch):
    banco.membro("ana@uni.edu.br")
    monkeypatch.setattr(db, "buscar_senha_hash_cliente", lambda email: generate_password_hash("senha-forte-123"))
    resp = client.post("/login", data={"email": "ana@uni.edu.br", "senha": "senha-forte-123"})
    assert resp.status_code == 302 and resp.headers["Location"] == "/"
    assert client.get("/laudos").status_code == 200


def test_membro_removido_perde_a_sessao(client, banco):
    banco.membro("ana@uni.edu.br")
    _sessao(client, banco, "ana@uni.edu.br")
    assert client.get("/laudos").status_code == 200

    banco.membros[0]["ativo"] = False
    institucional.esquecer_contexto(INST, "ana@uni.edu.br")

    assert client.get("/laudos").status_code == 302


def test_banco_fora_do_ar_nao_derruba_a_turma(client, banco):
    banco.membro("ana@uni.edu.br")
    _sessao(client, banco, "ana@uni.edu.br")
    banco.disponivel = False
    assert client.get("/laudos").status_code == 200


# ── Laudos contam na franquia ─────────────────────────────────────────────────

FAKE_RESULT = {
    "success": True, "exam_type": "joelho", "analysis": "## 1. IDENTIFICAÇÃO DO EXAME\nlaudo institucional",
    "references_used": 0, "model_used": "gemini-2.5-flash", "num_images": 1,
    "usage": [{"model": "gemini-2.5-flash", "input_tokens": 1_000_000, "output_tokens": 0}], "cache_hit": False,
}


def _analisar(client):
    return client.post(
        "/analyze",
        data={
            "exam_image": (io.BytesIO(b"fake-image-bytes"), "joelho.jpg"),
            "privacy_consent": "accepted", "responsible_name": "Ana", "responsible_role": "Ortopedista",
            "responsible_register": "CRM-SP 123456", "description": "dor no joelho",
        },
        content_type="multipart/form-data",
    )


@pytest.fixture()
def analise_fake(monkeypatch):
    monkeypatch.setattr(analyzer, "analyze_exam_from_bytes", MagicMock(return_value=dict(FAKE_RESULT)))
    monkeypatch.setattr(professional, "exigir_termo", lambda: None)
    monkeypatch.setattr(db, "salvar_analise_com_imagens", lambda *a, **k: "analise-1")


def test_laudo_soma_no_campus_do_aluno(client, banco, analise_fake):
    banco.membro("ana@uni.edu.br", campus="Xanxerê")
    _sessao(client, banco, "ana@uni.edu.br")

    assert _analisar(client).status_code == 200

    uso = banco.buscar_uso_institucional(INST, institucional.mes_corrente().isoformat())
    assert uso == [{"campus": "Xanxerê", "laudos": 1, "custo_usd": pytest.approx(0.30)}]


def test_franquia_acabou_e_contrato_bloqueia(client, banco, analise_fake):
    banco.instituicoes[INST]["bloquear_excedente"] = True
    banco.membro("ana@uni.edu.br")
    banco.registrar_uso_institucional(INST, institucional.mes_corrente().isoformat(), "Joaçaba", 10, 0)
    _sessao(client, banco, "ana@uni.edu.br")

    resp = _analisar(client)

    assert resp.status_code == 302
    analyzer.analyze_exam_from_bytes.assert_not_called()
    with client.session_transaction() as sessao:
        assert any("franquia" in msg for _, msg in sessao.get("_flashes", []))


def test_sem_vinculo_nao_registra_uso(banco):
    assert institucional.registrar_uso(None, 0.12) is False
    assert banco.uso == {}


def test_finish_analysis_do_worker_registra_uso(banco, monkeypatch):
    monkeypatch.setattr(db, "salvar_analise_com_imagens", lambda *a, **k: "analise-1")
    contexto = {"instituicao_id": INST, "campus": "Chapecó"}
    jobs._finish_analysis(
        dict(FAKE_RESULT), mode="premium", images=[], image_meta=[], persist={}, cost_scopes=[],
        exclude_gemini_cost=False, display_extra=None, t0=0, instituicao=contexto,
    )
    uso = banco.buscar_uso_institucional(INST, institucional.mes_corrente().isoformat())
    assert uso[0]["campus"] == "Chapecó" and uso[0]["laudos"] == 1


# ── Painel da coordenação ─────────────────────────────────────────────────────

def test_aluno_nao_ve_o_painel(client, banco):
    banco.membro("ana@uni.edu.br")
    _sessao(client, banco, "ana@uni.edu.br")
    assert client.get("/instituicao").status_code == 302
    assert client.get(f"/instituicao/{INST}/uso.csv").status_code == 404


def test_coordenacao_ve_o_painel_sem_custo_de_ia(client, banco):
    banco.membro("coord@uni.edu.br", papel="coordenador")
    banco.membro("ana@uni.edu.br")
    _sessao(client, banco, "coord@uni.edu.br")

    html = client.get("/instituicao").get_data(as_text=True)
    assert "Unoesc Fisioterapia" in html and "ana@uni.edu.br" in html
    assert "Custo de IA" not in html and 'href="/instituicao"' in html

    csv = client.get(f"/instituicao/{INST}/uso.csv").get_data(as_text=True)
    assert "custo_ia_usd" not in csv and "TOTAL" in csv
    linhas = [linha.split(";") for linha in csv.lstrip("\ufeff").splitlines()]  # o CSV usa ";"
    assert linhas[0][3:5] == ["professores", "coordenadores"]
    total = next(linha for linha in linhas if linha[1] == "TOTAL")
    assert total[3:5] == ["0", "1"]  # a coordenação não entra como professor


def test_coordenacao_nao_ve_outra_instituicao(client, banco):
    banco.membro("coord@uni.edu.br", papel="coordenador")
    _sessao(client, banco, "coord@uni.edu.br")
    assert client.get(f"/instituicao/{OUTRA}/membros.csv").status_code == 404
    assert client.post(f"/instituicao/{OUTRA}/membros", data={"lista": "x@uni.edu.br"}).status_code == 404


def test_coordenacao_inclui_turma_mas_nao_coordenadores(client, banco):
    banco.membro("coord@uni.edu.br", papel="coordenador")
    _sessao(client, banco, "coord@uni.edu.br")

    resp = client.post(
        f"/instituicao/{INST}/membros",
        data={
            "arquivo": (io.BytesIO("email;nome;papel\nnovo@uni.edu.br;Novo;aluno\nchefe@uni.edu.br;Chefe;coordenador\n".encode("latin-1")), "turma.csv"),
            "papel_padrao": "aluno", "campus_padrao": "Videira",
        },
        content_type="multipart/form-data",
    )

    assert resp.status_code == 302
    emails = {m["email"]: m for m in banco.membros}
    assert emails["novo@uni.edu.br"]["campus"] == "Videira"
    assert "chefe@uni.edu.br" not in emails


def test_coordenacao_remove_aluno_mas_nao_a_si_mesma(client, banco):
    coord = banco.membro("coord@uni.edu.br", papel="coordenador")
    aluno = banco.membro("ana@uni.edu.br")
    _sessao(client, banco, "coord@uni.edu.br")

    client.post(f"/instituicao/{INST}/membros/{aluno['id']}", data={"ativo": "0"})
    client.post(f"/instituicao/{INST}/membros/{coord['id']}", data={"ativo": "0"})

    assert aluno["ativo"] is False
    assert coord["ativo"] is True


# ── Admin ─────────────────────────────────────────────────────────────────────

def _admin(client):
    client.post("/admin/entrar", data={"key": config.get_admin_key()})


def test_admin_cadastra_instituicao(client, banco):
    _admin(client)
    fim = (institucional.hoje() + timedelta(days=365)).isoformat()
    resp = client.post("/admin/instituicoes", data={
        "nome": "Unoesc — Campus Novo", "vigencia_fim": fim, "franquia_por_aluno": "15",
        "preco_aluno_mes": "19,90", "preco_excedente": "1,50", "bloquear_excedente": "0", "ativa": "1",
    })
    assert resp.status_code == 302
    nova = next(i for i in banco.instituicoes.values() if i["nome"] == "Unoesc — Campus Novo")
    assert nova["franquia_por_aluno"] == 15 and nova["preco_aluno_mes"] == pytest.approx(19.90)
    html = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Custo de IA" in html and "Salvar contrato" in html


def test_admin_recusa_vigencia_invertida(client, banco):
    _admin(client)
    hoje = institucional.hoje()
    client.post("/admin/instituicoes", data={
        "nome": "X", "vigencia_inicio": hoje.isoformat(), "vigencia_fim": (hoje - timedelta(days=1)).isoformat(),
    })
    assert all(i["nome"] != "X" for i in banco.instituicoes.values())


def test_paginas_de_admin_exigem_admin(client, banco):
    assert client.get("/admin/instituicoes").status_code == 403
    assert client.get(f"/admin/instituicoes/{INST}").status_code == 403


# ── Convites por e-mail ───────────────────────────────────────────────────────

@pytest.fixture()
def smtp(monkeypatch):
    from core import mailer

    enviados = []
    monkeypatch.setenv("SMTP_HOST", "smtp.teste")
    monkeypatch.setenv("SMTP_FROM", "noreply@teste")
    monkeypatch.setenv("APP_BASE_URL", "https://app.teste")
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body, headers=None: enviados.append((to, subject, body)) or to != "falha@uni.edu.br")
    return enviados


def test_convites_vao_so_para_pendentes_ativos_dentro_da_vigencia(banco, smtp):
    banco.membro("ana@uni.edu.br", campus="Videira")
    banco.membro("ja@uni.edu.br")["convite_enviado_em"] = "2026-12-01T00:00:00+00:00"
    banco.membro("saiu@uni.edu.br", ativo=False)
    banco.membro("falha@uni.edu.br")
    banco.membro("futuro@outra.edu.br", instituicao_id=OUTRA)
    banco.instituicoes[OUTRA]["vigencia_inicio"] = (institucional.hoje() + timedelta(days=5)).isoformat()

    resultado = institucional.enviar_convites("https://app.teste", 100)

    assert resultado == {"enviados": 1, "falhas": 1, "fora_da_vigencia": 0}  # filtrado antes do limite
    assert sorted(to for to, _, _ in smtp) == ["ana@uni.edu.br", "falha@uni.edu.br"]
    _, assunto, corpo = next(e for e in smtp if e[0] == "ana@uni.edu.br")
    assert "Unoesc Fisioterapia" in assunto
    assert "https://app.teste/acesso?email=ana%40uni.edu.br" in corpo
    marcados = {m["email"] for m in banco.membros if m.get("convite_enviado_em")}
    assert marcados == {"ana@uni.edu.br", "ja@uni.edu.br"}  # falha fica pendente para a próxima rodada


def test_contrato_encerrado_nao_trava_o_lote_do_cron(banco, smtp):
    for i in range(3):  # os pendentes mais antigos são de um contrato que ainda não começou
        banco.membro(f"futuro{i}@outra.edu.br", instituicao_id=OUTRA)
    banco.instituicoes[OUTRA]["vigencia_inicio"] = (institucional.hoje() + timedelta(days=5)).isoformat()
    banco.membro("ana@uni.edu.br")

    assert institucional.enviar_convites("https://app.teste", 2)["enviados"] == 1
    assert [to for to, _, _ in smtp] == ["ana@uni.edu.br"]


def test_poll_publico_do_trial_continua_limitado_por_ip(client):
    status = [client.get("/trial/analyze/status/x", headers={"Cookie": f"{security.PREMIUM_COOKIE}=forjado{i}"}).status_code
              for i in range(65)]
    assert 429 in status


def test_coordenacao_envia_convites_em_lotes(client, banco, smtp, monkeypatch):
    monkeypatch.setattr(institucional, "CONVITES_POR_CLIQUE", 2)
    banco.membro("coord@uni.edu.br", papel="coordenador")["convite_enviado_em"] = "2026-12-01T00:00:00+00:00"
    for i in range(3):
        banco.membro(f"a{i}@uni.edu.br")
    banco.membro("outra@outra.edu.br", instituicao_id=OUTRA)
    _sessao(client, banco, "coord@uni.edu.br")

    html = client.get("/instituicao").get_data(as_text=True)
    assert "<strong>3</strong> membro(s)" in html and "Enviar convites (2 agora)" in html

    resp = client.post(f"/instituicao/{INST}/convites")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/instituicao#convites")
    assert len(smtp) == 2
    client.post(f"/instituicao/{INST}/convites")
    assert sorted(to for to, _, _ in smtp) == ["a0@uni.edu.br", "a1@uni.edu.br", "a2@uni.edu.br"]
    assert client.post(f"/instituicao/{OUTRA}/convites").status_code == 404


def test_sem_smtp_painel_mostra_aviso_pronto_e_nao_envia(client, banco, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "")
    banco.membro("coord@uni.edu.br", papel="coordenador")
    banco.membro("ana@uni.edu.br")
    _sessao(client, banco, "coord@uni.edu.br")

    html = client.get("/instituicao").get_data(as_text=True)
    assert "ainda não está configurado" in html and "/acesso com o e-mail institucional" in html

    client.post(f"/instituicao/{INST}/convites")
    assert not any(m.get("convite_enviado_em") for m in banco.membros)


def test_cron_de_convites_exige_segredo(client, banco, smtp, monkeypatch):
    banco.membro("ana@uni.edu.br")
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert client.get("/cron/convites").status_code == 503
    monkeypatch.setenv("CRON_SECRET", "s3gredo")
    assert client.get("/cron/convites", headers={"Authorization": "Bearer errado"}).status_code == 401
    resp = client.get("/cron/convites", headers={"Authorization": "Bearer s3gredo"})
    assert resp.status_code == 200 and resp.get_json()["enviados"] == 1


def test_acesso_vem_com_email_do_convite(client):
    html = client.get("/acesso?email=ana%40uni.edu.br").get_data(as_text=True)
    assert 'value="ana@uni.edu.br"' in html


# ── Carga: turma no mesmo IP e franquia entre instâncias ──────────────────────

def test_turma_atras_do_mesmo_ip_nao_divide_o_limite_de_login(client, banco, monkeypatch):
    monkeypatch.setattr(db, "buscar_senha_hash_cliente", lambda email: generate_password_hash("senha-forte-123"))
    for i in range(15):
        banco.membro(f"a{i}@uni.edu.br")
    status = [client.post("/login", data={"email": f"a{i}@uni.edu.br", "senha": "senha-forte-123"}).status_code
              for i in range(15)]
    assert status.count(302) == 15
    erradas = [client.post("/login", data={"email": "a0@uni.edu.br", "senha": "errada"}).status_code for _ in range(12)]
    assert 429 in erradas  # o limite por conta continua valendo


def test_franquia_com_bloqueio_le_o_uso_atual_sem_cache(banco):
    banco.membro("a@uni.edu.br")
    contexto = {"instituicao_id": INST, "campus": "Joaçaba", "bloquear_excedente": True}
    assert institucional.franquia_esgotada(contexto) is False
    # outra instância da Vercel registrou os laudos: este processo não viu
    banco.registrar_uso_institucional(INST, institucional.mes_corrente().isoformat(), "Joaçaba", 10, 0)
    assert institucional.franquia_esgotada(contexto) is True


# ── Migration ─────────────────────────────────────────────────────────────────

def test_migration_cria_tabelas_com_rls_e_funcao_fechada():
    sql = MIGRATION.read_text(encoding="utf-8")
    for tabela in ("instituicoes", "instituicao_membros", "uso_institucional"):
        assert f"create table if not exists public.{tabela}" in sql
    assert "enable row level security" in sql
    assert re.search(r"revoke all on function public\.registrar_uso_institucional\(.*\)\s+from public, anon, authenticated", sql)


def test_valor_em_reais_no_formato_brasileiro():
    from web import presentation

    assert presentation.format_brl(1234.5) == "R$ 1.234,50"
    assert presentation.format_brl(None) == "R$ 0,00"
