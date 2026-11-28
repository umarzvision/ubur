# -*- coding: utf-8 -*-
"""
Viro v2 — сведение анализа картинки и смысла в подсказки для монтажного планировщика.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

import numpy as np

import autocut_core as ac

R = ac.AN_RATE


def _f(t: float) -> int:
    return int(round(t * R))


def expressive_peaks(expr: np.ndarray, a_listener: np.ndarray, thr: float = 0.55, min_len: float = 0.5):
    """Пики мимики слушателя (улыбка/удивление), когда он молчит."""
    x = np.nan_to_num(expr, nan=0.0)
    k = max(1, int(0.4 * R))
    x = np.convolve(x, np.ones(k) / k, mode="same")
    mask = (x > thr) & (a_listener < 0.35)
    peaks, t, n = [], 0, len(mask)
    while t < n:
        if mask[t]:
            t0 = t
            while t < n and mask[t]:
                t += 1
            if t - t0 >= int(min_len * R):
                peaks.append((t0, t, float(x[t0:t].max())))
        t += 1
    return peaks


def build_hints(act: "ac.Activity", speakers: List[int], names: List[str], v_roles: Dict[int, str],
                cams_metrics: Dict[int, object], speech: Optional[dict], s: "ac.Settings", has_wide: bool):
    import smart_video as sv
    N, T = act.a.shape
    states = N + (1 if has_wide else 0)
    W = N
    h = ac.SmartHints(state_bias=np.zeros((states, T)), protect=np.zeros(T, dtype=bool))
    highlights: List[dict] = []
    spk_index = {spk: i for i, spk in enumerate(speakers)}
    closeups: Dict[int, List[int]] = {i: [] for i in range(N)}
    for vi, role in v_roles.items():
        if role.startswith("S"):
            try:
                i = spk_index.get(int(role[1:]))
            except ValueError:
                i = None
            if i is not None:
                closeups[i].append(vi)

    # ---------- картинка ----------
    cam_bad: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
    for vi, m in (cams_metrics or {}).items():
        bad, why = sv.badness(m, v_roles.get(vi, ""), s)
        cam_bad[vi] = (bad[:T] if len(bad) >= T else np.pad(bad, (0, T - len(bad))),
                       why[:T] if len(why) >= T else np.pad(why, (0, T - len(why))))
    # если ВСЕ крупные спикера в браке, а общий в порядке — сдвигаем выбор к общему плану
    if has_wide and cam_bad:
        wides = [vi for vi, r in v_roles.items() if r == ac.WIDE and vi in cam_bad]
        if wides:
            wide_ok = np.min(np.vstack([cam_bad[v][0] for v in wides]), axis=0) < 0.4
            for i in range(N):
                cl = [v for v in closeups[i] if v in cam_bad]
                if cl:
                    all_bad = np.min(np.vstack([cam_bad[v][0] for v in cl]), axis=0) > 0.6
                    h.state_bias[i] += 0.6 * (all_bad & wide_ok)
    # эмоции слушателя -> места для реакций
    if s.emotion_reactions and cams_metrics:
        for i in range(N):
            cl = [v for v in closeups[i] if v in cams_metrics]
            if not cl:
                continue
            ex = np.nanmax(np.vstack([np.nan_to_num(cams_metrics[v].expr[:T], nan=0.0) for v in cl]), axis=0)
            if len(ex) < T:
                ex = np.pad(ex, (0, T - len(ex)))
            for t0, t1, pk in expressive_peaks(ex, act.a[i]):
                mid = (t0 + t1) // 2
                h.cands.append({"t": max(0, t0 - int(0.2 * R)), "score": 0.5 + pk, "kind": "reaction", "who": i})
                if pk >= 0.8 and t1 - t0 >= int(1.0 * R):
                    h.forced.append({"t0": t0 - int(0.2 * R), "t1": min(T, max(t1, t0 + int(1.5 * R))),
                                     "kind": "reaction", "who": i, "prio": 1, "label": f"😊 Реакция: {names[i]}"})

    # ---------- речь и смысл ----------
    last_punch = -10 ** 9
    if speech and speech.get("utts"):
        utts = speech["utts"]
        events = speech.get("events", [])
        for u in utts:
            i = u.spk if 0 <= u.spk < N else None
            t0, t1 = _f(u.t0), min(T, _f(u.t1))
            if i is None or t1 <= t0:
                continue
            tags = set(u.tags)
            imp = int(u.importance or 0)
            others = [j for j in range(N) if j != i]
            # ключевые и эмоциональные фразы — держим крупный план спикера
            if s.hold_key_phrases and (imp >= 2 or "key" in tags or "emotional" in tags):
                p0 = t0 + (int(s.insert_len_s * R) if ("topic_change" in tags and s.topic_wide and has_wide) else 0)
                h.protect[p0:t1] = True
                h.state_bias[i, t0:t1] -= 0.12 * max(imp, 2)
                if has_wide:
                    h.state_bias[W, t0:t1] += 0.25
            # самые сильные — наезд и маркер «сильный момент»
            if imp >= 3:
                q0, q1 = (u.q0, u.q1) if u.q0 >= 0 else (u.t0, min(u.t1, u.t0 + 5.0))
                if s.punch_in and _f(q0) - last_punch > 20 * R:
                    a, b = _f(q0) - int(0.15 * R), min(_f(q1) + int(0.4 * R), _f(q0) + 7 * R)
                    h.punch.append((max(t0, a), min(t1, b)))
                    last_punch = _f(q0)
                text = (u.quote or u.text)[:90]
                highlights.append({"t0": u.t0, "t1": u.t1, "speaker": names[i], "text": u.text, "quote": u.quote,
                                   "note": u.note, "emotion": u.emotion})
                if s.highlight_markers:
                    h.markers.append((t0, t1, f"★ {names[i]}: {text}"))
            # шутка — реакция слушателя сразу после
            if s.laugh_reactions and "joke" in tags and others:
                lt = next((e for e in events if e["kind"] == "laugh" and u.t1 - 0.5 <= e["t0"] <= u.t1 + 3.0), None)
                a = _f(lt["t0"]) if lt else t1 - int(0.3 * R)
                b = max(_f(lt["t1"]) if lt else 0, a + int(2.0 * R))
                who = u.addressee if u.addressee in others else others[0]
                h.forced.append({"t0": a, "t1": min(T, b), "kind": "reaction", "who": who, "prio": 2,
                                 "label": f"😂 Шутка → реакция {names[who]}"})
            # вопрос — лицо того, кого спрашивают, в конце вопроса (кандидат)
            if "question" in tags and u.t1 - u.t0 > 4.0:
                who = u.addressee if u.addressee in others else (others[0] if len(others) == 1 else None)
                if who is not None:
                    h.cands.append({"t": max(t0, t1 - int(1.6 * R)), "score": 0.9, "kind": "reaction", "who": who})
            # смена темы — общий план на вдох
            if s.topic_wide and has_wide and "topic_change" in tags:
                h.forced.append({"t0": t0, "t1": min(T, t0 + int(s.insert_len_s * R)), "kind": "wide",
                                 "who": -1, "prio": 1, "label": "↔ Новая тема"})
            # неудачные моменты
            bad_tags = tags & {"stumble", "false_start", "retake", "offtopic"}
            if bad_tags and s.bad_moments != "off":
                label = {"stumble": "оговорка/запинка", "false_start": "начал заново", "retake": "просьба переснять",
                         "offtopic": "не по делу"}[sorted(bad_tags)[0]]
                h.markers.append((t0, t1, f"✂ {names[i]}: {label} — «{u.text[:60]}»"))
                if s.bad_moments == "cover" and u.t1 - u.t0 <= 6.0:
                    h.forced.append({"t0": t0 - int(0.2 * R), "t1": min(T, t1 + int(0.2 * R)), "kind": "cover",
                                     "who": -1, "prio": 3, "label": "✂ перекрыто"})
        # смех и кашель из распознавания
        for e in events:
            a, b = _f(e["t0"]), min(T, _f(e["t1"]))
            if b <= a:
                b = min(T, a + int(1.0 * R))
            if e["kind"] == "laugh" and s.laugh_reactions and N > 1:
                m = act.raw[:, a:b].mean(axis=1) if b > a else np.zeros(N)
                who = int(np.argmax(m))
                h.forced.append({"t0": a - int(0.2 * R), "t1": min(T, max(b, a + int(1.6 * R))), "kind": "reaction",
                                 "who": who, "prio": 2, "label": f"😂 Смех: {names[who]}"})
            elif e["kind"] == "cough" and s.bad_moments != "off":
                h.markers.append((a, b, "✂ Кашель"))
                if s.bad_moments == "cover":
                    h.forced.append({"t0": a - int(0.2 * R), "t1": min(T, b + int(0.3 * R)), "kind": "cover",
                                     "who": -1, "prio": 3, "label": "✂ перекрыто"})
    return h, cam_bad, highlights


def write_srt(path: str, utts, names: List[str]) -> None:
    def tc(t):
        ms = int(round(t * 1000))
        hh, ms = divmod(ms, 3600000)
        mm, ms = divmod(ms, 60000)
        ss, ms = divmod(ms, 1000)
        return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"
    with open(path, "w", encoding="utf-8") as fh:
        for k, u in enumerate(utts, 1):
            who = names[u.spk] if 0 <= u.spk < len(names) else ""
            fh.write(f"{k}\n{tc(u.t0)} --> {tc(u.t1)}\n{who + ': ' if who else ''}{u.text}\n\n")
