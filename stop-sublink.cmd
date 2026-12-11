@echo off
rem Stops the background SubLink (and its auto-restart). It starts again at next sign-in.
cd /d "%~dp0"
if not exist data mkdir data
type nul > data\stop.flag
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8765 " ^| findstr LISTENING') do taskkill /F /PID %%p >nul 2>&1
echo SubLink stopped.
timeout /t 3 >nul
