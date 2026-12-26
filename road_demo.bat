@echo off
setlocal
pushd "%~dp0" || exit /b 1
call ".\start.bat" --road-demo
set "RC=%ERRORLEVEL%"
popd
pause
exit /b %RC%
