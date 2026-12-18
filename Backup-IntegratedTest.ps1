[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
$runtime=Join-Path $root '.routes-local'
$python=Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
& $python "$root\IntegratedTest\backup_integrated_test.py" "$runtime\IntegratedTest-previous.zip" "$runtime\data\routes-test.sqlite3" "$runtime\data\journal.sqlite3"
if($LASTEXITCODE -ne 0){throw 'Rolling backup failed; do not apply changes'}
