# Run in PowerShell on Windows
$StorageRoot = Join-Path $env:LOCALAPPDATA 'WaveWatcher'
New-Item -ItemType Directory -Force -Path "$StorageRoot\logs", "$StorageRoot\backups" | Out-Null
Write-Host "Local WaveWatcherHub storage ready at $StorageRoot (telemetry database retention: 30 days)"
