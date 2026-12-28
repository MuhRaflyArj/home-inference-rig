#!/usr/bin/env bash
set -euo pipefail

CHECK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$CHECK_DIR/.." && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null 2>&1 || die "uv not found. Run scripts/install/core.sh first."

if [[ -f "$HOME/.config/server.env" ]]; then
  # shellcheck source=/dev/null
  source "$HOME/.config/server.env"
fi

exec uv run --script "$SCRIPTS_DIR/lib/check_client.py" "$@"
