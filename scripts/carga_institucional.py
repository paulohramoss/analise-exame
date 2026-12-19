"""Teste de carga da conta institucional: N campi, turmas enviando laudos ao mesmo tempo.

Sobe o app de verdade (servidor WSGI com threads) e dispara requisições HTTP
concorrentes. Banco (Supabase) e IA (Gemini/Claude) são simulados — nenhum
token é gasto e nada é gravado em produção. A IA responde depois de
--latencia-ia segundos, para segurar as requisições abertas como na vida real.

Cenários:
  1. pico      — uma turma por campus envia o laudo no mesmo minuto (cada aluno com IP próprio).
                 Confere: todos concluem, latência extra do app e soma de uso por campus.
  2. navegacao — todos os alunos abrem a página inicial e "Meus laudos" (sessão + vínculo).
  3. nat       — a turma inteira na Wi-Fi do campus (mesmo IP) faz login e pede acesso em /acesso.
  4. franquia  — contrato com bloqueio, franquia quase no fim, rajada de envios: quanto passa do limite.

Uso:
    python scripts/carga_institucional.py --campi 10 --alunos-por-campus 200 --turma 40 --latencia-ia 3
"""

import argparse
import io
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

os.environ.update({
    "FLASK_SECRET_KEY": "carga-local",
    "GEMINI_API_KEY": "chave-falsa",
    "SUPABASE_URL": "",
    "SUPABASE_SERVICE_KEY": "",
    "SMTP_HOST": "smtp.falso.local",
    "SMTP_FROM": "noreply@falso.local",
    "APP_BASE_URL": "http://127.0.0.1",
    "EMAIL_MX_CHECK": "0",
    "ACCESS_LOG_ASYNC": "0",
    "ANNOTATIONS_ENABLED": "0",
    "PUBMED_REFERENCES_ENABLED": "0",
    "EXAM_SCREENING_ENABLED": "0",
    "PRONTUARIO_PIN_ENABLED": "0",
    "POSTHOG_PROJECT_TOKEN": "",
    "SENTRY_DSN": "",
    "VERCEL": "1",  # IP do cliente vem de X-Real-IP, como na Vercel
})
os.environ.pop("ANALYSIS_QUEUE_REDIS_URL", None)
os.environ.pop("REDIS_URL", None)

import requests  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import app as flask_app_module  # noqa: E402
from core import analyzer, db, institucional, mailer  # noqa: E402
from web import accounts, professional, security  # noqa: E402

INST = "11111111-1111-1111-1111-111111111111"
CAMPI = ["Joaçaba", "Chapecó", "Videira", "Xanxerê", "São Miguel do Oeste", "Campos Novos",
         "Capinzal", "Fraiburgo", "Maravilha", "Pinhalzinho", "Xaxim", "Concórdia"]
SENHA_HASH = generate_password_hash("senha-forte-123")


