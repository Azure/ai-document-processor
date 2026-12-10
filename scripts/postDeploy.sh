#!/usr/bin/env bash
set -euo pipefail
exec "${PYTHON:-python}" "$(dirname "$0")/deployHooks.py" deploy --timeout-seconds "${DEPLOY_HOOK_TIMEOUT_SECONDS:-1800}"
