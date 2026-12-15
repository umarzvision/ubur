# -*- coding: utf-8 -*-
"""Сборка релиза uBur (бывший Viro).

    python3 release/build_release.py --repo umarzvision/ubur [--notes "что нового"]

Делает в папке dist/ (её содержимое — это и есть репозиторий обновлений на GitHub):
    latest.json                         ← его читает кнопка «Проверить обновления»
    uBur_Setup.exe                      ← установщик последней версии (постоянная ссылка)
    uBur.dmg                            ← установщик для Mac
    releases/uBur_Setup_<v>.exe
    releases/uBur_update_<v>.zip        ← архив для обновления изнутри панели
Версия берётся из version.json и прописывается в manifest.xml. Перед сборкой прогоняются проверки (tests/).
Нужны makensis и genisoimage: apt install nsis genisoimage; для значка — pip install pillow.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "premiere_panel", "com.asiaplus.viro")
SKIP_DIRS = {"__pycache__", ".viro_cache", ".pytest_cache", "models", "release", "output", ".git"}
SKIP_FILES = {"keys.json", "install_state.json", "update_local.json", "last_settings.json", "install_viro.bat", "check.txt", ".DS_Store"}


def sync_version(v: str) -> None:
    p = os.path.join(PANEL, "CSXS", "manifest.xml")
    s = open(p, encoding="utf-8").read()
    s = re.sub(r'ExtensionBundleVersion="[^"]*"', f'ExtensionBundleVersion="{v}"', s)
    s = re.sub(r'(<Extension Id="com\.asiaplus\.viro\.panel" Version=")[^"]*"', rf'\g<1>{v}"', s)
    open(p, "w", encoding="utf-8").write(s)


def stage(dst: str) -> None:
    if os.path.exists(dst):
        shutil.rmtree(dst)
    for base, dirs, files in os.walk(ROOT):
        rel = os.path.relpath(base, ROOT)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (rel == "." and d in ("dist", "build"))]
        # ffmpeg-бинарники не возим: установщик ставит свои
        if rel.startswith("ffmpeg"):
            continue
        for f in files:
            if f in SKIP_FILES or f.endswith(".pyc"):
                continue
            out = os.path.join(dst, rel, f)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copy2(os.path.join(base, f), out)


def make_zip(app_dir: str, zip_path: str) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for base, _, files in os.walk(app_dir):
            for f in files:
                full = os.path.join(base, f)
                rel = os.path.relpath(full, app_dir).replace(os.sep, "/")
                z.write(full, "app/" + rel)
                if rel.startswith("premiere_panel/com.asiaplus.viro/"):
                    z.write(full, "panel/" + rel[len("premiere_panel/"):])


MAC_README = """uBur — установка на Mac

1. Дважды щёлкните «uBur Installer».
2. Если macOS пишет, что не может проверить разработчика:
   Системные настройки → Конфиденциальность и безопасность →
   внизу «uBur Installer» → «Всё равно открыть». Это нужно один раз.
3. Нажмите «Установить» и дождитесь окна «uBur установлен» (3–10 минут).
4. Откройте Premiere Pro → Окно → Расширения → uBur.

