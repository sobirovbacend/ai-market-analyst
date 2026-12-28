# Stops the background analyst and removes its Task Scheduler task.
#
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall-autostart.ps1

$TaskName = "AIMarketAnalyst"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    # Disabled first, so the every-minute trigger cannot start it again meanwhile.
    Disable-ScheduledTask -TaskName $TaskName | Out-Null
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Task '$TaskName' stopped and removed."
} else {
    Write-Host "Task '$TaskName' is not installed."
}
