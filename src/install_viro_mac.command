#!/bin/bash
# uBur — установка на Mac. Запуск: двойной щелчок или в Терминале:  bash install_viro_mac.command
cd "$(dirname "$0")" || exit 1
echo "=== uBur — установка (Mac) ==="
xattr -dr com.apple.quarantine . 2>/dev/null   # снять «скачано из интернета»
chmod +x ./*.command 2>/dev/null

pause() { [ -n "$VIRO_NONINTERACTIVE" ] || read -r -p "$1"; }

# 1. Python: сначала 3.12 (MediaPipe не работает на 3.14)
okpy() { "$1" -c 'import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,13) else 1)' >/dev/null 2>&1; }
PY=""
for c in "$VIRO_PY" python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
         /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 python3.13 python3.11 python3; do
  [ -z "$c" ] && continue
  if command -v "$c" >/dev/null 2>&1 && okpy "$(command -v "$c")"; then PY="$(command -v "$c")"; break; fi
done
[ -z "$PY" ] && { echo "[!] Python 3.12 не найден. Установите: brew install python@3.12 или с python.org"; pause "Enter…"; exit 1; }
echo "Python: $PY ($("$PY" --version))"

# 2. Библиотеки (у Homebrew-Python бывает защита PEP 668 — обходим для своих пакетов)
pipi() { "$PY" -m pip install -q "$@" 2>/dev/null || "$PY" -m pip install -q --break-system-packages "$@"; }
pipi -r requirements.txt || { echo "[!] Не удалось поставить numpy"; pause "Enter…"; exit 1; }
echo "MediaPipe (распознавание лиц)…"
pipi -r requirements_smart.txt || echo "[!] MediaPipe не установился — uBur будет работать без распознавания лиц"

# 3. ffmpeg: свой, из Homebrew или готовая сборка рядом с программой
if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x "$HOME/.homebrew/bin/ffmpeg" ] && [ ! -x /opt/homebrew/bin/ffmpeg ] && [ ! -x /usr/local/bin/ffmpeg ] && [ ! -x ffmpeg/bin/ffmpeg ]; then
  echo "Ставлю ffmpeg…"
  if command -v brew >/dev/null 2>&1; then brew install ffmpeg; fi
  if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/ffmpeg ] && [ ! -x /usr/local/bin/ffmpeg ]; then
    pipi static-ffmpeg && mkdir -p ffmpeg/bin && "$PY" - <<'PYEND' || echo "[!] ffmpeg не скачался: поставьте Homebrew (brew.sh) и выполните brew install ffmpeg"
import os, shutil
from static_ffmpeg import run
for src, name in zip(run.get_or_fetch_platform_executables_else_raise(), ("ffmpeg", "ffprobe")):
    shutil.copy2(src, os.path.join("ffmpeg", "bin", name))
    os.chmod(os.path.join("ffmpeg", "bin", name), 0o755)
PYEND
  fi
fi

# 4. Панель Premiere
CEP="$HOME/Library/Application Support/Adobe/CEP/extensions"
mkdir -p "$CEP"; rm -rf "$CEP/com.asiaplus.autocut" "$CEP/com.asiaplus.viro"
cp -R premiere_panel/com.asiaplus.viro "$CEP/com.asiaplus.viro"
"$PY" -c "import json,sys,os;json.dump({'toolDir':os.path.abspath(sys.argv[1]),'python':sys.argv[2]},open(sys.argv[3],'w',encoding='utf-8'),ensure_ascii=False)" "$(pwd)" "$PY" "$CEP/com.asiaplus.viro/config.json"
for v in 9 10 11 12 13 14; do defaults write com.adobe.CSXS.$v PlayerDebugMode 1; done

# 5. Проверка: библиотеки, ffmpeg, лица, движок на искусственном разговоре
echo "Проверяю…"
PYTHONUTF8=1 "$PY" -m ubur --check 2>/dev/null || echo "[!] Проверка нашла неполадку — смотрите строки с ✗ выше"

echo
echo "Готово. Перезапустите Premiere Pro: Window > Extensions > uBur"
pause "Нажмите Enter, чтобы закрыть…"
exit 0
