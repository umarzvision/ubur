# -*- coding: utf-8 -*-
"""Всё вместе: секвенция Premiere → кто где и когда говорит → план → готовый монтаж.

Project держит разобранную секвенцию и всё, что о ней уже известно. Звук и картинка читаются один раз, а план после любого
движка пересчитывается за доли секунды — поэтому панель показывает монтаж вживую.

Настройки приходят словарём cfg:
  mics   {"A1": 1, "A2": 2, "A3": 0}                номер человека; 0 — микрофон не нужен
  split  {"A1": 2}                                   на одном микрофоне говорят несколько человек
  cams   {"V1": "wide", "V2": "S1", "V3": "S1+S2", "V4": "ignore"}; "all" — оператор ведёт того, кто говорит,
         "S1/S3/S4" — ведёт одного из этих троих
  seen   [[12.0, 15.0, 0]]                           один микрофон на всех: где по губам видно, кто говорит (секунды и номер человека с 0)
  names  ["Ведущий", "Гость"]
  style  calm | normal | lively | reels              характер
  tempo  -1…1                                        реже или чаще резать, чем обычно для этого характера
  opts   {"min_shot": …}                             поправки к характеру (поля plan.Style)
  sens   0…1                                         насколько тихую речь ловить
  look   {"on": true, "focus": …}                    следить за браком картинки (умный режим)
  talk   {"on": true, "bad": "cover|mark|off"}       учитывать смысл речи (умный режим)
  cut_pauses  секунды                                вырезать паузы длиннее; 0 — нет
"""
from __future__ import annotations

import base64
import dataclasses
import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import faces, media, picture, plan, scenes, speech, timeline, voice
from .timeline import TPS, Shot
from .voice import RATE, Voices, runs

Progress = Optional[Callable[[str, float], None]]
_MUSIC = re.compile(r"музык|music|jingle|джингл|минус|instrumental|\bbgm\b|soundtrack|саундтрек|\bmus\b|ambient|sfx|\bfx\b", re.I)
READY = " — uBur"                              # так заканчиваются имена готовых секвенций


class ProjectError(RuntimeError):
    pass


def _main_name(clips) -> str:
    """Имя файла, который занимает на дорожке больше всего времени."""
    t: Dict[str, float] = {}
    for c in clips:
        t[c.name] = t.get(c.name, 0) + c.t1 - c.t0
    return max(t, key=t.get) if t else ""


_PLAIN = set("""rec record recorder zoom dji tx rx mic mics mix lav lavalier audio audios track tr trk sound snd ch channel chan left right stereo mono
wav mp3 new file untitled tascam sony rode wireless boom take scene cam camera video clip ext int input out line voice untagged sync copy final edit
img mvi dsc gopro iphone android recording memo day part podcast interview speech studio default
петличка петлички петля микрофон микрофоны мик звук аудио запись дорожка трек канал рекордер диктофон левый правый новый новая копия общий зал подкаст
интервью видео камера клип голос речь эфир съемка съёмка часть дубль спикер drift corrected""".split())


def person_name(file: str) -> str:
    """«Фируз петличка 2.wav» → «Фируз». Служебное имя (REC_0003, ZOOM0001) — пусто."""
    words = re.findall(r"[^\W\d_]{3,}", os.path.splitext(file)[0])
    good = [w for w in words if w.lower() not in _PLAIN and len(set(w.lower())) > 1 and not (w.isupper() and len(w) <= 4 and w.isascii())
            and not re.fullmatch(r"[bcdfghjklmnpqrstvwxz]+", w.lower())]
    return " ".join(w[:1].upper() + w[1:] for w in good[:2]) if 0 < len(good) <= 2 else ""


