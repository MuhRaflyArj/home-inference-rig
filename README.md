# home-inference-rig

An open-source, portable multi-modal AI inference gateway and hardware-accelerated video rendering rig for **Ubuntu (NVIDIA CUDA)** and **macOS (Apple Silicon / Metal)**.

It combines local LLM, vision, image generation, text-to-speech, and programmatic video rendering behind a single, VRAM-aware orchestration layer—designed to run cleanly on a home GPU workstation or Apple Silicon machine and expose services safely over your preferred remote transport.

## What to Expect in the Final Project

- **Unified AI Inference Gateway (`llama-swap`):** A single OpenAI-compatible API endpoint (`127.0.0.1:8080`) that automatically loads, unloads, and swaps models on demand across:
  - **Text & Vision LLMs** via `llama.cpp` (`llama-server`)
  - **Image Generation** via `stable-diffusion.cpp` (`sd-server`)
    - **Text-to-Speech (TTS)** via native `llama.cpp` (`llama-server` / `llama-tts`) running Qwen3-TTS GGUF models with CUDA on Ubuntu and Metal on macOS, without Docker or Python TTS virtual environments.
- **Hardware-Accelerated Video Rendering (`remotion/`):** A local Fastify render worker (`127.0.0.1:3001`) that turns structured storyboards, generated images, and synthesized voiceovers into rendered `.mp4` videos using Remotion and `ffmpeg`.
- **MCP Server & CLI (`mcp-server/`):** A local `stdio` Model Context Protocol server (`server-mcp`) and CLI (`server-render`) so coding agents and editors can trigger multi-modal generation and video renders directly.
- **Portable Setup & Verification (`scripts/` & `configs/`):** Idempotent installers, health/smoke-test checks, service templates (`systemd --user` / `launchd`), and client config templates.
- **Loopback-First Security:** All inference and render services bind strictly to `127.0.0.1` with API key authentication, delegating remote access to your chosen ingress layer (SSH tunnel, Caddy/Nginx reverse proxy, or Tailscale).

## Customizing `settings.yaml`

`settings.yaml` is the single source of truth for non-secret configuration (secrets such as `SERVER_API_KEY` and optional `HF_TOKEN` live in `.env`, never in `settings.yaml`).

1. Copy the example config and secrets file if they do not exist yet:
   ```bash
   cp settings.example.yaml settings.yaml
   cp .env.example .env
   chmod 600 .env
   ```
2. Edit `settings.yaml` to match your host:
   - **`server`**: Loopback bind addresses (`gateway_listen`, `worker_listen`), client URLs (`base_url`, `render_base_url`), binary directory (`bin_dir`), model storage path (`models_dir`), and Linux `tmpfs` target (`ram_cache_dir`).
   - **`gateway`**: Model startup timeout (`health_check_timeout`) and idle unload timeout (`model_ttl`).
   - **`groups`**: VRAM swapping policies (`heavy` uses `swap: true, exclusive: true`; `light` uses `swap: false, exclusive: false`).
   - **`models`**: Enable/disable models (`enabled: true | false`), adjust context window / GPU layers / Jinja tool calling, or add your own GGUF entries.
   - **`defaults`**: Default model IDs used by verification checks and client integrations (`chat_model`, `vision_model`, `light_chat_model`, etc.).
3. Apply changes by regenerating the gateway config and restarting the service:
   ```bash
   ./scripts/install/gateway.sh
   ./scripts/install/services.sh
   ```

## Per-Model Cache Modes (`disk` vs `ram`)

Each model in `settings.yaml` configures its own `cache_mode`:

- **`disk`**: Loads weights directly from `server.models_dir` with mmap disabled (`--load-mode none`). Recommended for HDDs, low-RAM hosts, or macOS.
- **`ram` (Linux opt-in)**: Loads weights from `server.ram_cache_dir` (a Linux `tmpfs` mount) with mmap enabled for faster swaps. Run `./scripts/install/ram_cache.sh` to mount `tmpfs` and sync enabled `cache_mode: ram` models (supports `--mount-only`, `--sync-only`, and `--dry-run`). On macOS or when no models use `ram`, it exits `0` as a fast no-op.

## Remote Access Options

Services bind strictly to `127.0.0.1`. Choose one ingress method and update `server.base_url` in `settings.yaml` accordingly:

- **Localhost (default):** Connect directly to `http://127.0.0.1:8080` and `http://127.0.0.1:3001`.
- **SSH Tunnel:** Forward ports from your client machine using [`configs/ingress/ssh-tunnel.example`](configs/ingress/ssh-tunnel.example) (`ssh -N -L 127.0.0.1:8080:127.0.0.1:8080 ...`).
- **Reverse Proxy (Caddy / Nginx):** Terminate TLS and proxy `/` to `127.0.0.1:8080` and `/render/*` to `127.0.0.1:3001` (with `/ui` blocked by default) using [`configs/ingress/Caddyfile.example`](configs/ingress/Caddyfile.example) or [`configs/ingress/nginx.conf.example`](configs/ingress/nginx.conf.example).
- **Tailscale Serve (optional):** Run `./scripts/ingress/tailscale.sh` to expose HTTPS over your tailnet and update `server.base_url` automatically. Restrict access with [`configs/ingress/tailscale-acl.example.json`](configs/ingress/tailscale-acl.example.json).

### Verifying the Gateway

Run the verification script locally on the server or against your configured remote `server.base_url`:

```bash
./scripts/checks/gateway.sh          # Local loopback, auth, chat/tools/vision, group swap, and GPU/RAM check
./scripts/checks/gateway.sh --remote # Remote ingress auth, chat/tools/vision, and group swap check
```

## Client Setup & Verification

Configure a client machine (laptop or workstation) to connect over localhost, an SSH tunnel, a reverse proxy, or Tailscale Serve:

1. Provision `~/.config/server.env` (`0600`) and add shell sourcing automatically:
   ```bash
   ./scripts/install/client.sh --url https://your-gateway.example.com --api-key "$SERVER_API_KEY"
   ```
2. Verify environment exports, `/v1/models`, `/v1/embeddings`, and `/v1/chat/completions` tool calling:
   ```bash
   ./scripts/checks/client.sh
   ./scripts/checks/client.sh --url http://127.0.0.1:8080 --model qwen3.8-27b --embedding-model qwen3-vl-embedding-2b
   ```
   When run outside a configured repo (without `settings.yaml`), `scripts/checks/client.sh` auto-detects embedding and chat models from `/v1/models` unless overridden via `--model` / `--embedding-model`.

### Client Configuration Templates

- **OpenCode:** [`configs/clients/opencode.json`](configs/clients/opencode.json)
- **Hermes Agent:** [`configs/clients/hermes/README.md`](configs/clients/hermes/README.md)
- **Obsidian Vault RAG:** [`configs/clients/obsidian.md`](configs/clients/obsidian.md)

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
