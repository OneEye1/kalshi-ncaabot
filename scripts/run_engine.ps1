# Starts the engine: Kalshi price recorder, periodic ESPN updates, model predictions and
# simulated paper-trading cycles (plus the shadow log used by `ncaabot paper live`).
# Read-only toward every service: records real market data; places no orders anywhere.
# Used by the optional Windows scheduled task (see README).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force (Join-Path $root "data\logs") | Out-Null
$log = Join-Path $root ("data\logs\engine-" + (Get-Date -Format "yyyyMMdd") + ".log")
$exe = Join-Path $root ".venv\Scripts\ncaabot.exe"
# Let cmd do the redirection: in Windows PowerShell 5.1, redirecting a native program's
# stderr (where the engine logs) under ErrorActionPreference=Stop aborts on the first line.
if ($root -match "\s") { throw "run_engine.ps1 needs a repository path without spaces: $root" }
cmd.exe /d /c "$exe run --paper >> $log 2>&1"
exit $LASTEXITCODE
