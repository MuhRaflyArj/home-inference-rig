#!/usr/bin/env bash
set -euo pipefail

[[ "$(uname -s)" == "Darwin" ]] && exit 0

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$INSTALL_DIR/.." && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null 2>&1 || die "uv not found. Run scripts/install/core.sh first."

exec uv run --script "$SCRIPTS_DIR/lib/ram_cache.py" "$@"
