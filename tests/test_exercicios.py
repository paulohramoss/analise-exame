"""Prescrição de exercícios: biblioteca com estudos, programa do paciente e link público."""

import re
from datetime import date, timedelta

import pytest
from werkzeug.datastructures import MultiDict

from core import db, exercicios
from web import security
from tests.test_prontuario import _FakeProntuario, _login_as

# Os estudos conferidos no PubMed (PMID → DOI). Mudar a biblioteca exige conferir de novo.
ESTUDOS_CONFERIDOS = {
    "39625083": "10.1002/14651858.CD004376.pub4",
    "31475628": "10.2519/jospt.2019.0302",
    "19793213": "10.1111/j.1600-0838.2009.00949.x",
    "30808663": "10.1136/bjsports-2018-100045",
    "42486497": "10.1002/14651858.CD007912.pub3",
    "29720374": "10.1136/bmj.k1662",
    "34580864": "10.1002/14651858.CD009790.pub2",
    "25629215": "10.1002/14651858.CD004250.pub5",
    "38848304": "10.2519/jospt.2024.12453",
    "22507359": "10.1016/j.physio.2011.08.002",
    "33789434": "10.2519/jospt.2021.0302",
    "39611662": "10.2519/jospt.2024.0302",
    "34501416": "10.3390/jcm10173968",
    "29032354": "10.3899/jrheum.170424",
}


# ── Biblioteca ────────────────────────────────────────────────────────────────

def test_todo_exercicio_tem_estudo_conferido():
    assert {p: r["doi"] for p, r in exercicios.REFERENCIAS.items()} == ESTUDOS_CONFERIDOS
    for e in exercicios.BIBLIOTECA:
        assert e["refs"], e["id"]
        assert all(p in ESTUDOS_CONFERIDOS for p in e["refs"]), e["id"]
        assert e["articulacao"] in exercicios.ARTICULACOES and e["como"] and e["indicacao"]
        assert 1 <= e["series"] <= 10


def test_biblioteca_cobre_as_articulacoes_e_ids_sao_unicos():
    grupos = exercicios.biblioteca_por_articulacao()
    assert [g["articulacao"] for g in grupos] == list(exercicios.ARTICULACOES)
    ids = [e["id"] for e in exercicios.BIBLIOTECA]
    assert len(ids) == len(set(ids))
    assert grupos[0]["exercicios"][0]["referencias"][0]["doi"].startswith("10.")


# ── Itens do formulário ───────────────────────────────────────────────────────

def _form(**listas):
    form = MultiDict()
    for chave, valores in listas.items():
        for v in valores:
            form.add(chave, v)
    return form


def test_item_da_biblioteca_herda_a_dose_e_item_livre_fica_sem_referencia():
    itens, erros = exercicios.itens_from_form(_form(
        ex_id=["ponte", "", "inventado"], ex_nome=["", "Bicicleta", "Algo"],
        ex_series=["", "1", ""], ex_repeticoes=["", "20 min", ""], ex_frequencia=["", "", ""],
        ex_obs=["devagar", "", ""], ex_video=["", "https://youtu.be/x123", ""],
    ))
    assert not erros
    assert itens[0] == {"id": "ponte", "nome": "Ponte de glúteo", "series": 3, "repeticoes": "10–15",
                        "frequencia": "3x/semana", "obs": "devagar", "video": ""}
    assert itens[1]["id"] == "" and itens[1]["video"] == "https://youtu.be/x123"
    assert itens[2]["id"] == ""  # id desconhecido não ganha referência
    detalhes = exercicios.com_detalhes(itens)
    assert detalhes[0]["referencias"][0]["pmid"] == "42486497" and detalhes[1]["referencias"] == []


@pytest.mark.parametrize("campos,mensagem", [
    ({"ex_nome": ["Ponte"], "ex_series": ["12"]}, "séries vão de 1 a 10"),
    ({"ex_nome": ["Ponte"], "ex_video": ["javascript:alert(1)"]}, "https://"),
    ({"ex_nome": [""]}, "pelo menos um exercício"),
])
def test_itens_invalidos(campos, mensagem):
    _, erros = exercicios.itens_from_form(_form(**campos))
    assert any(mensagem in e for e in erros)


def test_limite_de_itens():
    itens, erros = exercicios.itens_from_form(_form(ex_nome=[f"Ex {i}" for i in range(25)]))
    assert len(itens) == exercicios.MAX_ITENS and erros


# ── Token e adesão ────────────────────────────────────────────────────────────

