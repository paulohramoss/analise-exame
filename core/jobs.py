"""
Fila de análise assíncrona (RQ + Redis).

Por quê: a análise (Gemini + Claude) pode levar até ~90s. Rodá-la dentro do
ciclo de request/response do Flask significa que um worker HTTP fica
ocupado por até 90s por análise — sob carga, isso esgota rapidamente a
capacidade de atender outras requisições (mesmo as rápidas, como servir a
página inicial). Enfileirando o trabalho, o endpoint responde em
milissegundos com um job_id e o cliente faz polling do status; quem
efetivamente processa é um worker RQ separado (`worker.py`), que pode rodar
em outra máquina/serviço e escalar independentemente do processo web.

Este módulo não depende de Flask: `run_analysis_job` roda no processo do
worker, que não tem `request`/`g`. Tudo que a rota precisa (escopos de
orçamento, flag de custo BYOK) é resolvido no processo web (onde há
contexto de request) e passado como dado simples para o job.

Requer Redis. Se REDIS não estiver configurado (nem em RATELIMIT_STORAGE_URI
nem em ANALYSIS_QUEUE_REDIS_URL), `is_async_enabled()` retorna False e as
rotas devem usar o caminho síncrono existente como fallback.
"""

import logging
import os
import time

from core.logging_config import bind_trace_id, current_trace_id, unbind_trace_id

logger = logging.getLogger(__name__)

_QUEUE_NAME = os.environ.get("ANALYSIS_QUEUE_NAME", "analysis")
# Plano pago (premium e API) passa na frente do trial: o worker esvazia esta fila primeiro.
_PRIORITY_QUEUE_NAME = f"{_QUEUE_NAME}-prioridade"
_PRIORITY_MODES = {"premium", "api"}
# Cobre o laudo só com o Claude (CLAUDE_ONLY_BUDGET_SECONDS, 170 s) mais as
# etapas com prazo próprio (marcação, raciocínio, tradução). Com 180 s o worker
# matava o job no meio de um laudo longo.
_JOB_TIMEOUT_SECONDS = int(os.environ.get("ANALYSIS_JOB_TIMEOUT_SECONDS", "420"))
_JOB_RESULT_TTL_SECONDS = int(os.environ.get("ANALYSIS_JOB_RESULT_TTL_SECONDS", "3600"))

_redis_conn = None
_redis_conn_checked = False


def _queue_redis_url() -> str:
    return (
        os.environ.get("ANALYSIS_QUEUE_REDIS_URL", "").strip()
        or os.environ.get("RATELIMIT_STORAGE_URI", "").strip()
    )


def is_async_enabled() -> bool:
    """True se há um Redis configurado para a fila (ver _queue_redis_url)."""
    return _queue_redis_url().startswith(("redis://", "rediss://"))


def _get_redis_connection():
    global _redis_conn, _redis_conn_checked
    if _redis_conn_checked:
        return _redis_conn
    _redis_conn_checked = True
    if not is_async_enabled():
        return None
    try:
        import redis
        _redis_conn = redis.from_url(_queue_redis_url())
        _redis_conn.ping()
    except Exception:
        logger.warning("Não foi possível conectar ao Redis da fila de análise.", exc_info=True)
        _redis_conn = None
    return _redis_conn


def _retries() -> int:
    try:
        return max(0, int(os.environ.get("ANALYSIS_JOB_RETRIES", "1")))
    except ValueError:
        return 1


def get_queue(priority: bool = False):
    """Retorna a Queue RQ (a prioritária para plano pago), ou None se Redis não estiver disponível."""
    connection = _get_redis_connection()
    if connection is None:
        return None
    import rq
    return rq.Queue(_PRIORITY_QUEUE_NAME if priority else _QUEUE_NAME, connection=connection)


def get_queues() -> list:
    """Filas na ordem em que o worker deve consumir: prioritária primeiro."""
    queues = [get_queue(priority=True), get_queue()]
    return [q for q in queues if q is not None]


