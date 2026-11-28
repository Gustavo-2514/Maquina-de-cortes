"""Pipeline em paralelo (AUDITORIA.md itens 1, 2 e 4): proxy separado do áudio, slots do worker e renders simultâneos."""

from __future__ import annotations

from pathlib import Path

from sqlmodel import Session, select

from app.db import engine, init_db
from app.models import Clip, Job, Project, slot_of
from app.queue import claim, enqueue
from app.services import proxy
from app.worker import runner, tasks


def _clear_queue(s: Session) -> None:
    for j in s.exec(select(Job).where(Job.status.in_(["queued", "running"]))).all():  # type: ignore[attr-defined]
        j.status = "done"
        s.add(j)
    s.commit()


def test_slots():
    assert slot_of("transcribe") == slot_of("analyze") == slot_of("post_pack") == "ml"
    assert slot_of("render") == "encode"
    for t in ("download", "probe_proxy", "proxy", "reframe", "review", "publish"):
        assert slot_of(t) == "light"
    assert runner.SLOTS["ml"] == 1 and runner.SLOTS["encode"] == 2


def test_proxy_args_gpu_and_fps_cap():
    src, out = Path("in.mp4"), Path("out.mp4")
    hw = proxy.proxy_args(src, out, 60.0, "nvenc", True, hwdecode=True)
    assert hw[:4] == ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    vf = hw[hw.index("-vf") + 1]
    assert vf.startswith("fps=30,") and "scale_cuda" in vf
    assert hw[hw.index("-g") + 1] == "30"
    # 30 fps (ou menos): sem filtro de fps; x264 nunca usa a GPU para decodificar
    cpu = proxy.proxy_args(src, out, 29.97, "x264", False, hwdecode=True)
    assert "-hwaccel" not in cpu and not cpu[cpu.index("-vf") + 1].startswith("fps=") and "-an" in cpu
    assert proxy.proxy_attempts("nvenc") == [("nvenc", True), ("nvenc", False), ("x264", False)]
    assert proxy.proxy_attempts("x264") == [("x264", False)]


def test_render_waits_for_project_prep():
    init_db()
    with Session(engine) as s:
        _clear_queue(s)
        p = Project(name="prep", source_path="/x.mp4")
        s.add(p)
        s.commit()
        s.refresh(p)
        clip = Clip(project_id=p.id, start_s=0, end_s=10)  # type: ignore[arg-type]
        s.add(clip)
        s.commit()
        s.refresh(clip)
        prep = enqueue(s, "reframe", p.id)  # type: ignore[arg-type]
        render = enqueue(s, "render", clip.id)  # type: ignore[arg-type]
        assert claim(s, "encode", set()) is None  # rostos ainda sendo analisados
        assert claim(s, "light", set()).id == prep.id  # type: ignore[union-attr]
        assert claim(s, "encode", set()) is None  # reframe rodando: continua esperando
        prep.status = "done"
        s.add(prep)
        s.commit()
        assert claim(s, "encode", set()).id == render.id  # type: ignore[union-attr]
        _clear_queue(s)


def test_parallel_renders_finish_render_stage(monkeypatch):
    """Dois renders terminando juntos: o último a gravar o status deixa o projeto pronto."""
    init_db()
    monkeypatch.setattr(tasks, "_render", lambda ctx: None)
    with Session(engine) as s:
        _clear_queue(s)
        p = Project(name="dois renders", source_path="/x.mp4", status="processing", stage="render")
        s.add(p)
        s.commit()
        s.refresh(p)
        clips = [Clip(project_id=p.id, start_s=0, end_s=10), Clip(project_id=p.id, start_s=20, end_s=30)]  # type: ignore[arg-type]
        s.add_all(clips)
        s.commit()
        jobs = []
        for c in clips:
            s.refresh(c)
            j = enqueue(s, "render", c.id)  # type: ignore[arg-type]
            j.status = "running"
            s.add(j)
            s.commit()
            s.refresh(j)
            jobs.append(j)
        ctxs = [tasks.JobContext(j) for j in jobs]
        pid = p.id
    # o avanço da etapa roda depois do status final (runner._after_finish), não dentro do handler:
    # antes, dois renders terminando juntos se viam "running" e o projeto nunca ficava pronto
    runner._execute(ctxs[0])
    with Session(engine) as s:
        proj = s.get(Project, pid)
        assert proj and proj.stage == "render" and proj.progress == 50
    runner._execute(ctxs[1])
    with Session(engine) as s:
        proj = s.get(Project, pid)
        assert proj and proj.status == "ready" and proj.stage == "done"
