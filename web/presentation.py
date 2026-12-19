"""Formatação para templates, leitura de formulários e mensagens ao usuário."""

import logging
from datetime import date, datetime

from flask import request

from core import annotations, idioma, lab_tests
from core.analyzer import pretty_model_name
from web import config, security

STRUCTURED_EXAM_TYPES = {"dinamometria", "laboratorial", "folicular", "correlacao"}

_EXAM_LABELS = {
    "joelho": "Joelho",
    "coluna": "Coluna Vertebral",
    "ombro": "Ombro",
    "quadril": "Quadril",
    "pe_tornozelo": "Pé e Tornozelo",
    "mao_punho": "Mão e Punho",
    "cotovelo": "Cotovelo",
    "geral": "Região Ortopédica",
    "dinamometria": "Dinamometria",
    "laboratorial": "Exames Laboratoriais",
    "folicular": "US Transvaginal — Controle Folicular",
    "correlacao": "Correlação de Exames",
}


# "A IA errou isso": um clique por categoria. tipo segue o vocabulário de feedbacks_ia.
ERROR_CATEGORIES = {
    "achado_inventado": {"label": "Apontou achado que não existe", "tipo": "falso_positivo"},
    "achado_perdido": {"label": "Deixou passar um achado", "tipo": "falso_negativo"},
    "alerta_perdido": {"label": "Deixou passar sinal de alerta", "tipo": "falso_negativo"},
    "alerta_indevido": {"label": "Alerta sem motivo", "tipo": "falso_positivo"},
    "regiao_lado": {"label": "Região ou lado errado", "tipo": "correcao"},
    "classificacao": {"label": "Grau ou classificação errada", "tipo": "correcao"},
}


# ── Formulários ───────────────────────────────────────────────────────────────


def has_privacy_consent() -> bool:
    value = (request.form.get("privacy_consent") or "").strip().lower()
    return value in {"accepted", "on", "true", "1", "yes"}


def form_text(name: str, max_length: int = 120) -> str:
    value = (request.form.get(name) or "").strip()
    return " ".join(value.split())[:max_length]


def responsible_info_from_form() -> dict[str, str]:
    return {
        "name": form_text("responsible_name"),
        "role": form_text("responsible_role", 80),
        "register": form_text("responsible_register", 80),
        "organization": form_text("responsible_organization", 120),
    }


def responsible_info_from_row(row: dict | None) -> dict[str, str]:
    row = row or {}
    return {
        "name": row.get("responsavel_nome") or "",
        "role": row.get("responsavel_perfil") or "",
        "register": row.get("responsavel_registro") or "",
        "organization": row.get("responsavel_instituicao") or "",
    }


def split_validation_lines(value: str, limit: int = 12) -> list[str]:
    lines = []
    for line in (value or "").replace(";", "\n").splitlines():
        cleaned = " ".join(line.strip().split())
        if cleaned:
            lines.append(cleaned[:400])
        if len(lines) >= limit:
            break
    return lines


def score_value(value, default: int = 100) -> int:
    try:
        score = int(value)
    except Exception:
        score = default
    return max(0, min(score, 100))


def feedback_source_for_role(role: str = "") -> str:
    role_lower = (role or "").lower()
    if "radiologista" in role_lower or "laudista" in role_lower:
        return "radiologista"
    if security.is_admin(request):
        return "admin"
    return "medico"


def detect_modalidade(user_description: str) -> str | None:
    """Detecta a modalidade de imagem pela descrição do usuário."""
    desc = (user_description or "").lower()
    if any(k in desc for k in ["ressonância", "ressonancia", " rm ", "rm:", "mri", "ressonância magnética"]):
        return "RM"
    if any(k in desc for k in ["raio-x", "raio x", "radiografia", " rx ", "rx:", "x-ray"]):
        return "RX"
    if any(k in desc for k in ["tomografia", " tc ", "tc:", "ct scan"]):
        return "TC"
    if any(k in desc for k in ["ultrassom", "ultrassonografia", " us ", "us:", "ultrasound"]):
        return "US"
    return None


# ── Filtros de template ───────────────────────────────────────────────────────


def format_exam_label(value: str | None) -> str:
    key = (value or "").strip().lower()
    return _EXAM_LABELS.get(key, (value or "Exame Ortopédico").replace("_", " ").title())


def format_datetime_br(value) -> str:
    if not value:
        return "Data não informada"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
        if getattr(dt, "tzinfo", None) and config.LOCAL_TZ:
            dt = dt.astimezone(config.LOCAL_TZ)
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(value)


def format_date_br(value) -> str:
    """Data (date ou "AAAA-MM-DD…") como DD/MM/AAAA."""
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value.strftime("%d/%m/%Y")


def format_brl(value) -> str:
    """Valor em reais no formato brasileiro: 1234.5 → "R$ 1.234,50"."""
    try:
        numero = float(value or 0)
    except (TypeError, ValueError):
        numero = 0.0
    return "R$ " + f"{numero:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


# ── Resultado da análise ──────────────────────────────────────────────────────


