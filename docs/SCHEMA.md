# Schema do banco (Supabase)

Referência de onboarding para o schema do Postgres usado pela aplicação. O
SQL consolidado e executável está em
[`supabase_migrations/schema.sql`](../supabase_migrations/schema.sql) —
idempotente, seguro de rodar tanto em um projeto Supabase novo quanto no
existente.

Toda a persistência é **fire-and-forget**: se `SUPABASE_URL`/
`SUPABASE_SERVICE_KEY` não estiverem configurados, ou se qualquer chamada ao
banco falhar, a aplicação loga o erro e segue funcionando sem persistir
aquele dado (ver `core/db.py`). Nenhuma dessas tabelas é obrigatória para a
análise em si funcionar — elas existem para histórico, cobrança e
aprendizado supervisionado.

A aplicação acessa o banco com a **service_role key**, que ignora Row Level
Security. Não há políticas RLS — todo controle de acesso (quem pode ver o
laudo de quem) é feito na camada Flask, não no banco.

## Diagrama de relacionamento

```
clientes ──1:N── pagamentos ──1:1── sessoes_acesso
   │                                     │
   │                                     │ (opcional)
   └──────────────1:N────────────────────┴──> analises
                                              │
                        ┌─────────────────────┼─────────────────────┐
                        │                     │                     │
                  imagens_exame        feedbacks_ia       diagnosticos_validados
                  (1 análise : N imagens)  (1:N)                  (1:N)

clientes ──1:N── pacientes ──1:N── tratamentos
                     │   └────1:N── evolucoes
                     └──1:N── analises (paciente_id opcional)

logs_acesso  ──> referencia cliente_id e analise_id (auditoria de requisições)
acessos_prontuario ──> quem abriu/alterou qual prontuário (auditoria)
webhooks_asaas ──> eventos brutos do Asaas, correlacionados por asaas_payment_id
leads / email_descadastros ──> por e-mail, sem FK (o trial é anônimo)
```

## Tabelas

| Tabela | O que guarda | Alimentada por |
|---|---|---|
| `clientes` | Usuário que comprou um plano premium (nome, e-mail, hash de senha) | `core/db.py: upsert_cliente`, fluxo de checkout/login |
| `pagamentos` | Cobrança criada no Asaas (PIX/boleto/cartão), status e payload bruto | `/checkout/pay`, `/webhook/asaas` |
| `sessoes_acesso` | Registro de cada cookie premium emitido após pagamento confirmado | `/api/payment/status` |
| `analises` | Cada laudo gerado — texto completo, modelo usado, tipo de exame, quem é o responsável clínico | `/analyze`, `/trial/analyze`, `/api/analyze` |
| `imagens_exame` | Metadados (não os bytes) de cada imagem enviada numa análise | mesmas 3 rotas acima |
| `feedbacks_ia` | Correção/comentário informal sobre um achado do laudo | formulário de feedback |
| `diagnosticos_validados` | Validação clínica formal por profissional — usada como exemplo de calibração (RAG) no prompt de análises futuras do mesmo tipo de exame | `/validacao-clinica` |
| `logs_acesso` | Uma linha por requisição HTTP (exceto `/static`) — endpoint, status, tempo de resposta | hook `after_request` em `app.py` |
| `webhooks_asaas` | Payload bruto de cada notificação recebida do Asaas | `/webhook/asaas` |
| `pacientes` | Paciente de um profissional (`cliente_id`). Nome e CPF **cifrados** pela aplicação (`nome_cifrado`, `cpf_cifrado`); `cpf_hash` (HMAC) impede CPF repetido para o mesmo profissional | `/pacientes/novo`, `/pacientes/<id>/editar` |
| `tratamentos` | Tratamentos do paciente (tipo, região, início e fim) | `/pacientes/<id>/tratamentos` |
| `evolucoes` | Evolução por consulta: dor (EVA 0-10), escore funcional (0-100) e nota | `/pacientes/<id>/evolucoes` |
| `acessos_prontuario` | Trilha de auditoria de cada visualização/alteração de prontuário | rotas de `/pacientes` |
| `leads` | E-mail de quem usou o `/trial` e marcou o opt-in de artigos e novidades, com a frase exata aceita (`consentimento_texto`) | `/trial/lead` |
| `email_descadastros` | Lista de supressão: quem pediu para não receber lembretes nem marketing | `/descadastrar` |

