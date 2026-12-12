# 开机（登录）自动批改：拉起 bsk daemon → 确保 Chrome 连着 → 常驻跑 watch.py
#
# 为什么要有这个脚本：bsk daemon 不能脱离父进程常驻（本机 Job Object 限制），
# 而"登录时自动跑"需要一个能同时活着的父进程。所以由它做父进程，daemon 和
# watch.py 都是它的子进程；它自己活着，链就活着。
#
# 由计划任务 xzp-autograde-watch 在登录时触发（见 scripts/install_autostart.ps1）。
# 日志落 C:\Users\27263\hw_local_work\xzp\logs\watch-<日期>.log，不进 git。

$ErrorActionPreference = "Continue"
$repo = "C:\Users\27263\Desktop\新作业批改"
$workDir = "C:\Users\27263\hw_local_work\xzp"
$logDir = Join-Path $workDir "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("watch-" + (Get-Date -Format "yyyy-MM-dd") + ".log")

function Write-Log([string]$message) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $message
    Add-Content -Path $log -Value $line -Encoding UTF8
    Write-Output $line
}

# 单实例：同一时间只允许一个自动批改进程，避免两份同时写分。
$lock = Join-Path $logDir "autostart.lock"
if (Test-Path $lock) {
    $other = Get-Content $lock -ErrorAction SilentlyContinue
    if ($other -and (Get-Process -Id $other -ErrorAction SilentlyContinue)) {
        Write-Log "已有自动批改进程在跑（pid=$other），本次退出"
        exit 0
    }
}
Set-Content -Path $lock -Value $PID -Encoding UTF8

$env:BSK_AUTO_START = "0"
$env:PYTHONIOENCODING = "utf-8"
# 让 python 的中文按 UTF-8 进管道，否则日志里会是乱码。
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch { }

$py = "C:\Users\27263\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"

function Test-BskDaemon {
    try {
        $null = & bsk status --json 2>$null
        return $LASTEXITCODE -eq 0
    } catch { return $false }
}

function Test-BrowserConnected {
    try {
        $raw = & bsk browsers --json 2>$null | Out-String
        return ($raw.Trim() -match 'instance_id')
    } catch { return $false }
}

function Stop-StaleWatchers {
    # 任务被结束或上次崩溃可能留下孤儿 watch.py，先清掉，避免两份同时判分写分。
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*scripts\watch.py*" } |
        ForEach-Object {
            Write-Log "清理遗留的 watch.py（pid=$($_.ProcessId)）"
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
}

Write-Log "=== 自动批改启动（pid=$PID）==="
Stop-StaleWatchers

while ($true) {
    # 1) daemon：没有就以本进程为父进程拉起来
    if (-not (Test-BskDaemon)) {
        Write-Log "bsk daemon 未运行，拉起"
        Start-Process -FilePath "bsk" -ArgumentList "daemon", "start", "--foreground" `
            -WindowStyle Hidden
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Seconds 2
            if (Test-BskDaemon) { break }
        }
    }
    if (-not (Test-BskDaemon)) {
        Write-Log "daemon 仍不可用，60 秒后重试"
        Start-Sleep -Seconds 60
        continue
    }

    # daemon 空闲十分钟会自己退出；判分一次要几分钟，期间没有 bsk 调用，
    # 所以每 3 分钟戳一下，别让它在判分途中死掉。
    if (-not (Get-Job -Name "bsk-keepalive" -ErrorAction SilentlyContinue)) {
        Start-Job -Name "bsk-keepalive" -ScriptBlock {
            $env:BSK_AUTO_START = "0"
            while ($true) {
                & bsk status --json *> $null
                Start-Sleep -Seconds 180
            }
        } | Out-Null
    }

    # 2) 浏览器：没开就开默认配置（教师账号登录态在 profile 里）
    if (-not (Get-Process chrome -ErrorAction SilentlyContinue)) {
        Write-Log "Chrome 未运行，启动默认配置"
        Start-Process -FilePath $chrome -ArgumentList "about:blank"
    }

    # 3) 等扩展连上；连不上（通常是需要重新登录或扩展被停用）就明确记一笔
    if (-not (Test-BrowserConnected)) {
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Seconds 2
            if (Test-BrowserConnected) { break }
        }
    }
    if (-not (Test-BrowserConnected)) {
        Write-Log "浏览器扩展未连上：请确认 Chrome 已开、扩展启用、教师账号仍是登录状态。10 分钟后重试"
        Start-Sleep -Seconds 600
        continue
    }

    # 4) 跑监听；退出码 2 = 登录态失效，3 = daemon 掉了
    Write-Log "启动 watch.py"
    Push-Location $repo
    & $py "scripts\watch.py" --interval 120 --max-per-cycle 5 2>&1 |
        ForEach-Object { Add-Content -Path $log -Value ("    " + $_) -Encoding UTF8 }
    $code = $LASTEXITCODE
    Pop-Location
    Write-Log "watch.py 退出，code=$code"

    if ($code -eq 2) {
        Write-Log "登录态失效：请重新登录教师账号后重启本任务。30 分钟后自动重试"
        Start-Sleep -Seconds 1800
    } elseif ($code -eq 3) {
        Write-Log "daemon 掉了，重建后立刻重试"
        Start-Sleep -Seconds 15
    } else {
        Start-Sleep -Seconds 60
    }
}
