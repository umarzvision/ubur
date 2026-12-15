# -*- coding: utf-8 -*-
"""Секвенция Premiere в формате Final Cut Pro XML: чтение дорожек и запись готового монтажа.

Время клипа внутри исходника берём из pproTicksIn/Out (точные тики Premiere). Поля in/out считаются в кадрах
САМОГО КЛИПА, а не секвенции: камера 50 к/с в секвенции 25 к/с даёт out−in вдвое больше длины на таймлайне,
хотя скорость 100 %. Поэтому скорость = секунды исходника / секунды таймлайна, а не отношение кадров.
"""
from __future__ import annotations

import copy
import os
import re
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

TPS = 254016000000                      # тиков Premiere в секунде
WIDE = "wide"
IGNORE = "ignore"
STILLS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".psd", ".ai", ".bmp", ".gif", ".webp", ".heic", ".exr", ".dpx", ".svg",
          ".aegraphic", ".mogrt", ".prtl")


class TimelineError(RuntimeError):
    pass


def _int(el: Optional[ET.Element], tag: str, default: Optional[int] = None) -> Optional[int]:
    t = el.findtext(tag) if el is not None else None
    try:
        return int(float(t)) if t not in (None, "") else default
    except ValueError:
        return default


def rate_of(el: Optional[ET.Element], default: float) -> float:
    r = el.find("rate") if el is not None else None
    tb = _int(r, "timebase", 0) or 0
    if tb <= 0:
        return default
    return tb * 1000.0 / 1001.0 if (r.findtext("ntsc") or "").strip().upper() == "TRUE" else float(tb)


def url_to_path(url: str) -> str:
    if not url:
        return ""
    if url.lower().startswith("file:"):
        p = re.sub(r"^file:(//)?", "", url, flags=re.I)
        if p.lower().startswith("localhost"):
            p = p[9:]
        p = urllib.parse.unquote(p)
        if re.match(r"^/+[A-Za-z]:", p):                # /C:/… → C:/…
            return p.lstrip("/")
        if not p.startswith("/"):                        # file://server/share → //server/share
            return "//" + p
        return p
    return urllib.parse.unquote(url)


def path_to_url(path: str) -> str:
    p = os.path.abspath(path).replace("\\", "/")
    if p.startswith("//"):
        return "file:" + urllib.parse.quote(p, safe="/:")
    if not p.startswith("/"):
        p = "/" + p
    return "file://localhost" + urllib.parse.quote(p, safe="/:")


@dataclass
class Clip:
    elem: ET.Element
    start: int                 # кадры секвенции
    end: int
    inp: int                   # кадры клипа (в его частоте)
    out: int
    src0: float                # секунды исходника
    src1: float
    fps: float                 # секвенции
    path: Optional[str]
    name: str
    channel: int               # номер канала файла, с 1
    enabled: bool
    nested: bool = False

    @property
    def t0(self) -> float:
        return self.start / self.fps

    @property
    def t1(self) -> float:
        return self.end / self.fps

    @property
    def speed(self) -> float:
        d = self.t1 - self.t0
        v = (self.src1 - self.src0) / d if d > 0 and self.src1 > self.src0 else 1.0
        return 1.0 if abs(v - 1.0) < 0.004 else v

    @property
    def still(self) -> bool:
        return bool(self.path) and self.path.lower().endswith(STILLS)


@dataclass
class VTrack:
    index: int                 # 1-based
    elem: ET.Element
    clips: List[Clip]
    name: str = ""

    @property
    def id(self) -> str:
        return f"V{self.index}"

    def coverage(self) -> List[Tuple[int, int]]:
        res: List[List[int]] = []
        for a, b in sorted((c.start, c.end) for c in self.clips if c.enabled):
            if res and a <= res[-1][1]:
                res[-1][1] = max(res[-1][1], b)
            else:
                res.append([a, b])
        return [(a, b) for a, b in res]


@dataclass
class ATrack:
    """Один канал: Premiere «взрывает» стереодорожку на две дорожки XML."""
    id: str                    # A1, A1·L, A1·R, A2·3
    group: int
    sub: int
    nsub: int
    elem: ET.Element
    clips: List[Clip]
    muted: bool = False
    name: str = ""


