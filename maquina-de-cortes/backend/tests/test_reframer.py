"""Fase 5: trilha de crop (dados sintéticos) e render com crop variável."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from sqlmodel import Session

from app.config import get_settings
from app.db import engine, init_db
from app.models import Clip, Job, Project
from app.services import probe, reframer
from app.worker import runner, tasks

init_db()
SRC_W, SRC_H = 1920, 1080
CWN = reframer.crop_width(SRC_W, SRC_H) / SRC_W  # ~0,316
HALF = CWN / 2


def faces_for(duration: float, fn) -> dict:
    """faces.json sintético: fn(t) → lista de rostos [cx, cy, w, h, score]."""
    return {"version": reframer.FACES_VERSION, "fps": reframer.FACE_FPS,
            "frames": [fn(i / reframer.FACE_FPS) for i in range(int(duration * reframer.FACE_FPS))]}


def face(cx, cy=0.4, size=0.15, act=0.0):
    return [cx, cy, size * 9 / 16, size, 0.95, act]


# --- suavização -----------------------------------------------------------------
def test_smooth_deadzone_and_hold():
    rnd = random.Random(1)
    jitter = [0.4 + rnd.uniform(-0.01, 0.01) for _ in range(50)]
    out = reframer.smooth(jitter, deadzone=0.025)
    assert max(out) - min(out) < 0.005  # tremidinha do rosto não move o crop
    out = reframer.smooth([0.3] * 10 + [0.7] * 30, deadzone=0.025)
    assert out[0] == pytest.approx(0.3)  # começa no alvo, sem rampa
    assert out[-1] == pytest.approx(0.7, abs=0.01)  # converge para o novo alvo
    assert all(b >= a - 1e-9 for a, b in zip(out, out[1:]))  # sem oscilar
    out = reframer.smooth([0.6, None, None, 0.6], deadzone=0.02)
    assert out == pytest.approx([0.6] * 4)  # sem rosto: mantém
    assert reframer.smooth([None, None], 0.02) == [0.5, 0.5]


# --- trilha ---------------------------------------------------------------------
def test_track_follows_and_cuts_hard():
    rnd = random.Random(2)
    faces = faces_for(12, lambda t: [face(0.3 + rnd.uniform(-0.01, 0.01))] if t < 6 else [face(0.75 + rnd.uniform(-0.01, 0.01))])
    tr = reframer.compute_track(faces, [6.0], 1.0, 11.0, SRC_W, SRC_H, 30, "auto")
    assert tr.n == 300 and tr.cuts == [5.0]
    cx = np.array(tr.cx)
    before, after = cx[:150], cx[150:]
    assert before.std() < 0.003 and after.std() < 0.003  # não treme
    assert abs(before.mean() - 0.3) < 0.02 and abs(after.mean() - 0.75) < 0.02
    assert abs(cx[150] - 0.75) < 0.02  # salto seco no 1º frame da cena nova (sem rampa)
    assert abs(cx[149] - 0.3) < 0.02


def test_track_limits_and_no_faces():
    faces = faces_for(6, lambda t: [face(0.02)] if t < 3 else [])
    tr = reframer.compute_track(faces, [3.0], 0, 6, SRC_W, SRC_H, 25, "auto")
    cx = np.array(tr.cx)
    assert cx.min() >= HALF - 1e-9  # crop nunca sai do quadro
    assert abs(cx[:75].mean() - HALF) < 1e-6
    assert abs(cx[75:].mean() - 0.5) < 1e-6  # cena sem rosto → centro


def test_track_prefers_dominant_face():
    # rosto grande à direita sempre; rosto pequeno à esquerda aparece às vezes
    faces = faces_for(8, lambda t: [face(0.7, size=0.25)] + ([face(0.2, size=0.08)] if int(t) % 2 else []))
    tr = reframer.compute_track(faces, [], 0, 8, SRC_W, SRC_H, 30, "auto")
    assert abs(np.mean(tr.cx) - 0.7) < 0.02


def test_track_split_when_two_stable_faces():
    two = faces_for(10, lambda t: [face(0.25, 0.45), face(0.72, 0.4)])
    tr = reframer.compute_track(two, [], 0, 10, SRC_W, SRC_H, 30, "split")
    assert set(tr.layout) == {1}
    ax, ay, bx, by = tr.split[100]  # type: ignore[misc]
    assert ax == pytest.approx(0.25, abs=0.01) and bx == pytest.approx(0.72, abs=0.01)  # esquerda em cima
    # só 1 rosto no quadro → nunca divide
    one = faces_for(10, lambda t: [face(0.3)])
    tr = reframer.compute_track(one, [], 0, 10, SRC_W, SRC_H, 30, "split")
    assert set(tr.layout) == {0}


def test_split_per_moment_single_person_fills_screen():
    # 2 pessoas até 3 s, depois só a da direita: divide, depois ela em tela cheia e centralizada
    faces = faces_for(10, lambda t: ([face(0.25)] if t < 3 else []) + [face(0.7)])
    tr = reframer.compute_track(faces, [], 0, 10, SRC_W, SRC_H, 30, "split")
    assert set(tr.layout[:80]) == {1} and set(tr.layout[100:]) == {0}
    assert tr.cx[200] == pytest.approx(0.7, abs=0.02)
    # uma falha de detecção de 0,4 s no meio do debate não desfaz a divisão
    blip = faces_for(10, lambda t: [face(0.25), face(0.72)] if not 4 <= t < 4.4 else [face(0.72)])
    tr = reframer.compute_track(blip, [], 0, 10, SRC_W, SRC_H, 30, "split")
    assert set(tr.layout) == {1}


def test_split_never_shows_same_person_twice():
    # uma pessoa só, andando pela cena (vira 2 clusters próximos) e com detecção duplicada
    drift = faces_for(10, lambda t: [face(0.4 + 0.02 * t)] + ([face(0.41 + 0.02 * t, size=0.14)] if t > 5 else []))
    tr = reframer.compute_track(drift, [], 0, 10, SRC_W, SRC_H, 30, "split")
    assert set(tr.layout) == {0}
    for sp in tr.split:
        assert sp is None


def test_track_manual_keyframes():
    kf = [{"t": 0, "x": 0.3}, {"t": 2, "x": 0.7}]
    tr = reframer.compute_track({}, [], 10, 14, SRC_W, SRC_H, 10, "manual", kf)
    assert tr.cx[0] == pytest.approx(0.3)
    assert tr.cx[10] == pytest.approx(0.5, abs=0.01)  # meio: easing simétrico
    assert tr.cx[5] < 0.4  # easing: começa devagar
    assert tr.cx[-1] == pytest.approx(0.7)


def test_letterbox():
    assert reframer.letterbox(16 / 9) == (0, 0, 960, 540)
    ox, oy, w, h = reframer.letterbox(9 / 16)
    assert h == 540 and w == pytest.approx(303.75) and ox == pytest.approx((960 - 303.75) / 2) and oy == 0


def test_split_box_inside_frame():
    for fx, fy in ((0.0, 0.0), (1.0, 1.0), (0.5, 0.5)):
        x, y, w, h = reframer.split_box(1280, 720, fx, fy)
        assert 0 <= x and x + w <= 1280 and 0 <= y and y + h <= 720
        assert abs(w / h - 1080 / 960) < 0.01


# --- render ---------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg ausente")
@pytest.mark.parametrize("mode", ["auto", "split"])
def test_render_piped(tmp_path, mode):
    src = tmp_path / "fonte.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=330", "-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(src)], check=True)
    with Session(engine) as s:
        p = Project(name=f"Reframe {mode}", source_path=str(src), origin="local_path", duration_s=6, width=1280,
                    height=720, fps=30, status="ready", stage="done")
        s.add(p)
        s.commit()
        s.refresh(p)
        pid = p.id
        pdir = get_settings().project_dir(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "transcript.json").write_text(json.dumps({"segments": []}))
        (pdir / "proxy.mp4").write_bytes(b"")  # a análise já existe; o proxy não é lido
        (pdir / "scenes.json").write_text(json.dumps({"cuts": [3.0]}))
        (pdir / "faces.json").write_text(json.dumps(faces_for(6, lambda t: [face(0.25), face(0.75)] if mode == "split"
                                                               else [face(0.2 if t < 3 else 0.8)])))
        clip = Clip(project_id=pid, title=f"Corte {mode}", start_s=1, end_s=5, score=70, reframe_mode=mode)
        s.add(clip)
        s.commit()
        s.refresh(clip)
        job = Job(type="render", ref_id=clip.id, status="running", uses_gpu=True)  # type: ignore[arg-type]
        s.add(job)
        s.commit()
        s.refresh(job)
        ctx = tasks.JobContext(job)
        cid, jid = clip.id, job.id
    runner._execute(ctx)
    with Session(engine) as s:
        job = s.get(Job, jid)
        assert job and job.status == "done", job.error_detail if job else ""
        clip = s.get(Clip, cid)
        assert clip and clip.status == "rendered"
        out = Path(clip.output_path)
    info = probe.probe(out)
    assert (info.width, info.height) == (1080, 1920) and info.has_audio
    assert abs(info.duration_s - 4.0) < 0.15
    track = json.loads((pdir / "clips" / str(cid) / "crop.json").read_text())
    assert track["mode"] == mode and track["frames"] == 120
    if mode == "auto":
        assert track["cuts"] == [2.0]
        assert track["cx"][0] == pytest.approx(0.2 if 0.2 > track["crop_w_norm"] / 2 else track["crop_w_norm"] / 2, abs=0.02)
        assert track["cx"][-1] == pytest.approx(0.8, abs=0.02)
    else:
        assert set(track["layout"]) == {1}
    # o frame renderizado mostra a região certa: no auto, metade esquerda do testsrc2 vs metade direita diferem
    frames = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-vf", "select=eq(n\\,10)+eq(n\\,100)",
                             "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
    a, b = np.frombuffer(frames, np.uint8).reshape(2, 1920, 1080).astype(int)
    if mode == "auto":
        assert np.abs(a - b).mean() > 5  # o crop mudou de lugar na troca de cena
    else:
        assert np.abs(a[:960] - a[960:]).mean() > 5  # metades de cima e de baixo mostram regiões diferentes


# --- pré-análise numa leitura só ------------------------------------------------------
def _two_colors(path: Path, fps: int = 30) -> None:
    """3 s vermelho + 3 s azul: uma troca de cena em 3,0 s, nenhum rosto."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=red:s=960x540:r={fps}:d=3",
                    "-f", "lavfi", "-i", f"color=c=blue:s=960x540:r={fps}:d=3",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg ausente")
