@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0" || exit /b 1
python -c "import PyInstaller, pydualsense, soundcard, numpy" >nul 2>&1
if errorlevel 1 (
    echo 打包依赖不可用，请先运行：pip install pyinstaller pydualsense soundcard numpy
    popd
    exit /b 1
)
set "HID_EXTRA="
if exist "hidapi.dll" set HID_EXTRA=--add-binary "hidapi.dll:."
python -m PyInstaller --noconfirm --onefile --console --name Rally-DualSense --collect-binaries pydualsense --collect-binaries hidapi --collect-all soundcard %HID_EXTRA% run.py
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" echo 已生成 dist\Rally-DualSense.exe
popd
exit /b %RC%
