# -*- coding: utf-8 -*-
"""Брак картинки и мимика: расфокус, толчок камеры, пересвет, нет лица, закрытые глаза, отвернулся; улыбки слушателя."""
from __future__ import annotations

import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import faces, media
from .timeline import Timeline
from .voice import RATE, runs, smooth

FOCUS = (1, 2, 4)                                                  # во сколько раз уменьшаем кадр перед замером резкости
ROWS = ("sharp1", "sharp2", "sharp4", "shift", "expo", "face", "blink", "yaw", "expr")
WHY = {1: "не в фокусе", 2: "камера дёрнулась", 3: "пересвет или темно", 4: "нет лица", 5: "закрыты глаза", 6: "отвернулся"}


def _box(g: np.ndarray, f: int) -> np.ndarray:
    h, w = g.shape[0] // f * f, g.shape[1] // f * f
    return g[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3), dtype=np.float32)


def _sharp(g: np.ndarray) -> List[float]:
    """Резкость в трёх масштабах: энергия мелких деталей относительно контраста, за вычетом шума округления (логарифм)."""
    res = []
    for f in FOCUS:
        x = _box(g, f) if f > 1 else g
        if min(x.shape) < 6:
            res.append(res[-1] if res else -9.0)
            continue
        lap = -4 * x[1:-1, 1:-1] + x[:-2, 1:-1] + x[2:, 1:-1] + x[1:-1, :-2] + x[1:-1, 2:]
        n = 20.0 / 12 / f ** 2
        res.append(math.log(max(float(lap.var()) - n, 0.5 * n) / (float(x.var()) + 40.0)))
    return res


