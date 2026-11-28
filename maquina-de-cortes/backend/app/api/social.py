"""Redes sociais: credenciais do app, conexão da conta (OAuth) e publicação direta dos cortes.

YouTube e TikTok seguem o mesmo fluxo de OAuth:
1. POST /social/<rede>/connect → URL de autorização (com `state` + PKCE guardados em memória por 10 min).
2. O navegador abre a URL; depois de autorizar, a rede redireciona para GET /social/<rede>/callback
   (sempre em http://127.0.0.1:<porta da API>, mesmo no modo dev com o Vite).
3. O callback troca o código pelos tokens, lê o perfil, grava em data/social.json e volta para a tela de
   Configurações do app (`return_to`).
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..config import get_settings
from ..db import get_session
from ..models import Clip, Job, now
from ..queue import active_job_for, enqueue
from ..services import social_store, tiktok, youtube

router = APIRouter(tags=["social"])

MASK = "••••"
STATE_TTL_S = 600
_pending: dict[str, dict] = {}  # state → {platform, verifier, redirect_uri, return_to, at}


def redirect_uri(platform: str = "youtube") -> str:
    return f"http://127.0.0.1:{get_settings().port}/api/social/{platform}/callback"


def _safe_return_to(url: str) -> str:
    """Só volta para o próprio app (localhost/127.0.0.1): evita redirecionamento aberto."""
    u = urlparse(url or "")
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1") and not u.path.strip("/"):
        return f"{u.scheme}://{u.netloc}"
    return f"http://127.0.0.1:{get_settings().port}"


def _mask(secret: str) -> str:
    return f"{MASK}{secret[-4:]}" if secret else ""


def youtube_status() -> dict:
    sec = social_store.platform("youtube")
    acc = sec.get("account") or {}
    secret = sec.get("client_secret", "")
    return {
        "configured": bool(sec.get("client_id") and secret),
        "client_id": sec.get("client_id", ""),
        "client_secret": _mask(secret),
        "connected": bool(acc.get("refresh_token")),
        "expired": bool(acc.get("expired")),
        "channel_id": acc.get("channel_id", ""),
        "channel_title": acc.get("channel_title", ""),
        "thumbnail": acc.get("thumbnail", ""),
        "connected_at": acc.get("connected_at"),
        "redirect_uri": redirect_uri("youtube"),
    }


def tiktok_status() -> dict:
    sec = social_store.platform("tiktok")
    acc = sec.get("account") or {}
    secret = sec.get("client_secret", "")
    expired = bool(acc.get("expired")) or (bool(acc) and float(acc.get("refresh_expires_at", 1e18)) < time.time())
    return {
        "configured": bool(sec.get("client_key") and secret),
        "client_key": sec.get("client_key", ""),
        "client_secret": _mask(secret),
        "connected": bool(acc.get("refresh_token")),
        "expired": expired,
        "display_name": acc.get("display_name", ""),
        "username": acc.get("username", ""),
        "avatar_url": acc.get("avatar_url", ""),
        "scopes": acc.get("scopes", []),
        "connected_at": acc.get("connected_at"),
        "redirect_uri": redirect_uri("tiktok"),
    }


@router.get("/social/accounts")
def accounts() -> dict:
    return {"youtube": youtube_status(), "tiktok": tiktok_status()}


# --- Credenciais do app -------------------------------------------------------------------
class YouTubeCredentials(BaseModel):
    client_id: str = ""
    client_secret: str = ""  # mascarado ("••••abcd") = manter o salvo
    client_json: str = ""  # alternativa: o JSON baixado do Google Cloud


@router.put("/social/youtube/credentials")
def put_youtube_credentials(body: YouTubeCredentials) -> dict:
    if body.client_json.strip():
        try:
            cid, secret = youtube.parse_client_json(body.client_json)
        except youtube.YouTubeError as e:
            raise HTTPException(422, str(e)) from e
    else:
        cid = body.client_id.strip()
        secret = body.client_secret.strip()
        if secret.startswith(MASK):
            secret = social_store.platform("youtube").get("client_secret", "")
    if not cid or not secret:
        raise HTTPException(422, "Preencha o Client ID e o Client secret (ou cole o JSON baixado do Google Cloud).")
    if not cid.endswith(".apps.googleusercontent.com"):
        raise HTTPException(422, "O Client ID do Google termina em .apps.googleusercontent.com — confira se copiou "
                                 "o campo certo.")

    def apply(sec: dict) -> None:
        if sec.get("client_id") and sec["client_id"] != cid:
            sec.pop("account", None)  # outro app do Google: a conta conectada não vale mais
        sec["client_id"], sec["client_secret"] = cid, secret

    social_store.modify("youtube", apply)
    return youtube_status()


class TikTokCredentials(BaseModel):
    client_key: str = ""
    client_secret: str = ""  # mascarado = manter o salvo


@router.put("/social/tiktok/credentials")
def put_tiktok_credentials(body: TikTokCredentials) -> dict:
    key = body.client_key.strip()
    secret = body.client_secret.strip()
    if secret.startswith(MASK):
        secret = social_store.platform("tiktok").get("client_secret", "")
    if not key or not secret:
        raise HTTPException(422, "Preencha o Client key e o Client secret do app do TikTok.")
    if " " in key or len(key) < 8:
        raise HTTPException(422, "Client key inválido — copie do portal TikTok for Developers (página do app).")

    def apply(sec: dict) -> None:
        if sec.get("client_key") and sec["client_key"] != key:
            sec.pop("account", None)
        sec["client_key"], sec["client_secret"] = key, secret

    social_store.modify("tiktok", apply)
    return tiktok_status()


# --- OAuth ------------------------------------------------------------------------------------
class ConnectRequest(BaseModel):
    return_to: str = ""  # origem do app no navegador (ex.: http://localhost:5173 no modo dev)


def _new_state(platform: str, verifier: str, return_to: str) -> str:
    t = time.time()
    for k in [k for k, v in _pending.items() if t - v["at"] > STATE_TTL_S]:
        del _pending[k]
    state = secrets.token_urlsafe(24)
    _pending[state] = {"platform": platform, "verifier": verifier, "redirect_uri": redirect_uri(platform),
                       "return_to": _safe_return_to(return_to), "at": t}
    return state


def _take_state(platform: str, state: str) -> dict | None:
    pend = _pending.pop(state, None)
    if pend is None or pend["platform"] != platform or time.time() - pend["at"] > STATE_TTL_S:
        return None
    return pend


def _back(return_to: str, **params: str) -> RedirectResponse:
    return RedirectResponse(f"{return_to}/configuracoes?{urlencode(params)}", status_code=303)


@router.post("/social/youtube/connect")
def youtube_connect(body: ConnectRequest) -> dict:
    cid, secret = youtube.credentials()
    if not (cid and secret):
        raise HTTPException(409, "Salve o Client ID e o Client secret do Google antes de conectar.")
    verifier, challenge = youtube.pkce_pair()
    state = _new_state("youtube", verifier, body.return_to)
    return {"url": youtube.auth_url(cid, redirect_uri("youtube"), state, challenge)}


def _finish_youtube(code: str, pend: dict) -> dict:
    cid, secret = youtube.credentials()
    with httpx.Client(timeout=30) as http:
        tok = youtube.exchange_code(http, cid, secret, code, pend["verifier"], pend["redirect_uri"])
        channel = youtube.channel_info(http, tok["access_token"])
    return youtube.save_account(tok, channel)


@router.get("/social/youtube/callback", include_in_schema=False)
async def youtube_callback(state: str = "", code: str = "", error: str = "") -> RedirectResponse:
    pend = _take_state("youtube", state)
    if pend is None:
        return _back(_safe_return_to(""), social="youtube", status="error",
                     message="Pedido de conexão expirado ou desconhecido. Clique em Conectar de novo.")
    if error or not code:
        msg = "Conexão cancelada na tela do Google." if error == "access_denied" else f"O Google recusou: {error}"
        return _back(pend["return_to"], social="youtube", status="error", message=msg)
    try:
        sec = await run_in_threadpool(_finish_youtube, code, pend)
    except youtube.YouTubeError as e:
        return _back(pend["return_to"], social="youtube", status="error", message=str(e))
    except httpx.HTTPError:
        return _back(pend["return_to"], social="youtube", status="error",
                     message="Sem resposta do Google. Confira a internet e tente de novo.")
    return _back(pend["return_to"], social="youtube", status="ok",
                 channel=sec.get("account", {}).get("channel_title", ""))


@router.delete("/social/youtube")
async def youtube_disconnect() -> dict:
    await run_in_threadpool(youtube.disconnect)
    return youtube_status()


@router.post("/social/tiktok/connect")
def tiktok_connect(body: ConnectRequest) -> dict:
    key, secret = tiktok.credentials()
    if not (key and secret):
        raise HTTPException(409, "Salve o Client key e o Client secret do TikTok antes de conectar.")
    verifier, challenge = tiktok.pkce_pair()
    state = _new_state("tiktok", verifier, body.return_to)
    return {"url": tiktok.auth_url(key, redirect_uri("tiktok"), state, challenge)}


def _finish_tiktok(code: str, pend: dict) -> dict:
    key, secret = tiktok.credentials()
    with httpx.Client(timeout=30) as http:
        tok = tiktok.exchange_code(http, key, secret, code, pend["verifier"], pend["redirect_uri"])
        try:
            profile = tiktok.user_info(http, tok["access_token"])
        except tiktok.TikTokError:
            profile = {}  # user.info.basic negado: segue sem nome/foto
        if "video.publish" in tiktok.scopes_of(tok):
            try:
                info = tiktok.creator_info(http, tok["access_token"])
                profile["username"] = info.get("creator_username", "")
                profile["display_name"] = profile.get("display_name") or info.get("creator_nickname", "")
                profile["avatar_url"] = profile.get("avatar_url") or info.get("creator_avatar_url", "")
            except tiktok.TikTokError:
                pass
    return tiktok.save_account(tok, profile)


@router.get("/social/tiktok/callback", include_in_schema=False)
async def tiktok_callback(state: str = "", code: str = "", error: str = "",
                          error_description: str = "") -> RedirectResponse:
    pend = _take_state("tiktok", state)
    if pend is None:
        return _back(_safe_return_to(""), social="tiktok", status="error",
                     message="Pedido de conexão expirado ou desconhecido. Clique em Conectar de novo.")
    if error or not code:
        msg = ("Conexão cancelada na tela do TikTok." if error == "access_denied"
               else f"O TikTok recusou: {error_description or error}")
        return _back(pend["return_to"], social="tiktok", status="error", message=msg)
    try:
        sec = await run_in_threadpool(_finish_tiktok, code, pend)
    except tiktok.TikTokError as e:
        return _back(pend["return_to"], social="tiktok", status="error", message=str(e))
    except httpx.HTTPError:
        return _back(pend["return_to"], social="tiktok", status="error",
                     message="Sem resposta do TikTok. Confira a internet e tente de novo.")
    acc = sec.get("account", {})
    return _back(pend["return_to"], social="tiktok", status="ok",
                 channel=acc.get("display_name") or acc.get("username") or "TikTok")


@router.delete("/social/tiktok")
async def tiktok_disconnect() -> dict:
    await run_in_threadpool(tiktok.disconnect)
    return tiktok_status()


def _creator_info() -> dict:
    with httpx.Client(timeout=20) as http:
        info = tiktok.creator_info(http, tiktok.access_token(http))
    if info.get("creator_username"):
        social_store.modify("tiktok", lambda s: s.get("account", {}).update(username=info["creator_username"]))
    return info


@router.get("/social/tiktok/creator-info")
async def tiktok_creator_info() -> dict:
    """Opções atuais da conta para postar direto (o TikTok exige consultar ao abrir a tela de postar)."""
    st = tiktok_status()
    if not st["connected"]:
        raise HTTPException(409, "Conecte uma conta do TikTok em Configurações → Redes sociais")
    if "video.publish" not in st["scopes"]:
        raise HTTPException(409, "A conta não autorizou postar direto (só rascunho). Reconecte e deixe todas as "
                                 "opções ligadas, ou use o modo Rascunho.")
    try:
        info = await run_in_threadpool(_creator_info)
    except tiktok.TikTokError as e:
        raise HTTPException(409, str(e)) from e
    except httpx.HTTPError as e:
        raise HTTPException(502, "Sem resposta do TikTok. Confira a internet e tente de novo.") from e
    return {**info, "privacy_labels": tiktok.PRIVACY_LABELS}


# --- Publicar um corte ------------------------------------------------------------------
class PublishRequest(BaseModel):
    platform: Literal["youtube", "tiktok"] = "youtube"
    force: bool = False  # publicar de novo um MP4 que já foi publicado
    # YouTube
    privacy: str = "private"
    # TikTok
    mode: Literal["inbox", "direct"] = "inbox"
    privacy_level: str = ""  # direct: sem padrão (exigência do TikTok)
    caption: str = ""
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    brand_organic: bool = False  # "Sua marca" (conteúdo promocional)
    brand_content: bool = False  # "Conteúdo de marca" (parceria paga)


def publish_info(c: Clip) -> dict:
    try:
        d = json.loads(c.publish_json or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _validate_tiktok(body: PublishRequest) -> dict:
    st = tiktok_status()
    if not st["connected"]:
        raise HTTPException(409, "Conecte uma conta do TikTok em Configurações → Redes sociais")
    if st["expired"]:
        raise HTTPException(409, "A conexão com o TikTok expirou. Reconecte em Configurações → Redes sociais")
    if body.mode == "inbox":
        if "video.upload" not in st["scopes"]:
            raise HTTPException(409, "A conta não autorizou enviar rascunhos. Reconecte e deixe todas as opções ligadas")
        return {"platform": "tiktok", "mode": "inbox"}
    if "video.publish" not in st["scopes"]:
        raise HTTPException(409, "A conta não autorizou postar direto. Reconecte ou use o modo Rascunho")
    if body.privacy_level not in tiktok.PRIVACY_LABELS:
        raise HTTPException(422, "Escolha quem pode ver o post")
    if body.brand_content and body.privacy_level == "SELF_ONLY":
        raise HTTPException(422, "Conteúdo de marca não pode ser privado (\"Só eu\")")
    if len(body.caption) > tiktok.CAPTION_MAX:
        raise HTTPException(422, f"A legenda passa de {tiktok.CAPTION_MAX} caracteres")
    return {"platform": "tiktok", "mode": "direct", "privacy_level": body.privacy_level, "caption": body.caption,
            "allow_comment": body.allow_comment, "allow_duet": body.allow_duet, "allow_stitch": body.allow_stitch,
            "brand_organic": body.brand_organic, "brand_content": body.brand_content}


@router.post("/clips/{cid}/publish", response_model=Job)
def publish_clip(cid: int, body: PublishRequest, session: Session = Depends(get_session)) -> Job:
    c = session.get(Clip, cid)
    if c is None:
        raise HTTPException(404, "Corte não encontrado")
    if c.status != "rendered" or not c.output_path or not Path(c.output_path).is_file():
        raise HTTPException(409, "Renderize o corte antes de publicar")
    if body.platform == "youtube":
        if body.privacy not in youtube.PRIVACY:
            raise HTTPException(422, "Visibilidade inválida")
        st = youtube_status()
        if not st["connected"]:
            raise HTTPException(409, "Conecte um canal do YouTube em Configurações → Redes sociais")
        if st["expired"]:
            raise HTTPException(409, "A conexão com o YouTube expirou. Reconecte em Configurações → Redes sociais")
        params = {"platform": "youtube", "privacy": body.privacy}
    else:
        params = _validate_tiktok(body)
    active = active_job_for(session, "publish", cid)
    if active is not None and json.loads(active.params_json or "{}").get("platform", "youtube") == body.platform:
        return active
    label = "YouTube" if body.platform == "youtube" else "TikTok"
    prev = publish_info(c).get(body.platform) or {}
    rendered = c.rendered_at.isoformat() if c.rendered_at else None
    if (prev.get("video_id") or prev.get("publish_id")) and prev.get("rendered_at") == rendered and not body.force:
        raise HTTPException(409, f"Este MP4 já foi enviado ao {label}")
    return enqueue(session, "publish", cid, message=f"Na fila para enviar ao {label}", params=params)


def _refresh_tiktok(publish_id: str) -> dict:
    with httpx.Client(timeout=20) as http:
        return tiktok.fetch_status(http, tiktok.access_token(http), publish_id)


@router.post("/clips/{cid}/publish/tiktok/refresh", response_model=Clip)
async def refresh_tiktok_status(cid: int, session: Session = Depends(get_session)) -> Clip:
    """Atualiza o status do envio ao TikTok (o processamento pode levar minutos depois que o job termina)."""
    c = session.get(Clip, cid)
    if c is None:
        raise HTTPException(404, "Corte não encontrado")
    pub = publish_info(c)
    info = pub.get("tiktok") or {}
    if not info.get("publish_id"):
        raise HTTPException(409, "Este corte ainda não foi enviado ao TikTok")
    try:
        st = await run_in_threadpool(_refresh_tiktok, info["publish_id"])
    except tiktok.TikTokError as e:
        raise HTTPException(409, str(e)) from e
    except httpx.HTTPError as e:
        raise HTTPException(502, "Sem resposta do TikTok. Tente de novo.") from e
    info["status"] = st.get("status", info.get("status", ""))
    if st.get("fail_reason"):
        info["fail_reason"] = st["fail_reason"]
        info["error"] = tiktok.FAIL_REASONS.get(st["fail_reason"], st["fail_reason"])
    ids = st.get("publicaly_available_post_id") or []
    if ids:
        info["post_id"] = str(ids[0])
        username = (social_store.platform("tiktok").get("account") or {}).get("username", "")
        info["url"] = tiktok.post_url(username, ids) or info.get("url", "")
    info["checked_at"] = now().isoformat()
    pub["tiktok"] = info
    c.publish_json = json.dumps(pub, ensure_ascii=False)
    c.updated_at = now()
    session.add(c)
    session.commit()
    session.refresh(c)
    return c
