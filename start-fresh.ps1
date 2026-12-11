<#
  Run the app in FRESH mode: new empty databases + invite-only sign-in (Better Auth).
    powershell -ExecutionPolicy Bypass -File start-fresh.ps1
    powershell -ExecutionPolicy Bypass -File start-fresh.ps1 -Invite "Full Name"   # another admin invite

  * App data:  MongoDB database "intentbot_app"   (starts empty: no old chats, datasets, prompts)
  * Accounts:  MongoDB database "intentbot_auth"
  * The old development database (queryable_chatbot) is NOT touched; start.ps1 still opens it.
  * First run: generates secrets into auth-service\.env (git-ignored) and prints the first Super Admin
    invite link. Open it, type your email, choose a password.
  * Anyone else can "Create account" on the sign-in page (SELF_SIGNUP=true in auth-service\.env);
    each person gets their own empty workspace. Set SELF_SIGNUP=false for invite-only.
  * Sign-in is email + password (plus Google when GOOGLE_CLIENT_ID/SECRET are set). Until SMTP_*
    is filled in auth-service\.env, emailed links (confirm address, forgot password, invites)
    are printed in the "auth" window.
  Stops whatever runs on ports 3000, 4000 and 8000 first, so the old mode cannot be mixed in.
#>
param([string]$Invite = "")

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$AppDb = "intentbot_app"
$AuthDb = "intentbot_auth"
$AuthEnv = Join-Path $Root "auth-service\.env"

function Test-Port($port) {
    Test-NetConnection 127.0.0.1 -Port $port -InformationLevel Quiet -WarningAction SilentlyContinue
}
function New-Secret {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [Convert]::ToBase64String($bytes)
}
function Wait-Port($port, $seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while (-not (Test-Port $port) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
    Test-Port $port
}

# ---- MongoDB
if (-not (Test-Port 27017)) {
    try { Start-Service MongoDB -ErrorAction Stop } catch { & (Join-Path $Root "scripts\start-mongodb.ps1") }
    if (-not (Wait-Port 27017 20)) { Write-Host "MongoDB is not running." -ForegroundColor Red; exit 1 }
}

# ---- Secrets (created once, kept in auth-service\.env which git ignores)
if (-not (Test-Path $AuthEnv)) {
    @(
        "PORT=4000",
        "MONGODB_URI=mongodb://127.0.0.1:27017",
        "MONGODB_AUTH_DB=$AuthDb",
        "MONGODB_APP_DB=$AppDb",
        "FRONTEND_URL=http://localhost:3000",
        "BETTER_AUTH_SECRET=$(New-Secret)",
        "AUTH_INTERNAL_SECRET=$(New-Secret)",
        "# true: anyone can create an account (own empty workspace). false: invite links only.",
        "SELF_SIGNUP=true",
        "# Fill these to email links for real (Gmail: smtp.gmail.com, 587, an App Password).",
        "# Left empty, each link is printed in the 'auth' window instead.",
        "SMTP_HOST=",
        "SMTP_PORT=587",
        "SMTP_USER=",
        "SMTP_PASS=",
        "MAIL_FROM="
    ) | Set-Content -Encoding ascii $AuthEnv
    Write-Host "Created auth-service\.env with new secrets." -ForegroundColor Green
}
if (-not (Select-String -Path $AuthEnv -Pattern "^SELF_SIGNUP=" -Quiet)) { Add-Content -Encoding ascii $AuthEnv "SELF_SIGNUP=true" }
$internal = (Get-Content $AuthEnv | Where-Object { $_ -like "AUTH_INTERNAL_SECRET=*" }) -replace "^AUTH_INTERNAL_SECRET=", ""

# ---- Stop the old-mode servers
foreach ($port in 3000, 4000, 8000) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        taskkill /PID $_.OwningProcess /T /F | Out-Null
        Write-Host "Stopped the server on port $port"
    }
}

# ---- Environment inherited by the three windows below (overrides .env for this run only)
$env:MONGODB_URI = "mongodb://127.0.0.1:27017"
$env:MONGODB_READONLY_URI = "mongodb://127.0.0.1:27017"
$env:MONGODB_DB = $AppDb
$env:AUTH_SERVICE_URL = "http://127.0.0.1:4000"
$env:AUTH_INTERNAL_SECRET = $internal
$env:SEED_SAMPLE_PROJECTS = "false"
$env:FRONTEND_URL = "http://localhost:3000"
$env:BACKEND_URL = "http://127.0.0.1:8000"
$env:AUTH_URL = "http://127.0.0.1:4000"

$python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
$auth = Join-Path $Root "auth-service"
$web = Join-Path $Root "openui_test"

Start-Process powershell.exe -WorkingDirectory $auth -ArgumentList @(
    "-NoExit", "-Command", "`$host.UI.RawUI.WindowTitle='Intent Bot auth (fresh)'; node --env-file=.env src/server.js")
Start-Process powershell.exe -WorkingDirectory $Root -ArgumentList @(
    "-NoExit", "-Command", "`$host.UI.RawUI.WindowTitle='Intent Bot backend (fresh)'; & '$python' -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000")
Start-Process powershell.exe -WorkingDirectory $web -ArgumentList @(
    "-NoExit", "-Command", "`$host.UI.RawUI.WindowTitle='Intent Bot frontend (fresh)'; npm run dev")

if (-not (Wait-Port 4000 60)) { Write-Host "The auth service did not start; see its window." -ForegroundColor Red; exit 1 }

# ---- First admin invite (first run, or -Invite "Name")
$users = & $python -c "from pymongo import MongoClient; print(MongoClient('mongodb://127.0.0.1:27017')['$AuthDb']['user'].count_documents({}))"
if ($Invite -or [int]$users -eq 0) {
    $name = if ($Invite) { $Invite } else { "Administrator" }
    Push-Location $auth
    node --env-file=.env scripts/invite-admin.js --name $name
    Pop-Location
    Write-Host "Open the link above, enter your email and choose a password (valid 72 hours, works once)." -ForegroundColor Yellow
}

if ((Wait-Port 8000 60) -and (Wait-Port 3000 120)) {
    Write-Host "Fresh mode running: http://localhost:3000" -ForegroundColor Green
    if ([int]$users -gt 0 -and -not $Invite) { Start-Process "http://localhost:3000" }
}