class BancoEmMemoria:
    """O suficiente de core.db para a conta institucional, protegido por lock (requisições concorrentes)."""

    def __init__(self, *, bloquear_excedente=False, franquia_por_aluno=10):
        hoje = institucional.hoje()
        self.lock = threading.Lock()
        self.instituicao = {
            "id": INST, "nome": "Unoesc Fisioterapia", "cnpj": None, "franquia_por_aluno": franquia_por_aluno,
            "preco_aluno_mes": 14.90, "preco_excedente": 1.50, "bloquear_excedente": bloquear_excedente,
            "vigencia_inicio": (hoje - timedelta(days=30)).isoformat(),
            "vigencia_fim": (hoje + timedelta(days=335)).isoformat(), "ativa": True,
        }
        self.membros: dict[str, dict] = {}
        self.uso: dict[tuple, dict] = {}
        self.clientes: dict[str, dict] = {}
        self.chamadas = 0

    def _conta(self):
        with self.lock:
            self.chamadas += 1

    def membro(self, email, papel, campus):
        self.membros[email] = {"id": f"m{len(self.membros) + 1}", "instituicao_id": INST, "email": email,
                               "nome": email.split("@")[0], "papel": papel, "campus": campus, "ativo": True}

    # ── core.db ──
    def buscar_instituicao(self, _id):
        self._conta()
        return dict(self.instituicao)

    def buscar_vinculos_institucionais(self, email):
        self._conta()
        m = self.membros.get(email)
        return [{**m, "instituicoes": dict(self.instituicao)}] if m and m["ativo"] else []

    def buscar_membro_institucional(self, _id, email):
        self._conta()
        return dict(self.membros.get(email) or {})

    def contar_membros_institucionais(self, _id):
        self._conta()
        return [{"papel": m["papel"], "campus": m["campus"]} for m in self.membros.values() if m["ativo"]]

    def registrar_uso_institucional(self, _id, mes, campus, laudos, custo_usd):
        self._conta()
        with self.lock:
            linha = self.uso.setdefault((mes, campus), {"campus": campus, "laudos": 0, "custo_usd": 0.0})
            linha["laudos"] += laudos
            linha["custo_usd"] += custo_usd
        return True

    def buscar_uso_institucional(self, _id, mes):
        self._conta()
        with self.lock:
            return [dict(v) for (m, _), v in self.uso.items() if m == mes]

    def buscar_cliente_id_por_email(self, email):
        self._conta()
        return self.clientes.get(email, {}).get("id")

    def upsert_cliente(self, nome, email, *args):
        self._conta()
        with self.lock:
            self.clientes.setdefault(email, {"id": f"c-{email}", "sessao_versao": 0})
        return self.clientes[email]["id"]

    def buscar_sessao_cliente(self, email):
        self._conta()
        c = self.clientes.get(email)
        return {"id": c["id"], "sessao_versao": c["sessao_versao"]} if c else None

    def laudos_total(self):
        with self.lock:
            return sum(v["laudos"] for v in self.uso.values())

    def laudos_por_campus(self):
        with self.lock:
            return {campus: v["laudos"] for (_, campus), v in self.uso.items()}


def instalar(banco: BancoEmMemoria, latencia_ia: float, emails_enviados: list):
    for nome in ("buscar_instituicao", "buscar_vinculos_institucionais", "buscar_membro_institucional",
                 "contar_membros_institucionais", "registrar_uso_institucional", "buscar_uso_institucional",
                 "buscar_cliente_id_por_email", "upsert_cliente", "buscar_sessao_cliente"):
        setattr(db, nome, getattr(banco, nome))
    db.buscar_pagamento_confirmado_por_email = lambda email, **_: None
    db.salvar_sessao = lambda **_: None
    db.buscar_pagamento_id = lambda _pid: None
    db.buscar_senha_hash_cliente = lambda email: SENHA_HASH
    db.salvar_analise_com_imagens = lambda *a, **k: "analise-carga"
    professional.exigir_termo = lambda: None

    def ia_falsa(**_):
        time.sleep(latencia_ia)
        return {
            "success": True, "exam_type": "joelho", "analysis": "## 1. IDENTIFICAÇÃO DO EXAME\nlaudo de carga",
            "references_used": 0, "model_used": "gemini-2.5-flash", "num_images": 1,
            "usage": [{"model": "gemini-2.5-flash", "input_tokens": 300_000, "output_tokens": 0}], "cache_hit": False,
        }

    analyzer.analyze_exam_from_bytes = ia_falsa
    analyzer._analysis_result_cache.clear()

    def enviar(to, subject, body, headers=None):
        with banco.lock:
            emails_enviados.append(to)
        return True

    mailer.send_email = enviar
    institucional.limpar_caches()
    from web import extensions
    if extensions.limiter is not None:
        extensions.limiter.reset()


class Servidor:
    def __init__(self):
        flask_app_module.app.testing = False
        self.srv = make_server("127.0.0.1", 0, flask_app_module.app, threaded=True)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def parar(self):
        self.srv.shutdown()


def cookie_de(banco: BancoEmMemoria, email: str) -> str:
    banco.upsert_cliente(email, email)
    plan = accounts.find_active_plan(email)
    with flask_app_module.app.app_context():
        token = security.generate_premium_token(plan.payment_id, email, 3600)
    return f"{security.PREMIUM_COOKIE}={token}"


