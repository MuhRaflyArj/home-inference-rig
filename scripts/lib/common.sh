#!/usr/bin/env bash
set -euo pipefail

log() { printf '[setup] %s\n' "$*"; }
warn() { printf '[setup] WARN: %s\n' "$*" >&2; }
die() { printf '[setup] ERROR: %s\n' "$*" >&2; exit 1; }

detect_os() {
  case "$(uname -s)" in
    Linux) echo "linux" ;;
    Darwin) echo "darwin" ;;
    *) die "Unsupported OS: $(uname -s)" ;;
  esac
}

detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo "amd64" ;;
    arm64|aarch64) echo "arm64" ;;
    *) die "Unsupported architecture: $(uname -m)" ;;
  esac
}

ensure_dirs_and_path() {
  mkdir -p "$HOME/src" "$HOME/models/llm" "$HOME/models/image" "$HOME/models/tts" "$HOME/.local/bin"
  export PATH="$HOME/.local/bin:$PATH"

  local rc_file="$HOME/.bashrc"
  [[ "$(detect_os)" == "darwin" ]] && rc_file="$HOME/.zshrc"
  if [[ ! -f "$rc_file" ]] || ! grep -q '\.local/bin' "$rc_file"; then
    # shellcheck disable=SC2016
    printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc_file"
  fi
}

git_sync() {
  local url="$1" dir="$2" recursive="${3:-}"
  if [[ -d "$dir/.git" ]]; then
    log "Updating $dir"
    git -C "$dir" pull --ff-only
    [[ "$recursive" == "--recursive" ]] && git -C "$dir" submodule update --init --recursive
  else
    log "Cloning $url -> $dir"
    if [[ "$recursive" == "--recursive" ]]; then
      git clone --recursive "$url" "$dir"
    else
      git clone "$url" "$dir"
    fi
  fi
}

cmake_build_and_link() {
  local src_dir="$1" targets="$2"
  shift 2
  local cmake_flags=("$@")

  (
    cd "$src_dir"
    cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release "${cmake_flags[@]}"

    if [[ -n "$targets" ]]; then
      # shellcheck disable=SC2086
      cmake --build build --config Release -j"$(nproc 2>/dev/null || sysctl -n hw.ncpu)" --target $targets
      for t in $targets; do
        ln -sf "$src_dir/build/bin/$t" "$HOME/.local/bin/$t"
      done
    else
      cmake --build build --config Release -j"$(nproc 2>/dev/null || sysctl -n hw.ncpu)"
      for bin in sd-server sd-cli; do
        [[ -x "$src_dir/build/bin/$bin" ]] && ln -sf "$src_dir/build/bin/$bin" "$HOME/.local/bin/$bin"
      done
    fi
    return 0
  )
}

install_llama_swap() {
  local os arch version tmp_dir url digest
  os="$(detect_os)"
  arch="$(detect_arch)"

  # Update all four release digests together. Then run scripts/checks/test_gateway_swap.py.
  version=v287
  case "${os}_${arch}" in
    linux_amd64) digest=925c5e968328aecf528eaf6a418e928119f6e821b709b328f953d1896dc325ac ;;
    linux_arm64) digest=ed4c1702f53990f57896dbbee9df58a8fc7ecd8a945a55461ed4bbb4f6401778 ;;
    darwin_amd64) digest=748ed26aa1d9b36de4a399671f6e77c48beda9a52c0d75f666a7e05e706423dd ;;
    darwin_arm64) digest=b122303ccc7d7439f928d9ba6a7e4835e8b9a65baa27f6016713c8f620883137 ;;
    *) die "Unsupported llama-swap build: ${os}_${arch}" ;;
  esac

  tmp_dir="$(mktemp -d)"
  url="https://github.com/mostlygeek/llama-swap/releases/download/${version}/llama-swap_${version#v}_${os}_${arch}.tar.gz"

  (
    trap 'rm -rf "$tmp_dir"' EXIT
    log "Installing llama-swap $version (${os}_${arch})"
    curl -fsSL -o "$tmp_dir/llama-swap.tar.gz" "$url"
    if [[ "$os" == darwin ]]; then
      printf '%s  %s\n' "$digest" "$tmp_dir/llama-swap.tar.gz" | shasum -a 256 -c -
    else
      printf '%s  %s\n' "$digest" "$tmp_dir/llama-swap.tar.gz" | sha256sum -c -
    fi
    tar -xzf "$tmp_dir/llama-swap.tar.gz" -C "$tmp_dir"
    install -m 0755 "$tmp_dir/llama-swap" "$HOME/.local/bin/llama-swap"
  )
}

install_uv() {
  if ! command -v uv >/dev/null 2>&1; then
    log "Installing uv"
    curl -fsSL https://astral.sh/uv/install.sh \
      | env UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh
  fi
}

install_qev() {
  if ! command -v qev >/dev/null 2>&1; then
    log "Installing qev (onejev)"
    uv tool install "qev @ git+https://github.com/OmniJev/OneJev.git"
  fi
}