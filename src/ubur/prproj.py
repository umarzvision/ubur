# -*- coding: utf-8 -*-
"""Ракурсы мультикама прямо в файле проекта Premiere.

Скриптам Premiere не даёт выбирать ракурс мультикам-клипа. Но .prproj — это сжатый XML, и ракурс каждого куска записан в нём
открыто: <SelectedTrackIndex> у VideoClip (0 = первая видеодорожка исходной мультикам-секвенции). Панель режет копию
секвенции, сохраняет и закрывает проект, этот модуль вписывает ракурсы, и проект открывается снова. Куски остаются
живыми мультикам-клипами: любой можно переключить цифрой, как обычно.

Файл не разбирается целиком: он бывает на сотни мегабайт. Меняются только нужные байты, остальное переносится как есть.
"""
from __future__ import annotations

import gzip
import os
import re
import shutil
import time
from typing import Dict, List, Optional, Sequence, Tuple

_OBJ = re.compile(rb"<([A-Za-z0-9_.]+) Object(?:U)?ID=\"([^\"]+)\"")


class ProjectFileError(RuntimeError):
    pass


def read(path: str) -> Tuple[bytes, bool]:
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw), True
        except (OSError, EOFError) as e:
            raise ProjectFileError(f"Файл проекта повреждён: {e}")
    if raw[:5] != b"<?xml":
        raise ProjectFileError("Это не файл проекта Premiere")
    return raw, False


class _Index:
    """Объекты проекта по идентификатору; тело вырезается по требованию."""

    def __init__(self, xml: bytes):
        self.xml = xml
        self.at: Dict[bytes, List[Tuple[bytes, int]]] = {}       # номер бывает общим у объектов разных видов (старые проекты, столбцы панели)
        for m in _OBJ.finditer(xml):
            self.at.setdefault(m.group(2), []).append((m.group(1), m.start()))

    def span(self, oid: bytes, tag: Optional[bytes] = None) -> Tuple[int, int]:
        t = next((q for q in self.at.get(oid, ()) if tag is None or q[0] == tag), None)
        if not t:
            raise KeyError(oid)
        end = self.xml.find(b"</" + t[0] + b">", t[1])
        if end < 0:
            raise KeyError(oid)
        return t[1], end + len(t[0]) + 3

    def body(self, oid: bytes, tag: Optional[bytes] = None) -> bytes:
        a, b = self.span(oid, tag)
        return self.xml[a:b]


def _one(rx: bytes, s: bytes) -> Optional[bytes]:
    m = re.search(rx, s)
    return m.group(1) if m else None


def _pieces(ix: _Index, seq_id: str, track: int) -> List[dict]:
    """Куски видеодорожки: начало и конец в тиках, объект VideoClip, ракурс."""
    try:
        seq = ix.body(seq_id.encode(), b"Sequence")
    except KeyError:
        raise ProjectFileError("В сохранённом проекте нет новой секвенции")
    group = None
    for ref in re.findall(rb"<Second Object(?:U)?Ref=\"([^\"]+)\"", seq):
        try:
            group = ix.body(ref, b"VideoTrackGroup")
            break
        except KeyError:
            continue
    if group is None:
        raise ProjectFileError("Незнакомое устройство файла проекта (нет видеодорожек)")
    uid = _one(rb"<Track Index=\"%d\" Object(?:U)?Ref=\"([^\"]+)\"" % track, group)
    if uid is None:
        raise ProjectFileError(f"В секвенции нет дорожки V{track + 1}")
    res = []
    for ref in re.findall(rb"<TrackItem Index=\"\d+\" ObjectRef=\"(\d+)\"", ix.body(uid, b"VideoClipTrack")):
        try:
            item = ix.body(ref, b"VideoClipTrackItem")
            sub = ix.body(_one(rb"<SubClip ObjectRef=\"(\d+)\"", item) or b"", b"SubClip")
            vid = _one(rb"<Clip ObjectRef=\"(\d+)\"", sub) or b""
            clip = ix.body(vid, b"VideoClip")
        except KeyError:
            continue
        tag = b"VideoClip"
        if b"<IsMulticam>" not in clip:                          # старый Premiere держит ракурс не в клипе, а в его источнике
            src = _one(rb"<Source ObjectRef=\"(\d+)\"", clip) or b""
            try:
                clip, vid, tag = ix.body(src, b"VideoSequenceSource"), src, b"VideoSequenceSource"
            except KeyError:
                pass
        sel = _one(rb"<SelectedTrackIndex>(\d+)<", clip)
        res.append({"start": int(_one(rb"<Start>(-?\d+)<", item) or 0), "end": int(_one(rb"<End>(-?\d+)<", item) or 0),
                    "clip": vid, "tag": tag, "angle": int(sel) if sel is not None else None,
                    "multicam": b"<IsMulticam>true</IsMulticam>" in clip})
    return res


