$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'auto_sync_live.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`"" -WorkingDirectory (Split-Path $PSScriptRoot -Parent)
$timer = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
$login = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'KPI dashboard live sync' -Action $action -Trigger @($timer, $login) -Principal $principal -Settings $settings -Description 'Fetch origin/live every 15 minutes and at sign-in; publish changed dashboard files to the Docker bind mount.' -Force | Out-Null
Start-ScheduledTask -TaskName 'KPI dashboard live sync'
Write-Output 'Installed and started KPI dashboard live sync (every 15 minutes and at sign-in).'
