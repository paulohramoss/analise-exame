# Three Health

> Analisador de exames de imagem musculoesqueléticos, com laudo estruturado.

---

## Visão Geral

A **Three Health** analisa imagens de exames ortopédicos — RM, Raio-X, TC e US de joelho, coluna, ombro, quadril, pé/tornozelo, mão/punho e cotovelo. O sistema identifica a região anatômica, compara com imagens de referência normais e gera um laudo estruturado com achados classificados por força de evidência, impressão diagnóstica e conduta. Com a chave da Anthropic configurada, Gemini e Claude analisam o exame de forma independente e uma síntese de consenso produz o laudo final.

> **Aviso clínico:** Esta ferramenta destina-se exclusivamente ao uso como auxiliar por profissionais de saúde habilitados. **Não substitui** o diagnóstico médico especializado.

---

## Funcionalidades

- Upload de PNG, JPG, WEBP, GIF e **DICOM** (`.dcm`, convertido e com metadados anonimizados)
- **Dinamometria** (isocinética, isométrica portátil e plataforma de força) e **exames laboratoriais** (sangue e bioquímica): a IA lê os valores do relatório e o sistema calcula déficits, índices de simetria, relações agonista/antagonista e resultados fora da faixa do próprio laudo
- **US transvaginal — controle de folículos**: a IA lê as medidas do caliper na tela do aparelho (D1, D2, D3) ou do laudo e o sistema calcula diâmetro médio, volume (elipsoide, D1 × D2 × D3 × 0,523), contagem de folículos antrais por ovário, volume ovariano e confere os valores com os do aparelho. O sistema não mede na imagem. Um US pélvico enviado como "imagem" é reconhecido pela detecção visual e segue por esse módulo
- **Correlação no prontuário**: parecer que cruza imagem, dinamometria, exames de sangue, tratamentos e evolução de um paciente
- Upload de **PDF**: cada página vira imagem para a análise (filmes exportados ou laudos anteriores) e o texto entra como contexto clínico; nome, CPF, prontuário e demais identificadores saem do texto e são tarjados de preto na imagem da página
- Detecção da região anatômica pela descrição/nome do arquivo e, se preciso, pela própria imagem
- Comparação com imagens de referência normais (`reference_data/<região>/`)
- Laudo por consenso dual Gemini + Claude (ou só Gemini, sem chave Anthropic)
- **Sinais de alerta no topo** (seção 0, destacada em vermelho): fratura, lesão agressiva, infecção, compressão neural, osteonecrose, rotura com janela cirúrgica — com especialidade e urgência do encaminhamento
- **Consenso conservador:** um achado só vira [FORTE] se as duas análises concordarem; o que só uma viu fica como [A CONFIRMAR], fora da impressão. Sinais de alerta seguem a regra inversa: basta uma análise apontar
- Saída como **documento de apoio**, não laudo radiológico: "impressão de imagem" em hipóteses, sem indicar cirurgia ou medicamento, com critérios de encaminhamento e considerações para a reabilitação (uso por médicos, fisioterapeutas e estudantes)
- Referências científicas do PubMed ao final de cada laudo: para cada lesão encontrada, artigos sobre o diagnóstico e o tratamento (revisões sistemáticas, meta-análises e diretrizes), com PMID e DOI
- Achados circulados dentro das imagens por grau de certeza (verde = forte, amarelo = moderado, vermelho = baixo), com a localização exata de cada estrutura alterada, na tela e no PDF
- Planos pagos (Asaas: PIX, boleto, cartão na página do Asaas), trial gratuito embutível por iframe
- Opt-in de e-mail no trial (artigos e novidades) e lembrete automático de checkout abandonado, com descadastro em um clique (`web/marketing.py`)
- Histórico de laudos, dashboard da clínica e validação clínica dos laudos
- **Registro profissional conferido** (formato e UF/região do CRM, CREFITO ou outro conselho, coerente com o perfil) e **termo de responsabilidade** aceito por versão, registrado na conta (`/termo-responsabilidade`, `web/professional.py`)
- **Leitura pela CIF** (estruturas, funções, atividades e participação, fatores contextuais) e **plano de reabilitação** no laudo — metas, medidas para reavaliação e prazo —, que vira tratamento no prontuário com um clique ("Montar plano a partir deste laudo")
- **"A IA errou isso"** em um clique, por categoria (achado inventado, achado perdido, alerta perdido…); com autorização do profissional, vira rascunho de caso de avaliação (`python -m evals.import_feedback`)
- Prontuário de pacientes: cadastro com nome e CPF (cifrados), laudos vinculados, tratamentos, evolução (dor e função) com gráfico e linha do tempo. Cada profissional vê só os próprios pacientes
- API REST autenticada por chave (`/api/analyze`)
- Fila assíncrona opcional (Redis + RQ) e orçamento de custo diário por escopo
- LGPD: identificadores removidos do texto clínico, exportação e exclusão de conta pelo titular, retenção automática
- Painel interno de custos e qualidade (`/admin/custos`) e avaliação de laudos (`evals/`)
- **Edição do laudo pelo profissional**: corrige, apaga ou acrescenta achados; a versão da IA fica guardada (e pode ser restaurada) e o painel mostra quanto do texto da IA é confirmado e quais seções mais são corrigidas (`core/laudo_edicao.py`)
- **"O que mudou"** (`/pacientes/<id>/retorno`): exame novo × anterior do mesmo tipo, item a item — laboratoriais pela faixa de referência, dinamometria pelo LSI (critério de retorno ≥ 90%), imagem com achados e impressão lado a lado (`core/comparacao.py`)
- **Metas por paciente** ("LSI quadríceps ≥ 90", "Ferritina > 50" ou livres com prazo), conferidas a cada exame novo com tendência e progresso, e **lembretes de reavaliação** com e-mail diário sem nome de paciente (`core/acompanhamento.py`, `/cron/lembretes`)
- **Tela Hoje** (`/hoje`): reavaliações do dia, metas que o último exame moveu e laudos da semana sem validação; **busca única** (`/busca`) por paciente, CPF, exame ou achado; prontuário do paciente em **CSV**
- **Leitura incerta em amarelo**: a extração declara dúvida por item e checagens pegam vírgula/unidade/lado improváveis; painel laboratorial com filtro "só alterados" e painéis normais recolhidos
- **Chave do prontuário**: rotação sem perda (`PRONTUARIO_ENCRYPTION_KEYS_ANTIGAS`), verificação e impressão digital (`python -m scripts.prontuario_chaves`)
- **Raciocínio clínico por ditado**: o fisioterapeuta manda o exame e dita (ou escreve) a avaliação que já faria — onde dói, testes positivos, função, objetivo do paciente. Recebe no topo do laudo o raciocínio pronto: o que o exame mostra, se bate com a clínica (concordante, parcial ou discordante, com achados provavelmente incidentais), sinais de alerta, o que ainda considerar, a conduta pela evidência (citando só os artigos do PubMed do próprio laudo) e um texto simples para o paciente, que também já preenche o "Relatório para o paciente". O ditado é o reconhecimento de voz do próprio navegador (Chrome, Edge e Safari), sem custo de IA e sem áudio no servidor (`static/avaliacao-ditado.js`, `core/raciocinio.py`). A API ainda aceita um arquivo de áudio (`evaluation_audio`), transcrito pelo Gemini quando ele está ligado
- **Escriba da sessão** no prontuário: o fisioterapeuta dita (ou escreve) a sessão em "Registrar evolução" e clica em "Organizar com IA"; a nota volta no formato SOAP (Subjetivo, Objetivo, Avaliação, Plano), com a dor e o escore funcional quando foram ditos e uma dica do que faltou registrar. Nome, CPF e telefone saem antes de o texto ir para a IA, nada é salvo sem o profissional conferir, e "Desfazer" devolve o ditado (`core/escriba.py`, `static/evolucao-escriba.js`)
- **Prescrição de exercícios** no prontuário: o fisioterapeuta monta o programa domiciliar a partir de uma biblioteca organizada por articulação (joelho, quadril, coluna, ombro, tornozelo, cotovelo, punho e mão), em que cada exercício cita os estudos que o sustentam (revisões Cochrane, diretrizes da JOSPT e ensaios randomizados, por PMID e DOI conferidos no PubMed). Também aceita exercícios livres. O paciente abre um link sem login (`/p/<token>`, fora de buscadores, sem nome nem CPF), vê como fazer cada exercício e marca "fiz hoje" com a dor do dia. O profissional vê a adesão dos últimos 14 dias e a dor média, envia o link por WhatsApp e pode gerar um novo link, o que desativa o anterior (`core/exercicios.py`, `static/programa-exercicios.js`, migration `2026-12-24-programa-exercicios.sql`)
- **Chat clínico** ("Pergunte ao prontuário"): o profissional pergunta sobre o paciente ("a força melhorou desde a primeira dinamometria?", "está fazendo os exercícios?") e a IA responde só com o que está registrado: laudos vinculados, tratamentos, evoluções e o programa de exercícios com a adesão. Cada informação vem com a fonte (L1 laudo, T1 tratamento, E1 evolução, P programa), que vira uma etiqueta com o tipo e a data. O que não está no prontuário a resposta diz que não consta, e a sugestão clínica vem separada, como apoio. Nome, CPF e telefone não vão para a IA, e a conversa não é gravada, só fica na tela (`core/chat_clinico.py`, `static/chat-clinico.js`, limite `CLINICAL_CHAT_RATE_LIMIT`)
- **Laudo em inglês** para profissionais de fora do Brasil: o profissional escolhe o idioma no envio (Português (Brasil) ou English). A análise é a mesma; o laudo pronto, os achados marcados e o painel laboratorial são traduzidos no fim, com etiquetas [STRONG]/[MODERATE], PDF com rótulos e aviso legal em inglês, e a explicação para o paciente e o parecer de correlação escritos direto no idioma (`core/idioma.py`)
- **Contas institucionais** (universidades com vários campi): a instituição contrata por aluno e a franquia de laudos é somada (alunos ativos × laudos por aluno, por mês); professores e coordenação entram sem custo. A coordenação sobe a turma por CSV ou lista colada, remove e reativa membros e acompanha o uso do mês por campus, com excedente e CSV para faturamento (`/instituicao`). O contrato (vigência, preço, franquia, se o excedente é cobrado ou bloqueia as análises) é cadastrado pela Three Health em `/admin/instituicoes`. Cada membro entra pelo login normal (`/acesso` para criar a senha); membro removido ou contrato vencido perde o acesso em até 1 minuto (`core/institucional.py`, `web/routes/instituicao.py`, migration `2026-12-15-contas-institucionais.sql`) Convite por e-mail em lote pelo painel e envio diário do que sobrar (`/cron/convites`), com aviso pronto para a turma. Teste de carga com N campi: `python scripts/carga_institucional.py --campi 10`.
- **Operação**: cache compartilhado no Redis (análises e PubMed), alerta de erros de IA (`core/ai_monitor.py`), fila prioritária para plano pago com retentativa (`python -m scripts.reprocessar_fila`) e testes de ponta a ponta no navegador (`e2e/`, `pytest e2e`)

