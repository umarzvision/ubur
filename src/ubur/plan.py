# -*- coding: utf-8 -*-
"""План склеек — одним общим расчётом.

У каждой камеры в каждый момент есть «цена»: показывает ли она того, кто говорит, крупно или общим, есть ли в ней картинка,
не в расфокусе ли она. Склейка тоже стоит — мало в паузе, дорого посреди слова. Динамическим программированием находится
самый дешёвый монтаж на всю запись сразу, при соблюдении самого короткого и самого длинного плана. Поэтому решения не
спорят друг с другом: вставка сама попадает в паузу, общий план — туда, где перебивают, а чёрный кадр невозможен.
"""
from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field, asdict, fields
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .voice import RATE, Voices, runs, smooth

INF = 1e9


@dataclass
class Style:
    """Всё, что можно настроить в характере монтажа. Время — в секундах, *_amount — 0…1."""
    min_shot: float = 2.0
    max_shot: float = 12.0              # 0 — без ограничения
    cut_price: float = 1.0              # «инерция»: сколько секунд ошибки стоит одна склейка
    bore: float = 0.35                   # как быстро надоедает один и тот же план
    lead: float = 0.16                  # склейка раньше первого слова
    ignore_short: float = 0.9           # «ага», «да-да» короче этого план не перебивают
    wide_amount: float = 0.5            # любовь к общему плану
    reaction_amount: float = 0.45       # любовь к реакциям слушателя
    overlap_wide: bool = True           # говорят одновременно — общий
    overlap_min: float = 1.2
    silence_wide: float = 3.0           # пауза дольше — общий; 0 — нет
    open_wide: float = 3.0              # начать с общего; 0 — нет
    close_wide: float = 2.0
    zoom: float = 1.0                   # второй ракурс приближением (1.15 = 115 %); 1 — выключено
    zoom_price: float = 0.95            # насколько наезд хуже настоящей второй камеры
    variant: int = 1                    # другой вариант монтажа с тем же характером

    @classmethod
    def make(cls, d: Optional[dict]) -> "Style":
        s = cls()
        for f in fields(cls):
            if d and d.get(f.name) is not None:
                cur = getattr(s, f.name)
                try:
                    v = d[f.name]
                    v = bool(v) if isinstance(cur, bool) else (int(float(v)) if isinstance(cur, int) else float(v))
                    setattr(s, f.name, v)
                except (TypeError, ValueError):
                    pass
        return s

    def dict(self) -> dict:
        return asdict(self)


STYLES: Dict[str, dict] = {
    "calm": dict(min_shot=3.0, max_shot=22, cut_price=1.8, bore=0.25, lead=0.2, ignore_short=1.3, wide_amount=0.65, reaction_amount=0.15,
                 overlap_min=1.6, silence_wide=3.0, open_wide=4, close_wide=3),
    "normal": dict(min_shot=2.0, max_shot=18, cut_price=1.5, bore=0.3, lead=0.16, ignore_short=0.9, wide_amount=0.62, reaction_amount=0.2,
                   overlap_min=1.2, silence_wide=2.6, open_wide=3, close_wide=2),
    "lively": dict(min_shot=1.5, max_shot=8, cut_price=0.75, bore=0.45, lead=0.12, ignore_short=0.6, wide_amount=0.45, reaction_amount=0.55,
                   overlap_min=0.9, silence_wide=2.0, open_wide=2, close_wide=1.5),
    "reels": dict(min_shot=1.0, max_shot=5, cut_price=0.45, bore=0.6, lead=0.08, ignore_short=0.45, wide_amount=0.1, reaction_amount=0.35,
                  overlap_wide=False, silence_wide=0, open_wide=0, close_wide=0, zoom=1.15, zoom_price=0.0),
}


@dataclass
class Cam:
    index: int                          # номер видеодорожки
    sees: Tuple[int, ...]               # голоса в кадре (номера с 0)
    close: bool                         # крупный план (иначе общий)
    cover: Sequence[Tuple[float, float]] = ()   # где на этой камере есть картинка, с
    bad: Optional[np.ndarray] = None    # (T,) брак картинки 0..1
    focus: Optional[np.ndarray] = None  # (T,) кто в кадре прямо сейчас: -1 — неизвестно кто, -2 — камеру переводят
    roam: bool = False                  # оператор ведёт камеру за говорящим: в кадре один из sees, а не все сразу