def test_analyze_video_scenes_and_faces_in_one_pass(tmp_path):
    src = tmp_path / "proxy.mp4"
    _two_colors(src)
    progress: list[float] = []
    cuts, faces = reframer.analyze_video(src, 6, progress.append, lambda: False)
    assert cuts == [3.0]
    assert faces is not None and faces["version"] == reframer.FACES_VERSION
    assert len(faces["frames"]) == 6 * reframer.FACE_FPS and not any(faces["frames"])
    assert progress and max(progress) <= 99
    # cada análise sozinha dá o mesmo resultado
    assert reframer.analyze_video(src, 6, lambda p: None, lambda: False, faces=False) == (cuts, None)
    assert reframer.analyze_video(src, 6, lambda p: None, lambda: False, scenes=False) == (None, faces)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg ausente")
def test_analyze_video_exact_fps_ntsc(tmp_path):
    """29,97 fps: o tempo do corte usa 30000/1001 (com 29,97 arredondado, os cortes no fim do vídeo escorregam)."""
    src = tmp_path / "proxy.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30000/1001:d=3",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=30000/1001:d=3",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)], check=True)
    assert reframer._video_info(src)[2] == pytest.approx(30000 / 1001)
    cuts, _ = reframer.analyze_video(src, 6, lambda p: None, lambda: False, faces=False)
    assert len(cuts) == 1 and cuts[0] == pytest.approx(3.0, abs=1 / 29)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg ausente")
