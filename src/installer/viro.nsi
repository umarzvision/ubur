; uBur (бывший Viro) — установщик для Windows (NSIS 3, Unicode). Собирается скриптом release/build_release.py
; makensis -DVERSION=3.1.0 -DSTAGE=<папка с файлами программы> -DOUTFILE=<exe> viro.nsi
Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma

!include "MUI2.nsh"
!include "LogicLib.nsh"

!ifndef VERSION
  !define VERSION "0.0.0"
!endif
!define APPNAME "uBur"
!define PUBLISHER "uMarz · Азия-Плюс"
; ключи реестра и папка установки прежние (Viro): установщик обновляет уже стоящую программу
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Viro"

Name "${APPNAME} ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\Viro"
InstallDirRegKey HKCU "Software\Viro" "InstallDir"
RequestExecutionLevel user
BrandingText "uBur ${VERSION} · uMarz"
ShowInstDetails show
ShowUninstDetails show

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1049 "ProductName" "uBur"
VIAddVersionKey /LANG=1049 "FileDescription" "uBur — автомонтаж подкастов и рилс для Premiere Pro"
VIAddVersionKey /LANG=1049 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1049 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1049 "CompanyName" "${PUBLISHER}"
VIAddVersionKey /LANG=1049 "LegalCopyright" "uMarz · Азия-Плюс"

!define MUI_ICON "viro.ico"
!define MUI_UNICON "viro.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Установка uBur ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "uBur монтирует подкасты и интервью прямо в Premiere Pro: слушает микрофоны, сам находит, кто на какой камере, и переключает ракурсы.$\r$\n$\r$\nУстановщик поставит всё нужное: Python 3.12 и библиотеки, ffmpeg и панель Premiere. Понадобится интернет, займёт 3–10 минут.$\r$\n$\r$\nЕсли uBur уже стоит, установка обновит его. Ключи API и настройки сохранятся.$\r$\n$\r$\nЗакройте Premiere Pro перед установкой."
!define MUI_FINISHPAGE_TITLE "uBur установлен"
!define MUI_FINISHPAGE_TEXT "Откройте Premiere Pro → Окно → Расширения → uBur.$\r$\n$\r$\nДальше uBur обновляется сам: о новой версии скажет панель."

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"

!define PS 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\installer\setup.ps1" -AppDir "$INSTDIR" -Step'

Function CheckPremiere
  check:
    nsExec::Exec '${PS} premiere'
    Pop $0
    ${If} $0 == 2
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Premiere Pro сейчас открыт. Закройте его и нажмите «Повтор»." IDRETRY check
      Abort
    ${EndIf}
FunctionEnd

Section "uBur" SecMain
  SetOutPath "$INSTDIR"
  ; старые файлы программы удаляем, но сохраняем ключи, модели и кэш
  RMDir /r "$INSTDIR\premiere_panel"
  RMDir /r "$INSTDIR\installer"
  RMDir /r "$INSTDIR\ubur"
  Delete "$INSTDIR\ui.html"
  Delete "$INSTDIR\viro_browser_panel.bat"
  Delete "$INSTDIR\*.py"
  File /r "${STAGE}\*.*"

  Call CheckPremiere

  DetailPrint "Шаг 1 из 5: Python 3.12…"
  nsExec::ExecToLog '${PS} python'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_ICONSTOP "Не удалось установить Python 3.12. Проверьте интернет и запустите установщик ещё раз.$\r$\nИли поставьте Python 3.12 вручную с python.org."
    Abort
  ${EndIf}

  DetailPrint "Шаг 2 из 5: библиотеки Python (numpy, MediaPipe)…"
  nsExec::ExecToLog '${PS} deps'
  Pop $0
  ${If} $0 == 3
    DetailPrint "⚠ MediaPipe не установился — uBur будет работать без распознавания лиц."
  ${ElseIf} $0 != 0
    MessageBox MB_ICONSTOP "Не удалось установить библиотеки Python. Проверьте интернет и запустите установщик ещё раз."
    Abort
  ${EndIf}

  DetailPrint "Шаг 3 из 5: ffmpeg…"
  nsExec::ExecToLog '${PS} ffmpeg'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_ICONEXCLAMATION "ffmpeg не скачался. uBur установлен, но без ffmpeg работать не будет.$\r$\nЗапустите установщик ещё раз позже."
  ${EndIf}

  DetailPrint "Шаг 4 из 5: панель Premiere Pro…"
  nsExec::ExecToLog '${PS} panel'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_ICONSTOP "Не удалось установить панель в Premiere Pro."
    Abort
  ${EndIf}

  DetailPrint "Шаг 5 из 5: проверка…"
  nsExec::ExecToLog '${PS} check'
  Pop $0
  ${If} $0 != 0
    DetailPrint "⚠ Проверка нашла неполадку — подробности в файле $INSTDIR\check.txt"
  ${EndIf}

  ; ярлыки и запись в «Программы и компоненты»
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  RMDir /r "$SMPROGRAMS\Viro"   ; ярлыки под старым именем
  CreateDirectory "$SMPROGRAMS\uBur"
  CreateShortcut "$SMPROGRAMS\uBur\Папка uBur.lnk" "$INSTDIR"
  CreateShortcut "$SMPROGRAMS\uBur\Удалить uBur.lnk" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Viro" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayName" "uBur — автомонтаж для Premiere Pro"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTKEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayIcon" "$INSTDIR\installer\viro.ico"
  WriteRegStr HKCU "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoRepair" 1
  DetailPrint "Готово."
SectionEnd

Section "Uninstall"
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\installer\setup.ps1" -AppDir "$INSTDIR" -Step uninstall'
  Pop $0
  Delete "$TEMP\viro_keys_backup.json"
  MessageBox MB_YESNO|MB_ICONQUESTION "Удалить и ключи API (keys.json) и скачанные модели?" IDYES delall
    ; сохраняем keys.json, остальное удаляем
    CopyFiles /SILENT "$INSTDIR\keys.json" "$TEMP\viro_keys_backup.json"
  delall:
  RMDir /r "$INSTDIR"
  IfFileExists "$TEMP\viro_keys_backup.json" 0 +3
    CreateDirectory "$INSTDIR"
    Rename "$TEMP\viro_keys_backup.json" "$INSTDIR\keys.json"
  RMDir /r "$SMPROGRAMS\uBur"
  RMDir /r "$SMPROGRAMS\Viro"
  DeleteRegKey HKCU "${UNINSTKEY}"
  DeleteRegKey HKCU "Software\Viro"
SectionEnd
