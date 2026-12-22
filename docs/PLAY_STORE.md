# Three Health na Play Store

O app Android é uma *Trusted Web Activity* (TWA): o site de produção aberto em tela
cheia. Não há segundo código para manter; publicou no site, atualizou no app.

## Pronto no código

| Item | Onde |
|---|---|
| Manifesto e ícones | `/manifest.webmanifest`, `static/icons/` |
| Service worker (só a página "sem conexão"; nunca guarda dado de saúde) | `/sw.js`, `templates/sw.js` |
| Entrada do app, sem preço nem checkout | `/app`, `web/loja.py` |
| Vínculo app ↔ domínio | `/.well-known/assetlinks.json` |
| Política de privacidade | `/privacidade` |
| Exclusão de conta | `/conta` e `/privacidade#exclusao` |

**Modo app:** abrir por `/app` grava o cookie de sessão `th_app`. Com ele, `/planos` e
`/checkout` são bloqueados e os links de compra somem. A TWA divide os cookies com o
Chrome do aparelho: quem usa o app também vê o site sem venda no Chrome daquele
celular, até a sessão do navegador terminar.

## Antes de enviar (decisões do responsável)

- [ ] **Anvisa:** parecer de especialista sobre enquadramento como software dispositivo
      médico (RDC 657/2022 e RDC 751/2022). Vale também para a versão web.
- [ ] **Conta de organização** no Play Console (o Google a exige para apps médicos), com D-U-N-S.
- [ ] **Domínio definitivo.** O app fica preso ao domínio: decida antes de gerar o
      pacote (ex.: `app.threehealth.com.br`) e atualize `APP_BASE_URL`.
- [ ] **Nome do pacote.** Não muda depois de publicado (ex.: `br.com.threehealth.app`).
- [ ] Revisão jurídica de `/privacidade`; preencher `PRIVACY_CONTROLLER` e `PRIVACY_CONTACT_EMAIL`.

## Gerar o pacote

Precisa de Node.js; o Bubblewrap oferece instalar o JDK e o Android SDK.

```bash
npx @bubblewrap/cli init --manifest=https://SEU-DOMINIO/manifest.webmanifest
```

Nas perguntas, use o nome do pacote escolhido e **`/app` como URL inicial** (o
manifesto traz `/`, que é a do site). Sem isso o app abre com os preços à mostra.

```bash
npx @bubblewrap/cli build
```

Guarde o arquivo da chave (`android.keystore`) e as senhas fora do repositório, com cópia.

## Ligar o app ao domínio

1. Envie o `.aab` para um teste interno no Play Console.
2. Copie o SHA-256 da **chave de assinatura do app** (a do Google, não só a de envio).
3. Na Vercel, defina `ANDROID_PACKAGE_NAME` e `ANDROID_CERT_FINGERPRINTS` e faça novo deploy.
4. Confira `https://SEU-DOMINIO/.well-known/assetlinks.json`. Se o app abrir com a barra
   do navegador, o fingerprint está errado.

## Formulários do Play Console

- **Acesso ao app:** crie uma conta de demonstração com plano ativo e pacientes fictícios.
- **Apps de saúde:** declare as funções médicas conforme o parecer da Anvisa.
- **Segurança dos dados:** use a lista de `/privacidade`. Inclui informações de saúde,
  fotos, áudio, arquivos, nome, e-mail, CPF, histórico de compras e identificadores.
- **Exclusão de conta (URL):** `https://SEU-DOMINIO/privacidade#exclusao`
- **Público-alvo:** 18 anos ou mais.

## Rascunho da página na loja

**Nome:** Three Health

**Descrição curta:** Apoio à leitura de exames musculoesqueléticos para profissionais de saúde.

**Descrição completa:**

> A Three Health ajuda profissionais e estudantes da saúde a organizar a leitura de
> exames musculoesqueléticos e a acompanhar a evolução dos pacientes.
>
> • Análise de apoio para RM, raio-X, TC e ultrassom
> • Dinamometria e exames laboratoriais
> • Avaliação clínica por áudio ou texto
> • Prontuário com metas, evolução e comparação entre exames
>
> É necessário ter uma conta. O resultado é gerado por inteligência artificial, pode
> conter erros e deve ser revisado por profissional habilitado. Não é laudo radiológico
> e não substitui diagnóstico, prognóstico ou conduta médica.

O aviso sobre ser ou não dispositivo médico depende do parecer da Anvisa: não escreva
"não é um dispositivo médico" sem essa confirmação.

**Ainda faltam:** ícone de 512 px (use `static/icons/icon-512.png`), imagem de destaque
(1024 × 500) e capturas de tela, sempre com pacientes fictícios.
