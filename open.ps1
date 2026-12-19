$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$base = 'http://127.0.0.1:7777/'
$entryFile = Join-Path $PSScriptRoot 'data\.entry'

function Test-ConsolePort {
    $client = New-Object System.Net.Sockets.TcpClient
    try { return ($client.ConnectAsync('127.0.0.1',7777).Wait(300) -and $client.Connected) }
    catch { return $false }
    finally { $client.Dispose() }
}

if (-not (Test-ConsolePort)) {
    # Keep the first-run credentials visible in the launching terminal.
    if (-not (Test-Path -LiteralPath 'data\database.db')) {
        $env:AZURE_MANAGER_OPEN_BROWSER = '1'
        & "$PSScriptRoot\start.ps1"
        exit $LASTEXITCODE
    }
    $server = Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File start.ps1' -WorkingDirectory $PSScriptRoot
    for ($i = 0; $i -lt 80; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-ConsolePort) { break }
        if ($server.HasExited) { throw 'Startup failed. Run start.ps1 in PowerShell to see the error.' }
    }
}
if (-not (Test-ConsolePort)) { throw 'Console did not start on port 7777.' }
if (-not (Test-Path -LiteralPath $entryFile)) { throw 'Local entry file not found.' }
$entry = (Get-Content -LiteralPath $entryFile -Raw).Trim()
if ($entry -cnotmatch '^[a-zA-Z0-9_-]{24,128}$') { throw 'Invalid local entry file.' }
$probe = [Net.HttpWebRequest]::Create($base)
$probe.Proxy = $null
$probe.AllowAutoRedirect = $false
$probe.Timeout = 4000
try { $response = $probe.GetResponse() }
catch [Net.WebException] { $response = $_.Exception.Response }
if (!$response) { throw 'No HTTP response on port 7777.' }
try {
    if ([int]$response.StatusCode -ne 404 -or $response.Headers['X-Console-Entry'] -ne 'required' -or $response.Server -notmatch 'waitress') {
        throw 'Unexpected service on port 7777. Check the local server.'
    }
} finally { $response.Dispose() }
Start-Process ($base + $entry)
