"""Hooks de requisição: sessão, CSRF por origem, cabeçalhos, log de acesso e Jinja."""

import hashlib
import logging
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, flash, g, jsonify, make_response, redirect, render_template, request, url_for

from core.logging_config import new_trace_id, posthog_log_capture_enabled
from web import access_log, accounts, loja, presentation, security
from web import posthog as posthog_mod
from web.extensions import RateLimitExceeded

logger = logging.getLogger(__name__)
posthog_logger = logging.getLogger("posthog.logs")

# Rotas que recebem POST de fora do navegador do usuário: autenticam por
# cabeçalho próprio (X-API-Key, token do Asaas), não por cookie — CSRF não se aplica.
_CSRF_EXEMPT_PATHS = {"/webhook/asaas", "/api/analyze"}

# Sem sessão, sem log de acesso: health check do monitor e o polling de status
# (uma requisição a cada 2s por análise em andamento) só gerariam ruído.
# Arquivos do PWA também: o navegador os busca sozinho, sem ser uma visita.
_QUIET_PATH_PREFIXES = ("/static", "/health", "/sw.js", "/manifest.webmanifest", "/offline", "/.well-known/")
_QUIET_PATH_MARKERS = ("/status",)


def csp_nonce() -> str:
    """Nonce da requisição para os <script> (ver set_security_headers).

    Gerado sob demanda: só as respostas que renderizam um template com script
    recebem `script-src` com nonce. Fora de requisição (e-mail, PDF) devolve ""."""
    try:
        nonce = g.get("csp_nonce")
        if not nonce:
            nonce = g.csp_nonce = secrets.token_urlsafe(18)
        return nonce
    except RuntimeError:
        return ""


def _content_security_policy(path: str) -> str:
    policy = f"frame-ancestors {_frame_ancestors_for(path)}; base-uri 'self'; object-src 'none'"
    # Só scripts do próprio domínio ou com o nonce desta resposta. Sem
    # 'unsafe-inline': um <script> ou onclick injetado num laudo não executa.
    # Handlers inline foram trocados por data-* (static/ui.js) e listeners.
    return f"{policy}; script-src 'self' 'nonce-{csp_nonce()}'"


def _is_quiet(path: str) -> bool:
    return path.startswith(_QUIET_PATH_PREFIXES) or any(marker in path for marker in _QUIET_PATH_MARKERS)


def _host_of(url: str) -> str:
    return urlsplit(url.strip()).netloc.lower()


def _trusted_hosts() -> set[str]:
    """Hosts (host[:porta]) aceitos como origem de POST.

    Compara só o host, não o esquema: atrás do proxy da Vercel o Flask pode ver
    http enquanto o navegador manda Origin https — comparar o esquema recusaria
    todo POST legítimo em produção.
    """
    hosts = {request.host.lower()}
    candidates = [os.environ.get("APP_BASE_URL", "")] + os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    hosts.update(_host_of(c) for c in candidates if c.strip())
    return hosts


# Landing page (WordPress) que embute o /trial quando TRIAL_FRAME_ANCESTORS não está definida.
_DEFAULT_TRIAL_FRAME_ANCESTORS = ("https://threehealth.com.br", "https://www.threehealth.com.br")


def _frame_ancestors_for(path: str) -> str:
    # /trial é embutido via iframe na landing page. TRIAL_FRAME_ANCESTORS lista
    # quem pode embutir; sem a variável, só a landing oficial. "*" libera
    # qualquer site (comportamento antigo — expõe o trial a clickjacking).
    if path == "/trial":
        allowed = os.environ.get("TRIAL_FRAME_ANCESTORS", "").replace(",", " ").split()
        if allowed == ["*"]:
            return "*"
        return " ".join(["'self'", *(allowed or _DEFAULT_TRIAL_FRAME_ANCESTORS)])
    return "'self'"


