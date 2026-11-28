# Publicar direto nas redes

**Português** · [English](PUBLICAR.en.md)

A Máquina de Cortes envia o MP4 final de um corte direto para o seu canal, com o título, a descrição e as hashtags
do **Pacote para postar**. Tudo fica no seu computador: as credenciais e o acesso à conta são gravados em
`data/social.json` (permissão 600), e o vídeo sai do seu PC direto para a API da rede social.

| Rede | Situação |
|---|---|
| YouTube Shorts | ✅ Pronto |
| TikTok | 🗺️ Planejado: veja o [plano](#plano-tiktok) |
| Instagram Reels | Ainda não planejado |

## YouTube Shorts

### 1. Crie as credenciais no Google (uma vez, uns 5 min, grátis)

1. Abra o [Google Cloud Console](https://console.cloud.google.com/projectcreate) e crie um projeto (por exemplo,
   "Maquina de Cortes").
2. Em **APIs e serviços → Biblioteca**, procure **YouTube Data API v3** e clique em **Ativar**.
3. Em **Google Auth Platform** (a antiga "Tela de consentimento OAuth"):
   - **Branding**: nome do app e seu e-mail.
   - **Público-alvo**: tipo **Externo**. Depois clique em **Publicar app** (status "Em produção").
     Se ficar em "Teste", o Google derruba a conexão a cada **7 dias** e você precisa reconectar.
   - O Google não exige verificação para uso pessoal. Na hora de conectar ele mostra
     "O Google não verificou este app": clique em **Avançado → Acessar Maquina de Cortes (não seguro)**.
     O app é seu, então é seguro.
4. Em **Clientes → Criar cliente**, escolha o tipo **App para computador** (Desktop app) e clique em **Criar**.
   Baixe o **JSON**.
   - Com o tipo "App para computador" não é preciso cadastrar endereço de retorno: o Google aceita qualquer porta
     em `127.0.0.1`. Se você usar "Aplicativo da Web", cadastre o endereço que aparece em Configurações
     (`http://127.0.0.1:8000/api/social/youtube/callback`).

### 2. Conecte o canal no app

1. **Configurações → Redes sociais → YouTube Shorts**: cole o JSON baixado (ou o Client ID e o Client secret) e
   clique em **Salvar**.
2. Clique em **Conectar canal**, escolha a conta e **marque todas as permissões**.
3. Você volta para as Configurações com o nome do canal e o selo **Conectado**.

### 3. Publique

Em um corte **renderizado**, clique em **Postar** e, no fim do painel, escolha a visibilidade e clique em
**Publicar no YouTube**. O envio entra na **Fila** com progresso real. Dá para cancelar, e se o app fechar no meio,
ele continua de onde parou quando você abrir de novo. Quando termina, aparece o link do vídeo.

O que vai para o YouTube:

| Campo | De onde vem |
|---|---|
| Título | Título da aba **Shorts** do pacote (ou o título do corte, até 100 caracteres) |
| Descrição | Descrição da aba Shorts + hashtags + `#Shorts` |
| Tags | Hashtags da aba Shorts |
| Idioma | Idioma detectado na transcrição |
| Categoria | Pessoas e blogs |
| Conteúdo para crianças | Não |

Cortes de até 3 minutos em 9:16 viram Shorts automaticamente.

### Limites do YouTube (importante)

- **Vídeos ficam privados até a auditoria.** Todo vídeo enviado por um projeto do Google Cloud que não passou pela
  [auditoria da API do YouTube](https://support.google.com/youtube/contact/yt_api_form) fica travado como
  **privado**, mesmo que você escolha "Público". Depois do envio, mude a visibilidade no
  [YouTube Studio](https://studio.youtube.com). A auditoria é gratuita: preencha o formulário dizendo que é uma
  ferramenta pessoal para enviar os próprios vídeos. Depois que for aprovada, a visibilidade escolhida no app passa
  a valer.
- **Cota: uns 6 envios por dia.** O projeto tem 10.000 unidades de cota por dia e cada envio gasta cerca de 1.600.
  A cota zera à meia-noite do horário do Pacífico (4h ou 5h em Brasília). O mesmo formulário da auditoria permite
  pedir mais cota.
- **Capa personalizada**: a API não troca a capa dos Shorts. Use a capa gerada no pacote pelo app do YouTube.

### Problemas comuns

| Mensagem | O que fazer |
|---|---|
| "A YouTube Data API v3 não está ativada" | Passo 1.2. |
| "O Google recusou a autorização (expirou ou foi revogada)" | O app ficou em modo "Teste" (7 dias) ou você removeu o acesso. Publique o app (passo 1.3) e reconecte. |
| "A permissão de enviar vídeos não foi concedida" | Reconecte e marque todas as caixas na tela do Google. |
| "A cota diária da API do YouTube acabou" | Espere a cota zerar ou peça mais cota no formulário. |
| "Essa conta Google não tem canal no YouTube" | Crie o canal em youtube.com e reconecte. |

### Como funciona por dentro

- `backend/app/services/youtube.py`: OAuth (PKCE, loopback), renovação do token, metadados, upload resumável
  em blocos de 8 MB com repetição em erro temporário (500/502/503/504 e queda de conexão) e retomada da sessão.
  Só usa `httpx`, sem SDK do Google.
- `backend/app/services/social_store.py`: `data/social.json` com escrita atômica, compartilhado por API e worker.
- `backend/app/api/social.py`: `GET /api/social/accounts`, `PUT /api/social/youtube/credentials`,
  `POST /api/social/youtube/connect`, `GET /api/social/youtube/callback`, `DELETE /api/social/youtube` e
  `POST /api/clips/{id}/publish`.
- `backend/app/worker/publish.py`: job `publish` (slot leve, sem GPU). O resultado fica em `Clip.publish_json`.

<a id="plano-tiktok"></a>
## Plano: TikTok (próxima fase)

A estrutura já está pronta para a segunda rede: job `publish` com `platform`, `social.json` por plataforma e
`Clip.publish_json` por plataforma.

**API**: [Content Posting API](https://developers.tiktok.com/doc/content-posting-api-get-started) com
[Login Kit](https://developers.tiktok.com/doc/login-kit-web) (OAuth 2.0 + PKCE).

**Passos para você (no TikTok for Developers)**

1. Criar uma conta em developers.tiktok.com e um app. O app pede ícone, descrição, termos e política de
   privacidade: dá para usar páginas simples, por exemplo um GitHub Pages.
2. Adicionar os produtos **Login Kit** e **Content Posting API**, e pedir os escopos `user.info.basic`,
   `video.upload` e `video.publish`.
3. Cadastrar o endereço de retorno. O TikTok exige um endereço registrado exatamente igual e não tem a exceção de
   loopback do Google. A primeira coisa a testar é se ele aceita `http://127.0.0.1:8000/...` no modo sandbox. Se
   não aceitar, o caminho é uma página HTTPS fixa (GitHub Pages) que só repassa o `code` para o app local.
4. Adicionar a própria conta como **usuário de teste** do sandbox.

**Implementação no app (como foi no YouTube)**

1. `services/tiktok.py`:
   - OAuth: `https://www.tiktok.com/v2/auth/authorize/` e `POST https://open.tiktokapis.com/v2/oauth/token/`
     (access token de 24 h, refresh de 365 dias).
   - `POST /v2/post/publish/creator_info/query/` para saber quais visibilidades e interações a conta aceita
     (o TikTok exige mostrar essas opções antes de postar).
   - Envio do arquivo: `POST /v2/post/publish/video/init/` com `source: FILE_UPLOAD`, `video_size`, `chunk_size`
     e `total_chunk_count`, depois `PUT` na `upload_url` em blocos de 5 a 64 MB com `Content-Range`.
   - Acompanhar com `POST /v2/post/publish/status/fetch/` até `PUBLISH_COMPLETE` ou `SEND_TO_USER_INBOX`.
2. Dois modos de envio, à escolha na hora de publicar:
   - **Rascunho** (`/v2/post/publish/inbox/video/init/`, escopo `video.upload`): o vídeo cai nas notificações do
     app do TikTok e você finaliza pelo celular (escolhe som, capa e publica). Funciona mesmo sem auditoria.
   - **Postar direto** (`/v2/post/publish/video/init/`, escopo `video.publish`): legenda + hashtags do pacote.
     Sem a auditoria do TikTok, só aceita `privacy_level: SELF_ONLY` (só você vê).
3. Configurações: um cartão do TikTok igual ao do YouTube (Client key + Client secret, conectar, desconectar).
4. Painel do corte: botão "Enviar ao TikTok" com a escolha rascunho ou postar e as opções vindas do
   `creator_info` (visibilidade, permitir comentários, dueto e stitch).
5. Testes com a API simulada, como em `tests/test_youtube.py`.

**Limites conhecidos**: sem auditoria, só posts privados e no máximo 5 usuários no app; uns 6 pedidos de envio por
minuto por conta; o TikTok pode limitar quantos posts por dia uma conta faz pela API.