def test_token_e_longo_e_validado():
    token = exercicios.novo_token()
    assert exercicios.token_valido(token) and len(token) >= 30
    assert not exercicios.token_valido("curto") and not exercicios.token_valido("../../etc/passwd-aaaaaaaaaaaaa")


def test_adesao_dos_ultimos_14_dias():
    hoje = date(2026, 12, 24)
    regs = [{"data": (hoje - timedelta(days=d)).isoformat(), "dor_eva": dor} for d, dor in [(0, 2), (1, None), (3, 4), (20, 9)]]
    a = exercicios.adesao(regs, hoje=hoje)
    assert a["feitos"] == 3 and a["total"] == 14 and a["dor_media"] == 3.0 and a["fez_hoje"]
    assert a["dias"][-1] == {"data": "2026-12-24", "feito": True, "dor": 2} and len(a["dias"]) == 14
    assert exercicios.adesao([], hoje=hoje)["dor_media"] is None


# ── Rotas ─────────────────────────────────────────────────────────────────────

class _FakeProgramas(_FakeProntuario):
    def __init__(self):
        super().__init__()
        self.programas, self.registros = {}, []

    def buscar_programa(self, paciente_id, cliente_id):
        p = self.programas.get(paciente_id)
        return dict(p) if p and p["cliente_id"] == cliente_id else None

    def salvar_programa(self, paciente_id, cliente_id, titulo, orientacoes, itens, token):
        atual = self.programas.get(paciente_id)
        self.programas[paciente_id] = {
            "id": "prog-1", "paciente_id": paciente_id, "cliente_id": cliente_id, "titulo": titulo,
            "orientacoes": orientacoes, "itens": itens, "token": atual["token"] if atual else token, "ativo": True,
        }
        return "prog-1"

    def trocar_token_programa(self, programa_id, cliente_id, token):
        for p in self.programas.values():
            if p["id"] == programa_id and p["cliente_id"] == cliente_id:
                p["token"] = token
                return True
        return False

    def buscar_programa_por_token(self, token):
        return next((dict(p) for p in self.programas.values() if p["token"] == token), None)

    def registrar_execucao_programa(self, programa_id, data, dor_eva):
        self.registros = [r for r in self.registros if r["data"] != data] + [{"data": data, "dor_eva": dor_eva}]
        return True

    def listar_registros_programa(self, programa_id, desde):
        return [r for r in self.registros if r["data"] >= desde]


@pytest.fixture()
def fake(monkeypatch):
    from web import professional

    fake = _FakeProgramas()
    for name in ("buscar_sessao_cliente", "buscar_paciente", "listar_pacientes", "listar_tratamentos",
                 "listar_evolucoes", "registrar_acesso_prontuario", "buscar_programa", "salvar_programa",
                 "trocar_token_programa", "buscar_programa_por_token", "registrar_execucao_programa",
                 "listar_registros_programa"):
        monkeypatch.setattr(db, name, getattr(fake, name))
    monkeypatch.setattr(db, "listar_analises_paciente", lambda paciente_id, cliente_id: [])
    monkeypatch.setattr(db, "buscar_perfil_profissional", lambda cliente_id: {"termo_versao": professional.TERMO_VERSAO})
    monkeypatch.setattr(db, "buscar_marca_clinica", lambda cliente_id: {"clinica_nome": "Clínica Movimento"})
    return fake


def _salvar(client, paciente="pac-a"):
    return client.post(f"/pacientes/{paciente}/programa", data=MultiDict([
        ("titulo", "Joelho — fase 1"), ("orientacoes", "Dias alternados. CPF 529.982.247-25"),
        ("ex_id", "agachamento"), ("ex_nome", ""), ("ex_series", ""), ("ex_repeticoes", ""),
        ("ex_frequencia", ""), ("ex_obs", ""), ("ex_video", ""),
    ]))


def test_prontuario_mostra_a_biblioteca(client, fake):
    _login_as(client, "a@example.com")
    html = client.get("/pacientes/pac-a").get_data(as_text=True)
    assert 'id="programa"' in html and "Agachamento até a cadeira" in html and "PMID 39625083" in html
    assert "programa-exercicios.js" in html and "Salvar e gerar link do paciente" in html


