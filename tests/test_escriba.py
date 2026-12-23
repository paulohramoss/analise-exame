"""Escriba da sessão: o ditado da sessão vira a evolução em SOAP no prontuário."""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core import analyzer, db, escriba
from web import config, costs
from tests.test_prontuario import CPF_A, _FakeProntuario, _login_as

ROOT = Path(__file__).resolve().parents[1]

RESPOSTA = json.dumps({
    "subjetivo": "Relata dor 3/10 ao subir escada, melhor que na sessão anterior.",
    "objetivo": "Flexão do joelho D 120°. Agachamento bipodal até 90° sem dor. Step-down com leve valgo.",
    "avaliacao": "Evolução favorável, controle motor ainda reduzido.",
    "plano": "Progredir para agachamento unipodal; manter exercícios de abdutores em casa.",
    "dor_eva": 3, "funcao": "72", "faltou": ["força de quadríceps medida", "KOOS atualizado", "sono", "extra"],
})


# ── Módulo ────────────────────────────────────────────────────────────────────

def test_prompt_traz_ditado_contexto_e_regras():
    prompt = escriba.build_prompt("fez agachamento sem dor", {"idade": 34, "sexo": "Masculino",
                                                              "tratamentos": ["Fisioterapia joelho direito"]})
    assert "fez agachamento sem dor" in prompt and "34 anos, Masculino" in prompt
    assert "Fisioterapia joelho direito" in prompt and '"dor_eva"' in prompt and "não invente" in prompt
    assert "não informado" in escriba.build_prompt("x", {}) and "nenhum registrado" in escriba.build_prompt("x", {})


def test_parse_da_resposta():
    campos = escriba.parse("```json\n" + RESPOSTA + "\n```")
    assert campos["subjetivo"].startswith("Relata dor 3/10") and campos["dor_eva"] == 3 and campos["funcao"] == 72
    assert campos["faltou"] == ["força de quadríceps medida", "KOOS atualizado", "sono"]


@pytest.mark.parametrize("dor,funcao,esperado", [
    (11, 50, (None, 50)), (4.5, 101, (None, None)), (True, None, (None, None)), ("6", "abc", (6, None)), (0, 0, (0, 0)),
])
def test_numeros_fora_da_escala_ficam_vazios(dor, funcao, esperado):
    campos = escriba.parse(json.dumps({"subjetivo": "x", "dor_eva": dor, "funcao": funcao}))
    assert (campos["dor_eva"], campos["funcao"]) == esperado


@pytest.mark.parametrize("resposta", ["", "texto solto", "[]", json.dumps({"subjetivo": "", "plano": "  "})])
def test_parse_sem_evolucao_aproveitavel(resposta):
    assert escriba.parse(resposta) is None


def test_nota_em_soap_e_no_limite_do_campo():
    nota = escriba.montar_nota({"subjetivo": "dor 3", "objetivo": "", "avaliacao": "melhorou", "plano": "progredir"})
    assert nota == "S: dor 3\nA: melhorou\nP: progredir"
    longa = escriba.montar_nota({"subjetivo": "x" * 5000})
    assert len(longa) == escriba.NOTA_MAX_CHARS and longa.endswith("…")


def test_nome_vira_uma_marcacao_so_sem_marcacao_dentro_de_marcacao():
    assert escriba.sem_nome("Paciente Demonstração relata dor 3", "Paciente Demonstração") == "[paciente] relata dor 3"
    assert escriba.sem_nome("Maria da Silva voltou; Maria melhorou", "Maria da Silva") == "[paciente] voltou; [paciente] melhorou"
    assert escriba.sem_nome("sem nome aqui", "") == "sem nome aqui"


def test_nome_do_paciente_sai_do_ditado():
    texto = escriba.sem_nome("A Maria relatou melhora; dona MARIA DA SILVA voltou a caminhar. Silvana ok.", "Maria da Silva")
    assert "Maria" not in texto and "MARIA" not in texto and "Silva " not in texto
    assert texto == "A [paciente] relatou melhora; dona [paciente] voltou a caminhar. Silvana ok."  # outros nomes ficam


def test_organizar_chama_a_ia_so_com_texto(monkeypatch):
    gen = MagicMock(return_value=(RESPOSTA, {"model": "claude", "input_tokens": 1, "output_tokens": 1}, "claude"))
    monkeypatch.setattr(analyzer, "_generate_structured_text", gen)
    resultado = analyzer.organize_session_note("dor 3, agachou sem dor", {}, api_key="", anthropic_api_key="sk-ant-real")
    args, kwargs = gen.call_args
    assert args[0] is None and args[3] == [] and kwargs["prefer_claude"] and kwargs["json_mode"]
    assert resultado["nota"].startswith("S: Relata dor 3/10") and resultado["dor_eva"] == 3 and resultado["usage"]


def test_organizar_sem_resposta_valida_levanta_erro(monkeypatch):
    monkeypatch.setattr(analyzer, "_generate_structured_text", MagicMock(return_value=("nada", None, "claude")))
    with pytest.raises(ValueError):
        analyzer.organize_session_note("dor 3", {}, api_key="", anthropic_api_key="sk-ant-real")


# ── Rota ──────────────────────────────────────────────────────────────────────

@pytest.fixture()
def fake_prontuario(monkeypatch):
    """O mesmo prontuário falso de tests/test_prontuario.py (dois profissionais)."""
    from web import professional

    fake = _FakeProntuario()
    for name in ("buscar_sessao_cliente", "buscar_paciente", "listar_pacientes", "salvar_tratamento",
                 "salvar_evolucao", "listar_tratamentos", "listar_evolucoes", "registrar_acesso_prontuario"):
        monkeypatch.setattr(db, name, getattr(fake, name))
    monkeypatch.setattr(db, "listar_analises_paciente", lambda paciente_id, cliente_id: [])
    monkeypatch.setattr(db, "buscar_perfil_profissional", lambda cliente_id: {"termo_versao": professional.TERMO_VERSAO})
    return fake


