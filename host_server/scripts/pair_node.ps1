param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9._-]{1,64}$')]
    [string]$NodeId
)

$ErrorActionPreference = 'Stop'
$directory = Join-Path $env:LOCALAPPDATA 'WaveWatcher'
$tokenPath = Join-Path $directory 'node_tokens.json'
New-Item -ItemType Directory -Path $directory -Force | Out-Null

$tokens = @{}
if (Test-Path -LiteralPath $tokenPath) {
    $existing = Get-Content -LiteralPath $tokenPath -Raw | ConvertFrom-Json
    foreach ($property in $existing.PSObject.Properties) {
        if ($property.Value -isnot [string] -or $property.Value.Length -lt 32) {
            throw "Invalid saved credential for node '$($property.Name)'."
        }
        $tokens[$property.Name] = $property.Value
    }
}

if ($tokens.ContainsKey($NodeId)) {
    throw "Node '$NodeId' is already paired. Revoke its token before pairing it again."
}

$random = New-Object byte[] 32
$generator = [Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $generator.GetBytes($random)
} finally {
    $generator.Dispose()
}
$token = [BitConverter]::ToString($random).Replace('-', '').ToLowerInvariant()
$tokens[$NodeId] = $token

$json = ConvertTo-Json -InputObject $tokens -Depth 3
$encoding = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText($tokenPath, $json, $encoding)

Write-Host "Paired '$NodeId' in $tokenPath."
Write-Host 'Copy this token into the node’s private firmware configuration; it is not stored in the repository:'
Write-Output $token
