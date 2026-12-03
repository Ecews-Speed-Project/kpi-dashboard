$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$logDir = Join-Path $projectRoot 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir 'live-sync.log'
if ((Test-Path $logFile) -and (Get-Item $logFile).Length -gt 2MB) {
    Move-Item -Force -LiteralPath $logFile -Destination ($logFile + '.previous')
}
try {
    $output = & (Join-Path $PSScriptRoot 'sync_live.ps1') 2>&1
    Add-Content -LiteralPath $logFile -Value "[$([DateTime]::UtcNow.ToString('s')) UTC] $($output -join [Environment]::NewLine)"
} catch {
    Add-Content -LiteralPath $logFile -Value "[$([DateTime]::UtcNow.ToString('s')) UTC] FAILED: $_"
    exit 1
}
