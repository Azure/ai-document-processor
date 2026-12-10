$ErrorActionPreference = 'Stop'
$pythonCommand = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
$hookTimeout = if ($env:DEPLOY_HOOK_TIMEOUT_SECONDS) { $env:DEPLOY_HOOK_TIMEOUT_SECONDS } else { '1800' }
& $pythonCommand (Join-Path $PSScriptRoot 'deployHooks.py') provision --timeout-seconds $hookTimeout
exit $LASTEXITCODE