def ip_de(i: int) -> str:
    return f"10.{(i >> 16) & 255}.{(i >> 8) & 255}.{i & 255}"


def pct(valores, p):
    if not valores:
        return 0.0
    valores = sorted(valores)
    return valores[min(len(valores) - 1, int(round(p / 100 * (len(valores) - 1))))]


def enviar_laudo(base, cookie, ip):
    t0 = time.perf_counter()
    resp = requests.post(
        f"{base}/analyze",
        headers={"Cookie": cookie, "X-Real-IP": ip, "Origin": base},
        data={"privacy_consent": "accepted", "description": "dor no joelho"},
        files={"exam_image": ("joelho.jpg", io.BytesIO(b"\xff\xd8\xff\xe0fake-jpeg-bytes"), "image/jpeg")},
        allow_redirects=False, timeout=600,
    )
    return resp.status_code, time.perf_counter() - t0, resp.headers.get("Location", "")


def populacao(banco, campi, alunos_por_campus):
    for c in range(campi):
        campus = CAMPI[c % len(CAMPI)]
        for a in range(alunos_por_campus):
            banco.membro(f"aluno{a}.c{c}@unoesc.edu.br", "aluno", campus)
        banco.membro(f"prof.c{c}@unoesc.edu.br", "professor", campus)
    banco.membro("coord@unoesc.edu.br", "coordenador", CAMPI[0])


def cenario_pico(args):
    banco = BancoEmMemoria()
    populacao(banco, args.campi, args.alunos_por_campus)
    instalar(banco, args.latencia_ia, [])
    alunos = [(c, f"aluno{a}.c{c}@unoesc.edu.br") for c in range(args.campi) for a in range(args.turma)]
    cookies = {email: cookie_de(banco, email) for _, email in alunos}
    institucional.limpar_caches()
    srv = Servidor()
    chamadas_antes = banco.chamadas
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(alunos)) as pool:
        res = list(pool.map(lambda x: enviar_laudo(srv.base, cookies[x[1]], ip_de(x[0] * 1000 + hash(x[1]) % 999)),
                            alunos))
    total = time.perf_counter() - t0
    srv.parar()
    ok = [r for r in res if r[0] == 200]
    extra = [r[1] - args.latencia_ia for r in ok]
    por_campus = banco.laudos_por_campus()
    esperado = {CAMPI[c % len(CAMPI)]: args.turma for c in range(args.campi)}
    return {
        "envios": len(alunos), "ok": len(ok), "falhas": {s: sum(1 for r in res if r[0] == s) for s in {r[0] for r in res if r[0] != 200}},
        "tempo_total_s": round(total, 2),
        "extra_app_p50_ms": round(pct(extra, 50) * 1000), "extra_app_p95_ms": round(pct(extra, 95) * 1000),
        "extra_app_max_ms": round(max(extra) * 1000) if extra else None,
        "uso_registrado": banco.laudos_total(), "uso_por_campus_confere": por_campus == esperado,
        "chamadas_banco_por_envio": round((banco.chamadas - chamadas_antes) / len(alunos), 1),
    }


def cenario_navegacao(args):
    banco = BancoEmMemoria()
    populacao(banco, args.campi, args.alunos_por_campus)
    instalar(banco, 0, [])
    alunos = [f"aluno{a}.c{c}@unoesc.edu.br" for c in range(args.campi) for a in range(args.alunos_por_campus)]
    cookies = [cookie_de(banco, e) for e in alunos]
    institucional.limpar_caches()
    srv = Servidor()
    chamadas_antes = banco.chamadas
    tempos, status = [], []

    def abrir(i):
        r = []
        for caminho in ("/", "/laudos"):
            t = time.perf_counter()
            resp = requests.get(f"{srv.base}{caminho}", headers={"Cookie": cookies[i], "X-Real-IP": ip_de(i)},
                                allow_redirects=False, timeout=60)
            r.append((resp.status_code, time.perf_counter() - t))
        return r

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concorrencia) as pool:
        for r in pool.map(abrir, range(len(alunos))):
            for s, t in r:
                status.append(s)
                tempos.append(t)
    total = time.perf_counter() - t0
    srv.parar()
    return {
        "requisicoes": len(status), "ok": status.count(200), "outros": sorted(set(status) - {200}),
        "req_por_s": round(len(status) / total), "p50_ms": round(pct(tempos, 50) * 1000),
        "p95_ms": round(pct(tempos, 95) * 1000),
        "chamadas_banco_por_pagina": round((banco.chamadas - chamadas_antes) / len(status), 2),
    }