def _small(g: np.ndarray, w: int = 160) -> np.ndarray:
    return _box(g, max(1, g.shape[1] // w))


_wins: Dict[Tuple[int, int], np.ndarray] = {}


def _shift(a: np.ndarray, b: np.ndarray) -> float:
    """Сдвиг всего кадра (доля ширины): медиана по девяти блокам, чтобы жесты человека не считались тряской."""
    H, W = a.shape[0] // 3, a.shape[1] // 3
    if H < 8 or W < 8:
        return 0.0
    if (H, W) not in _wins:
        _wins[(H, W)] = np.outer(np.hanning(H), np.hanning(W)).astype(np.float32)
    win, vals = _wins[(H, W)], []
    for i in range(3):
        for j in range(3):
            p, q = a[i * H:(i + 1) * H, j * W:(j + 1) * W], b[i * H:(i + 1) * H, j * W:(j + 1) * W]
            if p.std() < 3 or q.std() < 3:
                continue                                          # гладкая стена ничего не скажет
            R = np.fft.rfft2((p - p.mean()) * win) * np.conj(np.fft.rfft2((q - q.mean()) * win))
            r = np.fft.irfft2(R / (np.abs(R) + 1e-6), s=(H, W))
            y, x = np.unravel_index(int(r.argmax()), r.shape)
            if r[y, x] < 0.14:
                continue                                          # совпадения нет (смаз, смена сцены) — это не сдвиг
            vals.append(math.hypot(min(x, W - x), min(y, H - y)) / a.shape[1])
    return float(np.median(vals)) if len(vals) >= 4 else 0.0


def _samples(path: str, a: float, b: float, cancel=None):
    """Примерно два кадра в секунду самым дешёвым для этого файла способом: (секунда файла, кадр)."""
    gap = media.key_gap(path)
    if gap <= 0.12:                                               # ProRes, All-I: каждый кадр опорный — перематываем
        for t, rgb in media.pick_frames(path, [float(x) for x in np.arange(a + 0.2, b, 1.5)], 960, cancel):
            yield t, rgb
        return
    if gap <= 2.6:
        last = -9.0
        for t, rgb in media.read_keys(path, a, b - a, 960, cancel):
            if t - last >= 0.4:
                last = t
                yield t, rgb
        return
    for t, rgb in media.read_frames(path, a, b - a, 1.0, 960, cancel=cancel):
        yield a + t, rgb


def analyze_file(path: str, a: float, b: float, want_faces: bool, progress: Optional[Callable[[float], None]] = None,
                 cancel=None) -> Dict[str, np.ndarray]:
    """Ряды по исходнику: t и ROWS. Кэшируется."""
    a, b = math.floor(a / 10) * 10.0, math.ceil(b / 10) * 10.0
    cp = media.cache_path("look", media.file_key(path), round(a), round(b), want_faces, "v6")
    got = media.load_npz(cp)
    if got is not None:
        return got
    lm = faces.Landmarker(3, True) if want_faces else None
    rows: List[List[float]] = []
    prev, n, nan = None, 0, float("nan")
    try:
        for t, rgb in _samples(path, a, b, cancel):
            g = (rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114).astype(np.float32)
            h, w = g.shape
            f = (lm(rgb, max(0, int((t - a) * 1000))) or [None])[0] if lm else None
            if f:
                x0, y0, x1, y1 = f["box"]
                foc = _sharp(g[y0:max(y0 + 8, y1), x0:max(x0 + 8, x1)])
            else:
                foc = _sharp(g[h // 4:3 * h // 4, w // 4:3 * w // 4])
            s = _small(g)
            sh = _shift(prev, s) if prev is not None and prev.shape == s.shape else 0.0
            prev = s
            m, clip = float(g.mean()) / 255, float(((g > 250) | (g < 5)).mean())
            expo = max(0.0, (0.07 - m) / 0.07, (m - 0.9) / 0.1, (clip - 0.35) / 0.4)
            rows.append([t, *foc, sh, min(1.0, expo), (1.0 if f else 0.0) if lm else nan, f.get("blink", nan) if f else nan,
                         f.get("yaw", nan) if f else nan, f.get("expr", 0.0) if f else (0.0 if lm else nan)])
            n += 1
            if progress and n % 20 == 0:
                progress(min(1.0, (t - a) / (b - a)))
    finally:
        if lm:
            lm.close()
    x = np.array(rows, np.float32) if rows else np.zeros((0, 1 + len(ROWS)), np.float32)
    res = {"t": x[:, 0], **{k: x[:, i + 1] for i, k in enumerate(ROWS)}}
    if len(rows):
        media.save_npz(cp, **res)
    return res


@dataclass
class Look:
    rows: Dict[str, np.ndarray]                # ряды на таймлайне, RATE в секунду; NaN — нет клипа
    faces: bool


def analyze(tl: Timeline, cams: Sequence[int], progress: Optional[Callable[[str, float], None]] = None,
            cancel=None) -> Dict[int, Look]:
    why = faces.available()
    if why and progress:
        progress("Лица не анализируются: " + why, 0.0)
    T = int(math.ceil(tl.duration * RATE)) + 1
    jobs = [(ci, c) for ci in cams for c in tl.vtrack(ci).clips if c.enabled and c.path and not c.still and os.path.isfile(c.path)]
    jobs.sort(key=lambda j: j[1].src0 - j[1].src1)                  # длинные — первыми, чтобы в конце не ждать один
    total = sum(c.src1 - c.src0 for _, c in jobs) or 1.0
    res = {ci: Look({k: np.full(T, np.nan, np.float32) for k in ROWS}, why is None) for ci in cams}
    part, lock = [0.0] * len(jobs), threading.Lock()

    def one(n: int) -> None:
        ci, c = jobs[n]

        def tick(x: float) -> None:
            part[n] = x * (c.src1 - c.src0)
            if progress:
                with lock:
                    progress(f"Смотрю картинку: {os.path.basename(c.path)}", sum(part) / total)
        tick(0.0)
        d = analyze_file(c.path, c.src0, c.src1, why is None, tick, cancel)
        tick(1.0)
        if not len(d["t"]):
            return
        i0, i1 = int(round(c.t0 * RATE)), min(T, int(round(c.t1 * RATE)))
        at = c.src0 + np.arange(i1 - i0) / RATE * c.speed
        idx = np.clip(np.searchsorted((d["t"][1:] + d["t"][:-1]) / 2, at), 0, len(d["t"]) - 1)      # ближайший замер
        for k in ROWS:
            res[ci].rows[k][i0:i1] = d[k][idx]
    # камеры смотрим одновременно: MediaPipe и ffmpeg работают вне Python и друг другу не мешают
    with ThreadPoolExecutor(max_workers=max(1, min(4, (os.cpu_count() or 2) // 2 + 1))) as ex:
        list(ex.map(one, range(len(jobs))))
    return res


def badness(lk: Look, close: bool, o: dict) -> Tuple[np.ndarray, np.ndarray]:
    """(брак 0..1, код причины) на таймлайне."""
    r = lk.rows
    T = len(r["shift"])
    ok = ~np.isnan(r["shift"])
    bad, why = np.zeros(T), np.zeros(T, np.int8)
    if not ok.any():
        return bad, why

    def put(x, code):
        nonlocal bad, why
        x = np.nan_to_num(np.clip(x, 0, 1))
        why = np.where((x > bad) & (x > 0.3), code, why)
        bad = np.maximum(bad, x)
    if o.get("focus", True):                                     # относительно обычной резкости этой же камеры
        for f in FOCUS:
            x = r[f"sharp{f}"]
            lo, norm = np.percentile(x[ok], [20, 65])
            thr = min(1.6, max(0.75, 4.0 * (norm - lo))) * (1.5 - o.get("focus_sens", 0.5))
            put((norm - smooth(np.where(ok, x, norm), 9) - thr) / (0.4 * thr) + 0.5, 1)
    if o.get("shake", True):
        sh = np.nan_to_num(r["shift"])
        usual = float(np.percentile(sh[ok], 60))
        thr = max(0.03 - 0.024 * o.get("shake_sens", 0.5), 3 * usual)
        put((smooth(np.maximum(sh, 0), int(0.6 * RATE)) - thr) / thr, 2)
    put(r["expo"], 3)
    if close and lk.faces:
        if o.get("need_face", True) and np.nanmean(r["face"][ok]) > 0.4:
            put((smooth(1.0 - np.nan_to_num(r["face"], nan=1.0), int(1.2 * RATE)) - 0.5) / 0.4, 4)
        if o.get("eyes", True):
            shut = np.nan_to_num(r["blink"]) > 0.55
            m = np.zeros(T)
            for a, b in runs(shut):
                if b - a >= 1.6 * RATE:                           # не моргание: закрыты на двух замерах подряд
                    m[a:b] = 0.85
            put(m, 5)
        if o.get("away", True) and (~np.isnan(r["yaw"])).any():
            dev = np.abs(np.nan_to_num(r["yaw"] - np.nanmedian(r["yaw"])))
            put((dev - 35) / 25 * 0.8, 6)
    m = bad > 0.5                                                # короткие всплески — не брак, а ошибка замера
    for a, b in runs(m):
        if b - a < 0.6 * RATE:
            bad[a:b] = 0.3
    bad[~ok] = 0
    return bad, why


def smiles(lk: Look, on: np.ndarray) -> List[Tuple[float, float, float]]:
    """Где молчащий человек в кадре заметно реагирует: (начало, конец, сила)."""
    if not lk.faces:
        return []
    x = np.nan_to_num(lk.rows["expr"])
    n = min(len(x), len(on))
    x, quiet = smooth(x[:n], int(0.8 * RATE)), ~on[:n]
    base = float(np.percentile(x[quiet], 50)) if quiet.any() else 0.0    # у кого-то улыбка — обычное лицо
    return [(a / RATE, b / RATE, float(x[a:b].max())) for a, b in runs((x > max(0.45, base + 0.22)) & quiet) if b - a >= 0.5 * RATE]
