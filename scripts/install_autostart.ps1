# 注册/卸载「登录时自动批改」计划任务。
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1          # 注册
#   powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Remove  # 卸载
#
# 触发条件是「当前用户登录」（不是开机瞬间）：教师账号的 Chrome 登录态存在于用户会话里，
# 没登录就没有浏览器可用。任务以当前用户身份、普通权限运行，不需要管理员。
# 触发后由 scripts\autostart_watch.ps1 负责拉 daemon、开 Chrome、跑 watch.py 并在崩溃后重来。

param([switch]$Remove)

$ErrorActionPreference = "Stop"
$taskName = "xzp-autograde-watch"
$script = Join-Path $PSScriptRoot "autostart_watch.ps1"

if ($Remove) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        "已删除计划任务 $taskName"
    } else {
        "没有计划任务 $taskName"
    }
    exit 0
}

if (-not (Test-Path $script)) { throw "找不到启动脚本：$script" }

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $script + '"')
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) `
    -StartWhenAvailable

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Description "学习通《计算机网络》作业自动批改：登录后拉起 bsk daemon 与监听器" `
    -Force | Out-Null

$info = Get-ScheduledTask -TaskName $taskName
$state = (Get-ScheduledTaskInfo -TaskName $taskName).LastTaskResult
"已注册计划任务：$($info.TaskName)"
"  触发：当前用户登录时（$env:USERNAME）"
"  动作：powershell -File `"$script`""
"  上次运行结果：$state"
