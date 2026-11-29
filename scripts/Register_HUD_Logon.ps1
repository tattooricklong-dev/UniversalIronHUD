$Action = New-ScheduledTaskAction `
    -Execute "cmd.exe" `
    -Argument "/c `"`"B:\UniversalIronHUD\Launch_HUD.bat`"`"" `
    -WorkingDirectory "B:\UniversalIronHUD"

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable

Register-ScheduledTask `
    -TaskName "UniversalIronHUD_AutoLaunch" `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Force
