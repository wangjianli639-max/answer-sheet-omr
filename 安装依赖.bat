@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Installing Python packages (run once)...
pip install -r requirements.txt
echo.
pause
