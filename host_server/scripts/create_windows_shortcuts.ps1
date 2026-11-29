$ErrorActionPreference = 'Stop'

$desktop = [Environment]::GetFolderPath('Desktop')
$powerShell = Join-Path $env:SystemRoot `
    'System32\WindowsPowerShell\v1.0\powershell.exe'
$startScript = Join-Path $PSScriptRoot 'start_dashboard.ps1'
$stopScript = Join-Path $PSScriptRoot 'stop_dashboard.ps1'
$shell = New-Object -ComObject WScript.Shell

foreach ($shortcut in @(
    @{
        Name = 'WaveWatcherHub.lnk'
        Script = $startScript
        Description = 'Start and open the WaveWatcherHub dashboard'
    },
    @{
        Name = 'WaveWatcherHub Stop.lnk'
        Script = $stopScript
        Description = 'Stop the WaveWatcherHub dashboard server'
    }
)) {
    $shortcutPath = Join-Path $desktop $shortcut.Name
    $link = $shell.CreateShortcut($shortcutPath)
    $link.TargetPath = $powerShell
    $link.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' +
        $shortcut.Script + '"'
    $link.WorkingDirectory = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
    $link.Description = $shortcut.Description
    $link.IconLocation = "$env:SystemRoot\System32\shell32.dll, 220"
    $link.Save()
    Write-Host "Created $shortcutPath"
}
