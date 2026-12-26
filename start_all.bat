@echo off
REM Enter project dir and start NoneBot. Launchers pull up NapCat etc.
REM Double-click this file, or run start_all.bat in a terminal.
REM Frees this project's 127.0.0.1:8081 before start (same logic as bot.py / nb run).

cd /d "%~dp0"

set "QQBOT_FORCE_FREE_PORT=1"

echo [start_all] Freeing project listen port via bot_core.free_listen_port ...
"%~dp0.venv\Scripts\python.exe" -m src.bot_core.free_listen_port
if errorlevel 1 (
  echo [start_all] free_listen_port reported an error; continuing with nb run anyway.
)

echo Starting bot (press Ctrl+C to stop) ...
REM Only use this project's venv nb.exe. A second nb run is also safe: bot.py clears old instance.
"%~dp0.venv\Scripts\nb.exe" run
