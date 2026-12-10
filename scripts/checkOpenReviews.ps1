$ErrorActionPreference = 'Stop'
python "$PSScriptRoot/checkOpenReviews.py" @args
exit $LASTEXITCODE