---

## Estrutura do Projeto

```
analise-exame/
├── app.py                  # Monta a aplicação Flask (create_app); objeto WSGI `app`
├── worker.py               # Worker da fila de análise (RQ) — processo separado
├── api/index.py            # Entrada da Vercel (reexporta `app`)
├── web/                    # Camada HTTP
│   ├── routes/             # Blueprints: analysis, laudos, billing, auth
│   ├── security.py         # Cookies/tokens assinados, sessão premium, IP do cliente
│   ├── accounts.py         # Plano ativo e emissão da sessão
│   ├── uploads.py          # Upload e conversão de DICOM e PDF
│   ├── costs.py            # Orçamento de custo e cota do trial
│   ├── presentation.py     # Formatação e mensagens ao usuário
│   ├── hooks.py            # before/after request, CSRF, cabeçalhos de segurança
│   ├── access_log.py       # Log de acesso assíncrono
│   ├── extensions.py       # Rate limiter
│   └── config.py           # Ambiente, planos, chaves e modelos
├── core/                   # Regras sem dependência do Flask
│   ├── analyzer.py         # Análise com Gemini/Claude, consenso, normalização de imagem
│   ├── reference_images.py # Detecção da região e imagens de referência
│   ├── db.py               # Persistência no Supabase
│   ├── jobs.py             # Fila assíncrona (RQ)
│   ├── cost_tracking.py    # Custo por análise e contadores diários
│   ├── privacy.py          # Remove identificadores do texto clínico (LGPD)
│   ├── asaas.py, mailer.py, email_validation.py, ttl_cache.py, ...
├── templates/, static/     # Interface (Jinja + CSS/JS sem framework)
├── reference_data/         # Imagens normais por região e atlas em PDF
├── supabase_migrations/    # schema.sql consolidado + migrations datadas
├── evals/                  # Avaliação de qualidade dos laudos (casos + pontuação)
└── tests/                  # pytest
```

