@echo off
rem  Souki 4 - opens the picture ledger in its own window (log: data\souki.log)
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYW=%~dp0runtime\venv\Scripts\pythonw.exe"
if not exist "%PYW%" (
  echo  The private Python runtime was not found: runtime\venv
  echo  Please ask Claude to put it back.
  pause
  exit /b 1
)
start "" "%PYW%" main.py serve --app
