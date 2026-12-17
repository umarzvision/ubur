# -*- coding: utf-8 -*-
"""Кто и когда говорит.

Микрофоны слышат всех сразу, поэтому «кто громче» ошибается: у тихого гостя в петличке ведущий звучит громче, чем он сам.
Здесь иначе:
  1. Пока человек говорит один, РАЗНИЦА уровней между микрофонами постоянна — она зависит от того, где он сидит, а не от
     того, громко ли говорит. Эти «отпечатки» находятся сами.
  2. По уверенным местам программа заучивает ещё и тембр каждого голоса и перепроверяет себя: отпечаток + тембр вместе.
     Поэтому работает даже звук камер, где все микрофоны слышат всех почти одинаково.
  3. Из отпечатков складывается матрица пролазов, и смесь раскладывается обратно на голоса — так видны наложения.
"""
from __future__ import annotations

import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import media
from .timeline import ATrack, Timeline

RATE = 50                                  # отсчётов анализа в секунду (шаг 20 мс)
SR = 16000
HOP = SR // RATE
WIN = 2 * HOP
EDGES = (100, 200, 300, 450, 650, 900, 1250, 1750, 2500, 3500, 5000, 7500)
BANDS = len(EDGES) - 1
FLOOR = -110.0


# ---------------------------------------------------------------------------------- уровни по полосам
def _bands_of(blocks, n_ch: int) -> np.ndarray:
    """Поток кусков (каналы, сэмплы) → (каналы, T, BANDS) в дБ."""
    win = np.hanning(WIN).astype(np.float32)
    f = np.fft.rfftfreq(WIN, 1.0 / SR)
    sel = [np.where((f >= a) & (f < b))[0] for a, b in zip(EDGES[:-1], EDGES[1:])]
    lo, hi = [int(s[0]) for s in sel], int(sel[-1][-1]) + 1
    norm = 1.0 / float((win ** 2).sum()) / WIN
    buf = np.zeros((n_ch, (WIN - HOP) // 2), np.float32)
    out: List[np.ndarray] = []

    def spec(x: np.ndarray, n: int) -> np.ndarray:
        fr = np.lib.stride_tricks.sliding_window_view(x, WIN, axis=1)[:, :n * HOP:HOP]
        s = np.fft.rfft(fr * win, axis=2)
        p = (s.real ** 2 + s.imag ** 2)[:, :, :hi]
        return np.add.reduceat(p, lo, axis=2).astype(np.float32) * norm

    for x in blocks:
        buf = np.concatenate([buf, np.nan_to_num(x)], axis=1) if buf.shape[1] else np.nan_to_num(x)
        n = (buf.shape[1] - WIN) // HOP + 1
        if n > 0:
            out.append(spec(buf, n))
            buf = buf[:, n * HOP:]
    if buf.shape[1] > HOP // 2:
        out.append(spec(np.pad(buf, ((0, 0), (0, WIN - min(WIN, buf.shape[1]))))[:, :WIN], 1))
    if not out:
        return np.full((n_ch, 0, BANDS), FLOOR, np.float32)
    return np.maximum(10 * np.log10(np.concatenate(out, axis=1) + 1e-12), FLOOR).astype(np.float32)


def file_bands(path: str, channels: Sequence[int], a: float, b: float, cancel=None) -> Tuple[float, Dict[int, np.ndarray]]:
    """Уровни каналов файла на отрезке [a, b] секунд. Возвращает (начало, {канал: (T, BANDS)}). Кэшируется на диске."""
    channels = sorted(set(channels))
    a, b = max(0.0, math.floor(a / 10) * 10.0), math.ceil(b / 10) * 10.0
    cp = media.cache_path("sound", media.file_key(path), channels, "v1")
    got = media.load_npz(cp)
    if got is not None and float(got["a"]) <= a + 0.01 and float(got["b"]) >= b - 0.01:
        return float(got["a"]), {c: got["x"][k].astype(np.float32) for k, c in enumerate(channels)}
    if got is not None:
        a, b = min(a, float(got["a"])), max(b, float(got["b"]))
    x = _bands_of(media.read_audio(path, a, b - a, SR, channels, cancel), len(channels))
    media.save_npz(cp, a=np.float64(a), b=np.float64(b), x=x.astype(np.float16))
    return a, {c: x[k] for k, c in enumerate(channels)}


def timeline_bands(tl: Timeline, ids: Sequence[str], progress: Optional[Callable[[str, float], None]] = None,
                   cancel: Optional[threading.Event] = None) -> Dict[str, np.ndarray]:
    """Уровни дорожек на таймлайне: {id: (T, BANDS)}, NaN — клипа нет."""
    T = int(math.ceil(tl.duration * RATE)) + 1
    tracks = [t for t in tl.audio if t.id in set(ids)]
    need: Dict[str, dict] = {}
    for t in tracks:
        for c in t.clips:
            if c.enabled and c.path and os.path.isfile(c.path):
                n = need.setdefault(c.path, {"ch": set(), "a": 1e12, "b": 0.0, "clips": []})
                n["ch"].add(c.channel - 1)
                n["a"], n["b"] = min(n["a"], c.src0), max(n["b"], c.src1)
                n["clips"].append((t.id, c))
    if not need:
        raise media.MediaError("На выбранных звуковых дорожках нет доступных файлов. Проверьте, подключён ли диск с материалом.")
    res = {t.id: np.full((T, BANDS), np.nan, np.float32) for t in tracks}
    done, lock = [0.0], threading.Lock()
    total = sum(n["b"] - n["a"] for n in need.values()) or 1.0

    def work(item):
        path, n = item
        a, x = file_bands(path, sorted(n["ch"]), n["a"], n["b"], cancel)
        with lock:
            done[0] += n["b"] - n["a"]
            if progress:
                progress(f"Слушаю {os.path.basename(path)}", done[0] / total)
        return path, a, x

    with ThreadPoolExecutor(max_workers=3) as ex:
        for path, a, x in ex.map(work, sorted(need.items(), key=lambda kv: kv[1]["a"] - kv[1]["b"])):
            for tid, c in need[path]["clips"]:
                i0, i1 = int(round(c.t0 * RATE)), min(T, int(round(c.t1 * RATE)))
                src = x[c.channel - 1]
                idx = np.round((c.src0 - a + (np.arange(i1 - i0) / RATE) * c.speed) * RATE).astype(np.int64)
                ok = (idx >= 0) & (idx < len(src))
                part = np.full((i1 - i0, BANDS), FLOOR, np.float32)
                part[ok] = src[idx[ok]]
                res[tid][i0:i1] = part
    return res


# ---------------------------------------------------------------------------------- мелочи
def smooth(x: np.ndarray, k: int) -> np.ndarray:
    """Скользящее среднее по оси 0 (края — честно, по доступным отсчётам)."""
    k = int(k)
    if k <= 1 or len(x) < 2:
        return x.copy()
    h = k // 2
    c = np.cumsum(np.concatenate([np.zeros((1,) + x.shape[1:]), x.astype(np.float64)]), axis=0)
    i = np.arange(len(x))
    a, b = np.maximum(0, i - h), np.minimum(len(x), i + k - h)
    return (c[b] - c[a]) / (b - a).reshape((-1,) + (1,) * (x.ndim - 1))


def runs(mask: np.ndarray) -> np.ndarray:
    """Отрезки [a, b), где mask истинна."""
    m = np.concatenate([[False], np.asarray(mask, bool), [False]])
    d = np.flatnonzero(m[1:] != m[:-1])
    return d.reshape(-1, 2)


def tidy(mask: np.ndarray, gap: int, least: int) -> np.ndarray:
    """Закрыть паузы короче gap, выбросить всплески короче least."""
    m = np.array(mask, bool)
    for a, b in runs(~m):
        if b - a < gap and a > 0 and b < len(m):
            m[a:b] = True
    for a, b in runs(m):
        if b - a < least:
            m[a:b] = False
    return m


def _noise(x: np.ndarray, win_s: float = 24.0, step_s: float = 2.0, q: float = 10) -> np.ndarray:
    """Шумовой фон по полосам: нижний перцентиль в скользящем окне — следит за машиной, кондиционером, залом."""
    T, B = x.shape
    ok = ~np.isnan(x[:, 0])
    if not ok.any():
        return np.full((T, B), FLOOR, np.float32)
    n, st = int(win_s * RATE), int(step_s * RATE)
    centers = np.arange(0, T + st, st)
    rows = np.full((len(centers), B), np.nan)
    glob = np.percentile(x[ok], q, axis=0)
    for k, c in enumerate(centers):
        w = x[max(0, c - n // 2):c + n // 2]
        w = w[~np.isnan(w[:, 0])]
        if len(w) >= 3 * RATE:
            rows[k] = np.percentile(w, q, axis=0)
    for b in range(B):
        v = rows[:, b]
        good = ~np.isnan(v)
        rows[:, b] = np.interp(centers, centers[good], v[good]) if good.any() else glob[b]
    # в окне мог не попасться ни один момент тишины — фон не бывает намного выше общего
    rows = np.minimum(rows, np.percentile(x[ok], 45, axis=0))
    t = np.arange(T)
    return np.stack([np.interp(t, centers, rows[:, b]) for b in range(B)], axis=1).astype(np.float32)


# ---------------------------------------------------------------------------------- голоса
@dataclass
class Voices:
    ids: List[str]                          # дорожка-владелец каждого голоса
    p: np.ndarray                           # (N, T) вероятность речи
    on: np.ndarray                          # (N, T) речь: паузы между словами закрыты
    level: np.ndarray                       # (N, T) громкость голоса относительно его обычной, дБ
    quiet: np.ndarray                       # (T,) пауза ли сейчас, 0..1 — места для склеек
    valid: np.ndarray                       # (T,) есть ли вообще звук
    bleed: np.ndarray                       # (N, N) пролаз голоса j в микрофон i, дБ
    notes: List[str] = field(default_factory=list)

    @property
    def n(self) -> int:
        return self.p.shape[0]


def _weights(x: np.ndarray, noise: np.ndarray) -> np.ndarray:
    """Полосы, где речь действительно выше шума (в машине низ бесполезен)."""
    snr = np.nanpercentile(x - noise, 92, axis=0)
    w = np.clip((snr - 5.0) / 12.0, 0.0, 1.0)
    base = np.array([0.15, 0.5, 1, 1, 1, 1, 1, 1, 1, 0.8, 0.4][:BANDS])
    w = w * base
    return w if w.sum() > 0.3 else base


def _who(X: np.ndarray, noise: np.ndarray, first: np.ndarray, loud: np.ndarray, K: int, timbre: bool = True,
         rounds: int = 10) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Чей голос главный в каждый момент: самообучение на отпечатках и тембре + сглаживание по времени (Витерби).
    Возвращает (метки, запас уверенности (K, T), различимость пар голосов (K, K))."""
    M, T, B = X.shape
    k = 15                                                       # 0.3 с
    Xp = np.power(10.0, X / 10.0)
    ref = np.maximum(10 * np.log10(np.stack([smooth(Xp[i], k) for i in range(M)]) + 1e-12), noise + 1.0)
    parts = []
    if M > 1:
        parts.append((ref - ref.mean(axis=0)).transpose(1, 0, 2).reshape(T, -1))
    if timbre or M == 1:
        mix = 10 * np.log10(smooth(sum(Xp[i] / (np.percentile(Xp[i].sum(axis=1), 95) + 1e-12) for i in range(M)), k) + 1e-12)
        parts.append(mix - mix.mean(axis=1, keepdims=True))
    F = np.concatenate(parts, axis=1).astype(np.float32)
    lab = np.where(loud, first, -1)
    g = np.zeros((K, T))
    far = np.full((K, K), np.inf)
    for _ in range(rounds):
        idx = [np.flatnonzero(lab == c) for c in range(K)]
        if min(len(i) for i in idx) < RATE:
            break
        idx = [i[::max(1, len(i) // 30000)] for i in idx]
        mu = np.stack([F[i].mean(axis=0) for i in idx]).astype(np.float64)
        Sw = sum((F[i] - mu[c]).T @ (F[i] - mu[c]) / len(i) for c, i in enumerate(idx)) / K
        Sw += np.eye(F.shape[1]) * (0.02 * np.trace(Sw) / F.shape[1] + 0.1)
        iS = np.linalg.inv(Sw)
        g = np.stack([F @ (iS @ mu[c]) - 0.5 * mu[c] @ iS @ mu[c] for c in range(K)])
        g = np.clip(g - g.max(axis=0), -8, 0) * loud / (k * 0.55)
        far = np.array([[math.sqrt(max(0.0, (mu[a] - mu[b]) @ iS @ (mu[a] - mu[b]))) for b in range(K)] for a in range(K)])
        new = np.where(loud, _viterbi(g, 4.0), -1)
        changed = float((new != lab)[loud].mean()) if loud.any() else 0.0
        lab = new
        if changed < 0.002:
            break
    return lab, g, far


def _viterbi(ll: np.ndarray, penalty: float, dec: int = 5) -> np.ndarray:
    """Самая правдоподобная последовательность говорящих при штрафе за каждую смену. Шаг 0.1 с."""
    K, T = ll.shape
    n = T // dec
    if n < 2 or K < 2:
        return np.zeros(T, np.int16) if K < 2 else ll.argmax(axis=0)
    e = ll[:, :n * dec].reshape(K, n, dec).sum(axis=2).T.tolist()
    V, bp, R = list(e[0]), [], range(K)
    for t in range(1, n):
        b = max(R, key=V.__getitem__)
        sw, row, et = V[b] - penalty, e[t], []
        for c in R:
            if V[c] >= sw:
                et.append(c)
                V[c] += row[c]
            else:
                et.append(b)
                V[c] = sw + row[c]
        bp.append(et)
    c = max(R, key=V.__getitem__)
    out = [c]
    for et in reversed(bp):
        c = et[c]
        out.append(c)
    r = np.repeat(np.array(out[::-1], np.int16), dec)
    return np.concatenate([r, np.full(T - len(r), r[-1], np.int16)])


def _prints(V: np.ndarray, owners: Sequence[int]) -> np.ndarray:
    """Отпечатки голосов: типичная разница уровней между микрофонами, пока говорит владелец. (M, K)"""
    M, K = V.shape[0], len(owners)
    C = np.zeros((M, K))
    for k, o in enumerate(owners):
        C[:, k] = np.median(V[:, V[o] >= np.percentile(V[o], 95)], axis=1)
    for _ in range(12):
        d = ((V[:, :, None] - C[:, None, :]) ** 2).sum(axis=0)
        near, o = d.argmin(axis=1), np.sort(d, axis=1)
        clear = np.sqrt(o[:, 0]) < 0.62 * np.sqrt(o[:, 1] + 1e-9) if K > 1 else np.ones(len(d), bool)
        old = C.copy()
        for k in range(K):
            m = (near == k) & clear                              # наложения учёбе не помогают
            if m.sum() > 0.4 * RATE:
                C[:, k] = np.median(V[:, m], axis=1)
        if np.abs(C - old).max() < 0.05:
            break
    return C


def _lulls(loud: np.ndarray) -> np.ndarray:
    """Насколько тихо прямо сейчас по сравнению с соседней секундой — паузы между словами, даже если в комнате гулко."""
    x = smooth(np.maximum(loud, -3.0), 3)
    n, h = len(x), int(0.7 * RATE)
    y = smooth(x, 9)                                              # огибающая без случайных пиков
    pad = np.pad(y, (h, h), mode="edge")
    peak = np.lib.stride_tricks.sliding_window_view(pad, 2 * h + 1).max(axis=1)[:n] if n else y
    rel = np.clip((peak - x - 4.0) / 14.0, 0, 1)
    return np.maximum(rel, np.clip((7.0 - peak) / 4.0, 0, 1))


def separate(levels: Sequence[np.ndarray], sensitivity: float = 0.5, owners: Optional[Sequence[int]] = None) -> Voices:
    """levels: по массиву (T, BANDS) дБ на микрофон; owners: какому микрофону принадлежит каждый голос (по умолчанию — свой
    каждому). sensitivity 0..1 — насколько тихую речь ловить."""
    M, T = len(levels), levels[0].shape[0]
    owners = list(range(M)) if owners is None else list(owners)
    K = len(owners)
    X = np.stack(levels).astype(np.float32)                      # (M, T, B)
    has = ~np.isnan(X[:, :, 0])
    valid = has.any(axis=0)
    noise = np.stack([_noise(X[i]) for i in range(M)])
    X = np.where(has[:, :, None], X, noise)                       # микрофон выключен — «слышен только фон»
    w = np.stack([_weights(X[i][has[i]], noise[i][has[i]]) if has[i].sum() > RATE else np.ones(BANDS) for i in range(M)]).mean(axis=0)
    w = w / w.sum()

    def pw(a):                                                    # взвешенная мощность по полосам
        return np.power(10.0, a / 10.0) @ w
    P, Nz = pw(X), pw(noise) + 1e-12                              # (M, T)
    Ps = np.stack([smooth(P[i], 5) for i in range(M)])            # 100 мс
    L, Ln = 10 * np.log10(Ps + 1e-12), 10 * np.log10(Nz)
    snr = np.where(has, L - Ln, -60.0)
    best = snr.max(axis=0)
    thr = 4.5 - 4.0 * (sensitivity - 0.5)

    notes: List[str] = []
    G = np.eye(M)[:, owners]
    far = np.full((K, K), np.inf)
    lab = np.zeros(T, np.int16)
    if K > 1:
        V = np.maximum(L, Ln)
        V = V - V.mean(axis=0)
        fit = np.flatnonzero((best > 9) & has[owners].all(axis=0))
        if len(fit) < 3 * RATE:
            fit = np.flatnonzero(best > 9)
        if len(fit) > RATE:
            C = _prints(V[:, fit[::max(1, len(fit) // 60000)]], owners)
            first = ((V[:, :, None] - C[:, None, :]) ** 2).sum(axis=0).argmin(axis=1)
            lab, _, far = _who(X, noise, first, best > 8, K)
            for k, o in enumerate(owners):                        # пролазы — по уверенным местам
                m = (lab == k) & (snr[o] > 10)
                m = m if m.sum() > RATE else (first == k) & (best > 9)
                if m.sum() > 10:
                    G[:, k] = np.power(10.0, np.minimum(np.median(np.maximum(L, Ln)[:, m] - L[o, m], axis=1), 6.0) / 10.0)
                G[o, k] = 1.0

    # --- раскладываем смесь на голоса: P ≈ G·S + шум, S ≥ 0
    S = np.maximum(np.linalg.pinv(G) @ np.maximum(Ps - Nz, 0), 0.02 * np.maximum(Ps - Nz, 0)[owners] + 1e-12)
    g1 = G.sum(axis=0)[:, None]
    for _ in range(30 if K > 1 else 0):
        S *= (G.T @ (Ps / (G @ S + Nz))) / g1
    sharp = (P / (Ps + 1e-12))[owners]                            # форма во времени 20 мс — для точных начал фраз
    S1 = S * np.clip(sharp, 0.0, 4.0)
    Nown = Nz[owners]
    leak = np.stack([sum((G[owners[a], b] * S[b] for b in range(K) if b != a), np.zeros(T)) for a in range(K)])
    alone = 10 * np.log10(S1 + 1e-12) - 10 * np.log10(Nown + 1e-12)            # голос над шумом
    over = 10 * np.log10(S1 + 1e-12) - 10 * np.log10(Nown + 0.6 * leak + 1e-12)  # голос над шумом и пролазом
    SL = 10 * np.log10(S + 1e-12)

    p, on, level = np.zeros((K, T)), np.zeros((K, T), bool), np.full((K, T), -60.0)
    anyp = 1 / (1 + np.exp(-(smooth(np.max(np.where(has, 10 * np.log10(P + 1e-12) - Ln, -60), axis=0), 5) - thr) / 1.6))
    for a in range(K):
        o = owners[a]
        gap = min((-10 * math.log10(G[o, b] + 1e-9) for b in range(K) if b != a), default=99.0)   # насколько свой микрофон «свой»
        ov = smooth(over[a], 5)
        sure = (smooth(alone[a], 5) > thr + 4) & ((lab == a) | (K == 1))
        usual = np.percentile(SL[a][sure], 70) if sure.sum() > RATE else (SL[a].max() if K == 1 else -60 + SL[a].max())
        level[a] = np.maximum(SL[a] - usual, -60)
        hush = 1 / (1 + np.exp(-(level[a] + 24 + 8 * (sensitivity - 0.5)) / 2.0))   # намного тише обычного — не речь
        if K == 1:
            q = 1 / (1 + np.exp(-(ov - thr) / 1.6)) * hush
        else:
            mine = (lab == a).astype(float)
            main = anyp * np.where(lab == a, np.maximum(hush, 1 / (1 + np.exp(-(snr.max(axis=0) - 14) / 2))), 0)
            both = 1 / (1 + np.exp(-(ov - thr - 1.5 - 0.6 * max(0.0, 10 - gap)) / 1.4)) * hush * min(1.0, max(0.0, (gap - 4) / 3))
            q = np.maximum(main * mine, both * (lab != a) * (best > 6) + both * (lab < 0))
            q = np.maximum(q, 0)
        q[~has[o]] = 0 if M == K else q[~has[o]]
        p[a] = q
        hi, lo = q > 0.55, q > 0.25                                # гистерезис: начать трудно, продолжить легко
        m = np.zeros(T, bool)
        for x, y in runs(lo):
            if hi[x:y].any():
                m[x:y] = True
        on[a] = tidy(m, int(0.26 * RATE), int(0.12 * RATE))
    quiet = _lulls(np.max(np.where(has, 10 * np.log10(P + 1e-12) - Ln, -60), axis=0))
    v = Voices([], p, on, level, quiet, valid, 10 * np.log10(G + 1e-9), notes)
    v.main, v.far = lab, far                                       # type: ignore[attr-defined]
    return v


# ---------------------------------------------------------------------------------- кто из микрофонов «настоящий»
@dataclass
class MicRole:
    role: str                              # voice | same | room | silent
    voice: int = -1                        # номер голоса (для voice и same)
    speech: float = 0.0                    # сколько секунд говорит хозяин
    like: int = -1                         # чей дубль


def mic_roles(levels: Sequence[np.ndarray]) -> List[MicRole]:
    """Разобраться в микрофонах: у каждого ли свой человек, нет ли дублей, общего (зального) и пустых."""
    M, T = len(levels), levels[0].shape[0]
    res = [MicRole("silent") for _ in range(M)]
    X = np.stack(levels).astype(np.float32)
    has = ~np.isnan(X[:, :, 0])
    noise = np.stack([_noise(X[i]) for i in range(M)])
    X = np.where(has[:, :, None], X, noise)
    Lp = 10 * np.log10(np.stack([smooth(np.power(10.0, X[i, :, 1:] / 10).sum(axis=1), 15) for i in range(M)]) + 1e-12)
    Np = 10 * np.log10(np.power(10.0, noise[:, :, 1:] / 10).sum(axis=2) + 1e-12)
    snr = np.where(has, Lp - Np, -60)
    alive = [i for i in range(M) if np.percentile(snr[i], 97) > 10 and (snr[i] > 9).mean() > 0.005]
    if not alive:
        return res
    for i in alive:
        res[i].role = "voice"
        res[i].speech = float((snr[i] > 9).sum() / RATE)
    if len(alive) > 1:
        A = np.array(alive)
        fit = np.flatnonzero((snr[A].max(axis=0) > 12) & has[A].all(axis=0))
        if len(fit) < 4 * RATE:
            fit = np.flatnonzero(snr[A].max(axis=0) > 12)
        fit = fit[::max(1, len(fit) // 40000)]
        V = np.maximum(Lp, Np)[A][:, fit]
        V = V - V.mean(axis=0)
        live = list(range(len(alive)))                           # голоса-кандидаты, по одному на микрофон
        while len(live) > 1:
            C = _prints(V, live)
            d = np.sqrt(((V[:, :, None] - C[:, None, :]) ** 2).sum(axis=0))
            near = d.argmin(axis=1)
            share = np.array([(near == k).mean() for k in range(len(live))])
            # разброс внутри голоса — чтобы отличать двух людей от одного, который крутит головой
            spread = np.array([np.median(d[near == k, k]) if (near == k).any() else 9.0 for k in range(len(live))])
            gap = np.array([[np.sqrt(((C[:, a] - C[:, b]) ** 2).sum()) if a != b else 99.0 for b in range(len(live))] for a in range(len(live))])
            a, b = np.unravel_index(gap.argmin(), gap.shape)
            own = np.array([C[o, k] - np.max(np.delete(C[o], k)) if len(live) > 1 else 9 for k, o in enumerate(live)])
            # громче всего в «своём» микрофоне звучит хозяин; в зальном — кто угодно, только не «его» голос
            F = snr[A][:, fit]
            mine = np.array([(near[F[o] >= np.percentile(F[o], 75)] == k).mean() for k, o in enumerate(live)])
            if gap[a, b] < max(3.2, 1.25 * (spread[a] + spread[b])):
                q = [np.percentile(snr[A[live[x]]][fit], 90) + 6 * share[x] for x in (a, b)]
                lose, win = (a, b) if q[0] < q[1] else (b, a)
                o, w = A[live[lose]], A[live[win]]
                res[o].role, res[o].like = "same", int(w)
            elif share.min() < 0.015 or own.min() < 1.0 or mine.min() < 0.12:
                lose = int(mine.argmin() if mine.min() < 0.12 else own.argmin() if own.min() < 1.0 else share.argmin())
                res[A[live[lose]]].role = "room"
            else:
                for k, o in enumerate(live):
                    res[A[o]].speech = float(share[k] * (snr[A].max(axis=0) > 12).sum() / RATE)
                break
            live.pop(lose)
    n = 0
    for r in res:
        if r.role == "voice":
            r.voice, n = n, n + 1
    for r in res:
        k = r.like
        while k >= 0 and res[k].role == "same":
            k = res[k].like
        if r.role == "same":
            # дубль слышит всех в той же пропорции, что и оригинал; общий микрофон — каждого по-своему
            i = res.index(r)
            m = (snr[i] > 9) & (snr[k] > 9) if k >= 0 else np.zeros(T, bool)
            d = (Lp[i] - Lp[k])[m] if m.sum() > RATE else np.zeros(1)
            if k >= 0 and res[k].role == "voice" and np.percentile(d, 90) - np.percentile(d, 10) < 7.0:
                r.like, r.voice = k, res[k].voice
            else:
                r.role, r.like = "room", -1
    return res


def split_by_timbre(level: np.ndarray, K: int, seed: int = 1) -> np.ndarray:
    """Один микрофон на всех: чей голос звучит в каждый момент, по тембру. (T,) номера голосов с 0."""
    x = np.where(np.isnan(level), FLOOR, level).astype(np.float32)
    noise = _noise(level)
    T = len(x)
    pw = np.power(10.0, x / 10)
    L = 10 * np.log10(smooth(pw.sum(axis=1), 5) + 1e-12) - 10 * np.log10(np.power(10.0, noise / 10).sum(axis=1))
    loud = L > 9
    w = loud.astype(np.float64)[:, None]
    shape = np.maximum(x, noise) - np.maximum(x, noise).mean(axis=1, keepdims=True)
    F = smooth(shape * w, 75) / (smooth(w, 75) + 1e-3)            # 1.5 с: одна фраза — один голос
    idx = np.flatnonzero(loud)
    if len(idx) < 4 * RATE or K < 2:
        return np.zeros(T, np.int16)
    idx = idx[::max(1, len(idx) // 12000)]
    Z = (F[idx] - F[idx].mean(axis=0)) / (F[idx].std(axis=0) + 0.3)
    rng, best, lab0 = np.random.default_rng(seed), None, None
    for _ in range(12):
        c = [Z[rng.integers(len(Z))]]
        while len(c) < K:
            d = np.min([((Z - q) ** 2).sum(axis=1) for q in c], axis=0)
            c.append(Z[rng.choice(len(Z), p=d / d.sum())])
        c = np.array(c)
        for _ in range(25):
            d = ((Z[:, None] - c[None]) ** 2).sum(axis=2)
            lab = d.argmin(axis=1)
            c = np.array([Z[lab == k].mean(axis=0) if (lab == k).any() else Z[rng.integers(len(Z))] for k in range(K)])
        cost = float(d.min(axis=1).sum())
        if best is None or cost < best:
            best, lab0 = cost, c
    first = (((F - F[idx].mean(axis=0)) / (F[idx].std(axis=0) + 0.3))[:, None] - lab0[None]).__pow__(2).sum(axis=2).argmin(axis=1)
    lab, _, _ = _who(x[None], noise[None], first, loud, K)
    return np.where(lab < 0, first, lab).astype(np.int16)


def split_by_examples(level: np.ndarray, examples: Sequence[Tuple[float, float, int]], K: int, rounds: int = 4) -> np.ndarray:
    """То же, но с учителем: examples — (начало, конец, чей голос), где говорящего увидели по губам. (T,) номера голосов с 0."""
    x = np.where(np.isnan(level), FLOOR, level).astype(np.float32)
    noise, T = _noise(level), len(x)
    pw = np.power(10.0, x / 10)
    loud = 10 * np.log10(smooth(pw.sum(axis=1), 5) + 1e-12) - 10 * np.log10(np.power(10.0, noise / 10).sum(axis=1)) > 9
    k = 15
    m = np.maximum(10 * np.log10(smooth(pw, k) + 1e-12), noise + 1.0)
    F = (m - m.mean(axis=1, keepdims=True)).astype(np.float32)
    fixed = np.full(T, -1, np.int16)
    for a, b, c in examples:
        fixed[int(a * RATE):int(b * RATE)] = c
    fixed[~loud] = -1
    lab = fixed.copy()
    for r in range(rounds):
        idx = [np.flatnonzero(lab == c) for c in range(K)]
        if min(len(i) for i in idx) < RATE:
            break
        idx = [i[::max(1, len(i) // 30000)] for i in idx]
        mu = np.stack([F[i].mean(axis=0) for i in idx]).astype(np.float64)
        Sw = sum((F[i] - mu[c]).T @ (F[i] - mu[c]) / len(i) for c, i in enumerate(idx)) / K
        Sw += np.eye(F.shape[1]) * (0.05 * np.trace(Sw) / F.shape[1] + 0.1)
        iS = np.linalg.inv(Sw)
        g = np.stack([F @ (iS @ mu[c]) - 0.5 * mu[c] @ iS @ mu[c] for c in range(K)])
        g = np.clip(g - g.max(axis=0), -8, 0) * loud / (k * 0.55)
        for c in range(K):                                        # увиденное своими глазами не переучиваем
            g[:, fixed == c] = -1.0
            g[c, fixed == c] = 0.0
        lab = np.where(loud, _viterbi(g, 4.0), -1)
    else:
        r = rounds
    if r == 0:
        return split_by_timbre(level, K)
    return _viterbi(g, 4.0).astype(np.int16)
