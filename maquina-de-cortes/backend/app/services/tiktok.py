"""Publicação no TikTok (Content Posting API + Login Kit for Desktop) — só `httpx`.

- OAuth de app desktop: redirecionamento para o loopback (`http://127.0.0.1:<porta>/api/social/tiktok/callback`,
  cadastrado igualzinho no portal do TikTok) com PKCE obrigatório. Atenção: no TikTok o `code_challenge` é o
  SHA-256 do verifier em **hexadecimal** (não base64url como no Google).
- Escopos: `user.info.basic` (nome/foto da conta), `video.upload` (rascunho no inbox) e `video.publish`
  (postar direto). O usuário pode negar escopos opcionais: guardamos os concedidos.
- Tokens: access de 2 h; o refresh **gira** a cada renovação (o antigo deixa de valer na hora) → sempre grava o novo.
- Dois modos de envio:
  - `inbox` (rascunho): o vídeo chega nas notificações do app do TikTok e o criador finaliza lá (legenda, som,
    publicar). Funciona com app sem auditoria e conta pública.
  - `direct`: posta com legenda/privacidade/interações escolhidas no app. App sem auditoria → só `SELF_ONLY` e só
    se a conta estiver **privada** na hora (senão `unaudited_client_can_only_post_to_private_accounts`).
- Upload `FILE_UPLOAD`: `init` devolve `upload_url` (vale 1 h); PUT dos bytes em blocos (5–64 MB; o último absorve
  o resto, até 128 MB; até 64 MB vai inteiro) e depois polling de `status/fetch`.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import social_store

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
TOKEN_URL = f"{API}/oauth/token/"
REVOKE_URL = f"{API}/oauth/revoke/"
SCOPES = ("user.info.basic", "video.upload", "video.publish")

SINGLE_MAX = 64 * 1024 * 1024  # até isso vai num bloco só
CHUNK_SIZE = 10 * 1024 * 1024
MAX_RETRIES = 5
CAPTION_MAX = 2200
PRIVACY_LABELS = {"PUBLIC_TO_EVERYONE": "Todo mundo", "MUTUAL_FOLLOW_FRIENDS": "Amigos (seguidores mútuos)",
                  "FOLLOWER_OF_CREATOR": "Seguidores", "SELF_ONLY": "Só eu"}
FINAL_STATUSES = {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"}

RECONNECT = "Reconecte a conta em Configurações → Redes sociais."

_sleep = time.sleep  # trocado nos testes


class TikTokError(Exception):
    def __init__(self, message: str, detail: str = "", code: str = "") -> None:
        super().__init__(message)
        self.detail = detail
        self.code = code


class Canceled(Exception):
    pass


# ---------------------------------------------------------------------------
# OAuth
# ---------------------------------------------------------------------------
def credentials() -> tuple[str, str]:
    sec = social_store.platform("tiktok")
    return sec.get("client_key", ""), sec.get("client_secret", "")


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:64]
    return verifier, hashlib.sha256(verifier.encode()).hexdigest()


def auth_url(client_key: str, redirect_uri: str, state: str, challenge: str) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_key": client_key, "scope": ",".join(SCOPES), "response_type": "code",
        "redirect_uri": redirect_uri, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })


def _text(r: httpx.Response) -> str:
    return f"HTTP {r.status_code}: {r.text[:2000]}"


def _token_request(http: httpx.Client, data: dict) -> dict:
    r = http.post(TOKEN_URL, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 200 and body.get("access_token"):
        return body
    err = body.get("error", "") if isinstance(body.get("error"), str) else ""
    if err == "invalid_grant":
        raise TikTokError(f"O TikTok recusou a autorização (expirou ou foi revogada). {RECONNECT}", _text(r), err)
    if err == "invalid_client":
        raise TikTokError("Client key ou Client secret do TikTok inválidos. Confira em Configurações → Redes sociais.",
                          _text(r), err)
    raise TikTokError("Falha ao falar com o login do TikTok.", _text(r), err)


def exchange_code(http: httpx.Client, client_key: str, client_secret: str, code: str, verifier: str,
                  redirect_uri: str) -> dict:
    tok = _token_request(http, {"client_key": client_key, "client_secret": client_secret, "code": code,
                                "grant_type": "authorization_code", "redirect_uri": redirect_uri,
                                "code_verifier": verifier})
    if not tok.get("refresh_token"):
        raise TikTokError("O TikTok não devolveu o token de renovação. Conecte de novo.", str(list(tok)))
    if "video.upload" not in scopes_of(tok) and "video.publish" not in scopes_of(tok):
        raise TikTokError("A permissão de enviar vídeos não foi concedida. Conecte de novo e deixe todas as opções "
                          "ligadas na tela do TikTok.", f"scope: {tok.get('scope')}")
    return tok


def scopes_of(tok: dict) -> list[str]:
    return [s.strip() for s in str(tok.get("scope", "")).split(",") if s.strip()]


def user_info(http: httpx.Client, access_token: str) -> dict:
    r = http.get(f"{API}/user/info/", params={"fields": "open_id,display_name,avatar_url"},
                 headers={"Authorization": f"Bearer {access_token}"})
    data = _api_data(r)
    user = data.get("user") or {}
    return {"display_name": user.get("display_name", ""), "avatar_url": user.get("avatar_url", "")}


def _expires(tok: dict, key: str, default: float) -> float:
    return time.time() + float(tok.get(key) or default) - 60


def save_account(tok: dict, profile: dict) -> dict:
    def apply(sec: dict) -> None:
        sec["account"] = {"open_id": tok.get("open_id", ""), "refresh_token": tok["refresh_token"],
                          "access_token": tok["access_token"], "expires_at": _expires(tok, "expires_in", 7200),
                          "refresh_expires_at": _expires(tok, "refresh_expires_in", 180 * 86400),
                          "scopes": scopes_of(tok), **profile,
                          "connected_at": datetime.now(UTC).isoformat(), "expired": False}

    return social_store.modify("tiktok", apply)


def access_token(http: httpx.Client) -> str:
    sec = social_store.platform("tiktok")
    acc = sec.get("account") or {}
    if not acc.get("refresh_token"):
        raise TikTokError(f"Nenhuma conta do TikTok conectada. {RECONNECT}")
    if acc.get("access_token") and float(acc.get("expires_at", 0)) > time.time():
        return acc["access_token"]
    try:
        tok = _token_request(http, {"client_key": sec.get("client_key", ""), "client_secret": sec.get("client_secret", ""),
                                    "grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    except TikTokError as e:
        if e.code == "invalid_grant":
            social_store.modify("tiktok", lambda s: s.get("account", {}).update(expired=True))
        raise

    def apply(s: dict) -> None:
        a = s.setdefault("account", {})
        a.update(access_token=tok["access_token"], expires_at=_expires(tok, "expires_in", 7200), expired=False)
        if tok.get("refresh_token"):  # gira a cada renovação: o antigo já não vale
            a["refresh_token"] = tok["refresh_token"]
            a["refresh_expires_at"] = _expires(tok, "refresh_expires_in", 180 * 86400)
        if tok.get("scope"):
            a["scopes"] = scopes_of(tok)

    social_store.modify("tiktok", apply)
    return tok["access_token"]


def disconnect(http: httpx.Client | None = None) -> None:
    sec = social_store.platform("tiktok")
    token = (sec.get("account") or {}).get("access_token")
    if token:
        data = {"client_key": sec.get("client_key", ""), "client_secret": sec.get("client_secret", ""), "token": token}
        try:
            if http is None:
                with httpx.Client(timeout=15) as h:
                    h.post(REVOKE_URL, data=data)
            else:
                http.post(REVOKE_URL, data=data)
        except httpx.HTTPError:
            pass
    social_store.modify("tiktok", lambda s: s.pop("account", None))


# ---------------------------------------------------------------------------
# Erros da API
# ---------------------------------------------------------------------------
_CODES = {
    "access_token_invalid": f"O TikTok recusou o login. {RECONNECT}",
    "scope_not_authorized": f"A conta não autorizou este tipo de envio. {RECONNECT} Deixe todas as opções ligadas.",
    "rate_limit_exceeded": "Muitos pedidos ao TikTok em pouco tempo. Espere um minuto e tente de novo.",
    "spam_risk_too_many_posts": "A conta chegou ao limite diário de posts pela API do TikTok. Tente amanhã ou poste "
                                "pelo app.",
    "spam_risk_too_many_pending_share": "Já há 5 rascunhos esperando no inbox do TikTok (limite de 24 h). Finalize "
                                        "ou descarte alguns no app e tente de novo.",
    "spam_risk_user_banned_from_posting": "O TikTok bloqueou esta conta de postar pela API.",
    "reached_active_user_cap": "O app do TikTok atingiu o limite diário de usuários. Tente amanhã.",
    "unaudited_client_can_only_post_to_private_accounts":
        "App do TikTok sem auditoria só posta direto em conta privada. Use o modo Rascunho, ou deixe a conta "
        "privada no app do TikTok antes de postar.",
    "privacy_level_option_mismatch": "Essa visibilidade não está disponível para a conta. Escolha outra.",
    "invalid_param": "O TikTok recusou os dados do post.",
}

FAIL_REASONS = {
    "file_format_check_failed": "O TikTok não aceitou o formato do vídeo.",
    "duration_check_failed": "O vídeo é mais longo do que a conta pode postar.",
    "frame_rate_check_failed": "O TikTok não aceitou a taxa de quadros (precisa de 23 a 60 fps).",
    "picture_size_check_failed": "O TikTok não aceitou a resolução do vídeo.",
    "internal": "Erro interno do TikTok. Tente de novo.",
    "publish_cancelled": "O envio foi cancelado.",
    "auth_removed": f"A conta removeu o acesso do app. {RECONNECT}",
    "spam_risk_too_many_posts": _CODES["spam_risk_too_many_posts"],
    "spam_risk_user_banned_from_posting": _CODES["spam_risk_user_banned_from_posting"],
    "spam_risk_text": "O TikTok bloqueou o post por causa do texto da legenda.",
    "spam_risk": "O TikTok bloqueou o post como arriscado.",
}


def _api_data(r: httpx.Response) -> dict:
    """Resposta padrão da API v2: {"data": {...}, "error": {"code": "ok", ...}}."""
    try:
        body = r.json()
    except ValueError:
        body = {}
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    code = err.get("code", "")
    if r.status_code == 200 and code in ("", "ok"):
        return body.get("data") or {}
    msg = _CODES.get(code)
    if code == "invalid_param" and err.get("message"):
        msg = f"{msg} ({err['message']})"
    if not msg:
        msg = f"O TikTok recusou o pedido (HTTP {r.status_code}{', ' + code if code else ''})."
    raise TikTokError(msg, _text(r), code)


def _json_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"}


def creator_info(http: httpx.Client, token: str) -> dict:
    return _api_data(http.post(f"{API}/post/publish/creator_info/query/", headers=_json_headers(token)))


def fetch_status(http: httpx.Client, token: str, publish_id: str) -> dict:
    return _api_data(http.post(f"{API}/post/publish/status/fetch/", headers=_json_headers(token),
                               json={"publish_id": publish_id}))


# ---------------------------------------------------------------------------
# Envio
# ---------------------------------------------------------------------------
def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) pelas regras do TikTok: ≤ 64 MB inteiro; senão blocos de 10 MB, contagem
    arredondada para baixo (o último bloco leva o resto)."""
    if size <= SINGLE_MAX:
        return size, 1
    return CHUNK_SIZE, size // CHUNK_SIZE


