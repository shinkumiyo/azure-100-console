$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$runtime = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
$ready = $false
if (Test-Path -LiteralPath $python) {
    try {
        & $python -V 2>$null | Out-Null
        $ready = $LASTEXITCODE -eq 0
    } catch { $ready = $false }
}
if (-not $ready -and (Test-Path -LiteralPath $runtime)) {
    $python = $runtime
    $env:PYTHONPATH = Join-Path $PSScriptRoot '.venv\Lib\site-packages'
}
& $python -B -X utf8 "$PSScriptRoot/serve.py"
