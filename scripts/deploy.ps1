<#
  One-command deploy from this PC to an Ubuntu VPS (run in PowerShell from the project folder):

      .\scripts\deploy.ps1 -Server ubuntu@203.0.113.10 -Key C:\keys\lightsail.pem
      .\scripts\deploy.ps1 -Server ubuntu@203.0.113.10 -Key C:\keys\lightsail.pem -Domain markets.example.com

  First run : installs Docker, copies the code, creates the server .env from your local .env plus
              DOMAIN, ADMIN_KEY and CLICKHOUSE_PASSWORD (generated, printed once), starts everything.
  Later runs: copies the new code and rebuilds; the server's .env is kept as it is.
  Without -Domain the site is https://<server-ip>.sslip.io (free name that points at the IP).
  Requirements: SSH access to the server (key file via -Key, or your default SSH key), ports 80 and
  443 open. Works with a root login or a sudo user (AWS Lightsail: ubuntu). Adds 4 GB swap if the
  server has none (small plans need it for the first build).
#>
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [string]$Domain = "",
    [string]$Key = "",
    [string]$Dir = "market-terminal"
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path ".env")) { throw ".env not found in $(Get-Location)" }
$ip = ($Server -split "@")[-1]
if (-not $Domain) { $Domain = "$ip.sslip.io" }

$sshOpts = @("-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30")
if ($Key) {
    if (-not (Test-Path $Key)) { throw "key file not found: $Key" }
    $sshOpts += @("-i", (Resolve-Path $Key).Path)
}
function Invoke-Remote([string]$cmd) {
    ssh @sshOpts $Server $cmd
    if ($LASTEXITCODE -ne 0) { throw "remote command failed: $cmd" }
}
function New-Secret([int]$n) {
    $chars = [char[]]"abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    -join (1..$n | ForEach-Object { $chars[(Get-Random -Maximum $chars.Length)] })
}

Write-Host "1/5 Docker + swap on $Server ..."
Invoke-Remote "command -v docker >/dev/null 2>&1 || (curl -fsSL https://get.docker.com | sudo sh)"
Invoke-Remote ("if [ `$(swapon --show | wc -l) -eq 0 ]; then sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && " +
    "sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null; fi")

Write-Host "2/5 Copying code ..."
$pkg = Join-Path $env:TEMP "market-terminal.tgz"
tar --exclude=.git --exclude=web/node_modules --exclude=web/dist --exclude=data --exclude=backups `
    --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache --exclude=.sf --exclude=.env `
    --exclude="auth_data.db*" -czf $pkg .
if ($LASTEXITCODE -ne 0) { throw "packing failed" }
scp @sshOpts -q $pkg "${Server}:/tmp/market-terminal.tgz"
Invoke-Remote "mkdir -p ~/$Dir && tar xzf /tmp/market-terminal.tgz -C ~/$Dir && rm /tmp/market-terminal.tgz"
Remove-Item $pkg

Write-Host "3/5 Settings (.env) ..."
$hasEnv = (ssh @sshOpts $Server "test -f ~/$Dir/.env && echo yes || echo no").Trim()
$admin = $null
if ($hasEnv -ne "yes") {
    scp @sshOpts -q .env "${Server}:$Dir/.env"
    $admin = New-Secret 20
    $chpw = New-Secret 28
    # strip Windows line endings first (a trailing \r would end up inside values such as the MPIN)
    Invoke-Remote ("cd ~/$Dir && chmod 600 .env && sed -i 's/\r$//' .env && sed -i '/^HOST=/d;/^PORT=/d;/^USE_MOCK=/d;/^STORAGE=/d' .env && " +
        "printf '\nUSE_MOCK=0\nDOMAIN=$Domain\nADMIN_KEY=$admin\nCLICKHOUSE_PASSWORD=$chpw\n' >> .env")
} else {
    Write-Host "    keeping the existing server .env"
}

Write-Host "4/5 Building and starting (first build takes a few minutes) ..."
Invoke-Remote "cd ~/$Dir && sudo docker compose up -d --build && sudo docker image prune -f >/dev/null"

Write-Host "5/5 Waiting for https://$Domain ..."
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing "https://$Domain/api/health" -TimeoutSec 10
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { Start-Sleep -Seconds 5 }
}
if ($ok) {
    Write-Host ""
    Write-Host "LIVE: https://$Domain" -ForegroundColor Green
    Write-Host "Health: $($r.Content)"
} else {
    Write-Host "Not answering yet. Check:  ssh $(if ($Key) { "-i $Key " })$Server 'cd ~/$Dir && sudo docker compose ps && sudo docker compose logs --tail 60 app caddy'" -ForegroundColor Yellow
}
if ($admin) {
    Write-Host ""
    Write-Host "ADMIN PASSWORD (needed only to change recording schedules): $admin" -ForegroundColor Cyan
    Write-Host "It is stored on the server in ~/$Dir/.env (ADMIN_KEY). Save it somewhere safe."
}
