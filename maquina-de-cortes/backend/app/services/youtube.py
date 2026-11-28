"""Publicação direta no YouTube (Data API v3) — só `httpx`, sem SDK do Google.

- OAuth 2.0 de "app para computador" (Desktop app) com PKCE e redirecionamento para o loopback
  (`http://127.0.0.1:<porta>/api/social/youtube/callback`): o Google aceita qualquer porta local nesse tipo de cliente.
- Escopos: `youtube.upload` (enviar) e `youtube.readonly` (mostrar qual canal está conectado).
- Upload resumável em blocos de 8 MB: progresso real, cancelamento entre blocos, nova tentativa com espera em
  erro temporário e retomada da mesma sessão depois de reiniciar o app (a URL da sessão vale ~1 semana).

Limites do Google que o código não contorna (ver docs/YOUTUBE.md):
- Cota padrão de 10.000 unidades/dia por projeto; cada envio custa ~1.600 → uns 6 envios por dia.
- Projeto não auditado: o YouTube trava como **privado** todo vídeo enviado pela API, mesmo pedindo público.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import social_store
from .postpack import platform_text

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API_URL = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = ("https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly")

CHUNK_SIZE = 8 * 1024 * 1024  # múltiplo de 256 KiB (exigência do upload resumável)
MAX_RETRIES = 5
RETRY_STATUS = {500, 502, 503, 504}
PRIVACY = ("private", "unlisted", "public")
SHORTS_MAX_S = 180  # acima disso o YouTube trata como vídeo comum
CATEGORY_PEOPLE_BLOGS = "22"
TITLE_MAX = 100
DESC_MAX = 5000
TAGS_MAX_CHARS = 450  # o limite é 500 contando aspas/vírgulas

RECONNECT = "Reconecte o canal em Configurações → Redes sociais."

_sleep = time.sleep  # trocado nos testes


class YouTubeError(Exception):
    """Mensagem já em PT-BR para o usuário; `detail` traz a resposta da API."""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class Canceled(Exception):
    pass


# ---------------------------------------------------------------------------
# Credenciais do app (Google Cloud) e OAuth
# ---------------------------------------------------------------------------
def parse_client_json(raw: str) -> tuple[str, str]:
    """JSON baixado do Google Cloud ({"installed": {...}} ou {"web": {...}}) → (client_id, client_secret)."""
    import json

    try:
        data = json.loads(raw)
    except ValueError as e:
        raise YouTubeError("O arquivo colado não é um JSON válido.") from e
    sec = data.get("installed") or data.get("web") if isinstance(data, dict) else None
    if not isinstance(sec, dict) or not sec.get("client_id") or not sec.get("client_secret"):
        raise YouTubeError("JSON sem client_id/client_secret. Baixe o JSON do cliente OAuth (tipo \"App para computador\").")
    return str(sec["client_id"]).strip(), str(sec["client_secret"]).strip()


def credentials() -> tuple[str, str]:
    sec = social_store.platform("youtube")
    return sec.get("client_id", ""), sec.get("client_secret", "")


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def auth_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",  # devolve refresh_token
        "prompt": "consent",  # garante o refresh_token mesmo em reconexão
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def _error_text(r: httpx.Response) -> str:
    return f"HTTP {r.status_code}: {r.text[:2000]}"


def _token_request(http: httpx.Client, data: dict) -> dict:
    r = http.post(TOKEN_URL, data=data)
    if r.status_code != 200:
        try:
            err = r.json().get("error", "")
        except ValueError:
            err = ""
        if err == "invalid_grant":
            raise YouTubeError(f"O Google recusou a autorização (expirou ou foi revogada). {RECONNECT}", _error_text(r))
        if err == "invalid_client":
            raise YouTubeError("Client ID ou Client secret inválidos. Confira as credenciais em Configurações → Redes "
                               "sociais.", _error_text(r))
        raise YouTubeError("Falha ao falar com o login do Google.", _error_text(r))
    return r.json()


def exchange_code(http: httpx.Client, client_id: str, client_secret: str, code: str, verifier: str,
                  redirect_uri: str) -> dict:
    tok = _token_request(http, {"client_id": client_id, "client_secret": client_secret, "code": code,
                                "code_verifier": verifier, "grant_type": "authorization_code",
                                "redirect_uri": redirect_uri})
    if not tok.get("refresh_token"):
        raise YouTubeError("O Google não devolveu o token de acesso permanente. Remova o acesso do app em "
                           "myaccount.google.com/permissions e conecte de novo.", str(tok.keys()))
    granted = set(str(tok.get("scope", "")).split())
    if SCOPES[0] not in granted:
        raise YouTubeError("A permissão de enviar vídeos não foi concedida. Conecte de novo e marque todas as caixas "
                           "na tela do Google.", f"scopes: {sorted(granted)}")
    return tok


def _expires_at(tok: dict) -> float:
    return time.time() + float(tok.get("expires_in", 3600)) - 60  # margem de 1 min


def channel_info(http: httpx.Client, access_token: str) -> dict:
    r = http.get(f"{API_URL}/channels", params={"part": "snippet", "mine": "true"},
                 headers={"Authorization": f"Bearer {access_token}"})
    if r.status_code != 200:
        raise api_error(r)
    items = r.json().get("items") or []
    if not items:
        raise YouTubeError("Essa conta Google não tem canal no YouTube. Crie o canal em youtube.com e conecte de novo.")
    sn = items[0].get("snippet", {})
    thumbs = sn.get("thumbnails", {})
    thumb = (thumbs.get("default") or thumbs.get("medium") or {}).get("url", "")
    return {"channel_id": items[0].get("id", ""), "channel_title": sn.get("title", ""), "thumbnail": thumb}


def save_account(tok: dict, channel: dict) -> dict:
    def apply(sec: dict) -> None:
        sec["account"] = {"refresh_token": tok["refresh_token"], "access_token": tok.get("access_token", ""),
                          "expires_at": _expires_at(tok), **channel,
                          "connected_at": datetime.now(UTC).isoformat(), "expired": False}

    return social_store.modify("youtube", apply)


def access_token(http: httpx.Client) -> str:
    """Access token válido da conta conectada (renova com o refresh token quando falta < 1 min)."""
    sec = social_store.platform("youtube")
    acc = sec.get("account") or {}
    if not acc.get("refresh_token"):
        raise YouTubeError(f"Nenhum canal do YouTube conectado. {RECONNECT}")
    if acc.get("access_token") and float(acc.get("expires_at", 0)) > time.time():
        return acc["access_token"]
    try:
        tok = _token_request(http, {"client_id": sec.get("client_id", ""), "client_secret": sec.get("client_secret", ""),
                                    "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"})
    except YouTubeError as e:
        if "invalid_grant" in e.detail:
            social_store.modify("youtube", lambda s: s.get("account", {}).update(expired=True))
        raise

    def apply(s: dict) -> None:
        a = s.setdefault("account", {})
        a.update(access_token=tok["access_token"], expires_at=_expires_at(tok), expired=False)
        if tok.get("refresh_token"):  # o Google às vezes gira o refresh token
            a["refresh_token"] = tok["refresh_token"]

    social_store.modify("youtube", apply)
    return tok["access_token"]


def disconnect(http: httpx.Client | None = None) -> None:
    """Revoga no Google (melhor esforço) e apaga a conta local. As credenciais do app continuam salvas."""
    acc = social_store.platform("youtube").get("account") or {}
    token = acc.get("refresh_token")
    if token:
        try:
            if http is None:
                with httpx.Client(timeout=15) as h:
                    h.post(REVOKE_URL, data={"token": token})
            else:
                http.post(REVOKE_URL, data={"token": token})
        except httpx.HTTPError:
            pass
    social_store.modify("youtube", lambda s: s.pop("account", None))


# ---------------------------------------------------------------------------
# Metadados do vídeo
# ---------------------------------------------------------------------------
def _no_angles(s: str) -> str:
    return s.replace("<", "").replace(">", "")  # o YouTube recusa < e > em título/descrição


def video_metadata(post: dict, clip_title: str, privacy: str, language: str = "") -> dict:
    """Pacote para postar (aba Shorts) → corpo do `videos.insert`."""
    if privacy not in PRIVACY:
        raise YouTubeError(f"Visibilidade inválida: {privacy}")
    sh = post.get("shorts") or {}
    title = _no_angles((sh.get("title") or clip_title or "Corte").strip())[:TITLE_MAX].strip() or "Corte"
    desc = _no_angles(platform_text(post, "shorts") if sh else "#Shorts")[:DESC_MAX]
    tags, total = [], 0
    for t in sh.get("hashtags", []):
        if total + len(t) + 1 > TAGS_MAX_CHARS:
            break
        tags.append(t)
        total += len(t) + 1
    snippet: dict = {"title": title, "description": desc, "categoryId": CATEGORY_PEOPLE_BLOGS}
    if tags:
        snippet["tags"] = tags
    lang = (language or "").split("-")[0]
    if lang and lang != "auto":
        snippet["defaultLanguage"] = snippet["defaultAudioLanguage"] = lang
    return {"snippet": snippet, "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}


def video_url(video_id: str, duration_s: float) -> str:
    if duration_s <= SHORTS_MAX_S:
        return f"https://youtube.com/shorts/{video_id}"
    return f"https://www.youtube.com/watch?v={video_id}"


# ---------------------------------------------------------------------------
# Erros da API
# ---------------------------------------------------------------------------
_REASONS = {
    "quotaExceeded": "A cota diária da API do YouTube acabou (dá uns 6 envios por dia). Ela zera à meia-noite do "
                     "horário do Pacífico (4h ou 5h em Brasília). Tente de novo depois disso.",
    "uploadLimitExceeded": "O YouTube limitou os envios deste canal por hoje. Tente de novo amanhã.",
    "rateLimitExceeded": "Muitos pedidos ao YouTube em pouco tempo. Espere alguns minutos e tente de novo.",
    "userRateLimitExceeded": "Muitos pedidos ao YouTube em pouco tempo. Espere alguns minutos e tente de novo.",
    "youtubeSignupRequired": "Essa conta Google não tem canal no YouTube. Crie o canal e conecte de novo.",
    "accessNotConfigured": "A YouTube Data API v3 não está ativada no projeto do Google Cloud. Ative em "
                           "console.cloud.google.com → APIs e serviços → Biblioteca.",
    "SERVICE_DISABLED": "A YouTube Data API v3 não está ativada no projeto do Google Cloud. Ative em "
                        "console.cloud.google.com → APIs e serviços → Biblioteca.",
    "insufficientPermissions": f"O app não tem permissão para enviar vídeos. {RECONNECT}",
    "ACCESS_TOKEN_SCOPE_INSUFFICIENT": f"O app não tem permissão para enviar vídeos. {RECONNECT}",
    "invalidTitle": "O YouTube recusou o título. Edite o título na aba Shorts e tente de novo.",
    "invalidDescription": "O YouTube recusou a descrição. Edite a descrição na aba Shorts e tente de novo.",
    "invalidTags": "O YouTube recusou as hashtags. Edite as hashtags na aba Shorts e tente de novo.",
    "invalidFilename": "O YouTube recusou o nome do arquivo.",
    "mediaBodyRequired": "O arquivo de vídeo não chegou ao YouTube. Tente de novo.",
}


def api_error(r: httpx.Response) -> YouTubeError:
    reasons: list[str] = []
    try:
        err = r.json().get("error", {})
        if isinstance(err, dict):
            reasons = [e.get("reason", "") for e in err.get("errors", []) if isinstance(e, dict)]
            reasons += [d.get("reason", "") for d in err.get("details", []) if isinstance(d, dict)]
            if err.get("status"):
                reasons.append(err["status"])
    except ValueError:
        pass
    for reason in reasons:
        if reason in _REASONS:
            return YouTubeError(_REASONS[reason], _error_text(r))
    if r.status_code == 401:
        return YouTubeError(f"O YouTube recusou o login. {RECONNECT}", _error_text(r))
    return YouTubeError(f"O YouTube recusou o envio (HTTP {r.status_code}).", _error_text(r))


# ---------------------------------------------------------------------------
# Upload resumável
# ---------------------------------------------------------------------------
def _next_offset(r: httpx.Response) -> int:
    """Resposta 308: `Range: bytes=0-N` → o próximo byte a enviar é N+1 (sem Range = nada recebido)."""
    rng = r.headers.get("Range", "")
    if "-" not in rng:
        return 0
    return int(rng.rsplit("-", 1)[1]) + 1


def _query_status(http: httpx.Client, url: str, token: str, size: int) -> httpx.Response:
    return http.put(url, headers={"Authorization": f"Bearer {token}", "Content-Range": f"bytes */{size}",
                                  "Content-Length": "0"})


def _start_session(http: httpx.Client, token: str, size: int, metadata: dict) -> str:
    r = http.post(UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                  headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                           "X-Upload-Content-Length": str(size)},
                  json=metadata)
    if r.status_code != 200 or not r.headers.get("Location"):
        raise api_error(r)
    return r.headers["Location"]


def upload(http: httpx.Client, token: Callable[[], str], path: Path, metadata: dict,
           on_progress: Callable[[int, int], None] | None = None,
           is_canceled: Callable[[], bool] = lambda: False,
           resume_url: str | None = None, on_session: Callable[[str], None] | None = None) -> dict:
    """Envia o MP4 e devolve o recurso `video` criado. `token()` é chamado a cada pedido (renova sozinho)."""
    size = path.stat().st_size
    if size == 0:
        raise YouTubeError("O arquivo do corte está vazio. Renderize de novo.")
    url, offset = None, 0
    if resume_url:
        try:
            r = _query_status(http, resume_url, token(), size)
        except httpx.TransportError:
            r = None
        if r is not None and r.status_code in (200, 201):
            return r.json()
        if r is not None and r.status_code == 308:
            url, offset = resume_url, _next_offset(r)
        # 404/410/4xx: sessão expirou → começa outra
    if url is None:
        url = _start_session(http, token(), size, metadata)
        if on_session:
            on_session(url)

    failures = 0
    with path.open("rb") as f:
        while True:
            if is_canceled():
                raise Canceled()
            if on_progress:
                on_progress(offset, size)
            f.seek(offset)
            chunk = f.read(CHUNK_SIZE)
            end = offset + len(chunk) - 1
            try:
                r = http.put(url, content=chunk, headers={"Authorization": f"Bearer {token()}",
                                                         "Content-Range": f"bytes {offset}-{end}/{size}"})
            except httpx.TransportError as e:
                r, err = None, e
            else:
                err = None
            if r is not None and r.status_code in (200, 201):
                if on_progress:
                    on_progress(size, size)
                return r.json()
            if r is not None and r.status_code == 308:
                offset, failures = _next_offset(r), 0
                continue
            if r is not None and r.status_code not in RETRY_STATUS:
                raise api_error(r)
            # erro temporário: espera (1, 2, 4, 8, 16 s) e pergunta ao servidor quanto já chegou
            failures += 1
            if failures > MAX_RETRIES:
                if r is not None:
                    raise api_error(r)
                raise YouTubeError("A conexão com o YouTube caiu várias vezes seguidas. Confira a internet e tente "
                                   "de novo (o envio continua de onde parou).", repr(err))
            _sleep(2 ** (failures - 1))
            try:
                q = _query_status(http, url, token(), size)
            except httpx.TransportError:
                continue
            if q.status_code in (200, 201):
                return q.json()
            if q.status_code == 308:
                offset = _next_offset(q)
            elif q.status_code not in RETRY_STATUS:
                raise api_error(q)
