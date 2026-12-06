"""Filtros de qualidade dos cortes e remoção de silêncios (jump cuts).

Nasceu da análise dos cortes que não performaram (`data/cortes-salvos/analise.md`): o único corte que passou de mil
views tinha 75% de fala e nenhum silêncio > 3 s; os outros tinham 26–51% de fala, silêncios de 5–10 s, abertura com
agradecimento de sub, gancho desmentido logo depois ("olha o carro pegando fogo" → "ah, não pegou") ou a troca de
layout da live no primeiro segundo.

Tudo aqui trabalha com tempos RELATIVOS ao início do corte e é puro (sem I/O), para ser usado pela análise
(highlighter) e pelo render (tasks) com o mesmo critério.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# --- limites (calibrados nos cortes 2–6) -------------------------------------------------
MIN_RAW_SPEECH = 0.30  # abaixo disso o trecho é jogo/silêncio quase o tempo todo → descarta sempre
MIN_SPEECH = 0.60  # fração de fala exigida no vídeo final (depois de remover silêncios, se ligado)
MAX_GAP_NO_CUT = 3.0  # sem remoção de silêncios: um silêncio maior que isso descarta o corte
OPEN_WINDOW_S = 3.0  # "primeiros segundos" para avaliar a abertura
CONTRA_WINDOW_S = 6.0  # janela em que o gancho não pode ser desmentido
WEAK_OPEN_PENALTY = 15.0
CONTRA_PENALTY = 10.0
EARLY_GAP_S = 2.5  # silêncio logo no começo (sem remoção de silêncios) = espectador sai
EARLY_GAP_PENALTY = 8.0

# aberturas que não interessam a quem não acompanha a live/canal
WEAK_OPENINGS = [
    r"valeu (pelo|pela|pelos|pelas) (sub|inscri|doa|pix|follow|prime|bits|super ?chat|membro)",
    r"obrigad[oa] (pelo|pela|pelos|pelas) (sub|inscri|doa|pix|follow|prime|bits|super ?chat|membro)",
    r"brigad[aã]o", r"(dando|deu|mandou) (sub|follow|pix|bits)", r"\bsubs?\b.*\btwitch\b",
    r"^(fala|salve|e a[ií]|eai|ol[aá]|oi|bom dia|boa tarde|boa noite),? (galera|gente|pessoal|rapaziada|meu povo|cl[aã])",
    r"se inscrev", r"deixa (o|seu) like", r"ativa o sininho", r"link na (bio|descri)",
    r"^bom,? (a gente|vamos|galera|pessoal)", r"^(beleza|enfim|ent[aã]o),? (galera|gente|pessoal)",
]
# o gancho é desmentido logo depois ("pegando fogo" → "ah, não pegou")
CONTRADICTIONS = [
    r"\bah,? n[aã]o\b", r"\bmentira\b", r"\bn[aã]o (pegou|deu|foi|funcionou|rolou|era|aconteceu)\b",
    r"\bnada a ver\b", r"\besquece\b", r"\bera zoeira\b", r"\bbrincadeira\b",
]
_WEAK_RE = [re.compile(p) for p in WEAK_OPENINGS]
_CONTRA_RE = [re.compile(p) for p in CONTRADICTIONS]


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFC", text.lower())
    return re.sub(r"\s+", " ", t).strip()


@dataclass(frozen=True)
class JumpParams:
    """Silêncios maiores que `gap` são encurtados para `2 × pad` (o respiro antes e depois da fala)."""

    gap: float = 1.0
    pad: float = 0.25


# --- trechos mantidos ---------------------------------------------------------------------
def speech_intervals(words: list[dict], gap: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for w in sorted(words, key=lambda x: x["s"]):
        if out and w["s"] - out[-1][1] < gap:
            out[-1][1] = max(out[-1][1], w["e"])
        else:
            out.append([w["s"], w["e"]])
    return [(a, b) for a, b in out]


def keep_segments(words: list[dict], duration: float, params: JumpParams | None,
                  lead_skip: float = 0.0, min_saving: float = 0.5) -> list[tuple[float, float]] | None:
    """Trechos (início, fim) do corte que ficam no vídeo final, em tempo relativo.

    `params=None` só aplica o `lead_skip` (pula o começo). Devolve None quando não há nada a remover
    (o render segue o caminho normal, sem concatenar trechos)."""
    lead_skip = max(0.0, min(lead_skip, duration))
    if params is None:
        return [(round(lead_skip, 3), round(duration, 3))] if lead_skip > 0.05 else None
    ws = [w for w in words if w["e"] > lead_skip and w["s"] < duration]
    if not ws:
        return [(round(lead_skip, 3), round(duration, 3))] if lead_skip > 0.05 else None
    keep: list[list[float]] = []
    for s, e in speech_intervals(ws, params.gap):
        a, b = max(lead_skip, s - params.pad), min(duration, e + params.pad)
        if keep and a <= keep[-1][1]:
            keep[-1][1] = max(keep[-1][1], b)
        else:
            keep.append([a, b])
    keep[0][0] = lead_skip if keep[0][0] - lead_skip <= params.pad + 0.05 else keep[0][0]
    kept = sum(b - a for a, b in keep)
    if duration - kept < min_saving and lead_skip <= 0.05:
        return None
    return [(round(a, 3), round(b, 3)) for a, b in keep if b - a > 0.05]


def kept_duration(keep: list[tuple[float, float]] | None, duration: float) -> float:
    return duration if keep is None else sum(b - a for a, b in keep)


def remap_words(words: list[dict], keep: list[tuple[float, float]] | None) -> list[dict]:
    """Tempos das palavras (relativos ao corte) → tempos no vídeo final, depois de remover os silêncios."""
    if keep is None:
        return words
    out = []
    offset = 0.0
    bounds = []
    for a, b in keep:
        bounds.append((a, b, offset))
        offset += b - a
    for w in words:
        for a, b, off in bounds:
            if w["e"] > a and w["s"] < b:
                s = off + max(0.0, w["s"] - a)
                e = off + min(b, w["e"]) - a
                if e > s:
                    out.append({**w, "s": round(s, 3), "e": round(e, 3)})
                break
    return out


# --- medidas e filtros --------------------------------------------------------------------
@dataclass
class Quality:
    raw_speech: float  # fração do corte com fala
    speech: float  # fração de fala no vídeo final (depois da remoção de silêncios, se ligada)
    max_gap: float  # maior silêncio entre palavras (corte bruto)
    final_s: float  # duração do vídeo final
    reject: str = ""  # motivo do descarte ("" = passou)
    penalty: float = 0.0
    alerts: list[str] = field(default_factory=list)

    def breakdown(self) -> dict:
        d = {"fala_pct": round(100 * self.raw_speech), "fala_final_pct": round(100 * self.speech),
             "maior_silencio": round(self.max_gap, 1), "duracao_final": round(self.final_s, 1)}
        if self.alerts:
            d["alertas"] = self.alerts
        if self.reject:
            d["descartado"] = self.reject
        return d


def _spoken(words: list[dict]) -> float:
    return sum(max(0.0, w["e"] - w["s"]) for w in words)


def _text_between(words: list[dict], t0: float, t1: float) -> str:
    return _norm(" ".join(w["w"] for w in words if t0 <= w["s"] < t1))


def weak_opening(words: list[dict], window: float = OPEN_WINDOW_S) -> str:
    """Trecho fraco encontrado nos primeiros segundos ("" se a abertura está ok)."""
    text = _text_between(words, 0.0, window)
    for rx in _WEAK_RE:
        m = rx.search(text)
        if m:
            return m.group(0)
    return ""


def contradicted_hook(words: list[dict], window: float = CONTRA_WINDOW_S) -> str:
    """A primeira frase promete algo e os segundos seguintes desmentem."""
    first = [w for w in words if w["s"] < window]
    if len(first) < 3:
        return ""
    # ignora as 2 primeiras palavras: "Mentira, olha isso" abrindo o corte é gancho, não desmentido
    text = _norm(" ".join(w["w"] for w in first[2:]))
    for rx in _CONTRA_RE:
        m = rx.search(text)
        if m:
            return m.group(0)
    return ""


def assess(words: list[dict], duration: float, params: JumpParams | None, min_final_s: float) -> Quality:
    """Mede e julga um corte. `words` em tempo relativo; `params=None` = sem remoção de silêncios."""
    ws = sorted((w for w in words if w["s"] < duration), key=lambda x: x["s"])
    spoken = _spoken(ws)
    gaps = [b["s"] - a["e"] for a, b in zip(ws, ws[1:])]
    max_gap = max(gaps, default=duration)
    keep = keep_segments(ws, duration, params)
    final_s = kept_duration(keep, duration)
    q = Quality(raw_speech=spoken / max(0.1, duration), speech=spoken / max(0.1, final_s), max_gap=max_gap,
                final_s=final_s)
    if q.raw_speech < MIN_RAW_SPEECH:
        q.reject = f"só {100 * q.raw_speech:.0f}% do corte tem fala"
    elif params is None and max_gap > MAX_GAP_NO_CUT:
        q.reject = f"silêncio de {max_gap:.1f}s no meio (ligue a remoção de silêncios)"
    elif q.speech < MIN_SPEECH:
        q.reject = f"só {100 * q.speech:.0f}% de fala no vídeo final (mínimo {100 * MIN_SPEECH:.0f}%)"
    elif final_s < min_final_s:
        q.reject = f"sem os silêncios sobram só {final_s:.0f}s de conteúdo"

    weak = weak_opening(ws)
    if weak:
        q.penalty += WEAK_OPEN_PENALTY
        q.alerts.append(f"abertura fraca: “{weak}”")
    contra = contradicted_hook(ws)
    if contra:
        q.penalty += CONTRA_PENALTY
        q.alerts.append(f"gancho desmentido: “{contra}”")
    if params is None:
        early = [g for a, g in zip(ws, gaps) if a["e"] < 5.0 and g > EARLY_GAP_S]
        if early:
            q.penalty += EARLY_GAP_PENALTY
            q.alerts.append(f"silêncio de {max(early):.1f}s nos primeiros segundos")
    return q


def better_start(words: list[dict], sentence_starts: list[int], max_shift: float = 6.0) -> int | None:
    """Índice (em `words`, tempo relativo) do início de frase que pula uma abertura fraca, ou None."""
    weak = weak_opening(words)
    if not weak:
        return None
    for i in sentence_starts:
        if 0 < words[i]["s"] <= max_shift and not weak_opening([{**w, "s": w["s"] - words[i]["s"]}
                                                                 for w in words[i:]]):
            return i
    return None


# --- layout da live mudando no começo -----------------------------------------------------
def _main_faces(frame: list) -> list[tuple[float, float, float]]:
    return [(f[0], f[1], f[2] * f[3]) for f in frame or [] if len(f) >= 4]


def unstable_opening(faces: dict, start: float, end: float, window: float = 2.0, max_dist: float = 0.06) -> float:
    """Segundos do começo do corte em que a webcam está fora do lugar em que fica no resto do corte
    (a live trocou de layout bem no começo). 0 se o começo está ok ou não dá para saber.

    `faces` é o faces.json do projeto: {"fps", "frames": [[[cx, cy, w, h, ...], ...], ...]} normalizado."""
    fps = float(faces.get("fps") or 0)
    frames = faces.get("frames") or []
    if fps <= 0 or not frames:
        return 0.0
    i0, i1, iw = int(start * fps), min(len(frames), int(end * fps)), int((start + window) * fps)
    if i1 - iw < 3 * fps:
        return 0.0
    # posição "normal" da webcam: a célula de grade mais frequente no resto do corte
    cells: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    for fr in frames[iw:i1]:
        for cx, cy, area in _main_faces(fr):
            cells.setdefault((round(cx / 0.05), round(cy / 0.05)), []).append((cx, cy, area))
    if not cells:
        return 0.0
    best = max(cells.values(), key=len)
    if len(best) < 0.5 * (i1 - iw):
        return 0.0  # rosto não fica parado no resto do corte: não há "lugar normal" para comparar
    rx = sorted(c[0] for c in best)[len(best) // 2]
    ry = sorted(c[1] for c in best)[len(best) // 2]
    ra = sorted(c[2] for c in best)[len(best) // 2]

    def matches(fr: list) -> bool:
        return any(abs(cx - rx) <= max_dist and abs(cy - ry) <= max_dist and 0.5 <= area / max(ra, 1e-6) <= 2.0
                   for cx, cy, area in _main_faces(fr))

    last_bad, bad = -1, 0
    for i in range(i0, min(iw, len(frames))):
        fr = frames[i]
        if fr and not matches(fr):  # tem rosto, mas não onde a webcam fica (sem rosto = olhou para baixo)
            last_bad, bad = i, bad + 1
    if bad < 2:
        return 0.0
    return round(max(0.0, (last_bad + 1) / fps - start), 3)
