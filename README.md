# home-inference-rig

An open-source, portable multi-modal AI inference gateway for **Ubuntu (NVIDIA CUDA)** and **macOS (Apple Silicon / Metal)**.

It is the central local AI backend that hosts, orchestrates, and serves models and API requests for:

- **Coding & agent CLIs** (OpenCode, Hermes)
- **Self-hosted Docker apps** (Dify, Khoj, Paperclip)
- **Obsidian & local RAG** (embeddings + reranking)
- **Media & transcription workflows** (TTS, STT, image generation)
- **Optional ComfyUI workflows** (audio, image, and video generation via `engine: "custom"`)

## What You Get

- **Unified AI Inference Gateway (`llama-swap`):** A single API endpoint (`127.0.0.1:8080`) that automatically loads, unloads, and swaps models on demand across:
  - **LLMs & Vision** via `basalt` (Blackwell-optimized primary LLMs) and `llama.cpp` (`llama-server`, portable CUDA/Metal fallback) — `/v1/chat/completions`
  - **Embeddings** (`qwen3-vl-embedding-2b`, `/v1/embeddings`) via `llama.cpp` (`llama-server`)
  - **Reranking** (`qwen3-reranker-4b`, `/v1/rerank`) via `llama.cpp` (`llama-server --reranking`)
  - **Multimodal Decisions** (`onejev-9b`, `/v1/systemone`) via `qev` (wrapping `llama-server`)
  - **Text-to-Speech (TTS)** (`qwen3-tts`, `/v1/audio/speech`) via native `llama.cpp` (`llama-server` / `llama-tts`) on CUDA and Metal
  - **Speech-to-Text (STT)** (`faster-whisper-large-v3-turbo`, `/v1/audio/transcriptions`) via a PEP 723 `faster-whisper` engine (`scripts/engines/whisper_server.py`) with `verbose_json` word timestamps — CUDA or CPU (`int8`), no separate OS service
  - **Image Generation** (`flux`, optional `sd-krea`, `/v1/images/generations`) via `stable-diffusion.cpp` (`sd-server`)
  - **Custom Backends** (`engine: "custom"`, e.g. optional ComfyUI for audio/image/video generation) with enforced `127.0.0.1:${PORT}` binding
- **Portable Setup & Verification (`scripts/` & `configs/`):** Idempotent installers, health/smoke-test checks, service templates (`systemd --user` / `launchd`), and client config templates.
- **Loopback-First Security:** All inference services bind strictly to `127.0.0.1` with API key authentication, delegating remote access to your chosen ingress layer (SSH tunnel, Caddy/Nginx reverse proxy, or Tailscale).

## Server Setup & Verification

1. Copy the example config if `settings.yaml` does not exist yet (keep existing `settings.yaml` and `.env` files on upgrades):
   ```bash
   cp settings.example.yaml settings.yaml
   ```
   Supply the executable `~/.local/bin/basalt` and both local files `~/models/basalt/muse-glimmer-30b.basalt` and `~/models/basalt/qwen4-35b.basalt` (the installer does not provide these; adjust `server.bin_dir` and `params.model_path` if needed).

   Leave `.env` absent to let the gateway generate a private `SERVER_API_KEY`. If you need gated downloads, copy `.env.example` to `.env`, run `chmod 600 .env`, and set both `SERVER_API_KEY` (generate with `openssl rand -hex 32`) and `HF_TOKEN`. Use the same server key for HAO's `PRIMARY_API_KEY`.
2. Install native runtimes (`llama.cpp`, `stable-diffusion.cpp`, `llama-swap`, `uv`, `ffmpeg`) and verify the host toolchain:
   ```bash
   ./scripts/install/core.sh
   ./scripts/checks/host.sh
   ```
3. Download enabled models, generate the `llama-swap` config, optionally sync `cache_mode: ram` models (Linux `tmpfs`), and install the background service (`systemd --user` or `launchd`):
   ```bash
   ./scripts/install/models.sh
   ./scripts/install/gateway.sh
   ./scripts/install/ram_cache.sh # Linux opt-in; no-op on macOS or when all models use disk
   ./scripts/install/services.sh
   ```
4. Verify the server health, gateway, and multimodal endpoints:
   ```bash
   ./scripts/checks/healthcheck.sh         # Fast read-only post-reboot check (services, tmpfs, bindings, auth, /v1/models, GPU/RAM)
   ./scripts/checks/healthcheck.sh --full  # Also chains host.sh, gateway.sh, and multimodal.sh
   ./scripts/checks/gateway.sh             # Local loopback, auth, chat/tools/vision, group swap, and GPU/RAM check
   ./scripts/checks/gateway.sh --remote    # Remote ingress auth, chat/tools/vision, and group swap check
   ./scripts/checks/multimodal.sh          # TTS, optional light chat, embeddings, co-residency, image generation, and swaps
   ./scripts/checks/multimodal.sh --remote # Remote multimodal verification
   ./scripts/checks/stt.sh                  # STT transcription, word timestamps, auth rejection
   ```

## Customizing `settings.yaml`

`settings.yaml` is the single source of truth for non-secret configuration (secrets such as `SERVER_API_KEY` and optional `HF_TOKEN` live in `.env`, never in `settings.yaml`).

