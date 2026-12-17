# -*- coding: utf-8 -*-
"""Движок для панели Premiere: живёт, пока открыта панель, и помнит разобранную секвенцию.

Разговор — строками JSON. Запрос: {"id": 7, "cmd": "plan", …}. Ответы: {"id": 7, "p": 0.4, "m": "Слушаю…"} — ход работы,
{"id": 7, "ok": true, "r": {…}} или {"id": 7, "ok": false, "error": "…"} — итог. {"cmd": "cancel", "job": 7} — остановить.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
import traceback
from typing import Any, Callable, Dict, Optional

if __package__ in (None, ""):                                   # запустили файлом, а не модулем
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "ubur"

from . import ROOT, VERSION, faces, media, plan, project, prproj, speech, sync, timeline   # noqa: E402

KNOWN = (project.ProjectError, media.MediaError, timeline.TimelineError, speech.SpeechError, sync.SyncError, prproj.ProjectFileError, faces.NoFaces)


def work_dir() -> str:
    d = os.path.join(media.cache_dir(), "work")
    os.makedirs(d, exist_ok=True)
    return d


def log(text: str) -> None:
    p = os.path.join(media.cache_dir(), "ubur.log")
    try:
        if os.path.exists(p) and os.path.getsize(p) > 1_000_000:
            os.replace(p, p + ".old")
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.rstrip() + "\n")
    except OSError:
        pass


class Engine:
    def __init__(self) -> None:
        self.pr: Optional[project.Project] = None
        self.res: Optional[project.Result] = None
        self.cfg: dict = {}
        self.later: Optional[threading.Timer] = None

    def remember(self) -> None:
        """Запомнить настройки секвенции, когда человек перестал их двигать."""
        if self.later:
            self.later.cancel()
        self.later = threading.Timer(1.0, self.pr.remember, (json.loads(json.dumps(self.cfg)),))
        self.later.daemon = True
        self.later.start()

    def need(self) -> project.Project:
        if self.pr is None:
            raise project.ProjectError("Сначала откройте секвенцию")
        return self.pr

    # ------------------------------------------------------------------ служебное
    def hello(self, q, say, cancel) -> dict:
        threading.Thread(target=_tidy, daemon=True).start()
        k = speech.load_keys()
        return {"version": VERSION, "python": platform.python_version(), "system": f"{platform.system()} {platform.release()} {platform.machine()}",
                "ffmpeg": media.check_ffmpeg(), "work": work_dir(), "log": os.path.join(media.cache_dir(), "ubur.log"),
                "keys": {n: bool(k.get(n)) for n in speech.KEY_NAMES}, "models": speech.MODELS,
                "styles": {n: plan.Style.make(d).dict() for n, d in plan.STYLES.items()}}

    def check(self, q, say, cancel) -> dict:
        """Проверка системы: всё ли на месте и правильно ли считает."""
        from .selftest import run
        return run(say)

    def keys(self, q, say, cancel) -> dict:
        k = speech.save_keys(q["set"]) if q.get("set") else speech.load_keys()
        return {n: bool(k.get(n)) for n in speech.KEY_NAMES}

    # ------------------------------------------------------------------ секвенция
    def open(self, q, say, cancel) -> dict:
        self.pr, self.res = project.Project(q["xml"], q.get("key") or "", q.get("media_dirs") or ()), None
        self.pr.use(q.get("parts"), int(q.get("zero") or 0))
        return self.pr.describe()

    def thumbs(self, q, say, cancel) -> dict:
        return self.need().thumbs(int(q.get("width") or 320), cancel)

    def prepare(self, q, say, cancel) -> dict:
        """Разобраться во всём без человека — или вспомнить, как настроили в прошлый раз."""
        pr, saved = self.need(), q.get("cfg")
        if saved and pr.people(dict(saved))[1] < 2 and saved.get("cams_by") != "who4":
            saved = None                                        # прежние версии не умели услышать нескольких людей в одном микрофоне
        if saved and any(saved.get("mics", {}).values()):
            ids = [m for m in saved["mics"] if any(x["id"] == m and x["kind"] != "offline" for x in pr.mics) and saved["mics"][m]]
            pr.listen(ids, say, cancel)
            pr.sort_mics(ids)
            if pr.people(saved)[0] and any(v not in ("", "ignore", None) for v in (saved.get("cams") or {}).values()):
                w = pr.who(saved, say, cancel)                  # из кэша — мгновенно; настройки прежних версий не знали, кто когда в кадре
                if saved.get("cams_by") not in ("who3", "who4"):
                    saved["cams"], saved["cams_by"] = pr.guess_cams(w, pr.people(saved)[1]), "who3"
                self.cfg = saved
                return {"cfg": saved, "mics": {}, "who": w, "people": pr.people(saved)[1], "recalled": True}
        r = project.auto(pr, say, cancel, {k: v for k, v in (q.get("base") or {}).items()})
        self.cfg = r["cfg"]
        return r

    def listen(self, q, say, cancel) -> dict:
        pr = self.need()
        pr.listen(q["ids"], say, cancel)
        return pr.sort_mics(q["ids"])

    def who(self, q, say, cancel) -> dict:
        pr = self.need()
        w = pr.who(q["cfg"], say, cancel)
        return {"who": w, "cams": pr.guess_cams(w, pr.people(q["cfg"])[1])}

    def look(self, q, say, cancel) -> dict:
        why = self.need().look(q["cfg"], say, cancel)
        return {"faces": why}

    def talk(self, q, say, cancel) -> dict:
        return self.need().talk(q["cfg"], say, cancel)

    # ------------------------------------------------------------------ план и запись
    def plan(self, q, say, cancel) -> dict:
        pr = self.need()
        self.res = pr.plan(q["cfg"])
        self.cfg = q["cfg"]
        self.remember()
        return self.res.view()

    def _ready(self, q) -> project.Result:
        if q.get("cfg"):
            self.plan(q, None, None)
        if self.res is None:
            raise project.ProjectError("Плана ещё нет")
        return self.res

    def write(self, q, say, cancel) -> dict:
        res = self._ready(q)
        out = q.get("out") or os.path.join(work_dir(), f"result_{time.strftime('%Y%m%d_%H%M%S')}.xml")
        r = res.write(out, q.get("layout") or "layers", q.get("suffix") or project.READY, bool(q.get("markers", True)))
        self.pr.remember(res.cfg)
        return r

    def angles(self, q, say, cancel) -> dict:
        res = self._ready(q)
        r = res.angles(q["parts"], int(q["frame"]), int(q.get("zero") or 0))
        r["stats"] = res.stats()
        self.pr.remember(res.cfg)
        return r

    def layers(self, q, say, cancel) -> dict:
        res = self._ready(q)
        r = res.layers()
        r["stats"] = res.stats()
        self.pr.remember(res.cfg)
        return r

    def patch(self, q, say, cancel) -> dict:
        """Вписать ракурсы. Сам проект не меняем: он открыт в Premiere. Пишем новый файл рядом и делаем копию прежнего."""
        say("Сохраняю копию проекта", 0.1)
        dst = prproj.backup(q["project"], q.get("backup") or os.path.join(os.path.dirname(q["project"]), "uBur", "копии проекта"), 5)
        say("Вписываю ракурсы", 0.5)
        fresh = os.path.splitext(q["project"])[0] + " (uBur, временный).prproj"
        try:
            r = prproj.set_angles(q["project"], q["seq"], int(q["track"]), [(int(a), int(b), int(c)) for a, b, c in q["pieces"]], out=fresh)
        except prproj.ProjectFileError:
            log("устройство секвенции в файле проекта:\n" + prproj.anatomy(q["project"], q["seq"]))
            raise
        r["backup"], r["fresh"] = dst, fresh
        return r

    def srt(self, q, say, cancel) -> dict:
        return {"lines": self._ready(q).srt(q["out"]), "path": q["out"]}

    def forget(self, q, say, cancel) -> dict:
        if self.later:
            self.later.cancel()
        self.need().remember({})
        return {}

    # ------------------------------------------------------------------ синхронизация
    def sync(self, q, say, cancel) -> dict:
        items, notes = sync.synchronize(q["files"], say, cancel)
        out = os.path.join(work_dir(), f"sync_{time.strftime('%Y%m%d_%H%M%S')}.xml")
        r = sync.build_xml(items, out, q.get("name") or "Съёмка — синхрон")
        r.update(xml=out, notes=notes, items=[{"name": i.name, "at": round(i.at, 3), "sure": round(i.sure, 1), "drift": round(i.drift)} for i in items])
        return r


OLD = ("autocut_app.py", "ui.html", "viro_browser_panel.bat", "smart_video.py", "smart_speech.py", "smart_plan.py")     # файлы версии 3.x


def _tidy() -> None:
    media.clean_cache()
    for f in OLD:                                               # обновление само ничего не удаляет
        try:
            os.remove(os.path.join(ROOT, f))
        except OSError:
            pass
    try:                                                        # временные XML старше недели больше не нужны
        for f in os.listdir(work_dir()):
            p = os.path.join(work_dir(), f)
            if time.time() - os.path.getmtime(p) > 7 * 86400:
                os.remove(p)
    except OSError:
        pass


def serve(inp, out) -> None:
    eng, jobs, lock = Engine(), {}, threading.Lock()         # type: ignore[var-annotated]

    def send(d: Dict[str, Any]) -> None:
        line = (json.dumps(d, ensure_ascii=False, default=_plain) + "\n").encode("utf-8")
        with lock:
            try:
                out.write(line)
                out.flush()
            except (OSError, ValueError):
                os._exit(0)                                     # панель закрыли

    def run(q: dict) -> None:
        i, cmd, stop = q.get("id"), str(q.get("cmd")), jobs[q.get("id")]
        last, part_of = [0.0], ["", time.time()]

        def say(text: str, part: float = 0.0) -> None:
            if stop.is_set():
                raise media.Cancelled()
            now = time.time()
            if text != part_of[0]:                                # в журнал — сколько занял каждый шаг
                if part_of[0] and now - part_of[1] > 3:
                    log(f"   {part_of[0]}: {now - part_of[1]:.0f} с")
                part_of[:] = [text, now]
            if now - last[0] > 0.1 or part >= 1:
                last[0] = now
                send({"id": i, "p": round(float(part), 3), "m": text})
        t0 = time.time()
        try:
            f: Optional[Callable] = getattr(eng, cmd, None) if cmd in COMMANDS else None
            if f is None:
                raise project.ProjectError(f"Неизвестная команда: {cmd}")
            r = f(q, say, stop)
            if stop.is_set():
                raise media.Cancelled()
            send({"id": i, "ok": True, "r": r})
            if cmd != "plan":
                if part_of[0] and time.time() - part_of[1] > 3:
                    log(f"   {part_of[0]}: {time.time() - part_of[1]:.0f} с")
                log(f"{cmd}: {time.time() - t0:.1f} с")
        except media.Cancelled:
            send({"id": i, "ok": False, "cancelled": True, "error": "Остановлено"})
        except KNOWN as e:
            log(f"{cmd}: {e}")
            send({"id": i, "ok": False, "error": str(e)})
        except MemoryError:
            send({"id": i, "ok": False, "error": "Не хватило оперативной памяти. Закройте лишние программы и попробуйте ещё раз."})
        except Exception as e:
            log(f"{cmd}: {traceback.format_exc()}")
            send({"id": i, "ok": False, "error": f"Внутренняя ошибка: {type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]})
        finally:
            jobs.pop(i, None)

    for raw in iter(inp.readline, b""):
        raw = raw.strip()
        if not raw:
            continue
        try:
            q = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        if q.get("cmd") == "cancel":
            job = jobs.get(q.get("job"))
            if job:
                job.set()
        elif q.get("cmd") == "quit":
            break
        else:
            jobs[q.get("id")] = threading.Event()
            threading.Thread(target=run, args=(q,), daemon=True).start()
    for e in list(jobs.values()):
        e.set()


COMMANDS = ("hello", "check", "keys", "open", "thumbs", "prepare", "listen", "who", "look", "talk", "plan", "write", "angles", "layers", "patch", "srt", "forget", "sync")


def _plain(x):
    """numpy-числа — в обычные."""
    if hasattr(x, "item"):
        return x.item()
    if hasattr(x, "tolist"):
        return x.tolist()
    return str(x)


def main() -> None:
    out = os.fdopen(os.dup(1), "wb")                             # в stdout пишем только мы: чужие сообщения уходят в stderr
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    log(f"— uBur {VERSION}, Python {platform.python_version()}, {platform.platform()}")
    serve(sys.stdin.buffer, out)
    os._exit(0)


if __name__ == "__main__":
    main()