class Project:
    def __init__(self, xml: str, key: str = "", media_dirs: Sequence[str] = ()):
        self.tl = timeline.load(xml, media_dirs)
        self.key, self.media_dirs = key, list(media_dirs)
        self.used: Optional[List[Tuple[int, int]]] = None        # мультикам: какие кадры исходной лежат на таймлайне
        if self.tl.frames <= 0:
            raise ProjectError("Секвенция пустая")
        self.levels: Dict[str, np.ndarray] = {}
        self.roles: Dict[str, voice.MicRole] = {}
        self.looks: Dict[int, picture.Look] = {}
        self.views: Dict[int, faces.CamView] = {}                  # лица на камерах: смотрим один раз
        self.spans: Dict[str, List[scenes.Span]] = {}              # кто в кадре и когда — у камер, которые водят
        self.talked: Optional[speech.Talked] = None
        self._talk_sig = None
        self._voices: Optional[Voices] = None
        self._voice_sig = None
        self._views: Dict[int, faces.CamView] = {}
        self.warnings = list(self.tl.warnings)
        self.cams = self._scan_video()
        self.mics = self._scan_audio()

    def use(self, parts: Optional[Sequence[dict]], zero: int = 0) -> None:
        """Куски мультикама на таймлайне: о монтаже за их пределами ни считать, ни предупреждать незачем."""
        tick, rows = self.tl.ticks_per_frame, []
        for p in parts or ():
            a, n = int(p["in"]), int(p["end"]) - int(p["start"])
            if zero and a >= zero and a + n > int(self.tl.duration * TPS) + tick:
                a -= zero
            rows.append((max(0, int(a // tick)), min(self.tl.frames, int(round((a + n) / tick)))))
        self.used = None
        for a, b in sorted(r for r in rows if r[1] > r[0]):
            if self.used and a <= self.used[-1][1] + 1:
                self.used[-1] = (self.used[-1][0], max(b, self.used[-1][1]))
            else:
                self.used = (self.used or []) + [(a, b)]

    # ------------------------------------------------------------------ что лежит в секвенции
    def _scan_video(self) -> List[dict]:
        res = []
        for t in self.tl.video:
            on = [c for c in t.clips if c.enabled]
            if not on:
                continue
            real = [c for c in on if not c.still and (c.path or c.nested)]
            dur = sum(c.t1 - c.t0 for c in real)
            share = dur / self.tl.duration
            files = len({c.path or c.name for c in real})
            longest = max((c.t1 - c.t0 for c in real), default=0.0)
            if not real:
                kind = "graphics"
            elif files >= 4 and dur / files < 25 and share < 0.7:
                kind = "inserts"                             # перебивки: много коротких файлов
            elif share >= 0.2 or longest >= 60:
                kind = "camera"
            else:
                kind = "inserts"
            res.append({"id": t.id, "index": t.index, "name": _main_name(real or on), "files": files, "share": round(min(1.0, share), 3),
                        "kind": kind, "offline": bool(real) and not any(c.path and os.path.isfile(c.path) for c in real if not c.nested),
                        "nested": any(c.nested for c in real)})
        return res

    def _scan_audio(self) -> List[dict]:
        res = []
        paths = {c.path for t in self.tl.audio for c in t.clips if c.enabled and c.path and os.path.isfile(c.path)}

        def look(p):
            try:
                return p, media.probe(p)
            except media.MediaError:
                return p, None
        with ThreadPoolExecutor(max_workers=4) as ex:
            info = dict(ex.map(look, paths))
        for t in self.tl.audio:
            on = [c for c in t.clips if c.enabled]
            good = [c for c in on if c.path and info.get(c.path) and info[c.path]["audio"]]
            if not on:
                continue
            share = sum(c.t1 - c.t0 for c in good) / self.tl.duration
            name = _main_name(good or on)
            cam = sum(c.t1 - c.t0 for c in good if info[c.path]["video"]) > 0.5 * sum(c.t1 - c.t0 for c in good) if good else False
            kind = "offline" if not good else "music" if _MUSIC.search(name) or _MUSIC.search(t.name or "") else \
                "short" if share < 0.08 else "camera" if cam else "recorder"
            res.append({"id": t.id, "group": t.group, "name": name, "share": round(min(1.0, share), 3), "muted": t.muted, "kind": kind,
                        "sub": t.sub, "nsub": t.nsub})
        return res

    def first_mics(self) -> List[str]:
        """Какие дорожки слушать: рекордеры и петлички; звук камер — только если без него не обойтись (его долго читать)."""
        rec = [m for m in self.mics if m["kind"] == "recorder"]
        cam = [m for m in self.mics if m["kind"] == "camera"]
        live = [m for m in rec if not m["muted"]]
        if len(live) >= 2:
            return [m["id"] for m in live]
        if len(rec) >= 2:
            return [m["id"] for m in rec]
        pool = rec + ([m for m in cam if not m["muted"]] or cam)
        return [m["id"] for m in pool]

    def camera_ids(self, cfg: Optional[dict] = None) -> List[int]:
        want = (cfg or {}).get("cams") or {}
        return [c["index"] for c in self.cams if (want.get(c["id"]) not in (None, "", "ignore") if want else c["kind"] == "camera")]

    def thumbs(self, width: int = 320, cancel=None) -> Dict[str, str]:
        """Кадр с каждой камеры (data:image/jpeg) — там, где человек уже в кадре, а не на подготовке."""
        def one(c):
            tr = self.tl.vtrack(c["index"])
            for k in (0.42, 0.2, 0.7, 0.05):
                src = faces.source_at(tr, self.tl.duration * k)
                if src and not (cancel is not None and cancel.is_set()):
                    b = media.grab_frame(src[0], src[1], width)
                    if b:
                        return c["id"], "data:image/jpeg;base64," + base64.b64encode(b).decode("ascii")
            return c["id"], ""
        with ThreadPoolExecutor(max_workers=3) as ex:
            return {k: v for k, v in ex.map(one, [c for c in self.cams if c["kind"] != "graphics"]) if v}

    # ------------------------------------------------------------------ звук
    def listen(self, ids: Sequence[str], progress: Progress = None, cancel=None) -> None:
        new = [i for i in ids if i not in self.levels]
        if new:
            self.levels.update(voice.timeline_bands(self.tl, new, progress, cancel))
            self._voice_sig = None

    def sort_mics(self, ids: Sequence[str]) -> Dict[str, dict]:
        """Роли микрофонов: {id: {person, role, seconds, like, peak}}"""
        ids = [i for i in ids if i in self.levels]
        roles = voice.mic_roles([self.levels[i] for i in ids]) if ids else []
        out = {}
        for i, r in zip(ids, roles):
            x = self.levels[i]
            ok = ~np.isnan(x[:, 0])
            pw = 10 * np.log10(np.power(10.0, x[ok] / 10).sum(axis=1) + 1e-12) if ok.any() else np.array([-110.0])
            self.roles[i] = r
            out[i] = {"role": r.role, "person": r.voice + 1 if r.role in ("voice", "same") else 0, "seconds": round(r.speech),
                      "like": ids[r.like] if r.like >= 0 else "", "peak": round(float(np.percentile(pw, 98)), 1)}
        if ids and not any(r["role"] == "voice" for r in out.values()):        # всё очень тихо — отдаём самый громкий
            best = max(out, key=lambda i: out[i]["peak"])
            out[best].update(role="voice", person=1)
        return out

    def people(self, cfg: dict) -> Tuple[List[str], int]:
        """(микрофон каждого человека, сколько всего людей)"""
        mics = {k: int(v or 0) for k, v in (cfg.get("mics") or {}).items()}
        n = max(mics.values(), default=0)
        own = []
        for p in range(1, n + 1):
            mine = [m for m, q in mics.items() if q == p and m in self.levels]
            if mine:                                                          # у человека два микрофона — берём тот, где он слышнее
                own.append(max(mine, key=lambda m: self.roles[m].speech if m in self.roles and self.roles[m].role == "voice" else -1))
        split = int(((cfg.get("split") or {}).get(own[0]) or 1) if len(own) == 1 else 1)
        return own, max(len(own), split)

    def _seen(self, cfg: dict, n: int) -> List[Tuple[float, float, int]]:
        seen = [(float(a), float(b), int(k)) for a, b, k in cfg.get("seen") or []]
        return seen if {k for _, _, k in seen} == set(range(n)) else []      # примеры не на столько людей — не годятся

    def faces_on(self, cams: Sequence[int], cancel=None) -> Dict[int, faces.CamView]:
        new = [c for c in cams if c not in self.views]
        if new:
            self.views.update(faces.survey(self.tl, new, cancel=cancel))
        return {c: self.views[c] for c in cams if c in self.views}

    def voices(self, cfg: dict) -> Voices:
        own, n = self.people(cfg)
        if not own:
            raise ProjectError("Не выбран ни один микрофон. Отметьте, на каких дорожках слышно людей.")
        sens = float(cfg.get("sens", 0.5) or 0)
        seen = self._seen(cfg, n)
        sig = (tuple(own), n, round(sens, 2), len(seen))
        if self._voice_sig == sig and self._voices is not None:
            return self._voices
        if len(own) > 1 or n == 1:
            v = voice.separate([self.levels[m] for m in own], sens)
        else:
            v = _split_one(self.levels[own[0]], n, sens, seen)
        v.ids = own if len(own) == n else own * n
        self._voices, self._voice_sig = v, sig
        return v

    # ------------------------------------------------------------------ кто на какой камере
    def who(self, cfg: dict, progress: Progress = None, cancel=None) -> Dict[str, dict]:
        """{V1: {role, sure}}. Роль пустая — определить не удалось."""
        cams = [c["index"] for c in self.cams if c["kind"] == "camera"]
        v = self.voices(cfg)
        K, res = v.n, {}
        usable = [i for i in cams if not next(c for c in self.cams if c["index"] == i)["offline"]]
        sig = media.digest(self._stamp(usable), v.ids, K, int(v.on.sum() // 500), "who3")
        cp = media.cache_path("who", sig) + ".json"
        try:
            with open(cp, encoding="utf-8") as fh:
                res = json.load(fh)
                self.spans = {i: [tuple(s) for s in d["spans"]] for i, d in res.items() if d.get("spans")}
                return res
        except (OSError, ValueError):
            pass
        try:
            say = progress or (lambda m, p: None)
            if progress:
                progress("Смотрю, кто на какой камере", 0.02)
            views = {c: dataclasses.replace(q) for c, q in self.faces_on(usable, cancel).items()}
            taught = [int(c) for c in cfg.get("seen_cams") or []]
            if taught and len(taught) == K and self._seen(cfg, K):    # кто на какой камере, уже знаем: по ней голос и выучили
                res = {f"V{c}": {"role": f"S{taught.index(c) + 1}" if c in taught else "wide" if c in views and views[c].seen >= 0.34 else "",
                                 "sure": 0.9 if c in taught else 0.5, "faces": views[c].faces if c in views else 0, "lips": []} for c in cams}
                self.spans = {}
                return res
            if K > 1:
                faces.lips(self.tl, usable, v.on, views, progress=lambda m, p: say(m, 0.4 * p), cancel=cancel)
            role, sure = faces.assign(views, K)
            res = {f"V{c}": {"role": role.get(c, ""), "sure": round(float(sure.get(c, 0)), 2), "faces": views[c].faces if c in views else 0,
                             "lips": [round(1000 * x, 1) for x in views[c].lips] if c in views else []} for c in cams}
            near = [c for c in usable if K > 1 and views[c].seen >= 0.34 and views[c].faces < 2]
            for n, c in enumerate(near):
                d = res[f"V{c}"]
                only = int(d["role"][1:]) - 1 if re.fullmatch(r"S\d+", d["role"]) and d["sure"] >= 0.5 else None
                spans = scenes.track(self.tl, c, v.on, lambda p: say("Смотрю, на кого и когда направлена камера", 0.4 + 0.6 * (n + p) / len(near)), cancel, only)
                _by_spans(res[f"V{c}"], spans, K)
            self.spans = {i: d["spans"] for i, d in res.items() if d.get("spans")}
            _one_each(res, K)
            with open(cp, "w", encoding="utf-8") as fh:
                json.dump(res, fh)
        except faces.NoFaces as e:
            res = {f"V{c}": {"role": "", "sure": 0.0, "why": str(e)} for c in cams}
        except media.MediaError as e:
            res = {f"V{c}": {"role": "", "sure": 0.0, "why": str(e)} for c in cams}
        return res

    def by_lips(self, cfg: dict, progress: Progress = None, cancel=None) -> Tuple[List[Tuple[float, float, int]], int]:
        """Микрофон один, а крупных камер несколько: по губам находим примеры, где чей голос. И сколько таких камер."""
        cams = [c["index"] for c in self.cams if c["kind"] == "camera" and not c["offline"]]
        say = progress or (lambda m, p: None)
        try:
            views = self.faces_on(cams, cancel)
            near = [c for c in cams if views[c].seen >= 0.34 and views[c].faces < 1.5 and views[c].size >= 0.16]
            if len(near) < 2:
                return [], 0
            got = faces.speakers(self.tl, near, self.voices(cfg).on[0], 12 * len(near),
                                 progress=lambda p: say("Микрофон один на всех. Учу голоса по губам", p), cancel=cancel)
        except (faces.NoFaces, media.MediaError):
            return [], 0
        mine = [c for c in near if sum(q[2] == c for q in got) >= 2]
        return [(round(a, 2), round(b, 2), c) for a, b, c in got if c in mine] if len(mine) > 1 else [], len(near)

    def guess_cams(self, found: Dict[str, dict], K: int) -> Dict[str, str]:
        """Роли всем камерам: что узнали — ставим, остальное раскладываем по порядку дорожек (панель попросит проверить)."""
        cams = [c for c in self.cams if c["kind"] == "camera"]
        res = {c["id"]: (found.get(c["id"]) or {}).get("role", "") for c in cams}
        blank = [i for i, r in res.items() if not r]
        shown = {p for r in res.values() if r.startswith("S") for p in re.split(r"[+/]", r)}
        left = [f"S{k + 1}" for k in range(K) if f"S{k + 1}" not in shown]
        if blank and "wide" not in res.values() and len(blank) > len(left):
            res[blank.pop(0 if len(blank) != 3 or K != 2 else 1)] = "wide"      # привычный порядок: человек — общий — человек
        for i in blank:
            res[i] = left.pop(0) if left else "wide"
        for c in self.cams:
            res.setdefault(c["id"], "ignore")
        return res

    # ------------------------------------------------------------------ умный режим
    def look(self, cfg: dict, progress: Progress = None, cancel=None) -> Optional[str]:
        cams = [c for c in self.camera_ids(cfg) if c not in self.looks and not next(x for x in self.cams if x["index"] == c)["nested"]]
        if cams:
            self.looks.update(picture.analyze(self.tl, cams, progress, cancel))
        return faces.available()

    def talk(self, cfg: dict, progress: Progress = None, cancel=None) -> dict:
        v = self.voices(cfg)
        t = cfg.get("talk") or {}
        own = list(dict.fromkeys(v.ids))
        names = self.names(cfg, v.n)
        lang = t.get("language", "tgk") or ""
        got = speech.transcribe(self.tl, own, v, lang, progress, cancel, bool(t.get("cached")))
        if got is None:                                              # просили без новых трат, а готового текста нет
            return {"lines": 0, "missing": True}
        words, resp = got
        lines = speech.lines_of(words)
        speech.rules(lines, words)
        ai, warn = t.get("ai") or "", []
        if ai and lines:
            warn = speech.understand(lines, words, names, ai, t.get("model") or "", progress, cancel=cancel)
        self.talked = speech.Talked(words, lines, speech.sounds_of(words), warn, resp.get("language_code", lang))
        self._talk_sig = tuple(own)
        return {"lines": len(lines), "words": sum(not w.event for w in words), "warnings": warn, "strong": sum(u.weight >= 3 for u in lines),
                "language": self.talked.language}

    def names(self, cfg: dict, K: int) -> List[str]:
        got = cfg.get("names") or []
        return [(got[k] if k < len(got) and got[k] else f"Человек {k + 1}") for k in range(K)]

    # ------------------------------------------------------------------ план
    def style(self, cfg: dict) -> plan.Style:
        d = plan.Style.make(plan.STYLES.get(cfg.get("style") or "normal", plan.STYLES["normal"])).dict()
        f = 2.0 ** (-0.9 * max(-1.0, min(1.0, float(cfg.get("tempo") or 0))))
        for k in ("min_shot", "max_shot", "cut_price"):
            d[k] = round(d[k] * f, 2)
        d["bore"] = d["bore"] / f
        d.update({k: v for k, v in (cfg.get("opts") or {}).items() if v is not None})
        return plan.Style.make(d)

    def plan(self, cfg: dict) -> "Result":
        v = self.voices(cfg)
        K, st = v.n, self.style(cfg)
        look_on = bool((cfg.get("look") or {}).get("on")) and bool(self.looks)
        talk_on = bool((cfg.get("talk") or {}).get("on")) and self.talked is not None
        cams, res = [], Result(self, cfg, v, st)
        for c in self.cams:
            role = (cfg.get("cams") or {}).get(c["id"], "ignore") or "ignore"
            if role == "ignore":
                continue
            sees = tuple(range(K)) if role in ("wide", "all") else tuple(sorted({int(p[1:]) - 1 for p in re.split(r"[+/]", role) if re.fullmatch(r"S\d+", p)} & set(range(K))))
            if not sees:
                res.warnings.append(f"{c['id']}: выбран человек, которого нет среди микрофонов — камера не участвует")
                continue
            roam = role == "all" or "/" in role
            close = roam or (role != "wide" and (len(sees) < K or K == 1))
            tr = self.tl.vtrack(c["index"])
            cam = plan.Cam(c["index"], sees, close, [(a / self.tl.fps, b / self.tl.fps) for a, b in tr.coverage()], roam=roam and len(sees) > 1)
            if roam and self.spans.get(c["id"]):
                cam.focus = scenes.focus(self.spans[c["id"]], v.on.shape[1])
            if look_on and c["index"] in self.looks:
                cam.bad, why = picture.badness(self.looks[c["index"]], close, cfg.get("look") or {})
                cam.bad = _fit(cam.bad, v.on.shape[1])
                res.why[c["index"]] = why
            cams.append(cam)
        if not cams:
            raise ProjectError("Не выбрана ни одна камера. Отметьте, кто на какой камере.")
        res.cams = cams
        ev: List[plan.Event] = []
        if look_on and (cfg.get("look") or {}).get("smiles", True):
            for cam in cams:
                if cam.close and len(cam.sees) == 1 and cam.index in self.looks:
                    k = cam.sees[0]
                    for a, b, w in picture.smiles(self.looks[cam.index], v.on[k]):
                        ev.append(plan.Event(a - 0.2, min(b, a + 3.0), "react", k, 0.5 * w))
        if talk_on:
            e2, res.notes, res.best, res.punch = speech.events(self.talked, v, res.names, cfg.get("talk") or {})
            ev += e2
        res.segs, res.talk = plan.make_plan(v, cams, st, ev)
        if talk_on and (cfg.get("talk") or {}).get("punch", True):
            _punch_in(res.segs, res.punch, 1.12 if st.zoom <= 1.01 else st.zoom)
        res.finish()
        return res

    # ------------------------------------------------------------------ память настроек
    def _stamp(self, cams: Optional[Sequence[int]] = None) -> str:
        """Отпечаток материала: те же файлы на тех же дорожках."""
        row = [f"{t.id}:" + ",".join(f"{os.path.basename(c.path or c.name)}@{c.start}" for c in t.clips[:40])
               for t in self.tl.video if cams is None or t.index in cams]
        if cams is None:
            row += [f"{t.id}:" + ",".join(f"{os.path.basename(c.path or c.name)}@{c.start}" for c in t.clips[:40]) for t in self.tl.audio]
        return media.digest(*row)

    def _memory(self) -> str:
        return media.cache_path("session", self.key or self._stamp()) + ".json"

    def remember(self, cfg: dict) -> None:
        try:
            with open(self._memory(), "w", encoding="utf-8") as fh:
                json.dump({"stamp": sorted(c["id"] for c in self.cams) + sorted(m["id"] for m in self.mics), "cfg": cfg}, fh, ensure_ascii=False)
        except OSError:
            pass

    def recall(self) -> Optional[dict]:
        try:
            with open(self._memory(), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return None
        same = d.get("stamp") == sorted(c["id"] for c in self.cams) + sorted(m["id"] for m in self.mics)
        return d.get("cfg") if same else None

    def describe(self) -> dict:
        tl = self.tl
        return {"name": tl.name, "fps": round(tl.fps, 3), "duration": round(tl.duration, 2), "cams": self.cams, "mics": self.mics,
                "listen": self.first_mics(), "warnings": self.warnings, "ready": tl.name.endswith(READY) or READY + " " in tl.name,
                "saved": self.recall()}


# ---------------------------------------------------------------------------------- мелочи
def _fit(x: np.ndarray, n: int) -> np.ndarray:
    return x[:n] if len(x) >= n else np.concatenate([x, np.zeros(n - len(x), x.dtype)])


def _split_one(level: np.ndarray, n: int, sens: float, seen: Sequence[Tuple[float, float, int]] = ()) -> Voices:
    """Один микрофон на всех: речь целиком находим обычным способом, а чья она — по тембру."""
    v = voice.separate([level], sens)
    lab = voice.split_by_examples(level, seen, n) if seen else voice.split_by_timbre(level, n)
    lab = _fit(lab, v.on.shape[1])
    on = np.zeros((n, v.on.shape[1]), bool)
    for k in range(n):
        on[k] = voice.tidy(v.on[0] & (lab == k), int(0.26 * RATE), int(0.3 * RATE))
    p = np.stack([v.p[0] * on[k] for k in range(n)])
    res = Voices([], p, on, np.repeat(v.level, n, axis=0), v.quiet, v.valid, np.zeros((n, n)), v.notes)
    res.main, res.far = lab, np.zeros((n, n))                          # type: ignore[attr-defined]
    return res


def _one_each(found: Dict[str, dict], K: int) -> None:
    """Две камеры «показывают» одного, а второй остался без крупного плана — сомнительную камеру отдаём ему."""
    have: Dict[str, List[str]] = {}
    for v, d in found.items():
        if re.fullmatch(r"S\d+", d["role"]):
            have.setdefault(d["role"], []).append(v)
    for k in range(K):
        s = f"S{k + 1}"
        if s in have or not any("lips" in d and len(d["lips"]) > k for d in found.values()):
            continue
        spare = [(found[v]["sure"], v) for r, vs in have.items() if len(vs) > 1 for v in vs if found[v]["sure"] < 0.35]
        if spare:
            _, v = min(spare)
            have[found[v]["role"]].remove(v)
            found[v]["role"], found[v]["sure"] = s, 0.2
            have[s] = [v]


def _by_spans(d: dict, spans: List[scenes.Span], K: int) -> None:
    """Роль камеры — по тому, кого она на самом деле снимала. Одного — его камера; нескольких по очереди — ведущая."""
    got = scenes.people(spans)
    total = sum(got.values())
    main = {k for k, x in got.items() if x >= max(8.0, 0.04 * total)}
    if not main:
        return
    if len(main) == 1:
        d["role"], d["sure"] = f"S{min(main) + 1}", max(d["sure"], 0.8)
        return
    d["role"], d["sure"], d["spans"] = "all" if len(main) == K else "/".join(f"S{k + 1}" for k in sorted(main)), 0.9, spans


def _punch_in(segs: List[plan.Seg], where: Sequence[Tuple[float, float]], zoom: float) -> None:
    """Лёгкий наезд на сильной фразе: только если в этот момент в кадре тот, кто её говорит."""
    for a, b in where:
        for i, s in enumerate(segs):
            if s.kind in ("speech", "alt") and s.zoom <= 1.001 and s.t0 <= a - 0.8 and s.t1 >= a + 1.6:
                e = min(b, s.t1)
                parts = [plan.Seg(s.t0, a, s.cam, s.kind, s.who, 1.0), plan.Seg(a, e if s.t1 - e > 1.2 else s.t1, s.cam, "alt", s.who, zoom)]
                if s.t1 - e > 1.2:
                    parts.append(plan.Seg(e, s.t1, s.cam, s.kind, s.who, 1.0))
                segs[i:i + 1] = parts
                break


KINDS = {"speech": "говорит", "alt": "второй ракурс", "reaction": "реакция", "wide": "общий", "overlap": "говорят вместе", "pause": "пауза",
         "open": "начало", "close": "финал", "cover": "прикрыто"}


class Result:
    """План и всё, что о нём стоит знать."""

    def __init__(self, pr: Project, cfg: dict, v: Voices, st: plan.Style):
        self.pr, self.cfg, self.v, self.st = pr, cfg, v, st
        self.names = pr.names(cfg, v.n)
        self.cams: List[plan.Cam] = []
        self.segs: List[plan.Seg] = []
        self.talk: Optional[plan.Talk] = None
        self.why: Dict[int, np.ndarray] = {}
        self.notes: List[Tuple[float, float, str]] = []
        self.best: List[dict] = []
        self.punch: List[Tuple[float, float]] = []
        self.warnings: List[str] = []
        self.shots: List[Shot] = []
        self.remove: List[Tuple[int, int]] = []

    def finish(self) -> None:
        tl = self.pr.tl
        fps, N = tl.fps, tl.frames
        marks = [0] + [min(N, max(0, int(round(s.t0 * fps)))) for s in self.segs[1:]] + [N]
        cover = {c.index: [(int(round(a * fps)), int(round(b * fps))) for a, b in c.cover] for c in self.cams}
        order = [c.index for c in self.cams]
        shots: List[Shot] = []
        for s, a, b in zip(self.segs, marks[:-1], marks[1:]):
            if b <= a:
                continue
            for x, y, cam in _holes(a, b, s.cam, cover, order):
                shots.append(Shot(cam, x, y, s.kind, s.who, s.zoom))
        self.shots = timeline.merge_shots(shots)
        gap = float(self.cfg.get("cut_pauses") or 0)
        if gap > 0:
            self.remove = self._pauses(gap)
        blind = sum(b - a for s in self.shots if s.cam is None for a, b in self._inside(s.f0, s.f1)) / fps
        if blind > 0.5:
            self.warnings.append(f"{blind:.0f} с не снимала ни одна камера — там будет чёрный кадр")
        for k, name in enumerate(self.names):
            if self.v.on[k].sum() > 3 * RATE and not any(k in c.sees for c in self.cams):
                self.warnings.append(f"{name}: нет ни одной камеры")

    def _inside(self, a: int, b: int) -> List[Tuple[int, int]]:
        """Какая часть кадров [a, b) есть на таймлайне."""
        if self.pr.used is None:
            return [(a, b)]
        return [(max(a, x), min(b, y)) for x, y in self.pr.used if x < b and y > a]

    def _pauses(self, gap: float) -> List[Tuple[int, int]]:
        """Паузы длиннее gap секунд: по краям оставляем чуть воздуха."""
        fps, res = self.pr.tl.fps, []
        for a, b in runs(~self.v.on.any(axis=0)):
            if b - a >= gap * RATE:
                x, y = a / RATE + min(0.35, gap / 3), b / RATE - min(0.25, gap / 4)
                if y - x > 0.15:
                    res.append((int(math.ceil(x * fps)), int(y * fps)))
        return [(a, b) for a, b in res if b > a]

    def gone(self, f: float) -> float:
        return sum(min(f, b) - a for a, b in self.remove if a < f)

    # -------------------------------------------------------------- для панели
    def lanes(self) -> List[List[List[float]]]:
        """Когда кто говорит: по списку [начало, конец] на человека."""
        res = []
        for k in range(self.v.n):
            m = voice.tidy(self.v.on[k], int(0.5 * RATE), int(0.2 * RATE))
            res.append([[round(a / RATE, 2), round(b / RATE, 2)] for a, b in runs(m)])
        return res

    def stats(self) -> dict:
        fps = self.pr.tl.fps
        keep = self.pr.tl.frames - self.gone(self.pr.tl.frames)
        used = self._inside(0, self.pr.tl.frames)
        total = max(1, sum(b - a for a, b in used)) / fps
        shown = [(s, b - a) for s in self.shots for a, b in self._inside(s.f0, s.f1)]
        wides = {c.index for c in self.cams if not c.close}
        share: Dict[str, float] = {}
        for s, n in shown:
            if s.cam is not None:
                share[f"V{s.cam}"] = share.get(f"V{s.cam}", 0) + n / fps
        lens = [n / fps for _, n in shown]
        talk = [float(sum(self.v.on[k][int(a / fps * RATE):int(b / fps * RATE)].sum() for a, b in used) / RATE) for k in range(self.v.n)]
        cuts = max(0, len(shown) - max(1, len(used)))
        return {"cuts": cuts, "avg": round(float(np.mean(lens)), 1) if lens else 0,
                "per_min": round(cuts / (total / 60), 1), "duration": round(total, 1), "result": round(keep / fps if self.pr.used is None else total, 1),
                "removed": round(self.gone(self.pr.tl.frames) / fps, 1),
                "cams": {k: round(x / total, 3) for k, x in share.items()}, "wide": round(sum(x for k, x in share.items() if int(k[1:]) in wides) / total, 3),
                "reactions": sum(s.kind == "reaction" for s, _ in shown), "talk": [round(t / (sum(talk) or 1), 3) for t in talk], "names": self.names}

    def checks(self, limit: int = 40) -> List[dict]:
        """Места, которые стоит посмотреть глазами: сначала важные, потом по времени."""
        fps, res = self.pr.tl.fps, []
        vis = {c.index: set(c.sees) for c in self.cams}
        tk = self.talk
        for s in self.shots:
            a, b = int(s.f0 / fps * RATE), int(s.f1 / fps * RATE)
            if s.cam is None:
                res.append((0, s.f0 / fps, s.f1 / fps, "Нет картинки ни на одной камере"))
                continue
            if s.kind != "reaction" and b > a:
                h = tk.holder[a:b]
                f = next((c.focus for c in self.cams if c.index == s.cam), None)
                lost = (h >= 0) & (f[a:b] != h) if f is not None else np.array([x >= 0 and x not in vis[s.cam] for x in h])
                if lost.sum() > 2.5 * RATE:
                    i = int(np.flatnonzero(lost)[0])
                    res.append((1, (a + i) / RATE, s.f1 / fps, f"Говорит {self.names[int(h[i])]}, а в кадре его нет"))
            bad = next((c.bad for c in self.cams if c.index == s.cam), None)
            if bad is not None and b > a and (bad[a:b] > 0.5).sum() > 1.2 * RATE:
                i = a + int(np.flatnonzero(bad[a:b] > 0.5)[0])
                w = self.why[s.cam][i:b]
                w = w[w > 0]
                res.append((1, i / RATE, s.f1 / fps, f"V{s.cam}: похоже, {picture.WHY[int(np.bincount(w).argmax())] if len(w) else 'брак картинки'}"))
        for a, b, text in self.notes:
            res.append((0 if text.startswith("✂") else 2, a, b, text))
        res = sorted(r for r in res if self._inside(int(r[1] * fps), max(int(r[1] * fps) + 1, int(r[2] * fps))))
        res = sorted(res[:limit], key=lambda x: x[1])
        return [{"t0": round(a, 2), "t1": round(b, 2), "text": text, "level": lvl} for lvl, a, b, text in res]

    def view(self) -> dict:
        fps = self.pr.tl.fps
        return {"used": [[round(a / fps, 2), round(b / fps, 2)] for a, b in self.pr.used] if self.pr.used else None,
                "shots": [[round(s.f0 / fps, 3), round(s.f1 / fps, 3), s.cam or 0, s.kind, s.who, round(s.zoom, 3)] for s in self.shots],
                "lanes": self.lanes(), "stats": self.stats(), "checks": self.checks(), "warnings": self.warnings, "best": self.best,
                "style": self.st.dict(), "pauses": [[round(a / fps, 2), round(b / fps, 2)] for a, b in self.remove]}

    # -------------------------------------------------------------- запись
    def markers(self) -> List[Tuple[int, int, str]]:
        fps = self.pr.tl.fps
        res = [(int(a * fps), int(b * fps), t) for a, b, t in self.notes]
        res += [(int(c["t0"] * fps), int(c["t1"] * fps), "⚠ " + c["text"]) for c in self.checks() if c["level"] <= 1 and not c["text"].startswith("✂")]
        return sorted(res)

    def write(self, out: str, layout: str = "layers", suffix: str = READY, markers: bool = True) -> dict:
        info = timeline.write(self.pr.tl.xml_path, out, self.shots, [c.index for c in self.cams], layout=layout, suffix=suffix,
                              markers=self.markers() if markers else (), remove=self.remove, media_dirs=self.pr.media_dirs)
        info.update(path=out, stats=self.stats(), checks=[{**c, "t0": round(self._moved(c["t0"]), 2)} for c in self.checks()])
        return info

    def _moved(self, t: float) -> float:
        fps = self.pr.tl.fps
        return t - self.gone(t * fps) / fps

    def srt(self, out: str) -> int:
        if self.pr.talked is None:
            raise ProjectError("Сначала нужно распознать речь")
        fps = self.pr.tl.fps
        cut = [(a / fps, b / fps) for a, b in self.remove]

        def shift(t: float) -> Optional[float]:
            return None if any(a < t < b for a, b in cut) else self._moved(t)
        return speech.srt(self.pr.talked.words, self.names, out, shift)

    def layers(self) -> dict:
        """То же, что write(layout="layers"), но для разрезания прямо в Premiere: так сохраняются эффекты, титры и маски.
        На каждую камеру — куски в эфире, места склеек внутри её клипов и наезды; всё в тиках."""
        tl, tick = self.pr.tl, self.pr.tl.ticks_per_frame
        res = []
        for cam in self.cams:
            mine = [s for s in self.shots if s.cam == cam.index]
            edges = {x for s in mine for x in (s.f0, s.f1)}
            inside = sorted(x for x in edges if any(c.start < x < c.end for c in tl.vtrack(cam.index).clips if c.enabled))
            res.append({"track": cam.index - 1, "segs": [[str(s.f0 * tick), str(s.f1 * tick)] for s in mine], "cuts": [str(x * tick) for x in inside],
                        "zoom": [[str((s.f0 + s.f1) // 2 * tick), round(s.zoom, 3)] for s in mine if s.zoom > 1.001]})
        fps = tl.fps
        return {"tracks": res, "markers": [[round(a / fps, 3), round(b / fps, 3), t] for a, b, t in self.markers()], "checks": self.checks()}

    def angles(self, parts: Sequence[dict], frame: int, zero: int = 0) -> dict:
        """План для мультикам-клипа на таймлайне. parts — его куски [{start, end, in}] в тиках, frame — кадр секвенции в тиках.
        Ответ: куски (начало, конец, ракурс с нуля, наезд) и места новых склеек — тоже в тиках."""
        total = int(self.pr.tl.duration * TPS)
        tick = self.pr.tl.ticks_per_frame
        groups: List[dict] = []
        for p in sorted(parts, key=lambda p: int(p["start"])):
            a, b, i = int(p["start"]), int(p["end"]), int(p["in"])
            if zero and i >= zero and i + (b - a) > total + frame:
                i -= zero
            g = groups[-1] if groups else None
            if g and g["end"] == a and abs(g["in"] + g["end"] - g["start"] - i) <= frame // 2:
                g["end"] = b                                    # клип уже был порезан — считаем целым, старые склейки останутся
                g["old"].append(a)
            else:
                groups.append({"start": a, "end": b, "in": i, "old": []})
        pieces, cuts = [], []
        least = int(0.6 * TPS)
        for g in groups:
            row: List[list] = []
            for s in self.shots:
                x, y = max(s.f0 * tick, g["in"]), min(s.f1 * tick, g["in"] + g["end"] - g["start"])
                if y <= x or s.cam is None:
                    continue
                x, y = g["start"] + x - g["in"], g["start"] + y - g["in"]
                row.append([g["start"] + int(round((x - g["start"]) / frame)) * frame, g["start"] + int(round((y - g["start"]) / frame)) * frame, s.cam - 1, s.zoom])
            row = [r for r in row if r[1] > r[0]]
            if not row:
                continue
            row[0][0], row[-1][1] = g["start"], g["end"]
            for k in range(1, len(row)):
                row[k][0] = row[k - 1][1]
            if len(row) > 1 and row[0][1] - row[0][0] < least:     # обрезки по краям — приклеить к соседям
                row[1][0] = row[0][0]
                row.pop(0)
            if len(row) > 1 and row[-1][1] - row[-1][0] < least:
                row[-2][1] = row[-1][1]
                row.pop()
            joined = [row[0]]
            for r in row[1:]:
                if r[2] == joined[-1][2] and abs(r[3] - joined[-1][3]) < 1e-6:
                    joined[-1][1] = r[1]
                else:
                    joined.append(r)
            pieces += joined
            cuts += [r[0] for r in joined[1:] if r[0] not in g["old"]]

        def out(t: float) -> Optional[float]:                   # секунда исходника → секунда таймлайна
            x = int(t * TPS)
            g = next((g for g in groups if g["in"] <= x < g["in"] + g["end"] - g["start"]), None)
            return (g["start"] + x - g["in"]) / TPS if g else None
        fps = self.pr.tl.fps
        marks = [(out(a / fps), (b - a) / fps, t) for a, b, t in self.markers()]
        spots = [(out(c["t0"]), c) for c in self.checks()]
        return {"pieces": [[str(a), str(b), c, round(z, 3)] for a, b, c, z in pieces], "cuts": [str(c) for c in cuts],
                "markers": [[round(a, 3), round(a + d, 3), t] for a, d, t in marks if a is not None],
                "checks": [{**c, "t0": round(a, 2), "t1": round(a + c["t1"] - c["t0"], 2)} for a, c in spots if a is not None]}


def _holes(a: int, b: int, cam: int, cover: Dict[int, List[Tuple[int, int]]], order: Sequence[int]) -> List[Tuple[int, int, Optional[int]]]:
    """Кадры, где у выбранной камеры нет картинки, отдаём любой другой (округление до кадра, стыки файлов)."""
    res, t = [], a
    while t < b:
        hit = next(((x, y) for x, y in cover[cam] if x <= t < y), None)
        if hit:
            e = min(b, hit[1])
            res.append((t, e, cam))
        else:
            e = min([b] + [x for x, _ in cover[cam] if t < x < b])
            sub = next((c for c in order if any(x <= t < y for x, y in cover[c])), None)
            if sub is not None:
                e = min(e, next(y for x, y in cover[sub] if x <= t < y))
            else:
                e = min([e] + [x for c in order for x, _ in cover[c] if t < x < e])
            res.append((t, e, sub))
        t = e
    return res


def auto(pr: Project, progress: Progress = None, cancel=None, cfg: Optional[dict] = None) -> dict:
    """Всё, что можно понять без человека: микрофоны, люди, камеры. Возвращает cfg."""
    cfg = dict(cfg or {})
    ids = pr.first_mics()
    if not ids:
        raise ProjectError("В секвенции нет доступного звука. Нужны петлички, рекордер или хотя бы звук камер.")
    pr.listen(ids, progress, cancel)
    found = pr.sort_mics(ids)
    cfg["mics"] = {i: d["person"] if d["role"] == "voice" else 0 for i, d in found.items()}
    who = pr.who(cfg, progress, cancel)
    own, n = pr.people(cfg)
    if len(own) == 1 and not cfg.get("split"):                          # микрофон один, а людей в кадре больше
        seen = max([int(round(d.get("faces") or 0)) for d in who.values()] + [1])
        taught, near = pr.by_lips(cfg, progress, cancel)
        seen = max(seen, near)                                     # губ не видно — хотя бы столько голосов, сколько крупных камер
        if taught:
            cams = sorted({c for _, _, c in taught})
            cfg["split"], cfg["seen"], cfg["seen_cams"] = {own[0]: len(cams)}, [(a, b, cams.index(c)) for a, b, c in taught], cams
            who = pr.who(cfg, progress, cancel)
            n = pr.people(cfg)[1]
        elif seen > 1:
            cfg["split"] = {own[0]: min(4, seen)}
            who = pr.who(cfg, progress, cancel)
            n = seen
    cfg["cams"], cfg["cams_by"] = pr.guess_cams(who, n), "who4"
    if not cfg.get("names"):
        got = [person_name(next((m["name"] for m in pr.mics if m["id"] == i), "")) for i in own] if len(own) == n else []
        cfg["names"] = [x if x and got.count(x) == 1 else "" for x in got] + [""] * (n - len(got))
    cfg.setdefault("style", "normal")
    return {"cfg": cfg, "mics": found, "who": who, "people": n}
