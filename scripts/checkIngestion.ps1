param([ValidateSet('preprovision', 'predeploy')][string]$Phase)
$ErrorActionPreference = 'Stop'
$pythonCommand = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
& $pythonCommand (Join-Path $PSScriptRoot 'deployHooks.py') $Phase
exit $LASTEXITCODE