def test_analyze_video_cancel(tmp_path):
    src = tmp_path / "proxy.mp4"
    _two_colors(src)
    with pytest.raises(reframer.ReframeCanceled):
        reframer.analyze_video(src, 6, lambda p: None, lambda: True)


def test_analyze_project_only_runs_what_is_missing(tmp_path, monkeypatch):
    calls: list[dict] = []

    def fake(video, duration, on_progress, is_canceled, register_process=None, aspect=16 / 9,
             scenes=True, faces=True, hwdecode=False):
        calls.append({"scenes": scenes, "faces": faces, "hw": hwdecode})
        return ([1.5] if scenes else None), (faces_for(1, lambda t: []) if faces else None)

    monkeypatch.setattr(reframer, "analyze_video", fake)
    noop = (lambda pct, msg: None, lambda: False)
    faces, cuts = reframer.analyze_project(tmp_path / "proxy.mp4", 1, tmp_path, *noop)
    assert calls == [{"scenes": True, "faces": True, "hw": False}] and cuts == [1.5]
    assert (tmp_path / "scenes.json").exists() and (tmp_path / "faces.json").exists()

    calls.clear()  # tudo pronto: não lê o vídeo de novo
    reframer.analyze_project(tmp_path / "proxy.mp4", 1, tmp_path, *noop)
    assert calls == []

    # faces.json de versão antiga: refaz só os rostos e mantém as cenas
    (tmp_path / "faces.json").write_text(json.dumps({"version": 1, "fps": 5, "frames": []}))
    (tmp_path / "scenes.json").write_text(json.dumps({"cuts": [9.0]}))
    faces, cuts = reframer.analyze_project(tmp_path / "proxy.mp4", 1, tmp_path, *noop)
    assert calls == [{"scenes": False, "faces": True, "hw": False}] and cuts == [9.0]
    assert faces["version"] == reframer.FACES_VERSION


