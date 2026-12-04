<#
.SYNOPSIS
    Jarvis Desktop V1 — stop the background daemon cleanly.

.DESCRIPTION
    Reads %USERPROFILE%\.jarvis-desktop\daemon.pid and asks that process (and its
    whole tree) to exit. Escalates to taskkill /T /F when it does not stop, then
    removes the pid file. Safe to run when nothing is running.

    A stale pid file is detected: the PID is only touched when its image name is
    the venv's python.exe, so a recycled PID cannot be killed by accident.

.PARAMETER Port
    Port used in the closing message. Defaults to `listen_port` from the daemon's
    config.json (the value start-win.ps1 last persisted), then $env:JARVIS_DESKTOP_PORT,
    then 7890. Pass an explicit value only when overriding that record.

.PARAMETER Force
    Skip the graceful phase (taskkill /T /F immediately).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\win\stop-win.ps1
#>
[CmdletBinding()]
param(
    [int]$Port = 0,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

function Say([string]$Message) { Write-Host "[jarvis] $Message" -ForegroundColor Cyan }
function Warn([string]$Message) { Write-Host "[jarvis] $Message" -ForegroundColor Yellow }

$JarvisHome = if ($env:JARVIS_DESKTOP_HOME) { $env:JARVIS_DESKTOP_HOME } else { Join-Path $env:USERPROFILE '.jarvis-desktop' }
$PidFile = Join-Path $JarvisHome 'daemon.pid'
$ConfigFile = Join-Path $JarvisHome 'config.json'

# The port is only used for the closing message, but printing the wrong one is
# confusing when the user started on a non-default port: it looks like the release
# failed. config.json records what start-win.ps1 actually bound.
if ($Port -le 0) {
    $Port = if ($env:JARVIS_DESKTOP_PORT) { [int]$env:JARVIS_DESKTOP_PORT } else { 7890 }
    if (Test-Path $ConfigFile) {
        try {
            $Persisted = (Get-Content $ConfigFile -Raw -ErrorAction Stop | ConvertFrom-Json).listen_port
            if ($Persisted) { $Port = [int]$Persisted }
        } catch {
            # Corrupt config: keep the env/default guess rather than failing the stop.
        }
    }
}

if (-not (Test-Path $PidFile)) {
    Warn "没有找到 $PidFile，守护进程可能未在运行。"
    exit 0
}

$Raw = (Get-Content $PidFile -Raw -ErrorAction SilentlyContinue)
if ($Raw) { $Raw = $Raw.Trim() }
if ($Raw -notmatch '^\d+$') {
    Warn 'pid 文件内容无效，已清理。'
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    exit 0
}

$PidValue = [int]$Raw
$Proc = Get-Process -Id $PidValue -ErrorAction SilentlyContinue
if (-not $Proc) {
    Warn "pid $PidValue 已不存在，清理 pid 文件。"
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    exit 0
}

# Guard against a stale/hijacked pid file: only stop a python process that runs the
# daemon (its command line names the module or the venv).
$CommandLine = ''
try {
    $CommandLine = (Get-CimInstance Win32_Process -Filter "ProcessId = $PidValue" -ErrorAction Stop).CommandLine
} catch {
    $CommandLine = ''
}
$LooksLikeDaemon = $Proc.ProcessName -like 'python*' -and ($CommandLine -match '-m\s+app' -or $CommandLine -match 'jarvis')
if (-not $LooksLikeDaemon) {
    Warn "pid $PidValue ($($Proc.ProcessName)) 不是 Jarvis 守护进程，拒绝终止，仅清理 pid 文件。"
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    exit 0
}

if (-not $Force) {
    Say "优雅停止守护进程（pid $PidValue）…"
    # CREATE_NEW_PROCESS_GROUP + no console handler means Ctrl-C is unavailable;
    # ask the process to close its main window instead, then escalate.
    try {
        $null = $Proc.CloseMainWindow()
    } catch {
        # Headless process: nothing to close, fall through to taskkill.
    }
    if (-not $Proc.WaitForExit(5000)) {
        Say '进程未在 5 秒内退出，改为终止进程树 …'
    }
}

$StillRunning = Get-Process -Id $PidValue -ErrorAction SilentlyContinue
if ($StillRunning -or $Force) {
    & taskkill /PID $PidValue /T /F 2>&1 | ForEach-Object { Write-Host "    $_" }
}

Start-Sleep -Milliseconds 300
if (Get-Process -Id $PidValue -ErrorAction SilentlyContinue) {
    Warn "pid $PidValue 仍在运行，请手动结束（任务管理器）。"
    exit 1
}

Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
Say "已停止。控制台地址已释放：http://127.0.0.1:$Port"
