#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "python-dotenv>=1.0",
#   "pillow>=10.0",
# ]
# ///

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

import io
from PIL import Image

from pathlib import Path
import yaml
from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_PATH = REPO_ROOT / "settings.yaml"
ENV_PATH = REPO_ROOT / ".env"

class SkipCheck(Exception):
    pass

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="gateway.sh")
    parser.add_argument(
        "--remote",
        action="store_true",
        help="Verify remote ingress using server.base_url from settings.yaml",
    )

    return parser.parse_args()

def load_config() -> dict:
    if not SETTINGS_PATH.is_file():
        raise SystemExit("[check] ERROR: settings.yaml not found.")
    
    return yaml.safe_load(stream=SETTINGS_PATH.read_text(encoding="utf-8"))
    
def load_api_key() -> str:
    if not ENV_PATH.is_file():
        raise SystemExit("[check] ERROR: .env not found.")
    
    api_key = (dotenv_values(ENV_PATH).get("SERVER_API_KEY") or "").strip()
    if not api_key or api_key == "<token_here>":
        raise SystemExit("[check] ERROR: SERVER_API_KEY is missing, empty, or placeholder.")

    return api_key

def parse_listen(address: str) -> tuple[str, int]:
    ip, sep, port = address.strip().rpartition(":")
    
    if not sep or ip != "127.0.0.1" or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise SystemExit(f"[check] ERROR: server.gateway_listen must be 127.0.0.1:<port>, got {address}")
        
    return ip, int(port)

def is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False

def resolve_target(cfg: dict, remote: bool) -> tuple[str, int | None]:
    server = cfg["server"]
    if not remote:
        host, port = parse_listen(str(server.get("gateway_listen", "127.0.0.1:8080")))
        return f"http://{host}:{port}", port
    
    base_url = str(server.get("base_url", "")).strip().rstrip("/")
    parsed = urllib.parse.urlparse(base_url)

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SystemExit(f"[check] ERROR: server.base_url must be a valid http url, got {base_url}")
    
    if is_loopback_host(parsed.hostname):
        raise SystemExit(f"[check] ERROR: --remote cannot target loopback URL {base_url}. Set server.base_url in settings.yaml")
    
    return base_url, None

def http_request(
    method: str,
    url: str,
    *,
    timeout: float,
    api_key: str | None = None,
    payload: dict | None = None,
) -> tuple[int, str]:
    headers = {"Accept": "application/json"}
    data = None

    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="replace")

def chat_completion(base_url: str, api_key: str, timeout: float, payload: dict) -> dict:
    status, body = http_request("POST", f"{base_url}/v1/chat/completions", timeout=timeout, api_key=api_key, payload=payload)
    if status != 200:
        raise RuntimeError(f"{payload['model']} returned HTTP {status}: {body[:160]}")

    return json.loads(body)["choices"][0]["message"]

def fetch_running(base_url: str, api_key: str, timeout: float) -> set[str]:
    status, body = http_request("GET", f"{base_url}/running", timeout=timeout, api_key=api_key)
    if status != 200:
        raise RuntimeError(f"GET /running returned HTTP {status}: {body[:160]}")

    data = json.loads(body)
    if isinstance(data, dict) and "running" in data:
        items = data["running"]
    elif isinstance(data, dict):
        items = [data]
    else:
        items = data

    running = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("model") or item.get("id")
        if model_id and item.get("state") == "ready":
            running.add(str(model_id))
    return running

def make_mock_image(size: tuple[int, int]=(16,16), rgb: tuple[int, int, int]=(220, 30, 30)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")

def check_loopback_binding(port: int) -> str:
    system = platform.system()
    if system == "Linux":
        cmd, col, skip = ["ss", "-ltnH", f"sport = :{port}"], 3, 0
    elif system == "Darwin":
        cmd, col, skip = ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], 8, 1
    else:
        raise RuntimeError(f"unsupported OS: {system}")

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout).strip() or f"no listener on port {port}")

    addrs = [
        parts[col]
        for line in res.stdout.splitlines()[skip:]
        if len(parts := line.split()) > col
    ]
    if not addrs:
        raise RuntimeError(f"no listener found on port {port}")

    bad = [a for a in addrs if a != f"127.0.0.1:{port}"]
    if bad:
        raise RuntimeError(f"non-loopback bindings detected: {', '.join(bad)}")

    return f"listening strictly on 127.0.0.1:{port}"

