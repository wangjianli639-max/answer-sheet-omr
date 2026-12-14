@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Generating answer sheet...
python make.py
if errorlevel 1 (
    echo.
    echo Failed - check the error above.
    pause
    exit /b
)
for %%f in (*.html) do start "" "%%f"
