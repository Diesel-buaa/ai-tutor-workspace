@echo off
cd /d "%~dp0"
chcp 65001 >nul
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\m3_playbook_cli.py" %*
pause
