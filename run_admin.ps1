$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$VenvDir = Join-Path $PSScriptRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating virtual environment in .venv..." -ForegroundColor Cyan
    python -m venv $VenvDir
    Write-Host "Installing dependencies from requirements.txt..." -ForegroundColor Cyan
    & $VenvPython -m pip install --upgrade pip | Out-Null
    & $VenvPython -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
} else {
    & $VenvPython -c "import fastapi, uvicorn, requests, PIL, cryptography" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing missing dependencies..." -ForegroundColor Cyan
        & $VenvPython -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
    }
}

$SiteMovies = Join-Path $PSScriptRoot "site\movies.json"
if (-not (Test-Path $SiteMovies)) {
    Write-Host "Building initial site/movies.json..." -ForegroundColor Cyan
    & $VenvPython (Join-Path $PSScriptRoot "publish.py") --build-only
}

$AdminPort = if ($env:ADMIN_PORT) { $env:ADMIN_PORT } else { "8001" }
$ConfigPath = Join-Path $PSScriptRoot "config.json"
if ((Test-Path $ConfigPath) -and (-not $env:ADMIN_PORT)) {
    $cfg = Get-Content $ConfigPath -Raw | ConvertFrom-Json
    if ($cfg.admin_port) { $AdminPort = [string]$cfg.admin_port }
}

# Check if Tailscale is installed & online
$TailscaleExe = $null
$tsCmd = Get-Command tailscale -ErrorAction SilentlyContinue
if ($tsCmd) { $TailscaleExe = $tsCmd.Source }
elseif (Test-Path "C:\Program Files\Tailscale\tailscale.exe") { $TailscaleExe = "C:\Program Files\Tailscale\tailscale.exe" }

$UseTailscale = $false
if ($TailscaleExe) {
    try {
        $tsJson = & $TailscaleExe status --json 2>$null | ConvertFrom-Json
        if ($tsJson.Self.Online -and $tsJson.Self.DNSName) {
            $tsHost = $tsJson.Self.DNSName.TrimEnd('.')
            & $TailscaleExe serve --bg https / "http://127.0.0.1:${AdminPort}" | Out-Null
            if ($LASTEXITCODE -eq 0) {
                $UseTailscale = $true
                $env:TAILSCALE_SCAN_URL = "https://${tsHost}/scan"
            }
        }
    } catch {}
}

$AppArgs = @((Join-Path $PSScriptRoot "app.py"), "--port", $AdminPort)
if ($UseTailscale) {
    $BindHost = if ($env:ADMIN_HOST) { $env:ADMIN_HOST } else { "127.0.0.1" }
    $AppArgs += @("--host", $BindHost)
    $LocalUrl = "http://127.0.0.1:${AdminPort}"
    Write-Host "Tailscale Serve HTTPS enabled!" -ForegroundColor Green
    Write-Host "  Local Admin:   $LocalUrl" -ForegroundColor Cyan
    Write-Host "  Phone Scanner: $($env:TAILSCALE_SCAN_URL)" -ForegroundColor Cyan
} else {
    $LanIp = (& $VenvPython (Join-Path $PSScriptRoot "ensure_ssl_cert.py")).Trim()
    $CertPath = Join-Path $PSScriptRoot "data\certs\cert.pem"
    $KeyPath = Join-Path $PSScriptRoot "data\certs\key.pem"
    $BindHost = if ($env:ADMIN_HOST) { $env:ADMIN_HOST } else { "0.0.0.0" }
    $AppArgs += @("--host", $BindHost, "--ssl-certfile", $CertPath, "--ssl-keyfile", $KeyPath)

    # Ensure Windows Firewall allows inbound TCP on AdminPort for Private networks
    $RuleName = "Movie Shelf Admin (TCP $AdminPort)"
    $null = & netsh advfirewall firewall show rule name="$RuleName" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Adding Windows Firewall rule '$RuleName' (Private networks)..." -ForegroundColor Yellow
        try {
            $fwProc = Start-Process -FilePath "netsh" -Verb RunAs -Wait -PassThru -ArgumentList @(
                "advfirewall", "firewall", "add", "rule",
                "name=`"$RuleName`"",
                "dir=in",
                "action=allow",
                "protocol=TCP",
                "localport=$AdminPort",
                "profile=private"
            )
            if ($fwProc.ExitCode -eq 0) {
                Write-Host "Firewall rule added." -ForegroundColor Green
            }
        } catch {
            Write-Host "Skipped firewall rule (UAC cancelled). To allow phone access manually, run as Admin:" -ForegroundColor Yellow
            Write-Host "  netsh advfirewall firewall add rule name=`"$RuleName`" dir=in action=allow protocol=TCP localport=$AdminPort profile=private" -ForegroundColor DarkGray
        }
    }

    $LocalUrl = "https://127.0.0.1:${AdminPort}"
    Write-Host "Local LAN HTTPS enabled (self-signed cert in data\certs\)!" -ForegroundColor Green
    Write-Host "  Local Admin:   $LocalUrl" -ForegroundColor Cyan
    Write-Host "  Phone Scanner: https://${LanIp}:${AdminPort}/scan" -ForegroundColor Cyan
    Write-Host "  (On first phone visit, tap Advanced -> Proceed to trust the local cert)" -ForegroundColor DarkGray
}

Start-Job -ScriptBlock {
    param($port, $targetUrl)
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 300
        try {
            $client = New-Object System.Net.Sockets.TcpClient
            $client.Connect("127.0.0.1", [int]$port)
            $client.Close()
            Start-Process $targetUrl
            break
        } catch {}
    }
} -ArgumentList $AdminPort, $LocalUrl | Out-Null

& $VenvPython @AppArgs