@dataclass
class Timeline:
    tree: ET.ElementTree
    seq: ET.Element
    xml_path: str
    name: str
    fps: float
    tb: int
    ntsc: bool
    frames: int
    video: List[VTrack]
    audio: List[ATrack]
    files: Dict[str, ET.Element]
    warnings: List[str] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.frames / self.fps

    @property
    def ticks_per_frame(self) -> int:
        return TPS * 1001 // (self.tb * 1000) if self.ntsc else TPS // self.tb

    def vtrack(self, index: int) -> Optional[VTrack]:
        return next((t for t in self.video if t.index == index), None)


def _main_sequence(root: ET.Element) -> ET.Element:
    for xp in ("sequence", "project/children/sequence", "children/sequence", "bin/children/sequence"):
        found = [s for s in root.findall(xp) if s.find("media") is not None]
        if found:
            return found[0]
    for s in root.iter("sequence"):
        if s.find("media") is not None:
            return s
    raise TimelineError("В файле нет секвенции. Экспортируйте её из Premiere: Файл → Экспорт → Final Cut Pro XML.")


class _Resolver:
    """Находит переехавшие файлы по имени в указанных папках."""

    def __init__(self, dirs: Sequence[str]):
        self.dirs = [d for d in dirs if d and os.path.isdir(d)]
        self.index: Optional[Dict[str, str]] = None

    def __call__(self, path: str) -> str:
        if not path or os.path.exists(path) or not self.dirs:
            return path
        if self.index is None:
            self.index = {}
            for d in self.dirs:
                for base, _, files in os.walk(d):
                    for f in files:
                        self.index.setdefault(f.lower(), os.path.join(base, f))
        return self.index.get(re.split(r"[\\/]", path)[-1].lower(), path)


def load(xml_path: str, media_dirs: Sequence[str] = ()) -> Timeline:
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as e:
        raise TimelineError(f"XML повреждён: {e}")
    except OSError as e:
        raise TimelineError(f"Не читается файл секвенции: {e.strerror or e}")
    root = tree.getroot()
    seq = _main_sequence(root)
    r = seq.find("rate")
    tb = _int(r, "timebase", 25) or 25
    ntsc = ((r.findtext("ntsc") if r is not None else "") or "").strip().upper() == "TRUE"
    fps = tb * 1000.0 / 1001.0 if ntsc else float(tb)

    files: Dict[str, ET.Element] = {}
    for f in root.iter("file"):
        fid = f.get("id")
        if fid and len(f) and fid not in files:
            files[fid] = f
    resolve = _Resolver(media_dirs)

    def clips_of(track: ET.Element) -> List[Clip]:
        items = [e for e in track if e.tag in ("clipitem", "generatoritem", "transitionitem")]
        res = []
        for k, ci in enumerate(items):
            if ci.tag == "transitionitem":
                continue
            s, e = _int(ci, "start", -1), _int(ci, "end", -1)
            i, o = _int(ci, "in", 0), _int(ci, "out", 0)
            crate = rate_of(ci, fps)
            n = int(round((o - i) / crate * fps)) if crate else o - i

            def edge(tr):                                # край спрятан под переходом: точка склейки — середина
                a, b = _int(tr, "start"), _int(tr, "end")
                return (a + b) // 2 if a is not None and b is not None else None
            if s < 0:
                s = edge(items[k - 1]) if k and items[k - 1].tag == "transitionitem" else None
                s = (e - n if e >= 0 else None) if s is None else s
            if e < 0:
                e = edge(items[k + 1]) if k + 1 < len(items) and items[k + 1].tag == "transitionitem" else None
                e = (s + n if s is not None else None) if e is None else e
            if s is None or e is None or e <= s:
                continue
            f = ci.find("file")
            fid = f.get("id") if f is not None else None
            fe = files.get(fid, f) if f is not None else None
            path = resolve(url_to_path((fe.findtext("pathurl") or "") if fe is not None else ""))
            ti, to = _int(ci, "pproTicksIn"), _int(ci, "pproTicksOut")
            if ti is not None and to is not None and to > ti:
                a, b = ti / TPS, to / TPS
            else:
                a, b = i / crate, o / crate
            off = _int(ci.find("subclipinfo"), "startoffset", 0) or 0
            if off > 0:                                  # подклип: точки входа считаются от его начала
                a, b = a + off / crate, b + off / crate
            nested = ci.find("sequence") is not None
            res.append(Clip(ci, s, e, i, o, a, b, fps, path or None,
                            ci.findtext("name") or (os.path.basename(path) if path else "клип"),
                            _int(ci.find("sourcetrack"), "trackindex", 1) or 1,
                            (ci.findtext("enabled") or "TRUE").strip().upper() != "FALSE", nested))
        res.sort(key=lambda c: c.start)
        return res

    media = seq.find("media")
    video = [VTrack(k, tr, clips_of(tr)) for k, tr in enumerate(media.findall("video/track"), 1)]
    audio: List[ATrack] = []
    group = 0
    for tr in media.findall("audio/track"):
        try:
            cur, tot = int(tr.get("currentExplodedTrackIndex", "0")), int(tr.get("totalExplodedTrackCount", "1"))
        except ValueError:
            cur, tot = 0, 1
        if cur == 0 or group == 0:
            group += 1
        aid = f"A{group}" + ("" if tot <= 1 else ("·" + "LR"[cur] if tot == 2 and cur < 2 else f"·{cur + 1}"))
        muted = (tr.findtext("enabled") or "TRUE").strip().upper() == "FALSE"
        audio.append(ATrack(aid, group, cur, tot, tr, clips_of(tr), muted))

    ends = [c.end for t in video for c in t.clips] + [c.end for a in audio for c in a.clips]
    tl = Timeline(tree, seq, xml_path, seq.findtext("name") or "Секвенция", fps, tb, ntsc,
                  max(ends) if ends else (_int(seq, "duration", 0) or 0), video, audio, files)
    lost = sorted({c.path for t in list(video) + list(audio) for c in t.clips if c.path and not os.path.exists(c.path)})
    if lost:
        names = ", ".join(os.path.basename(re.split(r"[\\/]", p)[-1]) for p in lost[:4])
        tl.warnings.append(f"Не найдены файлы: {names}" + (f" и ещё {len(lost) - 4}" if len(lost) > 4 else "") +
                           ". Проверьте, подключён ли диск с материалом.")
    return tl


