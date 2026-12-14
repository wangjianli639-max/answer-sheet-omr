@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Recognizing photos...
python recognize.py
echo.
pause
