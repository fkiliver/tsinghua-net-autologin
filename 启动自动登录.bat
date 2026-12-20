@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0tsinghua_auth.py" --start-gui
if errorlevel 1 pause