def test_salvar_programa_gera_link_e_remove_identificadores(client, fake):
    _login_as(client, "a@example.com")
    resp = _salvar(client)
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/pacientes/pac-a#programa")
    prog = fake.programas["pac-a"]
    assert prog["itens"][0]["nome"] == "Agachamento até a cadeira" and "529.982.247-25" not in prog["orientacoes"]
    assert ("cliente-a", "pac-a", "programa_exercicios") in fake.acessos
    html = client.get("/pacientes/pac-a").get_data(as_text=True)
    assert f"/p/{prog['token']}" in html and "wa.me" in html and "Adesão nos últimos 14 dias: 0 de 14" in html

    token = prog["token"]
    _salvar(client)  # editar mantém o mesmo link
    assert fake.programas["pac-a"]["token"] == token


def test_programa_de_outro_profissional_da_404(client, fake):
    _login_as(client, "a@example.com")
    assert _salvar(client, paciente="pac-b").status_code == 404
    assert client.post("/pacientes/pac-b/programa/novo-link").status_code == 404
    assert not fake.programas


def test_programa_requer_login(client, fake):
    assert _salvar(client).status_code == 302 and not fake.programas


def test_paciente_abre_o_link_sem_login_e_registra(client, fake):
    _login_as(client, "a@example.com")
    _salvar(client)
    token = fake.programas["pac-a"]["token"]
    client.delete_cookie(security.PREMIUM_COOKIE)

    resp = client.get(f"/p/{token}")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "Joelho — fase 1" in html and "Clínica Movimento" in html
    assert "Agachamento até a cadeira" in html and "doi.org/10.1002/14651858.CD004376.pub4" in html
    assert "Maria" not in html and "529.982.247" not in html
    assert resp.headers["X-Robots-Tag"] == "noindex, nofollow" and "no-store" in resp.headers["Cache-Control"]
    assert resp.headers["Referrer-Policy"] == "same-origin"

    resp = client.post(f"/p/{token}/fiz", data={"dor_eva": "3"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith(f"/p/{token}?ok=1")
    assert fake.registros == [{"data": date.today().isoformat(), "dor_eva": 3}]
    client.post(f"/p/{token}/fiz", data={"dor_eva": "15"})  # fora da escala: registra sem dor
    assert fake.registros == [{"data": date.today().isoformat(), "dor_eva": None}]
    assert "Registrado hoje" in client.get(f"/p/{token}?ok=1").get_data(as_text=True)


def test_link_invalido_ou_trocado_da_404(client, fake):
    assert client.get("/p/curto").status_code == 404
    assert client.get("/p/" + "a" * 32).status_code == 404
    assert client.post("/p/" + "a" * 32 + "/fiz").status_code == 404

    _login_as(client, "a@example.com")
    _salvar(client)
    antigo = fake.programas["pac-a"]["token"]
    resp = client.post("/pacientes/pac-a/programa/novo-link")
    assert resp.status_code == 302 and fake.programas["pac-a"]["token"] != antigo
    assert client.get(f"/p/{antigo}").status_code == 404


def test_migration_cria_as_tabelas_com_rls():
    from pathlib import Path

    sql = (Path(__file__).resolve().parents[1] / "supabase_migrations" / "2026-12-24-programa-exercicios.sql").read_text()
    assert "create table if not exists public.programas_exercicio" in sql
    assert "create table if not exists public.programa_registros" in sql
    assert "unique (programa_id, data)" in sql and "enable row level security" in sql
    assert not re.search(r"\b(nome|cpf)\b\s+text", sql)


def test_segredo_do_link_nao_vai_para_o_log_de_acesso(client, fake, monkeypatch):
    from web import access_log

    linhas = []
    monkeypatch.setattr(access_log, "record", lambda **entry: linhas.append(entry["endpoint"]))
    token = "Ab-_" * 8
    client.get(f"/p/{token}")
    client.post(f"/p/{token}/fiz")
    client.get(f"/p/{token}/nao-existe")
    client.get("/planos")
    assert linhas == ["/p/<token>", "/p/<token>/fiz", "/p/<token>/nao-existe", "/planos"]


class _Tabelas:
    """Banco em memória com filtro, ordem e o teto de 1000 linhas por consulta do Supabase."""

    def __init__(self, **tabelas):
        self.tabelas = tabelas

    def table(self, nome):
        return _Consulta(self.tabelas.get(nome, []))


class _Consulta:
    def __init__(self, linhas):
        self.linhas, self.colunas, self.faixa = list(linhas), "", (0, 999)

    def select(self, colunas):
        self.colunas = [c.strip() for c in colunas.split(",")]
        return self

    def eq(self, coluna, valor):
        self.linhas = [r for r in self.linhas if r.get(coluna) == valor]
        return self

    def in_(self, coluna, valores):
        self.linhas = [r for r in self.linhas if r.get(coluna) in valores]
        return self

    def order(self, coluna, desc=False):
        if desc:
            self.linhas.sort(key=lambda r: r[coluna], reverse=True)
        return self

    def limit(self, n):
        self.faixa = (0, n - 1)
        return self

    def range(self, inicio, fim):
        self.faixa = (inicio, fim)
        return self

    def execute(self):
        inicio, fim = self.faixa
        dados = [{c: r[c] for c in self.colunas if c in r} for r in self.linhas[inicio:min(fim, inicio + 999) + 1]]
        return type("Resposta", (), {"data": dados})()


def _banco(registros, exportado_em=None):
    programa = {"titulo": "Joelho", "itens": [{"nome": "Ponte"}], "token": "segredo-do-link",
                "updated_at": "2026-12-01T00:00:00+00:00"}
    return _Tabelas(
        clientes=[{"id": "cli-a", "email": "a@example.com", "dados_exportados_em": exportado_em}],
        pacientes=[{"id": "pac-a", "cliente_id": "cli-a", "updated_at": "2026-12-01T00:00:00+00:00"}],
        programas_exercicio=[{**programa, "id": "prog-a", "cliente_id": "cli-a", "paciente_id": "pac-a"},
                             {**programa, "id": "prog-b", "cliente_id": "cli-b", "paciente_id": "pac-b"}],
        programa_registros=registros,
    )


def _registro(programa_id="prog-a", data="2026-12-10", dor=3):
    return {"programa_id": programa_id, "data": data, "dor_eva": dor, "created_at": f"{data[:10]}T12:00:00+00:00"}


def test_exportacao_traz_programas_e_todos_os_registros(monkeypatch):
    registros = [_registro() for _ in range(1500)] + [_registro("prog-b", dor=9)]
    monkeypatch.setattr(db, "_get_client", lambda: _banco(registros))
    monkeypatch.setattr(db, "_exportar_prontuarios", lambda *_: [])
    programas = db.exportar_dados_cliente("cli-a")["programas_exercicio"]
    assert [p["id"] for p in programas] == ["prog-a"] and programas[0]["itens"] == [{"nome": "Ponte"}]
    assert len(programas[0]["registros"]) == 1500 and programas[0]["registros"][0]["dor_eva"] == 3
    assert "segredo-do-link" not in str(programas)


def test_exportacao_falha_em_vez_de_vir_sem_os_programas(monkeypatch):
    def quebra(*_):
        raise RuntimeError("banco fora")

    monkeypatch.setattr(db, "_get_client", lambda: _banco([]))
    monkeypatch.setattr(db, "_exportar_prontuarios", lambda *_: [])
    monkeypatch.setattr(db, "_exportar_programas", quebra)
    assert db.exportar_dados_cliente("cli-a") is None


@pytest.mark.parametrize("dia,em_dia", [("2026-12-10", True), ("2026-12-20", False)])
def test_registro_do_paciente_depois_da_copia_desatualiza_a_copia(monkeypatch, dia, em_dia):
    banco = _banco([_registro(data=dia)], exportado_em="2026-12-15T00:00:00+00:00")
    monkeypatch.setattr(db, "_get_client", lambda: banco)
    assert db.resumo_backup_prontuarios("cli-a")["copia_em_dia"] is em_dia


def test_dor_registrada_hoje_continua_selecionada(client, fake):
    _login_as(client, "a@example.com")
    _salvar(client)
    token = fake.programas["pac-a"]["token"]
    html = client.get(f"/p/{token}").get_data(as_text=True)
    assert 'value="3" selected' not in html  # nada registrado ainda: fica "Prefiro não dizer"
    client.post(f"/p/{token}/fiz", data={"dor_eva": "3"})
    html = client.get(f"/p/{token}?ok=1").get_data(as_text=True)
    assert '<option value="3" selected>3</option>' in html and html.count(" selected>") == 1


def test_biblioteca_mostra_so_o_nome_e_a_indicacao_vai_junto(client, fake):
    _login_as(client, "a@example.com")
    html = client.get("/pacientes/pac-a").get_data(as_text=True)
    assert ">Agachamento até a cadeira</option>" in html  # sem a indicação colada no nome (cortava em tela estreita)
    assert 'data-indicacao="Artrose de joelho; dor patelofemoral"' in html
    _salvar(client)
    html = client.get("/pacientes/pac-a").get_data(as_text=True)
    assert "Indicação: Artrose de joelho; dor patelofemoral. Base: Lawford BJ et al." in html
