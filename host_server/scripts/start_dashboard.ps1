$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$serverScript = Join-Path $projectRoot 'host_server\dashboard_server.py'
$certificateScript = Join-Path $PSScriptRoot 'create_https_certificate.ps1'
$certificateDirectory = Join-Path $env:LOCALAPPDATA 'WaveWatcher\certs'
$certificatePath = Join-Path $certificateDirectory 'dashboard-chain.pem'
$privateKeyPath = Join-Path $certificateDirectory 'dashboard-key.pem'
$logDirectory = Join-Path $env:LOCALAPPDATA 'WaveWatcher\logs'
$dashboardUrl = 'https://127.0.0.1:3443/'
$healthUrl = 'https://127.0.0.1:3443/api/health'

function Test-WaveWatcherDashboard {
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        return $health.status -eq 'ok'
    } catch {
        return $false
    }
}

if (!(Test-Path -LiteralPath $certificatePath) -or
    !(Test-Path -LiteralPath $privateKeyPath)) {
    & $certificateScript
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
        throw 'Could not create the WaveWatcherHub HTTPS certificate.'
    }
}

if (!(Test-Path -LiteralPath $certificatePath) -or
    !(Test-Path -LiteralPath $privateKeyPath)) {
    throw 'The dashboard HTTPS certificate was not created.'
}

if (!(Test-WaveWatcherDashboard)) {
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if (!$python) {
        throw 'Python was not found. Install Python and retry.'
    }

    New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
    $stdoutPath = Join-Path $logDirectory 'dashboard.log'
    $stderrPath = Join-Path $logDirectory 'dashboard-error.log'

    $oldHost = $env:WAVEWATCHER_HOST
    $oldPort = $env:WAVEWATCHER_PORT
    $oldHttpsPort = $env:WAVEWATCHER_HTTPS_PORT
    $oldCertificate = $env:WAVEWATCHER_TLS_CERT
    $oldPrivateKey = $env:WAVEWATCHER_TLS_KEY
    try {
        $env:WAVEWATCHER_HOST = '0.0.0.0'
        $env:WAVEWATCHER_PORT = '3000'
        $env:WAVEWATCHER_HTTPS_PORT = '3443'
        $env:WAVEWATCHER_TLS_CERT = $certificatePath
        $env:WAVEWATCHER_TLS_KEY = $privateKeyPath
        $serverProcess = Start-Process `
            -FilePath $python.Source `
            -ArgumentList @('-u', ('"' + $serverScript + '"')) `
            -WorkingDirectory $projectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath `
            -PassThru
    } finally {
        $env:WAVEWATCHER_HOST = $oldHost
        $env:WAVEWATCHER_PORT = $oldPort
        $env:WAVEWATCHER_HTTPS_PORT = $oldHttpsPort
        $env:WAVEWATCHER_TLS_CERT = $oldCertificate
        $env:WAVEWATCHER_TLS_KEY = $oldPrivateKey
    }

    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Milliseconds 500
        if (Test-WaveWatcherDashboard) {
            $ready = $true
            break
        }
        $serverProcess.Refresh()
        if ($serverProcess.HasExited) {
            $errors = if (Test-Path -LiteralPath $stderrPath) {
                Get-Content -LiteralPath $stderrPath -Raw
            } else {
                'No server error log was created.'
            }
            throw "WaveWatcherHub server exited with code $($serverProcess.ExitCode). $errors"
        }
    }

    if (!$ready) {
        throw "WaveWatcherHub did not start in time. Check $stderrPath"
    }
}

Start-Process $dashboardUrl
Write-Host "Dashboard opened at $dashboardUrl"
Write-Host 'Tablet link: https://<this-computer-LAN-IP>:3443/'
Write-Host 'Authenticated telemetry endpoint: https://<this-computer-LAN-IP>:3443/api/ingest/csi/batch'
Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred `
    -ErrorAction SilentlyContinue |
    Where-Object {
        $_.IPAddress -ne '127.0.0.1' -and $_.IPAddress -notlike '169.254.*'
    } |
    Select-Object -ExpandProperty IPAddress -Unique |
    ForEach-Object { Write-Host "  Tablet address: https://${_}:3443/" }