def requeue_failed(limit: int = 100) -> dict:
    """Reprocessa jobs que falharam por erro de infraestrutura/IA (não os de arquivo inválido).

    Uso: `python -m scripts.reprocessar_fila`. Jobs com `user_error` (arquivo não é
    exame, pedido em vez de resultado…) falhariam de novo e ficam de fora.
    """
    connection = _get_redis_connection()
    if connection is None:
        return {"reprocessados": 0, "ignorados": 0, "disponivel": False}
    import rq

    stats = {"reprocessados": 0, "ignorados": 0, "disponivel": True}
    for queue in get_queues():
        registry = rq.registry.FailedJobRegistry(queue=queue)
        for job_id in registry.get_job_ids()[:limit]:
            try:
                job = rq.job.Job.fetch(job_id, connection=connection)
            except Exception:
                continue
            if (job.meta or {}).get("user_error"):
                stats["ignorados"] += 1
                continue
            job.meta["stage"] = "na_fila"
            job.save_meta()
            registry.requeue(job_id)
            stats["reprocessados"] += 1
    return stats


def health_check_redis() -> bool:
    """
    True se a fila assíncrona está configurada e o Redis responde a um ping
    agora. Usa uma conexão própria e de vida curta (em vez do singleton
    cacheado em _get_redis_connection) para não reportar "down" indefinidamente
    caso o Redis estivesse fora do ar só no boot do processo.
    """
    url = _queue_redis_url()
    if not url.startswith(("redis://", "rediss://")):
        return False
    try:
        import redis
        redis.from_url(url, socket_connect_timeout=2, socket_timeout=2).ping()
        return True
    except Exception:
        return False


def enqueue_analysis(owner: str | None = None, **kwargs) -> str | None:
    """Enfileira uma análise. Retorna o job_id, ou None se a fila não está disponível.

    `owner` identifica quem pode consultar o resultado (ver get_job_status) e
    fica em job.meta, fora dos argumentos da função.
    """
    priority = kwargs.get("mode") in _PRIORITY_MODES
    queue = get_queue(priority=priority)
    if queue is None:
        return None
    import rq

    kwargs.setdefault("trace_id", current_trace_id())
    retries = _retries()
    job = queue.enqueue(
        "core.jobs.run_analysis_job",
        kwargs=kwargs,
        job_timeout=_JOB_TIMEOUT_SECONDS,
        result_ttl=_JOB_RESULT_TTL_SECONDS,
        failure_ttl=_JOB_RESULT_TTL_SECONDS,
        meta={"owner": owner, "stage": "na_fila"},
        # Sem intervalo: volta direto para a fila (não depende do scheduler do RQ).
        retry=rq.Retry(max=retries) if retries else None,
    )
    logger.info("Análise enfileirada (job_id=%s, mode=%s, fila=%s)", job.id, kwargs.get("mode"), queue.name)
    return job.id


def get_job_status(job_id: str) -> dict:
    """
    Retorna {"status": "queued"|"started"|"finished"|"failed"|"not_found", ...}.
    Em "finished", inclui "result" (o dict retornado por run_analysis_job).
    Em "failed", inclui "error" com uma mensagem genérica (não expõe traceback interno).
    Sempre inclui "owner" (gravado no enqueue) para a rota conferir quem consulta
    e "stage" (etapa atual: na_fila, verificando_imagens, identificando_regiao, analisando, consenso, salvando).
    """
    connection = _get_redis_connection()
    if connection is None:
        return {"status": "not_found"}
    import rq
    try:
        job = rq.job.Job.fetch(job_id, connection=connection)
    except Exception:
        return {"status": "not_found"}

    status = job.get_status(refresh=True)
    meta = job.meta or {}
    payload = {"status": status, "owner": meta.get("owner"), "stage": meta.get("stage")}
    if status == "finished":
        payload["result"] = job.return_value()
    elif status == "failed":
        payload["error"] = (
            meta.get("user_error") or meta.get("error_message") or "Não foi possível processar a análise. Tente novamente."
        )
    return payload


