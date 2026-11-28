#!/bin/bash
# Viro Installer.app — запускается двойным щелчком из Viro.dmg
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
SRC="$RES/Viro"
DEST="$HOME/Library/Application Support/Viro"
LOG="$HOME/Library/Logs/Viro-install.log"
VER="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$SRC/version.json")"
mkdir -p "$HOME/Library/Logs"; : > "$LOG"

say()    { osascript -e "display notification \"$1\" with title \"Viro\"" >/dev/null 2>&1; echo "== $1" >> "$LOG"; }
dialog() { osascript -e "display dialog \"$1\" with title \"Viro $VER\" buttons {$2} default button 1 with icon note" 2>/dev/null | sed -n 's/.*button returned:\(.*\)/\1/p'; }

[ "$(dialog "Установить Viro $VER для Premiere Pro?\n\nУстановщик поставит библиотеки Python и панель Premiere. Нужен интернет, 3–10 минут.\n\nЗакройте Premiere Pro перед установкой." '"Установить", "Отмена"')" = "Установить" ] || exit 0

while pgrep -xq "Adobe Premiere Pro" || pgrep -f -q "Adobe Premiere Pro.app/Contents/MacOS"; do
  [ "$(dialog "Premiere Pro сейчас открыт. Закройте его и нажмите «Повтор»." '"Повтор", "Отмена"')" = "Повтор" ] || exit 0
done

# 1. Файлы программы (ключи, модели и кэш сохраняются)
say "Копирую файлы…"
CEPCFG="$HOME/Library/Application Support/Adobe/CEP/extensions/com.asiaplus.viro/config.json"
OLD=""
[ -f "$CEPCFG" ] && OLD="$(sed -n 's/.*"toolDir": *"\([^"]*\)".*/\1/p' "$CEPCFG")"
mkdir -p "$DEST"
ditto "$SRC" "$DEST" >> "$LOG" 2>&1
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null
if [ -n "$OLD" ] && [ "$OLD" != "$DEST" ] && [ -f "$OLD/keys.json" ] && [ ! -f "$DEST/keys.json" ]; then
  cp "$OLD/keys.json" "$DEST/keys.json" && echo "keys.json перенесён из $OLD" >> "$LOG"
fi

# 2. Python 3.12, если подходящего нет
okpy() { "$1" -c 'import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,13) else 1)' >/dev/null 2>&1; }
PY=""
for c in python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 python3.13 python3.11; do
  command -v "$c" >/dev/null 2>&1 && okpy "$(command -v "$c")" && { PY="$(command -v "$c")"; break; }
done
if [ -z "$PY" ]; then
  say "Скачиваю Python 3.12…"
  PKG="/tmp/viro-python-3.12.10.pkg"
  curl -fsSL -o "$PKG" "https://www.python.org/ftp/python/3.12.10/python-3.12.10-macos11.pkg" >> "$LOG" 2>&1
  if [ -s "$PKG" ]; then
    say "Устанавливаю Python 3.12 (macOS попросит пароль)…"
    osascript -e "do shell script \"installer -pkg '$PKG' -target /\" with administrator privileges" >> "$LOG" 2>&1
    rm -f "$PKG"
  fi
  PY="/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12"
  okpy "$PY" || PY=""
  if [ -z "$PY" ]; then
    dialog "Не удалось установить Python 3.12.\n\nПоставьте его вручную с python.org и запустите установщик ещё раз." '"OK"' >/dev/null
    exit 1
  fi
fi

# 3. Библиотеки, ffmpeg, панель — общим скриптом
say "Ставлю библиотеки и панель Premiere (несколько минут)…"
VIRO_NONINTERACTIVE=1 VIRO_PY="$PY" bash "$DEST/install_viro_mac.command" >> "$LOG" 2>&1
RC=$?

if [ $RC -eq 0 ]; then
  WARN=""
  grep -q "\[!\]" "$LOG" && WARN="\n\nЕсть предупреждения — нажмите «Журнал», чтобы посмотреть."
  A="$(dialog "Viro $VER установлен.\n\nОткройте Premiere Pro → Окно → Расширения → Viro.\n\nДля режима «Мультикам» разрешите Premiere управление: Настройки → Конфиденциальность и безопасность → Универсальный доступ.\n\nДальше Viro обновляется сам — кнопкой внизу панели.$WARN" '"Готово", "Журнал"')"
else
  A="$(dialog "Установка не завершилась. Подробности — в журнале." '"Журнал", "Закрыть"')"
fi
[ "$A" = "Журнал" ] && open -a Console "$LOG" 2>/dev/null || true
exit 0
