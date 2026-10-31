@echo off
REM Start MySQL and the server. Used by start_hidden.vbs through the logon shortcut.
cd /d "%~dp0"

if not exist "logs" mkdir "logs"

if not exist ".venv\Scripts\pythonw.exe" (
    echo [ERROR] The virtual environment is missing. >> "logs\startup.log"
    exit /b 1
)

call start_mysql.bat >> "logs\startup.log" 2>&1
if errorlevel 1 (
    echo [ERROR] MySQL could not be started. >> "logs\startup.log"
    exit /b 1
)

".venv\Scripts\python.exe" setup_db.py >> "logs\startup.log" 2>&1
if errorlevel 1 (
    echo [ERROR] Database setup failed. >> "logs\startup.log"
    exit /b 1
)

".venv\Scripts\pythonw.exe" -u serve.py >> "logs\startup.log" 2>&1
