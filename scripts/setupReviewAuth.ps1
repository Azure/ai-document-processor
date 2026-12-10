$ErrorActionPreference = 'Stop'
python "$PSScriptRoot/setupReviewAuth.py" @args
exit $LASTEXITCODE
