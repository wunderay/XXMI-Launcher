param(
    [string]$Python = 'python',
    [string]$OutputDirectory = (Join-Path $PSScriptRoot '..\..\!BUILD\ZZZ Viewer'),
    [string]$ModsDirectory,
    [string]$StockDirectory
)
$ErrorActionPreference = 'Stop'
$out = [IO.Path]::GetFullPath($OutputDirectory)
$work = Join-Path $out 'packaging'
$bin = Join-Path $out 'bin'
[void][IO.Directory]::CreateDirectory($work)
& $Python -m PyInstaller --noconfirm --onedir --windowed --name 'ZZZ Viewer' `
    --distpath $bin --workpath $work --specpath $work `
    --collect-all glcontext --hidden-import PIL.DdsImagePlugin `
    --add-data "$(Join-Path $PSScriptRoot character.vert);." `
    --add-data "$(Join-Path $PSScriptRoot character.frag);." `
    (Join-Path $PSScriptRoot viewer_app.py)
if ($LASTEXITCODE) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
$app = Join-Path $bin 'ZZZ Viewer'
$config = @{}
if ($ModsDirectory) { $config.assets_dir = (Resolve-Path -LiteralPath $ModsDirectory).Path }
if (!$StockDirectory -and (Test-Path -LiteralPath (Join-Path $out 'library/library.json'))) {
    $config.stock_dir = '../../library'
} elseif ($StockDirectory) {
    $config.stock_dir = (Resolve-Path -LiteralPath $StockDirectory).Path
}
if ($config.Count) {
    $config | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $app 'viewer.local.json') -Encoding utf8
}
Write-Output (Join-Path $app 'ZZZ Viewer.exe')
