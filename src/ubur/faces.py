# -*- coding: utf-8 -*-
"""Лица в кадре: какая камера кого снимает.

Крупный план или общий видно по лицам. А чей это крупный план — по губам: берём моменты, когда говорит только один человек,
и смотрим, на какой камере в это время шевелятся губы. Дорожки в секвенции могут лежать в любом порядке.
"""
from __future__ import annotations

import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import ROOT, media
from .timeline import Timeline, VTrack
from .voice import RATE, runs, smooth

MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "face_landmarker.task")


class NoFaces(RuntimeError):
    """MediaPipe не установлен или не запускается."""


class Landmarker:
    def __init__(self, faces: int, video: bool):
        try:
            os.environ.setdefault("GLOG_minloglevel", "2")
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions, vision
        except Exception as e:
            raise NoFaces(f"MediaPipe недоступен: {e}")
        with open(MODEL, "rb") as fh:                      # сами читаем: MediaPipe в Windows не открывает пути с кириллицей
            buf = fh.read()
        self.mp, self.video, self.ts = mp, video, -1
        try:
            self.lm = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_buffer=buf), num_faces=faces,
                running_mode=vision.RunningMode.VIDEO if video else vision.RunningMode.IMAGE,
                min_face_detection_confidence=0.4, min_face_presence_confidence=0.4, min_tracking_confidence=0.4,
                output_face_blendshapes=True, output_facial_transformation_matrixes=True))
        except Exception as e:
            raise NoFaces(f"MediaPipe не запустился: {e}")

    def __call__(self, rgb: np.ndarray, ms: int = 0) -> List[dict]:
        img = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        if self.video:
            self.ts = max(self.ts + 1, int(ms))
            r = self.lm.detect_for_video(img, self.ts)
        else:
            r = self.lm.detect(img)
        h, w = rgb.shape[:2]
        out = []
        for k, lms in enumerate(r.face_landmarks or []):
            p = np.array([(q.x, q.y) for q in lms], np.float32)
            x0, y0 = p.min(axis=0)
            x1, y1 = p.max(axis=0)
            face = {"x": float((x0 + x1) / 2), "y": float((y0 + y1) / 2), "h": float(y1 - y0), "w": float(x1 - x0),
                    "box": (max(0, int(x0 * w)), max(0, int(y0 * h)), min(w, int(x1 * w)), min(h, int(y1 * h)))}
            tall = max(1e-6, float(np.hypot((p[10, 0] - p[152, 0]) * w, (p[10, 1] - p[152, 1]) * h)))
            face["mouth"] = float(np.hypot((p[13, 0] - p[14, 0]) * w, (p[13, 1] - p[14, 1]) * h)) / tall
            if r.face_blendshapes:
                b = {c.category_name: c.score for c in r.face_blendshapes[k]}
                face["jaw"] = float(b.get("jawOpen", 0))
                face["blink"] = (b.get("eyeBlinkLeft", 0) + b.get("eyeBlinkRight", 0)) / 2
                smile = (b.get("mouthSmileLeft", 0) + b.get("mouthSmileRight", 0)) / 2
                wide = (b.get("eyeWideLeft", 0) + b.get("eyeWideRight", 0)) / 2
                face["smile"] = smile
                face["expr"] = max(smile, 0.8 * b.get("browInnerUp", 0), 0.8 * wide)
            if r.facial_transformation_matrixes:
                m = np.array(r.facial_transformation_matrixes[k])
                face["yaw"] = float(np.degrees(np.arctan2(m[0, 2], m[2, 2])))
            out.append(face)
        out.sort(key=lambda f: -f["h"] * f["w"])
        return out

    def close(self):
        try:
            self.lm.close()
        except Exception:
            pass


def threads() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2 + 1))


def available() -> Optional[str]:
    """None — анализ лиц работает, иначе причина."""
    try:
        Landmarker(1, False).close()
        return None
    except NoFaces as e:
        return str(e)


def source_at(track: VTrack, t: float) -> Optional[Tuple[str, float, float]]:
    """Файл и секунда исходника для момента таймлайна: (путь, секунда, скорость)."""
    for c in track.clips:
        if c.enabled and c.path and not c.still and c.t0 <= t < c.t1 and os.path.isfile(c.path):
            return c.path, c.src0 + (t - c.t0) * c.speed, c.speed
    return None


