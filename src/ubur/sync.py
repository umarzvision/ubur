# -*- coding: utf-8 -*-
"""Синхронизация по звуку: из россыпи файлов камер и рекордеров — готовая секвенция для монтажа.

Петличка и микрофон камеры звучат по-разному, но люди начинают и кончают говорить в одни и те же мгновения. Сначала по этим
мгновениям находится грубое смещение (до миллисекунд десяти), затем точное — по самой волне. Если часы диктофона убегают,
дорожка режется в паузах и подвигается по кадру, чтобы к концу часа губы не разошлись со словами.
"""
from __future__ import annotations

import math
import os
import re
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import media
from .timeline import TPS, path_to_url, write_tree

ER = 100                                    # отсчётов огибающей в секунду
SR = 8000
BAND = ((150, 500), (500, 1400), (1400, 3600))


class SyncError(RuntimeError):
    pass


@dataclass
class Item:
    path: str
    info: dict
    env: Optional[np.ndarray] = None        # (T, полосы)
    at: Optional[float] = None              # начало на общей шкале, с
    sure: float = 0.0
    drift: float = 0.0                      # мс за час
    slope: float = 0.0                      # то же, секунд на секунду
    group: str = ""
    pieces: List[Tuple[float, float, float]] = field(default_factory=list)   # (начало в файле, длина, место на шкале)

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def dur(self) -> float:
        return self.info["duration"]

    @property
    def is_video(self) -> bool:
        return bool(self.info["video"])


def envelope(path: str, cancel=None) -> np.ndarray:
    """Начала звуков в трёх полосах: громкость и тембр микрофона роли не играют."""
    cp = media.cache_path("env", media.file_key(path), "v2")
    got = media.load_npz(cp)
    if got is not None:
        return got["e"]
    hop, win = SR // ER, SR // 25
    f = np.fft.rfftfreq(win, 1 / SR)
    sel = [(f >= a) & (f < b) for a, b in BAND]
    w = np.hanning(win).astype(np.float32)
    buf, out = np.zeros(0, np.float32), []
    for x in media.read_audio(path, 0, 0, SR, None, cancel):
        buf = np.concatenate([buf, x[0]])
        n = (len(buf) - win) // hop + 1
        if n > 0:
            s = np.abs(np.fft.rfft(np.lib.stride_tricks.sliding_window_view(buf, win)[:n * hop:hop] * w, axis=1)) ** 2
            out.append(np.stack([s[:, m].sum(axis=1) for m in sel], axis=1))
            buf = buf[n * hop:]
    if not out:
        raise media.MediaError(f"В «{os.path.basename(path)}» слишком мало звука")
    L = 10 * np.log10(np.concatenate(out) + 1e-9).astype(np.float32)
    L = np.maximum(L, np.percentile(L, 15, axis=0) + 4)
    from .voice import smooth
    e = np.maximum(L - smooth(L, ER), 0)
    e = (e / (e.std(axis=0) + 1e-6)).astype(np.float32)
    media.save_npz(cp, e=e)
    return e


def _corr(a: np.ndarray, b: np.ndarray) -> Tuple[float, float]:
    """Смещение b относительно a (с) и уверенность: во сколько раз главный пик выше следующего."""
    n = 1 << int(math.ceil(math.log2(len(a) + len(b))))
    c = np.zeros(n)
    for k in range(a.shape[1]):
        x, y = a[:, k] - a[:, k].mean(), b[:, k] - b[:, k].mean()
        c += np.fft.irfft(np.fft.rfft(x, n) * np.conj(np.fft.rfft(y, n)), n)
    lag = np.concatenate([np.arange(0, len(a)), np.arange(-len(b) + 1, 0)])
    v = np.concatenate([c[:len(a)], c[n - len(b) + 1:]])
    over = np.minimum(len(a), lag + len(b)) - np.maximum(0, lag)      # общая длина при таком сдвиге
    v = np.where(over > 3 * ER, v / np.sqrt(over + 20 * ER), -1)
    i = int(v.argmax())
    far = np.abs(lag - lag[i]) > ER // 2
    second = float(v[far].max()) if far.any() else 0.0
    return lag[i] / ER, float(v[i] / max(second, 1e-9)) if v[i] > 0 else 0.0


