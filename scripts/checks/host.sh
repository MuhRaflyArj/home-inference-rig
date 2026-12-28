#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPTS_DIR/lib/common.sh"

OS="$(detect_os)"
export PATH="$HOME/.local/bin:$PATH"
[[ -d /usr/local/cuda/bin ]] && export PATH="/usr/local/cuda/bin:$PATH"
[[ -d /usr/local/cuda/lib64 ]] && export LD_LIBRARY_PATH="/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-}"

echo "=== Directories ==="
ls -ld "$HOME/src" "$HOME/models/llm" "$HOME/models/image" "$HOME/models/tts" "$HOME/.local/bin"

echo "=== Binaries ==="
llama-server --version
command -v llama-tts
llama-tts --help >/dev/null
sd-server --help | sed -n '1,5p'
llama-swap --version
uv --version

echo "=== Media & Node 22 ==="
ffmpeg -version | sed -n '1p'
ffprobe -version | sed -n '1p'
node_ver="$(env -i HOME="$HOME" PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" node -v)"
echo "node: $node_ver"
[[ "$node_ver" == v22.* ]] || die "Expected Node v22.x, found $node_ver"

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
      if [[ -n "$ggml_lib" ]] && [[ -f "$ggml_lib" ]] && ldd "$ggml_lib" 2>/dev/null | grep -qiE '(^|[/[:space:]])lib(cuda|cublas|cudart)[^[:space:]]*\.so'; then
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
    if ! grep -qiE 'Frameworks/(Metal|Accelerate)(\.framework|$)|(^|[/[:space:]])lib(Metal|Accelerate)' <<<"$otool_out"; then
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
        if otool -L "$dep" 2>/dev/null | grep -qiE 'Frameworks/(Metal|Accelerate)(\.framework|$)|(^|[/[:space:]])lib(Metal|Accelerate)|libggml-metal'; then
          metal_link=true
          break
        fi
      done < <(echo "$otool_out" | awk 'NR > 1 {print $1}' | grep -E '\.dylib$' || true)
      [[ "$metal_link" == true ]] || die "$bin ($bin_path) is not linked against Metal/Accelerate (CPU-only build?)"
    fi
  done
fi
