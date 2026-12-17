# -*- coding: utf-8 -*-
"""На кого смотрит камера в каждую минуту.

Оператор часто водит камеру с гостя на гостя. Роли «V3 — Далер» тогда мало: нужно знать, кто в кадре именно сейчас.
  1. Берём с камеры редкие мелкие кадры. Пока камера стоит, они почти одинаковы; перевели — картина другая.
     Так запись распадается на спокойные отрезки.
  2. В каждом отрезке находим места, где каждый из людей говорит один, и смотрим, у кого в такт шевелятся губы.
     Когда в кадре говорящий, движение в 5–20 раз сильнее, чем у молчащего, — спутать трудно.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from . import faces, media
from .timeline import Timeline
from .voice import RATE, smooth

SAME = 0.08                                 # на столько могут отличаться кадры неподвижной камеры
LOUD = 0.0045                               # губы говорящего двигаются не слабее
Span = Tuple[float, float, int]             # начало, конец, человек (-1 — неизвестно кто, -2 — камеру переводят)


def signature(rgb: np.ndarray) -> np.ndarray:
    """Картина кадра: цвет без яркости и светотень крупными пятнами. Говорящий её почти не меняет."""
    h, w = rgb.shape[0] // 9 * 9, rgb.shape[1] // 16 * 16
    g = rgb[:h, :w].astype(np.float32).reshape(9, h // 9, 16, w // 16, 3).mean((1, 3))
    return np.concatenate([(g / (g.sum(-1, keepdims=True) + 30) * 3).ravel(), (g.mean(-1) / (g.mean() + 10) * 0.35).ravel()])


def _far(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.sqrt(((a - b) ** 2).mean()))


def sample(tl: Timeline, cam: int, times, cancel=None, progress: Optional[Callable[[float], None]] = None) -> Dict[float, np.ndarray]:
    """{секунда таймлайна: картина кадра}."""
    tr, by = tl.vtrack(cam), {}
    for t in times:
        s = faces.source_at(tr, t)
        if s:
            by.setdefault(s[0], {})[round(s[1], 3)] = t
    res: Dict[float, np.ndarray] = {}
    for path, want in by.items():
        for x, rgb in media.pick_frames(path, sorted(want), 64, cancel, near=True):
            res[want[round(x, 3)]] = signature(rgb)
            if progress and len(res) % 8 == 0:
                progress(len(res) / max(1, len(times)))
    return res


def group(sig: Dict[float, np.ndarray]) -> Tuple[List[float], np.ndarray, List[np.ndarray]]:
    ts = sorted(sig)
    F, cen, lab = [sig[t] for t in ts], [], np.zeros(len(ts), int)
    for i, f in enumerate(F):
        d = [_far(f, c) for c in cen]
        if d and min(d) < SAME:
            j = int(np.argmin(d))
            cen[j] = cen[j] + (f - cen[j]) / ((lab[:i] == j).sum() + 1)
        else:
            j = len(cen)
            cen.append(f.copy())
        lab[i] = j
    X = np.stack(F)
    for _ in range(4):
        lab = np.stack([((X - c) ** 2).mean(1) for c in cen]).argmin(0)
        cen = [X[lab == j].mean(0) if (lab == j).any() else c for j, c in enumerate(cen)]
    return ts, lab, cen


def blocks(tl: Timeline, cam: int, ts: List[float], lab: np.ndarray) -> List[Tuple[float, float, int]]:
    """Отрезки, где камера стоит: (начало, конец, номер картины)."""
    cover = [(a / tl.fps, b / tl.fps) for a, b in tl.vtrack(cam).coverage()]
    res: List[Tuple[float, float, int]] = []
    for i, t in enumerate(ts):
        if res and res[-1][2] == lab[i] and not any(res[-1][1] < b <= t for _, b in cover):
            res[-1] = (res[-1][0], t, int(lab[i]))
        else:
            res.append((t, t, int(lab[i])))
    out = []
    for a, b, j in res:                                           # до краёв самой записи
        s = next(((x, y) for x, y in cover if x <= a < y), (a, b))
        i, k = ts.index(a), ts.index(b)
        a = s[0] if i == 0 or ts[i - 1] < s[0] else a
        b = s[1] if k == len(ts) - 1 or ts[k + 1] >= s[1] else b
        out.append((a, b, j))
    return out


def _solo(on: np.ndarray, a: float, b: float, k: int, want: int, length: float) -> List[float]:
    x = on[:, int(a * RATE):int(b * RATE)]
    n = int(length * RATE)
    if x.shape[1] <= n:
        return []
    other = np.delete(x, k, axis=0).any(axis=0)
    c = np.concatenate([[0], np.cumsum(np.where(other, -2.0, x[k]))])
    s, res = (c[n:] - c[:-n]) / n, []
    for _ in range(want):
        i = int(s.argmax())
        if s[i] < 0.5:
            break
        res.append(a + i / RATE)
        s[max(0, i - 5 * n):i + 5 * n] = -9
    return res


def lips(tl: Timeline, cam: int, t: float, length: float = 4.0, cancel=None) -> Optional[float]:
    """Насколько шевелятся губы главного лица в эти секунды."""
    src = faces.source_at(tl.vtrack(cam), t)
    if not src:
        return None
    lm, m = faces.Landmarker(2, True), []
    try:
        for ts, rgb in media.read_frames(src[0], src[1], length * src[2], 12.5, 480, cancel=cancel, light=True):
            f = lm(rgb, int(ts * 1000))
            if f:
                m.append(max(f[0]["mouth"], 0.25 * f[0].get("jaw", 0)))
    finally:
        lm.close()
    if len(m) < 20:
        return None
    x = np.array(m)
    return float(np.sqrt(np.mean((x - smooth(x, 9)) ** 2)))


def verdict(score: Dict[int, float]) -> int:
    """Кто в кадре: чьи губы двигаются и заметно сильнее остальных."""
    if not score:
        return -1
    k = max(score, key=lambda q: score[q])
    rest = max([x for q, x in score.items() if q != k] or [0.0])
    return k if score[k] >= LOUD and score[k] >= 1.35 * rest else -1


def track(tl: Timeline, cam: int, on: np.ndarray, progress: Optional[Callable[[float], None]] = None, cancel=None,
          only: Optional[int] = None) -> List[Span]:
    """Кто в кадре этой камеры и когда. only — кого на ней уже узнали: если камера неподвижна, дальше можно не смотреть."""
    K, say = on.shape[0], progress or (lambda p: None)
    cover = [(a / tl.fps, b / tl.fps) for a, b in tl.vtrack(cam).coverage()]
    total = sum(b - a for a, b in cover)

    def grid(step):
        return [float(t) for a, b in cover for t in np.arange(a + min(0.5, (b - a) / 3), b - 0.2, step)]
    heard: List[Tuple[float, int, float]] = []                     # (секунда, чей голос, движение губ) — меряем один раз

    def who(bl, lo, hi) -> Dict[int, Dict[int, List[float]]]:
        """Губы по отрезкам. Что уже меряли, берём готовым."""
        def sort():
            res: Dict[int, Dict[int, List[float]]] = {}
            for t, k, x in heard:
                j = next((j for a, b, j in bl if a <= t and t + 4 <= b + 0.5), None)
                if j is not None:
                    res.setdefault(j, {}).setdefault(k, []).append(x)
            return res
        have, jobs, seen = sort(), [], {}
        for a, b, j in sorted(bl, key=lambda q: q[0] - q[1]):
            if b - a < 12 or j in have or seen.get(j, 0) >= 2:
                continue
            seen[j] = seen.get(j, 0) + 1
            jobs += [(k, t) for k in range(K) for t in _solo(on, a, b, k, 2, 4.0)]
        done, lock = [0], threading.Lock()

        def one(q):
            if cancel is not None and cancel.is_set():
                raise media.Cancelled()
            x = lips(tl, cam, q[1], cancel=cancel)
            with lock:
                done[0] += 1
                say(lo + (hi - lo) * done[0] / len(jobs))
            return q, x
        with ThreadPoolExecutor(max_workers=faces.threads()) as ex:
            for (k, t), x in ex.map(one, jobs):
                if x is not None:
                    heard.append((t, k, x))
        return sort()

    def names(known, cen) -> Dict[int, int]:
        name = {j: verdict({k: float(np.mean(x)) for k, x in s.items()}) for j, s in known.items()}
        sure = {j: k for j, k in name.items() if k >= 0}
        for j in range(len(cen)):                                 # картина без ответа, но почти как известная
            if name.get(j, -1) < 0 and sure:
                near = min(sure, key=lambda q: _far(cen[q], cen[j]))
                quiet = {k for k, x in known.get(j, {}).items() if np.mean(x) < 0.5 * LOUD}  # этот молчал в кадре, пока звучал его голос
                if _far(cen[near], cen[j]) < 1.5 * SAME and sure[near] not in quiet:
                    name[j] = sure[near]
        return name

    look = sample(tl, cam, grid(max(6.0, total / 24)), cancel, lambda p: say(0.15 * p))
    if len(look) >= 8 and only is not None and np.bincount(group(look)[1]).max() >= len(look) - 1:
        return [(a, b, only) for a, b in cover]                   # камера стоит как вкопанная, а кто на ней — уже знаем
    step = max(6.0, total / 220)
    sig = sample(tl, cam, grid(step), cancel, lambda p: say(0.15 + 0.25 * p))
    if len(sig) < 2:
        return []
    ts, lab, cen = group(sig)
    bl = blocks(tl, cam, ts, lab)
    name = names(who(bl, 0.4, 0.75), cen)
    alien = any(name.get(j, -1) < 0 and all(_far(cen[j], cen[q]) > 1.5 * SAME for q, k in name.items() if k >= 0) for j in set(lab.tolist()))
    if len({k for k in name.values() if k >= 0}) > 1 or alien:    # камеру водят: точнее находим переводы — делением пополам
        for n in range(5):
            mid = [(a + b) / 2 for a, b, x, y in zip(ts, ts[1:], lab, lab[1:]) if x != y and 1.5 < b - a < 2 * step]
            if not mid or len(mid) > 300:
                break
            sig.update(sample(tl, cam, mid, cancel))
            ts, lab, cen = group(sig)
            say(0.75 + 0.03 * n)
        bl = blocks(tl, cam, ts, lab)
        name = names(who(bl, 0.9, 1.0), cen)
    res: List[Span] = []
    for a, b, j in bl:
        k = name.get(j, -1)
        if k < 0 and b - a < 6:
            k = -2
        if res and a - res[-1][1] > 0.1 and any(x <= res[-1][1] and a <= y for x, y in cover):
            if res[-1][2] == k:
                res[-1] = (res[-1][0], b, k)
                continue
            res.append((res[-1][1], a, -2))                       # между двумя картинами — перевод
        res.append((a, b, k))
    out: List[Span] = []
    for i, (a, b, k) in enumerate(res):                           # мелькнуло и вернулось к тому же человеку — качнули кадр
        if k == -2 and b - a < 9 and out and out[-1][2] >= 0:
            nxt = next((q for q in res[i + 1:] if q[2] != -2), None)
            if nxt and nxt[2] == out[-1][2] and nxt[0] - out[-1][1] < 9 and nxt[0] - a < 9:
                k = out[-1][2]
        if out and out[-1][2] == k and a - out[-1][1] < 0.2:
            out[-1] = (out[-1][0], b, k)
        else:
            out.append((a, b, k))
    return [(round(a, 2), round(b, 2), k) for a, b, k in out]


def people(spans: List[Span], least: float = 8.0) -> Dict[int, float]:
    """Сколько секунд в кадре каждый."""
    res: Dict[int, float] = {}
    for a, b, k in spans:
        if k >= 0:
            res[k] = res.get(k, 0.0) + b - a
    return {k: x for k, x in res.items() if x >= least}


def focus(spans: List[Span], n: int) -> np.ndarray:
    res = np.full(n, -1, np.int16)
    for a, b, k in spans:
        res[int(a * RATE):int(b * RATE)] = k
    return res
