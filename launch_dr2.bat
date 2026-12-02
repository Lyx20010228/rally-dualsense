@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
rem Steam 启动项用：先隐藏起触觉程序，再同步跑游戏本体（%* 就是 Steam 传来的 %command%）。
pushd "%~dp0" || exit /b 1
if exist ".\dist\WRC7-DualSense.exe" goto rundist
if exist ".\WRC7-DualSense.exe" goto runroot
start "" /min pythonw ".\run.py" --exit-with-game --game dr2
goto play

:rundist
start "" /min ".\dist\WRC7-DualSense.exe" --exit-with-game --game dr2
goto play

:runroot
start "" /min ".\WRC7-DualSense.exe" --exit-with-game --game dr2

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
