# Client verification sync

**Migrated to the .NET app's Hangfire server on 3 December 2026.** The Windows task below is disabled. Active worker code: `C:/cdr/speed/speed.WEB/Jobs/ClientVerificationSyncJob.cs`; schedule registration: `C:/cdr/speed/speed.WEB/Program.cs`. Monitor `/schedule/recurring` in CDR (job ID `client-verification-sync`). It runs every two hours on even UTC hours, with automatic retries. The old scripts and status files below are retained as a fallback and no longer represent the active worker. Do not reinstall the Windows schedule while Hangfire owns the job.

Windows task: **CDR client verification sync**. Runs every two hours under the installing Windows account with S4U, without storing its Windows password. Missed runs start when the server becomes available. Concurrent runs are skipped.

Source: local SQL Server database `Speed`.

```sql
SELECT [verificationStatus], [verificationServices], [verificationPimsVerified],
       [verificationPimsOutcome], [verificationDate], [state], [facilityName], [pepId], [datimCode]
FROM [dbo].[LineList]
WHERE [verificationSeenAt] IS NOT NULL;
```

Destination: PostgreSQL `ecews.public.client_verification`, using `PG_HOST`, `PG_USER`, and `PG_PASS` from the project's untracked `.env`. The nine column names retain their original case; camelCase names must be double-quoted in PostgreSQL. Eight columns are `text`; `verificationDate` is `date`. Patient identifiers remain text to preserve leading zeroes.

Each run reads the complete filtered source, stages it with PostgreSQL COPY, verifies the source row count, replaces the destination inside a transaction, and compares all rows before commit. Failures before commit roll back, retaining the previous destination snapshot. This is a current snapshot, not an append-only history; repeat runs do not accumulate duplicates. Matching duplicate source rows remain in the snapshot. Only the nine listed columns are copied, including the requested patient identifier.

## Check the worker

From the project directory:

```powershell
powershell.exe -NoProfile -File scripts\sync_client_verification.ps1 -Status
Get-ScheduledTaskInfo -TaskName 'CDR client verification sync'
```

Status: `logs/client-verification-sync/status.json`.

Log: `logs/client-verification-sync/worker.log`.

The status reports the current step, running flag, start/finish times in UTC, last successful run, source/destination row counts, and any error. Scheduler result `0` means success; `267009` means the task is currently running.

## Run or manage the schedule

```powershell
# Run a sync now
powershell.exe -NoProfile -File scripts\sync_client_verification.ps1

# Install/reinstall the two-hour schedule and start a run
powershell.exe -NoProfile -File scripts\install_client_verification_sync.ps1

# Stop future scheduled runs
Disable-ScheduledTask -TaskName 'CDR client verification sync'
```

Do not delete or rename the destination table while consumers use it. It is refreshed in place so its permissions and identity remain stable. The worker does not change SQL Server source data or verification statuses.
