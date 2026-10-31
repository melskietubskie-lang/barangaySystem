@echo off
REM Remove the Startup-folder shortcut created by install_autostart.bat.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$path = Join-Path ([Environment]::GetFolderPath('Startup')) 'BarangayEvacuation.lnk';" ^
  "if (Test-Path $path) { Remove-Item $path -Force; Write-Output 'Removed:' $path } else { Write-Output 'No auto-start shortcut was found.' }"

pause
