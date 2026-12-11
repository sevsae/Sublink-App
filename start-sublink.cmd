@echo off
rem Runs SubLink with phone access and restarts it if it ever crashes.
rem Normally started hidden by "Start SubLink.vbs" (and by Windows at sign-in).
cd /d "%~dp0"
if not exist data mkdir data
del data\stop.flag 2>nul
set SUBLINK_LAN=1
:loop
pythonw -m sublink.app --background
rem 3 = another copy is already running; stop.flag = stopped on purpose by stop-sublink.cmd
if %errorlevel%==3 exit /b
if exist data\stop.flag exit /b
timeout /t 5 /nobreak >nul
goto loop