def check_unauth(base_url: str, timeout: float, missing_status: int, missing_body: str) -> str:
    invalid_status, _ = http_request("GET", f"{base_url}/v1/models", timeout=timeout, api_key="invalid-api-key")
    if missing_status not in (401, 403) or invalid_status not in (401, 403):
        raise RuntimeError(f"expected 401/403, got missing={missing_status} ({missing_body[:80]}), invalid={invalid_status}")

    return f"missing={missing_status}, invalid={invalid_status}"

def check_models_list(base_url: str, api_key: str, timeout: float, expected: list[str]) -> str:
    status, body = http_request("GET", f"{base_url}/v1/models", timeout=timeout, api_key=api_key)
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {body[:160]}")

    listed = {m["id"] for m in json.loads(body).get("data", []) if "id" in m}
    
    missing = [m for m in expected if m not in listed]
    if missing:
        raise RuntimeError(f"enabled defaults missing from /v1/models: {', '.join(missing)}")

    return f"{len(listed)} models listed"

def check_chat(base_url: str, api_key: str, timeout: float, model: str | None, max_tokens: int = 512) -> str:
    if not model:
        raise SkipCheck("model is missing or disabled in settings.yaml")

    msg = chat_completion(
        base_url,
        api_key,
        timeout,
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with the single word OK"}],
            "temperature": 0,
            "max_tokens": max_tokens,
        },
    )

    content = (msg.get("content") or "").strip()
    if not content:
        raise RuntimeError(f"{model} returned empty content")

    return f"{model} -> {content[:60]!r}"

def check_tool_calling(base_url: str, api_key: str, timeout: float, model: str | None, models_cfg: dict) -> str:
    if not model:
        raise SkipCheck("defaults.chat_model is missing or disabled in settings.yaml")
    if not models_cfg[model].get("params", {}).get("jinja"):
        raise SkipCheck(f"{model} does not have params.jinja enabled")

    msg = chat_completion(
        base_url,
        api_key,
        timeout,
        {
            "model": model,
            "messages": [{"role": "user", "content": "What is the weather in Tokyo?"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "description": "Get current weather for a city",
                        "parameters": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                        },
                    },
                }
            ],
            "tool_choice": {"type": "function", "function": {"name": "get_weather"}},
            "temperature": 0,
            "max_tokens": 512
        },
    )

    calls = msg.get("tool_calls") or []
    if not calls:
        raise RuntimeError(f"{model} returned no tool_calls")

    fn = calls[0].get("function") or {}
    parsed = json.loads(fn.get("arguments") or "{}")

    if fn.get("name") != "get_weather" or not isinstance(parsed, dict):
        raise RuntimeError(f"unexpected tool call: {fn}")

    return f"{model} called get_weather({parsed})"


def check_vision(base_url: str, api_key: str, timeout: float, model: str | None) -> str:
    if not model:
        raise SkipCheck("defaults.vision_model is missing or disabled in settings.yaml")

    msg = chat_completion(
        base_url,
        api_key,
        timeout,
        {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What color is this image? Answer in one word."},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{make_mock_image()}"}},
                    ],
                }
            ],
            "temperature": 0,
            "max_tokens": 512,
        },
    )

    content = (msg.get("content") or "").strip()
    if not content:
        raise RuntimeError(f"{model} returned empty content")
    if "red" not in content.lower():
        raise RuntimeError(f"{model} did not identify the solid red test image: {content[:60]!r}")

    return f"{model} -> {content[:60]!r}"

def check_coexistence(
    base_url: str,
    api_key: str,
    timeout: float,
    chat_model: str | None,
    light_model: str | None,
    models_cfg: dict,
    groups_cfg: dict,
) -> str:
    if not (chat_model and light_model and chat_model != light_model):
        raise SkipCheck("requires both chat_model and light_chat_model to be enabled and loaded")

    light_group = models_cfg[light_model]["group"]
    if light_group == models_cfg[chat_model]["group"] or groups_cfg.get(light_group, {}).get("exclusive", True):
        raise SkipCheck(f"{light_model} group {light_group} is not non-exclusive across groups")

    running = fetch_running(base_url, api_key, timeout)
    if not {chat_model, light_model}.issubset(running):
        raise RuntimeError(f"expected {chat_model} and {light_model} in /running, got {sorted(running)}")
    
    return f"coexisting in /running: {sorted(running)}"

