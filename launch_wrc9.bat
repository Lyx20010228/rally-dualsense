@echo off
setlocal DisableDelayedExpansion
rem Steam 启动项用：先隐藏起触觉程序，再同步跑游戏本体（%* 就是 Steam 传来的 %command%）。
rem WRC 9 专用入口。代码与 Python 都在本机固定目录，游戏装在 F 盘 Steam 库。
if not exist "E:\Apps\wrc7_dualsense\run.py" (
    echo 找不到 E:\Apps\wrc7_dualsense\run.py，配置已失效。
    pause
    exit /b 1
)
start "" /min "E:\Apps\Python312\python.exe" "E:\Apps\wrc7_dualsense\run.py" --game wrc9 --exit-with-game
if "%~1"=="" (
    echo 没收到游戏路径。Steam 启动选项要写成: "E:\Apps\wrc7_dualsense\launch_wrc9.bat" %%command%%
    pause
    exit /b 1
)
rem 同步执行游戏：这一行不返回，直到游戏退出，Steam 才能正确判断「游戏在运行」。
%*
exit /b %ERRORLEVEL%