def _env_first(*names: str) -> str:
    from core.env import configured

    for name in names:
        value = configured(os.environ.get(name, ""))
        if value:
            return value
    return ""


def run_analysis_job(
    *,
    mode: str,
    images: list,
    image_meta: list,
    exam_filename: str,
    user_description: str,
    model_name: str,
    api_key: str = "",
    anthropic_api_key: str = "",
    exclude_gemini_cost: bool = False,
    cost_scopes: list,
    persist: dict,
    display_extra: dict | None = None,
    trace_id: str | None = None,
    exam_category: str = "imagem",
    laudo_idioma: str = "pt-BR",
    avaliacao_texto: str = "",
    avaliacao_audio: tuple | None = None,
    instituicao: dict | None = None,
) -> dict:
    """
    Executado pelo worker RQ (processo separado, sem contexto Flask).

    images: lista de (bytes, mime_type) — mesmo formato de analyze_exam_from_bytes.
    api_key / anthropic_api_key: legado. As chaves agora são lidas do ambiente
        do worker; antes iam em texto puro no payload do job, gravado no Redis.
        Só são usadas se vierem preenchidas (jobs enfileirados antes do deploy).
    image_meta: lista alinhada por índice com `images`, cada item
        {"origem", "arquivo_original", "dicom_metadata"} para persistência.
    exclude_gemini_cost: legado do antigo modo BYOK da API (chave Gemini do
        chamador). Não é mais enviado pelo app; mantido só para que jobs já
        enfileirados antes do deploy continuem desserializando.
    cost_scopes: [(scope, cap_usd), ...] pré-calculados no processo web.
    instituicao: vínculo institucional da sessão (core.institucional), para
        somar o laudo na franquia do mês. None fora de conta institucional.
    persist: kwargs extras para db.salvar_analise (ip_address, user_agent,
        cliente_id, responsavel, descricao_usuario, modalidade, sessao_id).
    exam_category: "imagem", "dinamometria", "laboratorial" ou "folicular" (padrão para jobs
        enfileirados antes de existir o campo).
    display_extra: dados só de exibição (ex.: miniaturas em base64, nome do
        responsável) que a rota "resultado" precisa mas que o job não usa —
        são apenas devolvidos junto do resultado, sem processamento.
    """
    token = bind_trace_id(trace_id)
    try:
        return _run_analysis(
            mode=mode, images=images, image_meta=image_meta, exam_filename=exam_filename,
            user_description=user_description, model_name=model_name, api_key=api_key,
            anthropic_api_key=anthropic_api_key, exclude_gemini_cost=exclude_gemini_cost,
            cost_scopes=cost_scopes, persist=persist, display_extra=display_extra, exam_category=exam_category,
            laudo_idioma=laudo_idioma, avaliacao_texto=avaliacao_texto, avaliacao_audio=avaliacao_audio,
            instituicao=instituicao,
        )
    finally:
        unbind_trace_id(token)


def _set_meta(key: str, value) -> None:
    try:
        import rq
        job = rq.get_current_job()
        if job is not None:
            job.meta[key] = value
            job.save_meta()
    except Exception:
        logger.debug("Não foi possível atualizar job.meta[%s]", key, exc_info=True)


def _disable_retry() -> None:
    try:
        import rq

        job = rq.get_current_job()
        if job is not None:
            job.retries_left = None
    except Exception:
        logger.debug("Sem job atual para desligar a retentativa.", exc_info=True)


def _set_stage(stage: str) -> None:
    """Publica a etapa atual em job.meta (lida pela página de espera via get_job_status)."""
    _set_meta("stage", stage)


