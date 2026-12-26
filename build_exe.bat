@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0" || exit /b 1
python -c "import PyInstaller, pydualsense, hidapi, hid, soundcard, numpy" >nul 2>&1
if errorlevel 1 (
    echo 打包依赖不可用，请先运行：pip install pyinstaller pydualsense hidapi hidapi-usb soundcard numpy
    popd
    exit /b 1
)
set "HID_EXTRA="
for /f "delims=" %%F in ('python -c "import pathlib, pydualsense; print(pathlib.Path(pydualsense.__file__).with_name('hidapi.dll'))"') do if exist "%%F" set HID_EXTRA=--add-binary "%%F:."
if exist "hidapi.dll" set HID_EXTRA=--add-binary "hidapi.dll:."
python -m PyInstaller --noconfirm --onefile --console --name Rally-DualSense --version-file windows_version.txt --collect-binaries pydualsense --collect-all soundcard %HID_EXTRA% run.py
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" echo 已生成 dist\Rally-DualSense.exe
popd
exit /b %RC%
