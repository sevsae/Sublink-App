@echo off
rem Builds SubLink.exe (Python 3.12, PyInstaller) and the SubLink-Windows.zip to give to a client.
rem Needs the build environment in %LOCALAPPDATA%\SubLink-build (see requirements.txt).
setlocal
cd /d "%~dp0"
set B=%LOCALAPPDATA%\SubLink-build
set PY=%B%\venv\Scripts\python.exe
if not exist "%PY%" (echo Build environment missing: %PY% & exit /b 1)

"%PY%" -m PyInstaller --noconfirm --clean --noconsole --name SubLink ^
  --distpath "%B%\dist" --workpath "%B%\work" --specpath "%B%" ^
  --add-data "%CD%\sublink\ui.html;sublink" ^
  --add-data "%CD%\sublink\bg.jpg;sublink" ^
  --add-data "%CD%\sublink\bg-wide.jpg;sublink" ^
  --collect-all TikTokLive --collect-all TikTokLiveProto --collect-all betterproto2 ^
  --hidden-import win32print ^
  run_sublink.py
if errorlevel 1 (echo PyInstaller failed & exit /b 1)

rem Put the install/uninstall scripts next to the program and zip it up.
copy /y "installer\install.cmd" "%B%\dist\SubLink\" >nul
copy /y "installer\uninstall.cmd" "%B%\dist\SubLink\" >nul
copy /y "installer\shortcuts.ps1" "%B%\dist\SubLink\" >nul
copy /y "installer\README.txt" "%B%\dist\SubLink\" >nul
if not exist release mkdir release
powershell -NoProfile -Command "Compress-Archive -Path '%B%\dist\SubLink' -DestinationPath 'release\SubLink-Windows.zip' -Force"
echo Built: %CD%\release\SubLink-Windows.zip

rem The Chrome extension for the Paid tab, as a folder named SubLink-Chrome-Extension inside the zip.
if exist "%B%\ext" rmdir /s /q "%B%\ext"
robocopy "extension" "%B%\ext\SubLink-Chrome-Extension" /E /NFL /NDL /NJH /NJS /NP >nul
powershell -NoProfile -Command "Compress-Archive -Path '%B%\ext\SubLink-Chrome-Extension' -DestinationPath 'release\SubLink-Chrome-Extension.zip' -Force"
echo Built: %CD%\release\SubLink-Chrome-Extension.zip
