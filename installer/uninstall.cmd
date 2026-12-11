@echo off
rem Removes the SubLink program and its icons. Sales and settings in %LOCALAPPDATA%\SubLink are KEPT
rem (delete that folder yourself if you really want them gone).
setlocal
set DST=%LOCALAPPDATA%\Programs\SubLink
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8765 " ^| findstr LISTENING') do taskkill /F /PID %%p >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -File "%DST%\shortcuts.ps1" -Remove
timeout /t 2 /nobreak >nul
rem The program folder is removed a moment after this window closes (a running script can't delete itself).
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep 3; Remove-Item -Recurse -Force -LiteralPath '%DST%'"
echo SubLink removed. Your sales history is still in %LOCALAPPDATA%\SubLink.
timeout /t 4 >nul
