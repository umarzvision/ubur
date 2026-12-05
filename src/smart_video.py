# -*- coding: utf-8 -*-
"""
uBur v2 — анализ картинки каждой камеры.

Метрики (по каждой камере, на таймлайне секвенции):
  focus   — резкость (по лицу, если найдено; иначе по центру кадра), относительно нормы этой камеры
  shake   — глобальный сдвиг кадра (толчок/тряска/панорама), фазовая корреляция
  expo    — пересвет/недосвет
  face    — есть ли лицо в кадре
  eyes    — закрыты ли глаза (MediaPipe)
  yaw     — поворот головы (MediaPipe), отклонение от обычного для камеры
  expr    — выразительность лица: улыбка/удивление/брови (MediaPipe; грубо — OpenCV)

Детекторы лиц подключаются по возможности:
  1) MediaPipe FaceLandmarker (pip install mediapipe) — лица, глаза, поворот, эмоции (blendshapes)
  2) OpenCV (pip install opencv-python) — только лица и улыбка (каскады Хаара)
  3) только numpy — фокус, тряска, экспозиция
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

import autocut_core as ac

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(HERE, "models")
MP_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
                "face_landmarker/float16/1/face_landmarker.task")
AN_W = 384  # ширина кадра для анализа


# --------------------------------------------------------------------------------------
# Детекторы лиц
# --------------------------------------------------------------------------------------
class FaceBackend:
    name = "none"

    def new_clip(self):
        pass

    def detect(self, rgb: np.ndarray, ts_ms: int) -> Optional[dict]:
        return None


class MediaPipeBackend(FaceBackend):
    name = "mediapipe"

    def __init__(self, model_path: str):
        import mediapipe as mp  # noqa
        self.mp = mp
        self.model_path = model_path
        # Читаем модель сами: MediaPipe на Windows не открывает пути с кириллицей и «!»
        with open(model_path, "rb") as f:
            self.model_buf = f.read()
        self.lm = None

    def new_clip(self):
        if self.lm is not None:
            self.lm.close()
        mp = self.mp
        opts = mp.tasks.vision.FaceLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_buffer=self.model_buf),
            running_mode=mp.tasks.vision.RunningMode.VIDEO, num_faces=3,
            output_face_blendshapes=True, output_facial_transformation_matrixes=True)
        self.lm = mp.tasks.vision.FaceLandmarker.create_from_options(opts)
        self.last_ts = -1

    def detect(self, rgb, ts_ms):
        if ts_ms <= self.last_ts:
            ts_ms = self.last_ts + 1
        self.last_ts = ts_ms
        img = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        res = self.lm.detect_for_video(img, ts_ms)
        if not res.face_landmarks:
            return None
        h, w = rgb.shape[:2]
        # самое крупное лицо
        best, best_area = 0, -1.0
        for k, lms in enumerate(res.face_landmarks):
            xs = [p.x for p in lms]
            ys = [p.y for p in lms]
            area = (max(xs) - min(xs)) * (max(ys) - min(ys))
            if area > best_area:
                best, best_area = k, area
        lms = res.face_landmarks[best]
        xs = [p.x for p in lms]
        ys = [p.y for p in lms]
        box = (int(max(0, min(xs)) * w), int(max(0, min(ys)) * h), int(min(1, max(xs)) * w), int(min(1, max(ys)) * h))
        bs = {c.category_name: c.score for c in res.face_blendshapes[best]} if res.face_blendshapes else {}
        eyes = (bs.get("eyeBlinkLeft", 0) + bs.get("eyeBlinkRight", 0)) / 2.0
        smile = (bs.get("mouthSmileLeft", 0) + bs.get("mouthSmileRight", 0)) / 2.0
        brow = bs.get("browInnerUp", 0)
        wide = (bs.get("eyeWideLeft", 0) + bs.get("eyeWideRight", 0)) / 2.0
        expr = max(smile, 0.8 * brow, 0.8 * wide)
        yaw = 0.0
        if res.facial_transformation_matrixes:
            m = np.array(res.facial_transformation_matrixes[best])
            yaw = math.degrees(math.atan2(m[0, 2], m[2, 2]))
        return {"box": box, "eyes": eyes, "smile": smile, "expr": expr, "yaw": yaw, "n": len(res.face_landmarks)}


class OpenCVBackend(FaceBackend):
    name = "opencv"

    def __init__(self):
        import cv2  # noqa
        self.cv2 = cv2
        d = getattr(getattr(cv2, "data", None), "haarcascades", "")
        self.face = cv2.CascadeClassifier(os.path.join(d, "haarcascade_frontalface_default.xml"))
        self.prof = cv2.CascadeClassifier(os.path.join(d, "haarcascade_profileface.xml"))
        self.smile = cv2.CascadeClassifier(os.path.join(d, "haarcascade_smile.xml"))
        if self.face.empty():
            raise RuntimeError("в этой сборке OpenCV нет каскадов лиц")

    def detect(self, rgb, ts_ms):
        cv2 = self.cv2
        g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        h, w = g.shape
        faces = self.face.detectMultiScale(g, 1.15, 5, minSize=(max(20, w // 16), max(20, w // 16)))
        if len(faces) == 0:
            faces = self.prof.detectMultiScale(g, 1.15, 5, minSize=(max(20, w // 16), max(20, w // 16)))
        if len(faces) == 0:
            return None
        x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
        roi = g[y + fh // 2:y + fh, x:x + fw]
        sm = self.smile.detectMultiScale(roi, 1.6, 20, minSize=(fw // 4, fh // 8)) if roi.size else []
        smile = 0.7 if len(sm) else 0.0
        return {"box": (int(x), int(y), int(x + fw), int(y + fh)), "eyes": None, "smile": smile,
                "expr": smile, "yaw": None, "n": len(faces)}


def make_face_backend(log: Callable[[str], None] = print, allow_download: bool = True) -> FaceBackend:
    try:
        import mediapipe  # noqa
        path = os.path.join(MODEL_DIR, "face_landmarker.task")
        if not os.path.exists(path) and allow_download:
            os.makedirs(MODEL_DIR, exist_ok=True)
            log("Скачиваю модель лиц MediaPipe (один раз, ~4 МБ)…")
            urllib.request.urlretrieve(MP_MODEL_URL, path + ".part")
            os.replace(path + ".part", path)
        if os.path.exists(path) and os.path.getsize(path) < 1_000_000:
            os.remove(path)  # недокачанная модель
            if allow_download:
                urllib.request.urlretrieve(MP_MODEL_URL, path + ".part")
                os.replace(path + ".part", path)
        if os.path.exists(path):
            b = MediaPipeBackend(path)
            b.new_clip()  # пробный запуск: если модель не грузится — сразу уйдём на OpenCV
            return b
    except Exception as e:
        log(f"MediaPipe недоступен ({e}); пробую OpenCV")
    try:
        return OpenCVBackend()
    except Exception as e:
        log(f"OpenCV: {e}")
        log("Детектор лиц недоступен (нет mediapipe/opencv) — анализ только фокуса, тряски и экспозиции.")
        return FaceBackend()


# --------------------------------------------------------------------------------------
# Метрики кадра (numpy)
# --------------------------------------------------------------------------------------
def _gray(rgb: np.ndarray) -> np.ndarray:
    return (rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114).astype(np.float32)


def _lap_var(g: np.ndarray) -> float:
    if g.shape[0] < 5 or g.shape[1] < 5:
        return 0.0
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(lap.var())


def _small(g: np.ndarray, w: int = 128) -> np.ndarray:
    h0, w0 = g.shape
    f = max(1, w0 // w)
    hh, ww = h0 // f * f, w0 // f * f
    return g[:hh, :ww].reshape(hh // f, f, ww // f, f).mean(axis=(1, 3))


def _phase_shift(a: np.ndarray, b: np.ndarray) -> float:
    """Глобальный сдвиг кадра (доля ширины): медиана по блокам 3×3 — устойчиво к статичным титрам и движению людей."""
    H, Wd = a.shape
    bh, bw = H // 3, Wd // 3
    if bh < 8 or bw < 8:
        return _phase_shift_block(a, b) * a.shape[1] / Wd
    vals = []
    for i in range(3):
        for j in range(3):
            pa = a[i * bh:(i + 1) * bh, j * bw:(j + 1) * bw]
            pb = b[i * bh:(i + 1) * bh, j * bw:(j + 1) * bw]
            if pa.std() < 2 or pb.std() < 2:      # пустые блоки (небо, стена) не информативны
                continue
            vals.append(_phase_shift_block(pa, pb) * bw / Wd)
    return float(np.median(vals)) if vals else 0.0


def _phase_shift_block(a: np.ndarray, b: np.ndarray) -> float:
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    A = np.fft.fft2((a - a.mean()) * win)
    B = np.fft.fft2((b - b.mean()) * win)
    R = A * np.conj(B)
    R /= np.abs(R) + 1e-9
    r = np.abs(np.fft.ifft2(R))
    y, x = np.unravel_index(int(np.argmax(r)), r.shape)
    if y > a.shape[0] // 2:
        y -= a.shape[0]
    if x > a.shape[1] // 2:
        x -= a.shape[1]
    return math.hypot(x, y) / a.shape[1]


# --------------------------------------------------------------------------------------
# Декодирование видео
# --------------------------------------------------------------------------------------
def _probe_video(path: str) -> Tuple[int, int]:
    try:
        r = subprocess.run([ac.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "json", path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, **ac._NOWIN)
        st = json.loads(r.stdout.decode("utf-8", "replace"))["streams"][0]
        return int(st["width"]), int(st["height"])
    except Exception:
        return 1920, 1080


def iter_frames(path: str, start_s: float, dur_s: float, fps: float, hwaccel: bool = True):
    w0, h0 = _probe_video(path)
    W = AN_W
    H = max(2, int(round(h0 * W / max(1, w0) / 2)) * 2)
    for use_hw in ([True, False] if hwaccel else [False]):
        cmd = [ac.FFMPEG, "-nostdin", "-v", "error"]
        if use_hw:
            cmd += ["-hwaccel", "auto"]
        cmd += ["-ss", f"{max(0.0, start_s):.3f}", "-t", f"{dur_s:.3f}", "-i", path,
                "-vf", f"fps={fps},scale={W}:{H}", "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **ac._NOWIN)
        n = W * H * 3
        k = 0
        try:
            while True:
                buf = proc.stdout.read(n)
                if len(buf) < n:
                    break
                yield k / fps, np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                k += 1
        finally:
            proc.stdout.close()
            proc.stderr.read()
            proc.wait()
        if k > 0 or not use_hw:
            return


# --------------------------------------------------------------------------------------
# Анализ камеры
# --------------------------------------------------------------------------------------
@dataclass
class CamMetrics:
    """Ряды на таймлайне (AN_RATE в секунду). NaN — нет клипа."""
    focus: np.ndarray
    shake: np.ndarray
    expo: np.ndarray
    face: np.ndarray
    eyes: np.ndarray
    yaw: np.ndarray
    expr: np.ndarray
    smile: np.ndarray
    backend: str = "none"

    def to_npz(self, path):
        np.savez_compressed(path, **{k: getattr(self, k) for k in ("focus", "shake", "expo", "face", "eyes", "yaw", "expr", "smile")},
                            backend=np.array(self.backend))

    @classmethod
    def from_npz(cls, path):
        d = np.load(path, allow_pickle=False)
        return cls(*(d[k] for k in ("focus", "shake", "expo", "face", "eyes", "yaw", "expr", "smile")), backend=str(d["backend"]))


def analyze_camera(info: "ac.SeqInfo", track: "ac.VTrack", fps: float, backend: FaceBackend,
                   progress: Optional[Callable[[str], None]] = None, hwaccel: bool = True) -> CamMetrics:
    T = int(math.ceil(info.duration / info.fps * ac.AN_RATE)) + 1
    arrs = {k: np.full(T, np.nan) for k in ("focus", "shake", "expo", "face", "eyes", "yaw", "expr", "smile")}
    for ci, c in enumerate(track.clips):
        if not c.enabled or not c.path or not os.path.isfile(c.path):
            continue
        backend.new_clip()
        start_s = c.inp / (c.clip_fps or info.fps)
        dur_s = (c.end - c.start) / info.fps * (c.ratio if c.ratio > 0 else 1.0)
        t_seq0 = c.start / info.fps
        prev_small = None
        samples = []
        for ts, rgb in iter_frames(c.path, start_s, dur_s, fps, hwaccel):
            g = _gray(rgb)
            h, w = g.shape
            fd = backend.detect(rgb, int(ts * 1000))
            if fd:
                x0, y0, x1, y1 = fd["box"]
                roi = g[max(0, y0):max(y0 + 2, y1), max(0, x0):max(x0 + 2, x1)]
                focus = _lap_var(roi) if roi.size > 400 else _lap_var(g[h // 4:3 * h // 4, w // 4:3 * w // 4])
            else:
                focus = _lap_var(g[h // 4:3 * h // 4, w // 4:3 * w // 4])
            sm = _small(g, 192)
            shake = _phase_shift(prev_small, sm) if prev_small is not None and prev_small.shape == sm.shape else 0.0
            prev_small = sm
            lum = g / 255.0
            m = float(lum.mean())
            clip_frac = float(((lum > 0.98) | (lum < 0.02)).mean())
            expo = max(0.0, (0.08 - m) / 0.08, (m - 0.9) / 0.1, (clip_frac - 0.25) / 0.5)
            t_seq = t_seq0 + ts / (c.ratio if c.ratio > 0 else 1.0)
            samples.append((t_seq, focus, shake, min(1.0, expo),
                            1.0 if fd else 0.0,
                            (fd["eyes"] if fd and fd.get("eyes") is not None else np.nan),
                            (fd["yaw"] if fd and fd.get("yaw") is not None else np.nan),
                            (fd["expr"] if fd else 0.0) if backend.name != "none" else np.nan,
                            (fd["smile"] if fd else 0.0) if backend.name != "none" else np.nan))
        if progress:
            progress(f"Камера V{track.index}: клип {ci + 1}/{len(track.clips)} — {len(samples)} кадров")
        if not samples:
            continue
        S = np.array(samples, dtype=float)
        i0 = int(round(c.start / info.fps * ac.AN_RATE))
        i1 = min(T, int(round(c.end / info.fps * ac.AN_RATE)))
        tt = np.arange(i0, i1) / ac.AN_RATE
        idx = np.clip(np.searchsorted(S[:, 0], tt) - 1, 0, len(S) - 1)   # удержание ближайшего предыдущего
        for k, name in enumerate(("focus", "shake", "expo", "face", "eyes", "yaw", "expr", "smile"), 1):
            arrs[name][i0:i1] = S[idx, k]
    return CamMetrics(**arrs, backend=backend.name)


# --------------------------------------------------------------------------------------
# Из метрик — «брак» камеры 0..1 и причина
# --------------------------------------------------------------------------------------
REASONS = {1: "расфокус", 2: "тряска", 3: "экспозиция", 4: "нет лица", 5: "глаза закрыты", 6: "отвернулся"}


def badness(m: CamMetrics, role: str, s) -> Tuple[np.ndarray, np.ndarray]:
    """Возвращает (bad 0..1, reason code) по таймлайну."""
    T = len(m.focus)
    valid = ~np.isnan(m.focus)
    bad = np.zeros(T)
    why = np.zeros(T, dtype=np.int8)
    if not valid.any():
        return bad, why

    def upd(score, code):
        nonlocal bad, why
        score = np.nan_to_num(score, nan=0.0)
        mask = score > bad
        bad = np.where(mask, score, bad)
        why = np.where(mask & (score > 0.3), code, why)

    # расфокус: относительно нормы этой камеры (80-й перцентиль резкости)
    f = m.focus.copy()
    ref = np.nanpercentile(f[valid], 80)
    if ref > 1e-6:
        rel = f / ref
        thr = 0.30 + 0.35 * s.defocus_sens        # sens 0.5 -> порог 0.475 от нормы
        upd(np.clip((thr - rel) / (thr * 0.6), 0, 1), 1)
    # тряска / толчок
    sh_thr = 0.025 - 0.017 * s.shake_sens         # доля ширины за шаг анализа (sens 0.5 -> 1.65%)
    sh = _smooth(np.nan_to_num(m.shake), int(1.0 * ac.AN_RATE))
    upd(np.clip((sh - sh_thr) / sh_thr, 0, 1), 2)
    # экспозиция
    upd(np.clip(m.expo, 0, 1), 3)
    # «нет лица» считаем браком только с надёжным детектором (MediaPipe): каскады OpenCV теряют лица в 3/4
    has_face_data = m.backend == "mediapipe" and not np.all(np.isnan(m.expr))
    if role != ac.WIDE and has_face_data and s.need_face:
        noface = 1.0 - _smooth(np.nan_to_num(m.face, nan=1.0), int(1.0 * ac.AN_RATE))
        upd(np.clip((noface - 0.5) / 0.4, 0, 1), 4)
    if role != ac.WIDE and s.eyes_closed_cover and not np.all(np.isnan(m.eyes)):
        ey = np.nan_to_num(m.eyes, nan=0.0)
        closed = _min_run(ey > 0.55, int(0.6 * ac.AN_RATE))      # закрыты дольше 0,6 с (не моргание)
        upd(closed * 0.9, 5)
    if role != ac.WIDE and s.look_away_cover and not np.all(np.isnan(m.yaw)):
        y = m.yaw.copy()
        med = np.nanmedian(y)
        dev = np.abs(np.nan_to_num(y - med, nan=0.0))
        upd(np.clip((dev - 35) / 25, 0, 1) * 0.7, 6)
    bad[~valid] = 0
    return bad, why


def _smooth(x: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return x
    return np.convolve(x, np.ones(k) / k, mode="same")


def _min_run(mask: np.ndarray, k: int) -> np.ndarray:
    """1 там, где mask истинна непрерывно не меньше k отсчётов."""
    out = np.zeros(len(mask))
    t, n = 0, len(mask)
    while t < n:
        if mask[t]:
            t0 = t
            while t < n and mask[t]:
                t += 1
            if t - t0 >= k:
                out[t0:t] = 1.0
        t += 1
    return out


def analyze_cameras(info, v_roles: Dict[int, str], s, cache_dir: str, progress=None) -> Dict[int, CamMetrics]:
    log = progress or (lambda m: None)
    os.makedirs(cache_dir, exist_ok=True)
    backend = None
    out: Dict[int, CamMetrics] = {}
    tracks = {t.index: t for t in info.video}
    for vi, role in sorted(v_roles.items()):
        tr = tracks.get(vi)
        if tr is None:
            continue
        key = "|".join(f"{c.path}:{os.path.getmtime(c.path) if c.path and os.path.exists(c.path) else 0}:{c.start}:{c.end}:{c.inp}"
                       for c in tr.clips) + f"|{s.video_fps}|{info.duration}"
        h = ac_hash(key)
        cpath = os.path.join(cache_dir, f"video_V{vi}_{h}.npz")
        if os.path.exists(cpath):
            try:
                out[vi] = CamMetrics.from_npz(cpath)
                log(f"Камера V{vi}: анализ из кэша")
                continue
            except Exception:
                pass
        if backend is None:
            backend = make_face_backend(log)
            log(f"Детектор лиц: {backend.name}")
        log(f"Анализ картинки V{vi} ({'общий' if role == ac.WIDE else role})…")
        m = analyze_camera(info, tr, s.video_fps, backend, log, hwaccel=s.hwaccel)
        try:
            m.to_npz(cpath)
        except Exception:
            pass
        out[vi] = m
    return out


def ac_hash(s: str) -> str:
    import hashlib
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:12]
