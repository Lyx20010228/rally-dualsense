param([string]$OutDir = 'dist\RallyDS', [string]$TestHarness)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
    $compiler = Join-Path $framework 'csc.exe'
    $null = New-Item -ItemType Directory -Force -Path $OutDir
    $target = Join-Path (Resolve-Path $OutDir) 'RallyDS.exe'
    $null = New-Item -ItemType Directory -Force -Path 'build\desktop'
    $icon = Join-Path (Resolve-Path 'build\desktop') 'RallyDS.ico'
    Add-Type -AssemblyName System.Drawing
    $sizes = @(16,24,32,48,64,128,256)
    $parts = @()
    foreach ($n in $sizes) {
        $bitmap = [System.Drawing.Bitmap]::new($n,$n)
        $g = [System.Drawing.Graphics]::FromImage($bitmap)
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $g.ScaleTransform($n/64.0,$n/64.0)
        $bg = [System.Drawing.SolidBrush]::new([System.Drawing.ColorTranslator]::FromHtml('#111C21'))
        $fg = [System.Drawing.SolidBrush]::new([System.Drawing.ColorTranslator]::FromHtml('#50DCC0'))
        $shape = [System.Drawing.Drawing2D.GraphicsPath]::new()
        foreach ($arc in @(@(1,1,180),@(43,1,270),@(43,43,0),@(1,43,90))) {
            $shape.AddArc($arc[0],$arc[1],20,20,$arc[2],90)
        }
        $shape.CloseFigure()
        $g.FillPath($bg,$shape)
        foreach ($coords in @(@(6,49,21,15,31,15,16,49),@(22,49,37,15,55,15,58,19,50,37,43,37,48,49,37,49,33,30,43,30,46,24,43,24,32,49))) {
            $points = for ($i=0; $i -lt $coords.Length; $i+=2) { [System.Drawing.Point]::new($coords[$i],$coords[$i+1]) }
            $g.FillPolygon($fg,[System.Drawing.Point[]]$points)
        }
        $stream = [IO.MemoryStream]::new()
        $bitmap.Save($stream,[System.Drawing.Imaging.ImageFormat]::Png)
        $parts += ,$stream.ToArray()
        $stream.Dispose(); $shape.Dispose(); $fg.Dispose(); $bg.Dispose(); $g.Dispose(); $bitmap.Dispose()
    }
    $writer = [IO.BinaryWriter]::new([IO.File]::Create($icon))
    try {
        $writer.Write([uint16]0); $writer.Write([uint16]1); $writer.Write([uint16]$sizes.Count)
        $offset = 6 + 16*$sizes.Count
        for ($i=0; $i -lt $sizes.Count; $i++) {
            $writer.Write([byte]($sizes[$i] % 256)); $writer.Write([byte]($sizes[$i] % 256))
            $writer.Write([uint16]0); $writer.Write([uint16]1); $writer.Write([uint16]32)
            $writer.Write([uint32]$parts[$i].Length); $writer.Write([uint32]$offset)
            $offset += $parts[$i].Length
        }
        foreach ($part in $parts) { $writer.Write([byte[]]$part) }
    } finally { $writer.Dispose() }
    $options = @('/nologo','/target:winexe','/platform:x64','/optimize+','/codepage:65001',
                 "/out:$target","/win32icon:$icon",'/win32manifest:desktop\app.manifest',
                 '/resource:desktop\Shell.xaml,RallyDS.Shell.xaml')
    foreach ($lib in @('System','System.Core','System.Xaml','System.Drawing','System.Windows.Forms','System.Web.Extensions',
                       'WPF\PresentationCore','WPF\PresentationFramework','WPF\WindowsBase','WPF\UIAutomationTypes')) {
        $options += "/reference:$framework\$lib.dll"
    }
    if ($TestHarness) { $options += '/define:RALLYQA'; $options += $TestHarness }
    $options += (Get-ChildItem -LiteralPath 'desktop' -Filter '*.cs').FullName
    & $compiler @options
    if ($LASTEXITCODE -ne 0) { throw "C# build failed" }
    Write-Output "Built $target"
} finally { Pop-Location }
