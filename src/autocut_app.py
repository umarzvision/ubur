# -*- coding: utf-8 -*-
"""
uBur — локальная панель управления (открывается в браузере).
Запуск:  python autocut_app.py   (или run_autocut.bat)
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import autocut_core as ac  # noqa: E402

PORT = int(os.environ.get("AUTOCUT_PORT", "8765"))
WORK = os.path.join(HERE, "work")
OUTDIR = os.path.join(HERE, "output")
SETTINGS_FILE = os.path.join(HERE, "last_settings.json")
os.makedirs(WORK, exist_ok=True)
os.makedirs(OUTDIR, exist_ok=True)

STATE = {"project": None, "xml_path": None, "out_dir": OUTDIR, "busy": False, "log": [], "result": None,
         "error": None, "out_xml": None, "png": None}
LOCK = threading.Lock()


def log(msg: str) -> None:
    with LOCK:
        STATE["log"].append(time.strftime("%H:%M:%S ") + msg)
        STATE["log"] = STATE["log"][-200:]


def load_project(xml_path: str, out_dir: str, media_dirs=None) -> dict:
    p = ac.AutoCutProject(xml_path, media_dirs)
    STATE.update(project=p, xml_path=xml_path, out_dir=out_dir, result=None, error=None, out_xml=None, png=None)
    log(f"Загружено: {os.path.basename(xml_path)}")
    d = p.describe()
    try:
        saved = json.load(open(SETTINGS_FILE, encoding="utf-8"))
        d["saved_settings"] = saved.get("settings")
    except Exception:
        d["saved_settings"] = None
    d["ffmpeg_error"] = ac.check_ffmpeg()
    d["xml_path"] = xml_path
    return d


def run_job(mapping: dict, settings: dict) -> None:
    try:
        p: ac.AutoCutProject = STATE["project"]
        s = ac.Settings.from_dict(settings)
        base = os.path.splitext(os.path.basename(STATE["xml_path"]))[0]
        out_xml = os.path.join(STATE["out_dir"], f"{base}_Viro.xml")
        png = os.path.join(OUTDIR, f"{base}_Viro.png")
        t0 = time.time()
        rep = p.run(mapping, s, out_path=out_xml, progress=log, report_png=png)
        rep["seconds"] = round(time.time() - t0, 1)
        with LOCK:
            STATE.update(result=rep, out_xml=out_xml, png=png if os.path.exists(png) else None, error=None)
        log(f"Готово за {rep['seconds']} с → {out_xml}")
        try:
            json.dump({"settings": s.to_dict()}, open(SETTINGS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass
    except Exception as e:  # показываем в панели
        traceback.print_exc()
        with LOCK:
            STATE["error"] = str(e)
        log("ОШИБКА: " + str(e))
    finally:
        STATE["busy"] = False


def native_open_dialog() -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(title="XML секвенции из Premiere Pro",
                                          filetypes=[("Final Cut Pro XML", "*.xml"), ("Все файлы", "*.*")])
        root.destroy()
        return path or ""
    except Exception:
        return ""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # тихо
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _body(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "ui.html"), "rb") as fh:
                self._send(200, fh.read(), "text/html; charset=utf-8")
        elif u.path == "/api/presets":
            self._json({"presets": ac.PRESETS, "defaults": ac.Settings().to_dict(), "version": ac.VERSION})
        elif u.path == "/api/status":
            with LOCK:
                self._json({"busy": STATE["busy"], "log": STATE["log"][-30:], "result": STATE["result"],
                            "error": STATE["error"], "out_xml": STATE["out_xml"], "has_png": bool(STATE["png"])})
        elif u.path == "/api/keys":
            import smart_speech as ssp
            k = ssp.load_keys()
            self._json({name: bool(k.get(name)) for name in ("elevenlabs", "claude", "gemini")} |
                       {"ollama_url": k.get("ollama_url", "")})
        elif u.path == "/api/png" and STATE["png"]:
            with open(STATE["png"], "rb") as fh:
                self._send(200, fh.read(), "image/png")
        elif u.path == "/api/download" and STATE["out_xml"]:
            with open(STATE["out_xml"], "rb") as fh:
                name = urllib.parse.quote(os.path.basename(STATE["out_xml"]))
                self._send(200, fh.read(), "application/xml",
                           {"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/browse":
                path = native_open_dialog()
                self._json({"path": path, "supported": bool(path) or _has_tk()})
            elif u.path == "/api/load":
                data = json.loads(self._body() or b"{}")
                path = (data.get("path") or "").strip().strip('"')
                if not os.path.isfile(path):
                    return self._json({"error": f"Файл не найден: {path}"}, 400)
                media = [d for d in (data.get("media_dirs") or []) if d]
                self._json(load_project(path, os.path.dirname(os.path.abspath(path)), media))
            elif u.path == "/api/upload":
                name = urllib.parse.unquote(self.headers.get("X-Filename", "sequence.xml"))
                name = os.path.basename(name) or "sequence.xml"
                path = os.path.join(WORK, name)
                with open(path, "wb") as fh:
                    fh.write(self._body())
                self._json(load_project(path, OUTDIR))
            elif u.path == "/api/run":
                if STATE["project"] is None:
                    return self._json({"error": "Сначала загрузите XML"}, 400)
                if STATE["busy"]:
                    return self._json({"error": "Уже идёт обработка"}, 409)
                data = json.loads(self._body() or b"{}")
                STATE["busy"] = True
                STATE["error"] = None
                threading.Thread(target=run_job, args=(data.get("mapping", {}), data.get("settings", {})),
                                 daemon=True).start()
                self._json({"ok": True})
            elif u.path == "/api/keys":
                import smart_speech as ssp
                data = json.loads(self._body() or b"{}")
                ssp.save_keys({k: (v.strip() if isinstance(v, str) else v) for k, v in data.items()
                               if k in ("elevenlabs", "claude", "gemini", "ollama_url") and v})
                self._json({"ok": True})
            elif u.path == "/api/open_folder":
                folder = os.path.dirname(STATE["out_xml"]) if STATE["out_xml"] else OUTDIR
                if os.name == "nt":
                    os.startfile(folder)  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    os.system(f'open "{folder}"')
                self._json({"ok": True, "folder": folder})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            traceback.print_exc()
            self._json({"error": str(e)}, 500)


def _has_tk() -> bool:
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:
        return False


def main():
    err = ac.check_ffmpeg()
    if err:
        print("ВНИМАНИЕ:", err)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"uBur {ac.VERSION} — панель: {url}\nЗакройте это окно, чтобы остановить.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
