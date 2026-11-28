# -*- coding: utf-8 -*-
"""
Viro — ядро автомонтажа мультикамерных интервью/подкастов.

Схема работы:
  1. Premiere: синхронизированная секвенция (камеры на V1..Vn, микрофоны на A1..An)
     -> File > Export > Final Cut Pro XML.
  2. Этот модуль читает XML, декодирует дорожки микрофонов через ffmpeg,
     определяет, кто говорит (с учётом «пролаза» голосов в чужие микрофоны),
     глобально оптимизирует план монтажа (Витерби), применяет монтажные правила
     и пишет новый XML с готовой секвенцией.
  3. Premiere: File > Import -> новый XML -> готовая секвенция.

Зависимости: Python 3.9+, numpy, ffmpeg/ffprobe (в PATH или в папке ffmpeg/bin рядом).
"""
from __future__ import annotations

import copy
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict, fields
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

VERSION = "3.1.0"

AN_RATE = 50                 # кадров анализа в секунду (шаг 20 мс)
SR = 8000                    # частота декодирования для анализа речи
HOP = SR // AN_RATE          # 160 сэмплов
WIN = 320                    # окно 40 мс
BAND = (150.0, 3800.0)       # речевая полоса
TICKS_PER_SEC = 254016000000 # тики Premiere

WIDE = "wide"
IGNORE = "ignore"

_HERE = os.path.dirname(os.path.abspath(__file__))


# --------------------------------------------------------------------------------------
# ffmpeg
# --------------------------------------------------------------------------------------
def _find_tool(name: str) -> str:
    env = os.environ.get("AUTOCUT_" + name.upper())
    if env and os.path.isfile(env):
        return env
    exe = name + (".exe" if os.name == "nt" else "")
    # Premiere на Mac запускает панели с урезанным PATH — Homebrew-папки проверяем явно
    for cand in (os.path.join(_HERE, "ffmpeg", "bin", exe), os.path.join(_HERE, "ffmpeg", exe),
                 os.path.join(_HERE, exe), "/opt/homebrew/bin/" + exe, "/usr/local/bin/" + exe):
        if os.path.isfile(cand):
            return cand
    return shutil.which(name) or name


FFMPEG = _find_tool("ffmpeg")
FFPROBE = _find_tool("ffprobe")
_NOWIN = {"creationflags": 0x08000000} if os.name == "nt" else {}  # без чёрных окон в Windows


