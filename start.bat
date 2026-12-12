@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0" || exit /b 1
if exist ".\dist\Rally-DualSense.exe" (
    ".\dist\Rally-DualSense.exe" %*
) else if exist ".\Rally-DualSense.exe" (
    ".\Rally-DualSense.exe" %*
) else if exist ".\WRC7-DualSense.exe" (
    ".\WRC7-DualSense.exe" %*
) else if exist ".\dist\WRC7-DualSense.exe" (
    ".\dist\WRC7-DualSense.exe" %*
) else (
    if not exist ".\run.py" (
        echo 未找到 Rally-DualSense.exe 或 run.py。
        popd
        exit /b 1
    )
    python -B ".\run.py" %*
)
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