@dataclass
class CamView:
    faces: float = 0.0                         # обычное число лиц в кадре
    size: float = 0.0                          # высота главного лица, доля кадра
    seen: float = 0.0                          # доля проб, где лицо нашлось
    lips: List[float] = field(default_factory=list)      # движение губ главного лица, пока говорит голос k
    many: List[Tuple[float, List[float]]] = field(default_factory=list)   # (x, движение губ по голосам) для каждого лица


def survey(tl: Timeline, cams: Sequence[int], n: int = 9, cancel=None) -> Dict[int, CamView]:
    """Сколько лиц на каждой камере и насколько крупно."""
    lm = Landmarker(6, False)
    res: Dict[int, CamView] = {}
    try:
        for ci in cams:
            tr, v = tl.vtrack(ci), CamView()
            cov = [(a / tl.fps, b / tl.fps) for a, b in tr.coverage()] if tr else []
            total = sum(b - a for a, b in cov)
            cnt, size = [], []
            at_file: Dict[str, List[float]] = {}
            for k in range(n):
                at, t = total * (k + 0.5) / n, None
                for a, b in cov:
                    if at < b - a:
                        t = a + at
                        break
                    at -= b - a
                src = source_at(tr, t) if t is not None else None
                if src:
                    at_file.setdefault(src[0], []).append(src[1])
            for path, when in at_file.items():
                for _, rgb in media.pick_frames(path, when, 960, cancel, near=True):
                    f = lm(rgb)
                    big = f[0]["h"] if f else 0
                    cnt.append(sum(1 for x in f if x["h"] > 0.45 * big) if f else 0)
                    size.append(big)
            if cnt:
                v.faces, v.seen = float(np.median(cnt)), float(np.mean(np.array(cnt) > 0))
                v.size = float(np.median([s for s in size if s > 0])) if any(size) else 0.0
            res[ci] = v
    finally:
        lm.close()
    return res


