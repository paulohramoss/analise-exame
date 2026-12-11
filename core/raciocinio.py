"""
Raciocínio clínico: exame + avaliação do profissional → raciocínio pronto.

O fisioterapeuta manda o exame e a avaliação que já faria de qualquer jeito —
um áudio gravado no celular ou um texto curto: onde dói, quais testes deram
positivo, como está a função, o que o paciente quer voltar a fazer. Recebe de
volta, no topo do laudo:

  - o que o exame mostra;
  - o quanto o exame bate (ou não) com o quadro clínico;
  - sinais de alerta;
  - o que ainda considerar (diferenciais, o que falta avaliar);
  - a conduta pelo que a evidência recomenda hoje, citando só os artigos do
    PubMed que o próprio laudo encontrou (por PMID);
  - um texto simples para explicar ao paciente (que também já fica pronto no
    "Relatório para o paciente").

Fluxo (core/analyzer.py): o áudio é transcrito pelo Gemini (o Claude não recebe
áudio) e a transcrição passa por privacy.redact_identifiers; a avaliação entra
na descrição clínica da análise do exame; depois do laudo pronto, uma chamada
extra escreve o raciocínio. O áudio não é gravado em lugar nenhum.

Se a transcrição ou o raciocínio falharem, o laudo sai normalmente, sem o
bloco, e o resultado diz o que aconteceu: nunca se perde a análise do exame.
"""

import os
import re

from core import privacy

TITULO = "## RACIOCÍNIO CLÍNICO — EXAME × AVALIAÇÃO"
SUBSECOES = (
    "### Resumo do caso",
    "### O que o exame mostra",
    "### O exame bate com a clínica?",
    "### Sinais de alerta",
    "### O que ainda considerar",
    "### Conduta baseada em evidências",
    "### Para explicar ao paciente",
)

# Formatos de áudio aceitos pelo Gemini. O navegador converte a gravação para
# WAV (static/avaliacao-audio.js); arquivos enviados prontos (nota de voz do
# WhatsApp, gravador do celular) seguem no formato original.
AUDIO_MIMES = {
    "audio/wav": "audio/wav", "audio/x-wav": "audio/wav", "audio/wave": "audio/wav", "audio/vnd.wave": "audio/wav",
    "audio/mpeg": "audio/mp3", "audio/mp3": "audio/mp3",
    "audio/ogg": "audio/ogg", "audio/opus": "audio/ogg", "application/ogg": "audio/ogg",
    "audio/aac": "audio/aac", "audio/x-aac": "audio/aac",
    "audio/mp4": "audio/mp4", "audio/x-m4a": "audio/mp4", "audio/m4a": "audio/mp4",
    "audio/flac": "audio/flac", "audio/x-flac": "audio/flac",
    "audio/webm": "audio/webm",
}
_EXTENSOES = {
    ".wav": "audio/wav", ".mp3": "audio/mp3", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg",
    ".aac": "audio/aac", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".flac": "audio/flac", ".webm": "audio/webm",
}
AUDIO_MAX_BYTES = int(os.environ.get("EVALUATION_AUDIO_MAX_BYTES", str(12 * 1024 * 1024)))
AVALIACAO_MAX_CHARS = 6000

PROMPT_TRANSCRICAO = """Transcreva este áudio em português do Brasil. É a avaliação clínica que um
fisioterapeuta ou médico gravou sobre um paciente.

Regras:
- Transcreva fielmente, na ordem em que foi dito. Não resuma, não interprete, não acrescente nada.
- Tire só as hesitações ("é…", "hã", repetições). Mantenha termos técnicos, nomes de testes, lados,
  graus, escalas e números exatamente como foram ditos (ex.: "Lachman positivo à direita", "EVA 7").
- Troque nome, sobrenome, CPF, telefone e endereço do paciente por [paciente].
- Se um trecho não der para entender, escreva [inaudível] no lugar dele.
- Responda só com a transcrição, sem título nem comentário."""


def mime_do_audio(content_type: str | None, filename: str | None) -> str | None:
    """MIME aceito pelo Gemini para o áudio enviado, ou None se não for áudio suportado."""
    tipo = (content_type or "").split(";")[0].strip().lower()
    if tipo in AUDIO_MIMES:
        return AUDIO_MIMES[tipo]
    nome = (filename or "").lower()
    return next((mime for ext, mime in _EXTENSOES.items() if nome.endswith(ext)), None)


def limpar_avaliacao(texto: str) -> str:
    """Avaliação sem identificadores do paciente, com tamanho limitado."""
    texto = re.sub(r"[ \t]+", " ", (texto or "").strip())
    texto, _ = privacy.redact_identifiers(texto)
    return texto[:AVALIACAO_MAX_CHARS].strip()


def juntar_avaliacao(escrita: str, transcricao: str) -> str:
    partes = []
    if escrita.strip():
        partes.append(escrita.strip())
    if transcricao.strip():
        partes.append(f"(áudio transcrito) {transcricao.strip()}")
    return limpar_avaliacao("\n".join(partes))


def descricao_com_avaliacao(descricao: str, avaliacao: str) -> str:
    """A avaliação também entra na análise do exame, como contexto clínico."""
    if not avaliacao:
        return descricao
    bloco = f"Avaliação do profissional: {avaliacao}"
    return f"{descricao} | {bloco}" if descricao else bloco