@pytest.fixture()
def ia(monkeypatch):
    monkeypatch.setattr(config, "has_ai_provider", lambda: True)
    monkeypatch.setattr(costs, "blocked_by_cost_budget", lambda mode: False)
    organizar = MagicMock(return_value={"nota": "S: dor 3", "dor_eva": 3, "funcao": None, "faltou": ["KOOS"],
                                        "subjetivo": "dor 3", "model_used": "claude", "usage": []})
    monkeypatch.setattr(analyzer, "organize_session_note", organizar)
    return organizar


def test_rota_organiza_sem_identificar_o_paciente_e_sem_salvar(client, fake_prontuario, ia):
    _login_as(client, "a@example.com")
    fake_prontuario.tratamentos.append({"paciente_id": "pac-a", "tipo": "Fisioterapia", "regiao": "joelho direito",
                                        "data_fim": None})
    resp = client.post("/pacientes/pac-a/evolucoes/organizar", json={
        "ditado": f"Maria da Silva, CPF {CPF_A}, relatou dor 3 ao subir escada e agachou sem dor.",
    })

    assert resp.status_code == 200
    assert resp.get_json() == {"nota": "S: dor 3", "dor_eva": 3, "funcao": None, "faltou": ["KOOS"]}
    ditado, contexto = ia.call_args.args[0], ia.call_args.args[1]
    assert "Maria" not in ditado and "Silva" not in ditado and CPF_A not in ditado and "agachou sem dor" in ditado
    assert contexto["sexo"] == "Feminino" and contexto["tratamentos"] == ["Fisioterapia joelho direito"]
    assert fake_prontuario.evolucoes == []  # organizar não grava: o profissional confere e salva


def test_rota_pede_mais_texto(client, fake_prontuario, ia):
    _login_as(client, "a@example.com")
    resp = client.post("/pacientes/pac-a/evolucoes/organizar", json={"ditado": "dor 3"})
    assert resp.status_code == 400 and not ia.called


def test_rota_paciente_de_outro_profissional(client, fake_prontuario, ia):
    _login_as(client, "a@example.com")
    resp = client.post("/pacientes/pac-b/evolucoes/organizar", json={"ditado": "relatou dor 3 ao subir escada"})
    assert resp.status_code == 404 and not ia.called


def test_rota_com_falha_da_ia_mantem_o_texto(client, fake_prontuario, ia):
    ia.side_effect = RuntimeError("503")
    _login_as(client, "a@example.com")
    resp = client.post("/pacientes/pac-a/evolucoes/organizar", json={"ditado": "relatou dor 3 ao subir escada"})
    assert resp.status_code == 503 and "continua no campo" in resp.get_json()["error"]


def test_rota_respeita_o_limite_de_gasto(client, fake_prontuario, ia, monkeypatch):
    monkeypatch.setattr(costs, "blocked_by_cost_budget", lambda mode: True)
    _login_as(client, "a@example.com")
    resp = client.post("/pacientes/pac-a/evolucoes/organizar", json={"ditado": "relatou dor 3 ao subir escada"})
    assert resp.status_code == 429 and not ia.called


def test_formulario_de_evolucao_tem_ditado_e_organizar(client, fake_prontuario):
    _login_as(client, "a@example.com")
    html = client.get("/pacientes/pac-a").get_data(as_text=True)
    assert "data-session-scribe" in html and "data-eval-dictate" in html and "data-organize" in html
    assert "/pacientes/pac-a/evolucoes/organizar" in html and 'data-dictation-field' in html
    assert "avaliacao-ditado.js" in html and "evolucao-escriba.js" in html


def test_salvar_continua_igual_depois_de_organizar(client, fake_prontuario):
    _login_as(client, "a@example.com")
    client.post("/pacientes/pac-a/evolucoes", data={"data": "2026-12-01", "dor_eva": "3",
                                                    "nota": "S: dor 3\nP: progredir"})
    assert fake_prontuario.evolucoes[0]["nota"] == "S: dor 3\nP: progredir"


# ── Navegador ─────────────────────────────────────────────────────────────────

def _escriba(cenario):
    saida = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "escriba_harness.js"), str(ROOT / "static" / "evolucao-escriba.js"), cenario],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    return json.loads(saida)


def test_organizar_preenche_nota_e_dor():
    e = _escriba("normal")
    assert e["chamadas"][0]["url"] == "/pacientes/pac-a/evolucoes/organizar" and e["chamadas"][0]["method"] == "POST"
    assert e["chamadas"][0]["body"]["ditado"].startswith("paciente relata dor 3")
    assert e["nota"] == "S: dor 3 ao subir escada\nP: segue progressão" and e["dor"] == 3 and e["funcao"] == ""
    assert "Vale registrar: amplitude de flexão" in e["status"] and not e["erro"]
    assert e["desfazerVisivel"] and e["botaoLiberado"]


def test_organizar_nao_sobrescreve_dor_ja_preenchida():
    assert _escriba("dor_preenchida")["dor"] == "5"


def test_desfazer_volta_ao_ditado():
    e = _escriba("desfazer")
    assert e["depoisDeDesfazer"].startswith("paciente relata dor 3") and not e["desfazerVisivelDepois"]


def test_erro_mantem_o_texto():
    e = _escriba("erro")
    assert e["erro"] and e["nota"].startswith("paciente relata") and not e["desfazerVisivel"]


def test_texto_curto_nao_chama_o_servidor():
    e = _escriba("curto")
    assert e["chamadas"] == [] and e["erro"]