## Coisas não óbvias

- **`external_reference` em `pagamentos`** pode vir em dois formatos:
  `"email"` (legado) ou `"email\|plano"` (atual). Ver
  `buscar_pagamento_confirmado_por_email` em `core/db.py`.
- **`clientes.sessao_versao`** vai dentro do cookie premium (`sv`). A cada
  requisição o app compara as duas; incrementar a coluna (troca de senha,
  estorno, ou manualmente) derruba todas as sessões do cliente.
- **Validade do plano** = data de confirmação do pagamento (`confirmedDate`
  em `payload_asaas`, ou `created_at` da cobrança) + duração do plano. Login
  com plano vencido é recusado e o cookie nunca passa do fim do plano.
- **RLS** está ligado em todas as tabelas (`2026-10-13-rls-tabelas.sql`),
  só com a policy `service_role_all`: a chave anon não acessa nada.
- **`diagnosticos_validados.grau_concordancia`** (0-100) é o campo que
  determina se um caso entra como exemplo de calibração no prompt: só casos
  com `grau_concordancia >= 80` (padrão) **e** `aprovado_para_referencia = true`
  são reaproveitados, via `buscar_caso_validado_referencia`, cacheado em
  memória por 15 minutos. A aprovação é manual (admin, no Supabase): o texto
  é livre e entra no prompt de todos os clientes, então precisa de curadoria
  (sem dados identificáveis, sem instruções ao modelo).
- **`analises` tem colunas opcionais** (`responsavel_*`) adicionadas depois
  da criação inicial da tabela. `salvar_analise`/`listar_analises`/
  `buscar_analise` fazem *fallback* automático (tentam com essas colunas,
  se falhar tentam sem elas) — então mesmo um banco mais antigo sem essas
  colunas não quebra a aplicação. Rodar `schema.sql` remove essa
  necessidade de fallback.
- **Nenhuma tabela guarda os bytes da imagem do exame** — só metadados
  (hash MD5, tamanho, MIME). Isso significa que não é possível reabrir ou
  re-auditar a imagem original a partir do banco hoje.

## Marcação dos achados nas imagens

- `analises.marcacoes` (jsonb, migration `2026-10-23-marcacoes-laudo.sql`) guarda os
  achados localizados nas imagens: número, imagem, estrutura, local exato, certeza
  (`forte` → verde, `moderado` → amarelo, `baixo` → vermelho) e caixa `box_2d`
  `[ymin, xmin, ymax, xmax]` normalizada de 0 a 1000.
- Gerada por `core/annotations.py` + `analyzer._locate_findings` depois do laudo
  final; desenhada no navegador por `static/laudo-marcacoes.js`. Como as imagens não
  ficam no banco, o laudo salvo mostra só a lista com os locais.

## Relatório para o paciente

- `analises.relatorio_paciente` guarda o laudo reescrito em linguagem simples
  (`core/patient_report.py`, Claude). A IA recebe só o texto do laudo; o nome do
  paciente entra apenas na página (`/laudos/<id>/paciente`), vindo do prontuário.
- `clientes.clinica_nome`, `clinica_contato` e `clinica_logo` (PNG em data URL,
  reprocessado e reduzido para 400 px) formam o cabeçalho do relatório; o
  profissional edita em `/conta`.
- Só o dono do laudo gera ou abre o relatório — nem o admin, que sairia com o logo errado.
- As consultas dessas colunas são separadas de `buscar_analise`: sem a migration
  `2026-10-27-relatorio-paciente.sql`, só o relatório fica indisponível.

## Perfil profissional, termo e erros apontados

