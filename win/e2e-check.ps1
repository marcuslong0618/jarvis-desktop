<#
    Live end-to-end check of the Windows daemon on a throwaway home + port.

    Exercises, against a real uvicorn process (not TestClient):
      1. /health reports win32
      2. /pairing/network-candidates
      3. POST /pairing/qr  (bearer required)
      4. POST /pairing/claim without bearer
      5. replay of the same code -> 410
      6. audit.jsonl has no code / token
      7. a real read-only command run through generic_cli
      8. cancel while a slow child is running (process-tree kill)

    The two fake CLIs are generated here as `.cmd` shims because that is exactly how
    `npm i -g` lands a CLI on Windows; using `cmd.exe` directly would exit at once
    (it reads stdin) and the cancel step would have nothing to interrupt.
#>
param(
    # Optional: point the script at a checkout that is not the one it lives in.
    [string]$RepoRoot = ''
)
$ErrorActionPreference = 'Stop'
# Derive the layout root from this script's own location (<layout>\win\e2e-check.ps1)
# so the file carries no absolute path from whoever ran it last. `<layout>` is meant to
# be a directory holding `daemon/`, `web/` and `win/`: in the monorepo that is
# `<repo>/desktop`, in the standalone jarvis-desktop repo it is the repo root.
$Layout = if ($RepoRoot) { (Resolve-Path $RepoRoot).Path } else { Split-Path $PSScriptRoot -Parent }
if (-not (Test-Path (Join-Path $Layout 'daemon'))) {
    throw "no daemon/ under $Layout (pass -RepoRoot <dir containing daemon/, web/, win/>)"
}
$E2EHome = Join-Path $env:TEMP 'jarvis_win_e2e'
$Port = 17890
$Py = Join-Path $Layout 'daemon\.venv\Scripts\python.exe'

if (Test-Path $E2EHome) { Remove-Item $E2EHome -Recurse -Force }
New-Item -ItemType Directory -Force -Path $E2EHome | Out-Null

# ------------------------------------------------------------------ fake CLIs
$FastAgent = Join-Path $E2EHome 'echo-agent.cmd'
@'
@echo off
echo hello-from-e2e
echo second-line
exit /b 0
'@ | Set-Content -Path $FastAgent -Encoding ascii

$SlowAgent = Join-Path $E2EHome 'slow-agent.cmd'
@'
@echo off
echo slow-started
ping -n 60 127.0.0.1 >nul
echo slow-finished
exit /b 0
'@ | Set-Content -Path $SlowAgent -Encoding ascii

$env:JARVIS_DESKTOP_HOME = $E2EHome
$env:JARVIS_DESKTOP_PORT = "$Port"
$env:JARVIS_DESKTOP_BIND_HOST = '127.0.0.1'
$env:JARVIS_DESKTOP_LOG_LEVEL = 'warning'
$env:JARVIS_DESKTOP_GENERIC_ALLOWLIST = "$FastAgent,$SlowAgent"
Remove-Item Env:\JARVIS_DESKTOP_ALLOW_LAN -ErrorAction SilentlyContinue

$Out = Join-Path $E2EHome 'out.log'
$Err = Join-Path $E2EHome 'err.log'
$Proc = Start-Process -FilePath $Py -ArgumentList @('-m', 'app') -WorkingDirectory (Join-Path $Layout 'daemon') -WindowStyle Hidden -RedirectStandardOutput $Out -RedirectStandardError $Err -PassThru
Write-Host "daemon pid=$($Proc.Id)"

$Base = "http://127.0.0.1:$Port"
$ready = $false
for ($i = 0; $i -lt 80; $i++) {
    try { $h = Invoke-RestMethod -Uri "$Base/api/v1/health" -TimeoutSec 3; $ready = $true; break } catch { Start-Sleep -Milliseconds 300 }
}
if (-not $ready) { Write-Host 'DAEMON FAILED'; Get-Content $Err -Tail 30; exit 1 }

Write-Host ''
Write-Host '== 1. health =='
Write-Host "platform = $($h.platform) / $($h.platform_label) / runtime=$($h.runtime.platform)"
if ($h.platform -ne 'win32') { Write-Host 'PLATFORM WRONG'; exit 1 }

