@echo off
rem Opens PC Storage Auditor. With words after it, runs a command instead: start.cmd scan --phase 2
rem The Python environment lives in a short path because Windows cannot load the window
rem toolkit from very long folder paths.
setlocal
rem Only run programs from their installed places, never a stray uv.exe in this folder.
set "NoDefaultCurrentDirectoryInExePath=1"
set "UV_PROJECT_ENVIRONMENT=%USERPROFILE%\.venvs\pc-storage-auditor"
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo This app needs uv, a free Python tool. Install it with:
  echo     winget install astral-sh.uv
  echo Then open start.cmd again.
  pause
  exit /b 1
)
rem Quick when nothing changed. Downloads the exact listed versions the first time only.
uv sync --quiet --frozen --no-dev --inexact
if errorlevel 1 (
  echo The app could not be prepared. See the message above.
  pause
  exit /b 1
)
if "%~1"=="" (
  start "" "%UV_PROJECT_ENVIRONMENT%\Scripts\pythonw.exe" -P -m storage_auditor
  exit /b 0
)
"%UV_PROJECT_ENVIRONMENT%\Scripts\python.exe" -P -m storage_auditor %*
exit /b %errorlevel%