def solo_windows(on: np.ndarray, per_voice: int = 3, length: float = 4.0, ok: Optional[np.ndarray] = None) -> List[List[float]]:
    """Отрезки, где голос говорит один: по per_voice на каждого, разнесённые по записи. Возвращает начала в секундах."""
    K, T = on.shape
    n = int(length * RATE)
    res = []
    for k in range(K):
        other = np.delete(on, k, axis=0).any(axis=0) if K > 1 else np.zeros(T, bool)
        good = (on[k] & ~other).astype(float) - 2.0 * other
        if ok is not None:
            good = np.where(ok, good, -3)
        c = np.concatenate([[0], np.cumsum(good)])
        score = (c[n:] - c[:-n]) / n if T > n else np.zeros(0)
        picked: List[int] = []
        blocked = np.zeros(len(score), bool)
        far = max(n, T // (per_voice * 2))
        for _ in range(per_voice):
            s = np.where(blocked, -9, score)
            i = int(s.argmax()) if len(s) else 0
            if not len(s) or s[i] < 0.45:
                break
            picked.append(i)
            blocked[max(0, i - far):i + far] = True
        res.append([i / RATE for i in picked])
    return res


def lips(tl: Timeline, cams: Sequence[int], on: np.ndarray, views: Dict[int, CamView], length: float = 4.0,
         progress: Optional[Callable[[str, float], None]] = None, cancel=None) -> None:
    """Дописывает в views движение губ на каждой камере, пока говорит каждый голос."""
    K, T = on.shape
    covered = np.ones(T, bool)
    for ci in cams:
        m = np.zeros(T, bool)
        for a, b in tl.vtrack(ci).coverage():
            m[int(a / tl.fps * RATE):int(b / tl.fps * RATE)] = True
        if m.mean() > 0.4:
            covered &= m
    wins = solo_windows(on, length=length, ok=covered if covered.mean() > 0.1 else None)
    total, done, lock = sum(len(w) for w in wins) * max(1, len(cams)), [0], threading.Lock()

    def one(ci: int) -> None:
        tr, v = tl.vtrack(ci), views.setdefault(ci, CamView())
        wide = v.faces >= 1.5 or v.size < 0.22
        data: List[List[Tuple[float, float, int]]] = []      # на окно: список (x, движение, голос)
        for k in range(K):
            for t in wins[k]:
                if cancel is not None and cancel.is_set():
                    raise media.Cancelled()
                src = source_at(tr, t)
                with lock:
                    done[0] += 1
                    if progress:
                        progress("Смотрю, кто на какой камере", done[0] / max(1, total))
                if not src:
                    continue
                lm = Landmarker(6 if wide else 2, True)
                tracks: List[dict] = []
                try:
                    for ts, rgb in media.read_frames(src[0], src[1], length * src[2], 12.5, 960 if wide else 480, cancel=cancel, light=True):
                        for f in lm(rgb, int(ts * 1000)):
                            near = min(tracks, key=lambda q: abs(q["x"] - f["x"]), default=None)
                            if near is None or abs(near["x"] - f["x"]) > 0.6 * max(f["w"], 0.05):
                                near = {"x": f["x"], "h": [], "m": []}
                                tracks.append(near)
                            near["x"] = 0.8 * near["x"] + 0.2 * f["x"]
                            near["h"].append(f["h"])
                            near["m"].append(max(f["mouth"], 0.25 * f.get("jaw", 0)))
                finally:
                    lm.close()
                row = []
                for q in tracks:
                    if len(q["m"]) >= 20:
                        m = np.array(q["m"])
                        hp = m - smooth(m, 9)                    # речь — быстрые движения, а не открытый рот
                        row.append((q["x"], float(np.sqrt(np.mean(hp ** 2))), k, float(np.median(q["h"]))))
                if row:
                    data.append(row)
        if not data:
            return
        mains = [max(r, key=lambda q: q[3]) for r in data]
        v.lips = [float(np.mean([m[1] for m in mains if m[2] == k])) if any(m[2] == k for m in mains) else 0.0 for k in range(K)]
        spots: List[List[Tuple[float, float, int]]] = []         # лица на общем плане — по месту в кадре
        for r in data:
            for x, e, k, h in r:
                s = next((s for s in spots if abs(np.mean([q[0] for q in s]) - x) < 0.1), None)
                (s.append((x, e, k)) if s is not None else spots.append([(x, e, k)]))
        v.many = [(float(np.mean([q[0] for q in s])),
                   [float(np.mean([q[1] for q in s if q[2] == k])) if any(q[2] == k for q in s) else 0.0 for k in range(K)])
                  for s in spots if len(s) >= 0.4 * len(data)]
    with ThreadPoolExecutor(max_workers=threads()) as ex:
        list(ex.map(one, cams))


def speakers(tl: Timeline, cams: Sequence[int], on: np.ndarray, want: int = 36, length: float = 2.6, enough: int = 5,
             progress: Optional[Callable[[float], None]] = None, cancel=None) -> List[Tuple[float, float, int]]:
    """Микрофон один на всех, зато у каждого своя камера. Смотрим короткие места по всей записи: у кого шевелятся губы, тот и говорит.
    Возвращает [(начало, конец, камера)]. Где спорно — молчим."""
    n = int(length * RATE)
    cover = np.zeros(len(on), int)
    for ci in cams:
        for a, b in tl.vtrack(ci).coverage():
            cover[int(a / tl.fps * RATE):int(b / tl.fps * RATE)] += 1
    c = np.concatenate([[0], np.cumsum(on & (cover == max(1, cover.max())))])
    talk = (c[n:] - c[:-n]) / n if len(on) > n else np.zeros(0)
    good, times = np.flatnonzero(talk > 0.85), []
    for i in good[np.linspace(0, len(good) - 1, want).astype(int)] if len(good) else []:
        if not times or i / RATE - times[-1] > length:
            times.append(float(i) / RATE)
    done, lock = [0], threading.Lock()

    def one(q) -> float:
        ci, t = q
        if cancel is not None and cancel.is_set():
            raise media.Cancelled()
        src, m = source_at(tl.vtrack(ci), t), []
        if src:
            lm = Landmarker(2, True)
            try:
                for ts, rgb in media.read_frames(src[0], src[1], length * src[2], 12.5, 480, cancel=cancel, light=True):
                    f = lm(rgb, int(ts * 1000))
                    if f:
                        m.append(max(f[0]["mouth"], 0.25 * f[0].get("jaw", 0)))
            finally:
                lm.close()
        with lock:
            done[0] += 1
            if progress:
                progress(min(1.0, done[0] / (len(times) * len(cams))))
        x = np.array(m)
        return float(np.sqrt(np.mean((x - smooth(x, 9)) ** 2))) if len(m) >= 15 else 0.0
    # порядок вразнобой по всей записи: как только примеров на каждого достаточно, дальше не смотрим
    order = [times[i] for s in range(3) for i in range(s, len(times), 3)]
    rows: List[List[float]] = []
    res: List[Tuple[float, float, int]] = []
    with ThreadPoolExecutor(max_workers=threads()) as ex:
        for k in range(0, len(order), 12):
            part = order[k:k + 12]
            got = list(ex.map(one, [(ci, t) for t in part for ci in cams]))
            rows += [got[i:i + len(cams)] for i in range(0, len(got), len(cams))]
            res = _by_mouth(order, np.array(rows), cams, length)
            if min(sum(q[2] == c for q in res) for c in cams) >= enough:
                break
    return sorted(res)


def _by_mouth(times: Sequence[float], got: np.ndarray, cams: Sequence[int], length: float) -> List[Tuple[float, float, int]]:
    usual = np.median(got, axis=0)                                # у одного лицо крупнее, у другого усы: мерка у каждой камеры своя
    peak = np.maximum(np.percentile(got, 90, axis=0), 0.004)
    res: List[Tuple[float, float, int]] = []
    for t, row in zip(times, got):
        r = row / peak
        k = int(r.argmax())
        if row[k] >= 0.004 and r[k] >= 0.4 and r[k] >= 1.5 * np.sort(r)[-2] and row[k] >= 1.15 * min(usual[k], peak[k] / 1.2):
            res.append((t, t + length, int(cams[k])))
    return res


def assign(views: Dict[int, CamView], K: int) -> Tuple[Dict[int, str], Dict[int, float]]:
    """Роли камер: wide | S1 | S1+S2 | all (оператор ведёт того, кто говорит) и уверенность 0..1."""
    role, sure = {}, {}
    loud = max([max(v.lips) for v in views.values() if v.lips] or [0.0])
    sizes = [v.size for v in views.values() if v.size > 0]
    big = max(sizes) if sizes else 0.0
    for ci, v in views.items():
        if big <= 0:                                             # лиц нет ни на одной камере — гадать не по чему
            role[ci], sure[ci] = "", 0.0
            continue
        if v.seen < 0.34:                                        # на этой камере не видно: снято издалека или со спины
            role[ci], sure[ci] = "wide", 0.5
            continue
        if v.faces >= 2 and K >= 2:
            who = set()
            for _, e in v.many:
                if max(e) > 0:
                    k = int(np.argmax(e))
                    rest = sorted(e)[-2] if K > 1 else 0
                    if e[k] > 1.25 * rest:
                        who.add(k)
            if K > 2 and 2 <= len(who) < K and v.faces < K:
                role[ci], sure[ci] = "+".join(f"S{k + 1}" for k in sorted(who)), 0.6
            else:
                role[ci], sure[ci] = "wide", 0.9
            continue
        if K == 1:
            role[ci], sure[ci] = ("wide" if v.size < 0.5 * big else "S1"), 0.8
            continue
        if not v.lips or max(v.lips) <= 0:
            role[ci], sure[ci] = "", 0.0
            continue
        k = int(np.argmax(v.lips))
        rest = sorted(v.lips)[-2]
        if min(v.lips) > 0.6 * max(v.lips) and max(v.lips) > 0.5 * loud:      # кто бы ни говорил, губы в кадре шевелятся
            role[ci], sure[ci] = "all", 0.4
            continue
        r = v.lips[k] / (rest + 1e-4)
        role[ci], sure[ci] = f"S{k + 1}", float(np.clip((r - 1.0) / 1.2, 0, 1))
    return role, sure