- **`server`**: Loopback bind address (`gateway_listen`), client URL (`base_url`), binary directory (`bin_dir`), model storage path (`models_dir`), and Linux `tmpfs` target (`ram_cache_dir`).
- **`gateway`** sets the startup timeout (`health_check_timeout`) and default idle timeout (`model_ttl`, 1800 seconds). A model's own `ttl` takes precedence.
- **`groups`** controls which models can run together. The example loads one `heavy` model at a time. Switching heavy models leaves the `persistent` CPU models running.
- **`models`**: Enable/disable models (`enabled: true | false`), adjust context window / GPU layers / Jinja tool calling, or add your own GGUF entries.
- **`defaults`**: Default model IDs used by verification checks and client integrations (`chat_model`, `vision_model`, `embedding_model`, `reranker_model`, `decision_model`, `tts_model`, `stt_model`, `image_model`).

The example loads embeddings, reranking and CPU transcription on demand. Each unloads after 1200 idle seconds (20 minutes). To use 10 minutes, set `ttl: 600` on the model, next to `group`. Set `ttl: 0` to disable idle unloading. Existing installations keep their current settings until you edit `settings.yaml`.

For a custom group, add an entry under `groups` and assign at least one enabled model to it. The generator omits empty groups. For example:

```yaml
groups:
  light:
    swap: false
    exclusive: false
```

A light model can start while a heavy model runs. Starting an exclusive heavy model can evict the light model. Test both orders before sharing GPU memory.

Apply changes by regenerating the gateway config and restarting the service:
```bash
./scripts/install/gateway.sh
./scripts/install/services.sh
```

## Per-Model Cache Modes (`disk` vs `ram`)

Each model in `settings.yaml` configures its own `cache_mode`:

- **`disk`**: Loads weights directly from `server.models_dir` with mmap disabled (`--load-mode none`). Recommended for HDDs, low-RAM hosts, or macOS.
- **`ram` (Linux opt-in)**: Loads weights from the `hir/` subdirectory of `server.ram_cache_dir` (a Linux `tmpfs` mount) with mmap enabled for faster swaps. Run `./scripts/install/ram_cache.sh` to mount `tmpfs` and sync enabled `cache_mode: ram` models (supports `--mount-only`, `--sync-only`, and `--dry-run`). On macOS it does nothing. Linux removes only previously tracked copies when you disable RAM models. After upgrading, regenerate the gateway config and sync the cache before restarting. Older copies outside `hir/` remain until you remove them or reboot.

## Remote Access Options

Services bind strictly to `127.0.0.1`. Choose one ingress method and update `server.base_url` in `settings.yaml` accordingly:

- **Localhost (default):** Connect directly to `http://127.0.0.1:8080`.
- **SSH Tunnel:** Forward port `8080` from your client machine using [`configs/ingress/ssh-tunnel.example`](configs/ingress/ssh-tunnel.example) (`ssh -N -L 127.0.0.1:8080:127.0.0.1:8080 ...`).
- **Reverse Proxy (Caddy / Nginx):** Terminate TLS and proxy `/` to `127.0.0.1:8080` (with `/ui` blocked by default) using [`configs/ingress/Caddyfile.example`](configs/ingress/Caddyfile.example) or [`configs/ingress/nginx.conf.example`](configs/ingress/nginx.conf.example).
- **Tailscale Serve (optional):** Run `./scripts/ingress/tailscale.sh` to expose HTTPS over your tailnet and update `server.base_url` automatically. Restrict access with [`configs/ingress/tailscale-acl.example.json`](configs/ingress/tailscale-acl.example.json).

### Docker Compose Apps on the Same Host

Keep `llama-swap` strictly bound to `127.0.0.1:8080` (never `0.0.0.0`) when connecting local Docker Compose apps (`Dify`, `Khoj`, `Paperclip`, `Hermes`):

- **Recommended — Tailscale Serve HTTPS:** Run `./scripts/ingress/tailscale.sh` and point each container's OpenAI base URL to `https://<host>.<tailnet>.ts.net/v1` with `SERVER_API_KEY`.
- **Host networking (Linux):** Set `network_mode: host` on the service container that needs gateway access and target `http://127.0.0.1:8080/v1` directly.
- **Reverse proxy on a loopback-scoped bridge:** Terminate TLS on Caddy/Nginx listening on the Docker bridge IP (never `0.0.0.0`) and proxy to `http://127.0.0.1:8080`.

## Client Setup & Verification

Configure a client machine (laptop or workstation) to connect over localhost, an SSH tunnel, a reverse proxy, or Tailscale Serve:

1. Provision `~/.config/server.env` (`0600`) and add shell sourcing automatically:
   ```bash
   ./scripts/install/client.sh --url https://your-gateway.example.com --api-key "$SERVER_API_KEY"
   ```
2. Verify environment exports, `/v1/models`, `/v1/embeddings`, and `/v1/chat/completions` tool calling:
   ```bash
   ./scripts/checks/client.sh
   ./scripts/checks/client.sh --url http://127.0.0.1:8080 --model qwen4-35b --embedding-model qwen3-vl-embedding-2b
   ```
   When run outside a configured repo (without `settings.yaml`), `scripts/checks/client.sh` auto-detects embedding and chat models from `/v1/models` unless overridden via `--model` / `--embedding-model`.

### Client Configuration Templates

- **OpenCode:** [`configs/clients/opencode.json`](configs/clients/opencode.json)
- **Hermes Agent:** [`configs/clients/hermes/README.md`](configs/clients/hermes/README.md)
- **Obsidian Vault RAG:** [`configs/clients/obsidian.md`](configs/clients/obsidian.md)

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
