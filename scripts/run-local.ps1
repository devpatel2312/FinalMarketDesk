<#
  Run Market Desk on this PC (Windows). From the project folder:

      .\scripts\run-local.ps1              # normal: http://127.0.0.1:8000
      .\scripts\run-local.ps1 -Mobile      # also reachable from your phone on the same Wi-Fi
      .\scripts\run-local.ps1 -Mock        # synthetic data, no Nubra login (UI work, weekends)
      .\scripts\run-local.ps1 -Build       # force a rebuild of the web interface first
      .\scripts\run-local.ps1 -Port 8001   # another port

  What it does: checks Python packages and .env, rebuilds the web interface when files in
  web/src changed (or -Build), then starts the server with in-memory storage (no ClickHouse on
  this PC). Stop with Ctrl + C.

  Uses your main Python, not a virtual environment: on this PC Windows Smart App Control blocks
  newly downloaded compiled files inside .venv (e.g. the Nubra SDK's msgspec).
#>
param(
    [switch]$Mobile,
    [switch]$Mock,
    [switch]$Build,
    [int]$Port = 8000
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

# ---------------------------------------------------------------- Python
if ($env:VIRTUAL_ENV) {
    Write-Host "A virtual environment is active ($env:VIRTUAL_ENV). Run 'deactivate' first, then try again." -ForegroundColor Yellow
    exit 1
}
$py = "python"
& $py -c "import uvicorn, fastapi, nubra_python_sdk, msgspec, orjson, zstandard, brotli, pyotp, numpy, scipy, yaml" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Python packages missing. Installing with: python -m pip install -r requirements.txt" -ForegroundColor Yellow
    & $py -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed - see the messages above" }
}

# ---------------------------------------------------------------- .env
if (-not $Mock) {
    if (-not (Test-Path ".env")) {
        if (Test-Path "..\.env") {
            Copy-Item "..\.env" ".env"
            Write-Host "Copied .env from the parent folder."
        } else {
            throw "No .env file. Copy .env.example to .env and fill PHONE_NO, MPIN, NUBRA_TOTP_SECRET (or use -Mock)."
        }
    }
    $envText = Get-Content ".env" -Raw
    if ($envText -match "(?m)^PHONE_NO=\s*0+\s*$" -or $envText -notmatch "(?m)^NUBRA_TOTP_SECRET=\s*\S") {
        Write-Host ".env still has placeholder PHONE_NO or an empty NUBRA_TOTP_SECRET - Nubra login will fail." -ForegroundColor Yellow
        Write-Host "Fill in .env (or run with -Mock for synthetic data)." -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- web interface
$dist = "web\dist\index.html"
$needBuild = $Build -or -not (Test-Path $dist)
if (-not $needBuild) {
    $built = (Get-Item $dist).LastWriteTime
    $newer = Get-ChildItem web\src, web\index.html, web\vite.config.ts -Recurse -File |
        Where-Object { $_.LastWriteTime -gt $built } | Select-Object -First 1
    if ($newer) { $needBuild = $true; Write-Host "Web files changed since the last build ($($newer.Name))." }
}
if ($needBuild) {
    Push-Location web
    try {
        if (-not (Test-Path node_modules)) { npm ci --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw "npm ci failed" } }
        Write-Host "Building the web interface ..."
        npm run build --silent
        if ($LASTEXITCODE -ne 0) { throw "web build failed - see the errors above" }
    } finally { Pop-Location }
}

# ---------------------------------------------------------------- start
$env:STORAGE = "memory"
$env:PORT = "$Port"
$env:HOST = if ($Mobile) { "0.0.0.0" } else { "127.0.0.1" }
if ($Mock) { $env:USE_MOCK = "1" } else { Remove-Item Env:USE_MOCK -ErrorAction SilentlyContinue }

Write-Host ""
Write-Host "Starting Market Desk ($(if ($Mock) { 'MOCK data' } else { 'live Nubra + Binance' }), nothing is saved between runs)" -ForegroundColor Green
Write-Host "  On this PC:  http://127.0.0.1:$Port"
if ($Mobile) {
    $ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
        Select-Object -ExpandProperty IPAddress
    foreach ($ip in $ips) { Write-Host "  On phone:    http://${ip}:$Port   (same Wi-Fi)" }
}
Write-Host "  Stop with Ctrl + C. Nubra data appears about a minute after start (login)."
Write-Host ""
& $py run.py
