@echo off
REM Start the XAMPP MariaDB/MySQL server if it is not already accepting connections.
REM Used by run.bat and start_background.bat so the app can recover after
REM a Windows sign-in without opening the XAMPP Control Panel manually.

setlocal

if not defined MYSQL_HOME set "MYSQL_HOME=C:\xampp\mysql"
set "MYSQLD=%MYSQL_HOME%\bin\mysqld.exe"
set "MYSQLADMIN=%MYSQL_HOME%\bin\mysqladmin.exe"
set "MYSQL_INI=%MYSQL_HOME%\bin\my.ini"

"%MYSQLADMIN%" --protocol=TCP -h 127.0.0.1 -P 3306 -u root --connect-timeout=2 ping >nul 2>&1
if not errorlevel 1 exit /b 0

if not exist "%MYSQLD%" (
    echo [ERROR] MySQL server not found at "%MYSQLD%".
    echo         Install XAMPP or set MYSQL_HOME to the MySQL folder.
    exit /b 1
)

echo [startup] Starting MySQL from "%MYSQL_HOME%" ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Start-Process -FilePath '%MYSQLD%' -ArgumentList '--defaults-file=%MYSQL_INI%','--standalone' -WindowStyle Hidden"

for /l %%i in (1,1,60) do (
    "%MYSQLADMIN%" --protocol=TCP -h 127.0.0.1 -P 3306 -u root --connect-timeout=2 ping >nul 2>&1
    if not errorlevel 1 (
        echo [startup] MySQL is ready.
        exit /b 0
    )
    ping -n 2 127.0.0.1 >nul
)

echo [ERROR] MySQL did not start within 60 seconds.
echo         Open the XAMPP Control Panel and check the MySQL log.
exit /b 1
