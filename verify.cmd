@echo off
rem Runs the safety tests. Cleanup stays off until they all pass for this version of the app.
rem The tests only touch files they create, and take them back out of the Recycle Bin.
setlocal
set "NoDefaultCurrentDirectoryInExePath=1"
set "UV_PROJECT_ENVIRONMENT=%USERPROFILE%\.venvs\pc-storage-auditor"
cd /d "%~dp0"
uv run --frozen pytest -q --record-safety
if errorlevel 1 (echo Some tests failed, so cleanup stays off.) else (echo All tests passed. Cleanup is allowed for this version.)
pause