$token = (Get-Content (Join-Path $E2EHome 'token') -Raw).Trim()
$H = @{ Authorization = "Bearer $token" }

Write-Host ''
Write-Host '== 2. pairing/network-candidates =='
$c = Invoke-RestMethod -Uri "$Base/api/v1/pairing/network-candidates" -Headers $H
Write-Host ("ips = " + (($c.candidates | ForEach-Object { "$($_.ip)/$($_.kind)/$($_.recommended)" }) -join ', '))
Write-Host "lan_enabled = $($c.lan_enabled)  hint = $($c.hint)"

Write-Host ''
Write-Host '== 3. POST pairing/qr =='
$body = @{ host_ip = '192.168.1.10'; include_jme = $true; include_jkg = $true; include_bridge = $true; jme_url = 'http://127.0.0.1:8000' } | ConvertTo-Json
$qr = Invoke-RestMethod -Uri "$Base/api/v1/pairing/qr" -Method Post -Headers $H -ContentType 'application/json' -Body $body
Write-Host "pair_id=$($qr.pair_id) ttl=$($qr.ttl_seconds) expires_in=$($qr.expires_in)"
Write-Host "qr_uri prefix = $($qr.qr_uri.Substring(0, 24))..."
Write-Host "qr_svg starts = $($qr.qr_svg.Substring(0, 12)) len=$($qr.qr_svg.Length)"
Write-Host "preview.jme_url = $($qr.preview.jme_url)  (must be 192.168.1.10, not 127.0.0.1)"
Write-Host "preview.bridge_url = $($qr.preview.bridge_url)"
$code = ([regex]'code=([A-Za-z0-9_-]+)').Match($qr.qr_uri).Groups[1].Value
Write-Host "code length = $($code.Length)"
if ($code.Length -ne 32) { Write-Host 'CODE LENGTH WRONG'; exit 1 }
if ($qr.preview.jme_url -notlike 'http://192.168.1.10:*') { Write-Host 'LOOPBACK NOT REWRITTEN'; exit 1 }

Write-Host ''
Write-Host '== 4. POST pairing/claim (no bearer) =='
$claim = Invoke-RestMethod -Uri "$Base/api/v1/pairing/claim" -Method Post -ContentType 'application/json' -Body (@{ code = $code; client_name = 'E2E Phone' } | ConvertTo-Json)
Write-Host "version=$($claim.version) device=$($claim.device_name) platform=$($claim.platform)"
Write-Host ("services = " + (($claim.services.PSObject.Properties | ForEach-Object { "$($_.Name):$($_.Value.base_url)" }) -join ', '))

Write-Host ''
Write-Host '== 5. replay claim (expect 410/401) =='
try {
    Invoke-RestMethod -Uri "$Base/api/v1/pairing/claim" -Method Post -ContentType 'application/json' -Body (@{ code = $code } | ConvertTo-Json) | Out-Null
    Write-Host 'REPLAY ACCEPTED -- BUG'
    exit 1
} catch {
    $status = [int]$_.Exception.Response.StatusCode
    Write-Host "replay status = $status"
    if ($status -notin @(401, 410)) { Write-Host 'REPLAY STATUS WRONG'; exit 1 }
}

Write-Host ''
Write-Host '== 6. audit.jsonl (no code/token must appear) =='
$audit = Get-Content (Join-Path $E2EHome 'audit.jsonl') -Raw
Write-Host $audit.Trim()
$leaksCode = $audit.Contains($code)
$leaksToken = $audit.Contains($token)
Write-Host "contains code? $leaksCode   contains token? $leaksToken"
if ($leaksCode -or $leaksToken) { Write-Host 'AUDIT LEAK'; exit 1 }

Write-Host ''
Write-Host '== 7. real run of a read-only command =='
$ws = Join-Path $E2EHome 'ws'
New-Item -ItemType Directory -Force -Path $ws | Out-Null
$patch = @{ allowed_workspaces = @(@{ id = 'e2e'; name = 'E2E'; path = $ws; default_agent = 'generic_cli' }) } | ConvertTo-Json -Depth 5
$null = Invoke-RestMethod -Uri "$Base/api/v1/settings" -Method Put -Headers $H -ContentType 'application/json' -Body $patch

