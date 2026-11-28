# Publicar direto nas redes

**Português** · [English](PUBLICAR.en.md)

A Máquina de Cortes envia o MP4 final de um corte direto para o seu canal, com o título, a descrição e as hashtags
do **Pacote para postar**. Tudo fica no seu computador: as credenciais e o acesso à conta são gravados em
`data/social.json` (permissão 600), e o vídeo sai do seu PC direto para a API da rede social.

| Rede | Situação |
|---|---|
| YouTube Shorts | ✅ Pronto |
| TikTok | ✅ Pronto (rascunho e postagem direta): veja [TikTok](#tiktok) |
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

<a id="tiktok"></a>
## TikTok

Dois jeitos de enviar, escolhidos na hora:

| Modo | Como funciona | Sem auditoria do TikTok |
|---|---|---|
| **Rascunho** (recomendado) | O vídeo chega nas **notificações do app do TikTok**. Você abre no celular, coloca som, legenda e publica. A legenda do pacote vai para a área de transferência quando você envia. | ✅ Funciona normalmente (até 5 rascunhos pendentes a cada 24 h) |
| **Postar direto** | Posta com a legenda, a visibilidade e as interações escolhidas no app. | ⚠️ Só com a conta **privada** e visível só para você ("Só eu") |

### 1. Crie o app no TikTok for Developers (uma vez, uns 10 min, grátis)

1. Entre em [developers.tiktok.com](https://developers.tiktok.com/apps) com a sua conta e clique em
   **Connect an app**. Preencha nome, ícone, categoria e descrição. Plataforma: **Desktop**.
   - O TikTok pede links de termos de uso e de política de privacidade. Para uso pessoal, uma página simples
     (por exemplo, no GitHub Pages) basta.
2. Em **Products**, adicione **Login Kit** e **Content Posting API**. Para postar direto, ligue também o
   **Direct Post** da Content Posting API.
3. Em **Scopes**, confira se estão lá: `user.info.basic`, `video.upload` e `video.publish`.
4. No **Login Kit → Redirect URI** (Desktop), cadastre **exatamente** o endereço mostrado no app em
   Configurações → Redes sociais → TikTok:
   `http://127.0.0.1:8000/api/social/tiktok/callback`
   (se você mudou a porta com `MDC_PORT`, use a sua porta).
5. Para usar sem esperar a revisão do app, abra **Sandbox**, crie um sandbox, adicione a sua conta como
   **Target user** e use o Client key/secret do sandbox. Se preferir, envie o app para revisão (**Submit for review**).
6. Copie o **Client key** e o **Client secret**.

### 2. Conecte a conta

**Configurações → Redes sociais → TikTok**: cole o Client key e o Client secret, clique em **Salvar** e em
**Conectar conta**. Na tela do TikTok, deixe todas as permissões ligadas.

### 3. Envie

Em um corte renderizado, clique em **Postar** e, no fim do painel, em **Enviar ao TikTok**:

- **Rascunho**: clique em **Enviar rascunho**. Quando terminar, abra as notificações do app do TikTok.
- **Postar direto**: o app consulta a conta na hora e mostra o nome, as visibilidades permitidas e as interações.
  Como o TikTok exige, a visibilidade não vem escolhida, comentários, dueto e stitch vêm desligados, e há o aviso
  de conteúdo comercial e o termo de uso de música. A capa usa o quadro escolhido no pacote.

Depois do envio, o TikTok processa o vídeo, o que pode levar alguns minutos. O status aparece no corte e o botão
↻ atualiza. Quando o post fica público, o link aparece.

### Limites do TikTok

- **Sem auditoria**: postar direto só funciona com a conta privada, e o post fica "Só eu". O rascunho não tem
  essa trava. A auditoria é pedida no próprio portal, mas o TikTok aprova só apps para o público, não ferramentas
  pessoais. Por isso o **Rascunho** é o caminho recomendado.
- Uns 15 posts por dia por conta, somando todos os apps; 6 envios por minuto; 5 rascunhos pendentes a cada 24 h.
- Vídeo de 23 a 60 fps, até 10 min (a conta pode ter limite menor; o app avisa).
- O token de acesso dura 2 h e é renovado sozinho; a conexão vale até 6 meses sem uso.

### Problemas comuns

| Mensagem | O que fazer |
|---|---|
| Erro de `redirect_uri` na tela do TikTok | O endereço cadastrado não é igual ao do app. Copie de Configurações. |
| "App do TikTok sem auditoria só posta direto em conta privada" | Use o Rascunho ou deixe a conta privada antes de postar. |
| "Já há 5 rascunhos esperando no inbox" | Finalize ou descarte rascunhos no app do TikTok. |
| "A conta não autorizou este tipo de envio" | Reconecte e deixe todas as permissões ligadas. |

### Como funciona por dentro

- `backend/app/services/tiktok.py`: OAuth de desktop (PKCE com SHA-256 em **hex**, como o TikTok exige),
  renovação do token (o refresh token muda a cada renovação e o novo é gravado na hora), `creator_info`, envio
  `FILE_UPLOAD` (até 64 MB num bloco só; acima disso, blocos de 10 MB com o último levando o resto), repetição em
  erro 5xx e polling de `status/fetch`.
- Job `publish` com `platform: "tiktok"`: espera até 5 min pelo status final. Se o TikTok ainda estiver
  processando, o job termina e o botão ↻ (`POST /api/clips/{id}/publish/tiktok/refresh`) consulta de novo.
  O `upload_url` vale 1 h, então um envio interrompido recomeça do zero.
