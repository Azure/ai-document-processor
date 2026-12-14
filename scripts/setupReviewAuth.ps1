$ErrorActionPreference = 'Stop'
$pythonCommand = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
& $pythonCommand (Join-Path $PSScriptRoot 'setupReviewAuth.py') @args
exit $LASTEXITCODE