@dataclass
class Event:
    """Подсказка умного режима: kind — wide | react | hold | cover | cut, who — чей кадр, w — сила 0..1."""
    t0: float
    t1: float
    kind: str
    who: int = -1
    w: float = 1.0
    label: str = ""


@dataclass
class Seg:
    t0: float
    t1: float
    cam: int
    kind: str                           # speech alt reaction wide overlap pause open close cover
    who: int = -1
    zoom: float = 1.0


@dataclass
class _State:
    cam: Cam
    mode: str                           # close | wide | react
    zoom: float
    lo: float                           # короче нельзя
    hi: float                           # длиннее нельзя
    ease: float                         # до этой длины план не надоедает…
    bore: float                         # …а дальше каждая секунда чего-то стоит


# ---------------------------------------------------------------------------------- разговор
@dataclass
class Talk:
    turn: np.ndarray                    # (K, T) — человек держит слово
    holder: np.ndarray                  # (T,) у кого слово (-1 — ни у кого)
    both: np.ndarray                    # (T,) говорят одновременно, и надолго
    silent: np.ndarray                  # (T,) долгая тишина
    short: List[Tuple[int, int, int, bool]]   # короткие реплики (голос, a, b, одиночная)
    starts: List[Tuple[int, int]]       # (отсчёт, голос) — начало реплики с учётом упреждения


def read_talk(v: Voices, st: Style) -> Talk:
    K, T = v.on.shape
    lead, ign = int(round(st.lead * RATE)), st.ignore_short * RATE
    turn = np.zeros((K, T), bool)
    short: List[Tuple[int, int, int, bool]] = []
    starts = []
    anyone = v.on.any(axis=0)
    for k in range(K):
        on = v.on[k].copy()
        others = np.delete(v.on, k, axis=0).any(axis=0) if K > 1 else np.zeros(T, bool)
        for a, b in runs(~on):                                  # паузы внутри реплики, пока никто не вклинился
            if a > 0 and b < T and b - a < 1.6 * RATE and others[a:b].mean() < 0.25:
                on[a:b] = True
        for a, b in runs(on):
            talk = v.on[k][a:b].sum()
            if talk < ign:
                short.append((k, int(a), int(b), bool(others[a:b].mean() < 0.4)))
                continue
            a0 = max(0, a - lead)
            turn[k, a0:b] = True
            starts.append((int(a0), k))
    n = turn.sum(axis=0)
    holder = np.full(T, -1, np.int16)
    cur = -1
    change = np.flatnonzero(np.diff(np.concatenate([[-1], (turn * (1 << np.arange(K))[:, None]).sum(axis=0)])) != 0)
    for a, b in zip(change, list(change[1:]) + [T]):
        act = np.flatnonzero(turn[:, a])
        if len(act) == 1:
            cur = int(act[0])
        elif len(act) > 1 and cur not in act:
            cur = int(act[0])
        holder[a:b] = cur
    first = int(np.argmax(holder >= 0)) if (holder >= 0).any() else 0
    if len(starts):
        holder[:first] = holder[first]
    both = np.zeros(T, bool)
    for a, b in runs(n >= 2):
        if b - a >= st.overlap_min * RATE:
            both[a:b] = True
    silent = np.zeros(T, bool)
    if st.silence_wide > 0:
        for a, b in runs(~anyone & v.valid):
            if b - a >= st.silence_wide * RATE:
                silent[a + int(0.5 * RATE):b - lead] = True
    starts.sort()
    return Talk(turn, holder, both, silent, short, starts)


