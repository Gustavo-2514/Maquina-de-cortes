"""Job `publish`: envia o MP4 final de um corte direto para uma rede social.

params (YouTube): {"platform": "youtube", "privacy": "private"|"unlisted"|"public", "session": {...}}
  `session` é gravado assim que o YouTube abre a sessão de upload resumável: se o app fechar no meio, o job volta
  para a fila e continua de onde parou (desde que o MP4 não tenha mudado).
params (TikTok): {"platform": "tiktok", "mode": "inbox"|"direct", e no direto: "privacy_level", "caption",
  "allow_comment", "allow_duet", "allow_stitch", "brand_organic", "brand_content"}
  O `upload_url` do TikTok vale só 1 h, então um job interrompido recomeça do zero.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

import httpx
from sqlalchemy import update
from sqlmodel import Session, col

from ..db import engine
from ..models import Clip, Job, Project, now
from ..services import postpack, social_store, tiktok, youtube
from .tasks import JobCanceled, JobContext, _update_clip

log = logging.getLogger("worker.publish")

PRIVACY_LABELS = {"private": "privado", "unlisted": "não listado", "public": "público"}
_publish_lock = threading.Lock()  # YouTube e TikTok do mesmo corte podem terminar juntos (slot leve tem 2 vagas)


def _save_params(job_id: int, params: dict) -> None:
    with Session(engine) as s:
        s.exec(update(Job).where(col(Job.id) == job_id).values(params_json=json.dumps(params)))  # type: ignore[call-overload]
        s.commit()


def _fingerprint(path: Path) -> dict:
    st = path.stat()
    return {"size": st.st_size, "mtime": st.st_mtime}


def _save_result(clip_id: int, platform: str, info: dict) -> None:
    with _publish_lock:  # relê: o outro job pode ter mexido no publish_json
        with Session(engine) as s:
            c = s.get(Clip, clip_id)
            raw = c.publish_json if c else "{}"
        try:
            cur = json.loads(raw or "{}")
        except ValueError:
            cur = {}
        cur = cur if isinstance(cur, dict) else {}
        cur[platform] = info
        _update_clip(clip_id, publish_json=json.dumps(cur, ensure_ascii=False))


def handle_publish(ctx: JobContext) -> None:
    with Session(engine) as s:
        clip = s.get(Clip, ctx.ref_id)
        if clip is None:
            raise RuntimeError("Corte não existe mais.")
        project = s.get(Project, clip.project_id)
        job = s.get(Job, ctx.job_id)
        for obj in (clip, project):
            if obj is not None:
                s.expunge(obj)
        params = json.loads(job.params_json or "{}") if job else {}
    mp4 = Path(clip.output_path) if clip.output_path else None
    if clip.status != "rendered" or not mp4 or not mp4.is_file():
        raise RuntimeError("Renderize o corte antes de publicar.")
    platform = params.get("platform", "youtube")
    if platform == "youtube":
        _publish_youtube(ctx, clip, project, params, mp4)
    elif platform == "tiktok":
        _publish_tiktok(ctx, clip, params, mp4)
    else:
        raise RuntimeError(f"Publicação direta ainda não suportada: {platform}")


# --- YouTube ------------------------------------------------------------------------------
def _publish_youtube(ctx: JobContext, clip: Clip, project: Project | None, params: dict, mp4: Path) -> None:
    privacy = params.get("privacy", "private")
    post = postpack.load_post(clip.post_json)
    lang = ""
    if project is not None:
        lang = project.detected_language or (project.language if project.language != "auto" else "")
    metadata = youtube.video_metadata(post, clip.title, privacy, lang)
    fp = _fingerprint(mp4)
    sess = params.get("session") or {}
    resume = sess.get("url") if sess.get("file") == fp and sess.get("privacy") == privacy else None

    def on_session(url: str) -> None:
        params["session"] = {"url": url, "file": fp, "privacy": privacy}
        _save_params(ctx.job_id, params)

    total_mb = fp["size"] / 1_048_576

    def on_progress(done: int, total: int) -> None:
        ctx.report(3 + 95 * done / total, f"Enviando para o YouTube… {done / 1_048_576:.1f} de {total_mb:.1f} MB")

    ctx.report(1, "Conectando ao YouTube…", force=True)
    try:
        with httpx.Client(timeout=httpx.Timeout(120, connect=20)) as http:
            video = youtube.upload(http, lambda: youtube.access_token(http), mp4, metadata, on_progress,
                                   ctx.is_canceled, resume_url=resume, on_session=on_session)
    except youtube.Canceled:
        raise JobCanceled() from None
    except httpx.HTTPError as e:
        raise RuntimeError("Sem resposta do YouTube. Confira a internet e tente de novo (o envio continua de onde "
                           "parou).") from e

    vid = video.get("id", "")
    if not vid:
        raise youtube.YouTubeError("O YouTube não devolveu o ID do vídeo.", json.dumps(video)[:2000])
    acc = social_store.platform("youtube").get("account") or {}
    duration = clip.end_s - clip.start_s
    info = {"video_id": vid, "url": youtube.video_url(vid, duration),
            "privacy": (video.get("status") or {}).get("privacyStatus", privacy), "requested_privacy": privacy,
            "channel_title": acc.get("channel_title", ""), "title": metadata["snippet"]["title"],
            "at": now().isoformat(), "rendered_at": clip.rendered_at.isoformat() if clip.rendered_at else None}
    _save_result(clip.id, "youtube", info)  # type: ignore[arg-type]
    params.pop("session", None)
    _save_params(ctx.job_id, params)
    log.info("corte %s publicado no YouTube: %s", clip.id, info["url"])
    ctx.report(100, f"Publicado no YouTube ({PRIVACY_LABELS.get(info['privacy'], info['privacy'])})", force=True)


# --- TikTok -------------------------------------------------------------------------------
STATUS_WAIT_S = 300


def _direct_post_info(ci: dict, params: dict, clip: Clip, duration: float) -> dict:
    """Confere as opções da conta (creator_info) e monta o post_info do modo direto."""
    privacy = params.get("privacy_level", "")
    if privacy not in (ci.get("privacy_level_options") or []):
        raise tiktok.TikTokError(tiktok._CODES["privacy_level_option_mismatch"], str(ci))
    max_s = ci.get("max_video_post_duration_sec")
    if max_s and duration > float(max_s) + 0.5:
        raise tiktok.TikTokError(f"O corte tem {duration:.0f} s e esta conta só posta vídeos de até {max_s} s.")
    post = postpack.load_post(clip.post_json)
    cover_t = post.get("cover_t")
    caption = params.get("caption")
    if caption is None:
        caption = postpack.platform_text(post, "tiktok")
    return tiktok.post_info(
        caption, privacy,
        allow_comment=bool(params.get("allow_comment")) and not ci.get("comment_disabled"),
        allow_duet=bool(params.get("allow_duet")) and not ci.get("duet_disabled"),
        allow_stitch=bool(params.get("allow_stitch")) and not ci.get("stitch_disabled"),
        brand_organic=bool(params.get("brand_organic")), brand_content=bool(params.get("brand_content")),
        cover_ms=int(float(cover_t) * 1000) if isinstance(cover_t, (int, float)) else None)


def _publish_tiktok(ctx: JobContext, clip: Clip, params: dict, mp4: Path) -> None:
    mode = params.get("mode", "inbox")
    size = mp4.stat().st_size
    total_mb = size / 1_048_576
    duration = clip.end_s - clip.start_s
    acc = social_store.platform("tiktok").get("account") or {}
    username = acc.get("username", "")
    publish_id = ""

    def on_progress(done: int, total: int) -> None:
        ctx.report(5 + 85 * done / total, f"Enviando para o TikTok… {done / 1_048_576:.1f} de {total_mb:.1f} MB")

    def on_status(st: str) -> None:
        ctx.report(92, {"PROCESSING_UPLOAD": "O TikTok está processando o vídeo…",
                        "PROCESSING_DOWNLOAD": "O TikTok está processando o vídeo…"}.get(st, f"TikTok: {st}"))

    ctx.report(1, "Conectando ao TikTok…", force=True)
    try:
        with httpx.Client(timeout=httpx.Timeout(120, connect=20)) as http:
            token = lambda: tiktok.access_token(http)  # noqa: E731
            info_post = None
            if mode == "direct":
                ci = tiktok.creator_info(http, token())
                username = ci.get("creator_username") or username
                info_post = _direct_post_info(ci, params, clip, duration)
            ctx.check_canceled()
            ctx.report(3, "Preparando o envio ao TikTok…", force=True)
            init = tiktok.init_upload(http, token(), size, mode, info_post)
            publish_id = init["publish_id"]
            try:
                tiktok.send_file(http, init["upload_url"], mp4, on_progress, ctx.is_canceled)
                st = tiktok.wait_status(http, token, publish_id, mode, ctx.is_canceled, timeout_s=STATUS_WAIT_S,
                                        on_status=on_status)
            except tiktok.Canceled:
                tiktok.cancel_publish(http, token(), publish_id)
                raise JobCanceled() from None
    except tiktok.Canceled:
        raise JobCanceled() from None
    except httpx.HTTPError as e:
        raise RuntimeError("Sem resposta do TikTok. Confira a internet e tente de novo.") from e

    status = st.get("status") or "PROCESSING_UPLOAD"
    ids = st.get("publicaly_available_post_id") or []
    info = {"publish_id": publish_id, "mode": mode, "status": status,
            "privacy_level": params.get("privacy_level", "") if mode == "direct" else "",
            "account": acc.get("display_name") or username, "username": username,
            "post_id": str(ids[0]) if ids else "", "url": tiktok.post_url(username, ids),
            "at": now().isoformat(), "rendered_at": clip.rendered_at.isoformat() if clip.rendered_at else None}
    _save_result(clip.id, "tiktok", info)  # type: ignore[arg-type]
    log.info("corte %s enviado ao TikTok (%s): %s", clip.id, mode, status)
    if mode == "inbox":
        msg = ("Rascunho enviado: abra as notificações do app do TikTok para finalizar"
               if status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE") else "Enviado; o TikTok ainda está processando")
    else:
        msg = "Postado no TikTok" if status == "PUBLISH_COMPLETE" else "Enviado; o TikTok ainda está processando"
    ctx.report(100, msg, force=True)
