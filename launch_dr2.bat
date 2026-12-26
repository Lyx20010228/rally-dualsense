@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
rem 仅用于 Steam 启动选项。缺少游戏命令时不要在后台打开设备。
if "%~1"=="" (
    echo 请从 Steam 启动游戏。启动选项应填写 "%~f0" %%command%%
    echo 手动运行请在程序目录执行 .\start.bat --game dr2
    pause
    exit /b 1
)
pushd "%~dp0" || exit /b 1
rem 兼容旧版可执行文件名。
set "EXE="
if exist ".\dist\Rally-DualSense.exe" set "EXE=.\dist\Rally-DualSense.exe"
if not defined EXE if exist ".\dist\WRC7-DualSense.exe" set "EXE=.\dist\WRC7-DualSense.exe"
if not defined EXE if exist ".\Rally-DualSense.exe" set "EXE=.\Rally-DualSense.exe"
if not defined EXE if exist ".\WRC7-DualSense.exe" set "EXE=.\WRC7-DualSense.exe"
if defined EXE goto rundist
start "" /min pythonw ".\run.py" --exit-with-game --game dr2
goto play

:rundist
start "" /min "%EXE%" --exit-with-game --game dr2
goto play

:play
popd
rem 等待游戏返回，以便 Steam 正确显示运行状态。
%*
exit /b %ERRORLEVEL%