def _fine(a: str, b: str, ta: float, tb: float, dur: float, reach: float, cancel=None) -> Optional[Tuple[float, float]]:
    """Точный сдвиг по волне (GCC-PHAT): на сколько b позже a, с. None — ненадёжно."""
    try:
        x = media.load_audio(a, max(0, ta), dur, SR, None, cancel)[0]
        y = media.load_audio(b, max(0, tb), dur, SR, None, cancel)[0]
    except media.MediaError:
        return None
    n = min(len(x), len(y))
    if n < 3 * SR or x[:n].std() < 1e-5 or y[:n].std() < 1e-5:
        return None
    N = 1 << int(math.ceil(math.log2(2 * n)))
    X, Y = np.fft.rfft(x[:n] * np.hanning(n), N), np.fft.rfft(y[:n] * np.hanning(n), N)
    R = X * np.conj(Y)
    f = np.fft.rfftfreq(N, 1 / SR)
    R = R / (np.abs(R) + 1e-9) * ((f > 120) & (f < 3400))
    r = np.fft.irfft(R, N)
    m = int(reach * SR)
    w = np.concatenate([r[-m:], r[:m + 1]])
    w = np.abs(w)
    i = int(w.argmax())
    good = float(w[i] / (np.median(w) + 1e-12))
    return ((i - m) / SR, good) if good > 7 else None


def _device(it: Item) -> str:
    """Одно устройство — одна дорожка: папка, формат и «корень» имени."""
    v = it.info["video"]
    stem = re.sub(r"\d+$", "", os.path.splitext(it.name)[0])
    if re.match(r"^G[XH]\d{6}$", os.path.splitext(it.name)[0], re.I):
        stem = "GoPro"
    sig = f"{v['w']}x{v['h']}@{v['fps']:.2f}/{v['codec']}" if v else f"{it.info['audio_codec']}/{it.info['rate']}/{it.info['audio']}"
    return f"{os.path.dirname(it.path)}|{sig}|{stem if not v else ''}"


def synchronize(paths: Sequence[str], progress: Optional[Callable[[str, float], None]] = None, cancel=None) -> Tuple[List[Item], List[str]]:
    say = progress or (lambda m, f: None)
    items, notes = [], []
    for p in dict.fromkeys(media.plain_path(p) for p in paths):
        try:
            info = media.probe(p)
        except media.MediaError as e:
            notes.append(str(e))
            continue
        if not info["audio"]:
            notes.append(f"{os.path.basename(p)}: нет звука, синхронизировать не по чему — пропущен")
        elif info["duration"] < 4:
            notes.append(f"{os.path.basename(p)}: короче 4 секунд — пропущен")
        else:
            items.append(Item(p, info))
    if len(items) < 2:
        raise SyncError("Нужно хотя бы два файла со звуком: камеры и рекордеры." + (" " + "; ".join(notes[:3]) if notes else ""))
    total, done = sum(i.dur for i in items), [0.0]

    def env(it: Item):
        it.env = envelope(it.path, cancel)
        done[0] += it.dur
        say(f"Слушаю {it.name}", 0.75 * done[0] / total)
    with ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(env, items))
    # часы — главная камера: звук под картинку подвинуть можно, картинку под звук — нет
    items.sort(key=lambda i: (not i.is_video, -i.dur, i.name))
    items[0].at, items[0].sure = 0.0, 99.0
    left = items[1:]
    tried: Dict[Tuple[int, int], Tuple[float, float]] = {}
    while left:                                                        # каждый следующий файл цепляем к самому похожему из расставленных
        best = None
        for it in left:
            for q in [x for x in items if x.at is not None]:
                key = (id(q), id(it))
                if key not in tried:
                    if cancel is not None and cancel.is_set():
                        raise media.Cancelled()
                    tried[key] = _corr(q.env, it.env)
                d, s = tried[key]
                if best is None or s > best[0]:
                    best = (s, it, q, d)
        s, it, q, d = best
        if s < 1.2:
            for it in left:
                notes.append(f"{it.name}: не нашлось общего звука с остальными — не поставлен")
            break
        say(f"Сопоставляю {it.name}", 0.75 + 0.2 * (len(items) - len(left)) / len(items))
        it.at, it.sure = q.at + d, s
        near = sorted([x for x in items if x.at is not None and x is not it and tried.get((id(x), id(it)), (0, 0))[1] >= max(2.0, 0.3 * s)],
                      key=lambda x: -tried[(id(x), id(it))][1])[:3] or [q]
        fits = [f for f in (_refine(it, x, cancel) for x in near) if f]     # петличка «суше» камеры и даёт место точнее
        proof = 0
        if fits:
            proof, _, at, it.slope = max(fits, key=lambda f: f[0] >= 3 and f[1])
            it.at, it.drift = at, it.slope * 3600 * 1000
        if s < 2.5 and proof < 3:                                       # похоже на случайное совпадение
            it.at, it.slope, it.drift = None, 0.0, 0.0
            tried[(id(q), id(it))] = (d, 0.0)
            continue
        if s < 3 and proof < 5:
            notes.append(f"{it.name}: совпадение слабое, проверьте глазами")
        left.remove(it)
    placed = [i for i in items if i.at is not None]
    if len(placed) < 2:
        raise SyncError("У этих файлов нет общего звука — синхронизировать не по чему.")
    t0 = min(i.at for i in placed)
    for i in placed:
        i.at -= t0
        i.group = _device(i)
    for g in {i.group for i in placed}:                                 # главы одной записи идут встык, без щели в кадр
        row = sorted([i for i in placed if i.group == g], key=lambda i: i.at)
        for p, i in zip(row[:-1], row[1:]):
            if abs(p.at + p.dur * (1 + p.slope) - i.at) < 0.09:
                i.at = p.at + p.dur * (1 + p.slope)
    for i in placed:
        _split(i)
        if len(i.pieces) > 1:
            notes.append(f"{i.name}: часы {'спешат' if i.slope < 0 else 'отстают'} на {abs(i.drift):.0f} мс за час — выровнено")
    return placed, notes


