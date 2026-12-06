"""Filtros de qualidade e remoção de silêncios (services/quality.py) + integração com a análise."""

from __future__ import annotations

import json

import pytest

from app.services import highlighter as hl
from app.services import quality as q
from app.services import renderer


def W(w, s, e):
    return {"w": w, "s": s, "e": e}


def talk(t0: float, t1: float, step: float = 0.35, prefix: str = "p") -> list[dict]:
    """Fala contínua: uma palavra a cada `step` s."""
    out, t, i = [], t0, 0
    while t + 0.3 <= t1:
        out.append(W(f"{prefix}{i}", round(t, 3), round(t + 0.3, 3)))
        t += step
        i += 1
    return out


# --- trechos mantidos ---------------------------------------------------------------
def test_keep_segments_shortens_long_pauses():
    words = [W("a", 0.0, 0.5), W("b", 0.6, 1.0), W("c", 4.0, 4.5)]
    keep = q.keep_segments(words, 6.0, q.JumpParams(1.0, 0.25))
    assert keep == [(0.0, 1.25), (3.75, 4.75)]
    assert q.kept_duration(keep, 6.0) == pytest.approx(2.25)


def test_keep_segments_none_when_nothing_to_remove():
    words = talk(0, 10)
    assert q.keep_segments(words, words[-1]["e"] + 0.1, q.JumpParams(1.0, 0.25)) is None
    assert q.keep_segments(words, 10, None) is None


def test_keep_segments_lead_skip_without_jump_cuts():
    assert q.keep_segments(talk(0, 10), 10.0, None, lead_skip=1.3) == [(1.3, 10.0)]


def test_remap_words_follows_kept_segments():
    words = [W("a", 0.0, 0.5), W("b", 4.0, 4.5)]
    keep = [(0.0, 0.75), (3.75, 4.75)]
    out = q.remap_words(words, keep)
    assert [(w["s"], w["e"]) for w in out] == [(0.0, 0.5), (1.0, 1.5)]
    assert q.remap_words(words, None) is words


# --- julgamento -------------------------------------------------------------------
def test_assess_rejects_mostly_silent_clip():
    words = talk(0, 3) + talk(60, 62)  # fala no começo e no fim, jogo no meio
    r = q.assess(words, 62, q.JumpParams(1.5, 0.4), 45)
    assert r.reject and "fala" in r.reject


def test_assess_rejects_when_too_little_left_after_cutting():
    words = []
    for k in range(10):  # 10 rajadas de 3 s de fala separadas por 4 s de silêncio
        words += talk(7 * k, 7 * k + 3)
    r = q.assess(words, 70, q.JumpParams(1.0, 0.25), 45)
    assert r.reject.startswith("sem os silêncios")
    assert r.final_s < 45


def test_assess_without_jump_cuts_rejects_long_gap():
    words = talk(0, 20) + talk(24, 50)
    r = q.assess(words, 50, None, 30)
    assert r.reject.startswith("silêncio de")


def test_assess_passes_dense_speech():
    r = q.assess(talk(0, 70), 70, q.JumpParams(1.5, 0.4), 45)
    assert not r.reject and r.penalty == 0 and r.speech > 0.8


def test_weak_opening_and_contradiction_are_flagged():
    sub = [W("Valeu,", 0, 0.3), W("Saito,", 0.4, 0.8), W("valeu", 0.9, 1.1), W("pelo", 1.2, 1.4), W("sub", 1.5, 1.8)]
    r = q.assess(sub + talk(2, 70), 70, q.JumpParams(), 45)
    assert r.penalty == q.WEAK_OPEN_PENALTY and "abertura fraca" in r.alerts[0]

    fire = [W("Olha", 0, 0.2), W("o", 0.3, 0.4), W("carro", 0.5, 0.8), W("pegando", 0.9, 1.2), W("fogo.", 1.3, 1.6),
            W("Ah,", 2.7, 2.9), W("não", 3.0, 3.2), W("pegou.", 3.3, 3.6)]
    r = q.assess(fire + talk(4, 70), 70, q.JumpParams(), 45)
    assert r.penalty == q.CONTRA_PENALTY and "desmentido" in r.alerts[0]


def test_opening_with_hook_word_is_not_a_contradiction():
    words = [W("Mentira,", 0, 0.4), W("olha", 0.5, 0.7), W("isso", 0.8, 1.0)] + talk(1.2, 60)
    assert q.contradicted_hook(words) == ""


def test_better_start_skips_greeting():
    words = [W("Fala", 0, 0.3), W("galera,", 0.4, 0.8), W("tudo", 0.9, 1.1), W("bem?", 1.2, 1.5),
             W("Eu", 2.2, 2.4), W("caí", 2.5, 2.8), W("do", 2.9, 3.0), W("prédio.", 3.1, 3.5)]
    assert q.better_start(words, [0, 4]) == 4
    assert q.better_start(words[4:], [0]) is None


