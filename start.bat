@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0" || exit /b 1
if exist ".\WRC7-DualSense.exe" (
    ".\WRC7-DualSense.exe" %*
) else if exist ".\dist\WRC7-DualSense.exe" (
    ".\dist\WRC7-DualSense.exe" %*
) else (
    if not exist ".\run.py" (
        echo 未找到 WRC7-DualSense.exe 或 run.py。
        popd
        exit /b 1
    )
    python -B ".\run.py" %*
)
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