def _refine(it: Item, q: Item, cancel=None) -> Optional[Tuple[int, float, float, float]]:
    """Точное место и уход часов: сверяем саму волну в нескольких местах. (сколько мест сошлось, чёткость, место, уход)"""
    a, b = max(it.at, q.at), min(it.at + it.dur, q.at + q.dur)
    span = b - a
    if span < 6:
        return None
    win = min(12.0, span - 1.5)
    n = 3 if span < 60 else 5 if span < 300 else 9
    pts = []
    for k in range(n):
        t = a + 0.7 + (span - win - 1.4) * (k + 0.5) / n
        r = _fine(q.path, it.path, (t - q.at) / (1 + q.slope), t - it.at, win, 0.16, cancel)
        if r:
            pts.append((t - it.at, r[0], r[1]))
    if len(pts) < 2:
        return None
    u, d, g = (np.array([p[j] for p in pts]) for j in range(3))
    best = (0.0, 0.0, 0.0)
    lines = [(0.0, float(x)) for x in d]                                # часы идут одинаково…
    if span > 420:                                                      # …или расходятся по прямой
        lines += [((d[j] - d[i]) / (u[j] - u[i]), d[i] - u[i] * (d[j] - d[i]) / (u[j] - u[i])) for i in range(len(u)) for j in range(i + 1, len(u))]
    for k, c in lines:
        if abs(k) < 3e-4:
            hit = np.abs(d - k * u - c) < 0.005
            score = hit.sum() - (0.5 if k else 0.0)
            if score > best[0]:
                best = (float(score), float(k), float(c))
    _, k, c = best
    hit = np.abs(d - k * u - c) < 0.005
    if hit.sum() < 2:
        return None
    if k and hit.sum() >= 4:
        k, c = np.polyfit(u[hit], d[hit], 1)
    else:
        k, c = 0.0, float(np.median(d[hit]))
    if abs(k) * 3600 < 0.012:                                           # меньше 12 мс за час — не уход, а погрешность замера
        c, k = float(np.median(d[hit])), 0.0
    return int(hit.sum()), float(np.median(g[hit]) * hit.mean()), it.at + float(c), float(k)


def _split(it: Item) -> None:
    """Уход часов лечим подвижками: режем в самых тихих местах, за кусок набегает не больше 20 мс (видео — не больше полукадра)."""
    k = it.slope
    it.pieces = [(0.0, it.dur, it.at)]
    if abs(k) * it.dur < 0.03:
        it.at += k * it.dur / 2
        it.pieces = [(0.0, it.dur, it.at)]
        return
    step = max(20.0, 0.02 / abs(k)) if not it.is_video else 1.0 / it.info["video"]["fps"] / abs(k)
    loud = it.env.sum(axis=1)
    cuts, t = [0.0], step
    while t < it.dur - step / 2:
        i0, i1 = max(0, int((t - 15) * ER)), int((t + 15) * ER)
        w = np.convolve(loud[i0:i1], np.ones(30) / 30, mode="same")
        cuts.append((i0 + 15 + int(w[15:-15].argmin())) / ER if len(w) > 60 else t)
        t += step
    cuts.append(it.dur)
    it.pieces = [(a, b - a, it.at + a + k * (a + b) / 2) for a, b in zip(cuts[:-1], cuts[1:]) if b > a]