def post_info(caption: str, privacy: str, allow_comment: bool, allow_duet: bool, allow_stitch: bool,
              brand_organic: bool = False, brand_content: bool = False, cover_ms: int | None = None) -> dict:
    info: dict = {"title": caption[:CAPTION_MAX], "privacy_level": privacy, "disable_comment": not allow_comment,
                  "disable_duet": not allow_duet, "disable_stitch": not allow_stitch,
                  "brand_organic_toggle": brand_organic, "brand_content_toggle": brand_content}
    if cover_ms is not None and cover_ms >= 0:
        info["video_cover_timestamp_ms"] = int(cover_ms)
    return info


def init_upload(http: httpx.Client, token: str, size: int, mode: str, info: dict | None = None) -> dict:
    chunk, count = chunk_plan(size)
    source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}
    if mode == "direct":
        url, body = f"{API}/post/publish/video/init/", {"post_info": info or {}, "source_info": source}
    else:
        url, body = f"{API}/post/publish/inbox/video/init/", {"source_info": source}
    data = _api_data(http.post(url, headers=_json_headers(token), json=body))
    if not data.get("publish_id") or not data.get("upload_url"):
        raise TikTokError("O TikTok não devolveu o endereço de envio.", str(data))
    return data


def _uploaded_from(r: httpx.Response) -> int | None:
    """416: `Content-Range: bytes 0-N/TOTAL` → N+1 bytes já recebidos."""
    cr = r.headers.get("Content-Range", "")
    try:
        return int(cr.split("/")[0].rsplit("-", 1)[1]) + 1
    except (IndexError, ValueError):
        return None


