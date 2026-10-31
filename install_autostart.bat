@echo off
REM Put a hidden-launcher shortcut in the current user's Startup folder.
REM No administrator rights are required.

set "LAUNCHER=%~dp0start_hidden.vbs"
set "WORKDIR=%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$path = Join-Path ([Environment]::GetFolderPath('Startup')) 'BarangayEvacuation.lnk';" ^
  "$lnk = $ws.CreateShortcut($path);" ^
  "$lnk.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe';" ^
  "$lnk.Arguments = [char]34 + '%LAUNCHER%' + [char]34;" ^
  "$lnk.WorkingDirectory = '%WORKDIR%';" ^
  "$lnk.WindowStyle = 7;" ^
  "$lnk.Description = 'Barangay Evacuation Monitoring System';" ^
  "$lnk.Save()"

if errorlevel 1 (
    echo.
    echo [ERROR] Could not create the Startup shortcut.
    pause
    exit /b 1
)

echo.
echo Auto-start shortcut created in the current user's Startup folder.
echo The server will start automatically the next time you sign in.
pause
