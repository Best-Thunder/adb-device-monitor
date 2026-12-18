@echo off
cd /d "%~dp0"
echo Starting ADB floating widget...
python launch_floating.py
if errorlevel 1 (
  echo.
  echo Failed to start. Check that a Python with tkinter is installed.
  pause
)