def check_ffmpeg() -> Optional[str]:
    try:
        subprocess.run([FFMPEG, "-version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, **_NOWIN)
        subprocess.run([FFPROBE, "-version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, **_NOWIN)
        return None
    except Exception:
        return ("Не найден ffmpeg/ffprobe. Установите ffmpeg и добавьте в PATH "
                "или положите ffmpeg.exe и ffprobe.exe в папку ffmpeg\\bin рядом с программой.")


_probe_cache: Dict[str, List[int]] = {}


def probe_audio_streams(path: str) -> List[int]:
    """Список числа каналов для каждого аудиопотока файла."""
    if path in _probe_cache:
        return _probe_cache[path]
    try:
        r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a",
                            "-show_entries", "stream=channels", "-of", "json", path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, **_NOWIN)
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
        res = [int(s.get("channels", 1) or 1) for s in data.get("streams", [])]
    except Exception:
        res = []
    _probe_cache[path] = res
    return res


# --------------------------------------------------------------------------------------
# Настройки и пресеты
# --------------------------------------------------------------------------------------
@dataclass
class Settings:
    # --- распознавание речи ---
    sensitivity_db: float = 8.0       # на сколько дБ речь должна быть выше шумового пола микрофона
    bleed_margin_db: float = 4.0      # запас над ожидаемым «пролазом» голоса соседа в микрофон
    smoothing_ms: int = 120           # сглаживание уровня
    hangover_ms: int = 350            # удержание речи в коротких паузах между словами
    # --- логика монтажа ---
    switch_inertia_s: float = 0.4     # «инерция» переключения: чем больше, тем реже склейки
    lead_frames: int = 4              # склейка за N кадров ДО начала фразы
    ignore_reply_s: float = 0.8       # короткие реплики («ага», «да») не перебивают план
    min_shot_s: float = 2.0           # минимальная длина плана
    max_shot_s: float = 12.0          # максимальная длина плана (0 = без ограничений)
    long_shot_action: str = "mix"     # mix | alt_angle | wide | reaction | none
    insert_len_s: float = 2.5         # длина вставки (общий/реакция) внутри длинного монолога
    reactions: bool = True            # разрешить перебивки на реакцию слушателя
    wide_on_overlap: bool = True      # общий план, когда говорят одновременно
    overlap_min_s: float = 1.0        # ... если наложение длится дольше N сек
    wide_on_silence: bool = True      # общий план на долгих паузах
    silence_wide_s: float = 3.0       # ... если тишина дольше N сек
    opening_wide_s: float = 3.0       # начать с общего плана (сек, 0 = нет)
    closing_wide_s: float = 2.0       # закончить общим планом (сек, 0 = нет)
    snap_to_pause: bool = True        # вставки ставить в паузы речи, а не посреди слова
    angle_variety: str = "alternate"  # alternate | random | first — выбор ракурса, если камер у спикера несколько
    seed: int = 7
    # --- вывод ---
    output_mode: str = "layers"       # layers (как AutoCut: отключённые куски) | layers_delete | single (всё на одной дорожке)
    add_markers: bool = True          # маркеры «наложение речи»/«нет камеры» для проверки
    sequence_suffix: str = " — Viro"
    # --- v2: умный режим ---
    smart: bool = False               # включить анализ картинки и смысла
    video_analysis: bool = True       # брак картинки + эмоции по лицам
    video_fps: float = 3.0            # кадров в секунду для анализа видео
    hwaccel: bool = True              # аппаратное декодирование (NVIDIA и др.), если есть
    defocus_sens: float = 0.5         # чувствительность к расфокусу 0..1
    shake_sens: float = 0.5           # чувствительность к тряске 0..1
    need_face: bool = True            # на крупном плане должно быть лицо
    eyes_closed_cover: bool = True    # закрытые глаза (дольше моргания) — не брать
    look_away_cover: bool = True      # отвернулся от камеры — не брать
    emotion_reactions: bool = True    # реакции слушателя по его мимике (улыбка, удивление)
    speech_analysis: bool = True      # транскрипция + смысл
    stt_provider: str = "elevenlabs"  # elevenlabs | none
    language: str = "tg"              # язык речи (tg — таджикский, ru, en; пусто — авто)
    llm_provider: str = "claude"      # claude | gemini | ollama | none (только эвристики)
    llm_model: str = ""               # пусто — модель по умолчанию
    hold_key_phrases: bool = True     # ключевые фразы держать на крупном, без вставок
    punch_in: bool = True             # цифровой наезд на самых сильных фразах
    punch_scale: float = 115.0        # масштаб наезда, %
    laugh_reactions: bool = True      # на смех/шутку — реакция слушателя
    topic_wide: bool = True           # общий план на смене темы
    bad_moments: str = "cover"        # cover (перекрыть + маркер) | marker | off
    highlight_markers: bool = True    # маркеры «★ сильный момент» (для рилсов)
    export_srt: bool = True           # сохранить транскрипт .srt рядом с результатом

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        s = cls()
        names = {f.name: f for f in fields(cls)}
        for k, v in (d or {}).items():
            if k in names:
                cur = getattr(s, k)
                try:
                    if isinstance(cur, bool):
                        v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on", "да")
                    elif isinstance(cur, int):
                        v = int(float(v))
                    elif isinstance(cur, float):
                        v = float(v)
                    else:
                        v = str(v)
                except (TypeError, ValueError):
                    continue
                setattr(s, k, v)
        return s

    def to_dict(self) -> dict:
        return asdict(self)


PRESETS: Dict[str, dict] = {
    "★ Умный монтаж (v2)": dict(smart=True, switch_inertia_s=0.45, min_shot_s=2.2, max_shot_s=12, ignore_reply_s=0.9,
                               long_shot_action="mix", insert_len_s=2.5, lead_frames=4,
                               overlap_min_s=1.0, silence_wide_s=3.0, opening_wide_s=3, closing_wide_s=2),
    "Подкаст — спокойный": dict(switch_inertia_s=0.5, min_shot_s=2.5, max_shot_s=15, ignore_reply_s=1.0,
                                long_shot_action="mix", insert_len_s=3.0, lead_frames=5,
                                overlap_min_s=1.2, silence_wide_s=3.0, opening_wide_s=4, closing_wide_s=3),
    "Интервью — динамичное": dict(switch_inertia_s=0.3, min_shot_s=1.5, max_shot_s=8, ignore_reply_s=0.6,
                                  long_shot_action="mix", insert_len_s=2.0, lead_frames=3,
                                  overlap_min_s=0.8, silence_wide_s=2.5, opening_wide_s=2.5, closing_wide_s=2),
    "Ток-шоу / 3+ спикеров": dict(switch_inertia_s=0.35, min_shot_s=1.8, max_shot_s=10, ignore_reply_s=0.7,
                                   long_shot_action="mix", insert_len_s=2.5, lead_frames=4,
                                   wide_on_overlap=True, overlap_min_s=0.7, silence_wide_s=2.5),
    "Минимум склеек": dict(switch_inertia_s=0.8, min_shot_s=4.0, max_shot_s=0, ignore_reply_s=1.5,
                           long_shot_action="none", reactions=False, lead_frames=4,
                           overlap_min_s=2.0, silence_wide_s=5.0, opening_wide_s=3, closing_wide_s=2),
    "Рилс / шортс (быстро)": dict(switch_inertia_s=0.25, min_shot_s=1.0, max_shot_s=5, ignore_reply_s=0.5,
                                  long_shot_action="alt_angle", insert_len_s=1.5, lead_frames=2,
                                  overlap_min_s=0.6, wide_on_silence=False, opening_wide_s=0, closing_wide_s=0),
}


def preset_settings(name: str) -> Settings:
    s = Settings()
    for k, v in PRESETS.get(name, {}).items():
        setattr(s, k, v)
    return s


# --------------------------------------------------------------------------------------
# Разбор FCP XML (xmeml) из Premiere Pro
# --------------------------------------------------------------------------------------
def _rate_of(el: Optional[ET.Element], default: float) -> float:
    if el is None:
        return default
    r = el.find("rate")
    if r is None:
        return default
    try:
        tb = float(r.findtext("timebase", "0") or 0)
    except ValueError:
        return default
    if tb <= 0:
        return default
    ntsc = (r.findtext("ntsc", "FALSE") or "FALSE").strip().upper() == "TRUE"
    return tb * 1000.0 / 1001.0 if ntsc else tb


def url_to_path(url: str) -> str:
    if not url:
        return ""
    if url.lower().startswith("file://"):
        p = url[7:]
        if p.lower().startswith("localhost"):
            p = p[9:]
        p = urllib.parse.unquote(p)
        if re.match(r"^/[A-Za-z]:", p):          # /C:/... -> C:/...
            p = p[1:]
        elif not p.startswith("/"):               # file://server/share -> //server/share
            p = "//" + p
        return p
    return urllib.parse.unquote(url)


@dataclass
class Clip:
    elem: ET.Element
    start: int
    end: int
    inp: int
    out: int
    clip_fps: float
    file_id: Optional[str]
    path: Optional[str]
    name: str
    trackindex: int
    enabled: bool

    @property
    def ratio(self) -> float:
        """Сколько кадров исходника приходится на кадр секвенции."""
        if self.end > self.start and self.out > self.inp:
            return (self.out - self.inp) / float(self.end - self.start)
        return 1.0


@dataclass
class VTrack:
    index: int               # 1-based (V1, V2...)
    elem: ET.Element
    clips: List[Clip]

    @property
    def label(self) -> str:
        names = sorted({c.name for c in self.clips})
        nm = ", ".join(names[:2]) + (" …" if len(names) > 2 else "")
        return f"V{self.index}: {nm or '(пусто)'}"


@dataclass
class ASource:
    """Одна XML-дорожка звука = один канал (Premiere «взрывает» стерео на 2 XML-дорожки)."""
    sid: str                 # "A1", "A1·L", "A1·R"
    group: int               # номер дорожки в Premiere (A1 = 1)
    sub: int                 # индекс внутри стерео-группы
    nsub: int
    elem: ET.Element
    clips: List[Clip]

    @property
    def label(self) -> str:
        names = sorted({c.name for c in self.clips})
        nm = ", ".join(names[:2]) + (" …" if len(names) > 2 else "")
        return f"{self.sid}: {nm or '(пусто)'}"


@dataclass
class SeqInfo:
    tree: ET.ElementTree
    seq: ET.Element
    name: str
    fps: float
    timebase: int
    ntsc: bool
    duration: int            # в кадрах секвенции
    video: List[VTrack]
    audio: List[ASource]
    files: Dict[str, ET.Element]
    warnings: List[str] = field(default_factory=list)


def _find_main_sequence(root: ET.Element) -> ET.Element:
    for xp in ("sequence", "project/children/sequence", "children/sequence", "bin/children/sequence"):
        found = root.findall(xp)
        if found:
            return found[0]
    for s in root.iter("sequence"):
        if s.find("media") is not None:
            return s
    raise ValueError("В XML не найдена секвенция (sequence). Экспортируйте из Premiere: File > Export > Final Cut Pro XML.")


class MediaResolver:
    def __init__(self, base_dir: str, extra_dirs: Optional[List[str]] = None):
        self.dirs = [d for d in ([base_dir] + list(extra_dirs or [])) if d and os.path.isdir(d)]
        self._index: Optional[Dict[str, str]] = None

    def resolve(self, path: Optional[str]) -> Optional[str]:
        if not path:
            return None
        if os.path.exists(path):
            return path
        if self._index is None:
            self._index = {}
            for d in self.dirs:
                for rootd, _dirs, files in os.walk(d):
                    for f in files:
                        self._index.setdefault(f.lower(), os.path.join(rootd, f))
        base = re.split(r"[\\/]", path)[-1].lower()
        return self._index.get(base, path)


def load_sequence(xml_path: str, media_dirs: Optional[List[str]] = None) -> SeqInfo:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    seq = _find_main_sequence(root)
    fps = _rate_of(seq, 25.0)
    r = seq.find("rate")
    timebase = int(float(r.findtext("timebase", "25"))) if r is not None else 25
    ntsc = (r.findtext("ntsc", "FALSE").strip().upper() == "TRUE") if r is not None else False
    name = seq.findtext("name", "Sequence") or "Sequence"
    warnings: List[str] = []

    files: Dict[str, ET.Element] = {}
    for f in root.iter("file"):
        fid = f.get("id")
        if fid and len(list(f)) > 0 and fid not in files:
            files[fid] = f

    resolver = MediaResolver(os.path.dirname(os.path.abspath(xml_path)), media_dirs)

    def parse_clip(ci: ET.Element) -> Optional[Clip]:
        try:
            start = int(float(ci.findtext("start", "-1")))
            end = int(float(ci.findtext("end", "-1")))
            inp = int(float(ci.findtext("in", "0")))
            out = int(float(ci.findtext("out", "0")))
        except ValueError:
            return None
        if start < 0 and end >= 0:
            start = end - (out - inp)
        if end < 0 and start >= 0:
            end = start + (out - inp)
        if end <= start:
            return None
        f = ci.find("file")
        fid = f.get("id") if f is not None else None
        path = None
        if fid and fid in files:
            path = url_to_path(files[fid].findtext("pathurl", "") or "")
        elif f is not None:
            path = url_to_path(f.findtext("pathurl", "") or "")
        path = resolver.resolve(path) if path else None
        try:
            ti = int(ci.findtext("sourcetrack/trackindex", "1") or 1)
        except ValueError:
            ti = 1
        en = (ci.findtext("enabled", "TRUE") or "TRUE").strip().upper() != "FALSE"
        return Clip(ci, start, end, inp, out, _rate_of(ci, fps), fid, path,
                    ci.findtext("name", "") or (os.path.basename(path) if path else "clip"), ti, en)

    media = seq.find("media")
    if media is None:
        raise ValueError("В секвенции нет media.")
    video: List[VTrack] = []
    vroot = media.find("video")
    if vroot is not None:
        for i, tr in enumerate(vroot.findall("track"), 1):
            clips = [c for c in (parse_clip(ci) for ci in tr.findall("clipitem")) if c]
            clips.sort(key=lambda c: c.start)
            video.append(VTrack(i, tr, clips))

    audio: List[ASource] = []
    aroot = media.find("audio")
    if aroot is not None:
        group = 0
        raw = []
        for tr in aroot.findall("track"):
            try:
                cur = int(tr.get("currentExplodedTrackIndex", "0"))
                tot = int(tr.get("totalExplodedTrackCount", "1"))
            except ValueError:
                cur, tot = 0, 1
            if cur == 0 or group == 0:
                group += 1
            raw.append((group, cur, tot, tr))
        for g, cur, tot, tr in raw:
            clips = [c for c in (parse_clip(ci) for ci in tr.findall("clipitem")) if c]
            clips.sort(key=lambda c: c.start)
            if tot == 2:
                sid = f"A{g}·" + ("L" if cur == 0 else "R")
            elif tot > 2:
                sid = f"A{g}·{cur + 1}"
            else:
                sid = f"A{g}"
            audio.append(ASource(sid, g, cur, tot, tr, clips))

    try:
        duration = int(float(seq.findtext("duration", "0")))
    except ValueError:
        duration = 0
    ends = [c.end for t in video for c in t.clips] + [c.end for a in audio for c in a.clips]
    if ends:
        duration = max(duration, max(ends))

    missing = sorted({c.path for a in audio for c in a.clips if c.path and not os.path.exists(c.path)})
    if missing:
        warnings.append("Не найдены аудиофайлы: " + "; ".join(missing[:5]) + (" …" if len(missing) > 5 else ""))
    return SeqInfo(tree, seq, name, fps, timebase, ntsc, duration, video, audio, files, warnings)


def default_mapping(info: SeqInfo) -> dict:
    """Автоматическое назначение: дорожки звука -> спикеры, видеодорожки -> роли."""
    a_map: Dict[str, int] = {}
    video_files = {c.path for t in info.video for c in t.clips if c.path}
    groups_all = sorted({a.group for a in info.audio if a.clips})
    # черновой звук камер (тот же файл, что и на видеодорожках) по умолчанию не используем
    groups = [g for g in groups_all
              if not all(c.path in video_files for a in info.audio if a.group == g for c in a.clips)]
    if not groups:
        groups = groups_all
    subs_of = {g: [a for a in info.audio if a.group == g and a.clips] for g in groups}
    if len(groups) == 1 and len(subs_of[groups[0]]) == 2:
        # единственный стерео-источник в мультикам-интервью — почти всегда рекордер «петличка L + петличка R»
        for spk, a in enumerate(subs_of[groups[0]], 1):
            a_map[a.sid] = spk
        n_spk = 2
    else:
        for spk, g in enumerate(groups, 1):
            for a in info.audio:
                if a.group == g:
                    a_map[a.sid] = spk
        n_spk = len(groups)
    for a in info.audio:
        a_map.setdefault(a.sid, 0)
    vids = [t for t in info.video if t.clips]
    v_map: Dict[str, str] = {f"V{t.index}": IGNORE for t in info.video}
    if n_spk and len(vids) == n_spk + 1:
        v_map[f"V{vids[0].index}"] = WIDE
        for k, t in enumerate(vids[1:], 1):
            v_map[f"V{t.index}"] = f"S{k}"
    elif n_spk and len(vids) == n_spk:
        for k, t in enumerate(vids, 1):
            v_map[f"V{t.index}"] = f"S{k}"
    elif vids:
        v_map[f"V{vids[0].index}"] = WIDE
        for k, t in enumerate(vids[1:], 1):
            v_map[f"V{t.index}"] = f"S{(k - 1) % max(1, n_spk) + 1}" if n_spk else IGNORE
    names = {str(k): f"Спикер {k}" for k in range(1, max(n_spk, 1) + 1)}
    return {"audio": a_map, "video": v_map, "names": names}


# --------------------------------------------------------------------------------------
# Анализ звука
# --------------------------------------------------------------------------------------
def _ffmpeg_cmd(path: str, start_s: float, dur_s: float, flat_ch: int) -> List[str]:
    streams = probe_audio_streams(path)
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-ss", f"{max(0.0, start_s):.4f}", "-t", f"{dur_s:.4f}", "-i", path]
    if streams:
        acc = 0
        for k, ch in enumerate(streams):
            if flat_ch < acc + ch:
                c = flat_ch - acc
                cmd += ["-map", f"0:a:{k}"]
                if ch > 1:
                    cmd += ["-af", f"pan=mono|c0=c{c}"]
                break
            acc += ch
        else:
            cmd += ["-map", "0:a:0"]
    cmd += ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    return cmd


def _band_energy_stream(cmd: List[str]) -> np.ndarray:
    win = np.hanning(WIN).astype(np.float32)
    freqs = np.fft.rfftfreq(WIN, 1.0 / SR)
    band = (freqs >= BAND[0]) & (freqs <= BAND[1])
    pad = (WIN - HOP) // 2
    buf = np.zeros(pad, dtype=np.float32)
    rem = b""
    out: List[np.ndarray] = []
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_NOWIN)
    try:
        while True:
            data = proc.stdout.read(SR * 4 * 20)
            if not data:
                break
            data = rem + data
            n4 = len(data) // 4 * 4
            rem = data[n4:]
            x = np.frombuffer(data[:n4], dtype=np.float32)
            buf = np.concatenate([buf, x])
            n = (len(buf) - WIN) // HOP + 1
            if n > 0:
                idx = np.arange(n)[:, None] * HOP + np.arange(WIN)[None, :]
                fr = buf[idx] * win
                spec = np.abs(np.fft.rfft(fr, axis=1)) ** 2
                out.append(spec[:, band].sum(axis=1).astype(np.float64))
                buf = buf[n * HOP:]
        if len(buf) > pad:  # хвост
            tail = np.zeros(WIN, dtype=np.float32)
            tail[:min(WIN, len(buf))] = buf[:WIN]
            spec = np.abs(np.fft.rfft(tail * win)) ** 2
            out.append(np.array([spec[band].sum()]))
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.wait()
    if proc.returncode != 0 and not out:
        src = cmd[cmd.index("-i") + 1] if "-i" in cmd else "?"
        raise RuntimeError(f"ffmpeg не открыл файл «{src}»: " + err.strip()[:300])
    if not out:
        return np.zeros(0)
    e = np.concatenate(out)
    return 10.0 * np.log10(e + 1e-10)


def analyze_sources(info: SeqInfo, source_ids: List[str],
                    progress: Optional[Callable[[str], None]] = None,
                    workers: int = 4) -> Dict[str, np.ndarray]:
    """Для каждой выбранной аудиодорожки — уровень речевой полосы (дБ) по таймлайну, 50 знач./сек. NaN = нет клипа."""
    T = int(math.ceil(info.duration / info.fps * AN_RATE)) + 1
    srcs = [a for a in info.audio if a.sid in source_ids]
    jobs = []
    missing = []
    for a in srcs:
        for c in a.clips:
            if not c.enabled:
                continue
            if not c.path or not os.path.isfile(c.path):
                missing.append(f"{a.sid}: {c.name} → {c.path or '(нет пути — вложенная секвенция/синтетика?)'}")
                continue
            jobs.append((a.sid, c))
    for m in missing:
        if progress:
            progress("⚠ Пропущен клип, файл не найден — " + m)
    if not jobs:
        raise RuntimeError("Не найден ни один аудиофайл назначенных дорожек. " + ("; ".join(missing[:4]) or ""))
    result = {a.sid: np.full(T, np.nan) for a in srcs}
    done = [0]

    def work(job):
        sid, c = job
        start_s = c.inp / (c.clip_fps if c.clip_fps else info.fps)
        # если клип секвенции ускорен/замедлен — используем фактическое соотношение
        if abs(c.ratio - 1.0) > 0.02 and c.clip_fps:
            start_s = c.inp / c.clip_fps
        dur_s = (c.end - c.start) / info.fps
        cmd = _ffmpeg_cmd(c.path, start_s, dur_s * (c.ratio if c.ratio > 0 else 1.0), max(0, c.trackindex - 1))
        db = _band_energy_stream(cmd)
        return sid, c, db

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for sid, c, db in ex.map(work, jobs):
            i0 = int(round(c.start / info.fps * AN_RATE))
            n = int(round((c.end - c.start) / info.fps * AN_RATE))
            if len(db) and abs(c.ratio - 1.0) > 0.02:   # пересэмплирование при изменённой скорости
                xs = np.linspace(0, len(db) - 1, n)
                db = np.interp(xs, np.arange(len(db)), db)
            n = min(n, len(db), T - i0)
            if n > 0:
                result[sid][i0:i0 + n] = db[:n]
            done[0] += 1
            if progress:
                progress(f"Звук: {done[0]}/{len(jobs)} — {os.path.basename(c.path or '')}")
    return result


# --------------------------------------------------------------------------------------
# Детекция активного спикера
# --------------------------------------------------------------------------------------
def _moving_avg(x: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return x.copy()
    ker = np.ones(k) / k
    pad = k // 2
    xp = np.pad(x, ((0, 0), (pad, k - 1 - pad)), mode="edge")
    out = np.empty_like(x)
    for i in range(x.shape[0]):
        out[i] = np.convolve(xp[i], ker, mode="valid")
    return out


def _hold(a: np.ndarray, h: int) -> np.ndarray:
    out = a.copy()
    for s in range(1, h + 1):
        out[:, s:] = np.maximum(out[:, s:], a[:, :-s])
    return out


@dataclass
class Activity:
    a: np.ndarray            # (N, T) вероятность «говорит» с удержанием
    raw: np.ndarray          # (N, T) без удержания — для точных начал фраз
    db: np.ndarray           # (N, T) уровень
    floor: np.ndarray
    att: np.ndarray          # (N, N) затухание «пролаза» j -> i, дБ
    valid: np.ndarray        # (T,) есть ли вообще звук


def speaker_levels(levels: Dict[str, np.ndarray], mapping: dict) -> Tuple[List[int], np.ndarray]:
    a_map = {k: int(v) for k, v in mapping.get("audio", {}).items() if int(v or 0) > 0 and k in levels}
    speakers = sorted(set(a_map.values()))
    if not speakers:
        raise ValueError("Ни одна аудиодорожка не назначена спикеру.")
    T = len(next(iter(levels.values())))
    out = np.full((len(speakers), T), np.nan)
    for i, spk in enumerate(speakers):
        arrs = [levels[sid] for sid, s in a_map.items() if s == spk]
        st = np.vstack(arrs)
        pw = np.power(10.0, st / 10.0)
        with np.errstate(invalid="ignore"):
            m = np.nanmean(pw, axis=0) if len(arrs) > 1 else pw[0]
        out[i] = 10.0 * np.log10(m + 1e-12)
        out[i][np.all(np.isnan(st), axis=0)] = np.nan
    return speakers, out


def detect_activity(db: np.ndarray, s: Settings) -> Activity:
    N, T = db.shape
    valid_any = ~np.all(np.isnan(db), axis=0)
    floor = np.zeros(N)
    filled = db.copy()
    for i in range(N):
        v = db[i][~np.isnan(db[i])]
        floor[i] = np.percentile(v, 10) if len(v) else -100.0
        filled[i][np.isnan(filled[i])] = floor[i] - 20.0
    k = max(1, int(round(s.smoothing_ms / 1000.0 * AN_RATE)))
    sm = _moving_avg(filled, k)

    # Оценка «пролаза»: насколько тише голос спикера j звучит в микрофоне i
    att = np.full((N, N), -60.0)
    for j in range(N):
        vj = sm[j][valid_any]
        if len(vj) < AN_RATE:
            continue
        thr = max(np.percentile(vj, 90), floor[j] + s.sensitivity_db)
        mask = (sm[j] > thr) & valid_any
        for i in range(N):
            if i == j:
                continue
            if mask.sum() < AN_RATE // 2:
                att[i, j] = -8.0
                continue
            d = sm[i][mask] - sm[j][mask]
            att[i, j] = min(float(np.median(d)), -1.0)

    expected = np.empty_like(sm)
    for i in range(N):
        e = np.full(T, floor[i] + s.sensitivity_db)
        for j in range(N):
            if j != i:
                e = np.maximum(e, sm[j] + att[i, j] + s.bleed_margin_db)
        expected[i] = e
    excess = sm - expected
    raw = 1.0 / (1.0 + np.exp(-excess / 2.5))
    raw[:, ~valid_any] = 0.0
    h = max(0, int(round(s.hangover_ms / 1000.0 * AN_RATE)))
    a = _hold(raw, h)
    return Activity(a, raw, sm, floor, att, valid_any)


# --------------------------------------------------------------------------------------
# План монтажа
# --------------------------------------------------------------------------------------
@dataclass
class Seg:
    state: int               # 0..N-1 спикер, N = общий план
    t0: int                  # кадры анализа
    t1: int
    kind: str = "speech"     # speech | wide | overlap | silence | reaction | alt | opening | closing
    who: int = -1            # для reaction — чья это реакция (индекс спикера)

    @property
    def dur(self) -> int:
        return self.t1 - self.t0


@dataclass
class SmartHints:
    """Подсказки умного режима (всё в кадрах анализа AN_RATE)."""
    state_bias: Optional[np.ndarray] = None       # (states, T) добавка к стоимости; минус = предпочесть
    protect: Optional[np.ndarray] = None          # (T,) bool — не вставлять перебивки (ключевые фразы)
    forced: List[dict] = field(default_factory=list)   # {t0,t1,kind: reaction|wide|cover, who, prio, label}
    cands: List[dict] = field(default_factory=list)    # {t, score, kind, who} — лучшие места для вставок
    punch: List[Tuple[int, int]] = field(default_factory=list)
    markers: List[Tuple[int, int, str]] = field(default_factory=list)


def _viterbi(C: np.ndarray, P: float) -> np.ndarray:
    S, T = C.shape
    V = C[:, 0].copy()
    bp = np.zeros((S, T), dtype=np.int16)
    ar = np.arange(S)
    for t in range(1, T):
        best = int(np.argmin(V))
        sw = V[best] + P
        stay = V
        choose_stay = stay <= sw
        bp[:, t] = np.where(choose_stay, ar, best)
        V = np.where(choose_stay, stay, sw) + C[:, t]
    path = np.empty(T, dtype=np.int16)
    path[-1] = int(np.argmin(V))
    for t in range(T - 1, 0, -1):
        path[t - 1] = bp[path[t], t]
    return path


def _path_to_segs(path: np.ndarray) -> List[Seg]:
    segs: List[Seg] = []
    start = 0
    for t in range(1, len(path) + 1):
        if t == len(path) or path[t] != path[start]:
            segs.append(Seg(int(path[start]), start, t))
            start = t
    return segs


def _merge_equal(segs: List[Seg]) -> List[Seg]:
    out: List[Seg] = []
    for sg in segs:
        if sg.dur <= 0:
            continue
        if out and out[-1].state == sg.state and out[-1].kind == sg.kind and out[-1].who == sg.who:
            out[-1].t1 = sg.t1
        elif out and out[-1].state == sg.state and sg.kind not in ("alt", "reaction", "punch", "cont", "cover") \
                and out[-1].kind not in ("alt", "reaction", "punch", "cont", "cover"):
            out[-1].t1 = sg.t1
        else:
            out.append(Seg(sg.state, sg.t0, sg.t1, sg.kind, sg.who))
    return out


def plan_edit(act: Activity, s: Settings, has_wide: bool, cams_per_state: Dict[int, int],
              fps: float, rng: random.Random, hints: Optional[SmartHints] = None) -> Tuple[List[Seg], List[Tuple[int, int, str]]]:
    """Возвращает сегменты (в кадрах анализа) и интервалы для маркеров."""
    N, T = act.a.shape
    W = N  # индекс состояния «общий план»
    a = act.a
    srt = np.sort(a, axis=0)
    s1 = srt[-1]
    s2 = srt[-2] if N > 1 else np.zeros(T)

    P = max(1.0, s.switch_inertia_s * AN_RATE)
    cross_w = 0.5
    states = N + (1 if has_wide else 0)
    C = np.zeros((states, T))
    for i in range(N):
        others = np.max(np.delete(a, i, axis=0), axis=0) if N > 1 else np.zeros(T)
        C[i] = (1.0 - a[i]) + cross_w * others
    if has_wide:
        cw = np.full(T, 1.15)
        if s.wide_on_overlap and N > 1:
            target = cross_w - 2.0 * P / max(1.0, s.overlap_min_s * AN_RATE)
            cw = cw + (target - 1.15) * np.clip((s2 - 0.3) / 0.5, 0, 1)
        if s.wide_on_silence:
            target_s = 1.0 - 2.0 * P / max(1.0, s.silence_wide_s * AN_RATE)
            sil = np.clip((0.5 - s1) / 0.4, 0, 1)
            cw = np.minimum(cw, 1.15 + (target_s - 1.15) * sil)
        C[W] = cw
    if hints is not None and hints.state_bias is not None:
        C += hints.state_bias[:states, :T]
    # нет звука вообще — нейтрально
    C[:, ~act.valid] = 1.0
    if has_wide:
        C[W, ~act.valid] = 0.9

    path = _viterbi(C, P)
    segs = _path_to_segs(path)
    for sg in segs:
        if sg.state == W:
            mid_s2 = float(np.mean(s2[sg.t0:sg.t1]))
            sg.kind = "overlap" if mid_s2 > 0.5 else "silence"

    # маркеры наложения речи
    markers: List[Tuple[int, int, str]] = []
    if N > 1:
        r2 = np.sort(act.raw, axis=0)[-2]
        k_ = max(1, int(0.2 * AN_RATE))
        ov = np.convolve(r2, np.ones(k_) / k_, mode="same") > 0.5
        t = 0
        while t < T:
            if ov[t]:
                t0 = t
                while t < T and ov[t]:
                    t += 1
                if t - t0 >= int(max(0.8, s.overlap_min_s * 0.8) * AN_RATE):
                    markers.append((t0, t, "Наложение речи — проверить"))
            t += 1

    # 1) короткие реплики не перебивают
    ign = int(round(s.ignore_reply_s * AN_RATE))
    for k, sg in enumerate(segs):
        if sg.state < N and sg.dur < ign and 0 < k < len(segs) - 1 and segs[k - 1].state == segs[k + 1].state:
            sg.state = segs[k - 1].state
            sg.kind = segs[k - 1].kind
    segs = _merge_equal(segs)

    # 2) склейка точно перед началом фразы (минус упреждение)
    lead = int(round(s.lead_frames / fps * AN_RATE))
    raw = act.raw
    for k in range(1, len(segs)):
        prev, cur = segs[k - 1], segs[k]
        if cur.state >= N:
            continue
        y = cur.state
        lo = max(prev.t0 + 1, cur.t0 - int(1.5 * AN_RATE))
        hi = min(cur.t1 - 1, cur.t0 + int(0.6 * AN_RATE))
        if hi <= lo:
            continue
        p = None
        for t in range(cur.t0, hi):
            if raw[y, t] >= 0.5:
                p = t
                break
        if p is None:
            p = cur.t0
        hold = act.a   # с удержанием: переживает паузы между словами, начало фразы не смещает
        while p > lo and hold[y, p - 1] >= 0.35:
            p -= 1
        while p < hi and raw[y, p] < 0.5:
            p += 1
        nb = max(prev.t0 + 1, min(cur.t1 - 1, p - lead))
        prev.t1 = nb
        cur.t0 = nb

    # 3) открывающий / закрывающий общий план (до вставок, чтобы не резать первую фразу)
    minf = max(1, int(round(s.min_shot_s * AN_RATE)))
    if has_wide:
        def carve(t0: int, t1: int, kind: str):
            nonlocal segs
            if t1 - t0 <= 0:
                return
            res: List[Seg] = []
            for sg in segs:
                if sg.t1 <= t0 or sg.t0 >= t1:
                    res.append(sg)
                    continue
                if sg.t0 < t0:
                    res.append(Seg(sg.state, sg.t0, t0, sg.kind, sg.who))
                if sg.t1 > t1:
                    res.append(Seg(sg.state, t1, sg.t1, sg.kind, sg.who))
            res.append(Seg(W, t0, t1, kind))
            res.sort(key=lambda x: x.t0)
            # поглотить слишком короткие огрызки
            cleaned: List[Seg] = []
            for sg in res:
                if sg.state != W and sg.dur < minf and (sg.t1 == t0 or sg.t0 == t1):
                    if sg.t1 == t0:
                        res_w = [r for r in res if r.kind == kind][0]
                        res_w.t0 = min(res_w.t0, sg.t0)
                    else:
                        res_w = [r for r in res if r.kind == kind][0]
                        res_w.t1 = max(res_w.t1, sg.t1)
                    continue
                cleaned.append(sg)
            segs = _merge_equal(sorted(cleaned, key=lambda x: x.t0))

        valid_idx = np.where(act.valid)[0]
        first = int(valid_idx[0]) if len(valid_idx) else 0
        last = int(valid_idx[-1]) + 1 if len(valid_idx) else T
        if s.opening_wide_s > 0:
            carve(0, min(T, first + int(round(max(s.opening_wide_s, s.min_shot_s) * AN_RATE))), "opening")
        if s.closing_wide_s > 0:
            carve(max(0, last - int(round(max(s.closing_wide_s, s.min_shot_s) * AN_RATE))), T, "closing")

    # 4) минимальная длина плана
    minf = max(1, int(round(s.min_shot_s * AN_RATE)))
    cum = np.concatenate([np.zeros((states, 1)), np.cumsum(C, axis=1)], axis=1)

    def seg_cost(state, t0, t1):
        return cum[state, t1] - cum[state, t0]

    guard = 0
    while len(segs) > 1 and guard < 100000:
        guard += 1
        k = min(range(len(segs)), key=lambda i: segs[i].dur)
        sg = segs[k]
        if sg.dur >= minf:
            break
        need = minf - sg.dur
        # спикер: продлеваем план в следующий (слушаем), если тот остаётся достаточно длинным
        if sg.state < N and k + 1 < len(segs) and segs[k + 1].dur - need >= minf:
            sg.t1 += need
            segs[k + 1].t0 += need
            continue
        cands = []
        if k > 0:
            cands.append(segs[k - 1])
        if k + 1 < len(segs):
            cands.append(segs[k + 1])
        best = min(cands, key=lambda n: seg_cost(n.state, sg.t0, sg.t1))
        sg.state, sg.kind = best.state, best.kind
        segs = _merge_equal(segs)

    # 4б) умный режим: обязательные вставки (смех → реакция, смена темы → общий, оговорка → перекрыть)
    prot = hints.protect if (hints is not None and hints.protect is not None) else None
    forced_log: List[Tuple[int, int, str]] = []
    if hints is not None and hints.forced:
        min_ins = max(int(1.0 * AN_RATE), int(0.5 * minf))
        edge = int(0.6 * minf)
        for fi in sorted(hints.forced, key=lambda d: (-d.get("prio", 1), d["t0"])):
            a, b = int(fi["t0"]), int(fi["t1"])
            a, b = max(0, a), min(T, b)
            if b - a < min_ins:
                b = min(T, a + min_ins)
            k = next((i for i, sg in enumerate(segs) if sg.t0 <= a < sg.t1), None)
            if k is None:
                continue
            sg = segs[k]
            if sg.state >= N or sg.kind not in ("speech", "alt"):
                continue
            # соседние вставки не ближе мин. плана
            if (k > 0 and segs[k - 1].kind in ("reaction", "wide", "cover") and a - sg.t0 < minf) or \
               (k + 1 < len(segs) and segs[k + 1].kind in ("reaction", "wide", "cover") and sg.t1 - b < minf):
                continue
            if a - sg.t0 < edge:
                if b - sg.t0 > 1.5 * (b - a) + edge:
                    continue
                a = sg.t0
            if sg.t1 - b < edge:
                if sg.t1 - a > 1.5 * (b - a) + edge:
                    b = sg.t1 - edge
                else:
                    b = sg.t1
            b = min(b, sg.t1)
            if b - a < min_ins:
                continue
            kind = fi["kind"]
            if kind != "cover" and prot is not None and prot[a:b].mean() > 0.3:
                continue
            if kind == "wide" and a == sg.t0 and k > 0 and segs[k - 1].state == W:
                continue   # только что были на общем — не повторяем
            who = int(fi.get("who", -1))
            new_state = None
            if kind == "reaction" and 0 <= who < N and who != sg.state and cams_per_state.get(who, 0) > 0 \
                    and float(np.mean(act.a[who, a:b])) < 0.6:
                new_state = who
            elif kind == "reaction" and fi.get("label", "").startswith("😂") and has_wide:
                new_state, kind = W, "wide"
            elif kind == "wide" and has_wide:
                new_state = W
            elif kind == "cover":
                if has_wide:
                    new_state = W
                else:
                    for l in range(N):
                        if l != sg.state and cams_per_state.get(l, 0) > 0 and float(np.mean(act.a[l, a:b])) < 0.3:
                            new_state, kind, who = l, "reaction", l
                            break
            if new_state is None:
                continue
            pieces = []
            if a > sg.t0:
                pieces.append(Seg(sg.state, sg.t0, a, sg.kind))
            pieces.append(Seg(new_state, a, b, kind if kind != "cover" else "cover", who=who if kind == "reaction" else -1))
            if b < sg.t1:
                pieces.append(Seg(sg.state, b, sg.t1, "speech"))
            segs[k:k + 1] = pieces
            forced_log.append((a, b, fi.get("label", kind)))

    # 5) длинные планы: смена ракурса / общий / реакция — в паузах речи
    if s.max_shot_s > 0 and s.long_shot_action != "none":
        maxf = int(round(s.max_shot_s * AN_RATE))
        insf = max(int(round(s.insert_len_s * AN_RATE)), int(minf * 0.6))
        out: List[Seg] = []
        rot = 0
        for k, sg in enumerate(segs):
            if sg.state >= N or sg.dur <= maxf:
                out.append(sg)
                continue
            spk = sg.state
            n_parts = int(math.ceil(sg.dur / maxf))
            cuts = []
            for j in range(1, n_parts):
                target = sg.t0 + int(sg.dur * j / n_parts)
                w = int(min(0.35 * maxf, 4 * AN_RATE))
                lo, hi = max(sg.t0 + minf, target - w), min(sg.t1 - minf - insf, target + w)
                pref = None
                if hints is not None and hints.cands and hi > lo:   # мимика/смех/вопрос подсказывают момент
                    for cd in hints.cands:
                        t_ = int(cd["t"])
                        if lo <= t_ <= hi and cd.get("who", -1) != spk and (prot is None or not prot[t_]):
                            if pref is None or cd["score"] > pref["score"]:
                                pref = cd
                if pref is not None:
                    target = int(pref["t"])
                elif s.snap_to_pause and hi > lo:
                    kk = max(1, int(0.3 * AN_RATE))
                    sm = np.convolve(raw[spk, lo:hi], np.ones(kk) / kk, mode="same")
                    if prot is not None:
                        sm = sm + 5.0 * prot[lo:hi]
                    target = lo + int(np.argmin(sm))
                cuts.append((target, pref))
            pieces: List[Seg] = []
            cur0, cur_kind = sg.t0, sg.kind
            mode = s.long_shot_action
            for c, pref in cuts:
                if c - cur0 < minf or sg.t1 - c < minf:
                    continue
                if prot is not None and prot[c:min(T, c + insf)].mean() > 0.3:
                    continue
                options = []
                if mode in ("mix", "alt_angle") and cams_per_state.get(spk, 0) >= 2:
                    options.append("alt")
                if mode in ("mix", "reaction") and s.reactions and N > 1:
                    options.append("reaction")
                if mode in ("mix", "wide") and has_wide:
                    options.append("wide")
                if not options and mode == "alt_angle":   # у спикера одна камера — замена
                    if has_wide:
                        options = ["wide"]
                    elif s.reactions and N > 1:
                        options = ["reaction"]
                if not options:
                    continue
                choice = rng.choice(options) if s.angle_variety == "random" else options[rot % len(options)]
                rot += 1
                if pref is not None and pref.get("kind") == "reaction" and "reaction" in options:
                    choice = "reaction"
                if choice == "alt":
                    pieces.append(Seg(spk, cur0, c, cur_kind))
                    cur0, cur_kind = c, "alt"
                    continue
                end = min(c + insf, sg.t1 - minf)
                if end - c < int(0.8 * AN_RATE):
                    continue
                who = -1
                if choice == "reaction":
                    prev_spk = None
                    for q in range(k - 1, -1, -1):
                        if segs[q].state < N and segs[q].state != spk:
                            prev_spk = segs[q].state
                            break
                    listeners = [i for i in range(N) if i != spk]
                    if prev_spk is not None:
                        listeners.sort(key=lambda i: i != prev_spk)
                    if pref is not None and pref.get("who", -1) in listeners:
                        listeners.sort(key=lambda i: i != pref["who"])
                    for l in listeners:
                        if float(np.mean(act.a[l, c:end])) < 0.3:   # слушатель действительно молчит
                            who = l
                            break
                    if who < 0:
                        if has_wide:
                            choice = "wide"
                        else:
                            continue
                pieces.append(Seg(spk, cur0, c, cur_kind))
                if choice == "reaction":
                    pieces.append(Seg(who, c, end, "reaction", who=who))
                else:
                    pieces.append(Seg(W, c, end, "wide"))
                cur0, cur_kind = end, "speech"
            pieces.append(Seg(spk, cur0, sg.t1, cur_kind))
            out.extend([pc for pc in pieces if pc.t1 > pc.t0] or [sg])
        segs = out

    # 6) умный режим: цифровой наезд на сильных фразах (тот же ракурс, крупнее)
    if hints is not None and hints.punch and s.punch_in:
        for a, b in hints.punch:
            k = next((i for i, sg in enumerate(segs) if sg.t0 <= a < sg.t1), None)
            if k is None:
                continue
            sg = segs[k]
            if sg.state >= N or sg.kind not in ("speech", "alt", "cont"):
                continue
            b = min(b, sg.t1)
            if b - a < int(1.2 * AN_RATE):
                continue
            if a - sg.t0 < AN_RATE:
                a = sg.t0
            if sg.t1 - b < AN_RATE:
                b = sg.t1
            pieces = []
            if a > sg.t0:
                pieces.append(Seg(sg.state, sg.t0, a, sg.kind))
            pieces.append(Seg(sg.state, a, b, "punch"))
            if b < sg.t1:
                pieces.append(Seg(sg.state, b, sg.t1, "cont"))
            segs[k:k + 1] = pieces
    if forced_log:
        markers.extend((a, b, f"Вставка: {lbl}") for a, b, lbl in forced_log if lbl and not lbl.startswith("✂"))

    segs = [sg for sg in segs if sg.dur > 0]
    # проверка непрерывности
    for k in range(1, len(segs)):
        segs[k].t0 = segs[k - 1].t1
    if segs:
        segs[0].t0 = 0
        segs[-1].t1 = T
    return segs, markers


# --------------------------------------------------------------------------------------
# Камеры
# --------------------------------------------------------------------------------------
@dataclass
class Shot:
    cam: Optional[int]       # индекс видеодорожки (1-based) или None = чёрное
    f0: int                  # кадры секвенции
    f1: int
    state: int
    kind: str
    who: int = -1
    punch: bool = False


def _coverage(track: VTrack) -> List[Tuple[int, int]]:
    iv = sorted((c.start, c.end) for c in track.clips if c.enabled)
    merged: List[List[int]] = []
    for a, b in iv:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def _subtract(iv: Tuple[int, int], cov: List[Tuple[int, int]]) -> Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]:
    """Делит интервал на (покрытые, непокрытые) куски."""
    a, b = iv
    covered, gaps = [], []
    cur = a
    for c0, c1 in cov:
        if c1 <= cur or c0 >= b:
            continue
        if c0 > cur:
            gaps.append((cur, min(c0, b)))
        s0, s1 = max(cur, c0), min(b, c1)
        if s1 > s0:
            covered.append((s0, s1))
        cur = max(cur, s1)
        if cur >= b:
            break
    if cur < b:
        gaps.append((cur, b))
    return covered, gaps


def assign_cameras(segs: List[Seg], info: SeqInfo, v_roles: Dict[int, str], speakers: List[int],
                   s: Settings, rng: random.Random,
                   cam_bad: Optional[Dict[int, Tuple[np.ndarray, np.ndarray]]] = None,
                   reasons: Optional[Dict[int, str]] = None) -> Tuple[List[Shot], List[Tuple[int, int, str]]]:
    N = len(speakers)
    W = N
    spk_index = {spk: i for i, spk in enumerate(speakers)}
    cams: Dict[int, List[int]] = {i: [] for i in range(N + 1)}
    for vi, role in v_roles.items():
        if role == WIDE:
            cams[W].append(vi)
        elif role.startswith("S"):
            try:
                spk = int(role[1:])
            except ValueError:
                continue
            if spk in spk_index:
                cams[spk_index[spk]].append(vi)
    all_cams = sorted(v_roles.keys())
    tracks = {t.index: t for t in info.video}
    cov = {vi: _coverage(tracks[vi]) for vi in all_cams if vi in tracks}
    reasons = reasons or {}

    last_for_state: Dict[int, int] = {}
    shots: List[Shot] = []
    warn_markers: List[Tuple[int, int, str]] = []
    prev_cam: Optional[int] = None

    def to_f(t: int) -> int:
        return int(round(t / AN_RATE * info.fps))

    def mbad(c, t0, t1) -> float:
        if not cam_bad or c not in cam_bad or t1 <= t0:
            return 0.0
        return float(np.mean(cam_bad[c][0][t0:t1]))

    min_bad = int(0.8 * AN_RATE)

    for sg in segs:
        if to_f(sg.t1) <= to_f(sg.t0):
            continue
        st = sg.who if sg.kind == "reaction" and sg.who >= 0 else sg.state
        cands = list(cams.get(st, []))
        if not cands:
            cands = list(cams[W]) or [c for c in all_cams]
        last = last_for_state.get(st)
        # выбор ракурса
        if sg.kind in ("punch", "cont") and last in cands:
            pick = last                                  # наезд — та же камера
        elif len(cands) > 1:
            if s.angle_variety == "first" and sg.kind != "alt":
                pick = cands[0]
            elif s.angle_variety == "random":
                pool = [c for c in cands if c != prev_cam] or cands
                pick = rng.choice(pool)
            else:
                if last in cands:
                    pick = cands[(cands.index(last) + 1) % len(cands)] if sg.kind == "alt" or s.angle_variety == "alternate" else last
                else:
                    pick = cands[0]
                if pick == prev_cam:
                    pool = [c for c in cands if c != prev_cam]
                    if pool:
                        pick = pool[0]
        else:
            pick = cands[0] if cands else None
        # умный режим: не брать бракованный ракурс, если есть лучше
        if cam_bad and pick is not None and len(cands) > 1:
            b0 = mbad(pick, sg.t0, sg.t1)
            if b0 > 0.45:
                alt = min(cands, key=lambda c: mbad(c, sg.t0, sg.t1))
                if mbad(alt, sg.t0, sg.t1) < b0 - 0.2:
                    pick = alt
        if pick is not None:
            last_for_state[st] = pick

        # умный режим: подмена на участках брака внутри плана
        subs: List[Tuple[int, int, Optional[int]]] = [(sg.t0, sg.t1, pick)]
        if cam_bad and pick in cam_bad:
            bad, why = cam_bad[pick]
            seg_bad = bad[sg.t0:sg.t1] > 0.6
            runs = []
            t = 0
            while t < len(seg_bad):
                if seg_bad[t]:
                    r0 = t
                    while t < len(seg_bad) and seg_bad[t]:
                        t += 1
                    if t - r0 >= min_bad:
                        runs.append((sg.t0 + r0, sg.t0 + t))
                t += 1
            if runs:
                subs = []
                cur = sg.t0
                alts = [c for c in cands if c != pick] + [c for c in cams[W] if c not in cands]
                for r0, r1 in runs:
                    r0 = max(cur, r0 - int(0.2 * AN_RATE))
                    r1 = min(sg.t1, r1 + int(0.2 * AN_RATE))
                    if r0 - cur < int(0.7 * AN_RATE):
                        r0 = cur
                    if sg.t1 - r1 < int(0.7 * AN_RATE):
                        r1 = sg.t1
                    code = int(np.bincount(why[r0:r1].astype(int)).argmax()) if r1 > r0 else 0
                    rs = reasons.get(code, "брак")
                    good = [c for c in alts if mbad(c, r0, r1) < 0.4]
                    if r0 > cur:
                        subs.append((cur, r0, pick))
                    if good:
                        subs.append((r0, r1, good[0]))
                        warn_markers.append((to_f(r0), to_f(r1), f"⚠ V{pick}: {rs} — заменено на V{good[0]}"))
                    else:
                        subs.append((r0, r1, pick))
                        warn_markers.append((to_f(r0), to_f(r1), f"⚠ V{pick}: {rs} — нечем заменить"))
                    cur = r1
                if cur < sg.t1:
                    subs.append((cur, sg.t1, pick))

        for t0s, t1s, cam0 in subs:
            f0, f1 = to_f(t0s), to_f(t1s)
            if f1 <= f0:
                continue
            # покрытие (камера могла быть выключена)
            prefs = [cam0] + [c for c in cands if c != cam0] + [c for c in cams[W] if c not in cands] + \
                    [c for c in all_cams if c not in cands and c not in cams[W]]
            prefs = [c for c in prefs if c is not None and c in cov]
            pending = [(f0, f1)]
            pieces: List[Tuple[int, int, Optional[int]]] = []
            for c in prefs:
                nxt = []
                for iv in pending:
                    cv, gp = _subtract(iv, cov[c])
                    pieces += [(a, b, c) for a, b in cv]
                    nxt += gp
                pending = nxt
                if not pending:
                    break
            for a, b in pending:
                pieces.append((a, b, None))
                warn_markers.append((a, b, "Нет ни одной камеры"))
            for a, b, c in sorted(pieces):
                if c != cam0 and c is not None and (b - a) > 0 and cam0 is not None:
                    warn_markers.append((a, b, f"Камера V{cam0} не покрывает — подставлена V{c}"))
                shots.append(Shot(c, a, b, sg.state, sg.kind, sg.who, punch=(sg.kind == "punch" and c == pick)))
        if shots:
            prev_cam = shots[-1].cam
    # склеить соседние одинаковые
    merged: List[Shot] = []
    for sh in shots:
        if merged and merged[-1].cam == sh.cam and merged[-1].f1 == sh.f0 and merged[-1].punch == sh.punch:
            merged[-1].f1 = sh.f1
        else:
            merged.append(sh)
    return merged, warn_markers


# --------------------------------------------------------------------------------------
# Запись XML
# --------------------------------------------------------------------------------------
def _set_text(parent: ET.Element, tag: str, value) -> None:
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    el.text = str(value)


def _clone_piece(c: Clip, f0: int, f1: int, new_id: str, enabled: bool) -> ET.Element:
    e = copy.deepcopy(c.elem)
    e.set("id", new_id)
    r = c.ratio
    new_in = c.inp + int(round((f0 - c.start) * r))
    new_out = new_in + int(round((f1 - f0) * r))
    _set_text(e, "start", f0)
    _set_text(e, "end", f1)
    _set_text(e, "in", new_in)
    _set_text(e, "out", new_out)
    tin, tout = e.find("pproTicksIn"), e.find("pproTicksOut")
    if tin is not None and tout is not None:
        try:
            oti, oto = int(tin.text), int(tout.text)
            tpf = (oto - oti) / float(c.out - c.inp) if c.out > c.inp else TICKS_PER_SEC / c.clip_fps
            tin.text = str(int(round(oti + (new_in - c.inp) * tpf)))
            tout.text = str(int(round(oti + (new_out - c.inp) * tpf)))
        except (TypeError, ValueError, ZeroDivisionError):
            e.remove(tin)
            e.remove(tout)
    _set_text(e, "enabled", "TRUE" if (enabled and c.enabled) else "FALSE")
    for ln in e.findall("link"):
        e.remove(ln)
    return e


def _apply_scale(e: ET.Element, percent: float) -> None:
    """Цифровой наезд: Basic Motion → Scale × percent/100."""
    for eff in e.iter("effect"):
        if (eff.findtext("effectid") or "") == "basic":
            for prm in eff.findall("parameter"):
                if (prm.findtext("parameterid") or "") == "scale":
                    if prm.find("keyframe") is not None:
                        return
                    v = prm.find("value")
                    base = float(v.text) if v is not None and v.text else 100.0
                    if v is None:
                        v = ET.SubElement(prm, "value")
                    v.text = f"{base * percent / 100.0:.2f}"
                    return
            prm = ET.SubElement(eff, "parameter", {"authoringApp": "PremierePro"})
            for tag, val in (("parameterid", "scale"), ("name", "Scale"), ("valuemin", "0"), ("valuemax", "1000"),
                             ("value", f"{percent:.2f}")):
                ET.SubElement(prm, tag).text = val
            return
    flt = ET.SubElement(e, "filter")
    eff = ET.SubElement(flt, "effect")
    for tag, val in (("name", "Basic Motion"), ("effectid", "basic"), ("effectcategory", "motion"),
                     ("effecttype", "motion"), ("mediatype", "video")):
        ET.SubElement(eff, tag).text = val
    prm = ET.SubElement(eff, "parameter", {"authoringApp": "PremierePro"})
    for tag, val in (("parameterid", "scale"), ("name", "Scale"), ("valuemin", "0"), ("valuemax", "1000"),
                     ("value", f"{percent:.2f}")):
        ET.SubElement(prm, tag).text = val


def write_output(xml_path: str, out_path: str, shots: List[Shot], v_roles: Dict[int, str],
                 s: Settings, markers: List[Tuple[int, int, str]], media_dirs: Optional[List[str]] = None) -> None:
    info = load_sequence(xml_path, media_dirs)   # свежая копия дерева
    root = info.tree.getroot()
    seq = info.seq
    fulls = {fid: copy.deepcopy(el) for fid, el in info.files.items()}

    # убрать все связи (видео пересобираем, связи стали бы невалидны)
    for parent in seq.iter():
        for ln in parent.findall("link"):
            parent.remove(ln)

    existing_ids = {el.get("id") for el in root.iter() if el.get("id")}
    counter = [0]

    def new_id() -> str:
        while True:
            counter[0] += 1
            cid = f"clipitem-ac{counter[0]}"
            if cid not in existing_ids:
                existing_ids.add(cid)
                return cid

    cam_idx = sorted(i for i, r in v_roles.items() if r != IGNORE)
    tracks = {t.index: t for t in info.video}
    vroot = seq.find("media/video")

    def piece_list(track: VTrack, active: List[Tuple[int, int]], keep_inactive: bool,
                   punch: Optional[List[Tuple[int, int]]] = None) -> List[ET.Element]:
        res = []
        punch = punch or []
        for c in track.clips:
            pts = {c.start, c.end}
            for a, b in list(active) + list(punch):
                if c.start < a < c.end:
                    pts.add(a)
                if c.start < b < c.end:
                    pts.add(b)
            pts = sorted(pts)
            for a, b in zip(pts[:-1], pts[1:]):
                mid = (a + b) / 2.0
                on = any(x0 <= mid < x1 for x0, x1 in active)
                if on or keep_inactive:
                    el = _clone_piece(c, a, b, new_id(), on)
                    if on and any(x0 <= mid < x1 for x0, x1 in punch):
                        _apply_scale(el, s.punch_scale)
                    res.append(el)
        return res

    def replace_items(track_el: ET.Element, items: List[ET.Element]) -> None:
        children = list(track_el)
        pos = None
        for i, ch in enumerate(children):
            if ch.tag in ("clipitem", "transitionitem"):
                if pos is None:
                    pos = i
                track_el.remove(ch)
        if pos is None:
            pos = 0
        for k, it in enumerate(items):
            track_el.insert(pos + k, it)

    if s.output_mode == "single":
        first = cam_idx[0] if cam_idx else None
        items = []
        for sh in shots:
            if sh.cam is None:
                continue
            for c in tracks[sh.cam].clips:
                a, b = max(sh.f0, c.start), min(sh.f1, c.end)
                if b > a:
                    el = _clone_piece(c, a, b, new_id(), True)
                    if sh.punch:
                        _apply_scale(el, s.punch_scale)
                    items.append(el)
        if first is not None:
            replace_items(tracks[first].elem, items)
            for vi in cam_idx[1:]:
                vroot.remove(tracks[vi].elem)
    else:
        keep = s.output_mode != "layers_delete"
        for vi in cam_idx:
            active = [(sh.f0, sh.f1) for sh in shots if sh.cam == vi]
            punch = [(sh.f0, sh.f1) for sh in shots if sh.cam == vi and sh.punch]
            replace_items(tracks[vi].elem, piece_list(tracks[vi], active, keep, punch))

    # нормализуем <file>: первое вхождение — полное, остальные — ссылки
    seen = set()
    for f in list(seq.iter("file")):
        fid = f.get("id")
        if not fid:
            continue
        if fid not in seen:
            seen.add(fid)
            if len(list(f)) == 0 and fid in fulls:
                for ch in list(fulls[fid]):
                    f.append(copy.deepcopy(ch))
        else:
            for ch in list(f):
                f.remove(ch)

    # имя, uuid
    nm = seq.find("name")
    if nm is not None:
        nm.text = (nm.text or "Sequence") + s.sequence_suffix
    for u in seq.findall("uuid"):
        seq.remove(u)

    if s.add_markers:
        for a, b, text in markers:
            m = ET.SubElement(seq, "marker")
            ET.SubElement(m, "comment").text = "Viro"
            ET.SubElement(m, "name").text = text
            ET.SubElement(m, "in").text = str(int(a))
            ET.SubElement(m, "out").text = str(int(b))

    body = ET.tostring(root, encoding="unicode")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n')
        fh.write(body)


# --------------------------------------------------------------------------------------
# Высокоуровневый API
# --------------------------------------------------------------------------------------
def _tc(frames: int, fps: float) -> str:
    sec = frames / fps
    h, rem = divmod(sec, 3600)
    m, s_ = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s_:05.2f}"


class AutoCutProject:
    def __init__(self, xml_path: str, media_dirs: Optional[List[str]] = None):
        self.xml_path = xml_path
        self.media_dirs = media_dirs or []
        self.info = load_sequence(xml_path, self.media_dirs)
        self.levels: Dict[str, np.ndarray] = {}

    def describe(self) -> dict:
        i = self.info
        return {
            "name": i.name, "fps": round(i.fps, 3), "duration": _tc(i.duration, i.fps),
            "video": [{"id": f"V{t.index}", "label": t.label, "clips": len(t.clips)} for t in i.video],
            "audio": [{"id": a.sid, "label": a.label, "clips": len(a.clips), "group": a.group} for a in i.audio],
            "mapping": default_mapping(i), "warnings": i.warnings,
        }

    def analyze(self, source_ids: List[str], progress=None) -> None:
        need = [sid for sid in source_ids if sid not in self.levels]
        if need:
            self.levels.update(analyze_sources(self.info, need, progress))

    def run(self, mapping: dict, s: Settings, out_path: Optional[str] = None, progress=None,
            report_png: Optional[str] = None) -> dict:
        prog = progress or (lambda m: None)
        err = check_ffmpeg()
        if err and not self.levels:
            raise RuntimeError(err)
        a_map = {k: int(v or 0) for k, v in mapping.get("audio", {}).items()}
        used = [k for k, v in a_map.items() if v > 0]
        self.analyze(used, prog)
        prog("Распознаю, кто говорит…")
        speakers, db = speaker_levels(self.levels, {"audio": a_map})
        act = detect_activity(db, s)
        v_roles: Dict[int, str] = {}
        for k, role in mapping.get("video", {}).items():
            vi = int(str(k).lstrip("Vv"))
            if role and role != IGNORE:
                v_roles[vi] = role
        if not v_roles:
            raise ValueError("Ни одна видеодорожка не назначена (общий план или спикер).")
        has_wide = any(r == WIDE for r in v_roles.values())
        spk_index = {spk: i for i, spk in enumerate(speakers)}
        cams_per_state: Dict[int, int] = {}
        for r in v_roles.values():
            if r.startswith("S"):
                try:
                    si = spk_index.get(int(r[1:]))
                except ValueError:
                    si = None
                if si is not None:
                    cams_per_state[si] = cams_per_state.get(si, 0) + 1
        rng = random.Random(s.seed)
        names_map = mapping.get("names", {})
        names = [names_map.get(str(spk), f"Спикер {spk}") for spk in speakers]
        hints, cam_bad, highlights, speech, smart_warn, reasons = None, None, [], None, [], None
        cams_metrics = {}
        if s.smart:
            import smart_video as sv
            import smart_speech as ssp
            import smart_plan as spl
            cache = os.path.join(os.path.dirname(os.path.abspath(self.xml_path)), ".viro_cache")
            if s.video_analysis:
                try:
                    cams_metrics = sv.analyze_cameras(self.info, v_roles, s, cache, prog)
                except Exception as e:
                    smart_warn.append(f"Анализ картинки не удался: {e}")
                    prog("⚠ " + smart_warn[-1])
            if s.speech_analysis and s.stt_provider != "none":
                try:
                    speech = ssp.analyze_speech(self.info, used, act, names, s, cache, prog)
                except Exception as e:
                    smart_warn.append(f"Анализ речи не удался: {e}")
                    prog("⚠ " + smart_warn[-1])
            prog("Свожу картинку, смысл и звук в план…")
            hints, cam_bad, highlights = spl.build_hints(act, speakers, names, v_roles, cams_metrics, speech, s, has_wide)
            reasons = sv.REASONS
        prog("Строю план монтажа…")
        segs, ov_markers = plan_edit(act, s, has_wide, cams_per_state, self.info.fps, rng, hints)
        shots, warn_markers = assign_cameras(segs, self.info, v_roles, speakers, s, rng, cam_bad, reasons)
        fps = self.info.fps
        an_markers = list(ov_markers) + (list(hints.markers) if hints else [])
        markers = [(int(round(a / AN_RATE * fps)), int(round(b / AN_RATE * fps)), t) for a, b, t in an_markers]
        markers += warn_markers
        markers.sort(key=lambda m: m[0])
        self.last_markers = markers
        self.last_shots = shots
        if out_path:
            prog("Записываю XML…")
            write_output(self.xml_path, out_path, shots, v_roles, s, markers, self.media_dirs)
            if speech and speech.get("utts") and s.export_srt:
                import smart_plan as spl
                spl.write_srt(os.path.splitext(out_path)[0] + "_transcript.srt", speech["utts"], names)
        report = self._report(speakers, act, shots, mapping, markers)
        if s.smart:
            report["smart"] = {
                "face_backend": next((m.backend for m in cams_metrics.values()), "—") if cams_metrics else "—",
                "utterances": len(speech["utts"]) if speech else 0,
                "language": (speech or {}).get("language"),
                "highlights": [{"tc": _tc(int(h["t0"] * fps), fps), "speaker": h["speaker"],
                                "text": h["quote"] or h["text"][:120], "note": h["note"]} for h in highlights],
                "defects_s": {f"V{vi}": round(float((b[0] > 0.6).sum()) / AN_RATE, 1) for vi, b in (cam_bad or {}).items()},
                "punch_ins": sum(1 for sh in shots if sh.punch),
                "warnings": smart_warn,
            }
        if report_png:
            try:
                self.render_png(report_png, speakers, act, shots, mapping)
                report["png"] = report_png
            except Exception as e:  # matplotlib не обязателен
                report["png_error"] = str(e)
        prog("Готово.")
        self.last = {"speakers": speakers, "act": act, "shots": shots, "segs": segs}
        return report

    def _report(self, speakers, act, shots, mapping, markers) -> dict:
        names = mapping.get("names", {})
        fps = self.info.fps
        N = len(speakers)
        talk = {}
        for i, spk in enumerate(speakers):
            talk[names.get(str(spk), f"Спикер {spk}")] = round(float((act.raw[i] > 0.5).sum()) / AN_RATE, 1)
        cam_time: Dict[str, float] = {}
        for sh in shots:
            key = f"V{sh.cam}" if sh.cam else "нет камеры"
            cam_time[key] = cam_time.get(key, 0.0) + (sh.f1 - sh.f0) / fps
        lens = [(sh.f1 - sh.f0) / fps for sh in shots]
        kinds: Dict[str, int] = {}
        for sh in shots:
            kinds[sh.kind] = kinds.get(sh.kind, 0) + 1
        bleed = {}
        for i in range(N):
            for j in range(N):
                if i != j:
                    bleed[f"{names.get(str(speakers[j]), speakers[j])} → мик. {names.get(str(speakers[i]), speakers[i])}"] = round(float(act.att[i, j]), 1)
        return {
            "shots": len(shots), "cuts": max(0, len(shots) - 1),
            "avg_shot_s": round(float(np.mean(lens)), 2) if lens else 0,
            "min_shot_s": round(float(np.min(lens)), 2) if lens else 0,
            "max_shot_s": round(float(np.max(lens)), 2) if lens else 0,
            "talk_time_s": talk, "camera_time_s": {k: round(v, 1) for k, v in sorted(cam_time.items())},
            "shot_kinds": kinds, "bleed_db": bleed, "markers": len(markers),
            "edl": [{"tc": _tc(sh.f0, fps), "dur": round((sh.f1 - sh.f0) / fps, 2),
                     "cam": f"V{sh.cam}" if sh.cam else "—", "kind": sh.kind} for sh in shots],
        }

    def render_png(self, path, speakers, act, shots, mapping):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        names = mapping.get("names", {})
        N, T = act.a.shape
        tt = np.arange(T) / AN_RATE
        fig, axes = plt.subplots(N + 1, 1, figsize=(16, 1.4 * (N + 1) + 0.6), sharex=True)
        if N + 1 == 1:
            axes = [axes]
        for i in range(N):
            ax = axes[i]
            ax.fill_between(tt, 0, act.raw[i], step="mid", alpha=0.6)
            ax.set_ylim(0, 1.05)
            ax.set_yticks([])
            ax.set_ylabel(names.get(str(speakers[i]), f"S{speakers[i]}"), rotation=0, ha="right", va="center")
        ax = axes[-1]
        cams = sorted({sh.cam for sh in shots if sh.cam})
        cmap = plt.get_cmap("tab10")
        for sh in shots:
            if sh.cam is None:
                continue
            ax.broken_barh([(sh.f0 / self.info.fps, (sh.f1 - sh.f0) / self.info.fps)], (0, 1),
                           facecolors=cmap(cams.index(sh.cam) % 10))
        ax.set_yticks([])
        ax.set_ylabel("Камера", rotation=0, ha="right", va="center")
        from matplotlib.patches import Patch
        ax.legend(handles=[Patch(color=cmap(k % 10), label=f"V{c}") for k, c in enumerate(cams)],
                  loc="upper right", ncol=len(cams), fontsize=8)
        ax.set_xlabel("секунды")
        fig.tight_layout()
        fig.savefig(path, dpi=90)
        plt.close(fig)
