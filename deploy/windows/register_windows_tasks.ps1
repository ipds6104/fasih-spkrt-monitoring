# Jalankan di PowerShell (Run as Administrator) pada PC Windows untuk setup Task Scheduler Mode 1 PC
param(
    [string]$RepoDir = (Resolve-Path "$PSScriptRoot\..\..").Path,
    [string]$PythonBin = "python.exe"
)

$ErrorActionPreference = "Stop"

# 1. Sync harian 05:30 WIB + auto-retry 06:00, 06:30, 07:00
$triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "05:30"),
    (New-ScheduledTaskTrigger -Daily -At "06:00"),
    (New-ScheduledTaskTrigger -Daily -At "06:30"),
    (New-ScheduledTaskTrigger -Daily -At "07:00")
)
$syncAction = New-ScheduledTaskAction -Execute $PythonBin -Argument "`"$RepoDir\sync_headless.py`" --if-needed" -WorkingDirectory $RepoDir
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -WakeToRun
Register-ScheduledTask -TaskName "FASIH_VPKRT27_DailySync" -Action $syncAction -Trigger $triggers -Settings $settings -Force | Out-Null

# 2. Keepalive tiap 2 jam
$kaTrigger = New-ScheduledTaskTrigger -Once -At "00:00" -RepetitionInterval (New-TimeSpan -Hours 2) -RepetitionDuration (New-TimeSpan -Days 10)
$kaAction = New-ScheduledTaskAction -Execute $PythonBin -Argument "`"$RepoDir\sync_headless.py`" --keepalive" -WorkingDirectory $RepoDir
Register-ScheduledTask -TaskName "FASIH_VPKRT27_Keepalive" -Action $kaAction -Trigger $kaTrigger -Settings $settings -Force | Out-Null

Write-Host "Task Scheduler berhasil didaftarkan:"
Get-ScheduledTask -TaskName "FASIH_VPKRT27_*" | Select-Object TaskName,State | Format-Table -AutoSize
