@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
rem Steam 启动项用：先隐藏起触觉程序，再同步跑游戏本体（%* 就是 Steam 传来的 %command%）。
pushd "%~dp0" || exit /b 1
rem 项目自 v0.2.2 起更名 Rally-DualSense；这里新旧名都认，装过旧版的机器不用手动换文件。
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
if "%~1"=="" (
    echo 没收到游戏路径。Steam 启动选项要写成: "<本目录>\launch_dr2.bat" %%command%%
    pause
    exit /b 1
)
rem 同步执行游戏：这一行不返回，直到游戏退出，Steam 才能正确判断「游戏在运行」。
%*
exit /b %ERRORLEVEL%
