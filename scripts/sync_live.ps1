param([switch]$Force)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$env:GIT_TERMINAL_PROMPT = '0'
$env:GCM_INTERACTIVE = 'Never'
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ('kpi-live-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    git -C $projectRoot fetch --quiet origin '+refs/heads/live:refs/remotes/origin/live'
    if ($LASTEXITCODE -ne 0) { throw 'Fetching the live branch failed.' }
    $commit = git -C $projectRoot rev-parse origin/live
    if ($LASTEXITCODE -ne 0) { throw 'Reading the live commit failed.' }
    $marker = Join-Path $projectRoot 'live/.published-commit'
    if (-not $Force -and (Test-Path -LiteralPath $marker) -and
        ((Get-Content -LiteralPath $marker -Raw).Trim() -eq $commit) -and
        (Test-Path (Join-Path $projectRoot 'live/index.html.gz')) -and
        (Test-Path (Join-Path $projectRoot 'live/version.json'))) {
        Write-Output "Dashboard unchanged: $commit"
        return
    }
    $bundle = Join-Path $stage 'live.tar'
    git -C $projectRoot archive --format=tar --output=$bundle origin/live
    if ($LASTEXITCODE -ne 0) { throw 'Exporting the live dashboard failed.' }
    tar -xf $bundle -C $stage
    if ($LASTEXITCODE -ne 0) { throw 'Extracting the live dashboard failed.' }
    $meta = Get-Content (Join-Path $stage 'version.json') -Raw | ConvertFrom-Json
    if ($meta.demo -ne $false) { throw 'The published dashboard is not marked as live data.' }
    & (Join-Path $PSScriptRoot 'repair_live_bootstrap.ps1') -Path (Join-Path $stage 'index.html.gz')
    $liveDir = Join-Path $projectRoot 'live'
    New-Item -ItemType Directory -Force -Path $liveDir | Out-Null
    # Publish supporting files before the page/version that references them.
    foreach ($folder in @('reports', 'data')) {
        $sourceDir = Join-Path $stage $folder
        if (Test-Path -LiteralPath $sourceDir) {
            foreach ($file in Get-ChildItem -LiteralPath $sourceDir -File -Recurse) {
                $relative = $file.FullName.Substring($stage.Length + 1)
                $destination = Join-Path $liveDir $relative
                New-Item -ItemType Directory -Force -Path (Split-Path $destination -Parent) | Out-Null
                Copy-Item -LiteralPath $file.FullName -Destination ($destination + '.uploading')
                Move-Item -Force -LiteralPath ($destination + '.uploading') -Destination $destination
            }
        }
    }
    # SI data quality checker (served to SI staff only by serve_dashboard.py)
    $dq = Join-Path $stage 'dq.json.gz'
    if (Test-Path -LiteralPath $dq) {
        Copy-Item -LiteralPath $dq -Destination (Join-Path $liveDir 'dq.json.gz.uploading')
        Move-Item -Force -LiteralPath (Join-Path $liveDir 'dq.json.gz.uploading') -Destination (Join-Path $liveDir 'dq.json.gz')
    }
    Copy-Item -LiteralPath (Join-Path $stage 'index.html.gz') -Destination (Join-Path $liveDir 'index.html.gz.uploading')
    Move-Item -Force -LiteralPath (Join-Path $liveDir 'index.html.gz.uploading') -Destination (Join-Path $liveDir 'index.html.gz')
    # The server can serve gzip alone; an old HTML file would override the new build.
    $oldHtml = Join-Path $liveDir 'index.html'
    if (Test-Path -LiteralPath $oldHtml) {
        $backupDir = Join-Path $projectRoot 'data/deployment-backup'
        New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
        Move-Item -Force -LiteralPath $oldHtml -Destination (Join-Path $backupDir 'index.html')
    }
    Copy-Item -LiteralPath (Join-Path $stage 'version.json') -Destination (Join-Path $liveDir 'version.json.uploading')
    Move-Item -Force -LiteralPath (Join-Path $liveDir 'version.json.uploading') -Destination (Join-Path $liveDir 'version.json')
    Set-Content -LiteralPath $marker -Value $commit -NoNewline
    Write-Output "Serving origin/live: generated $($meta.generated_at), $($meta.quarter), demo=false"
} finally {
    # Only remove the uniquely created temporary directory.
    Remove-Item -LiteralPath $stage -Recurse -Force
}
