# -*- coding: utf-8 -*-
"""Проверка системы: всё ли установлено и правильно ли считает движок — на искусственном разговоре двух голосов."""
from __future__ import annotations

import os
import platform
import sys
import tempfile
import time
from typing import Callable, List, Tuple

import numpy as np

from . import VERSION, faces, media, plan, voice


def talk(seconds: float = 40.0, sr: int = 16000, seed: int = 2, turn: Tuple[float, float] = (2.5, 5.0)):
    """Два «голоса» — разный тембр, говорят по очереди — в двух петличках с пролазом. (микрофоны, кто говорит 50 раз в секунду)"""
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    src, who, t, k = np.zeros((2, n)), np.full(int(seconds * 50), -1), 0.8, 0
    while t < seconds - 2:
        d = float(rng.uniform(*turn))
        a, b = int(t * sr), min(n, int((t + d) * sr))
        x = np.arange(b - a) / sr
        f0 = (115, 205)[k] * (1 + 0.06 * np.sin(2 * np.pi * 0.7 * x + rng.uniform(0, 6)))
        ph = 2 * np.pi * np.cumsum(f0) / sr
        form = ((600, 1100, 2400), (850, 1700, 2900))[k]
        s = sum(np.sin(h * ph) * sum(np.exp(-((h * f0 - f) / 180) ** 2) for f in form) for h in range(1, 26))
        s *= np.clip(np.sin(2 * np.pi * 2.1 * x) + 0.55, 0, 1)                     # слоги
        src[k, a:b] += 0.12 * s
        who[int(t * 50):int((t + d) * 50)] = k
        t += d + float(rng.uniform(0.3, 0.8))
        k = 1 - k
    mix = np.array([[1.0, 0.25], [0.22, 0.8]])
    return (mix @ src + 0.0012 * rng.standard_normal((2, n))).astype(np.float32), who


def run(say: Callable[[str, float], None] = lambda m, p=0: None) -> dict:
    rows: List[dict] = []

    def row(name: str, ok: bool, text: str, must: bool = True) -> None:
        rows.append({"name": name, "ok": bool(ok), "text": text, "must": must})
    say("Проверяю программы", 0.1)
    row("uBur", True, VERSION)
    row("Python", sys.version_info >= (3, 9), platform.python_version())
    bad = media.check_ffmpeg()
    row("ffmpeg", bad is None, bad or media.FFMPEG)
    try:
        p = os.path.join(media.cache_dir(), "check.tmp")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(p)
        row("Папка для кэша", True, media.cache_dir())
    except OSError as e:
        row("Папка для кэша", False, str(e))
    say("Проверяю распознавание лиц", 0.3)
    why = faces.available()
    row("Лица", why is None, why or "MediaPipe работает", must=False)
    say("Проверяю движок", 0.6)
    t0 = time.time()
    try:
        mics, who = talk()
        lv = [voice._bands_of([m[None]], 1)[0] for m in mics]
        if bad is None:                                         # заодно — чтение файлов через ffmpeg
            d = tempfile.mkdtemp()
            wav = os.path.join(d, "проверка.wav")
            _wav(wav, mics[0])
            x = media.load_audio(wav, 0, 0, 16000)
            os.remove(wav)
            os.rmdir(d)
            if abs(x.shape[1] - mics.shape[1]) > 800:
                raise RuntimeError("ffmpeg вернул звук не той длины")
        roles = [r.role for r in voice.mic_roles(lv)]
        v = voice.separate(lv)
        n = min(len(who), v.on.shape[1])
        m = (who[:n] >= 0) & (v.main[:n] >= 0)                    # type: ignore[attr-defined]
        right = float((v.main[:n][m] == who[:n][m]).mean())       # type: ignore[attr-defined]
        dur = len(who) / 50
        segs, _ = plan.make_plan(v, [plan.Cam(1, (0, 1), False, [(0, dur)]), plan.Cam(2, (0,), True, [(0, dur)]), plan.Cam(3, (1,), True, [(0, dur)])], plan.Style())
        ok = right > 0.93 and roles == ["voice", "voice"] and len(segs) >= 5
        row("Движок", ok, f"кто говорит — {right * 100:.0f} % верно, план — {len(segs)} кадров, {time.time() - t0:.1f} с")
    except Exception as e:
        row("Движок", False, f"{type(e).__name__}: {e}")
    return {"rows": rows, "ok": all(r["ok"] for r in rows if r["must"]), "system": f"{platform.system()} {platform.release()} {platform.machine()}"}


def _wav(path: str, x: np.ndarray, sr: int = 16000) -> None:
    import wave
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
