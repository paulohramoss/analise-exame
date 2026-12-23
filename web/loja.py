"""App Android (Play Store): modo sem venda, manifesto do PWA e vínculo com o domínio.

O app da loja é uma Trusted Web Activity: o mesmo site, aberto em tela cheia.
Ele abre por /app, que marca a sessão do navegador com um cookie. Nessa sessão o
app é só de consumo: quem já tem conta entra e usa, mas não há preço, link de
compra nem checkout (a política de pagamentos do Google Play não permite levar o
usuário a outro meio de pagamento). A venda segue normal no site.

Passo a passo de publicação: docs/PLAY_STORE.md.
"""

import os
import re

from flask import request

COOKIE = "th_app"
_COOKIE_VALUE = "play"

# Páginas de venda, bloqueadas dentro do app. O status de uma cobrança já feita
# (/api/payment/status) e o webhook não entram: não vendem nada.
_CAMINHOS_DE_VENDA = ("/planos", "/checkout")

_FINGERPRINT_RE = re.compile(r"^(?:[0-9A-F]{2}:){31}[0-9A-F]{2}$")
_PACOTE_RE = re.compile(r"^[A-Za-z]\w*(?:\.[A-Za-z]\w*)+$")


def no_app() -> bool:
    """True se a página foi aberta pelo app da Play Store."""
    return request.cookies.get(COOKIE) == _COOKIE_VALUE


def marcar_app(resp, secure: bool):
    """Marca a sessão do navegador como app (cookie de sessão: some ao fechar o navegador)."""
    resp.set_cookie(COOKIE, _COOKIE_VALUE, httponly=True, samesite="Lax", secure=secure)
    return resp


def caminho_de_venda(path: str) -> bool:
    return any(path == base or path.startswith(base + "/") for base in _CAMINHOS_DE_VENDA)


def asset_links() -> list[dict] | None:
    """Conteúdo de /.well-known/assetlinks.json, ou None se o app não estiver configurado.

    ANDROID_CERT_FINGERPRINTS aceita mais de um SHA-256, separados por vírgula: o da
    chave de assinatura do Google Play (obrigatório) e o da chave de envio (testes locais).
    """
    pacote = os.environ.get("ANDROID_PACKAGE_NAME", "").strip()
    fingerprints = [f.strip().upper() for f in os.environ.get("ANDROID_CERT_FINGERPRINTS", "").split(",")]
    fingerprints = [f for f in fingerprints if _FINGERPRINT_RE.match(f)]
    if not _PACOTE_RE.match(pacote) or not fingerprints:
        return None
    return [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": pacote, "sha256_cert_fingerprints": fingerprints},
    }]