# ---------------------------------------------------------------------------------- запись
@dataclass
class Shot:
    cam: Optional[int]         # номер видеодорожки, None — ни одной камеры
    f0: int
    f1: int
    kind: str = "speech"       # speech | wide | overlap | pause | reaction | alt | open | close | cover
    who: int = -1              # кто говорит / чья реакция
    zoom: float = 1.0          # цифровой наезд


def merge_shots(shots: List[Shot]) -> List[Shot]:
    res: List[Shot] = []
    for s in shots:
        if s.f1 <= s.f0:
            continue
        if res and res[-1].cam == s.cam and res[-1].f1 == s.f0 and abs(res[-1].zoom - s.zoom) < 1e-6:
            res[-1].f1 = s.f1
        else:
            res.append(copy.copy(s))
    return res


def _set(parent: ET.Element, tag: str, value) -> None:
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    el.text = str(value)


def _scale(e: ET.Element, k: float) -> None:
    """Наезд: «Движение» → Масштаб × k. Анимированный масштаб не трогаем."""
    def new_param(eff):
        prm = ET.SubElement(eff, "parameter", {"authoringApp": "PremierePro"})
        for tag, val in (("parameterid", "scale"), ("name", "Scale"), ("valuemin", "0"), ("valuemax", "1000"), ("value", f"{100 * k:.2f}")):
            ET.SubElement(prm, tag).text = val
    for eff in e.iter("effect"):
        if (eff.findtext("effectid") or "") == "basic":
            for prm in eff.findall("parameter"):
                if (prm.findtext("parameterid") or "") == "scale":
                    if prm.find("keyframe") is None:
                        _set(prm, "value", f"{float(prm.findtext('value') or 100) * k:.2f}")
                    return
            new_param(eff)
            return
    eff = ET.SubElement(ET.SubElement(e, "filter"), "effect")
    for tag, val in (("name", "Basic Motion"), ("effectid", "basic"), ("effectcategory", "motion"), ("effecttype", "motion"), ("mediatype", "video")):
        ET.SubElement(eff, tag).text = val
    new_param(eff)