def _run_analysis(
    *, mode, images, image_meta, exam_filename, user_description, model_name,
    api_key, anthropic_api_key, exclude_gemini_cost, cost_scopes, persist, display_extra,
    exam_category="imagem", laudo_idioma="pt-BR", avaliacao_texto="", avaliacao_audio=None,
    instituicao=None,
) -> dict:
    logger.info("Job de análise iniciado (mode=%s, imagens=%d)", mode, len(images))
    t0 = time.time()
    try:
        result = _analyze(
            images=images, exam_filename=exam_filename, api_key=api_key, user_description=user_description,
            model_name=model_name, anthropic_api_key=anthropic_api_key, persist=persist,
            cost_scopes=cost_scopes, exam_category=exam_category, laudo_idioma=laudo_idioma,
            avaliacao_texto=avaliacao_texto, avaliacao_audio=avaliacao_audio,
        )
    except Exception as exc:
        from core.analyzer import ExamReadError

        if isinstance(exc, ExamReadError):
            _set_meta("user_error", str(exc))  # mensagem para o usuário (ver get_job_status)
            _disable_retry()  # o mesmo arquivo falharia de novo
        else:
            from core import ai_errors, ai_monitor

            kind = ai_errors.classify(exc)
            ai_monitor.registrar_falha_provedor(kind, ai_errors.describe(exc))
            logger.error("Falha na análise (fila): %s", ai_errors.describe(exc, 400))
            # Mensagem da causa para a tela de espera (não é user_error: esse
            # marca arquivo ilegível e impede o reprocessamento do job).
            _set_meta("error_message", ai_errors.user_message(exc, trace_id=current_trace_id())[0])
        raise
    return _finish_analysis(
        result, mode=mode, images=images, image_meta=image_meta, persist=persist, cost_scopes=cost_scopes,
        exclude_gemini_cost=exclude_gemini_cost, display_extra=display_extra, t0=t0, instituicao=instituicao,
    )


def _analyze(*, images, exam_filename, api_key, user_description, model_name, anthropic_api_key, persist,
             cost_scopes, exam_category, laudo_idioma="pt-BR", avaliacao_texto="", avaliacao_audio=None):
    from core import cost_tracking
    from core.analyzer import analyze_exam_from_bytes
    from web.posthog import init_posthog

    return analyze_exam_from_bytes(
        exam_images_data=images,
        exam_filename=exam_filename,
        api_key=api_key or _env_first("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        user_description=user_description,
        model_name=model_name,
        anthropic_api_key=anthropic_api_key or _env_first("ANTHROPIC_API_KEY"),
        posthog_client=init_posthog(),
        posthog_distinct_id=str(persist["cliente_id"]) if persist.get("cliente_id") else None,
        ai_trace_id=current_trace_id(),
        on_late_usage=cost_tracking.late_usage_recorder(cost_scopes),
        on_progress=_set_stage,
        exam_category=exam_category,
        laudo_idioma=laudo_idioma,
        avaliacao_texto=avaliacao_texto,
        avaliacao_audio=tuple(avaliacao_audio) if avaliacao_audio else None,
    )


def _finish_analysis(result, *, mode, images, image_meta, persist, cost_scopes, exclude_gemini_cost,
                     display_extra, t0, instituicao=None) -> dict:
    """Custo, gravação e dados de exibição de uma análise concluída pelo worker."""
    from core import cost_tracking, db
    from web.posthog import analysis_not_saved

    usage = result.get("usage", [])
    cost_tracking.log_analysis_cost(result.get("exam_type", ""), result.get("model_used", ""), usage)
    own_usage = [item for item in usage if not (exclude_gemini_cost and item["model"].startswith("gemini"))]
    own_cost_usd = sum(
        cost_tracking.estimate_usage_cost(item)
        for item in own_usage
    )
    if own_cost_usd > 0:
        for scope, _cap in cost_scopes:
            cost_tracking.add_spend(scope, own_cost_usd)
    cost_tracking.record_outcome(mode, result.get("model_used", ""), own_cost_usd)
    if instituicao:
        from core import institucional

        institucional.registrar_uso(instituicao, own_cost_usd)

    _set_stage("salvando")
    analise_id = db.salvar_analise_com_imagens(
        result, mode, images, image_meta, tempo_ms=int((time.time() - t0) * 1000), **persist
    )
    result["analise_id"] = analise_id
    result["save_failed"] = analysis_not_saved(analise_id, mode, persist.get("cliente_id"))

    if display_extra:
        result.update(display_extra)
    return result
