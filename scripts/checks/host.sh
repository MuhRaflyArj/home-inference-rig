#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$SCRIPTS_DIR/.." && pwd)"
SETTINGS_FILE="$REPO_ROOT/settings.yaml"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

OS="$(detect_os)"
export PATH="$HOME/.local/bin:$PATH"
[[ -f "$SETTINGS_FILE" ]] || die "settings.yaml not found at $SETTINGS_FILE"
command -v uv >/dev/null 2>&1 || die "uv not found. Run scripts/install/core.sh first."

host_paths="$(
  uv run --no-project --with pyyaml python3 - "$SETTINGS_FILE" <<'PY'
import sys
from pathlib import Path
import yaml

cfg = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")) or {}
server = cfg.get("server") or {}
bin_dir = server.get("bin_dir")
models_dir = server.get("models_dir")
if not isinstance(bin_dir, str) or not bin_dir.strip():
    raise SystemExit("[check] ERROR: server.bin_dir is missing or empty in settings.yaml")
if not isinstance(models_dir, str) or not models_dir.strip():
    raise SystemExit("[check] ERROR: server.models_dir is missing or empty in settings.yaml")
print(Path(bin_dir).expanduser().resolve())
print(Path(models_dir).expanduser().resolve())
uses_basalt = any(m.get("enabled") and m.get("engine") == "basalt" for m in (cfg.get("models") or {}).values())
print("true" if uses_basalt else "false")
PY
)" || die "Failed to resolve server.bin_dir and server.models_dir from $SETTINGS_FILE"

bin_dir="$(printf '%s\n' "$host_paths" | sed -n '1p')"
models_dir="$(printf '%s\n' "$host_paths" | sed -n '2p')"
uses_basalt="$(printf '%s\n' "$host_paths" | sed -n '3p')"
export PATH="$bin_dir:$PATH"
[[ -d /usr/local/cuda/bin ]] && export PATH="/usr/local/cuda/bin:$PATH"
[[ -d /usr/local/cuda/lib64 ]] && export LD_LIBRARY_PATH="/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-}"

echo "=== Directories ==="
ls -ld "$HOME/src" "$models_dir" "$bin_dir"

echo "=== Binaries ==="
llama-server --version
command -v llama-tts
llama-tts --help >/dev/null
sd-server --help | sed -n '1,5p'
llama-swap --version
uv --version
qev --help >/dev/null
if [[ "$uses_basalt" == "true" ]]; then
  basalt --version
fi

echo "=== Media ==="
ffmpeg -version | sed -n '1p'
ffprobe -version | sed -n '1p'

if [[ "$OS" == "linux" ]]; then
  echo "=== Ubuntu CUDA & Ollama ==="
  echo "ollama active: $(systemctl is-active ollama.service 2>/dev/null || echo inactive)"
  
  nvcc --version
  nvidia-smi --query-gpu=name,compute_cap,memory.total,driver_version --format=csv

  for bin in llama-server llama-tts sd-server; do
    bin_path="$(command -v "$bin" || true)"
    [[ -n "$bin_path" ]] || die "$bin not found in PATH"
    bin_path="$(readlink -f "$bin_path")"
    ldd_out="$(ldd "$bin_path")" || die "ldd failed for $bin ($bin_path)"
    echo "=== $bin CUDA Linking ==="
    echo "$ldd_out" | grep -iE '(^|[/[:space:]])lib(cuda|cublas|cudart)[^[:space:]]*\.so' || true
    if grep -qi "not found" <<<"$ldd_out"; then
      die "Missing shared library in $bin ($bin_path)"
    fi
    if ! grep -qiE '(^|[/[:space:]])lib(cuda|cublas|cudart)[^[:space:]]*\.so' <<<"$ldd_out"; then
      ggml_lib="$(echo "$ldd_out" | awk '$1 ~ /libggml-cuda/ && $2 == "=>" && $3 ~ /^\// {print $3; exit}')"
      if [[ -n "$ggml_lib" ]] && [[ -f "$ggml_lib" ]] && ldd "$ggml_lib" 2>/dev/null | grep -iE '(^|[/[:space:]])lib(cuda|cublas|cudart)[^[:space:]]*\.so' >/dev/null; then
        echo "$bin links CUDA via $ggml_lib"
      else
        die "$bin ($bin_path) is not linked against CUDA/cuBLAS (CPU-only build?)"
      fi
    fi
  done

else
  for bin in llama-server llama-tts sd-server; do
    echo "=== macOS Metal Linking ==="
    bin_path="$(command -v "$bin" || true)"
    [[ -n "$bin_path" ]] || die "$bin not found in PATH"
    otool_out="$(otool -L "$bin_path")" || die "otool -L failed for $bin ($bin_path)"
    echo "$otool_out"
    if ! grep -qiE 'Frameworks/Metal(\.framework|$)|(^|[/[:space:]])libMetal' <<<"$otool_out"; then
      metal_link=false
      while IFS= read -r dylib; do
        [[ -n "$dylib" ]] || continue
        dep="$dylib"
        case "$dylib" in
          @rpath/*)
            for rpath in $(otool -l "$bin_path" 2>/dev/null | awk '$1 == "load" && $2 == "path" {print $3}'); do
              [[ -f "$rpath/${dylib#@rpath/}" ]] && { dep="$rpath/${dylib#@rpath/}"; break; }
            done ;;
          @loader_path/*|@executable_path/*)
            dep="$(dirname "$bin_path")/${dylib#@*/}" ;;
        esac
        [[ -f "$dep" ]] || continue
        if otool -L "$dep" 2>/dev/null | grep -iE 'Frameworks/Metal(\.framework|$)|(^|[/[:space:]])libMetal|libggml-metal' >/dev/null; then
          metal_link=true
          break
        fi
      done < <(echo "$otool_out" | awk 'NR > 1 {print $1}' | grep -E '\.dylib$' || true)
      [[ "$metal_link" == true ]] || die "$bin ($bin_path) is not linked against Metal (CPU-only build?)"
    fi
  done
fi
