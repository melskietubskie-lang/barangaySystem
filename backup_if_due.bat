@echo off
REM Create a backup only when the newest one is older than BACKUP_MAX_AGE_HOURS.
REM Used by the server's automatic backup check and by manual maintenance.
cd /d "%~dp0"

if not exist "logs" mkdir "logs"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] The virtual environment is missing. >> "logs\backup.log"
    exit /b 1
)

".venv\Scripts\python.exe" backup.py --if-due >> "logs\backup.log" 2>&1
