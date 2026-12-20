"""Contas institucionais: painel da coordenação e cadastro das instituições (admin).

- /instituicao                     painel da coordenação (membro com papel coordenador)
- /admin/instituicoes              lista e cadastro de contratos (admin Three Health)
- /admin/instituicoes/<id>         painel + edição do contrato (admin)
- /instituicao/<id>/membros        incluir alunos/professores em lote (CSV ou lista colada)
- /instituicao/<id>/membros/<m>    ativar/desativar um membro
- /instituicao/<id>/uso.csv        uso do mês por campus (faturamento)
- /instituicao/<id>/membros.csv    lista de membros
- /instituicao/<id>/convites       envia um lote de convites por e-mail (pendentes)
- /cron/convites                   envio diário dos convites que sobraram (Vercel cron)

A coordenação só enxerga a própria instituição; custo de IA (USD) só o admin vê.
"""

import csv
import hmac
import io
import logging
import os
from datetime import date

from flask import Blueprint, Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from core import db, institucional, mailer
from web import accounts, security

logger = logging.getLogger(__name__)

bp = Blueprint("instituicao", __name__)

_MAX_ARQUIVO_BYTES = 2 * 1024 * 1024


# ── Quem pode gerir ───────────────────────────────────────────────────────────

def _instituicao_da_coordenacao() -> str | None:
    contexto = g.get("instituicao")
    if contexto and contexto.get("papel") == "coordenador":
        return contexto.get("instituicao_id")
    return None


def _pode_gerir(instituicao_id: str) -> bool:
    return bool(g.get("is_admin")) or _instituicao_da_coordenacao() == instituicao_id


def _instituicao_ou_404(instituicao_id: str) -> dict:
    if not _pode_gerir(instituicao_id):
        abort(404)  # não revela se a instituição existe
    instituicao = db.buscar_instituicao(instituicao_id)
    if not instituicao:
        abort(404)
    return instituicao


def _voltar(instituicao_id: str):
    if g.get("is_admin"):
        return redirect(url_for("instituicao.admin_detalhe", instituicao_id=instituicao_id))
    return redirect(url_for("instituicao.painel"))


def _mes_da_requisicao() -> date:
    return institucional.ler_mes(request.args.get("mes")) or institucional.mes_corrente()


def _render_painel(instituicao: dict, *, admin: bool):
    mes = _mes_da_requisicao()
    campus = request.args.get("campus", "").strip()
    busca = request.args.get("q", "").strip().lower()
    membros = db.listar_membros_institucionais(instituicao["id"])
    campi = sorted({m.get("campus") or "" for m in membros} - {""}, key=str.lower)
    convites_pendentes = sum(1 for m in membros if m.get("ativo") and not m.get("convite_enviado_em"))
    base_url = accounts.app_base_url() or request.host_url.rstrip("/")
    if campus:
        membros = [m for m in membros if (m.get("campus") or "") == campus]
    if busca:
        membros = [m for m in membros if busca in (m.get("email") or "") or busca in (m.get("nome") or "").lower()]
    return render_template(
        "instituicao_painel.html",
        instituicao=instituicao,
        resumo=institucional.resumo_mes(instituicao, mes),
        meses=institucional.meses_recentes(12),
        mes=mes,
        membros=membros,
        campi=campi,
        filtro_campus=campus,
        busca=busca,
        admin=admin,
        em_vigencia=institucional.em_vigencia(instituicao),
        papeis=institucional.PAPEIS,
        papel_rotulo=institucional.PAPEL_ROTULO,
        meu_email=g.get("user_email") or "",
        convites_pendentes=convites_pendentes,
        convites_por_clique=institucional.CONVITES_POR_CLIQUE,
        email_configurado=mailer.is_configured() and bool(accounts.app_base_url()),
        aviso_turma=institucional.texto_aviso_turma(instituicao, base_url),
    )


# ── Coordenação ───────────────────────────────────────────────────────────────