def check_group_swap(
    base_url: str,
    api_key: str,
    timeout: float,
    vision_model: str | None,
    prior_loaded: list[str],
    models_cfg: dict,
    groups_cfg: dict,
) -> str:
    if not (vision_model and prior_loaded):
        raise SkipCheck("requires vision_model and at least one prior model to be loaded")

    vision_group_name = models_cfg[vision_model]["group"]
    vision_group = groups_cfg.get(vision_group_name, {})

    swaps = vision_group.get("swap", True)
    exclusive = vision_group.get("exclusive", True)

    expected_evicted = []
    for model in prior_loaded:
        same_group = models_cfg[model]["group"] == vision_group_name
        if (same_group and swaps) or (not same_group and exclusive):
            expected_evicted.append(model)

    if not expected_evicted:
        raise SkipCheck(f"group '{vision_group_name}' does not swap/evict prior models")

    running = fetch_running(base_url, api_key, timeout)
    still_present = [m for m in expected_evicted if m in running]

    if vision_model not in running or still_present:
        raise RuntimeError(f"expected {vision_model} (evicting {expected_evicted}), got /running={sorted(running)}")
    
    return f"{vision_model} active; evicted {', '.join(expected_evicted)} (/running={sorted(running)})"

def log_resources(cfg: dict):
    print("\n=== Server GPU / RAM Usage ===")
    system = platform.system()
    if system == "Linux":
        
        if shutil.which("nvidia-smi"):
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader"],
                capture_output=True,
                text=True,
            )
        
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.strip().splitlines():
                    print(f"GPU: {line}")
        
        if shutil.which("free"):
            res = subprocess.run(["free", "-h"], capture_output=True, text=True)
            if res.returncode == 0:
                print(res.stdout.strip())
        
        ram_dir = Path(cfg["server"].get("ram_cache_dir", "/mnt/ramcache")).expanduser()
        
        if ram_dir.is_dir() and shutil.which("df"):
            res = subprocess.run(["df", "-h", str(ram_dir)], capture_output=True, text=True)
            if res.returncode == 0:
                print(res.stdout.strip())
    
    elif system == "Darwin":
        res = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True)
        
        if res.returncode == 0 and res.stdout.strip().isdigit():
            print(f"Unified Memory Total: {int(res.stdout.strip()) / (1024**3):.1f} GiB")
        
        if shutil.which("memory_pressure"):
            res = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip():
                print(res.stdout.strip())
        
        elif shutil.which("vm_stat"):
            res = subprocess.run(["vm_stat"], capture_output=True, text=True)
            if res.returncode == 0:
                print("\n".join(res.stdout.strip().splitlines()[:6]))

def run_check(results: list[tuple[str, str, str]], name: str, fn: Callable[[], str]) -> bool:
    try:
        detail = fn()
        results.append(("PASS", name, detail))
    
        print(f"[PASS] {name}: {detail}")
        return True
    
    except SkipCheck as err:
        results.append(("SKIP", name, str(err)))
    
        print(f"[WARN] {name}: {err}")
        return False
    
    except Exception as err:
        results.append(("FAIL", name, str(err)))
    
        print(f"[FAIL] {name}: {err}")
        return False

def check_running(base_url: str, api_key: str, timeout: float, model: str) -> str:
    running = fetch_running(base_url, api_key, timeout)
    if model not in running:
        raise RuntimeError(f"{model} not in /running ({sorted(running)})")
    return f"/running contains {model} ({sorted(running)})"


def run_loopback_check(results: list[tuple[str, str, str]], port: int) -> bool:
    return run_check(results, "loopback-binding", lambda: check_loopback_binding(port))


def run_unauth_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    timeout: float,
    missing_status: int,
    missing_body: str,
) -> bool:
    return run_check(
        results,
        "unauth-rejection",
        lambda: check_unauth(base_url, timeout, missing_status, missing_body),
    )


def run_models_list_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    expected: list[str],
) -> bool:
    return run_check(
        results,
        "models-list",
        lambda: check_models_list(base_url, api_key, timeout, expected),
    )


def run_chat_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
) -> bool:
    return run_check(results, "chat", lambda: check_chat(base_url, api_key, timeout, model))


def run_tool_calling_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    models_cfg: dict,
) -> bool:
    return run_check(
        results,
        "tool-calling",
        lambda: check_tool_calling(base_url, api_key, timeout, model, models_cfg),
    )


def run_running_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    model: str,
) -> bool:
    return run_check(results, "running-chat", lambda: check_running(base_url, api_key, timeout, model))