def send_file(http: httpx.Client, upload_url: str, path: Path,
              on_progress: Callable[[int, int], None] | None = None,
              is_canceled: Callable[[], bool] = lambda: False) -> None:
    size = path.stat().st_size
    chunk, count = chunk_plan(size)
    bounds = [(i * chunk, (i + 1) * chunk if i < count - 1 else size) for i in range(count)]
    i, failures = 0, 0
    with path.open("rb") as f:
        while i < count:
            if is_canceled():
                raise Canceled()
            start, end = bounds[i]
            if on_progress:
                on_progress(start, size)
            f.seek(start)
            data = f.read(end - start)
            try:
                r = http.put(upload_url, content=data, headers={
                    "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {start}-{end - 1}/{size}"})
            except httpx.TransportError as e:
                r, err = None, e
            else:
                err = None
            if r is not None and r.status_code in (200, 201, 206):
                i, failures = i + 1, 0
                continue
            if r is not None and r.status_code == 416:  # o servidor está em outro ponto: pula para lá
                got = _uploaded_from(r)
                if got is not None and (got >= size or got % chunk == 0):
                    i = count if got >= size else got // chunk
                    continue
                raise TikTokError("O envio para o TikTok saiu de sincronia. Tente de novo.", _text(r))
            if r is not None and r.status_code == 403:
                raise TikTokError("O endereço de envio do TikTok expirou (vale 1 hora). Tente de novo.", _text(r))
            if r is not None and r.status_code < 500:
                raise TikTokError(f"O TikTok recusou o arquivo (HTTP {r.status_code}).", _text(r))
            failures += 1
            if failures > MAX_RETRIES:
                raise TikTokError("A conexão com o TikTok caiu várias vezes seguidas. Confira a internet e tente de "
                                  "novo.", _text(r) if r is not None else repr(err))
            _sleep(2 ** (failures - 1))
    if on_progress:
        on_progress(size, size)