# --- layout da live mudando no começo -------------------------------------------------
def faces(fn, duration=20.0, fps=5):
    return {"fps": fps, "frames": [fn(i / fps) for i in range(int(duration * fps))]}


def test_unstable_opening_detects_webcam_jump():
    # como no corte-5: 1,3 s com a webcam grande no meio; depois ela fica no canto
    data = faces(lambda t: [[0.29, 0.43, 0.09, 0.23]] if 5.0 <= t < 6.3 else [[0.14, 0.21, 0.045, 0.10]])
    assert q.unstable_opening(data, 5.0, 18.0) == pytest.approx(1.4, abs=0.21)


def test_unstable_opening_ignores_stable_or_missing_face():
    stable = faces(lambda t: [[0.14, 0.21, 0.045, 0.10]])
    assert q.unstable_opening(stable, 5.0, 18.0) == 0
    looked_away = faces(lambda t: [] if 5.0 <= t < 6.0 else [[0.14, 0.21, 0.045, 0.10]])
    assert q.unstable_opening(looked_away, 5.0, 18.0) == 0
    assert q.unstable_opening({"fps": 5, "frames": []}, 0, 10) == 0


# --- render ---------------------------------------------------------------------------
def test_build_command_concatenates_kept_segments():
    spec = renderer.RenderSpec(source=__import__("pathlib").Path("in.mp4"), start_s=10, end_s=20, src_w=1920,
                               src_h=1080, src_fps=30, keep=[(0.0, 2.0), (5.0, 7.5)])
    args = renderer.build_command(spec, __import__("pathlib").Path("out.mp4"))
    fc = args[args.index("-filter_complex") + 1]
    assert "trim=start=0.000:end=2.000" in fc and "atrim=start=5.000:end=7.500" in fc
    assert "concat=n=2:v=1:a=1[jv][ja]" in fc and "[jv]crop=" in fc and "[ja]loudnorm" in fc
    assert args[args.index("-t") + 1] == "10.000"  # lê o trecho inteiro da fonte…
    assert args[-3:-1] == ["-t", "4.500"]  # …e escreve só o que ficou
    piped = renderer.piped_encode_args(spec)
    assert "[1:a:0]asplit=2" in piped[1] and piped[-1] == "4.500"


# --- integração com a análise -----------------------------------------------------------
def transcript_from(words: list[dict]) -> dict:
    return {"segments": [{"id": 0, "start": words[0]["s"], "end": words[-1]["e"], "text": "", "words": words}]}


def test_find_highlights_rejects_silent_candidate_and_keeps_good_one():
    good = talk(0, 70, prefix="g")
    for w in good[::12]:
        w["w"] += "."
    silent = talk(100, 103, prefix="s") + talk(160, 163, prefix="z")
    t = transcript_from(good + silent)

    def llm(messages, temperature):
        sc = {"gancho": 9, "emocao": 9, "clareza": 9, "completude": 9}
        return json.dumps({"clips": [{"start": 0, "end": 65, "title": "Bom", "hook": "", "reason": "ok", "scores": sc},
                                     {"start": 100, "end": 163, "title": "Mudo", "hook": "", "reason": "x", "scores": sc}]})

    clips = hl.find_highlights(t, 170, 3, 45, 70, "", llm=llm)
    assert [c["title"] for c in clips] == ["Bom", "Mudo"]
    assert clips[0]["rejected"] == "" and clips[1]["rejected"]
    assert clips[1]["breakdown"]["descartado"] == clips[1]["rejected"]
    # sem filtros, os dois passam
    assert all(not c["rejected"] for c in hl.find_highlights(t, 170, 3, 45, 70, "", llm=llm, filters=False))


def test_postprocess_moves_start_past_sub_thanks():
    sub = [W("Valeu", 0, 0.3), W("pelo", 0.4, 0.6), W("sub,", 0.7, 1.0), W("mano.", 1.1, 1.4)]
    rest = talk(2.0, 80)
    for w in rest[::10]:
        w["w"] += "."
    words = hl.Words.from_transcript(transcript_from(sub + rest))
    cand = {"start": 0, "end": 60, "title": "T", "hook": "", "reason": "r",
            "scores": {"gancho": 8, "emocao": 8, "clareza": 8, "completude": 8}}
    [c] = hl.postprocess([cand], words, 80, 45, 70, None, jump=q.JumpParams())
    assert c["start_s"] == 2.0 and "Valeu" not in c["hook_text"]