def run_light_chat_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
) -> bool:
    return run_check(
        results,
        "light-chat",
        lambda: check_chat(base_url, api_key, timeout, model, max_tokens=256),
    )


def run_coexistence_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    chat_model: str | None,
    light_model: str | None,
    models_cfg: dict,
    groups_cfg: dict,
) -> bool:
    return run_check(
        results,
        "group-coexistence",
        lambda: check_coexistence(
            base_url,
            api_key,
            timeout,
            chat_model,
            light_model,
            models_cfg,
            groups_cfg,
        ),
    )


def run_vision_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
) -> bool:
    return run_check(results, "vision", lambda: check_vision(base_url, api_key, timeout, model))


def run_group_swap_check(
    results: list[tuple[str, str, str]],
    base_url: str,
    api_key: str,
    timeout: float,
    vision_model: str | None,
    prior_loaded: list[str],
    models_cfg: dict,
    groups_cfg: dict,
) -> bool:
    return run_check(
        results,
        "group-swap",
        lambda: check_group_swap(
            base_url,
            api_key,
            timeout,
            vision_model,
            prior_loaded,
            models_cfg,
            groups_cfg,
        ),
    )


def main():
    args = parse_args()
    cfg = load_config()
    api_key = load_api_key()
    base_url, local_port = resolve_target(cfg, args.remote)

    timeout = float(cfg.get("gateway", {}).get("health_check_timeout", 600))
    short_timeout = min(timeout, 30.0)

    models_cfg = cfg.get("models", {})
    groups_cfg = cfg.get("groups", {})
    defaults = cfg.get("defaults", {})

    def enabled_default(key: str) -> str | None:
        model_id = defaults.get(key)
        return model_id if model_id and models_cfg.get(model_id, {}).get("enabled") else None

    chat_model = enabled_default("chat_model")
    light_model = enabled_default("light_chat_model")
    vision_model = enabled_default("vision_model")

    if not any((chat_model, light_model, vision_model)):
        raise SystemExit("[check] ERROR: no enabled LLM defaults (chat_model, light_chat_model, vision_model) in settings.yaml")

    mode = "remote" if args.remote else "local"
    print(f"[check] Running gateway verification ({mode}) against {base_url}")

    try:
        unauth_status, unauth_body = http_request("GET", f"{base_url}/v1/models", timeout=short_timeout)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise SystemExit(f"[check] ERROR: cannot reach gateway at {base_url}: {err}")

    results: list[tuple[str, str, str]] = []
    if not args.remote and local_port is not None:
        run_loopback_check(results, local_port)

    run_unauth_check(results, base_url, short_timeout, unauth_status, unauth_body)
    run_models_list_check(
        results,
        base_url,
        api_key,
        short_timeout,
        [m for m in (chat_model, light_model, vision_model) if m],
    )

    chat_ok = run_chat_check(results, base_url, api_key, timeout, chat_model)
    tool_ok = run_tool_calling_check(results, base_url, api_key, timeout, chat_model, models_cfg)

    chat_loaded = chat_ok or tool_ok
    if chat_loaded and chat_model:
        run_running_check(results, base_url, api_key, short_timeout, chat_model)

    light_loaded = run_light_chat_check(results, base_url, api_key, timeout, light_model)
    run_coexistence_check(
        results,
        base_url,
        api_key,
        short_timeout,
        chat_model if chat_loaded else None,
        light_model if light_loaded else None,
        models_cfg,
        groups_cfg,
    )

    vision_loaded = run_vision_check(results, base_url, api_key, timeout, vision_model)
    prior_loaded = [m for m, ok in ((chat_model, chat_loaded), (light_model, light_loaded)) if m and ok and m != vision_model]
    run_group_swap_check(
        results,
        base_url,
        api_key,
        short_timeout,
        vision_model if vision_loaded else None,
        prior_loaded,
        models_cfg,
        groups_cfg,
    )

    if not args.remote:
        log_resources(cfg)

    passed = sum(1 for s, _, _ in results if s == "PASS")
    failed = sum(1 for s, _, _ in results if s == "FAIL")
    skipped = sum(1 for s, _, _ in results if s == "SKIP")
    print(f"\n=== Summary ({mode}) ===")
    for status, name, detail in results:
        print(f"  {status:<4}  {name:<18} {detail}")
    print(f"\nTotal: {passed} passed, {failed} failed, {skipped} skipped")

    if failed:
        sys.exit(1)

if __name__ == "__main__":
    main()
