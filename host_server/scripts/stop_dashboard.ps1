$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$serverScript = (Resolve-Path (Join-Path $PSScriptRoot '..\dashboard_server.py')).Path
$matchingProcesses = @(
    Get-CimInstance -ClassName Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object {
            $_.CommandLine -and
            $_.CommandLine.IndexOf($projectRoot, [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            $_.CommandLine.IndexOf($serverScript, [StringComparison]::OrdinalIgnoreCase) -ge 0
        }
)

foreach ($process in $matchingProcesses) {
    if (!(Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue)) {
        continue
    }

    Stop-Process -Id $process.ProcessId -ErrorAction Stop
    Write-Host "Stopped WaveWatcherHub dashboard (PID $($process.ProcessId))."
}

if ($matchingProcesses.Count -eq 0) {
    Write-Host 'WaveWatcherHub dashboard is not running.'
}
