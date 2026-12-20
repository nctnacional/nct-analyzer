# NCT Analyzer Online — como atualizar no GitHub e no Render

Guia simples para substituir os arquivos corrigidos na sua pasta e subir a
atualização. Ferramenta educativa de análise: não é recomendação de
investimento, não garante resultado e mercado envolve risco real.

## O que mudou nesta versão

- A análise online ficou igual à da sua máquina: timeframe 5min, janela de
  24 candles, 4 líderes, 6 seguidores por líder, similaridade mínima 70,
  atualização a cada 240 segundos e varredura limitada a 6 pares
  (EUR/USD, GBP/USD, USD/JPY, USD/CHF, AUD/USD e USD/CAD).
- A análise roda **só enquanto o painel estiver aberto**. Não há mais a
  thread analisando todos os usuários 24 horas. Com o painel aberto, ele
  atualiza sozinho no intervalo configurado; consultas repetidas dentro do
  intervalo usam o último resultado e não gastam créditos da Twelve Data.
- Login, registro, admin e o campo para cada pessoa adicionar até 4 chaves
  próprias da Twelve Data foram mantidos. As chaves continuam
  criptografadas no banco e nunca voltam em texto puro para a tela
  (só mascaradas).
- A coleta usa a lógica robusta da versão local: lote de pares, troca
  automática para a próxima chave do usuário em erro de limite/chave e
  tratamento de erro sem derrubar a análise inteira.
- O `Procfile` foi corrigido (antes estava `app:application`, que não
  existe no código) e agora atende vários usuários ao mesmo tempo:
  `web: gunicorn --workers 1 --threads 8 --timeout 120 app:app`.
  Enquanto a análise de um usuário espera a resposta da Twelve Data,
  os outros continuam sendo atendidos, sem fila e sem custo extra.
- Teste de 7 dias: o cadastro novo entra na hora e, 7 dias depois, a
  conta é bloqueada automaticamente uma única vez (sem excluir). Você
  libera a conta no Painel Admin (botão Liberar) e, depois disso, ela só
  é bloqueada manualmente. Sua conta de admin nunca é bloqueada sozinha.
- Tutorial da chave API dentro do painel, logo abaixo dos campos das
  chaves: abre sozinho para quem ainda não tem chave e fica recolhido
  para quem já tem, com links para criar a conta grátis na Twelve Data
  e abrir a página da chave.

- A tela online mostra as mesmas informações da versão local por líder
  (movimento, score, força, início, força inicial e seguidores com
  movimento e similaridade), o rodapé de informações do sistema, o
  contador de chaves configuradas e a configuração pré-preenchida.
  Nesta atualização de tela, **não** crie banco novo nem recoloque as
  chaves: substitua os arquivos, rode o `atualizar.bat` e o banco e as
  chaves já salvos no Render continuam valendo.

## Estrutura final esperada da pasta do repositório

```text
nct-analyzer/                  <- raiz do repositório
├── .env.example               <- só nomes de variáveis, sem valores reais
├── .gitignore
├── LEIA-ME-ATUALIZAR.md      <- este guia (opcional no GitHub)
├── Procfile                   <- web: gunicorn --workers 1 --threads 8 --timeout 120 app:app
├── README.md
├── analyzer.py
├── app.py
├── atualizar.bat
├── config.json
├── data_source.py
├── extensions.py
├── requirements.txt
├── static/
│   ├── script.js
│   └── style.css
└── templates/
    ├── admin.html
    ├── dashboard.html
    ├── login.html
    └── register.html
```

Pastas/arquivos que existem só no seu computador e **não** vão para o
GitHub: `.git/` (histórico do Git — nunca apague), `.venv/` (ambiente
Python local), `instance/` (banco local de teste), `__pycache__/` e
qualquer `.env` local, se um dia você criar um.

## Conferindo a sua pasta atual (pelos prints)

A sua estrutura está basicamente certa: `templates/` e `static/` já
existem e os arquivos principais estão na raiz com os nomes certos.
Só precisa destes ajustes:

1. **Apagar do repositório** (não fazem parte do app):
   - `templates/app.py.txt` — arquivo estranho dentro de `templates/`;
   - `app.py.backup` — backup antigo na raiz;
   - `Procfile.zip` — zip antigo na raiz.
2. **Conferir `static/`**: precisa ter exatamente `style.css` e
   `script.js` (os corrigidos vão substituir os atuais).
3. **Conferir `templates/`**: precisa ter só `admin.html`,
   `dashboard.html`, `login.html` e `register.html`.
4. `adicionar adm.txt` e `Como atualizar no GitHub.txt` não são arquivos
   do app. Podem ficar na sua pasta, mas o ideal é tirar do GitHub —
   principalmente se tiverem qualquer senha ou chave anotada. Se já
   estiverem no GitHub e tiverem segredo, apague do repositório e troque
   a senha/chave.
5. Não há `.env` visível na sua pasta, e está certo assim: os valores
   reais ficam nas variáveis de ambiente do Render, não em arquivo.

## Passo a passo para atualizar

