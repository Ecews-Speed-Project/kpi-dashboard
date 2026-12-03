$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'sync_client_verification.ps1'
$taskName = 'CDR client verification sync'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`"" -WorkingDirectory (Split-Path $PSScriptRoot -Parent)
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddHours(2) -RepetitionInterval (New-TimeSpan -Hours 2)
# S4U permits unattended runs without saving the Windows password; PostgreSQL uses .env credentials.
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Every 2 hours: copy verification fields, state, facilityName, pepId, and datimCode from Speed.dbo.LineList (verificationSeenAt IS NOT NULL) to ecews.public.client_verification as a validated, atomic snapshot.' -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
Write-Output "Installed and started '$taskName' (every two hours, including while signed out)."
