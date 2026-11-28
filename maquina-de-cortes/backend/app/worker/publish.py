"""Job `publish`: envia o MP4 final de um corte direto para a rede social (por enquanto só o YouTube).

params: {"platform": "youtube", "privacy": "private"|"unlisted"|"public", "session": {...}}
`session` é gravado pelo próprio handler assim que o YouTube abre a sessão de upload resumável: se o app fechar
no meio, o job volta para a fila e continua de onde parou (desde que o MP4 não tenha mudado).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
from sqlalchemy import update
from sqlmodel import Session, col

from ..db import engine
from ..models import Clip, Job, Project, now
from ..services import postpack, social_store, youtube
from .tasks import JobCanceled, JobContext, _update_clip

log = logging.getLogger("worker.publish")

PRIVACY_LABELS = {"private": "privado", "unlisted": "não listado", "public": "público"}


def _save_params(job_id: int, params: dict) -> None:
    with Session(engine) as s:
        s.exec(update(Job).where(col(Job.id) == job_id).values(params_json=json.dumps(params)))  # type: ignore[call-overload]
        s.commit()


def _fingerprint(path: Path) -> dict:
    st = path.stat()
    return {"size": st.st_size, "mtime": st.st_mtime}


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
    platform = params.get("platform", "youtube")
    if platform != "youtube":
        raise RuntimeError(f"Publicação direta ainda não suportada: {platform}")
    privacy = params.get("privacy", "private")
    mp4 = Path(clip.output_path) if clip.output_path else None
    if clip.status != "rendered" or not mp4 or not mp4.is_file():
        raise RuntimeError("Renderize o corte antes de publicar.")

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
    with Session(engine) as s:  # relê: outro job pode ter mexido no publish_json
        c = s.get(Clip, clip.id)
        cur = json.loads(c.publish_json or "{}") if c else {}
    cur = cur if isinstance(cur, dict) else {}
    cur["youtube"] = info
    _update_clip(clip.id, publish_json=json.dumps(cur, ensure_ascii=False))  # type: ignore[arg-type]
    params.pop("session", None)
    _save_params(ctx.job_id, params)
    log.info("corte %s publicado no YouTube: %s", clip.id, info["url"])
    ctx.report(100, f"Publicado no YouTube ({PRIVACY_LABELS.get(info['privacy'], info['privacy'])})", force=True)
