# Run in PowerShell on Windows (no Linux or external SSD required)
$StorageRoot = "C:\Users\andre\Videos\CSI RADAR"
New-Item -ItemType Directory -Force -Path "$StorageRoot\clips", "$StorageRoot\csi_3d_logs", "$StorageRoot\backups" | Out-Null
Write-Host "Local host storage ready at $StorageRoot (retention: 14 days)"
