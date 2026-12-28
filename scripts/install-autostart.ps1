# Runs the analyst in the background after every log-on (Windows Task Scheduler).
#
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
#
# - no console window (pythonw.exe), log in data\analyst.log;
# - checked every minute: started again if it has stopped, never started twice;
# - no time limit and no battery restrictions.
# Remove it with scripts\uninstall-autostart.ps1.

$ErrorActionPreference = "Stop"
$TaskName = "AIMarketAnalyst"
$Project = Split-Path -Parent $PSScriptRoot
$Pythonw = Join-Path $Project ".venv\Scripts\pythonw.exe"

if (-not (Test-Path $Pythonw)) {
    throw "Not found: $Pythonw. Create the venv first (see README.md)."
}
if (-not (Test-Path (Join-Path $Project ".env"))) {
    throw "Not found: .env in $Project."
}

$action = New-ScheduledTaskAction -Execute $Pythonw `
    -Argument "-m analyst run --log-file data\analyst.log" -WorkingDirectory $Project
# The second trigger repeats every minute; IgnoreNew makes it a no-op while the task is running.
$triggers = @(
    (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME),
    (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1))
)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Settings $settings `
    -Principal $principal -Description "AI market analyst: Telegram competitor monitoring" -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "Task '$TaskName' installed and started."
Write-Host "Watch the log:  Get-Content `"$Project\data\analyst.log`" -Tail 30 -Wait -Encoding UTF8"
