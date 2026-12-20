@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0tsinghua_auth.py" --uninstall-startup
echo.
pause
