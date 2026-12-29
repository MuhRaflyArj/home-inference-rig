#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "python-dotenv>=1.0",
# ]
# ///

from __future__ import annotations

import json
import sys
import urllib.error

from check_common import (
    SkipCheck,
    base_arg_parser,
    fetch_running,
    http_request,
    load_api_key,
    load_config,
    print_summary,
    resolve_target,
    run_check,
)


def parse_args():
    parser = base_arg_parser("comfyui.sh")
    parser.add_argument("--model", default="comfyui", help="Model ID for ComfyUI in settings.yaml (default: comfyui)")
    return parser.parse_args()


def check_system_stats(base_url: str, api_key: str, timeout: float, model: str) -> str:
    status, body = http_request(
        "GET",
        f"{base_url}/upstream/{model}/system_stats",
        timeout=timeout,
        api_key=api_key,
    )
    if status != 200:
        raise RuntimeError(f"/upstream/{model}/system_stats returned HTTP {status}: {body[:160]}")
    data = json.loads(body)
    if not isinstance(data, dict) or "system" not in data:
        raise RuntimeError(f"unexpected system_stats payload: {body[:160]}")
    return f"{model} system_stats OK"


def check_unauth(base_url: str, timeout: float, model: str) -> str:
    missing_status, _ = http_request("GET", f"{base_url}/upstream/{model}/system_stats", timeout=timeout)
    invalid_status, _ = http_request(
        "GET",
        f"{base_url}/upstream/{model}/system_stats",
        timeout=timeout,
        api_key="invalid-api-key",
    )
    if missing_status not in (401, 403) or invalid_status not in (401, 403):
        raise RuntimeError(f"expected 401/403, got missing={missing_status}, invalid={invalid_status}")
    return f"missing={missing_status}, invalid={invalid_status}"


def check_running_ready(base_url: str, api_key: str, timeout: float, model: str) -> str:
    running = fetch_running(base_url, api_key, timeout)
    if model not in running:
        raise RuntimeError(f"{model} not in /running ({sorted(running)})")
    return f"/running contains {model}"


def main() -> None:
    args = parse_args()
    cfg = load_config()
    model_cfg = cfg.get("models", {}).get(args.model)
    if not model_cfg or not model_cfg.get("enabled"):
        results: list[tuple[str, str, str]] = []
        run_check(results, "comfyui-config", lambda: (_ for _ in ()).throw(SkipCheck(f"{args.model} is missing or disabled in settings.yaml")))
        print_summary(results, "comfyui")
        return

    api_key = load_api_key()
    base_url, _ = resolve_target(cfg, args.remote)
    timeout = float(cfg.get("gateway", {}).get("health_check_timeout", 600))
    short_timeout = min(timeout, 30.0)
    mode = "remote" if args.remote else "local"
    print(f"[check] Running ComfyUI verification ({mode}) against {base_url}")

    results = []
    try:
        http_request("GET", f"{base_url}/v1/models", timeout=short_timeout, api_key=api_key)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise SystemExit(f"[check] ERROR: cannot reach gateway at {base_url}: {err}")

    run_check(results, "unauth-rejection", lambda: check_unauth(base_url, short_timeout, args.model))
    stats_ok = run_check(results, "system-stats", lambda: check_system_stats(base_url, api_key, timeout, args.model))
    if stats_ok:
        run_check(results, "running", lambda: check_running_ready(base_url, api_key, short_timeout, args.model))

    if print_summary(results, mode):
        sys.exit(1)


if __name__ == "__main__":
    main()
