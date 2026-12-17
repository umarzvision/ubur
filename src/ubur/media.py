# -*- coding: utf-8 -*-
"""ffmpeg/ffprobe: сведения о файлах, звук, кадры. Плюс кэш анализа на диске."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np

from . import ROOT

_NOWIN = {"creationflags": 0x08000000} if os.name == "nt" else {}   # без чёрных окон в Windows


class Cancelled(Exception):
    """Пользователь нажал «Остановить»."""


class MediaError(RuntimeError):
    """Понятная человеку ошибка чтения файла."""


# ---------------------------------------------------------------------------------- инструменты
def _find_tool(name: str) -> str:
    for env in ("UBUR_" + name.upper(), "AUTOCUT_" + name.upper()):
        p = os.environ.get(env)
        if p and os.path.isfile(p):
            return p
    exe = name + (".exe" if os.name == "nt" else "")
    # Premiere на Mac запускает панели с урезанным PATH — папки Homebrew проверяем явно
    for cand in (os.path.join(ROOT, "ffmpeg", "bin", exe), os.path.join(ROOT, "ffmpeg", exe), os.path.join(ROOT, exe),
                 os.path.expanduser("~/.homebrew/bin/" + exe), "/opt/homebrew/bin/" + exe, "/usr/local/bin/" + exe):
        if os.path.isfile(cand):
            return cand
    return shutil.which(name) or name


FFMPEG = _find_tool("ffmpeg")
FFPROBE = _find_tool("ffprobe")


def check_ffmpeg() -> Optional[str]:
    """None — всё хорошо, иначе текст для человека."""
    for tool in (FFMPEG, FFPROBE):
        try:
            subprocess.run([tool, "-version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=60, **_NOWIN)
        except Exception:
            return "Не запускается ffmpeg. Запустите установщик uBur ещё раз — он поставит всё нужное."
    return None


def plain_path(p: str) -> str:
    """Premiere в Windows отдаёт пути с приставкой \\\\?\\ — в ссылках и на экране она лишняя."""
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    return p[4:] if p.startswith("\\\\?\\") else p


# ---------------------------------------------------------------------------------- кэш
def cache_dir() -> str:
    """Кэш живёт отдельно от проекта: не засоряет папки и не тормозит на внешнем диске."""
    d = os.environ.get("UBUR_CACHE")
    if not d:
        if os.name == "nt":
            d = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "uBur", "cache")
        elif sys.platform == "darwin":
            d = os.path.expanduser("~/Library/Caches/uBur")
        else:
            d = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "ubur")
    os.makedirs(d, exist_ok=True)
    return d


def digest(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:16]


def file_key(path: str) -> str:
    """Отпечаток файла: путь не важен (диск могли переименовать), важны имя, размер и время."""
    st = os.stat(path)
    return digest(os.path.basename(path).lower(), st.st_size, int(st.st_mtime))


def cache_path(kind: str, *key) -> str:
    return os.path.join(cache_dir(), f"{kind}_{digest(*key)}")


def clean_cache(max_days: int = 60, max_gb: float = 3.0) -> None:
    try:
        files = []
        for f in os.listdir(cache_dir()):
            p = os.path.join(cache_dir(), f)
            if os.path.isfile(p):
                st = os.stat(p)
                files.append((st.st_mtime, st.st_size, p))
        files.sort(reverse=True)
        total, now = 0, time.time()
        for mt, size, p in files:
            total += size
            if now - mt > max_days * 86400 or total > max_gb * 1e9:
                os.remove(p)
    except OSError:
        pass


def save_npz(path: str, **arrays) -> None:
    """Запись целиком или никак: прерванный анализ не оставит битый кэш."""
    tmp = path + f".{os.getpid()}.tmp.npz"
    try:
        np.savez(tmp, **arrays)
        os.replace(tmp, path if path.endswith(".npz") else path + ".npz")
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def load_npz(path: str) -> Optional[Dict[str, np.ndarray]]:
    p = path if path.endswith(".npz") else path + ".npz"
    if not os.path.exists(p):
        return None
    try:
        with np.load(p, allow_pickle=False) as d:
            res = {k: d[k] for k in d.files}
        os.utime(p)                      # недавно нужен — не удалять
        return res
    except Exception:
        return None


# ---------------------------------------------------------------------------------- ffprobe
_probe_mem: Dict[str, dict] = {}
_probe_lock = threading.Lock()


def _rate(s: Optional[str]) -> float:
    try:
        a, b = (s or "0/1").split("/")
        return float(a) / float(b) if float(b) else 0.0
    except ValueError:
        return 0.0


def probe(path: str) -> dict:
    """{duration, audio:[каналов…], audio_codec, rate, video:{w,h,fps,rotation}|None, created, timecode, tags}"""
    try:
        key = path + "|" + file_key(path)
    except OSError:
        raise MediaError(f"Файл не найден: {path}")
    with _probe_lock:
        if key in _probe_mem:
            return _probe_mem[key]
    what = ("format=duration:format_tags:stream=index,codec_type,codec_name,channels,sample_rate,width,height,"
            "avg_frame_rate,r_frame_rate,duration,start_time,disposition:stream_tags")
    for extra in (":stream_side_data=rotation", ""):              # старый ffprobe (4.x) про поворот спросить не даёт
        r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", what + extra, "-of", "json", path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_NOWIN)
        if r.returncode == 0 or b"Failed to set value" not in r.stderr:
            break
    try:
        d = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        d = {}
    streams = d.get("streams", [])
    if not streams:
        raise MediaError(f"Не удалось прочитать «{os.path.basename(path)}»: " +
                         (r.stderr.decode("utf-8", "replace").strip().splitlines() or ["неизвестный формат"])[-1][:200])
    fmt = d.get("format", {})
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    tc = tags.get("timecode")
    for s in streams:
        tc = tc or {k.lower(): v for k, v in (s.get("tags") or {}).items()}.get("timecode")
    v = None
    if video:
        s = video[0]
        fps = _rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate"))
        rot = 0
        for sd in s.get("side_data_list") or []:
            if "rotation" in sd:
                rot = int(sd["rotation"])
        v = {"w": int(s.get("width") or 0), "h": int(s.get("height") or 0), "fps": fps, "rotation": rot,
             "codec": s.get("codec_name"), "start": float(s.get("start_time") or 0)}
    durs = [fmt.get("duration")] + [s.get("duration") for s in streams]
    res = {"path": path, "duration": max([float(x) for x in durs if x not in (None, "N/A")] or [0.0]),
           "audio": [int(s.get("channels") or 1) for s in audio],
           "rate": int(float(audio[0].get("sample_rate") or 48000)) if audio else 0,
           "audio_codec": audio[0].get("codec_name") if audio else None,
           "video": v, "created": tags.get("creation_time") or "", "timecode": tc or "", "tags": tags}
    with _probe_lock:
        _probe_mem[key] = res
    return res


# ---------------------------------------------------------------------------------- звук
def read_audio(path: str, start: float, dur: float, sr: int, channels: Optional[Sequence[int]] = None,
               cancel: Optional[threading.Event] = None, block_s: float = 20.0) -> Iterator[np.ndarray]:
    """Куски звука float32 формы (каналы, сэмплы). channels — сквозные номера каналов файла (0…), None — сведение в моно."""
    info = probe(path)
    if not info["audio"]:
        raise MediaError(f"В файле «{os.path.basename(path)}» нет звука")
    cmd = [FFMPEG, "-nostdin", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.5f}"]
    if dur > 0:
        cmd += ["-t", f"{dur:.5f}"]
    cmd += ["-i", path, "-vn", "-sn", "-dn"]
    total = sum(info["audio"])
    if channels is None:
        cmd += ["-map", "0:a:0", "-ac", "1"]
        n_ch, pick = 1, None
    else:
        want = [min(max(0, c), total - 1) for c in channels]
        if len(info["audio"]) == 1:
            cmd += ["-map", "0:a:0"]
            n_ch, pick = info["audio"][0], want
            if n_ch > 2:                              # многоканальный WAV: без «умного» микширования раскладок
                cmd += ["-af", f"aresample={sr}"]
        else:                                          # несколько аудиопотоков (камеры Sony/Canon MXF и т. п.)
            used, at, sel = [], 0, {}
            for k, n in enumerate(info["audio"]):
                for c in range(n):
                    if at + c in want:
                        if k not in used:
                            used.append(k)
                        sel[at + c] = (k, c)
                at += n
            base, pos = {}, 0
            for k in used:
                base[k] = pos
                pos += info["audio"][k]
            pick, n_ch = [base[sel[w][0]] + sel[w][1] for w in want], pos
            if len(used) == 1:
                cmd += ["-map", f"0:a:{used[0]}"]
            else:
                cmd += ["-filter_complex", "".join(f"[0:a:{k}]" for k in used) + f"amerge=inputs={len(used)}[m]", "-map", "[m]"]
    cmd += ["-ar", str(sr), "-f", "f32le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_NOWIN)
    errs: List[bytes] = []
    th = threading.Thread(target=lambda: errs.append(p.stderr.read()), daemon=True)
    th.start()
    size = int(sr * block_s) * 4 * n_ch
    got, rem = 0, b""
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            data = p.stdout.read(size)
            if not data:
                break
            data = rem + data
            k = len(data) // (4 * n_ch) * (4 * n_ch)
            rem = data[k:]
            x = np.frombuffer(data[:k], dtype=np.float32).reshape(-1, n_ch).T
            got += x.shape[1]
            yield x if pick is None else x[pick]
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
        p.wait()
        th.join(2)
    if got == 0:
        msg = (b"".join(errs)).decode("utf-8", "replace").strip().splitlines()
        raise MediaError(f"Не читается звук «{os.path.basename(path)}»" + (": " + msg[-1][:200] if msg else ""))


def load_audio(path: str, start: float, dur: float, sr: int, channels=None, cancel=None) -> np.ndarray:
    parts = list(read_audio(path, start, dur, sr, channels, cancel))
    return np.concatenate(parts, axis=1) if parts else np.zeros((1, 0), np.float32)


# ---------------------------------------------------------------------------------- видео
_hw_ok: Dict[str, bool] = {}


def _fit_size(path: str, width: int) -> Tuple[int, int, str]:
    v = probe(path)["video"]
    if not v:
        raise MediaError(f"В файле «{os.path.basename(path)}» нет видео")
    w0, h0 = (v["h"], v["w"]) if abs(v["rotation"]) in (90, 270) else (v["w"], v["h"])
    W = int(width) // 2 * 2
    return W, max(2, int(round(h0 * W / max(1, w0) / 2)) * 2), str(v["codec"])


def read_frames(path: str, start: float, dur: float, fps: float, width: int, hwaccel: bool = True,
                cancel: Optional[threading.Event] = None, light: bool = False) -> Iterator[Tuple[float, np.ndarray]]:
    """Кадры (секунда от start, RGB uint8) шириной width. light — без промежуточных кадров: для губ хватает, а 4K идёт вдвое быстрее."""
    W, H, key = _fit_size(path, width)
    tries = [True, False] if hwaccel and _hw_ok.get(key, True) else [False]
    for hw in tries:
        cmd = [FFMPEG, "-nostdin", "-v", "error"]
        if hw:
            cmd += ["-hwaccel", "auto"]
        if light and (probe(path)["video"] or {}).get("fps", 0) > 45:
            cmd += ["-skip_frame", "noref"]
        cmd += ["-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}", "-i", path, "-an", "-sn", "-dn",
                "-vf", f"fps={fps:.4f},scale={W}:{H}:flags=fast_bilinear", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=W * H * 6, **_NOWIN)
        n, k = W * H * 3, 0
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                buf = p.stdout.read(n)
                if len(buf) < n:
                    break
                yield k / fps, np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                k += 1
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()
            p.wait()
        if k > 0:
            return
        if hw:
            _hw_ok[key] = False


def read_keys(path: str, start: float, dur: float, width: int, cancel: Optional[threading.Event] = None) -> Iterator[Tuple[float, np.ndarray]]:
    """Только опорные кадры: (секунда файла, RGB). В десятки раз быстрее чтения подряд, и диск почти не занят.

    Время кадров берём не у декодера: без промежуточных кадров он отдаёт их с опозданием и с чужими метками. Тот же ffmpeg
    вторым выходом печатает время самих пакетов, а порядок у кадров и пакетов один."""
    W, H, key = _fit_size(path, width)
    for hw in ([True, False] if _hw_ok.get(key, True) else [False]):
        cmd = [FFMPEG, "-nostdin", "-v", "error"] + (["-hwaccel", "auto"] if hw else [])
        cmd += ["-noaccurate_seek", "-discard", "nokey", "-skip_frame", "nokey", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}", "-i", path,
                "-map", "0:v:0"] + _passthrough() + ["-vf", f"scale={W}:{H}:flags=fast_bilinear", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
                "-map", "0:v:0", "-c", "copy", "-copypriorss", "1", "-flush_packets", "1", "-f", "framecrc", "pipe:2"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=W * H * 6, **_NOWIN)
        times: List[float] = []
        more = threading.Condition()

        def listen(err=p.stderr, times=times):
            tb, shift = 1.0, None
            for raw in iter(err.readline, b""):
                s = raw.decode("ascii", "replace").strip()
                if s.startswith("#tb 0:"):
                    tb = _rate(s.split(":", 1)[1].strip())
                elif s[:2] == "0,":
                    try:
                        dts, pts = (int(x) for x in s.split(",")[1:3])
                    except ValueError:
                        continue
                    shift = pts - dts if shift is None else shift        # у первого пакета метка верна, у следующих — не всегда
                    with more:
                        times.append((dts + shift) * tb)
                        more.notify()
            with more:
                times.append(float("inf"))                             # конец списка
                more.notify()
        th = threading.Thread(target=listen, daemon=True)
        th.start()
        n, k = W * H * 3, 0
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                buf = p.stdout.read(n)
                if len(buf) < n:
                    break
                with more:
                    while len(times) <= k and more.wait(20):
                        pass
                    t = times[k] if k < len(times) else float("inf")
                if t == float("inf"):
                    break
                yield max(0.0, start) + t, np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                k += 1
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()
            p.wait()
            th.join(2)
        if k > 0:
            return
        if hw:
            _hw_ok[key] = False


_vsync: List[str] = []


def _passthrough() -> List[str]:
    """«Кадры как есть» в старых и новых ffmpeg называется по-разному."""
    if not _vsync:
        try:
            s = subprocess.run([FFMPEG, "-version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, **_NOWIN).stdout.decode("utf-8", "replace")
            v = re.search(r"version n?(\d+)\.(\d+)", s)
            old = bool(v) and (int(v.group(1)), int(v.group(2))) < (5, 1)
        except Exception:
            old = False
        _vsync.extend(["-vsync", "0"] if old else ["-fps_mode", "passthrough"])
    return list(_vsync)


def key_gap(path: str) -> float:
    """Расстояние между опорными кадрами, с: 0.04 — каждый кадр опорный (ProRes, All-I), 0.5–1 — обычная камера."""
    v = probe(path)["video"]
    if not v:
        return 0.0
    if v["codec"] in ("prores", "dnxhd", "mjpeg", "v210", "rawvideo", "jpeg2000", "cfhd", "dvvideo"):
        return 1.0 / (v["fps"] or 25)
    try:
        r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags", "-read_intervals", "%+6",
                            "-of", "csv=p=0", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, **_NOWIN)
        k = [float(x.split(",")[0]) for x in r.stdout.decode("ascii", "replace").split() if ",K" in x and x[0].isdigit()]
    except (subprocess.TimeoutExpired, ValueError):
        k = []
    return float(np.median(np.diff(sorted(k)))) if len(k) > 1 else 10.0


def pick_frames(path: str, times: Sequence[float], width: int, cancel: Optional[threading.Event] = None,
                near: bool = False) -> Iterator[Tuple[float, np.ndarray]]:
    """Отдельные кадры в заданные секунды — для файлов, где дешевле перематывать, чем читать подряд.
    near — хватит ближайшего опорного кадра: так в разы быстрее."""
    fast = ["-noaccurate_seek", "-skip_frame", "nokey"] if near else []
    W, H, _ = _fit_size(path, width)
    times = list(times)
    if near and len(times) > 1:                                          # пачкой: на Windows каждый лишний запуск ffmpeg — это секунды
        left: List[float] = []
        with ThreadPoolExecutor(max_workers=3) as ex:
            packs = [times[k:k + 8] for k in range(0, len(times), 8)]
            for k in range(0, len(packs), 3):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                for pack, raw in zip(packs[k:k + 3], ex.map(lambda q: _pack(path, q, W, H), packs[k:k + 3])):
                    if raw is None:
                        left += pack
                        continue
                    for i, t in enumerate(pack):
                        yield t, raw[i]
        times = left

    def one(t: float):
        if cancel is not None and cancel.is_set():
            return t, b""
        try:
            return t, subprocess.run([FFMPEG, "-nostdin", "-v", "error", *fast, "-ss", f"{max(0.0, t):.3f}", "-i", path, "-an", "-sn", "-dn", "-frames:v", "1",
                                      "-vf", f"scale={W}:{H}:flags=fast_bilinear", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, **_NOWIN).stdout
        except subprocess.TimeoutExpired:
            return t, b""
    with ThreadPoolExecutor(max_workers=8 if near else 4) as ex:          # почти всё время уходит на ожидание диска
        for k in range(0, len(times), 16):
            for t, b in ex.map(one, times[k:k + 16]):
                if len(b) == W * H * 3:
                    yield t, np.frombuffer(b, np.uint8).reshape(H, W, 3)
            if cancel is not None and cancel.is_set():
                raise Cancelled()


def _pack(path: str, times: Sequence[float], W: int, H: int) -> Optional[np.ndarray]:
    """Несколько опорных кадров одним запуском. None — кадров пришло не столько, сколько просили: возьмём по одному."""
    cmd = [FFMPEG, "-nostdin", "-v", "error"]
    for t in times:
        cmd += ["-threads", "1", "-noaccurate_seek", "-skip_frame", "nokey", "-ss", f"{max(0.0, t):.3f}", "-i", path]
    n = len(times)
    graph = "".join(f"[{i}:v:0]trim=end_frame=1,setpts=PTS-STARTPTS,scale={W}:{H}:flags=fast_bilinear,format=rgb24,setsar=1[v{i}];" for i in range(n))
    cmd += ["-filter_complex", graph + "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1[o]", "-map", "[o]"] + _passthrough()
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90, **_NOWIN).stdout
    except subprocess.TimeoutExpired:
        return None
    return np.frombuffer(raw, np.uint8).reshape(n, H, W, 3) if len(raw) == n * W * H * 3 else None


def grab_frame(path: str, t: float, width: int = 320, out: Optional[str] = None) -> Optional[bytes]:
    """Один кадр в JPEG — для миниатюр в панели."""
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", path, "-frames:v", "1",
           "-vf", f"scale={width}:-2", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, **_NOWIN)
    except subprocess.TimeoutExpired:
        return None
    if not r.stdout:
        return None
    if out:
        with open(out, "wb") as fh:
            fh.write(r.stdout)
    return r.stdout
