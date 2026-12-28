param([string]$Python='python.exe')
$ErrorActionPreference='Stop'
Push-Location (Join-Path $PSScriptRoot '..\..')
try {
    if (Get-Process -Name 'RallyDS','RallyEngine','WRC7','WRC9','dirtrally2','Rally-DualSense' -ErrorAction SilentlyContinue) {
        throw 'Close RallyDS and supported games before running the desktop tests.'
    }
    $out=Join-Path $PWD ("build\ui-check-"+[guid]::NewGuid().ToString("N"))
    $null=New-Item -ItemType Directory -Path (Join-Path $out 'runtime') -Force
    & .\desktop\build.ps1 -OutDir $out -TestHarness 'desktop\tests\Inspect.cs'
    Copy-Item -LiteralPath 'dist\RallyDS\runtime\RallyEngine.exe' -Destination (Join-Path $out 'runtime')
    $proc=Start-Process -FilePath (Join-Path $out 'RallyDS.exe') -WorkingDirectory $out -PassThru -WindowStyle Hidden
    if (!$proc.WaitForExit(45000)) { throw 'Window test did not complete' }
    if ($proc.ExitCode -ne 0) { throw "QA exited with $($proc.ExitCode); see $out" }
    $log=Get-Content -LiteralPath (Join-Path $out 'qa.log') -Encoding UTF8
    $log
    if ($log[-1] -ne 'PASS') { throw 'Window checks failed' }
    & $Python -B .\desktop\tests\usb_reports.py
    if ($LASTEXITCODE -ne 0) { throw 'DualSense report checks failed' }
    & $Python -B .\desktop\tests\loopback.py
    if ($LASTEXITCODE -ne 0) { throw 'Loopback checks failed' }
} finally { Pop-Location }
