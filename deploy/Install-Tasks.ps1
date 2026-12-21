# Preview by default. Invoke -Install on the dedicated host under an authorized administrator.
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidatePattern('^[^\\\s]+\\[^\\\s]+\$$')][string]$Account,
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$ServiceFile,
    [Parameter(Mandatory)][string]$DataDir,
    [Parameter(Mandatory)][string]$Destination,
    [Parameter(Mandatory)][string]$PgBin,
    [switch]$Install
)
$ErrorActionPreference = 'Stop'
$root = (Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$runner = (Get-Item -LiteralPath (Join-Path $root 'server_task.py')).FullName
$Python = (Get-Item -LiteralPath $Python).FullName
$ServiceFile = (Get-Item -LiteralPath $ServiceFile).FullName
$DataDir = (Get-Item -LiteralPath $DataDir).FullName
$Destination = (Get-Item -LiteralPath $Destination).FullName
$PgBin = (Get-Item -LiteralPath $PgBin).FullName
$common = @('--service-file', $ServiceFile, '--data-dir', $DataDir, '--destination', $Destination, '--pg-bin', $PgBin)
& $Python -B $runner check @common
if ($LASTEXITCODE -ne 0) { throw 'Sitefile server preflight failed. No tasks installed.' }
$jobs = [ordered]@{'Sitefile-Worker'='worker'; 'Sitefile-Backup'='backup'; 'Sitefile-Health'='health'}
Write-Output "Startup worker, daily 02:00 backup and five-minute health probe under $Account"
if (-not $Install) { Write-Output 'Preview only. Use -Install to register these tasks.'; return }
if (-not $PSCmdlet.ShouldProcess($env:COMPUTERNAME, 'Register Sitefile scheduled tasks')) { return }
$existing = Get-ScheduledTask -TaskPath '\'
foreach ($name in $jobs.Keys) {
    if ($existing.TaskName -contains $name) { throw "Existing task $name. Review it before installing." }
}
$principal = New-ScheduledTaskPrincipal -UserId $Account -LogonType Password -RunLevel Limited
foreach ($name in $jobs.Keys) {
    $job = $jobs[$name]
    $arguments = @('-B', $runner, $job) + $common
    $quoted = ($arguments | ForEach-Object { '"' + ($_ -replace '(\\+)$','$1$1') + '"' }) -join ' '
    $action = New-ScheduledTaskAction -Execute $Python -Argument $quoted -WorkingDirectory $root
    $options = @{MultipleInstances='IgnoreNew'; StartWhenAvailable=$true}
    switch ($job) {
        worker {
            $trigger = @((New-ScheduledTaskTrigger -AtStartup),
                         (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)))
            $options.ExecutionTimeLimit = [TimeSpan]::Zero
            $options.RestartCount = 5
            $options.RestartInterval = New-TimeSpan -Minutes 1
        }
        backup {
            $trigger = New-ScheduledTaskTrigger -Daily -At '02:00'
            $options.ExecutionTimeLimit = New-TimeSpan -Hours 18
            $options.RestartCount = 2
            $options.RestartInterval = New-TimeSpan -Minutes 30
        }
        health {
            $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5)
            $options.ExecutionTimeLimit = New-TimeSpan -Minutes 3
        }
    }
    $settings = New-ScheduledTaskSettingsSet @options
    Register-ScheduledTask -TaskName $name -Principal $principal -Action $action -Trigger $trigger -Settings $settings
}
