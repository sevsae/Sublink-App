@echo off
rem Builds the SubLink tablet app (Android, plain Java, no Gradle) -> release\SubLink-Tablet.apk
rem Needs Java 17 and the Android SDK (build-tools 34.0.0, platform android-34) in %LOCALAPPDATA%\SubLink-build.
rem Signing key: %USERPROFILE%\SubLink-keys, made on the first build. BACK UP THAT FOLDER and never
rem put it on GitHub: a new version only installs over the old one if it is signed with the same key.
rem For a new version, raise android:versionCode in android\AndroidManifest.xml.
setlocal
cd /d "%~dp0"
set B=%LOCALAPPDATA%\SubLink-build
set JAVA_HOME=%B%\jdk
set PATH=%JAVA_HOME%\bin;%PATH%
set BT=%B%\android-sdk\build-tools\34.0.0
set JAR=%B%\android-sdk\platforms\android-34\android.jar
set KEYS=%USERPROFILE%\SubLink-keys
set OUT=%B%\android-out
if not exist "%JAR%" (echo Android SDK missing: %B%\android-sdk & exit /b 1)

if exist "%KEYS%\sublink.keystore" goto build
echo Making the signing key in %KEYS% ...
mkdir "%KEYS%" 2>nul
powershell -NoProfile -Command "$b = New-Object byte[] 18; [Security.Cryptography.RNGCryptoServiceProvider]::Create().GetBytes($b); -join ($b | ForEach-Object { $_.ToString('x2') })" > "%KEYS%\keystore.pass"
set /p KSPASS=<"%KEYS%\keystore.pass"
keytool -genkeypair -keystore "%KEYS%\sublink.keystore" -storetype PKCS12 -alias sublink -keyalg RSA -keysize 2048 -validity 10000 -storepass %KSPASS% -dname "CN=SubLink" -noprompt
if errorlevel 1 goto fail

:build
if exist "%OUT%" rmdir /s /q "%OUT%"
mkdir "%OUT%\classes" "%OUT%\dex"
"%BT%\aapt2.exe" compile --dir android\res -o "%OUT%\res.zip"
if errorlevel 1 goto fail
"%BT%\aapt2.exe" link -I "%JAR%" --manifest android\AndroidManifest.xml --min-sdk-version 21 --target-sdk-version 34 -o "%OUT%\unsigned.apk" "%OUT%\res.zip"
if errorlevel 1 goto fail
rem --release 8: java.* from Java 8 (lambdas compile; d8 converts them for Android), android.* from the SDK
javac --release 8 -encoding UTF-8 -classpath "%JAR%" -d "%OUT%\classes" android\src\app\sublink\tablet\MainActivity.java android\src\app\sublink\tablet\BtPrinter.java
if errorlevel 1 goto fail
jar cf "%OUT%\classes.jar" -C "%OUT%\classes" .
call "%BT%\d8.bat" --release --min-api 21 --lib "%JAR%" --output "%OUT%\dex" "%OUT%\classes.jar"
if errorlevel 1 goto fail
pushd "%OUT%\dex"
"%BT%\aapt.exe" add "%OUT%\unsigned.apk" classes.dex >nul
if errorlevel 1 (popd & goto fail)
popd
"%BT%\zipalign.exe" -p -f 4 "%OUT%\unsigned.apk" "%OUT%\aligned.apk"
if errorlevel 1 goto fail
if not exist release mkdir release
call "%BT%\apksigner.bat" sign --ks "%KEYS%\sublink.keystore" --ks-pass "file:%KEYS%\keystore.pass" --out release\SubLink-Tablet.apk "%OUT%\aligned.apk"
if errorlevel 1 goto fail
call "%BT%\apksigner.bat" verify release\SubLink-Tablet.apk
if errorlevel 1 goto fail
echo Built: %CD%\release\SubLink-Tablet.apk
exit /b 0

:fail
echo Android build failed
exit /b 1
