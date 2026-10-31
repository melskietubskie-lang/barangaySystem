@echo off
REM Create a database + uploads backup under backups\
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] The virtual environment is missing.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" backup.py
if errorlevel 1 (
    echo.
    echo [ERROR] The backup did not complete.
    pause
    exit /b 1
)

echo.
echo Backup finished. Keep a copy on another drive as well.
pause
