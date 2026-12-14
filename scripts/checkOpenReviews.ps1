$ErrorActionPreference = 'Stop'
$pythonCommand = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
& $pythonCommand (Join-Path $PSScriptRoot 'checkOpenReviews.py') @args
exit $LASTEXITCODE