Дальше uBur обновляется сам: о новой версии скажет панель.
Журнал установки: ~/Library/Logs/Viro-install.log
"""


def make_dmg(stage_dir: str, v: str, out: str) -> None:
    from PIL import Image
    root = os.path.join(os.path.dirname(stage_dir), "dmg")
    if os.path.exists(root):
        shutil.rmtree(root)
    app = os.path.join(root, "uBur Installer.app", "Contents")
    os.makedirs(os.path.join(app, "MacOS"))
    os.makedirs(os.path.join(app, "Resources"))
    shutil.copy2(os.path.join(ROOT, "installer", "mac", "install.sh"), os.path.join(app, "MacOS", "install"))
    shutil.copytree(stage_dir, os.path.join(app, "Resources", "Viro"))   # внутреннее имя папки (его ждёт install.sh)
    ico = Image.open(os.path.join(ROOT, "installer", "viro.ico"))
    ico.size = max(ico.ico.sizes())
    ico.load()
    ico.convert("RGBA").resize((512, 512), Image.LANCZOS).save(os.path.join(app, "Resources", "viro.icns"))
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>CFBundleName</key><string>uBur Installer</string>
 <key>CFBundleDisplayName</key><string>uBur Installer</string>
 <key>CFBundleIdentifier</key><string>com.asiaplus.viro.installer</string>
 <key>CFBundleVersion</key><string>{v}</string>
 <key>CFBundleShortVersionString</key><string>{v}</string>
 <key>CFBundleExecutable</key><string>install</string>
 <key>CFBundleIconFile</key><string>viro</string>
 <key>CFBundlePackageType</key><string>APPL</string>
 <key>LSMinimumSystemVersion</key><string>11.0</string>
 <key>NSAppleEventsUsageDescription</key><string>uBur показывает окна установки.</string>
</dict></plist>
"""
    open(os.path.join(app, "Info.plist"), "w", encoding="utf-8").write(plist)
    open(os.path.join(root, "Как установить.txt"), "w", encoding="utf-8").write(MAC_README)
    for base, dirs, files in os.walk(root):
        for d in dirs:
            os.chmod(os.path.join(base, d), 0o755)
        for f in files:
            fp = os.path.join(base, f)
            os.chmod(fp, 0o755 if (f in ("install",) or f.endswith((".command", ".sh"))) else 0o644)
    subprocess.run(["genisoimage", "-quiet", "-V", "uBur", "-R", "-J", "-joliet-long", "-input-charset", "utf-8",
                    "-o", out, root], check=True)


def sha256(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="umarzvision/ubur", help="владелец/репозиторий на GitHub")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--notes", default="")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(ROOT), "dist"))
    ap.add_argument("--no-exe", action="store_true")
    ap.add_argument("--no-tests", action="store_true")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    tests = os.path.join(os.path.dirname(ROOT), "tests")
    if not a.no_tests and os.path.isdir(tests):
        subprocess.run([sys.executable, "-m", "pytest", tests, "-q"], check=True)
        subprocess.run(["node", os.path.join(tests, "test_panel.js")], check=True)

    v = json.load(open(os.path.join(ROOT, "version.json"), encoding="utf-8"))["version"]
    raw = f"https://raw.githubusercontent.com/{a.repo}/{a.branch}"
    # куда смотрит кнопка «Проверить обновления»
    json.dump({"manifest": raw + "/latest.json"}, open(os.path.join(ROOT, "update.json"), "w", encoding="utf-8"))
    sync_version(v)

    build = os.path.join(os.path.expanduser("~"), ".viro_build", "stage")
    stage(build)
    rel_dir = os.path.join(a.out, "releases")
    os.makedirs(rel_dir, exist_ok=True)

    zp = os.path.join(rel_dir, f"uBur_update_{v}.zip")
    make_zip(build, zp)
    print("update:", zp, os.path.getsize(zp) // 1024, "KB")

    exe = os.path.join(rel_dir, f"uBur_Setup_{v}.exe")
    if not a.no_exe:
        subprocess.run(["makensis", "-V2", f"-DVERSION={v}", f"-DSTAGE={build}", f"-DOUTFILE={exe}",
                        os.path.join(ROOT, "installer", "viro.nsi")], check=True)
        shutil.copy2(exe, os.path.join(a.out, "uBur_Setup.exe"))
        print("setup:", exe, os.path.getsize(exe) // 1024, "KB")

    dmg = os.path.join(rel_dir, f"uBur_{v}.dmg")
    make_dmg(build, v, dmg)
    shutil.copy2(dmg, os.path.join(a.out, "uBur.dmg"))
    print("dmg:", dmg, os.path.getsize(dmg) // 1024, "KB")

    latest = {
        "version": v,
        "url": f"{raw}/releases/uBur_update_{v}.zip",
        "sha256": sha256(zp),
        "setup": f"https://github.com/{a.repo}/raw/{a.branch}/uBur_Setup.exe",
        "dmg": f"https://github.com/{a.repo}/raw/{a.branch}/uBur.dmg",
        "notes": a.notes,
    }
    json.dump(latest, open(os.path.join(a.out, "latest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("latest.json:", latest["version"], latest["sha256"][:12])


if __name__ == "__main__":
    main()
