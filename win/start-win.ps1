<#
.SYNOPSIS
    Jarvis Desktop V1 — one-command start for Windows.

.DESCRIPTION
    Checks Python/Node, creates or reuses <layout>\daemon\.venv, builds
    <layout>\web\dist on demand, then starts the daemon in the background bound to
    0.0.0.0 so a phone on the same Wi-Fi can pair over QR. Prints the LAN URL,
    the bearer token and the firewall hint, and opens the console.

    Everything the daemon writes lives in %USERPROFILE%\.jarvis-desktop and never
    inside the repository.

.PARAMETER Port
    Listen port. Default 7890.

.PARAMETER BindHost
    Listen address. Default 0.0.0.0 (LAN + phone pairing). Use 127.0.0.1 to keep
    the console local-only; QR pairing then requires a Tailscale/other route.

.PARAMETER Rebuild
    Force a fresh `npm run build` even when dist\index.html already exists.

.PARAMETER Foreground
    Run in this console instead of backgrounding (Ctrl-C stops it).

.PARAMETER NoOpen
    Do not open the default browser.

.PARAMETER Python
    Python launcher to use. Default: auto-detect py -3, then python.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\win\start-win.ps1

    The path above is relative to the layout root: the repo root in the standalone
    checkout, and `desktop\` in the monorepo. The script itself resolves everything
    from $PSScriptRoot, so either invocation works.

.EXAMPLE
    .\start-win.ps1 -Port 17890 -Rebuild -Foreground
#>
[CmdletBinding()]
param(
    [int]$Port = $(if ($env:JARVIS_DESKTOP_PORT) { [int]$env:JARVIS_DESKTOP_PORT } else { 7890 }),
    [string]$BindHost = $(if ($env:JARVIS_DESKTOP_BIND_HOST) { $env:JARVIS_DESKTOP_BIND_HOST } else { '0.0.0.0' }),
    [switch]$Rebuild,
    [switch]$Foreground,
    [switch]$NoOpen,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# ------------------------------------------------------------------ presentation
function Say([string]$Message) { Write-Host "[jarvis] $Message" -ForegroundColor Cyan }
function Warn([string]$Message) { Write-Host "[jarvis] $Message" -ForegroundColor Yellow }
function Die([string]$Message) { Write-Host "[jarvis] $Message" -ForegroundColor Red; exit 1 }

# ----------------------------------------------------------------------- layout
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DesktopDir = Split-Path -Parent $ScriptDir
$DaemonDir = Join-Path $DesktopDir 'daemon'
$WebDir = Join-Path $DesktopDir 'web'
$JarvisHome = if ($env:JARVIS_DESKTOP_HOME) { $env:JARVIS_DESKTOP_HOME } else { Join-Path $env:USERPROFILE '.jarvis-desktop' }
$PidFile = Join-Path $JarvisHome 'daemon.pid'
$LogFile = Join-Path $JarvisHome 'daemon.log'
$VenvDir = Join-Path $DaemonDir '.venv'
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'

if (-not (Test-Path $DaemonDir)) { Die "找不到 $DaemonDir（请在仓库内运行本脚本）" }
if (-not (Test-Path $JarvisHome)) { New-Item -ItemType Directory -Force -Path $JarvisHome | Out-Null }

# --------------------------------------------------------------- python detect
function Resolve-Python {
    param([string]$Explicit)
    if ($Explicit) {
        $cmd = Get-Command $Explicit -ErrorAction SilentlyContinue
        if (-not $cmd) { Die "找不到指定的 Python: $Explicit" }
        return @{ File = $cmd.Source; Args = @() }
    }
    $py = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($py) { return @{ File = $py.Source; Args = @('-3') } }
    $python = Get-Command 'python' -ErrorAction SilentlyContinue
    if ($python) { return @{ File = $python.Source; Args = @() } }
    $python3 = Get-Command 'python3' -ErrorAction SilentlyContinue
    if ($python3) { return @{ File = $python3.Source; Args = @() } }
    Die '未找到 Python。请安装 Python 3.9+（https://www.python.org/downloads/windows/，勾选 Add to PATH）。'
}

$Py = Resolve-Python -Explicit $Python
# Windows PowerShell 5.1 strips inner double quotes when it builds a native command
# line, so any `-c` snippet containing them arrives mangled ("print(%d.%d.%d ...)" ->
# `print(%d.%d.%d ...)`, SyntaxError). This form is quote-free and yields `3.13.17`.
$PyVersion = & $Py.File @($Py.Args + @('-c', 'import sys;print(sys.version.split()[0])')) 2>&1
if ($LASTEXITCODE -ne 0) { Die "Python 无法运行: $PyVersion" }
$Parts = ($PyVersion -split '\.') | ForEach-Object { [int]$_ }
if ($Parts[0] -lt 3 -or ($Parts[0] -eq 3 -and $Parts[1] -lt 9)) {
    Die "需要 Python 3.9 或更高版本，当前 $PyVersion"
}
Say "Python: $PyVersion ($(Split-Path -Leaf $Py.File))"

# -------------------------------------------------------------- already running
if (Test-Path $PidFile) {
    $Existing = (Get-Content $PidFile -Raw -ErrorAction SilentlyContinue)
    if ($Existing) { $Existing = $Existing.Trim() }
    if ($Existing -match '^\d+$') {
        $Alive = Get-Process -Id ([int]$Existing) -ErrorAction SilentlyContinue
        if ($Alive) {
            $Url = "http://127.0.0.1:$Port"
            Say "守护进程已在运行（pid $Existing）：$Url"
            if (-not $NoOpen) { Start-Process $Url }
            exit 0
        }
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

# No relative-prefix juggling here: the layout differs between the monorepo
# (`<repo>/desktop/daemon`) and the standalone repo (`<repo>/daemon`), and
# `[IO.Path]::GetRelativePath` is .NET Core only (Windows PowerShell 5.1 runs on .NET
# Framework and throws MethodNotFound). Absolute paths are always correct and can be
# copy-pasted straight into a terminal.

# ------------------------------------------------------------------- venv setup
if (-not (Test-Path $VenvPy)) {
    Say "创建 Python 虚拟环境 $VenvDir …"
    & $Py.File @($Py.Args + @('-m', 'venv', $VenvDir))
    if ($LASTEXITCODE -ne 0) { Die '虚拟环境创建失败（检查磁盘空间与杀毒软件拦截）' }
}

$ProbeDeps = 'import fastapi, uvicorn, segno'
& $VenvPy -c $ProbeDeps 2>$null
if ($LASTEXITCODE -ne 0) {
    Say "安装守护进程依赖（首次约 20-60 秒）…"
    & $VenvPy -m pip install --upgrade pip --quiet --disable-pip-version-check
    & $VenvPy -m pip install -r (Join-Path $DaemonDir 'requirements.txt') --quiet --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { Die "依赖安装失败。可手动重试：$VenvPy -m pip install -r (Join-Path $DaemonDir 'requirements.txt')" }
}

& $VenvPy -c 'import cryptography' 2>$null
if ($LASTEXITCODE -ne 0) {
    Warn 'cryptography 缺失：API Key 将退化为 plain:v0 标记存储，建议补装 requirements.txt'
}

# -------------------------------------------------------------------- web build
$DistIndex = Join-Path $WebDir 'dist\index.html'
$NeedBuild = $Rebuild -or (-not (Test-Path $DistIndex))
if ($NeedBuild) {
    $Npm = Get-Command 'npm' -ErrorAction SilentlyContinue
    if (-not $Npm) {
        Warn "未安装 Node.js/npm，跳过前端构建。API 仍可用，但控制台需要先构建 $(Join-Path $WebDir 'dist')。"
    } else {
        Say '构建控制台前端（首次约 20-60 秒）…'
        Push-Location $WebDir
        try {
            if (-not (Test-Path (Join-Path $WebDir 'node_modules'))) {
                & npm install --no-audit --no-fund
                if ($LASTEXITCODE -ne 0) { Die 'npm install 失败' }
            }
            & npm run build
            if ($LASTEXITCODE -ne 0) { Die 'npm run build 失败' }
        } finally {
            Pop-Location
        }
        Say "前端构建完成：$(Join-Path $WebDir 'dist')"
    }
} else {
    Say "复用已构建的前端产物 $(Join-Path $WebDir 'dist')"
}

# ---------------------------------------------------------------- environment
# The daemon refuses 0.0.0.0 unless this opt-in is set: a phone has to reach it
# to redeem the one-shot pairing code, and nothing else should widen the bind.
$env:JARVIS_DESKTOP_HOME = $JarvisHome
$env:JARVIS_DESKTOP_PORT = "$Port"
$env:JARVIS_DESKTOP_BIND_HOST = $BindHost
$env:JARVIS_DESKTOP_LOG_LEVEL = if ($env:JARVIS_DESKTOP_LOG_LEVEL) { $env:JARVIS_DESKTOP_LOG_LEVEL } else { 'info' }
if ($BindHost -ne '127.0.0.1' -and $BindHost -ne 'localhost' -and $BindHost -ne '::1') {
    $env:JARVIS_DESKTOP_ALLOW_LAN = '1'
} else {
    Remove-Item Env:\JARVIS_DESKTOP_ALLOW_LAN -ErrorAction SilentlyContinue
}
# Persist the bind choice into config.json so a later manual `python -m app` uses it.
& $VenvPy -c @"
import json, os
from pathlib import Path
home = Path(os.environ['JARVIS_DESKTOP_HOME'])
cfg_path = home / 'config.json'
cfg = json.loads(cfg_path.read_text(encoding='utf-8')) if cfg_path.is_file() else {}
cfg['listen_host'] = os.environ.get('JARVIS_DESKTOP_BIND_HOST', '127.0.0.1')
cfg['listen_port'] = int(os.environ['JARVIS_DESKTOP_PORT'])
cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
"@ 2>$null

# ------------------------------------------------------------------ run modes
function Wait-ForHealth {
    param([int]$Port, [int]$Attempts = 60)
    $url = "http://127.0.0.1:$Port/api/v1/health"
    for ($i = 0; $i -lt $Attempts; $i++) {
        try {
            $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
            if ($response.StatusCode -eq 200) { return $true }
        } catch {
            Start-Sleep -Milliseconds 250
        }
    }
    return $false
}

if ($Foreground) {
    Say "前台启动守护进程：http://${BindHost}:$Port"
    Push-Location $DaemonDir
    try {
        & $VenvPy -m app
    } finally {
        Pop-Location
    }
    exit $LASTEXITCODE
}

Say '后台启动守护进程 …'
$StdOut = Join-Path $JarvisHome 'daemon.out.log'
$StdErr = Join-Path $JarvisHome 'daemon.err.log'
$Proc = Start-Process -FilePath $VenvPy `
    -ArgumentList @('-m', 'app') `
    -WorkingDirectory $DaemonDir `
    -WindowStyle Hidden `
    -RedirectStandardOutput $StdOut `
    -RedirectStandardError $StdErr `
    -PassThru
$Proc.Id | Out-File -FilePath $PidFile -Encoding ascii -NoNewline
Set-Content -Path $LogFile -Value '' -ErrorAction SilentlyContinue
Add-Content -Path $LogFile -Value "# started $(Get-Date -Format o) pid=$($Proc.Id) host=$BindHost port=$Port" -ErrorAction SilentlyContinue

if (-not (Wait-ForHealth -Port $Port)) {
    Warn "守护进程未在 15 秒内就绪，最近日志："
    if (Test-Path $StdErr) { Get-Content $StdErr -Tail 20 | ForEach-Object { Write-Host "    $_" } }
    if (Test-Path $LogFile) { Get-Content $LogFile -Tail 20 | ForEach-Object { Write-Host "    $_" } }
    Die '启动失败。可尝试前台运行排查：.\start-win.ps1 -Foreground'
}

$TokenPath = Join-Path $JarvisHome 'token'
$Token = if (Test-Path $TokenPath) { (Get-Content $TokenPath -Raw).Trim() } else { '' }
$LocalUrl = "http://127.0.0.1:$Port"

Say "守护进程已就绪：$LocalUrl"

# ------------------------------------------------------------------- LAN address print
# The daemon already owns this decision in `daemon/app/services/netinfo.py`, and it does
# it better than a local reimplementation: RFC 2544 (198.18.0.0/15, which Clash/TUN hands
# out as a default-route address), APIPA, multicast and reserved ranges are all filtered,
# and Tailscale is matched by its real 100.64.0.0/10 prefix instead of "starts with 100.",
# which would also catch 100.0.x hosts. Ask the daemon instead of guessing twice.
if ($BindHost -ne '127.0.0.1' -and $BindHost -ne 'localhost' -and $BindHost -ne '::1') {
    $Candidates = @()
    $Hint = ''
    try {
        $Headers = @{ Authorization = "Bearer $Token" }
        $Net = Invoke-RestMethod -Uri "$LocalUrl/api/v1/pairing/network-candidates" -Headers $Headers -TimeoutSec 10
        $Candidates = @($Net.candidates)
        $Hint = [string]$Net.hint
    } catch {
        # Never block startup on the pretty-print step: the daemon is already healthy.
        Warn "无法读取网络地址候选：$($_.Exception.Message)"
    }

    if ($Candidates.Count -gt 0) {
        Say '手机扫码可用地址（同一 Wi-Fi 优先选「局域网」）：'
        foreach ($item in $Candidates) {
            $mark = if ($item.recommended) { '  ← 推荐' } else { '' }
            Write-Host "    $($item.base_url)    ($($item.label))$mark" -ForegroundColor Green
        }
    } else {
        # Do not fail silently: if every adapter was filtered out, the user needs to know
        # why there is no address to scan, and what to do about it.
        if ($Hint) { Warn $Hint } else { Warn '未探测到手机可达的 IPv4 地址。若本机只有虚拟网卡（Clash/TUN、WSL、Hyper-V），请手动填写真实局域网 IP，或先用 Tailscale 组网。' }
    }
    if ($Hint -and $Candidates.Count -gt 0) { Write-Host "    $Hint" -ForegroundColor DarkGray }
    Write-Host ''
    Warn '首次使用请在「以管理员身份运行的 PowerShell」执行下面一行，放行防火墙（仅当前端口）：'
    Write-Host "    New-NetFirewallRule -DisplayName 'Jarvis Desktop $Port' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow" -ForegroundColor White
}

if ($Token) {
    Say "控制台令牌（也保存在 $TokenPath）："
    Write-Host "    $Token" -ForegroundColor White
}
Say "健康检查：Invoke-RestMethod $LocalUrl/api/v1/health"

if (-not $NoOpen) { Start-Process $LocalUrl }
