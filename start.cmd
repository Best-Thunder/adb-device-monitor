@echo off
cd /d "%~dp0"
echo Starting ADB Device Monitor...
python server.py %*
if errorlevel 1 (
  echo.
  echo Failed to start. Check that Python is installed and on PATH.
  pause
)
