@echo off
cd /d "%~dp0"
chcp 65001 >nul
"%~dp0.venv\Scripts\python.exe" "%~dp0src\web\desktop_launcher.py" --pin %*
pause