1. **Faça backup da pasta atual**: copie a pasta inteira do projeto para
   outro lugar (ex.: `nct-analyzer-backup-antes-da-correcao`). Não apague
   a pasta `.git` da pasta original.
2. **Descompacte o ZIP corrigido** numa pasta separada e confira se a
   estrutura é igual ao mapa acima.
3. **Substitua os arquivos**: copie todo o conteúdo da pasta corrigida
   para dentro da pasta do seu repositório, aceitando substituir os
   arquivos de mesmo nome. **Não** copie nem apague `.git/`, `.venv/`,
   `instance/` nem um eventual `.env` local — eles ficam como estão.
4. **Apague os arquivos estranhos** listados acima
   (`templates/app.py.txt`, `app.py.backup`, `Procfile.zip`), se ainda
   estiverem lá.
5. **Checklist rápido antes de subir** (compare com o mapa):
   - [ ] Na raiz estão `app.py`, `analyzer.py`, `data_source.py`,
         `extensions.py`, `config.json`, `requirements.txt`, `Procfile`,
         `.gitignore`, `.env.example`, `README.md` e `atualizar.bat`.
   - [ ] `templates/` tem só os 4 arquivos `.html`.
   - [ ] `static/` tem só `style.css` e `script.js`.
   - [ ] Não há `.env`, arquivo `.db`, `__pycache__`, `.pyc`, backup
         (`.backup`, `.zip`) nem arquivo com código estranho no nome
         (ex.: `app-d7c46724.py`) dentro da pasta que vai subir.
   - [ ] O `Procfile` contém uma linha só: `web: gunicorn --workers 1 --threads 8 --timeout 120 app:app`.
6. **Rode o `atualizar.bat`** com dois cliques, dentro da pasta do
   repositório. Quando ele pedir a mensagem do commit, pode usar:
   `Corrige analise online igual a local e roda so com painel aberto`
7. **Confira no GitHub**: abra o repositório `nct-analyzer` e veja se o
   commit novo apareceu na branch `main` e se não subiu nenhum `.env`
   nem `.db`.
8. **Confira no Render**: abra o serviço, veja a aba de eventos/deploy e
   aguarde o deploy terminar sem erro. Se o comando de início tiver sido
   alterado manualmente no painel do Render, ele precisa ser
   `gunicorn --workers 1 --threads 8 --timeout 120 app:app`
   (ou ficar vazio para usar o `Procfile`).

## Variáveis de ambiente no Render (só os nomes)

Confira em **Environment** do serviço se existem estes nomes (não cole os
valores em nenhum arquivo nem no GitHub):

- `SECRET_KEY`
- `ENCRYPTION_KEY` — precisa ser a **mesma** de antes, senão as chaves
  já salvas dos usuários não descriptografam.
- `DATABASE_URL` — banco Postgres do Render.
- `ADMIN_EMAIL` — precisa ser o mesmo e-mail usado no login do Renato;
  é ele que libera o Painel Admin para essa conta.

## Depois do deploy, teste assim

1. Abra o link do painel e faça **logout e login de novo** com a sua
   conta. Isso ativa o Painel Admin se o `ADMIN_EMAIL` do Render for o
   mesmo e-mail do seu login; confira só o nome/valor dessa variável no
   Render, sem colar o valor em arquivo nenhum.
2. Confira suas configurações no painel e ajuste para igual à local, se
   o banco tiver guardado valores antigos: timeframe 5min, janela 24,
   líderes 4, seguidores 6, similaridade mínima 70, atualização 240.
   (Os padrões novos valem para contas novas; a sua conta pode ter
   valores antigos salvos.)
3. Confira se suas chaves aparecem como configuradas (mascaradas) e use
   **Testar** em uma delas.
4. Clique em **INICIAR** e deixe o painel aberto: a primeira análise deve
   rodar, mostrar líderes/seguidores, a última atualização e a próxima.
5. Deixe aberto por mais de 4 minutos e veja se atualiza sozinho.
6. Feche o painel: a análise para (é o comportamento combinado) e não
   gasta créditos das chaves com o painel fechado.

## Avisos importantes

- **Nunca suba `.env` nem arquivo `.db` para o GitHub.** O `.gitignore`
  já bloqueia os dois, mas confira o checklist antes do `atualizar.bat`.
- Não compartilhe o banco de dados (`nct_online.db`) com ninguém: ele
  guarda usuários e chaves criptografadas.
- No plano gratuito do Render, o serviço dorme após um tempo sem acesso;
  a primeira abertura pode demorar cerca de 1 minuto. Com o painel
  aberto consultando o estado, ele se mantém acordado durante o uso.
- Cada varredura usa 6 pares; no plano gratuito da Twelve Data isso
  respeita o limite por minuto, mas o limite diário da chave continua
  valendo. Cadastrar mais de uma chave ajuda na troca automática.
- Rótulos dos cartões (MOVIMENTO, SCORE, FORÇA, INÍCIO, FORÇA INICIAL,
  SEGUIDORES, SIMILARIDADE) mais legíveis: aumento moderado de tamanho,
  cor mais clara e espaçamento corrigido, sem mudar o layout.