Migration `2026-11-14-perfil-profissional-termo-erros-ia.sql`.

- `clientes.profissional_*` guardam o perfil que preenche o responsável dos laudos.
  O registro é gravado normalizado (`core/professional_register.py`): formato e
  UF/região conferidos, sem consulta ao conselho.
- `clientes.termo_aceito_em` / `termo_versao`: aceite do termo de responsabilidade.
  Subir `TERMO_VERSAO` (`web/professional.py`) pede o aceite de novo a todos.
- `feedbacks_ia.secao = 'erro_ia'` com `categoria_erro` e `autoriza_avaliacao`:
  o "a IA errou isso". `evals/import_feedback.py` faz o placar por categoria e
  transforma os autorizados em rascunhos de caso.
- Sem a migration o app segue: o termo é pedido a cada análise e o erro é gravado
  como feedback comum, com `[erro_ia:<categoria>]` no início do comentário.

## Tipos de exame: imagem, dinamometria, laboratoriais e correlação

- `analises.tipo_exame` guarda a região nos laudos de imagem (`joelho`, `ombro`…) e
  `dinamometria`, `laboratorial` ou `correlacao` nos demais.
- Dinamometria e laboratoriais (`core/dynamometry.py`, `core/lab_tests.py`): a IA só
  transcreve os valores do relatório em JSON; déficits, índices de simetria, torque por
  peso, relações agonista/antagonista e a situação de cada exame de sangue (pela faixa
  do próprio laudo) são calculados em código e gravados em `analises.dados_estruturados`
  (migration `2026-10-31-tipos-de-exame.sql`). O tipo vem do formulário ou é detectado
  pelo nome do arquivo, pela descrição e pelo texto do PDF (`analyzer.detect_exam_category`).
- Controle folicular (`core/follicles.py`, `tipo_exame = 'folicular'`): a IA transcreve as
  medidas de folículos, ovários e endométrio da tela do US ou do laudo; diâmetro médio,
  volume, CFA, volume ovariano e a conferência com o aparelho são calculados em código e
  gravados em `analises.dados_estruturados` (mesma coluna, sem migration nova). Também entra
  aqui um exame "imagem" que a detecção visual classifica como `pelve_feminina`.
- Correlação (`/pacientes/<id>/correlacionar`): parecer sobre os laudos do paciente,
  tratamentos e evolução, salvo como uma análise `tipo_exame = 'correlacao'` vinculada ao
  paciente. Nome e CPF não entram no pedido à IA; notas de evolução passam por
  `core/privacy.py`.

## Prontuário de pacientes

- Cada profissional só enxerga os próprios pacientes: toda consulta filtra por
  `cliente_id` (`core/db.py`). O admin tem conta própria (`accounts.admin_cliente_id`)
  e vê só os pacientes que ele cadastrou, nunca os dos profissionais.
- Nome e CPF são cifrados com Fernet em `core/patient_crypto.py`, com a chave
  `PRONTUARIO_ENCRYPTION_KEY` (separada do `FLASK_SECRET_KEY`). Perder a chave
  torna esses campos ilegíveis. Trocar é possível sem perda: chaves antigas em
  `PRONTUARIO_ENCRYPTION_KEYS_ANTIGAS` (MultiFernet) e `scripts/prontuario_chaves.py`
  (`verificar`, `rotacionar --aplicar`, `impressao`). `PRONTUARIO_KEY_FINGERPRINT`
  trava o prontuário se a chave configurada não for a esperada. Sem ela, a
  impressão digital é fixada no 1º uso em `config_seguranca` (só se a chave abre
  os pacientes já gravados); chave diferente bloqueia a gravação de pacientes, e
  uma rotação com a chave antiga em `PRONTUARIO_ENCRYPTION_KEYS_ANTIGAS` atualiza
  a impressão digital sozinha. Como o nome só existe decifrado, a busca
  e a ordenação por nome são feitas na aplicação.
