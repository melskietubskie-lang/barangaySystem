@echo off
REM ===================================================================
REM  Barangay Evacuation Monitoring System - launcher
REM  1. creates/updates the database (never deletes anything)
REM  2. starts the web application on http://127.0.0.1:5001
REM  3. uses the Waitress production server and rotating logs
REM ===================================================================

cd /d "%~dp0"

set "PYTHON=.venv\Scripts\python.exe"

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [ERROR] The virtual environment is missing.
    echo         Create it with:  python -m venv .venv
    echo         and install the packages from requirements.txt
    echo.
    pause
    exit /b 1
)

call start_mysql.bat
if errorlevel 1 (
    echo.
    echo [ERROR] MySQL/MariaDB could not be started.
    echo         Open the XAMPP Control Panel and check the MySQL log.
    echo.
    pause
    exit /b 1
)

echo.
echo  Preparing the database ...
echo.
"%PYTHON%" setup_db.py
if errorlevel 1 (
    echo.
    echo [ERROR] The database could not be prepared.
    echo         Check the MySQL/MariaDB log and the .env database settings.
    echo.
    pause
    exit /b 1
)

echo.
echo  Checking the face models ...
echo.
"%PYTHON%" download_models.py
if errorlevel 1 (
    echo.
    echo [ERROR] The face models are missing.
    echo         Connect to the internet and run:
    echo           .venv\Scripts\python.exe download_models.py
    echo.
    pause
    exit /b 1
)

echo.
echo  Starting the application on http://127.0.0.1:5001
echo  Sign in with the credentials supplied by the barangay office.
echo  Press Ctrl+C in this window to stop the server.
echo  Logs are written to logs\app.log
echo.
"%PYTHON%" -u serve.py

pause
