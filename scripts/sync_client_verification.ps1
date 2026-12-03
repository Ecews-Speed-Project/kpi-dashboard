param([switch]$Status)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$workRoot = Join-Path $root 'logs\client-verification-sync'
$statusPath = Join-Path $workRoot 'status.json'
$logPath = Join-Path $workRoot 'worker.log'
New-Item -ItemType Directory -Path $workRoot -Force | Out-Null
if ($Status) {
    if (Test-Path -LiteralPath $statusPath) { Get-Content -LiteralPath $statusPath -Raw }
    else { Write-Output 'The worker has not run yet.' }
    exit 0
}

$lock = $null
try { $lock = [IO.File]::Open((Join-Path $workRoot 'worker.lock'), 'OpenOrCreate', 'ReadWrite', 'None') }
catch [IO.IOException] { Write-Output 'Another client verification sync is already running.'; exit 0 }

$state = [ordered]@{
    running = $true; step = 'read_source'; started_utc = [DateTime]::UtcNow.ToString('o')
    finished_utc = $null; last_success_utc = $null; source_rows = $null; destination_rows = $null; error = $null
}
if (Test-Path -LiteralPath $statusPath) {
    try { $state.last_success_utc = (Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json).last_success_utc } catch {}
}
function Save-WorkerStatus {
    $temp = Join-Path $workRoot 'status.tmp'
    [IO.File]::WriteAllText($temp, ($state | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $temp -Destination $statusPath -Force
}
function Write-WorkerLog([string]$message) {
    Add-Content -LiteralPath $logPath -Value ("{0} {1}" -f [DateTime]::UtcNow.ToString('o'), $message)
}

$runDirectory = Join-Path $workRoot ([Guid]::NewGuid().ToString('N'))
$savedEnvironment = @{}
$exitCode = 0
try {
    Save-WorkerStatus
    Write-WorkerLog 'Started: reading SQL Server verification snapshot.'
    $settings = @{}
    foreach ($line in Get-Content -LiteralPath (Join-Path $root '.env')) {
        if ($line -match '^\s*(PG_HOST|PG_USER|PG_PASS)\s*=(.*)$') {
            $settings[$matches[1]] = $matches[2].Trim().Trim([char]34, [char]39)
        }
    }
    foreach ($name in @('PG_HOST','PG_USER','PG_PASS')) {
        if ([string]::IsNullOrWhiteSpace($settings[$name])) { throw "Missing $name in .env." }
    }
    Add-Type -AssemblyName System.Data
    # Shared memory keeps Windows authentication local, including under the scheduled task.
    $source = [Data.SqlClient.SqlConnection]::new('Server=lpc:localhost;Database=Speed;Integrated Security=True;Connect Timeout=15;Application Name=Client verification sync')
    try {
        $source.Open()
        $command = $source.CreateCommand()
        $command.CommandTimeout = 120
        $command.CommandText = 'SET LOCK_TIMEOUT 15000; SELECT [verificationStatus],[verificationServices],[verificationPimsVerified],[verificationPimsOutcome],[verificationDate],[state],[facilityName],[pepId],[datimCode] FROM [dbo].[LineList] WHERE [verificationSeenAt] IS NOT NULL;'
        $adapter = [Data.SqlClient.SqlDataAdapter]::new($command)
        $data = [Data.DataTable]::new()
        [void]$adapter.Fill($data)
        $adapter.Dispose()
    } finally { $source.Dispose() }
    $state.source_rows = $data.Rows.Count
    $state.step = 'push_postgresql'; Save-WorkerStatus
    New-Item -ItemType Directory -Path $runDirectory | Out-Null
    $csvPath = Join-Path $runDirectory 'snapshot.csv'
    $sqlPath = Join-Path $runDirectory 'load.sql'
    $writer = [IO.StreamWriter]::new($csvPath, $false, [Text.UTF8Encoding]::new($false))
    try {
        foreach ($row in $data.Rows) {
            $values = foreach ($column in $data.Columns) {
                if ($row.IsNull($column)) { '\N' }
                else {
                    $value = if ($column.ColumnName -eq 'verificationDate') { ([DateTime]$row[$column]).ToString('yyyy-MM-dd') } else { [string]$row[$column] }
                    '"' + $value.Replace('"', '""') + '"'
                }
            }
            $writer.WriteLine(($values -join ','))
        }
    } finally { $writer.Dispose() }
    $copyPath = $csvPath.Replace('\','/').Replace("'", "''")
    $expected = $data.Rows.Count
    $sql = @'
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL statement_timeout = '120s';
SET LOCAL lock_timeout = '15s';
CREATE TABLE IF NOT EXISTS public.client_verification (
    "verificationStatus" text,
    "verificationServices" text,
    "verificationPimsVerified" text,
    "verificationPimsOutcome" text,
    "verificationDate" date,
    state text,
    "facilityName" text,
    "pepId" text,
    "datimCode" text
);
LOCK TABLE public.client_verification IN ACCESS EXCLUSIVE MODE;
ALTER TABLE public.client_verification ADD COLUMN IF NOT EXISTS state text;
ALTER TABLE public.client_verification ADD COLUMN IF NOT EXISTS "facilityName" text;
ALTER TABLE public.client_verification ADD COLUMN IF NOT EXISTS "pepId" text;
ALTER TABLE public.client_verification ADD COLUMN IF NOT EXISTS "datimCode" text;
CREATE TEMP TABLE verification_stage (LIKE public.client_verification) ON COMMIT DROP;
\copy verification_stage ("verificationStatus","verificationServices","verificationPimsVerified","verificationPimsOutcome","verificationDate",state,"facilityName","pepId","datimCode") FROM '__CSV__' WITH (FORMAT csv, NULL '\N', ENCODING 'UTF8')
DO $$ BEGIN
    IF (SELECT COUNT(*) FROM verification_stage) <> __ROWS__ THEN
        RAISE EXCEPTION 'Staging row count does not match the SQL Server snapshot';
    END IF;
END $$;
TRUNCATE TABLE public.client_verification;
INSERT INTO public.client_verification ("verificationStatus","verificationServices","verificationPimsVerified","verificationPimsOutcome","verificationDate",state,"facilityName","pepId","datimCode")
SELECT "verificationStatus","verificationServices","verificationPimsVerified","verificationPimsOutcome","verificationDate",state,"facilityName","pepId","datimCode" FROM verification_stage;
DO $$ BEGIN
    IF (SELECT COUNT(*) FROM public.client_verification) <> __ROWS__ THEN
        RAISE EXCEPTION 'Destination row count mismatch';
    END IF;
    IF EXISTS ((SELECT * FROM public.client_verification EXCEPT ALL SELECT * FROM verification_stage)
        UNION ALL (SELECT * FROM verification_stage EXCEPT ALL SELECT * FROM public.client_verification)) THEN
        RAISE EXCEPTION 'Destination content mismatch';
    END IF;
END $$;
COMMIT;
'@
    $sql = $sql.Replace('__CSV__', $copyPath).Replace('__ROWS__', [string]$expected)
    [IO.File]::WriteAllText($sqlPath, $sql, [Text.UTF8Encoding]::new($false))
    $pgEnvironment = @{
        PGHOST=$settings['PG_HOST']; PGPORT='5432'; PGUSER=$settings['PG_USER']; PGPASSWORD=$settings['PG_PASS']
        PGDATABASE='ecews'; PGCONNECT_TIMEOUT='15'; PGCLIENTENCODING='UTF8'
    }
    foreach ($name in $pgEnvironment.Keys) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $pgEnvironment[$name], 'Process')
    }
    $psql = 'C:\Program Files\PostgreSQL\15\bin\psql.exe'
    $nativePreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $pgOutput = & $psql -w -X -v ON_ERROR_STOP=1 -f $sqlPath 2>&1
        $pgExit = $LASTEXITCODE
    } finally { $ErrorActionPreference = $nativePreference }
    if ($pgExit -ne 0) { throw "PostgreSQL sync failed (exit $pgExit). The previous snapshot was retained." }
    $state.destination_rows = $expected
    $state.last_success_utc = [DateTime]::UtcNow.ToString('o')
    $state.step = 'completed'
    Write-WorkerLog "Completed: $expected rows copied and verified in ecews.public.client_verification."
    Write-Output "Completed: $expected verification rows copied and verified."
} catch {
    $state.step = 'failed'
    $state.error = $_.Exception.Message
    Write-WorkerLog ("Failed: " + $state.error)
    Write-Output $state.error
    $exitCode = 1
} finally {
    foreach ($name in $savedEnvironment.Keys) { [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process') }
    $state.running = $false
    $state.finished_utc = [DateTime]::UtcNow.ToString('o')
    Save-WorkerStatus
    # Remove only this run's two scratch files, then its empty directory.
    foreach ($name in @('snapshot.csv','load.sql')) {
        $file = Join-Path $runDirectory $name
        if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
    }
    if (Test-Path -LiteralPath $runDirectory) { Remove-Item -LiteralPath $runDirectory }
    if ($lock) { $lock.Dispose() }
}
exit $exitCode