def _piece(c: Clip, a: int, b: int, at: int, new_id: str, on: Optional[bool], zoom: float = 1.0) -> ET.Element:
    """Кусок клипа [a, b) исходного таймлайна, положенный на кадр at."""
    e = copy.deepcopy(c.elem)
    e.set("id", new_id)
    n = float(c.end - c.start)
    i0 = c.inp + int(round((a - c.start) * (c.out - c.inp) / n)) if c.out > c.inp else c.inp
    i1 = c.inp + int(round((b - c.start) * (c.out - c.inp) / n)) if c.out > c.inp else c.inp + (b - a)
    for tag, val in (("start", at), ("end", at + b - a), ("in", i0), ("out", i1)):
        _set(e, tag, val)
    ti, to = _int(e, "pproTicksIn"), _int(e, "pproTicksOut")
    if ti is not None and to is not None and to > ti:
        _set(e, "pproTicksIn", ti + int(round((to - ti) * (a - c.start) / n)))
        _set(e, "pproTicksOut", ti + int(round((to - ti) * (b - c.start) / n)))
    if on is not None:
        _set(e, "enabled", "TRUE" if (on and c.enabled) else "FALSE")
    if zoom > 1.001:
        _scale(e, zoom)
    return e


def write(xml_path: str, out_path: str, shots: List[Shot], cams: Sequence[int], *, layout: str = "layers",
          suffix: str = " — uBur", markers: Sequence[Tuple[int, int, str]] = (), remove: Sequence[Tuple[int, int]] = (),
          media_dirs: Sequence[str] = ()) -> dict:
    """layout: layers — каждая камера на своей дорожке, лишнее выключено; clean — лишнее удалено; single — всё на одной дорожке."""
    tl = load(xml_path, media_dirs)                      # свежая копия дерева
    root, seq = tl.tree.getroot(), tl.seq
    full = {fid: copy.deepcopy(el) for fid, el in tl.files.items()}
    cuts = []
    for a, b in sorted((int(a), int(b)) for a, b in remove):
        a, b = max(0, a), min(tl.frames, b)
        if b > a:
            if cuts and a <= cuts[-1][1]:
                cuts[-1][1] = max(b, cuts[-1][1])
            else:
                cuts.append([a, b])

    def gone(f: int) -> int:                             # сколько кадров вырезано до f
        return sum(min(f, b) - a for a, b in cuts if a < f)

    ids = {el.get("id") for el in root.iter() if el.get("id")}
    count = [0]

    def new_id() -> str:
        while True:
            count[0] += 1
            i = f"clipitem-u{count[0]}"
            if i not in ids:
                return i

    # Видео пересобирается, и связи с ним стали бы неверны. Связи звука со звуком оставляем: по ним Premiere узнаёт стереопары.
    sound = {c.elem.get("id"): (k, i) for k, t in enumerate(tl.audio, 1) for i, c in enumerate(t.clips, 1) if c.elem.get("id")}
    pairs: Dict[str, List[str]] = {}
    for parent in list(seq.iter()):
        links = parent.findall("link")
        for ln in links:
            parent.remove(ln)
        mine = [r for r in dict.fromkeys((ln.findtext("linkclipref") or "").strip() for ln in links) if r in sound]
        if parent.get("id") in sound and parent.get("id") in mine and len(mine) > 1:
            pairs[parent.get("id")] = mine

    def tie(group: Sequence[ET.Element]) -> None:
        """Связать клипы друг с другом: у каждого — полный список группы, как пишет сам Premiere."""
        for e in group:
            at = next((k for k, ch in enumerate(e) if ch.tag in ("logginginfo", "colorinfo", "labels", "comments")), len(e))
            for n, o in enumerate(group):
                ln = ET.Element("link")
                e.insert(at + n, ln)
                for tag, val in (("linkclipref", o.get("id")), ("mediatype", "audio"), ("trackindex", where[id(o)][0]), ("clipindex", where[id(o)][1]), ("groupindex", 1)):
                    ET.SubElement(ln, tag).text = str(val)

    def keep(a: int, b: int) -> List[Tuple[int, int]]:
        """Куски [a, b), которые остаются после вырезания пауз."""
        res, cur = [], a
        for x, y in cuts:
            if y <= cur:
                continue
            if x >= b:
                break
            if x > cur:
                res.append((cur, x))
            cur = max(cur, y)
        if cur < b:
            res.append((cur, b))
        return res

    def put(track: ET.Element, items: List[ET.Element]) -> None:
        pos = None
        for k, ch in enumerate(list(track)):
            if ch.tag in ("clipitem", "generatoritem", "transitionitem"):
                pos = k if pos is None else pos
                track.remove(ch)
        for k, it in enumerate(items):
            track.insert((pos or 0) + k, it)

    by_index = {t.index: t for t in tl.video}
    vroot = seq.find("media/video")
    pieces = 0

    def camera_items(t: VTrack, only_active: bool) -> List[ET.Element]:
        mine = [s for s in shots if s.cam == t.index]
        res = []
        for c in t.clips:
            marks = {c.start, c.end}
            for s in mine:
                marks.update(x for x in (s.f0, s.f1) if c.start < x < c.end)
            marks = sorted(marks)
            runs: List[list] = []
            for a, b in zip(marks[:-1], marks[1:]):
                s = next((s for s in mine if s.f0 <= a < s.f1), None)
                z = s.zoom if s else 1.0
                if runs and runs[-1][2] == bool(s) and runs[-1][3] == z and not s:
                    runs[-1][1] = b
                else:
                    runs.append([a, b, bool(s), z])
            for a, b, on, z in runs:
                if only_active and not on:
                    continue
                for x, y in keep(a, b):
                    res.append(_piece(c, x, y, x - gone(x), new_id(), on, z))
        return res

    cams = [c for c in cams if c in by_index]
    if layout == "single" and cams:
        items = [(_int(e, "start", 0), e) for c in cams for e in camera_items(by_index[c], True)]
        items.sort(key=lambda x: x[0])
        put(by_index[cams[0]].elem, [e for _, e in items])
        pieces = len(items)
        for c in cams[1:]:
            vroot.remove(by_index[c].elem)
    else:
        for c in cams:
            items = camera_items(by_index[c], layout == "clean")
            pieces += len(items)
            put(by_index[c].elem, items)
    where: Dict[int, Tuple[int, int]] = {}                # новый звуковой клип → (дорожка, номер на ней)
    parts: Dict[str, List[ET.Element]] = {c.elem.get("id"): [c.elem] for t in tl.audio for c in t.clips if c.elem.get("id")}
    if cuts:                                              # остальные дорожки — графика, звук — сдвигаем вместе
        for t in [t for t in tl.video if t.index not in cams]:
            put(t.elem, [_piece(c, x, y, x - gone(x), new_id(), None) for c in t.clips for x, y in keep(c.start, c.end)])
        for t in tl.audio:
            row = []
            for c in t.clips:
                got = [_piece(c, x, y, x - gone(x), new_id(), None) for x, y in keep(c.start, c.end)]
                parts[c.elem.get("id") or f"?{id(c)}"] = got
                row += got
            put(t.elem, row)
        _set(seq, "duration", tl.frames - gone(tl.frames))
    for k, t in enumerate(tl.audio, 1):
        for i, e in enumerate([e for e in t.elem if e.tag == "clipitem"], 1):
            where[id(e)] = (k, i)
    for group in {tuple(sorted(g)) for g in pairs.values()}:
        rows = [parts[i] for i in group]
        if len({len(r) for r in rows}) == 1:              # куски одинаково порезаны — связываем попарно
            for same in zip(*rows):
                if len({(e.findtext("start"), e.findtext("end")) for e in same}) == 1:
                    tie(same)

    seen = set()                                          # первое вхождение <file> — полное, остальные — ссылки
    for f in list(seq.iter("file")):
        fid = f.get("id")
        if not fid:
            continue
        if fid in seen:
            for ch in list(f):
                f.remove(ch)
        else:
            seen.add(fid)
            if len(f) == 0 and fid in full:
                f.extend(copy.deepcopy(ch) for ch in full[fid])

    name = tl.name + suffix
    _set(seq, "name", name)
    u = seq.find("uuid")
    if u is not None:
        u.text = str(uuid.uuid4())
    for a, b, text in markers:
        if not keep(a, max(b, a + 1)):
            continue
        m = ET.SubElement(seq, "marker")
        ET.SubElement(m, "comment").text = "uBur"
        ET.SubElement(m, "name").text = text
        ET.SubElement(m, "in").text = str(a - gone(a))
        ET.SubElement(m, "out").text = str(max(b - gone(b), a - gone(a) + 1) if b > a else -1)
    write_tree(root, out_path)
    return {"name": name, "pieces": pieces, "frames": tl.frames - gone(tl.frames)}


def write_tree(root: ET.Element, out_path: str) -> None:
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n')
        fh.write(ET.tostring(root, encoding="unicode"))
    os.replace(tmp, out_path)