@bp.route("/instituicao")
@security.premium_required
def painel():
    instituicao_id = _instituicao_da_coordenacao()
    if not instituicao_id:
        if g.get("is_admin"):
            return redirect(url_for("instituicao.admin_lista"))
        flash("O painel da instituição é da coordenação do curso.", "error")
        return redirect(url_for("analysis.index"))
    return _render_painel(_instituicao_ou_404(instituicao_id), admin=False)


@bp.route("/instituicao/<instituicao_id>/membros", methods=["POST"])
@security.premium_required
def incluir_membros(instituicao_id: str):
    _instituicao_ou_404(instituicao_id)
    texto = request.form.get("lista", "")
    arquivo = request.files.get("arquivo")
    if arquivo and arquivo.filename:
        conteudo = arquivo.read(_MAX_ARQUIVO_BYTES + 1)
        if len(conteudo) > _MAX_ARQUIVO_BYTES:
            flash("Arquivo grande demais (máx. 2 MB). Divida a lista.", "error")
            return _voltar(instituicao_id)
        try:
            texto = conteudo.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = conteudo.decode("latin-1")  # CSV salvo pelo Excel em português

    papel_padrao = request.form.get("papel_padrao", "aluno")
    if not g.get("is_admin") and papel_padrao == "coordenador":
        papel_padrao = "aluno"
    membros, erros = institucional.ler_lista_membros(texto, papel_padrao, request.form.get("campus_padrao", ""))
    if not g.get("is_admin"):
        # Coordenação inclui alunos e professores; dar acesso de coordenação é com a Three Health.
        recusados = [m["email"] for m in membros if m["papel"] == "coordenador"]
        membros = [m for m in membros if m["papel"] != "coordenador"]
        if recusados:
            erros.append(f"{len(recusados)} linha(s) com papel coordenador ignorada(s): fale com o suporte para incluir coordenação.")

    gravados = db.salvar_membros_institucionais(instituicao_id, membros) if membros else 0
    institucional.esquecer_contexto(instituicao_id)
    if gravados:
        flash(
            f"{gravados} pessoa(s) incluída(s) ou atualizada(s). Agora envie os convites por e-mail "
            "(ou o aviso pronto para a turma): cada um entra em /acesso com o próprio e-mail para criar a senha.",
            "success",
        )
    elif membros:
        flash("Não foi possível gravar a lista agora. Tente novamente.", "error")
    for erro in erros[:20]:
        flash(erro, "error")
    if len(erros) > 20:
        flash(f"… e mais {len(erros) - 20} linha(s) com problema.", "error")
    return _voltar(instituicao_id)


@bp.route("/instituicao/<instituicao_id>/membros/<membro_id>", methods=["POST"])
@security.premium_required
def alterar_membro(instituicao_id: str, membro_id: str):
    _instituicao_ou_404(instituicao_id)
    ativo = request.form.get("ativo") == "1"
    if not ativo and g.get("user_email"):
        eu = db.buscar_membro_institucional(instituicao_id, g.user_email) or {}
        if eu.get("id") == membro_id:
            flash("Você não pode remover o próprio acesso.", "error")
            return _voltar(instituicao_id)
    membro = db.alterar_membro_institucional(instituicao_id, membro_id, ativo)
    if not membro:
        flash("Membro não encontrado.", "error")
        return _voltar(instituicao_id)
    institucional.esquecer_contexto(instituicao_id, membro.get("email"))
    flash(f"{membro.get('email')} {'reativado' if ativo else 'removido: o acesso acaba em até 1 minuto'}.", "success")
    return _voltar(instituicao_id)


