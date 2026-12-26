@echo off
setlocal
pushd "%~dp0" || exit /b 1
call ".\start.bat" --trigger-demo %*
set "RC=%ERRORLEVEL%"
popd
pause
exit /b %RC%
