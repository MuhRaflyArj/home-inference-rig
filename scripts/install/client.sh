#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$INSTALL_DIR/.." && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

export PATH="$HOME/.local/bin:$PATH"

if command -v uv >/dev/null 2>&1; then
  exec uv run --script "$SCRIPTS_DIR/lib/client.py" "$@"
elif command -v python3 >/dev/null 2>&1; then
  exec python3 "$SCRIPTS_DIR/lib/client.py" "$@"
else
  die "uv or python3 not found. Install uv from https://astral.sh/uv or python3."
fi