# ---------------------------------------------------------------------------------- секвенция
def _rate_el(parent: ET.Element, fps: float) -> None:
    r = ET.SubElement(parent, "rate")
    tb = int(round(fps))
    ET.SubElement(r, "timebase").text = str(tb)
    ET.SubElement(r, "ntsc").text = "TRUE" if abs(fps - tb) > 0.005 else "FALSE"


def _t(parent: ET.Element, tag: str, text="") -> ET.Element:
    e = ET.SubElement(parent, tag)
    e.text = str(text)
    return e


def nice_fps(x: float) -> float:
    for f in (23.976, 24, 25, 29.97, 30, 47.952, 48, 50, 59.94, 60):
        if abs(x - f) < 0.02:
            return {23.976: 24000 / 1001, 29.97: 30000 / 1001, 47.952: 48000 / 1001, 59.94: 60000 / 1001}.get(f, float(f))
    return float(round(x)) or 25.0


def tracks_of(items: Sequence[Item]) -> Tuple[List[List[Item]], List[List[Item]]]:
    """Камеры и рекордеры по дорожкам: файлы одного устройства подряд, если не накладываются."""
    def lay(group: List[Item]) -> List[List[Item]]:
        rows: List[List[Item]] = []
        for g in dict.fromkeys(i.group for i in sorted(group, key=lambda i: (i.group, i.at))):
            mine: List[List[Item]] = []
            for it in sorted([i for i in group if i.group == g], key=lambda i: i.at):
                row = next((r for r in mine if r[-1].at + r[-1].dur <= it.at + 0.25), None)
                (row.append(it) if row is not None else mine.append([it]))
            rows += mine
        return rows
    return lay([i for i in items if i.is_video]), lay([i for i in items if not i.is_video])


