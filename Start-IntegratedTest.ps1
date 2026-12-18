[CmdletBinding()]
param([switch]$Relay)
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
$runtime=Join-Path $root '.routes-local'
$app=Join-Path $root 'IntegratedTest'
$python=Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$data=Join-Path $runtime 'data'
$logs=Join-Path $runtime 'logs'
foreach($p in $python,"$data\routes-test.sqlite3","$data\journal.sqlite3","$app\launch_integrated_trial.py"){
  if(-not (Test-Path -LiteralPath $p -PathType Leaf)){throw "Missing required file: $p"}
}
if(Get-NetTCPConnection -LocalPort 8772 -State Listen -ErrorAction SilentlyContinue){throw 'Routes already has a running listener on 8772'}
$env:ROUTES96_TRIAL_MODE='1'
$env:ROUTES_TRIAL_PORT='8772'
$env:ROUTES_DB_PATH=Join-Path $data 'routes-test.sqlite3'
$env:ROUTES_REQUEST_JOURNAL_PATH=Join-Path $data 'journal.sqlite3'
$env:ROUTES_HANDWRITING_MODEL_ROOT=Join-Path $runtime 'ocr-model-cache'
$env:ROUTES_PRIVATE_RUNTIME=$runtime
$p=Start-Process $python -ArgumentList '"launch_integrated_trial.py"' -WorkingDirectory $app -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logs 'app.out') -RedirectStandardError (Join-Path $logs 'app.err') -PassThru
Set-Content -LiteralPath (Join-Path $logs 'app.pid') -Value $p.Id -Encoding ASCII
if($Relay){
 if(Get-NetTCPConnection -LocalPort 8443 -State Listen -ErrorAction SilentlyContinue){throw 'The Routes HTTPS relay is already listening on 8443'}
 $secured=Join-Path $runtime 'tls'
 $relayProc=Start-Process $python -ArgumentList '"private_relay.py"' -WorkingDirectory $secured -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logs 'relay.out') -RedirectStandardError (Join-Path $logs 'relay.err') -PassThru
 Set-Content -LiteralPath (Join-Path $logs 'relay.pid') -Value $relayProc.Id -Encoding ASCII
}
