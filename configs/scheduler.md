# Fair GPU queue

The service installer reads `scheduler.enabled` from settings.yaml. Copy the scheduler section from settings.example.yaml to opt in on existing installations. Regenerate the gateway configuration and run `./scripts/install/services.sh` after editing settings. Set `enabled: false` and reinstall the service to return to direct llama-swap.

The scheduled service uses uv, Python 3.11 or later and aiohttp. Keep the same client address and server key. Only the scheduler listens on the configured public loopback port. Its llama-swap child uses a temporary loopback port and a fresh internal key. The service stops if the child exits.

Use this mode for HTTP inference with explicit model IDs, including JSON, multipart uploads, event streams and `/upstream/<model>/`. Send a Bearer token or X-API-Key. Requests buffer up to 64 MiB each. Use direct mode for the administrative UI, model controls, WebSockets or very large uploads.

## Policy

The scheduler serializes requests in the heavy group. CPU models in the persistent group bypass it. Give every model that needs exclusive GPU access the group name `heavy`. Other custom groups bypass scheduling.

Each real model has a first-in, first-out queue shared by its aliases. While other models wait, one turn earns 30 seconds of service. A fast model may finish many requests. Model loading does not use credit. A long generation finishes and carries up to 120 seconds of debt into later turns. Idle time earns no extra credit.

After 120 seconds of waiting, an overdue model has priority at the next safe handoff. A deep backlog gets one overdue turn at a time. This is a scheduling threshold, not a response deadline. If only one model needs the GPU, it keeps running without a forced swap.

Each model can have 32 waiting requests in addition to active work. Excess requests receive HTTP 429 and a Retry-After header. The queue is in memory. A disconnect drops pending work. Restarting the service drops requests. Queue waits expire after 900 seconds by default. Backend requests have a one-hour timeout. Logs report queue, load and service seconds per model without prompt text.

Run `python -m unittest discover -s tests` with Python 3.11+, aiohttp, PyYAML and python-dotenv. Compare throughput, longest wait, 95th percentile wait and model switches on the target hardware before tuning.

## ComfyUI

Use the model ID `comfyui` or give the model that alias. Submit jobs over HTTP through `/upstream/comfyui/prompt`. The scheduler returns the prompt receipt immediately and holds the GPU until both the pending and running queues are empty. A disconnect after submission does not release the GPU. Status, history and cancellation calls still work. The backend must expose the standard ComfyUI `/queue` API.

The scheduler checks the queue every half second. If it cannot confirm that ComfyUI is idle, it logs a warning and retries every five seconds. To avoid holding the GPU indefinitely, tracking releases the slot after 12 consecutive failed checks or after `scheduler.workflow_timeout_seconds` (default 3600 seconds). Both limits are configurable. Check backend health before restarting the service. A restart can interrupt an active workflow.

## Caller timeouts

The default queue wait is 900 seconds. Startup allows 600 seconds plus 10 seconds for the readiness probe. A single backend request may take 3600 seconds. The checks allow 5200 seconds in total, including a margin. Health and authentication checks still use short timeouts. Set client and reverse proxy read timeouts above this combined budget for long jobs. In HAO set `HAO_INFERENCE_TIMEOUT_SECONDS=5200` when using the companion timeout change.

A 504 before inference starts indicates a wait or readiness timeout. No automatic retry occurs. After a stream starts, a broken upstream connection closes the response. Inspect partial output before submitting a new job.
