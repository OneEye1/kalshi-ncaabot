# Starts the engine: Kalshi price recorder, periodic ESPN updates, model predictions and
# simulated paper-trading cycles (plus the shadow log used by `ncaabot paper live`).
# Read-only toward every service: records real market data; places no orders anywhere.
# Used by the optional Windows scheduled task (see README).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force (Join-Path $root "data\logs") | Out-Null
$log = Join-Path $root ("data\logs\engine-" + (Get-Date -Format "yyyyMMdd") + ".log")
& (Join-Path $root ".venv\Scripts\ncaabot.exe") run --paper *>> $log
