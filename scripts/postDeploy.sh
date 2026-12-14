#!/usr/bin/env bash
set -euo pipefail
exec "${PYTHON:-$(command -v python3 || command -v python || echo python3)}" "$(dirname "$0")/deployHooks.py" deploy --timeout-seconds "${DEPLOY_HOOK_TIMEOUT_SECONDS:-1800}"
