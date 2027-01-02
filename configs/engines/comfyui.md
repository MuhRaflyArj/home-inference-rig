# ComfyUI Backend Integration (Optional)

Run ComfyUI behind `llama-swap` as an on-demand, loopback-only (`127.0.0.1:${PORT}`) `heavy`-group backend for **audio, image, and video generation** workflows so it never contends for VRAM with heavy LLMs.

## Configuration

Enable the `comfyui` entry in `settings.yaml` and point `params.cmd` at your local ComfyUI install (for example a wrapper script at `~/.local/bin/comfyui`, or your venv Python directly):

```yaml
models:
  comfyui:
    enabled: true
    profile: "media"
    engine: "custom"
    group: "heavy"
    cache_mode: "disk"
    source_type: "local"
    check_endpoint: "/system_stats"
    params:
      cmd: "~/src/ComfyUI/.venv/bin/python ~/src/ComfyUI/main.py --listen 127.0.0.1 --port {port}"
```

`scripts/lib/gateway.py` rejects `0.0.0.0` and requires both `127.0.0.1` and `{port}` in `params.cmd`.

Then regenerate the gateway config and restart the service:

```bash
./scripts/install/gateway.sh
./scripts/install/services.sh
```

## Calling ComfyUI Through the Gateway

`llama-swap` proxies custom backends under `/upstream/<model-id>/` with the same Bearer auth as all OpenAI endpoints:

```bash
curl -H "Authorization: Bearer $SERVER_API_KEY" \
  http://127.0.0.1:8080/upstream/comfyui/system_stats
```

Because `comfyui` belongs to `group: "heavy"` (`swap: true`, `exclusive: true`):
- Requesting `/upstream/comfyui/...` automatically evicts any active heavy LLM (`basalt` / `llama-server`) or `sd-server` before starting ComfyUI.
- Requesting a heavy LLM afterwards (or hitting `gateway.model_ttl`) cleanly shuts ComfyUI down and frees VRAM.
- `persistent` CPU/RAM models (embeddings, reranker, CPU STT) survive GPU swaps. Each unloads after its own idle timeout.

## Verification

```bash
./scripts/checks/comfyui.sh
```
