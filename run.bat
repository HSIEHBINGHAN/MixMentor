@echo off
cd /d "%~dp0"
echo Starting MixMentor...
python main.py
if errorlevel 1 (
    echo.
    echo ===============================
    echo An error occurred. Please screenshot this window and send it to me.
    echo ===============================
    pause
)