def _artigos(referencias: list[dict]) -> str:
    linhas = []
    for grupo in referencias or []:
        for art in grupo.get("artigos") or []:
            if art.get("pmid") and art.get("titulo"):
                foco = f" [{art['foco']}]" if art.get("foco") else ""
                linhas.append(f"- PMID {art['pmid']} — {grupo.get('tema', '')}{foco}: {art['titulo']} ({art.get('ano', '')})")
    return "\n".join(linhas) or "(nenhum artigo encontrado para este laudo)"


def build_prompt(laudo: str, avaliacao: str, referencias: list[dict]) -> str:
    subsecoes = "\n".join(SUBSECOES)
    return f"""Você é fisioterapeuta e médico do esporte experiente e está raciocinando junto com o
fisioterapeuta que avaliou este paciente. Ele já mandou o exame (laudo de apoio abaixo, gerado a
partir das imagens) e a avaliação clínica que fez (ditada em áudio ou escrita). Devolva o raciocínio
que um colega experiente faria, pronto para ele usar.

LAUDO DE APOIO DO EXAME:
{laudo[:24000]}

AVALIAÇÃO CLÍNICA DO PROFISSIONAL:
{avaliacao}

ARTIGOS DO PUBMED JÁ SELECIONADOS PARA ESTE LAUDO (os únicos que você pode citar):
{_artigos(referencias)}

Escreva SOMENTE o bloco abaixo, em português do Brasil, começando pelo título e com estes
subtítulos exatos, nesta ordem:

{TITULO}
{subsecoes}

O que cada parte deve ter:
- Resumo do caso: 2 ou 3 linhas — quem é o paciente, a queixa, o que ele quer voltar a fazer e a
  hipótese principal ("compatível com…").
- O que o exame mostra: os achados que importam para este caso, com a força de evidência que o laudo
  deu ([FORTE], [MODERADO]). Não acrescente achado que o laudo não tem.
- O exame bate com a clínica?: comece com **Concordante**, **Parcialmente concordante** ou
  **Discordante** e explique item por item: quais achados explicam a dor, os testes positivos e a
  perda de função; quais achados provavelmente são incidentais (comuns em pessoas sem sintomas da
  mesma idade); e o que a clínica mostra que o exame não explica.
- Sinais de alerta: os que aparecem no laudo ou no relato (dor noturna que não alivia, perda de peso,
  febre, déficit neurológico, incapacidade de apoiar o peso, sinais de fratura, infecção, cauda
  equina…), com a conduta (encaminhar a quem e com que urgência). Se não houver, diga isso e liste o
  que vale perguntar ou checar, se faltou no relato.
- O que ainda considerar: diagnósticos diferenciais; testes, medidas e perguntas que faltaram na
  avaliação; quando outro exame ou um encaminhamento mudaria a conduta.
- Conduta baseada em evidências: o que as diretrizes e a evidência atual recomendam para este quadro,
  dentro da fisioterapia — educação, manejo de carga, exercício (tipo, progressão), fases, critérios
  objetivos de progressão e de retorno à atividade que o paciente quer. Cite artigos só da lista acima,
  no formato (PMID 12345678); nunca invente referência. Sem artigo adequado, escreva sem citar.
  Remédio, infiltração e cirurgia não são indicados aqui: se o caso pedir, diga a quem encaminhar.
- Para explicar ao paciente: 120 a 200 palavras em linguagem simples, falando com o paciente ("você"),
  tom calmo, sem termos técnicos sem explicação, sem prometer resultado; termine convidando a levar
  as dúvidas para a próxima sessão.

Regras gerais:
- Não contradiga a força de evidência do laudo e não dê diagnóstico fechado: use "compatível com".
- Se a avaliação estiver curta demais para concluir algo, diga o que faltou em vez de inventar.
- Sem introdução antes do título e sem nada depois da última parte."""


def parse(texto: str) -> str | None:
    """O bloco de raciocínio, a partir do título, se tiver todas as partes; senão None."""
    texto = (texto or "").strip()
    inicio = texto.find("## RACIOCÍNIO CLÍNICO")
    if inicio < 0:
        return None
    bloco = texto[inicio:].strip()
    posicoes = [bloco.find(sub) for sub in SUBSECOES]
    if any(p < 0 for p in posicoes) or posicoes != sorted(posicoes):
        return None
    return bloco


def texto_para_paciente(laudo: str) -> str | None:
    """A última parte do bloco de raciocínio (o texto ao paciente), em qualquer idioma.

    Funciona também depois da tradução, quando os subtítulos já estão em inglês:
    o bloco é o primeiro título "## " do laudo e o texto é a sua última seção "### ".
    """
    texto = (laudo or "").strip()
    if not texto.startswith("## "):
        return None
    fim = texto.find("\n## ", 3)
    bloco = texto if fim < 0 else texto[:fim]
    partes = re.split(r"(?m)^###\s.*$", bloco)
    if len(partes) < len(SUBSECOES) + 1:
        return None
    paciente = partes[-1].strip()
    return paciente or None


def com_raciocinio(laudo: str, bloco: str) -> str:
    """O raciocínio vai no topo: é a resposta ao que o profissional perguntou."""
    return f"{bloco.strip()}\n\n{laudo.strip()}"