- Nome e CPF nunca vão para os provedores de IA. Ao escolher o paciente na nova
  análise, só idade, sexo e o resumo dos tratamentos pré-preenchem o contexto clínico.
- Excluir o paciente apaga tratamentos e evoluções; os laudos continuam, com
  `paciente_id = null`. Excluir a conta do profissional apaga os prontuários.
- `clientes.dados_exportados_em` guarda quando o profissional baixou a cópia dos
  dados. Se nunca baixou, ou se algum prontuário mudou depois (`pacientes.updated_at`,
  `tratamentos.updated_at`, `evolucoes.created_at`), a exclusão da conta mostra o
  aviso e exige a confirmação `ciente_prontuarios` (`db.resumo_backup_prontuarios`).
- O prontuário exige conta de profissional com plano ativo: sem plano a rota
  redireciona para os planos; o acesso local (sem conta) não cadastra pacientes.

## Prescrição de exercícios

Migration: `supabase_migrations/2026-12-24-programa-exercicios.sql`.

- `programas_exercicio`: programa domiciliar do paciente (um ativo por paciente). `itens` (jsonb) = `[{id, nome, series, repeticoes, frequencia, obs, video}]`; `id` aponta para a biblioteca de `core/exercicios.py`, de onde vêm o "como fazer" e as referências. `token` é o segredo do link do paciente (`/p/<token>`); trocar o token desativa o link antigo.
- `programa_registros`: um registro por dia (`unique (programa_id, data)`) quando o paciente marca "fiz hoje", com `dor_eva` opcional (0–10).

Sem nome nem CPF do paciente. Tudo some em cascata com o paciente e com a conta do profissional. RLS só para `service_role`. Enquanto a migration não for aplicada, o prontuário abre normalmente e só a prescrição fica indisponível.

## Retenção de dados (LGPD)

Prazos aplicados diariamente por `aplicar_retencao_dados()` (pg_cron, migration
`2026-10-13-retencao-dados.sql`):

| Dado | Prazo | Motivo |
|------|-------|--------|
| `analises` do trial (sem conta) | 90 dias | sem titular cadastrado para consultar depois |
| `sessoes_acesso` | 12 meses | auditoria de acesso ao plano |
| `webhooks_asaas` | 12 meses | o status final fica em `pagamentos` |
| `gastos_diarios` | 90 dias | só o dia corrente é usado (e o histórico de custos) |
| `logs_acesso` | 12 meses | partições descartadas por `criar_particoes_logs()`; Marco Civil exige ≥ 6 meses |
| laudos de clientes | enquanto a conta existir | o titular exclui pela página `/conta` |
| prontuários (`pacientes`, `tratamentos`, `evolucoes`, `acessos_prontuario`) | enquanto a conta existir | o profissional exclui o paciente no prontuário, ou a conta em `/conta` |
| `leads` | até o descadastro | o descadastro apaga a linha; fica só o e-mail na lista de supressão |
| `email_descadastros` | indefinido | é o que garante que a pessoa não volte a receber e-mail (LGPD art. 18, IX) |
| `pagamentos` | guarda fiscal | mantidos sem vínculo após a exclusão da conta (LGPD art. 16, I) |

A descrição clínica passa por `core/privacy.py` (remove nome, CPF, CNS, RG,
telefone, e-mail e data de nascimento) antes de ir aos modelos de IA e ao banco.

## Idioma do laudo

- `analises.idioma` (`pt-BR` padrão, ou `en`; migration `2026-11-25-idioma-laudo.sql`).
- A análise é sempre feita em português; com `en`, o laudo pronto, os nomes e locais dos
  achados marcados e os textos dos padrões laboratoriais são traduzidos no fim
  (`core/idioma.py`, prazo próprio `TRANSLATION_TIMEOUT_SECONDS`). Se a tradução falhar,
  o laudo é gravado em português (`idioma = 'pt-BR'`).
- O parecer de correlação e a explicação para o paciente são escritos direto no idioma.
- Sem a migration, laudos em inglês são gravados sem o campo e abrem com os rótulos em português.

