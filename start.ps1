$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Virtual environment not found. Create .venv and install requirements-windows.txt first.'
}
& $python -B -X utf8 "$PSScriptRoot/serve.py"
