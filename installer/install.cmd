@echo off
rem Installs SubLink for this Windows user: no admin needed.
rem Copies the program to %LOCALAPPDATA%\Programs\SubLink, adds Start menu + desktop icons,
rem starts it with Windows, and opens it.
setlocal
set SRC=%~dp0
set DST=%LOCALAPPDATA%\Programs\SubLink
echo Installing SubLink...

rem Stop a running copy first so its files can be replaced.
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8765 " ^| findstr LISTENING') do taskkill /F /PID %%p >nul 2>&1
timeout /t 2 /nobreak >nul

robocopy "%SRC%." "%DST%" /E /NFL /NDL /NJH /NJS /NP /XF install.cmd >nul
if errorlevel 8 (echo Copy failed. & pause & exit /b 1)

powershell -NoProfile -ExecutionPolicy Bypass -File "%DST%\shortcuts.ps1" -Exe "%DST%\SubLink.exe"
if errorlevel 1 (echo Could not create the SubLink icons. & pause & exit /b 1)

echo.
echo SubLink is installed and starts by itself when you sign in to Windows.
echo If Windows asks about the firewall, allow SubLink on PRIVATE networks (needed for the phone).
echo.
start "" "%DST%\SubLink.exe"
timeout /t 5 >nul
