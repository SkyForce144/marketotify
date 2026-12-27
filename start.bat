@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Создаю виртуальное окружение...
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
set "PYTHONPATH=%CD%\src"
.venv\Scripts\python.exe -m marketotify --env .env
pause
