@echo off
REM One-click Windows launcher for the RAWCLIC Recovery Model Local Web App.
REM Double-click this file in File Explorer (no command line needed).

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo ============================================================
  echo   First-time setup: creating Python virtual environment...
  echo ============================================================
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)

.venv\Scripts\python.exe app.py
pause
