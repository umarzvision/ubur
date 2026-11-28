#!/bin/bash
# Viro — установка на Mac. Запуск: двойной щелчок или в Терминале:  bash install_viro_mac.command
cd "$(dirname "$0")" || exit 1
echo "=== Viro — установка (Mac) ==="
xattr -dr com.apple.quarantine . 2>/dev/null   # снять «скачано из интернета»
chmod +x ./*.command 2>/dev/null

# 1. Python: сначала 3.12
PY=""
for c in python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
         /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1; then PY="$(command -v "$c")"; break; fi
done
[ -z "$PY" ] && { echo "[!] Python не найден. Установите: brew install python@3.12"; read -r -p "Enter…"; exit 1; }
echo "Python: $PY ($("$PY" --version))"

# 2. Библиотеки (у Homebrew-Python бывает защита PEP 668 — обходим для своих пакетов)
pipi() { "$PY" -m pip install -q "$@" 2>/dev/null || "$PY" -m pip install -q --break-system-packages "$@"; }
pipi -r requirements.txt || { echo "[!] Не удалось поставить numpy/matplotlib"; }
echo "Умный режим: OpenCV + MediaPipe…"
pipi -r requirements_smart.txt || echo "[!] MediaPipe не установился — умный режим будет без анализа лиц"

# 3. ffmpeg
if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/ffmpeg ] && [ ! -x /usr/local/bin/ffmpeg ]; then
  if command -v brew >/dev/null 2>&1; then echo "Ставлю ffmpeg…"; brew install ffmpeg; else echo "[!] ffmpeg не найден: brew install ffmpeg"; fi
fi

# 4. Панель Premiere
CEP="$HOME/Library/Application Support/Adobe/CEP/extensions"
mkdir -p "$CEP"; rm -rf "$CEP/com.asiaplus.autocut" "$CEP/com.asiaplus.viro"
cp -R premiere_panel/com.asiaplus.viro "$CEP/com.asiaplus.viro"
"$PY" -c "import json,sys,os;json.dump({'toolDir':os.path.abspath(sys.argv[1]),'python':sys.argv[2]},open(sys.argv[3],'w',encoding='utf-8'),ensure_ascii=False)" "$(pwd)" "$PY" "$CEP/com.asiaplus.viro/config.json"
for v in 9 10 11 12 13 14; do defaults write com.adobe.CSXS.$v PlayerDebugMode 1; done

echo
echo "Готово. Перезапустите Premiere Pro: Window > Extensions > Viro"
echo "Для режима «Мультикам»: Настройки > Конфиденциальность и безопасность > Универсальный доступ — включите Adobe Premiere Pro."
read -r -p "Нажмите Enter, чтобы закрыть…"