def build_consensus_info(model_used: str = "", analysis: str = "") -> dict:
    model_text = model_used or ""
    lower_model = model_text.lower()
    dual = "claude" in lower_model and "consenso" in lower_model
    strong_count, moderate_count = idioma.contar_etiquetas(analysis)

    if dual:
        # model_used = "<gemini> + <claude> → consenso" (ver analyzer._produce_final_analysis)
        model_names = model_text.split("→")[0].split("+")
        model_a = pretty_model_name(model_names[0]) if model_names else "Gemini"
        model_b = pretty_model_name(model_names[1]) if len(model_names) > 1 else "Claude"
        return {
            "enabled": True,
            "status": "Consenso dual concluído",
            "label": "Gemini + Claude",
            "description": ("Dois modelos analisaram o exame de forma independente. A síntese final prioriza achados convergentes e rebaixa ou descarta achados com evidência insuficiente."),
            "model_a": model_a,
            "model_b": model_b,
            "strong_count": strong_count,
            "moderate_count": moderate_count,
        }

    return {
        "enabled": False,
        "status": "Análise por IA concluída",
        "label": model_text or "Modelo principal",
        "description": ("Laudo gerado pelo modelo principal configurado no servidor. A revisão clínica do profissional responsável continua obrigatória."),
        "model_a": model_text or "Modelo principal",
        "model_b": "",
        "strong_count": strong_count,
        "moderate_count": moderate_count,
    }


def exam_type_label(exam_type: str, laudo_idioma: str | None = None) -> str:
    """Região/tipo do exame para exibição ("pe_tornozelo" → "Pé e Tornozelo" / "Foot and ankle").

    Em português, o mesmo rótulo do laudo salvo (format_exam_label): a tela do
    resultado e o histórico mostram o mesmo nome.
    """
    exam_type = exam_type or ""
    if idioma.em_ingles(laudo_idioma) and exam_type in idioma.REGIOES_EN:
        return idioma.REGIOES_EN[exam_type]
    return format_exam_label(exam_type)


def result_view(result: dict) -> dict:
    """Campos comuns de um resultado de análise para a resposta (JSON ou template)."""
    laudo_idioma = idioma.normalizar(result.get("idioma"))
    return {
        "analysis": result["analysis"],
        "laudo_idioma": laudo_idioma,
        # Pediu inglês e a tradução falhou: o laudo veio em português (avisar na tela).
        "translation_failed": bool(result.get("traducao_falhou")),
        # Raciocínio clínico (core/raciocinio.py): o que foi entendido do áudio e avisos.
        "evaluation_transcript": result.get("avaliacao_transcrita") or "",
        "evaluation_warning": result.get("avaliacao_aviso") or "",
        "reasoning_ready": bool(result.get("raciocinio")),
        "reasoning_failed": bool(result.get("raciocinio_falhou")),
        "exam_type": exam_type_label(result["exam_type"], laudo_idioma),
        "references_used": result["references_used"],
        "model_used": result["model_used"],
        "consensus": build_consensus_info(result["model_used"], result["analysis"]),
        "annotations": annotations.sanitize_stored(result.get("annotations"), result.get("num_images")),
        # Marcação de achados só existe no laudo de imagem (não em dinamometria/laboratoriais).
        "show_findings": result["exam_type"] not in STRUCTURED_EXAM_TYPES,
        "lab_dashboard": (lab_tests.dashboard(result.get("structured"), idioma=laudo_idioma) if result["exam_type"] == "laboratorial" else None),
    }


# ── Mensagens de erro da IA ───────────────────────────────────────────────────


def gemini_key_missing_message() -> str:
    if config.is_local_runtime():
        return "Erro: chave do Gemini não configurada. No ambiente local, edite o arquivo .env e preencha GEMINI_API_KEY=sua_chave. Também aceito GOOGLE_API_KEY como alias."
    return "Serviço de análise temporariamente indisponível. Tente novamente mais tarde."


def ai_error_response(exc: Exception) -> tuple[str, int]:
    """Mensagem para o usuário e status HTTP para uma falha da análise por IA.

    A causa vem de core.ai_errors (sem crédito, chave inválida, limite,
    sobrecarga, tempo). A mensagem leva o código do erro (início do trace_id)
    para o suporte achar o log; admin vê também o detalhe de cada provedor.
    Detalhes de configuração só aparecem em ambiente local.
    """
    from flask import g, has_request_context

    from core import ai_errors, ai_monitor
    from core.analyzer import ExamReadError
    from core.logging_config import current_trace_id

    if isinstance(exc, ExamReadError):
        return str(exc), 422
    kind = ai_errors.classify(exc)
    ai_monitor.registrar_falha_provedor(kind, ai_errors.describe(exc))
    if kind == "chave_invalida" and config.is_local_runtime():
        return "Erro de autenticação: chave de IA inválida. Verifique GEMINI_API_KEY/ANTHROPIC_API_KEY no arquivo .env local.", 503
    if kind == "sem_credito" and config.is_local_runtime():
        return f"Provedor de IA sem crédito: {ai_errors.describe(exc)}", 503
    is_admin = bool(has_request_context() and g.get("is_admin"))
    return ai_errors.user_message(exc, trace_id=current_trace_id(), is_admin=is_admin)


def log_analysis_failure(log: logging.Logger, contexto: str, exc: Exception) -> None:
    """Log de erro de uma análise que falhou: causa numa linha (legível no
    Vercel); traceback só quando a falha não é de provedor conhecida."""
    from core import ai_errors

    if ai_errors.classify(exc) == "desconhecido":
        log.exception("Falha na análise (%s): %s", contexto, ai_errors.describe(exc))
    else:
        log.error("Falha na análise (%s): %s", contexto, exc)
