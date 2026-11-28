@echo off
chcp 65001 >nul
cd /d "%~dp0"
for /f "delims=" %%i in ('py -3.12 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
if not defined PY set "PY=python"
"%PY%" autocut_app.py
pause
