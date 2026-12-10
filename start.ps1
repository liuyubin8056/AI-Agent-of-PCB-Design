<#
.SYNOPSIS
  One-click launcher for the KiCad-PCB-Agent web app (backend + built-in frontend).

.DESCRIPTION
  Checks Python, the .env API key and the KiCad toolchain, picks a free port,
  starts the FastAPI-free stdlib web server and opens the browser.
  The frontend is the static single page served by the same backend, so one
  process serves both; this script is the "start everything" entry point.

.PARAMETER Port
  Preferred port, default 8765.  If busy the next free port is used unless
  -Reload is given (then the stale listener is stopped first).

.PARAMETER NoBrowser
  Do not open the browser.

.PARAMETER SkipDoctor
  Skip the environment self-check.

.PARAMETER SmokeTest
  Start, wait for health, print the result, stop and exit (for CI / sanity).

.PARAMETER Reload
  Kill whatever listens on the chosen port before starting.
#>
[CmdletBinding()]
param(
    [int]$Port = 8765,
    [switch]$NoBrowser,
    [switch]$SkipDoctor,
    [switch]$SmokeTest,
    [switch]$Reload
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "[ok] $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "[!!] $Text" -ForegroundColor Yellow }
function Fail([string]$Text) {
    Write-Host "[error] $Text" -ForegroundColor Red
    if (-not $SmokeTest) { Read-Host "Press Enter to close" | Out-Null }
    exit 1
}

# ---------------------------------------------------------------- python
Write-Step "Locate Python"
$Python = $null
foreach ($candidate in @("python", "py")) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) { $Python = $candidate; break }
}
if (-not $Python) { Fail "Python not found in PATH. Install Python 3.10+ and retry." }
$pyArgs = @()
if ($Python -eq "py") { $pyArgs = @("-3") }
$version = & $Python @pyArgs --version 2>&1
Write-Ok "$version ($Python)"
if ($version -match "Python (\d+)\.(\d+)") {
    if ([int]$Matches[1] -lt 3 -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -lt 10)) {
        Fail "Python 3.10+ required, got $version"
    }
}

# ---------------------------------------------------------------- env
$env:PYTHONPATH = Join-Path $Root "src"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUNBUFFERED = "1"

$DotEnv = Join-Path $Root ".env"
if (-not (Test-Path $DotEnv)) {
    $Example = Join-Path $Root ".env.example"
    if (Test-Path $Example) {
        Copy-Item $Example $DotEnv
        Write-Warn ".env was missing; created it from .env.example."
        Write-Warn "Open $DotEnv and fill LLM_API_KEY, then run this script again."
    } else {
        Fail ".env not found and no .env.example to copy."
    }
    if (-not $SmokeTest) { Start-Process notepad.exe $DotEnv | Out-Null }
    exit 1
}
Write-Ok ".env found"

# ---------------------------------------------------------------- doctor
if (-not $SkipDoctor) {
    Write-Step "Environment self-check (doctor)"
    $doctorOut = & $Python @pyArgs -m kicad_pcb_agent.cli doctor 2>&1 | Out-String
    Write-Host $doctorOut.TrimEnd()
    if ($doctorOut -match "missing") {
        Fail "doctor reports missing pieces (see above). Fix them or run with -SkipDoctor."
    }
    Write-Ok "doctor passed"
} else {
    Write-Warn "doctor skipped"
}

# ---------------------------------------------------------------- port
function Test-PortFree([int]$P) {
    $listener = $null
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $P)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) { $listener.Stop() }
    }
}

function Stop-PortOwner([int]$P) {
    try {
        $conn = Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction Stop | Select-Object -First 1
        if ($conn) {
            Stop-Process -Id $conn.OwningProcess -Force -ErrorAction Stop
            Start-Sleep -Milliseconds 400
            Write-Ok "stopped stale listener on port $P (pid $($conn.OwningProcess))"
        }
    } catch {
        Write-Warn "could not stop the listener on port $P (try running as administrator)"
    }
}

Write-Step "Pick a port"
if (-not (Test-PortFree $Port)) {
    if ($Reload) {
        Stop-PortOwner $Port
    }
    if (-not (Test-PortFree $Port)) {
        $fallback = $null
        foreach ($p in ($Port + 1)..($Port + 20)) {
            if (Test-PortFree $p) { $fallback = $p; break }
        }
        if (-not $fallback) { Fail "No free port in $Port..$($Port + 20)." }
        Write-Warn "port $Port busy, using $fallback"
        $Port = $fallback
    }
}
Write-Ok "port $Port is free"

$BaseUrl = "http://127.0.0.1:$Port"

# ---------------------------------------------------------------- start
Write-Step "Start KiCad-PCB-Agent (backend + frontend on one process)"
$serverArgs = @()
$serverArgs += $pyArgs
$serverArgs += @("-m", "kicad_pcb_agent.cli", "web", "--host", "127.0.0.1", "--port", "$Port", "--no-browser")
$proc = Start-Process -FilePath $Python -ArgumentList $serverArgs -NoNewWindow -PassThru -WorkingDirectory $Root

$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if ($proc.HasExited) { break }
    try {
        $resp = Invoke-WebRequest -Uri "$BaseUrl/api/runs" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) { $healthy = $true; break }
    } catch { }
}

if (-not $healthy) {
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    Fail "server did not become healthy at $BaseUrl. Check the log above."
}
Write-Ok "server healthy: $BaseUrl"

if (-not $NoBrowser) {
    Start-Process $BaseUrl | Out-Null
    Write-Ok "browser opened"
}

if ($SmokeTest) {
    Write-Host ""
    Write-Host "smoke test passed: $BaseUrl/api/runs -> 200" -ForegroundColor Green
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    exit 0
}

Write-Host ""
Write-Host "KiCad-PCB-Agent is running" -ForegroundColor Green
Write-Host "  web    : $BaseUrl" -ForegroundColor Gray
Write-Host "  runs   : $BaseUrl/runs/" -ForegroundColor Gray
Write-Host "  stop   : Ctrl+C or close this window" -ForegroundColor Gray
Write-Host ""

try {
    Wait-Process -Id $proc.Id
} finally {
    if (-not $proc.HasExited) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host "KiCad-PCB-Agent stopped." -ForegroundColor Yellow
}
