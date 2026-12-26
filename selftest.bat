@echo off
setlocal
pushd "%~dp0" || exit /b 1
call ".\start.bat" --selftest
set "RC=%ERRORLEVEL%"
popd
pause
exit /b %RC%