def register(app: Flask, build_version: str) -> None:
    @app.before_request
    def start_request():
        g.t0 = time.time()
        g.trace_id = new_trace_id()
        g.analise_id = None
        g.cliente_id = None
        g.user_email = None
        g.is_admin = False
        g.premium_payload = None
        g.premium_revoked = False
        g.instituicao = None  # vínculo da sessão institucional (core.institucional.contexto_da_sessao)
        g.modo = None

        g.app_loja = loja.no_app()

        if request.path.startswith(_QUIET_PATH_PREFIXES):
            return
        g.visitor_id = posthog_mod.visitor_id_from_cookie(request.cookies.get(posthog_mod.VISITOR_COOKIE))
        g.new_visitor = g.visitor_id is None
        if g.new_visitor:
            g.visitor_id = posthog_mod.new_visitor_id()
        g.is_admin = security.is_admin(request)
        if g.is_admin:
            g.cliente_id = accounts.admin_cliente_id()
        else:
            security.load_premium_session()

        # Flask has no PostHog middleware. Keep one fresh SDK context active for
        # the complete request so later captures and centralized error handling
        # inherit the authenticated customer's stable UUID.
        from web.posthog import posthog_client

        if posthog_client is not None:
            context = posthog_client.new_context(fresh=True)
            context.__enter__()
            g.posthog_context = context

            # An authenticated customer id is authoritative. Browser tracing
            # headers are analytics-only fallback context for future clients.
            distinct_id = str(
                g.get("cliente_id") or request.headers.get("X-POSTHOG-DISTINCT-ID", "") or g.visitor_id
            ).strip()
            if distinct_id:
                posthog_client.identify_context(distinct_id)

            session_id = request.headers.get("X-POSTHOG-SESSION-ID", "").strip()
            if session_id:
                posthog_client.set_context_session(session_id)

    @app.teardown_request
    def close_posthog_context(_error):
        """End the request-scoped SDK context after error handlers have run."""
        context = g.pop("posthog_context", None)
        if context is not None:
            context.__exit__(None, None, None)

    @app.before_request
    def csrf_origin_check():
        """Recusa POST/PUT/PATCH/DELETE vindos de outro site (CSRF).

        Os cookies são SameSite=Lax, o que já barra a maioria dos casos; esta
        checagem fecha o resto (subdomínios irmãos, navegadores antigos). Os
        navegadores atuais enviam Origin em todo POST; sem Origin, vale o Referer;
        sem nenhum dos dois (cliente não-navegador), não há cookie de vítima a abusar.
        """
        if request.method in {"GET", "HEAD", "OPTIONS"} or request.path in _CSRF_EXEMPT_PATHS:
            return None
        source = request.headers.get("Origin") or request.headers.get("Referer")
        if not source or _host_of(source) in _trusted_hosts():
            return None
        logger.warning("Requisição recusada por origem não confiável (origin=%s, path=%s)",
                       source, security.sem_link_do_paciente(request.path))
        return jsonify({"error": "Origem da requisição não permitida."}), 403

    @app.before_request
    def bloqueia_venda_no_app():
        """No app da Play Store não há preço nem checkout (ver web/loja.py)."""
        if not g.get("app_loja") or not loja.caminho_de_venda(request.path):
            return None
        if request.method != "GET":
            return jsonify({"error": "Não é possível contratar pelo aplicativo."}), 403
        return render_template("compra_indisponivel.html"), 403

    @app.after_request
    def set_visitor_cookie(response):
        """Grava o UUID do visitante anônimo (funil de vendas; ver web/posthog.py)."""
        if g.get("new_visitor") and g.get("visitor_id"):
            response.set_cookie(
                posthog_mod.VISITOR_COOKIE, g.visitor_id, max_age=posthog_mod.VISITOR_COOKIE_MAX_AGE,
                httponly=True, samesite="Lax", secure=security.secure_cookie(),
            )
        return response

    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # Microfone só para o próprio site: a avaliação em áudio é gravada no
        # navegador (static/avaliacao-audio.js). Iframes de terceiros seguem sem acesso.
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(self), geolocation=(), payment=()")
        # CSP: impede clickjacking, <base> injetado, plugins e scripts inline
        # sem o nonce da resposta (templates usam nonce="{{ csp_nonce() }}").
        response.headers.setdefault("Content-Security-Policy", _content_security_policy(request.path))
        if security.secure_cookie():
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.after_request
    def set_cache_headers_and_log(response):
        """Impede cache de páginas HTML e agenda o log de acesso no banco."""
        trace_id = g.get("trace_id")
        if trace_id:
            response.headers["X-Trace-Id"] = trace_id

        if "text/html" in response.content_type:
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"

        if not _is_quiet(request.path):
            access_log.record(
                endpoint=security.sem_link_do_paciente(request.path),
                metodo=request.method,
                status_code=response.status_code,
                ip_address=security.get_ip(),
                user_agent=request.headers.get("User-Agent"),
                modo=g.get("modo"),
                tempo_ms=int((time.time() - g.get("t0", time.time())) * 1000),
                cliente_id=g.get("cliente_id"),
                analise_id=g.get("analise_id"),
            )
            if posthog_log_capture_enabled():
                route = request.url_rule.rule if request.url_rule is not None else "unmatched"
                posthog_logger.info(
                    "http_request_completed",
                    extra={
                        "http_method": request.method,
                        "http_route": route,
                        "http_status_code": response.status_code,
                    },
                )
        return response

    if RateLimitExceeded is not None:
        @app.errorhandler(RateLimitExceeded)
        def handle_rate_limit(error):
            message = "Muitas tentativas em pouco tempo. Aguarde alguns minutos e tente novamente."
            retry_after = getattr(error, "retry_after", None)
            if request.path.startswith(("/trial", "/api")):
                response = jsonify({"error": message})
                response.status_code = 429
            else:
                flash(message, "error")
                response = make_response(redirect(url_for("analysis.index")), 429)
            if retry_after:
                response.headers["Retry-After"] = str(retry_after)
            return response

    _register_jinja(app, build_version)


def _register_jinja(app: Flask, build_version: str) -> None:
    static_hashes: dict[str, str] = {}

    def static_url(filename: str) -> str:
        """URL de um arquivo estático com ?v=<hash do conteúdo>.

        O vercel.json manda o navegador guardar /static/* por 1 ano (immutable);
        o hash muda a URL a cada alteração do arquivo e evita CSS/JS desatualizado.
        """
        version = None if app.debug else static_hashes.get(filename)
        if version is None:
            try:
                content = Path(app.static_folder, filename).read_bytes()
            except OSError:
                return url_for("static", filename=filename)
            version = hashlib.sha256(content).hexdigest()[:10]
            static_hashes[filename] = version
        return url_for("static", filename=filename, v=version)

    app.jinja_env.globals["BUILD_VERSION"] = build_version
    app.jinja_env.globals["static_url"] = static_url
    app.jinja_env.globals["csp_nonce"] = csp_nonce
    app.jinja_env.filters["datetime_br"] = presentation.format_datetime_br
    app.jinja_env.filters["exam_label"] = presentation.format_exam_label
    app.jinja_env.filters["date_br"] = presentation.format_date_br
    app.jinja_env.filters["brl"] = presentation.format_brl
    app.jinja_env.globals["AI_ERROR_CATEGORIES"] = presentation.ERROR_CATEGORIES
