<#
  Creates the first Super Admin invite link for the ONLINE app (Render + MongoDB Atlas),
  from your own computer. Render's free plan has no server shell, so this script connects
  to the same Atlas database that the online sign-in service uses.

    powershell -ExecutionPolicy Bypass -File make-online-admin.ps1

  It asks for:
    1. the MongoDB Atlas connection string (the same MONGODB_URI you gave Render)
    2. the website address (the same FRONTEND_URL you gave Render, e.g. https://data-intent-bot.xxx.workers.dev)
    3. your name and email
  and prints a one-time link. Open it, choose a password, and you are the Super Admin.
  Nothing is saved on this computer.
#>
$ErrorActionPreference = "Stop"
$auth = Join-Path $PSScriptRoot "auth-service"

if (-not (Test-Path (Join-Path $auth "node_modules"))) {
    Write-Host "Installing the sign-in service's packages (first time only)..." -ForegroundColor Yellow
    Push-Location $auth
    npm install --no-audit --no-fund | Out-Null
    Pop-Location
}

$uri = (Read-Host "1. Paste the MongoDB Atlas connection string").Trim()
if ($uri -notmatch '^mongodb(\+srv)?://') { Write-Host "That is not a MongoDB connection string (it starts with mongodb+srv://)." -ForegroundColor Red; exit 1 }
$site = (Read-Host "2. Paste the website address (https://...)").Trim().TrimEnd("/")
if ($site -notmatch '^https://') { Write-Host "The website address must start with https://" -ForegroundColor Red; exit 1 }
$name = (Read-Host "3. Your name").Trim()
$email = (Read-Host "4. Your email").Trim()
if ($email -notmatch '^[^\s@]+@[^\s@]+\.[^\s@]+$') { Write-Host "That email does not look right." -ForegroundColor Red; exit 1 }

function New-Secret {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [Convert]::ToBase64String($bytes)
}

# Same database names as render.yaml. The two secrets are only needed so the script's
# settings check passes; the invite itself is stored as a hash in Atlas.
$env:MONGODB_URI = $uri
$env:MONGODB_AUTH_DB = "intentbot_prod_auth"
$env:MONGODB_APP_DB = "intentbot_prod_app"
$env:FRONTEND_URL = $site
$env:BETTER_AUTH_SECRET = New-Secret
$env:AUTH_INTERNAL_SECRET = New-Secret
foreach ($key in "SMTP_HOST", "SMTP_USER", "SMTP_PASS", "NODE_ENV") { Remove-Item "Env:$key" -ErrorAction SilentlyContinue }

Push-Location $auth
try {
    node scripts/invite-admin.js --name $name --email $email
    if ($LASTEXITCODE -ne 0) { throw "The invite could not be created (see the message above)." }
} finally {
    Pop-Location
    foreach ($key in "MONGODB_URI", "MONGODB_AUTH_DB", "MONGODB_APP_DB", "FRONTEND_URL", "BETTER_AUTH_SECRET", "AUTH_INTERNAL_SECRET") {
        Remove-Item "Env:$key" -ErrorAction SilentlyContinue
    }
}
Write-Host ""
Write-Host "Open the link above in your browser, choose a password (10+ characters), and you are the Super Admin." -ForegroundColor Green
Write-Host "The link works once and expires in 72 hours." -ForegroundColor Green