---

## Banco de Dados

O schema completo do Supabase está documentado em
[`docs/SCHEMA.md`](docs/SCHEMA.md) (diagrama e explicação de cada tabela) e
em [`supabase_migrations/schema.sql`](supabase_migrations/schema.sql) (DDL
consolidado e idempotente — seguro rodar num projeto novo ou no existente).

---

## Instalação e Execução

### Pré-requisitos

- Python 3.12 (versão usada no CI e na Vercel; o código exige no mínimo 3.10)
- Chave de API do Google Gemini — obtenha em [aistudio.google.com](https://aistudio.google.com/app/apikey)
- Opcional: chave da Anthropic (consenso dual), Supabase (persistência), Asaas (pagamentos), Redis (fila)

### 1. Clonar o repositório

```bash
git clone <url-do-repositorio>
cd analise-exame
```

### 2. Criar e ativar o ambiente virtual

```bash
python -m venv venv

# Linux / macOS
source venv/bin/activate

# Windows
venv\Scripts\activate
```

### 3. Instalar dependências

```bash
pip install -r requirements-dev.txt   # desenvolvimento (inclui pytest, ruff, pip-audit)
```

Em produção a Vercel instala `requirements.txt`. Os dois arquivos são
**travados** (todas as versões, inclusive transitivas) e gerados pelo
`pip-compile` — veja [Dependências](#dependências).

### 4. Configurar variáveis de ambiente

```bash
cp .env.example .env
```

Edite o arquivo `.env` e defina sua chave de API:

```env
GEMINI_API_KEY=sua_chave_aqui
```

Se você já usa a nomenclatura da documentação do Google, `GOOGLE_API_KEY`
também é aceito como alias local.

O app usa um orçamento de tempo para manter a geração do consenso abaixo de
90 segundos. O atlas PDF (`reference_data/docs/`) é enviado em toda análise
quando `INCLUDE_REFERENCE_PDF=true` — isso adiciona latência de upload, então
reavalie `ANALYSIS_BUDGET_SECONDS` se notar timeouts:

```env
ANALYSIS_BUDGET_SECONDS=90
INCLUDE_REFERENCE_PDF=true
```

### 5. Iniciar a aplicação

```bash
python app.py
```

Acesse a interface em: `http://localhost:5000`

### 6. Rodar os testes

```bash
pytest -q
```

```bash
ruff check .
```

Os testes não usam rede nem o seu `.env` (ver `tests/conftest.py`).

---

## Privacidade (LGPD)

- **Minimização:** a descrição clínica passa por `core/privacy.py` antes de ir
  aos modelos de IA e ao banco — nome, CPF/CNPJ, CNS, RG, telefone, e-mail e
  data de nascimento viram `[removido]`. O DICOM só guarda hashes dos UIDs.
- **Direitos do titular:** em `/conta` o cliente baixa seus dados (JSON) e
  exclui a conta (senha + confirmação). A exclusão apaga laudos, imagens,
  validações, sessões e logs; as cobranças ficam, sem vínculo, por guarda fiscal.
- **Marketing com consentimento:** o trial continua anônimo; o e-mail só é
  gravado se a pessoa marcar o opt-in (desmarcado por padrão), junto com a
  frase aceita. O lembrete de checkout vai uma única vez por cobrança, só para
  quem gerou a cobrança, e só depois de conferir no Asaas que ela segue em
  aberto. Todo e-mail tem link e cabeçalho de descadastro; quem sai entra em
  `email_descadastros` e não recebe mais nada além de e-mail essencial da conta.
  Para ligar o lembrete: `CRON_SECRET` na Vercel (o cron está em `vercel.json`,
  todo dia às 10h de Brasília) + SMTP e `APP_BASE_URL` configurados.
- **Política pública:** `/privacidade` (`templates/politica_privacidade.html`). Mudou o
  tratamento de dados ou entrou fornecedor novo? Atualize o texto e a `POLITICA_VERSAO`.
- **App Android:** passo a passo da Play Store em [`docs/PLAY_STORE.md`](docs/PLAY_STORE.md).
- **Retenção:** prazos aplicados diariamente pelo banco — ver
  [`docs/SCHEMA.md`](docs/SCHEMA.md#retenção-de-dados-lgpd).

---

## Observabilidade

- **`/admin/custos`** (com o acesso admin): análises, custo estimado e taxa de
  "consenso rápido" por dia e por modo (premium, trial, API).
- **Alerta:** se o consenso rápido passar de `CONSENSUS_FALLBACK_ALERT_RATIO`
  no dia, sai um log de erro (Sentry) uma vez por dia.
- **`trace_id`:** toda resposta traz `X-Trace-Id`; o mesmo id aparece nos logs
  JSON do processo web e do worker que processou o job.

---

## Avaliação de qualidade dos laudos

Antes de trocar prompt, modelo ou orçamento de tempo, rode o conjunto de casos
de referência e compare com a execução anterior — ver
[`evals/README.md`](evals/README.md).

```bash
python -m evals.run_eval --baseline evals/results/<execucao-anterior>.json
```

---

## Dependências

- `requirements.in` / `requirements-dev.in` — dependências **diretas**, com a
  versão mínima aceita. É aqui que se adiciona ou remove um pacote.
- `requirements.txt` / `requirements-dev.txt` — lock gerado; não edite à mão.

Depois de mudar um `.in`, ou para atualizar um pacote específico:

```bash
pip-compile --strip-extras requirements.in
```

```bash
pip-compile --strip-extras requirements-dev.in
```

```bash
pip-compile --strip-extras --upgrade-package flask requirements.in
```

O CI roda `pip-audit -r requirements.txt` e **falha** se o lock tiver alguma
vulnerabilidade conhecida.

---

## Fila de análise assíncrona (opcional)

Por padrão, cada análise roda dentro do próprio ciclo de request/response do
Flask — o cliente espera até ~90s pela resposta. Isso é simples e funciona
bem em baixo volume, mas sob carga cada análise em andamento ocupa um worker
HTTP inteiro, reduzindo a capacidade de atender outras requisições ao mesmo
tempo (mesmo as rápidas, como a página inicial).

Configurando um Redis real em `RATELIMIT_STORAGE_URI` ou
`ANALYSIS_QUEUE_REDIS_URL` (ver `.env.example`), as rotas de análise
(`/analyze`, `/trial/analyze`, `/api/analyze`) passam a enfileirar o
trabalho e responder em milissegundos com um `job_id` — o cliente faz
polling do status até o laudo ficar pronto. **Sem Redis configurado, nada
muda**: as rotas caem automaticamente no caminho síncrono existente.

Quem processa a fila é um worker separado do processo web:

```bash
python worker.py
```

Esse processo precisa rodar em algo que sustente processos de longa duração
(uma VM, um container, um serviço always-on como Railway/Render) — **não
funciona hospedado como função serverless da Vercel**, que não mantém
processos em background entre invocações. Se você deploia só na Vercel sem
um worker rodando em outro lugar, não configure `ANALYSIS_QUEUE_REDIS_URL`
(ou deixe `RATELIMIT_STORAGE_URI=memory://`) para permanecer no caminho
síncrono.

Como o worker é um processo separado sem interface HTTP própria, use o
endpoint `GET /health` do processo web para monitorar as duas dependências
externas que ele compartilha com o app: retorna `200` com
`{"status": "ok", "checks": {"redis": "ok"|"disabled", "supabase": "ok"|"disabled"}}`,
ou `503`/`"status": "degraded"` se alguma dependência configurada não
responder. Configure seu monitor de uptime (Railway/Render/UptimeRobot) para
esse endpoint.

Se `SENTRY_DSN` estiver definido, o worker também reporta exceções dos jobs
de análise ao Sentry com `release` = SHA curto do commit (mesmo valor que o
processo web usa) — permite ver exatamente qual deploy introduziu um erro.
Defina `SENTRY_DSN` também nas variáveis de ambiente de onde o worker roda
(Railway/Render), não só na Vercel.

Detalhes de implementação em [`core/jobs.py`](core/jobs.py).

---

## API REST

A aplicação expõe um endpoint para integração programática.

**Endpoint:** `POST /api/analyze`

A rota exige uma chave de acesso cadastrada em `API_ACCESS_KEYS` (ver
`.env.example`). Sem chaves configuradas, a API fica desligada (401). As
análises usam as chaves Gemini/Anthropic do servidor e entram no orçamento de
custo diário.

```bash
curl -X POST http://localhost:5000/api/analyze \
  -H "X-API-Key: sua_chave_de_acesso" \
  -F "exam_image=@/caminho/para/exame.jpg" \
  -F "description=Ressonância magnética do joelho direito" \
  -F "laudo_idioma=en" \   # opcional: pt-BR (padrão) ou en
  -F "clinical_evaluation=Dor anterior há 3 meses, Clarke +, quer voltar a correr" \
  -F "evaluation_audio=@avaliacao.m4a"   # opcionais: avaliação escrita e/ou em áudio
```

**Resposta de exemplo:**

```json
{
  "success": true,
  "exam_type": "joelho",
  "analysis": "## 1. IDENTIFICAÇÃO DO EXAME\n...",
  "references_used": 2,
  "model_used": "gemini-2.5-flash",
  "laudo_idioma": "pt-BR"
}
```

Com `laudo_idioma=en`, o laudo volta em inglês. Se a tradução falhar, ele vem em
português, com `"laudo_idioma": "pt-BR"` e `"translation_failed": true`.

---

## Tipos de Exame Suportados

A plataforma é focada em **ortopedia/musculoesquelético**. A região é detectada
pelo nome do arquivo e pela descrição clínica (palavras inteiras, sem acento; a
região com mais termos encontrados vence) e, se nada casar, visualmente pelo
Gemini. Lista completa em `EXAM_TYPE_KEYWORDS` (`core/reference_images.py`).

| Região          | Exemplos de termos detectados                               |
|-----------------|-------------------------------------------------------------|
| `joelho`        | joelho, menisco, patela, LCA, côndilo femoral, platô tibial |
| `coluna`        | coluna, lombar, cervical, hérnia de disco, L4, L5, S1       |
| `ombro`         | ombro, manguito rotador, supraespinhal, acrômio, clavícula  |
| `quadril`       | quadril, acetábulo, cabeça/colo femoral, trocânter, pelve   |
| `pe_tornozelo`  | pé, tornozelo, calcâneo, tálus, metatarso, fáscia plantar   |
| `mao_punho`     | mão, punho, carpo, escafoide, rádio distal, falange         |
| `cotovelo`      | cotovelo, epicôndilo, olécrano, cabeça do rádio, ulna       |
| `geral`         | nenhuma região identificada                                 |

---

## Stack Tecnológica

| Camada     | Tecnologia                              |
|------------|-----------------------------------------|
| Backend         | Python 3, Flask                                                     |
| IA              | Google Gemini (`GEMINI_MODEL`) + Claude (`CLAUDE_MODEL`) em consenso dual |
| Fila (opcional) | Redis + RQ (worker separado — ver "Fila de análise assíncrona")     |
| Banco de dados  | Supabase (Postgres)                                                 |
| Monitoramento   | Sentry (opcional), logging estruturado (JSON)                       |
| Referências     | Wikimedia Commons (domínio público)                                 |
| Frontend        | HTML5, CSS3 (sem frameworks externos)                               |

---

## Licença

Distribuído sob a licença MIT. Consulte o arquivo `LICENSE` para mais informações.
