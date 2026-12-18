[CmdletBinding()]
param([ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')][Parameter(Mandatory)][string]$RunName)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$review = Join-Path $root '.routes-local\driver-review'
$seed = Join-Path $review 'seed.sqlite3'
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$app = Join-Path $root 'IntegratedTest'
$port = 8778
if (!(Test-Path -LiteralPath $seed -PathType Leaf)) { throw 'Driver review seed is missing' }
if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) { throw 'A driver review is already running on port 8778' }
$run = Join-Path $review $RunName
if (Test-Path -LiteralPath $run) { throw 'This run name already exists. Use a new name for a fresh test.' }
New-Item -ItemType Directory -Path $run | Out-Null
$env:ROUTES96_TRIAL_MODE = '1'
$env:ROUTES_TRIAL_PORT = "$port"
$env:ROUTES_DB_PATH = Join-Path $run 'routes.sqlite3'
$env:ROUTES_REQUEST_JOURNAL_PATH = Join-Path $run 'journal.sqlite3'
$env:ROUTES_PRIVATE_RUNTIME = $run
$env:ROUTES_DRIVER_REVIEW_BUDGET = Join-Path $run 'google-allowance.sqlite3'
Remove-Item Env:\GOOGLE_MAPS_API_KEY, Env:\ROUTES_MAPS_EMBED_KEY -ErrorAction SilentlyContinue
$env:ROUTES_HANDWRITING_MODEL_ROOT = Join-Path $run 'ocr-model-cache'
Copy-Item -LiteralPath $seed -Destination $env:ROUTES_DB_PATH
Write-Host 'Open http://127.0.0.1:8778/ on Dellboy. Ctrl+C stops only this test process.'
Push-Location -LiteralPath $app
try { & $python -B (Join-Path $app 'launch_integrated_trial.py') }
finally { Pop-Location }