def test_analyze_project_retries_on_cpu_when_gpu_decode_fails(tmp_path, monkeypatch):
    calls: list[bool] = []

    def fake(video, duration, on_progress, is_canceled, register_process=None, aspect=16 / 9,
             scenes=True, faces=True, hwdecode=False):
        calls.append(hwdecode)
        if hwdecode:
            raise reframer.DecodeError("falhou", "No device available for decoder")
        return [2.0], faces_for(1, lambda t: [])

    monkeypatch.setattr(reframer, "analyze_video", fake)
    _, cuts = reframer.analyze_project(tmp_path / "proxy.mp4", 1, tmp_path, lambda pct, msg: None, lambda: False,
                                       hwdecode=True)
    assert calls == [True, False] and cuts == [2.0]


@pytest.mark.skipif(not reframer.YUNET_DYN_MODEL.exists(), reason="modelo ausente")
def test_yunet_onnxruntime_matches_opencv():
    """O YuNet no onnxruntime tem o mesmo pós-processamento do cv2.FaceDetectorYN."""
    cv2 = pytest.importorskip("cv2")
    pytest.importorskip("onnxruntime")
    ort_det = reframer._detector()
    assert isinstance(ort_det, reframer.YuNetOrt)
    ref = cv2.FaceDetectorYN.create(str(reframer.YUNET_MODEL), "", (reframer.DETECT_W, reframer.DETECT_H), 0.02, 0.3, 50)
    ort_det.score = 0.02  # limiar baixíssimo: aparecem candidatos mesmo numa imagem sem rosto de verdade
    rng = np.random.default_rng(7)
    img = cv2.GaussianBlur(rng.integers(0, 255, (reframer.DETECT_H, reframer.DETECT_W, 3), dtype=np.uint8), (0, 0), 6)
    for _ in range(3):
        a, b = ref.detect(img)[1], ort_det.detect(img)[1]
        assert a is not None and b is not None and a.shape == b.shape
        np.testing.assert_allclose(a[np.argsort(a[:, 0])], b[np.argsort(b[:, 0])], atol=1e-3)
        img = np.ascontiguousarray(np.roll(img, 97, axis=1))