def wait_status(http: httpx.Client, token: Callable[[], str], publish_id: str, mode: str,
                is_canceled: Callable[[], bool] = lambda: False, timeout_s: float = 300,
                interval_s: float = 5, on_status: Callable[[str], None] | None = None) -> dict:
    """Pergunta o status até um estado final do modo (inbox → SEND_TO_USER_INBOX; direto → PUBLISH_COMPLETE) ou
    até o tempo acabar (devolve o último status: o TikTok às vezes leva minutos para processar)."""
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while True:
        if is_canceled():
            raise Canceled()
        try:
            last = fetch_status(http, token(), publish_id)
        except TikTokError as e:
            if e.code != "rate_limit_exceeded":
                raise
        st = last.get("status", "")
        if on_status and st:
            on_status(st)
        if st == "FAILED":
            reason = last.get("fail_reason", "")
            raise TikTokError(FAIL_REASONS.get(reason, f"O TikTok recusou o vídeo ({reason or 'sem motivo'})."),
                              str(last), reason)
        if st in FINAL_STATUSES:
            return last
        if time.monotonic() >= deadline:
            return last
        _sleep(interval_s)


def post_url(username: str, post_ids) -> str:
    if username and post_ids:
        return f"https://www.tiktok.com/@{username}/video/{post_ids[0]}"
    if username:
        return f"https://www.tiktok.com/@{username}"
    return ""


def cancel_publish(http: httpx.Client, token: str, publish_id: str) -> None:
    """Melhor esforço: avisa o TikTok que o envio foi abandonado (não libera a cota de rascunhos)."""
    try:
        http.post(f"{API}/post/publish/cancel/", headers=_json_headers(token), json={"publish_id": publish_id})
    except httpx.HTTPError:
        pass
