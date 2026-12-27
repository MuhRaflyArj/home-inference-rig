# Hermes Agent Client Setup

Configure Hermes Agent to use your `home-inference-rig` gateway over any transport (localhost, SSH tunnel, reverse proxy, or Tailscale Serve).

## 1. Set Environment Variables

Export the gateway URL and API key in your shell:

```bash
export GATEWAY_URL="http://127.0.0.1:8080"
export OPENAI_API_KEY="<your-SERVER_API_KEY>"
```

Or add them without `export` to `~/.hermes/.env` (`chmod 600`):

```env
GATEWAY_URL=http://127.0.0.1:8080
OPENAI_API_KEY=<your-SERVER_API_KEY>
```

Replace `GATEWAY_URL` with your remote gateway origin (no trailing `/v1`) when connecting through a reverse proxy or Tailscale Serve.

## 2. Copy `config.yaml`

Copy [`config.yaml`](config.yaml) to `~/.hermes/config.yaml` (or merge the `model` block into your existing config).

> Note: If your Hermes version does not expand `${GATEWAY_URL}` inside `config.yaml`, replace `${GATEWAY_URL}/v1` with your concrete `/v1` endpoint URL or run `hermes model` and choose **Custom endpoint**.

## 3. Switching Default Models

Match the model IDs defined in `settings.yaml`:

- **Default coding & reasoning (`heavy`):** `qwen3.8-27b` (`32768` context)
- **Vision / multimodal (`heavy`):** `qwen3.8-27b-vision` (`32768` context)
- **Fast / lightweight chat (`light`):** `kev-9b-v2` (`16384` context — co-resides with `light` models without triggering a `heavy` VRAM swap)
