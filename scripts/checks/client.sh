#!/usr/bin/env bash
set -euo pipefail

CHECK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$CHECK_DIR/.." && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null 2>&1 || die "uv not found. Install uv from https://astral.sh/uv (client hosts do not need scripts/install/core.sh)."

caller_base_url="${SERVER_BASE_URL:-}"
caller_gateway_url="${GATEWAY_URL:-}"
caller_openai_base_url="${OPENAI_BASE_URL:-}"
caller_api_key="${SERVER_API_KEY:-}"
caller_openai_api_key="${OPENAI_API_KEY:-}"
if [[ -f "$HOME/.config/server.env" ]]; then
  # shellcheck source=/dev/null
  source "$HOME/.config/server.env"
fi
if [[ -n "$caller_base_url" ]]; then
  SERVER_BASE_URL="$caller_base_url"
  derived_base="${caller_base_url%/}"
  while [[ "$derived_base" == */v1 || "$derived_base" == "/v1" ]]; do
    derived_base="${derived_base%/v1}"
    derived_base="${derived_base%/}"
  done
  GATEWAY_URL="${caller_gateway_url:-$derived_base}"
  OPENAI_BASE_URL="${caller_openai_base_url:-${derived_base}/v1}"
else
  [[ -n "$caller_gateway_url" ]] && GATEWAY_URL="$caller_gateway_url"
  [[ -n "$caller_openai_base_url" ]] && OPENAI_BASE_URL="$caller_openai_base_url"
fi
if [[ -n "$caller_api_key" ]]; then
  SERVER_API_KEY="$caller_api_key"
  OPENAI_API_KEY="${caller_openai_api_key:-$caller_api_key}"
else
  [[ -n "$caller_openai_api_key" ]] && OPENAI_API_KEY="$caller_openai_api_key"
fi
export SERVER_BASE_URL="${SERVER_BASE_URL:-}" \
  GATEWAY_URL="${GATEWAY_URL:-}" \
  OPENAI_BASE_URL="${OPENAI_BASE_URL:-}" \
  SERVER_API_KEY="${SERVER_API_KEY:-}" \
  OPENAI_API_KEY="${OPENAI_API_KEY:-}"

exec uv run --script "$SCRIPTS_DIR/lib/check_client.py" "$@"