def anatomy(path: str, seq_id: str) -> str:
    """Как устроена секвенция в файле — в журнал, если файл не разобрался. Имён и путей тут нет."""
    try:
        ix = _Index(read(path)[0])
        seq = ix.body(seq_id.encode())
        i = seq.find(b"<TrackGroups")
        refs = re.findall(rb"Object(?:U)?Ref=\"([^\"]+)\"", seq[i:i + 900])
        return seq[i:i + 900].decode("utf-8", "replace") + "\n" + str({r.decode(): [t.decode() for t, _ in ix.at.get(r, [])] for r in refs})
    except Exception as e:                                        # noqa: BLE001
        return repr(e)


def read_angles(path: str, seq_id: str, track: int) -> List[dict]:
    xml, _ = read(path)
    return _pieces(_Index(xml), seq_id, track)


def set_angles(path: str, seq_id: str, track: int, want: Sequence[Sequence[int]], out: Optional[str] = None) -> dict:
    """want: [(начало, конец, ракурс с 0)] в тиках. Кусок получает ракурс того отрезка плана, в котором лежит его середина.
    Запись — через временный файл: проект либо новый целиком, либо прежний."""
    xml, packed = read(path)
    ix = _Index(xml)
    pieces = _pieces(ix, seq_id, track)
    plan = sorted((int(a), int(b), int(c)) for a, b, c in want)
    edits: List[Tuple[int, int, bytes]] = []
    done, off, kept, seen = 0, 0, 0, set()
    for p in pieces:
        mid = (p["start"] + p["end"]) // 2
        angle = next((c for a, b, c in plan if a <= mid < b), None)
        if angle is None:
            kept += 1
            continue
        if not p["multicam"]:
            off += 1                                        # мультикам на куске выключен — ракурса у него нет
            continue
        if p["clip"] in seen:
            raise ProjectFileError("Два куска ссылаются на один клип — так Premiere не пишет, останавливаюсь")
        seen.add(p["clip"])
        done += 1
        if p["angle"] == angle:
            continue
        a, b = ix.span(p["clip"], p["tag"])
        m = re.compile(rb"<SelectedTrackIndex>\d+</SelectedTrackIndex>").search(xml, a, b)
        new = b"<SelectedTrackIndex>%d</SelectedTrackIndex>" % angle
        if m:
            edits.append((m.start(), m.end(), new))
        else:
            k = xml.index(b"<IsMulticam>true</IsMulticam>", a, b) + len(b"<IsMulticam>true</IsMulticam>")
            edits.append((k, k, new))
    if not done:
        raise ProjectFileError("На кусках не включён мультикам — ракурсы записать некуда" if off else
                               "Куски мультикама не нашлись в сохранённом проекте")
    edits.sort()
    parts, at = [], 0
    for a, b, new in edits:
        parts += [xml[at:a], new]
        at = b
    parts.append(xml[at:])
    data = b"".join(parts)
    if not data.rstrip().endswith(b"</PremiereData>"):
        raise ProjectFileError("Файл проекта обрывается на середине — ничего не записано")
    out = out or path
    tmp = out + ".uBur.tmp"
    with open(tmp, "wb") as fh:
        fh.write(gzip.compress(data, 6) if packed else data)
        fh.flush()
        os.fsync(fh.fileno())
    check = {(p["start"], p["end"]): p["angle"] for p in read_angles(tmp, seq_id, track)}   # перечитываем то, что записали
    bad = 0
    for p in pieces:
        mid = (p["start"] + p["end"]) // 2
        angle = next((c for a, b, c in plan if a <= mid < b), None)
        if angle is not None and p["multicam"] and check.get((p["start"], p["end"])) != angle:
            bad += 1
    if bad:
        os.remove(tmp)
        raise ProjectFileError("Проверка записи не прошла — проект оставлен как был")
    shutil.copystat(path, tmp)
    os.replace(tmp, out)
    return {"pieces": len(pieces), "set": done, "changed": len(edits), "not_multicam": off, "outside": kept}


def backup(path: str, folder: str, keep: int = 10) -> str:
    """Копия проекта перед изменением. Хранятся последние keep штук."""
    os.makedirs(folder, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    dst = os.path.join(folder, f"{base} — до uBur {time.strftime('%Y-%m-%d %H-%M-%S')}.prproj")
    shutil.copy2(path, dst)
    old = sorted(f for f in os.listdir(folder) if f.startswith(base + " — до uBur ") and f.endswith(".prproj"))
    for f in old[:-keep]:
        try:
            os.remove(os.path.join(folder, f))
        except OSError:
            pass
    return dst