# ---------------------------------------------------------------------------------- цены
def _price(cams: List[Cam], v: Voices, tk: Talk, st: Style, events: Sequence[Event]) -> Tuple[List[_State], np.ndarray]:
    K, T = v.on.shape
    rng = np.random.default_rng(st.variant)
    hold, both, silent = tk.holder, tk.both, tk.silent
    w = st.wide_amount
    W = 0.80 - 0.65 * w - 1.0 * max(0.0, w - 0.5)                # цена общего плана, пока говорит один
    R = 1.05 - 0.75 * st.reaction_amount                         # цена реакции без повода
    hi = st.max_shot if st.max_shot > 0 else 1e6
    closeups = {k for c in cams if c.close for k in c.sees}
    alone = all(k in closeups for k in range(K))                 # у каждого есть свой крупный план
    dur = np.zeros(T)                                            # сколько уже держит слово нынешний говорящий, с
    left = np.zeros(T)
    for a, b in np.stack([np.flatnonzero(np.diff(np.concatenate([[-9], hold])) != 0),
                          np.append(np.flatnonzero(np.diff(hold) != 0) + 1, T)], axis=1):
        dur[a:b] = np.arange(b - a) / RATE
        left[a:b] = np.arange(b - a, 0, -1) / RATE
    blocks = int(T / (14 * RATE)) + 2

    def drift(amp):                                              # лёгкая неровность вкуса, чтобы вставки не были под копирку
        x = rng.uniform(-amp, amp, blocks)
        return np.interp(np.arange(T), np.arange(blocks) * 14 * RATE, x)

    def wobble(ease):                                            # два ракурса одного человека: какой из них сейчас «лучше», меняется
        step = max(1.0, 0.8 * ease) * RATE
        k = int(T / step) + 2
        return np.interp(np.arange(T), np.arange(k) * step, rng.uniform(0, 0.5 * st.bore, k))

    def inside(c):                                               # сколько говорящих в кадре
        if c.focus is None:
            return np.isin(np.arange(K), list(c.sees)) @ tk.turn
        return np.where(c.focus >= 0, tk.turn[np.maximum(c.focus, 0), np.arange(T)], 0)

    states: List[_State] = []
    rows = []
    for c in cams:
        sees = np.zeros(K + 1, bool)
        sees[list(c.sees)] = True
        vis = (sees[hold] if c.focus is None else c.focus == hold) & (hold >= 0)
        none = hold < 0
        seen2 = (tk.turn[list(c.sees)].sum(axis=0) >= 2) if len(c.sees) else np.zeros(T, bool)
        off = np.ones(T, bool)
        for a, b in c.cover:
            off[max(0, int(math.ceil(a * RATE - 1e-6))):max(0, int(b * RATE + 1e-6))] = False
        tail = 20.0 * off
        if c.bad is not None:
            tail = tail + 1.6 * c.bad
        if c.focus is not None:
            tail = tail + 2.5 * (c.focus == -2)
        if c.close:
            many = len(c.sees) > 1 and not c.roam
            x = np.where(vis, 0.12 if many else 0.0, 2.3)
            x = np.where(none, 0.4, x)
            if st.overlap_wide:
                x = np.where(both, np.where(seen2 & (not c.roam), 0.05, np.where(inside(c) > 0, 0.9, 2.3)), x)
            x = np.where(silent, 0.7, x)
            subject = _subject(c, hold) if c.roam else None
            if c.roam and c.focus is None:                                           # слово перешло от одного к другому — оператору нужно время
                for t in np.flatnonzero(np.diff(subject) != 0) + 1:
                    if subject[t - 1] >= 0:
                        x[max(0, t - int(0.3 * RATE)):t + int(1.6 * RATE)] += 1.4
            ease = max(1.5 * st.min_shot, 0.55 * hi)
            twin = st.zoom > 1.01 or any(q is not c and q.close and set(q.sees) & set(c.sees) for q in cams)
            states.append(_State(c, "close", 1.0, st.min_shot, hi, ease, st.bore))
            rows.append(x + tail + (wobble(ease) if twin else 0.0))
            if st.zoom > 1.01:
                states.append(_State(c, "close", st.zoom, st.min_shot, hi, ease, st.bore))
                rows.append(x + tail + 0.05 + wobble(ease))
            if K > 1 and st.reaction_amount > 0.02:              # тот же кадр, но как реакция слушателя
                listen = ~vis & ~none & ~both & ~(inside(c) > 0) & (dur > 3.0) & (left > 1.2)
                r = np.where(listen, R + drift(0.15), 3.0)
                if c.focus is not None:
                    r = np.where(c.focus < 0, r + 0.5, r)            # кого покажем — неясно
                states.append(_State(c, "react", 1.0, max(1.2, 0.6 * st.min_shot), max(2.6, min(4.0, 1.3 * st.min_shot)), 9.0, 0.0))
                rows.append(r + tail)
        else:
            x = np.where(vis | none, W + drift(0.12), 1.2)
            x = np.where(none, 0.2, x)
            if st.overlap_wide:
                x = np.where(both, np.where(sees[:K] @ tk.turn >= 2, -0.35, 0.3), x)
            x = np.where(silent, -0.25, x)
            states.append(_State(c, "wide", 1.0, max(1.3, st.min_shot), max(5.0, 0.8 * hi) if alone else 1e6,
                                 (1.7 + 2.0 * max(0.0, w - 0.5)) * st.min_shot if alone else 1e6, 0.5))
            rows.append(x + tail)
    C = np.stack(rows)
    wide = [i for i, s in enumerate(states) if s.mode == "wide"]
    react = {i: s.cam.sees for i, s in enumerate(states) if s.mode == "react"}
    target = {i: _subject(states[i].cam, hold) for i in react if states[i].cam.roam}      # кто сейчас в кадре ведущей камеры

    # короткие реплики слушателя — повод показать его
    for k, a, b, solo in tk.short:
        x, y = max(0, a - int(0.25 * RATE)), min(T, max(b + int(0.35 * RATE), a + int(0.9 * RATE)))
        gain = (1.9 if solo else 1.0) * (0.4 + st.reaction_amount)
        for i, sees_i in react.items():
            if k in sees_i and (i not in target or target[i][x] == k):
                C[i, x:y] -= gain
    for e in events:
        x, y = max(0, int(e.t0 * RATE)), min(T, int(e.t1 * RATE))
        if y <= x:
            continue
        if e.kind == "wide":
            for i in wide:
                C[i, x:y] -= 1.3 * e.w
        elif e.kind == "react":
            for i, sees_i in react.items():
                if e.who in sees_i:
                    C[i, x:y] -= 1.8 * e.w
        elif e.kind == "hold":                                    # сильная мысль — лицо говорящего
            for i, s in enumerate(states):
                if not (s.mode == "close" and e.who in s.cam.sees):
                    C[i, x:y] += 0.9 * e.w
        elif e.kind == "cover":                                   # оговорка — увести с говорящего
            for i, s in enumerate(states):
                if s.mode == "close" and e.who in s.cam.sees:
                    C[i, x:y] += 2.6 * e.w
                elif s.mode in ("react", "wide"):
                    C[i, x:y] -= 0.6 * e.w
    if wide:
        ok = np.flatnonzero(v.valid)
        t0, t1 = (int(ok[0]), int(ok[-1]) + 1) if len(ok) else (0, T)
        if st.open_wide > 0:
            C[wide, :min(T, t0 + int(st.open_wide * RATE))] -= 2.6
        if st.close_wide > 0:
            C[wide, max(0, t1 - int(st.close_wide * RATE)):] -= 2.6
    return states, C


