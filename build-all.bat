@echo off
setlocal

rem Build and push every published polyvox image for the supplied version and latest.
rem The CPU server is the only published image; CUDA images remain local builds.
if "%~1"=="" goto :usage
if not "%~2"=="" goto :usage

set "TAG=%~1"

echo === Building polyvox server image ===
call "%~dp0build-server.bat" "%TAG%"
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" echo === All images built for %TAG% and latest, pushed to Docker Hub, and pulled locally ===
endlocal & exit /b %EXIT_CODE%

:usage
echo Usage: build-all.bat ^<tag^>
echo Example: build-all.bat v1.1.0
endlocal
exit /b 1
