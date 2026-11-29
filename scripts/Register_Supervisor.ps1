$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonCmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    $PythonCmd = Get-Command python.exe -ErrorAction Stop
}
$Pythonw = $PythonCmd.Source
$Script  = Join-Path $RepoRoot "core\iron_gateway_core.py"

$Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$Script`"" -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName "IronSupervisorCore" -Action $Action -Trigger $Trigger -Settings $Settings -Force
