"""PWA e app Android: entrada do app, manifesto, service worker, assetlinks e política de privacidade."""

import os

from flask import Blueprint, abort, current_app, jsonify, make_response, redirect, render_template, url_for

from web import loja, security

bp = Blueprint("app_loja", __name__)

# Atualize a data sempre que o texto de templates/politica_privacidade.html mudar.
POLITICA_VERSAO = "25/12/2026"


@bp.route("/app")
def entrada():
    """Página inicial do app da Play Store (start URL da Trusted Web Activity)."""
    return loja.marcar_app(make_response(redirect(url_for("analysis.index"))), security.secure_cookie())


@bp.route("/manifest.webmanifest")
def manifesto():
    static_url = current_app.jinja_env.globals["static_url"]

    def icone(arquivo: str, tamanho: int, purpose: str) -> dict:
        return {"src": static_url(arquivo), "sizes": f"{tamanho}x{tamanho}", "type": "image/png", "purpose": purpose}

    resp = jsonify({
        "id": "/",
        "name": "Three Health",
        "short_name": "Three Health",
        "description": "Apoio à leitura de exames musculoesqueléticos para profissionais de saúde.",
        "lang": "pt-BR",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f4f7fb",
        "theme_color": "#ffffff",
        "categories": ["medical", "health"],
        "icons": [
            icone("icons/icon-192.png", 192, "any"),
            icone("icons/icon-512.png", 512, "any"),
            icone("icons/icon-maskable-512.png", 512, "maskable"),
        ],
    })
    resp.mimetype = "application/manifest+json"
    return resp


@bp.route("/sw.js")
def service_worker():
    # Servido na raiz (e não em /static) para o escopo valer para o site todo.
    resp = make_response(render_template("sw.js", offline_url=url_for("app_loja.offline")))
    resp.mimetype = "text/javascript"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.route("/offline")
def offline():
    """Única página guardada no aparelho; não tem dado nenhum."""
    return render_template("offline.html")


@bp.route("/.well-known/assetlinks.json")
def assetlinks():
    links = loja.asset_links()
    if links is None:
        abort(404)
    return jsonify(links)


@bp.route("/privacidade")
def privacidade():
    """Política de privacidade pública (exigida pela Play Store e pela LGPD)."""
    return render_template(
        "politica_privacidade.html",
        versao=POLITICA_VERSAO,
        controlador=os.environ.get("PRIVACY_CONTROLLER", "").strip(),
        contato=os.environ.get("PRIVACY_CONTACT_EMAIL", "").strip(),
    )
