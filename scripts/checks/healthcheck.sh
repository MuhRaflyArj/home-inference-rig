#!/usr/bin/env bash
set -euo pipefail

CHECK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$CHECK_DIR/.." && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

FULL=false
for arg in "$@"; do
  case "$arg" in
    --full) FULL=true ;;
    *) die "Unknown option: $arg (usage: healthcheck.sh [--full])" ;;
  esac
done

export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null 2>&1 || die "uv not found. Run scripts/install/core.sh first."

uv run --script "$SCRIPTS_DIR/lib/healthcheck.py"

if "$FULL"; then
  "$CHECK_DIR/host.sh"
  "$CHECK_DIR/gateway.sh"
  "$CHECK_DIR/multimodal.sh"
fi
