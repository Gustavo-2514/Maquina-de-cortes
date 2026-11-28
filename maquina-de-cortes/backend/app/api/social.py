"""Redes sociais: credenciais do app, conexão da conta (OAuth) e publicação direta dos cortes.

Por enquanto só o YouTube. O fluxo do OAuth:
1. POST /social/youtube/connect → URL do Google (com `state` + PKCE guardados em memória por 10 min).
2. O navegador abre a URL; depois de autorizar, o Google redireciona para GET /social/youtube/callback
   (sempre em http://127.0.0.1:<porta da API>, mesmo no modo dev com o Vite).
3. O callback troca o código pelos tokens, lê o nome do canal, grava em data/social.json e volta para a tela
   de Configurações do app (`return_to`).
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..config import get_settings
from ..db import get_session
from ..models import Clip, Job
from ..queue import active_job_for, enqueue
from ..services import social_store, youtube

router = APIRouter(tags=["social"])

MASK = "••••"
STATE_TTL_S = 600
_pending: dict[str, dict] = {}  # state → {verifier, redirect_uri, return_to, at}


def redirect_uri() -> str:
    return f"http://127.0.0.1:{get_settings().port}/api/social/youtube/callback"


def _safe_return_to(url: str) -> str:
    """Só volta para o próprio app (localhost/127.0.0.1): evita redirecionamento aberto."""
    u = urlparse(url or "")
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1") and not u.path.strip("/"):
        return f"{u.scheme}://{u.netloc}"
    return f"http://127.0.0.1:{get_settings().port}"


def youtube_status() -> dict:
    sec = social_store.platform("youtube")
    acc = sec.get("account") or {}
    secret = sec.get("client_secret", "")
    return {
        "configured": bool(sec.get("client_id") and secret),
        "client_id": sec.get("client_id", ""),
        "client_secret": f"{MASK}{secret[-4:]}" if secret else "",
        "connected": bool(acc.get("refresh_token")),
        "expired": bool(acc.get("expired")),
        "channel_id": acc.get("channel_id", ""),
        "channel_title": acc.get("channel_title", ""),
        "thumbnail": acc.get("thumbnail", ""),
        "connected_at": acc.get("connected_at"),
        "redirect_uri": redirect_uri(),
    }


@router.get("/social/accounts")
def accounts() -> dict:
    return {"youtube": youtube_status()}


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


class ConnectRequest(BaseModel):
    return_to: str = ""  # origem do app no navegador (ex.: http://localhost:5173 no modo dev)


@router.post("/social/youtube/connect")
def youtube_connect(body: ConnectRequest) -> dict:
    cid, secret = youtube.credentials()
    if not (cid and secret):
        raise HTTPException(409, "Salve o Client ID e o Client secret do Google antes de conectar.")
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v["at"] > STATE_TTL_S]:
        del _pending[k]
    state = secrets.token_urlsafe(24)
    verifier, challenge = youtube.pkce_pair()
    _pending[state] = {"verifier": verifier, "redirect_uri": redirect_uri(),
                       "return_to": _safe_return_to(body.return_to), "at": now}
    return {"url": youtube.auth_url(cid, redirect_uri(), state, challenge)}


def _back(return_to: str, **params: str) -> RedirectResponse:
    return RedirectResponse(f"{return_to}/configuracoes?{urlencode(params)}", status_code=303)


def _finish_connect(code: str, pend: dict) -> dict:
    cid, secret = youtube.credentials()
    with httpx.Client(timeout=30) as http:
        tok = youtube.exchange_code(http, cid, secret, code, pend["verifier"], pend["redirect_uri"])
        channel = youtube.channel_info(http, tok["access_token"])
    return youtube.save_account(tok, channel)


@router.get("/social/youtube/callback", include_in_schema=False)
async def youtube_callback(state: str = "", code: str = "", error: str = "") -> RedirectResponse:
    pend = _pending.pop(state, None)
    if pend is None or time.time() - pend["at"] > STATE_TTL_S:
        return _back(_safe_return_to(""), social="youtube", status="error",
                     message="Pedido de conexão expirado ou desconhecido. Clique em Conectar de novo.")
    if error or not code:
        msg = "Conexão cancelada na tela do Google." if error == "access_denied" else f"O Google recusou: {error}"
        return _back(pend["return_to"], social="youtube", status="error", message=msg)
    try:
        sec = await run_in_threadpool(_finish_connect, code, pend)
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


# --- Publicar um corte ------------------------------------------------------------------
class PublishRequest(BaseModel):
    platform: str = "youtube"
    privacy: str = "private"
    force: bool = False  # publicar de novo um MP4 que já foi publicado


def publish_info(c: Clip) -> dict:
    try:
        d = json.loads(c.publish_json or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


@router.post("/clips/{cid}/publish", response_model=Job)
def publish_clip(cid: int, body: PublishRequest, session: Session = Depends(get_session)) -> Job:
    c = session.get(Clip, cid)
    if c is None:
        raise HTTPException(404, "Corte não encontrado")
    if body.platform != "youtube":
        raise HTTPException(422, "Por enquanto só dá para publicar direto no YouTube")
    if body.privacy not in youtube.PRIVACY:
        raise HTTPException(422, "Visibilidade inválida")
    if c.status != "rendered" or not c.output_path or not Path(c.output_path).is_file():
        raise HTTPException(409, "Renderize o corte antes de publicar")
    st = youtube_status()
    if not st["connected"]:
        raise HTTPException(409, "Conecte um canal do YouTube em Configurações → Redes sociais")
    if st["expired"]:
        raise HTTPException(409, "A conexão com o YouTube expirou. Reconecte em Configurações → Redes sociais")
    active = active_job_for(session, "publish", cid)
    if active:
        return active
    prev = publish_info(c).get("youtube") or {}
    rendered = c.rendered_at.isoformat() if c.rendered_at else None
    if prev.get("video_id") and prev.get("rendered_at") == rendered and not body.force:
        raise HTTPException(409, "Este MP4 já foi publicado no YouTube")
    return enqueue(session, "publish", cid, message="Na fila para publicar",
                   params={"platform": body.platform, "privacy": body.privacy})
