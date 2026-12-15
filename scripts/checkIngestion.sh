#!/usr/bin/env bash
set -eu
exec "${PYTHON:-$(command -v python3 || command -v python || echo python3)}" "$(dirname "$0")/deployHooks.py" "$1"
