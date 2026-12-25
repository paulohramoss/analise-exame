"""PWA, app Android sem venda (web/loja.py) e política de privacidade."""

import pytest
from flask import Flask, request

from web import loja

FP = ":".join(["AB"] * 32)


def _abrir_app(client):
    resp = client.get("/app")
    assert resp.status_code == 302 and resp.headers["Location"] == "/"


def test_manifesto_aponta_para_icones_que_existem(client):
    resp = client.get("/manifest.webmanifest")
    assert resp.mimetype == "application/manifest+json"
    dados = resp.get_json()
    assert {i["purpose"] for i in dados["icons"]} == {"any", "maskable"}
    for icone in dados["icons"]:
        assert client.get(icone["src"]).status_code == 200


def test_service_worker_so_guarda_a_pagina_offline(client):
    resp = client.get("/sw.js")
    corpo = resp.get_data(as_text=True)
    assert resp.mimetype == "text/javascript"
    assert "'/offline'" in corpo
    assert "cache.put" not in corpo and "addAll" not in corpo
    assert "Set-Cookie" not in resp.headers
    assert "http" not in client.get("/offline").get_data(as_text=True)  # abre sem rede


@pytest.mark.parametrize("path", ["/", "/login", "/acesso", "/trial"])
def test_app_nao_mostra_preco_nem_link_de_compra(client, path):
    normal = client.get(path).get_data(as_text=True)
    assert 'href="/planos' in normal or 'href="/checkout' in normal
    _abrir_app(client)
    html = client.get(path).get_data(as_text=True)
    for proibido in ('href="/planos', 'href="/checkout', "R$", "Contratar", "Assinar", "Escolha o plano"):
        assert proibido not in html


@pytest.mark.parametrize("path", ["/planos", "/checkout", "/checkout/pending"])
def test_app_bloqueia_paginas_de_venda(client, path):
    _abrir_app(client)
    resp = client.get(path)
    assert resp.status_code == 403
    assert "R$" not in resp.get_data(as_text=True)


def test_app_bloqueia_cobranca(client):
    _abrir_app(client)
    assert client.post("/checkout/pay", data={"name": "x"}).status_code == 403


def test_app_sem_sessao_pede_login_em_vez_de_plano(client):
    _abrir_app(client)
    html = client.get("/laudos", follow_redirects=True).get_data(as_text=True)
    assert "entre com sua conta" in html and "contrate um plano" not in html


def test_site_continua_vendendo(client):
    assert client.get("/planos").status_code == 200
    assert client.get("/checkout").status_code == 200


def test_assetlinks_so_com_configuracao_valida(client, monkeypatch):
    assert client.get("/.well-known/assetlinks.json").status_code == 404
    monkeypatch.setenv("ANDROID_PACKAGE_NAME", "br.com.threehealth.app")
    monkeypatch.setenv("ANDROID_CERT_FINGERPRINTS", "invalido")
    assert loja.asset_links() is None
    monkeypatch.setenv("ANDROID_CERT_FINGERPRINTS", f"{FP.lower()}, {FP}")
    alvo = client.get("/.well-known/assetlinks.json").get_json()[0]["target"]
    assert alvo["package_name"] == "br.com.threehealth.app"
    assert alvo["sha256_cert_fingerprints"] == [FP, FP]


def test_politica_de_privacidade_publica(client, monkeypatch):
    html = client.get("/privacidade").get_data(as_text=True)
    assert 'id="exclusao"' in html and "Fale conosco" not in html
    monkeypatch.setenv("PRIVACY_CONTACT_EMAIL", "privacidade@exemplo.com.br")
    assert "mailto:privacidade@exemplo.com.br" in client.get("/privacidade").get_data(as_text=True)
    assert 'href="/privacidade"' in client.get("/login").get_data(as_text=True)


def test_politica_cobre_o_link_do_paciente(client):
    html = client.get("/privacidade").get_data(as_text=True)
    assert 'id="paciente"' in html and "Programa de exercícios" in html
    pagina = client.application.jinja_env.loader.get_source(client.application.jinja_env, "programa_paciente.html")[0]
    assert 'href="/privacidade#paciente"' in pagina


def test_sentry_inicia_e_nao_recebe_dado_clinico(monkeypatch):
    """Com o SDK de verdade: opção desconhecida derrubaria o app na partida."""
    import sentry_sdk
    from sentry_sdk.transport import Transport

    import app as app_module

    enviados = []
    # Montado em pedaços: o Sentry anexa trechos do código-fonte, e o texto
    # inteiro escrito aqui apareceria no evento sem ser vazamento.
    segredo = "-".join(["dor", "no", "joelho"])

    class Captura(Transport):
        def capture_envelope(self, envelope):
            enviados.append(repr([item.payload.json for item in envelope.items]))

    init_real = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: init_real(**kw, transport=Captura))
    monkeypatch.setenv("SENTRY_DSN", "https://chave@sentry.invalid/1")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1")  # também cobre os spans
    try:
        app_module._init_sentry()
        teste = Flask("teste_sentry")

        @teste.route("/quebra", methods=["POST"])
        def quebra():
            descricao = request.form["descricao"]
            raise RuntimeError(f"falhou com {len(descricao)} letras")

        @teste.route("/p/<token>")
        def paciente(token):
            raise RuntimeError("falhou no link")

        teste.test_client().get(f"/p/{segredo}")
        teste.test_client().post(
            f"/quebra?busca={segredo}", data={"descricao": segredo}, headers={"Cookie": f"s={segredo}", "X-Teste": segredo},
        )
        sentry_sdk.flush()
    finally:
        monkeypatch.delenv("SENTRY_DSN")  # o SDK também lê a variável
        init_real()  # desliga para os outros testes
    erro = "".join(enviados)
    assert "falhou com 13 letras" in erro
    assert "falhou no link" in erro and "/p/<token>" in erro
    assert segredo not in erro