@bp.route("/instituicao/<instituicao_id>/convites", methods=["POST"])
@security.premium_required
def enviar_convites(instituicao_id: str):
    """Envia um lote de convites aos membros que ainda não receberam (um lote por clique)."""
    instituicao = _instituicao_ou_404(instituicao_id)
    if not instituicao.get("ativa") or not institucional.em_vigencia(instituicao):
        flash("O contrato não está em vigência: os convites saem quando ele começar.", "error")
        return _voltar(instituicao_id)
    resultado = institucional.enviar_convites(
        accounts.app_base_url(), institucional.CONVITES_POR_CLIQUE, instituicao_id
    )
    if resultado.get("erro") == "smtp":
        logger.error("Convites institucionais indisponíveis: configure SMTP_HOST/SMTP_FROM e APP_BASE_URL.")
        flash("O envio de e-mail não está configurado. Use o aviso pronto para a turma, logo abaixo.", "error")
    elif resultado.get("erro") == "banco":
        flash("Não foi possível ler a lista de convites agora. Tente novamente.", "error")
    elif not resultado["enviados"] and not resultado["falhas"]:
        flash("Todos os membros ativos já receberam o convite.", "success")
    else:
        if resultado["enviados"]:
            flash(f"{resultado['enviados']} convite(s) enviado(s).", "success")
        if resultado["falhas"]:
            flash(f"{resultado['falhas']} convite(s) não saíram agora; tente de novo em alguns minutos.", "error")
    return redirect(url_for(
        "instituicao.admin_detalhe" if g.get("is_admin") else "instituicao.painel",
        **({"instituicao_id": instituicao_id} if g.get("is_admin") else {}),
        _anchor="convites",
    ))


@bp.route("/cron/convites")
def cron_convites():
    """Envio diário dos convites pendentes de todas as instituições (vercel.json).

    Chamado pelo cron da Vercel com `Authorization: Bearer <CRON_SECRET>`.
    Sem CRON_SECRET a rota fica desligada.
    """
    segredo = os.environ.get("CRON_SECRET", "").strip()
    if not segredo:
        return jsonify({"error": "CRON_SECRET não configurado."}), 503
    recebido = request.headers.get("Authorization", "")
    if not hmac.compare_digest(recebido.encode("utf-8"), f"Bearer {segredo}".encode("utf-8")):
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify(institucional.enviar_convites(accounts.app_base_url(), institucional.CONVITES_POR_CRON))


def _csv(nome: str, linhas: list[tuple]) -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")  # ; e BOM: o Excel em português abre direto
    for linha in linhas:
        writer.writerow(["'" + c if isinstance(c, str) and c[:1] in {"=", "+", "-", "@"} else c for c in linha])
    return Response(
        "﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={nome}", "Cache-Control": "no-store"},
    )


@bp.route("/instituicao/<instituicao_id>/uso.csv")
@security.premium_required
def exportar_uso(instituicao_id: str):
    instituicao = _instituicao_ou_404(instituicao_id)
    resumo = institucional.resumo_mes(instituicao, _mes_da_requisicao())
    mes = resumo["mes"].strftime("%Y-%m")
    cabecalho = ["mes", "campus", "alunos_ativos", "professores", "coordenadores", "franquia_laudos", "laudos"]
    if g.get("is_admin"):
        cabecalho.append("custo_ia_usd")
    linhas = [tuple(cabecalho)]
    for c in resumo["campi"]:
        linha = [mes, c["campus"] or "(sem campus)", c["alunos"], c["professores"], c["coordenadores"], c["franquia"], c["laudos"]]
        if g.get("is_admin"):
            linha.append(f"{c['custo_usd']:.4f}")
        linhas.append(tuple(linha))
    linhas.append((mes, "TOTAL", resumo["alunos"], resumo["professores"], resumo["coordenadores"], resumo["franquia"], resumo["laudos"]))
    linhas.append((mes, "excedente (laudos)", "", "", "", "", resumo["excedente"]))
    linhas.append((mes, "valor alunos (R$)", "", "", "", "", f"{resumo['valor_alunos']:.2f}"))
    linhas.append((mes, "valor excedente (R$)", "", "", "", "", f"{resumo['valor_excedente']:.2f}"))
    return _csv(f"uso-{mes}.csv", linhas)