def cenario_nat(args):
    banco = BancoEmMemoria()
    populacao(banco, 1, args.turma)
    enviados: list = []
    instalar(banco, 0, enviados)
    srv = Servidor()
    ip_campus = "200.135.0.1"
    login, acesso = [], []
    for a in range(args.turma):
        email = f"aluno{a}.c0@unoesc.edu.br"
        login.append(requests.post(f"{srv.base}/login", headers={"X-Real-IP": ip_campus, "Origin": srv.base},
                                   data={"email": email, "senha": "senha-forte-123"}, allow_redirects=False).status_code)
        acesso.append(requests.post(f"{srv.base}/acesso/verificar", headers={"X-Real-IP": ip_campus, "Origin": srv.base},
                                    data={"email": email}, allow_redirects=False).status_code)
    srv.parar()
    return {
        "turma_no_mesmo_ip": args.turma,
        "login_ok": login.count(302), "login_bloqueado_429": login.count(429),
        "acesso_ok": acesso.count(302), "acesso_bloqueado_429": acesso.count(429),
        "links_de_acesso_enviados": len(enviados),
    }


def cenario_franquia(args):
    banco = BancoEmMemoria(bloquear_excedente=True)
    populacao(banco, 1, args.turma)
    instalar(banco, args.latencia_ia, [])
    franquia = args.turma * 10
    mes = institucional.mes_corrente().isoformat()
    banco.registrar_uso_institucional(INST, mes, CAMPI[0], franquia - 5, 0)  # faltam 5 laudos
    alunos = [f"aluno{a}.c0@unoesc.edu.br" for a in range(args.turma)]
    cookies = [cookie_de(banco, e) for e in alunos]
    institucional.limpar_caches()
    srv = Servidor()
    def onda():
        with ThreadPoolExecutor(max_workers=len(alunos)) as pool:
            return list(pool.map(lambda i: enviar_laudo(srv.base, cookies[i], ip_de(i)), range(len(alunos))))

    res1 = onda()  # a turma inteira ao mesmo tempo, quando faltam 5 laudos
    res2 = onda()  # a mesma turma de novo, logo depois (dentro do minuto do cache)
    srv.parar()
    return {
        "franquia": franquia, "restavam": 5, "envios_por_onda": len(alunos),
        "onda1_aceitos": sum(1 for r in res1 if r[0] == 200), "onda1_barrados": sum(1 for r in res1 if r[0] == 302),
        "onda2_aceitos": sum(1 for r in res2 if r[0] == 200), "onda2_barrados": sum(1 for r in res2 if r[0] == 302),
        "passou_do_limite": max(0, banco.laudos_total() - franquia),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--campi", type=int, default=10)
    p.add_argument("--alunos-por-campus", type=int, default=200)
    p.add_argument("--turma", type=int, default=40, help="alunos de cada campus enviando no mesmo minuto")
    p.add_argument("--latencia-ia", type=float, default=3.0, help="segundos que a IA simulada demora")
    p.add_argument("--concorrencia", type=int, default=100, help="usuários simultâneos na navegação")
    p.add_argument("--cenarios", default="pico,navegacao,nat,franquia")
    args = p.parse_args()

    import logging
    logging.disable(logging.WARNING)
    for nome in args.cenarios.split(","):
        inicio = time.perf_counter()
        resultado = globals()[f"cenario_{nome.strip()}"](args)
        print(f"\n== {nome} ({time.perf_counter() - inicio:.1f}s)")
        for k, v in resultado.items():
            print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