def build_xml(items: Sequence[Item], out: str, name: str, fps: Optional[float] = None, size: Optional[Tuple[int, int]] = None) -> dict:
    cams, recs = tracks_of(items)
    if not cams and not recs:
        raise SyncError("Нечего ставить в секвенцию")
    main = max((i for r in cams for i in r), key=lambda i: i.dur, default=None)
    if fps is None:
        fps = nice_fps(main.info["video"]["fps"]) if main else 25.0
    if size is None:
        v = main.info["video"] if main else {"w": 1920, "h": 1080, "rotation": 0}
        w, h = (v["h"], v["w"]) if abs(v.get("rotation", 0)) in (90, 270) else (v["w"], v["h"])
        size = (w // 2, h // 2) if w >= 3800 else (w, h)                  # 4K ставим в HD: остаётся запас на наезд
    root = ET.Element("xmeml", version="4")
    seq = ET.SubElement(root, "sequence", id="sequence-1", explodedTracks="true")
    _t(seq, "uuid", uuid.uuid4())
    total = int(math.ceil(max(a + d for i in items for _, d, a in i.pieces) * fps))
    _t(seq, "duration", total)
    _rate_el(seq, fps)
    _t(seq, "name", name)
    md = ET.SubElement(seq, "media")
    vid, aud = ET.SubElement(md, "video"), ET.SubElement(md, "audio")
    sc = ET.SubElement(ET.SubElement(vid, "format"), "samplecharacteristics")
    _rate_el(sc, fps)
    for k, x in (("width", size[0]), ("height", size[1]), ("anamorphic", "FALSE"), ("pixelaspectratio", "square"), ("fielddominance", "none"), ("colordepth", 24)):
        _t(sc, k, x)
    _t(aud, "numOutputChannels", 2)
    sc = ET.SubElement(ET.SubElement(aud, "format"), "samplecharacteristics")
    _t(sc, "depth", 16)
    _t(sc, "samplerate", 48000)
    fid: Dict[str, str] = {}
    n = [0]

    def clip(track: ET.Element, it: Item, piece, audio_ch: Optional[int], channels: str = "mono") -> ET.Element:
        n[0] += 1
        a, d, at = piece
        crate = nice_fps(it.info["video"]["fps"]) if it.is_video else fps
        f0 = int(round(at * fps))
        a += f0 / fps - at                                                # остаток меньше кадра уходит в точку входа
        if a < 0:
            f0 += 1
            a += 1 / fps
        ln = max(1, int((d - max(0.0, a - piece[0])) * fps))
        c = ET.SubElement(track, "clipitem", {"id": f"clipitem-{n[0]}", **({"premiereChannelType": channels} if audio_ch is not None else {})})
        if it.path not in fid:
            fid[it.path] = f"{len(fid) + 1}"
        _t(c, "masterclipid", "masterclip-" + fid[it.path])
        _t(c, "name", it.name)
        _t(c, "enabled", "TRUE")
        _t(c, "duration", int(it.dur * crate))
        _rate_el(c, crate)
        _t(c, "start", f0)
        _t(c, "end", f0 + ln)
        _t(c, "in", int(round(a * crate)))
        _t(c, "out", int(round((a + ln / fps) * crate)))
        if audio_ch is None:
            a = round(a * crate) / crate                                  # видео — ровно по кадрам исходника
        _t(c, "pproTicksIn", int(round(a * TPS)))
        _t(c, "pproTicksOut", int(round((a + ln / fps) * TPS)))
        f = ET.SubElement(c, "file", id="file-" + fid[it.path])
        if it.path not in full:
            full.add(it.path)
            _t(f, "name", it.name)
            _t(f, "pathurl", path_to_url(it.path))
            _rate_el(f, crate)
            _t(f, "duration", int(it.dur * crate))
            m = ET.SubElement(f, "media")
            if it.is_video:
                s = ET.SubElement(ET.SubElement(m, "video"), "samplecharacteristics")
                _rate_el(s, crate)
                for k, x in (("width", it.info["video"]["w"]), ("height", it.info["video"]["h"]), ("anamorphic", "FALSE"), ("pixelaspectratio", "square"), ("fielddominance", "none")):
                    _t(s, k, x)
            au = ET.SubElement(m, "audio")
            s = ET.SubElement(au, "samplecharacteristics")
            _t(s, "depth", 16)
            _t(s, "samplerate", it.info["rate"])
            _t(au, "channelcount", sum(it.info["audio"]))
        if audio_ch is not None:
            s = ET.SubElement(c, "sourcetrack")
            _t(s, "mediatype", "audio")
            _t(s, "trackindex", audio_ch)
        elif it.is_video:
            w, h = it.info["video"]["w"], it.info["video"]["h"]
            if abs(it.info["video"].get("rotation", 0)) in (90, 270):
                w, h = h, w
            k = max(size[0] / w, size[1] / h) * 100                       # вписать в кадр секвенции
            if abs(k - 100) > 1:
                from .timeline import _scale
                _scale(c, k / 100)
        return c
    full: set = set()
    links: Dict[Tuple[str, float, int], List[Tuple[ET.Element, str, int, int]]] = {}
    for vi, row in enumerate(cams, 1):
        tr = ET.SubElement(vid, "track")
        ci = 0
        for it in row:
            for p in it.pieces:
                ci += 1
                links.setdefault((it.path, p[0], 0), []).append((clip(tr, it, p, None), "video", vi, ci))
        _t(tr, "enabled", "TRUE")
        _t(tr, "locked", "FALSE")
    ai = 0
    for row, camera in [(r, True) for r in cams] + [(r, False) for r in recs]:
        ch = max(min(2, sum(i.info["audio"])) if camera else sum(i.info["audio"]) for i in row)
        kind = "Stereo" if ch == 2 else "Mono"
        groups = [(0, 1)] if ch == 2 else [(k,) for k in range(ch)]        # многоканальный рекордер — по дорожке на канал
        for g in groups:
            for k, c0 in enumerate(g):
                ai += 1
                tr = ET.SubElement(aud, "track", currentExplodedTrackIndex=str(k), totalExplodedTrackCount=str(len(g)), premiereTrackType=kind)
                ci = 0
                for it in [i for i in row if c0 < sum(i.info["audio"]) or len(g) == 2]:
                    for p in it.pieces:
                        ci += 1
                        links.setdefault((it.path, p[0], g[0]), []).append((clip(tr, it, p, min(c0, sum(it.info["audio"]) - 1) + 1, kind.lower()), "audio", ai, ci))
                _t(tr, "enabled", "FALSE" if camera and recs else "TRUE")  # есть рекордеры — черновой звук камер выключаем
                _t(tr, "locked", "FALSE")
    for row in links.values():
        if len(row) > 1:
            for c, _, _, _ in row:
                for o, mt, ti, ci in row:
                    ln = ET.SubElement(c, "link")
                    _t(ln, "linkclipref", o.get("id"))
                    _t(ln, "mediatype", mt)
                    _t(ln, "trackindex", ti)
                    _t(ln, "clipindex", ci)
                    _t(ln, "groupindex", 1)
    write_tree(root, out)
    return {"name": name, "fps": fps, "size": size, "seconds": total / fps,
            "cams": [[i.name for i in r] for r in cams], "mics": [[i.name for i in r] for r in recs]}