def _subject(c: Cam, hold: np.ndarray) -> np.ndarray:
    """На кого смотрит ведущая камера. Если не видели сами — на последнего из своих, кто держал слово."""
    if c.focus is not None:
        return c.focus
    mine = np.isin(hold, list(c.sees))
    at = np.maximum.accumulate(np.where(mine, np.arange(len(hold)), -1))
    return np.where(at >= 0, hold[np.maximum(at, 0)], -1)


def _moments(v: Voices, tk: Talk, cams: List[Cam], st: Style, events: Sequence[Event]) -> Tuple[np.ndarray, np.ndarray]:
    """Где можно резать и сколько это стоит."""
    T = v.on.shape[1]
    q: Dict[int, float] = {}

    def add(t: int, cost: float) -> None:
        t = min(T, max(0, int(t)))
        q[t] = min(q.get(t, 9.0), cost)
    calm = np.minimum(smooth(v.quiet, 3), 1.0)                    # на 60 мс вокруг склейки должно быть тихо
    for t, _ in tk.starts:
        add(t, 0.0)
    for a, b in runs(~v.on.any(axis=0)):                         # пауза: режем перед следующей фразой
        n = b - a
        if n >= 5:
            add(b - min(n // 2, max(3, int(0.1 * RATE))), 0.03 + 0.2 * math.exp(-n / 12))
            if n > RATE:
                add(a + int(0.35 * RATE), 0.08)
    top = np.flatnonzero((calm[1:-1] > 0.25) & (calm[1:-1] >= calm[:-2]) & (calm[1:-1] > calm[2:])) + 1
    for t in top:                                                 # провалы между словами: чем глубже, тем лучше
        add(t, 0.04 + 1.0 * (1.0 - float(calm[t])) ** 1.5)
    for c in cams:
        for a, b in c.cover:
            add(math.ceil(a * RATE), 0.0)
            add(int(b * RATE), 0.0)
        if c.bad is not None:
            for a, b in runs(c.bad > 0.5):
                add(a - 8, 0.1)
                add(b + 8, 0.1)
    for k, a, b, solo in tk.short:
        add(a - int(0.25 * RATE), 0.2)
    for e in events:
        add(int(e.t0 * RATE), 0.1)
        add(int(e.t1 * RATE), 0.15)
    have = np.array(sorted(q))
    for t in range(0, T, RATE // 2):                              # запасная сетка — там, где пауз нет вовсе
        i = np.searchsorted(have, t)
        near = min(abs(have[j] - t) for j in (max(0, i - 1), min(len(have) - 1, i))) if len(have) else 999
        if near > 0.45 * RATE:
            add(t, 0.1 + 1.1 * (1.0 - float(calm[min(t, T - 1)])))
    keep = np.zeros(T + 1)
    for e in events:
        if e.kind == "hold":                                      # посреди сильной фразы не режем
            keep[int(e.t0 * RATE) + 5:int(e.t1 * RATE) - 5] = 1.5 * e.w
    add(0, 0.0)
    add(T, 0.0)
    tt = np.array(sorted(q))
    cost = np.array([q[t] for t in tt]) + keep[np.minimum(tt, T)]
    return tt, cost


# ---------------------------------------------------------------------------------- расчёт
def _pulse(T: int, st: Style) -> np.ndarray:
    """Часы «надоедания»: то спешат, то отстают, в среднем идут верно. Без них склейки внутри монолога шли бы по метроному."""
    rng = np.random.default_rng(1000 + st.variant)
    hi = st.max_shot if st.max_shot > 0 else 20.0
    step = max(2.0, 0.9 * max(1.5 * st.min_shot, 0.55 * hi)) * RATE
    k = int(T / step) + 2
    speed = np.exp(np.interp(np.arange(T), np.arange(k) * step, rng.uniform(-0.62, 0.62, k)))
    return np.concatenate([[0.0], np.cumsum(speed / speed.mean())]) / RATE


def _solve(states: List[_State], C: np.ndarray, tt: np.ndarray, qc: np.ndarray, st: Style) -> List[Tuple[int, int, int]]:
    S, n = len(states), len(tt)
    war = _pulse(C.shape[1], st)[tt].tolist()
    cum = np.concatenate([np.zeros((S, 1)), np.cumsum(C, axis=1)], axis=1)[:, tt] / RATE
    cum = cum.tolist()
    sec = (tt / RATE).tolist()
    P = st.cut_price
    pen = [[0.0] * S for _ in range(S)]
    for a in range(S):
        for b in range(S):
            A, B = states[a], states[b]
            if A.cam is B.cam and A.zoom == B.zoom:
                pen[a][b] = 0.02                                  # кадр не меняется — это не склейка
            elif A.mode == "wide" and B.mode == "wide":
                pen[a][b] = P + 1.2
            elif A.cam is B.cam:
                pen[a][b] = P + st.zoom_price                     # наезд — хуже настоящей второй камеры
            elif A.mode == "react" and B.mode == "react":
                pen[a][b] = P + 0.7
            elif A.cam.sees == B.cam.sees:
                pen[a][b] = P + 0.05
            else:
                pen[a][b] = P
    best = [[INF] * S for _ in range(n)]
    back: List[List[Optional[Tuple[int, int]]]] = [[None] * S for _ in range(n)]
    enter = [[0.0] * S]
    efrom = [[-1] * S]
    dq = [deque() for _ in range(S)]                              # начало плана не раньше «надоело»
    dl = [deque() for _ in range(S)]                              # план уже надоел, но ещё допустим
    ptr = [0] * S
    late = [(INF, -1)] * S                                        # запасной выход: план длиннее максимума, но дорого
    OVER = 1.5
    for i in range(1, n):
        ti = sec[i]
        last = i == n - 1
        bi = best[i]
        for s in range(S):
            stt = states[s]
            D, cs = dq[s], cum[s]
            j = ptr[s]
            lo = ti - (min(stt.lo, 0.6 * ti) if last else stt.lo) + 1e-6
            while j < i and sec[j] <= lo:
                val = enter[j][s] - cs[j]
                while D and D[-1][1] >= val:
                    D.pop()
                D.append((j, val))
                j += 1
            ptr[s] = j
            L, kb = dl[s], stt.bore
            while D and war[D[0][0]] < war[i] - stt.ease - 1e-6:
                jj, val = D.popleft()
                val -= kb * war[jj]
                while L and L[-1][1] >= val:
                    L.pop()
                L.append((jj, val))
            while L and sec[L[0][0]] < ti - stt.hi - 1e-6:
                jj, val = L.popleft()
                val += kb * (war[jj] + stt.hi - stt.ease) - OVER * sec[jj]
                if val < late[s][0]:
                    late[s] = (val, jj)
            c, jb = (D[0][1], D[0][0]) if D else (INF, -1)
            if L:
                x = L[0][1] + kb * (war[i] - stt.ease)
                if x < c:
                    c, jb = x, L[0][0]
            if late[s][1] >= 0:
                x = late[s][0] + OVER * (ti - stt.hi) + 1.0
                if x < c:
                    c, jb = x, late[s][1]
            if jb >= 0:
                bi[s] = c + cs[i]
                back[i][s] = (jb, efrom[jb][s])
        e, f = [INF] * S, [-1] * S
        for s in range(S):
            m, w = INF, -1
            for a in range(S):
                if a != s and bi[a] < INF:
                    x = bi[a] + pen[a][s]
                    if x < m:
                        m, w = x, a
            e[s], f[s] = m + qc[i], w
        enter.append(e)
        efrom.append(f)
    s = min(range(S), key=lambda k: best[n - 1][k])
    if best[n - 1][s] >= INF:                                     # запись короче самого короткого плана
        s = min(range(S), key=lambda k: cum[k][n - 1])
        return [(0, int(tt[-1]), s)]
    res, i = [], n - 1
    while i > 0:
        j, prev = back[i][s]
        res.append((int(tt[j]), int(tt[i]), s))
        i, s = j, prev
    return res[::-1]


def make_plan(v: Voices, cams: List[Cam], st: Style, events: Sequence[Event] = ()) -> Tuple[List[Seg], Talk]:
    if not cams:
        raise ValueError("Не выбрана ни одна камера")
    tk = read_talk(v, st)
    K, T = v.on.shape
    states, C = _price(cams, v, tk, st, events)
    tt, qc = _moments(v, tk, cams, st, events)
    sol = _solve(states, C, tt, qc, st)
    for _ in range(2):                                            # одинаковые вставки подряд в одном монологе — разнообразим
        fix = False
        prev: Dict[int, int] = {}
        for a, b, s in sol:
            m = states[s]
            h = int(tk.holder[(a + b) // 2])
            if m.mode == "close" or tk.both[a:b].mean() > 0.4 or tk.silent[a:b].mean() > 0.4:
                if m.mode == "close" and h not in m.cam.sees:
                    prev.clear()
                continue
            if prev.get(h) == s and any(x.mode != "close" and i != s for i, x in enumerate(states)):
                C[s, max(0, a - RATE):min(T, b + RATE)] += 0.55
                fix = True
                prev[h] = -1
            else:
                prev = {h: s}
        if not fix:
            break
        sol = _solve(states, C, tt, qc, st)
    segs: List[Seg] = []
    for a, b, s in sol:
        m = states[s]
        mid = tk.holder[a:b]
        sees = m.cam.sees if m.cam.focus is None else set(m.cam.focus[a:b].tolist())
        h = int(np.bincount(mid[mid >= 0]).argmax()) if (mid >= 0).any() else -1
        if m.mode == "react":
            kind, who = "reaction", (int(np.median(m.cam.focus[a:b])) if m.cam.focus is not None else m.cam.sees[0] if m.cam.sees else -1)
        elif m.mode == "wide":
            kind, who = "wide", h
            if a == 0 and st.open_wide > 0:
                kind = "open"
            elif b >= T - 1 and st.close_wide > 0:
                kind = "close"
            elif tk.both[a:b].mean() > 0.35:
                kind = "overlap"
            elif tk.silent[a:b].mean() > 0.35:
                kind = "pause"
        else:
            who = h
            p = segs[-1] if segs else None
            same = p is not None and p.kind in ("speech", "alt") and p.who == h and (p.cam != m.cam.index or p.zoom != m.zoom)
            kind = "alt" if same else ("speech" if h in sees or h < 0 else "cover")
        z = segs[-1] if segs else None
        if z is not None and z.cam == m.cam.index and z.zoom == m.zoom:
            if z.t1 - z.t0 < (b - a) / RATE:
                z.kind, z.who = kind, who
            z.t1 = b / RATE                                       # кадр не сменился
        else:
            segs.append(Seg(a / RATE, b / RATE, m.cam.index, kind, who, m.zoom))
    return segs, tk
