@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0tsinghua_auth.py" --status
echo.
if exist "%~dp0logs\autologin.log" (
    powershell -NoProfile -Command "Write-Host 'Recent log entries:'; Get-Content -Encoding UTF8 -Tail 10 '%~dp0logs\autologin.log'"
)
echo.
pause