@bp.route("/instituicao/<instituicao_id>/membros.csv")
@security.premium_required
def exportar_membros(instituicao_id: str):
    _instituicao_ou_404(instituicao_id)
    linhas = [("email", "nome", "papel", "campus", "ativo", "convite_enviado_em")]
    for m in db.listar_membros_institucionais(instituicao_id):
        convite = institucional.ler_data(m.get("convite_enviado_em"))
        linhas.append((m.get("email") or "", m.get("nome") or "", m.get("papel") or "", m.get("campus") or "",
                       "sim" if m.get("ativo") else "nao", convite.isoformat() if convite else ""))
    return _csv("membros.csv", linhas)


# ── Admin (Three Health) ──────────────────────────────────────────────────────

def _somente_admin():
    if not g.get("is_admin"):
        abort(403)


def _dados_do_formulario() -> tuple[dict, str | None]:
    """Campos do contrato a partir do formulário. Retorna (dados, erro)."""
    form = request.form
    nome = " ".join(form.get("nome", "").split())[:160]
    if not nome:
        return {}, "Informe o nome da instituição."
    try:
        franquia = int(form.get("franquia_por_aluno", "10") or 0)
        preco_aluno = float((form.get("preco_aluno_mes", "0") or "0").replace(",", "."))
        preco_excedente = float((form.get("preco_excedente", "0") or "0").replace(",", "."))
    except ValueError:
        return {}, "Franquia e preços precisam ser números."
    inicio = institucional.ler_data(form.get("vigencia_inicio")) or institucional.hoje()
    fim = institucional.ler_data(form.get("vigencia_fim"))
    if fim is None:
        return {}, "Informe o fim da vigência do contrato."
    if fim < inicio:
        return {}, "O fim da vigência é anterior ao início."
    if franquia < 0 or preco_aluno < 0 or preco_excedente < 0:
        return {}, "Franquia e preços não podem ser negativos."
    return {
        "nome": nome,
        "cnpj": " ".join(form.get("cnpj", "").split())[:20] or None,
        "franquia_por_aluno": franquia,
        "preco_aluno_mes": round(preco_aluno, 2),
        "preco_excedente": round(preco_excedente, 2),
        "bloquear_excedente": form.get("bloquear_excedente") == "1",
        "vigencia_inicio": inicio.isoformat(),
        "vigencia_fim": fim.isoformat(),
        "ativa": form.get("ativa", "1") == "1",
    }, None


@bp.route("/admin/instituicoes", methods=["GET", "POST"])
def admin_lista():
    _somente_admin()
    if request.method == "POST":
        dados, erro = _dados_do_formulario()
        if erro:
            flash(erro, "error")
        else:
            instituicao_id = db.salvar_instituicao(dados)
            if instituicao_id:
                flash("Instituição cadastrada. Agora inclua a coordenação e os alunos.", "success")
                return redirect(url_for("instituicao.admin_detalhe", instituicao_id=instituicao_id))
            flash("Não foi possível salvar (migration 2026-12-15-contas-institucionais.sql aplicada?).", "error")
    instituicoes = db.listar_instituicoes()
    resumos = {i["id"]: institucional.resumo_mes(i) for i in instituicoes}
    return render_template(
        "admin_instituicoes.html", instituicoes=instituicoes, resumos=resumos,
        em_vigencia=institucional.em_vigencia, hoje=institucional.hoje(), form=request.form,
    )


@bp.route("/admin/instituicoes/<instituicao_id>", methods=["GET", "POST"])
def admin_detalhe(instituicao_id: str):
    _somente_admin()
    instituicao = db.buscar_instituicao(instituicao_id)
    if not instituicao:
        abort(404)
    if request.method == "POST":
        dados, erro = _dados_do_formulario()
        if erro:
            flash(erro, "error")
        elif db.salvar_instituicao(dados, instituicao_id):
            institucional.esquecer_contexto(instituicao_id)
            flash("Contrato atualizado. Mudanças de vigência e de status valem em até 1 minuto.", "success")
        else:
            flash("Não foi possível salvar agora.", "error")
        return redirect(url_for("instituicao.admin_detalhe", instituicao_id=instituicao_id))
    return _render_painel(instituicao, admin=True)
