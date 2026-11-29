# B:\UniversalIronHUD\scripts\Register_Supervisor.ps1
$Pythonw = "C:\Users\tatto\AppData\Local\Programs\Python\Python312\pythonw.exe"
$Script  = "B:\UniversalIronHUD\core\iron_gateway_core.py"
$Working = "B:\UniversalIronHUD"

$Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$Script`"" -WorkingDirectory $Working
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName "IronSupervisorCore" -Action $Action -Trigger $Trigger -Settings $Settings -Force