$apps = Invoke-RestMethod -Uri "$Base/api/v1/bridge/apps" -Headers $H
Write-Host "apps platform=$($apps.platform) available=$($apps.available_count)"
Write-Host ("  " + (($apps.apps | ForEach-Object { "$($_.name):$($_.status)" }) -join ', '))

$runBody = @{ workspace_id = 'e2e'; prompt = 'hello-from-e2e'; agent = 'generic_cli'; adapter_options = @{ binary = $FastAgent } } | ConvertTo-Json -Depth 5
$run = Invoke-RestMethod -Uri "$Base/api/v1/bridge/runs" -Method Post -Headers $H -ContentType 'application/json' -Body $runBody
Write-Host "run_id=$($run.run_id) status=$($run.status)"

$final = $null
for ($i = 0; $i -lt 80; $i++) {
    $snap = Invoke-RestMethod -Uri "$Base/api/v1/bridge/runs/$($run.run_id)" -Headers $H
    if ($snap.status -in @('completed', 'failed', 'cancelled')) { $final = $snap; break }
    Start-Sleep -Milliseconds 250
}
if ($null -eq $final) { Write-Host 'RUN DID NOT FINISH'; exit 1 }
Write-Host "final status=$($final.status) exit_code=$($final.exit_code) lines=$($final.line_count)"
$lines = ($final.events | Where-Object { $_.type -eq 'stdout' } | ForEach-Object { $_.data.line })
Write-Host ("  stdout = " + ($lines -join ' | '))
if ($final.status -ne 'completed' -or $final.exit_code -ne 0) { Write-Host 'RUN FAILED'; exit 1 }
if (($lines -join "`n") -notmatch 'hello-from-e2e') { Write-Host 'STDOUT MISSING'; exit 1 }

Write-Host ''
Write-Host '== 8. cancel a running child (process tree) =='
$slowBody = @{ workspace_id = 'e2e'; prompt = 'slow'; agent = 'generic_cli'; adapter_options = @{ binary = $SlowAgent } } | ConvertTo-Json -Depth 5
$slow = Invoke-RestMethod -Uri "$Base/api/v1/bridge/runs" -Method Post -Headers $H -ContentType 'application/json' -Body $slowBody
Write-Host "run_id=$($slow.run_id) status=$($slow.status)"

# Wait until the child has actually produced output; cancelling a queued run proves
# nothing about process-tree termination.
$running = $false
for ($i = 0; $i -lt 60; $i++) {
    $snap = Invoke-RestMethod -Uri "$Base/api/v1/bridge/runs/$($slow.run_id)" -Headers $H
    if ($snap.status -eq 'running' -and $snap.line_count -gt 0) { $running = $true; break }
    if ($snap.status -in @('completed', 'failed', 'cancelled')) { break }
    Start-Sleep -Milliseconds 250
}
Write-Host "observed running=$running status=$($snap.status) lines=$($snap.line_count)"
if (-not $running) { Write-Host 'SLOW RUN NEVER STARTED'; exit 1 }

$cancel = Invoke-RestMethod -Uri "$Base/api/v1/bridge/runs/$($slow.run_id)/cancel" -Method Post -Headers $H -ContentType 'application/json' -Body '{}'
Write-Host "cancel -> status=$($cancel.status) exit_code=$($cancel.exit_code) cancel_requested=$($cancel.cancel_requested)"

$settled = $null
for ($i = 0; $i -lt 80; $i++) {
    $snap = Invoke-RestMethod -Uri "$Base/api/v1/bridge/runs/$($slow.run_id)" -Headers $H
    if ($snap.status -in @('completed', 'failed', 'cancelled')) { $settled = $snap; break }
    Start-Sleep -Milliseconds 250
}
if ($null -eq $settled) { Write-Host 'CANCEL DID NOT SETTLE'; exit 1 }
Write-Host "settled=$($settled.status) exit=$($settled.exit_code)"
if ($settled.status -ne 'cancelled') { Write-Host 'CANCEL DID NOT CANCEL'; exit 1 }

Write-Host ''
Write-Host '== cleanup =='
Stop-Process -Id $Proc.Id -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400
Write-Host "daemon alive after stop? $([bool](Get-Process -Id $Proc.Id -ErrorAction SilentlyContinue))"
Write-Host 'E2E DONE'
