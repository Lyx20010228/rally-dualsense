param([string]$Python='python.exe')
$ErrorActionPreference='Stop'
Push-Location $PSScriptRoot
try {
    & $Python -B -c 'import PyInstaller, pydualsense, hidapi, hid, numpy, soundcard; import sys; assert sys.maxsize > 2**32'
    if ($LASTEXITCODE -ne 0) { throw 'Missing 64-bit build dependencies. See README.md.' }
    $out='dist\RallyDS'
    & .\desktop\build.ps1 -OutDir $out
    $hid=(& $Python -B -c "import pathlib,pydualsense;print(pathlib.Path(pydualsense.__file__).with_name('hidapi.dll'))")
    if (!(Test-Path -LiteralPath $hid)) { throw 'Missing hidapi.dll' }
    & $Python -B -m PyInstaller --noconfirm --clean --onefile --windowed --name RallyEngine --icon 'build\desktop\RallyDS.ico' --version-file 'desktop\version.txt' --collect-binaries pydualsense --collect-all soundcard --add-binary "$($hid):." engine_entry.py
    if ($LASTEXITCODE -ne 0) { throw 'Engine build failed.' }
    $runtime=Join-Path $out 'runtime'
    $null=New-Item -ItemType Directory -Path $runtime -Force
    Copy-Item -LiteralPath 'dist\RallyEngine.exe' -Destination $runtime -Force
    Copy-Item -LiteralPath 'LICENSE' -Destination $out -Force
    Copy-Item -LiteralPath 'STUDIO.md' -Destination (Join-Path $out 'README.md') -Force
    & $Python -B .\desktop\notices.py (Join-Path $out 'NOTICE.md')
    if ($LASTEXITCODE -ne 0) { throw 'Third-party notices failed.' }
    Write-Output "Windows desktop build complete. Open $out\RallyDS.exe"
} finally { Pop-Location }
