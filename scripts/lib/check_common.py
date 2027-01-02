from __future__ import annotations

import argparse
import base64
import io
import ipaddress
import json
import math
import platform
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path

import yaml
from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_PATH = REPO_ROOT / "settings.yaml"
ENV_PATH = REPO_ROOT / ".env"


class SkipCheck(Exception):
    pass


class WarnCheck(Exception):
    pass


def base_arg_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument(
        "--remote",
        action="store_true",
        help="Verify remote ingress using server.base_url from settings.yaml",
    )
    return parser


def load_config() -> dict:
    if not SETTINGS_PATH.is_file():
        raise SystemExit("[check] ERROR: settings.yaml not found.")
    return yaml.safe_load(stream=SETTINGS_PATH.read_text(encoding="utf-8"))


def positive_timeout(value, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number <= 0:
        return default
    return number


def inference_timeout(cfg: dict) -> float:
    """Allow time for a queue wait, a cold start and a complete response."""
    if not isinstance(cfg, dict):
        cfg = {}
    gateway = cfg.get("gateway")
    load = positive_timeout(
        gateway.get("health_check_timeout", 600) if isinstance(gateway, dict) else 600,
        600,
    )
    scheduler = cfg.get("scheduler")
    if not isinstance(scheduler, dict) or not scheduler.get("enabled"):
        return load
    wait = positive_timeout(scheduler.get("queue_timeout_seconds", 900), 900)
    return wait + load + 3600 + 100


def load_api_key() -> str:
    if not ENV_PATH.is_file():
        raise SystemExit("[check] ERROR: .env not found.")
    api_key = (dotenv_values(ENV_PATH).get("SERVER_API_KEY") or "").strip()
    if not api_key or api_key == "<token_here>":
        raise SystemExit("[check] ERROR: SERVER_API_KEY is missing, empty, or placeholder.")
    return api_key


def enabled_default(cfg: dict, key: str) -> str | None:
    model_id = cfg.get("defaults", {}).get(key)
    return model_id if model_id and cfg.get("models", {}).get(model_id, {}).get("enabled") else None


def parse_listen(address: str) -> tuple[str, int]:
    ip, sep, port = address.strip().rpartition(":")
    if not sep or ip != "127.0.0.1" or not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise SystemExit(f"[check] ERROR: server.gateway_listen must be 127.0.0.1:<port>, got '{address}'")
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
        raise SystemExit(
            f"[check] ERROR: --remote cannot target loopback URL {base_url}. Set server.base_url in settings.yaml"
        )
    return base_url, None


def http_request(
    method: str,
    url: str,
    *,
    timeout: float,
    api_key: str | None = None,
    payload: dict | None = None,
    accept: str = "application/json",
    raw: bool = False,
) -> tuple[int, bytes | str]:
    headers = {"Accept": accept}
    data = None
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, body = resp.status, resp.read()
    except urllib.error.HTTPError as err:
        status, body = err.code, err.read()

    return status, body if raw else body.decode("utf-8", errors="replace")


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


def normalize_base_url(raw: str) -> str:
    parsed = urllib.parse.urlsplit(raw.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError(f"invalid URL {raw!r}")

    path = parsed.path.rstrip("/")
    while path == "/v1" or path.endswith("/v1"):
        path = path[:-3].rstrip("/")

    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def fetch_models(base_url: str, api_key: str, timeout: float) -> list[str]:
    status, body = http_request("GET", f"{base_url}/v1/models", timeout=timeout, api_key=api_key)
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {body[:160]}")
    return list(dict.fromkeys(str(m["id"]) for m in json.loads(body).get("data", []) if "id" in m))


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
    listed = set(fetch_models(base_url, api_key, timeout))
    missing = [m for m in expected if m not in listed]
    if missing:
        raise RuntimeError(f"enabled defaults missing from /v1/models: {', '.join(missing)}")
    return f"{len(listed)} models listed"


def check_embeddings(base_url: str, api_key: str, timeout: float, model: str | None) -> str:
    if not model:
        raise SkipCheck("no embedding model configured or detected")

    status, body = http_request(
        "POST",
        f"{base_url}/v1/embeddings",
        timeout=timeout,
        api_key=api_key,
        payload={"model": model, "input": "home-inference-rig connectivity check"},
    )
    if status != 200:
        raise RuntimeError(f"{model} returned HTTP {status}: {body[:160]}")

    data = json.loads(body).get("data") or []
    embedding = data[0].get("embedding") if data and isinstance(data[0], dict) else None
    if not isinstance(embedding, list) or not embedding or not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) for v in embedding
    ):
        raise RuntimeError(f"{model} returned invalid or empty embedding vector")

    return f"{model} -> {len(embedding)} dims"


def make_mock_image(size: tuple[int, int] = (16, 16), rgb: tuple[int, int, int] = (220, 30, 30)) -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def check_rerank(base_url: str, api_key: str, timeout: float, model: str | None) -> str:
    if not model:
        raise SkipCheck("defaults.reranker_model is missing or disabled in settings.yaml")

    status, body = http_request(
        "POST",
        f"{base_url}/v1/rerank",
        timeout=timeout,
        api_key=api_key,
        payload={
            "model": model,
            "query": "What is the capital of France?",
            "documents": [
                "Paris is the capital of France.",
                "The capital of France is Paris.",
                "Bananas are a yellow fruit.",
            ],
        },
    )
    if status != 200:
        raise RuntimeError(f"/v1/rerank returned HTTP {status}: {body[:160]}")

    results = json.loads(body)["results"]
    scores = {r["index"]: r["relevance_score"] for r in results}
    if not scores or max(scores.values()) <= 0:
        raise RuntimeError(f"all relevance scores are zero: {scores}")
    top_idx = max(scores, key=scores.__getitem__)
    if top_idx not in (0, 1):
        raise RuntimeError(f"reranker ranked a non-capital document first: {scores}")

    return f"{model} -> top doc {top_idx} (score {scores[top_idx]:.4f})"


def check_systemone(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    *,
    with_image: bool = True,
) -> str:
    if not model:
        raise SkipCheck("defaults.decision_model is missing or disabled in settings.yaml")

    if with_image:
        payload = {
            "model": model,
            "state": {"screen": "A test image: <image:1>"},
            "questions": {"red": {"type": "noul", "instructions": "Is the image solid red?"}},
            "media": [{"type": "image", "data": make_mock_image()}],
        }
        qid = "red"
    else:
        payload = {
            "model": model,
            "state": {"screen": "Paid-in-full confirmation.", "total": "$1,284.50"},
            "questions": {"paid": {"type": "noul", "instructions": "Has this invoice been paid?"}},
        }
        qid = "paid"

    status, body = http_request(
        "POST",
        f"{base_url}/v1/systemone",
        timeout=timeout,
        api_key=api_key,
        payload=payload,
    )
    if status != 200:
        raise RuntimeError(f"/v1/systemone returned HTTP {status}: {body[:160]}")

    answer = json.loads(body)["answers"][qid]
    noul = answer["noul"]
    if not (0.0 <= noul <= 1.0):
        raise RuntimeError(f"noul probability out of range: {answer}")
    if with_image and noul <= 0.5:
        raise RuntimeError(f"{model} did not identify the solid red test image: noul={noul:.3f}")

    return f"{model} -> noul={noul:.3f}"


def check_stt(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    audio_path: Path | None,
) -> str:
    if not model:
        raise SkipCheck("defaults.stt_model is missing or disabled in settings.yaml")
    if not audio_path or not audio_path.is_file():
        raise SkipCheck("no WAV audio sample available for STT check")

    boundary = f"----stt-check-{uuid.uuid4().hex}"
    fields = {
        "model": model,
        "response_format": "verbose_json",
        "timestamp_granularities[]": "word",
        "vad_filter": "true",
    }
    body = bytearray()
    for key, value in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}\r\n".encode()
    body += f'Content-Disposition: form-data; name="file"; filename="{audio_path.name}"\r\n'.encode()
    body += b"Content-Type: audio/wav\r\n\r\n"
    body += audio_path.read_bytes()
    body += f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        f"{base_url}/v1/audio/transcriptions",
        data=bytes(body),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read().decode("utf-8", errors="replace")

    if status != 200:
        raise RuntimeError(f"/v1/audio/transcriptions returned HTTP {status}: {raw[:160]}")

    data = json.loads(raw)
    text = str(data.get("text") or "").strip()
    duration = float(data.get("duration") or 0)
    segments = data.get("segments") or []
    words = data.get("words") or []
    if not text or duration <= 0 or not segments or not words:
        raise RuntimeError(
            f"verbose_json incomplete (text={bool(text)}, duration={duration}, segments={len(segments)}, words={len(words)})"
        )
    if any(w["start"] < 0 or w["end"] < w["start"] for w in words) or any(
        b["start"] < a["start"] for a, b in zip(words, words[1:])
    ):
        raise RuntimeError("word timestamps are non-monotonic or invalid")

    return f"{model} -> {duration:.2f}s, {len(segments)} segments, {len(words)} words: {text[:60]!r}"


def check_tool_calling(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    models_cfg: dict | None = None,
) -> str:
    if not model:
        raise SkipCheck("no chat model configured or detected")
    if (
        models_cfg is not None
        and model in models_cfg
        and models_cfg[model].get("engine", "llama-server") == "llama-server"
        and not models_cfg[model].get("params", {}).get("jinja")
    ):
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
            "max_tokens": 512,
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


def check_coexistence(
    base_url: str,
    api_key: str,
    timeout: float,
    first_model: str | None,
    second_model: str | None,
    models_cfg: dict,
    groups_cfg: dict,
) -> str:
    if not (first_model and second_model and first_model != second_model):
        raise SkipCheck("requires two distinct enabled and loaded models")

    first_group = models_cfg[first_model]["group"]
    second_group = models_cfg[second_model]["group"]
    group_cfg = groups_cfg.get(second_group, {})

    if first_group == second_group and group_cfg.get("swap", True):
        raise SkipCheck(f"group '{second_group}' has swap enabled")
    if first_group != second_group and group_cfg.get("exclusive", True):
        raise SkipCheck(f"{second_model} group '{second_group}' is exclusive across groups")

    running = fetch_running(base_url, api_key, timeout)
    if not {first_model, second_model}.issubset(running):
        raise RuntimeError(f"expected {first_model} and {second_model} in /running, got {sorted(running)}")
    return f"coexisting in /running: {sorted(running)}"


def check_coresidency(
    base_url: str,
    api_key: str,
    timeout: float,
    models: list[str],
    models_cfg: dict,
    groups_cfg: dict,
) -> str:
    unique = list(dict.fromkeys(models))
    if len(unique) < 2:
        raise SkipCheck("requires at least two distinct enabled and loaded models")

    for i, curr in enumerate(unique[1:], start=1):
        curr_group = models_cfg[curr]["group"]
        curr_cfg = groups_cfg.get(curr_group, {})
        for prev in unique[:i]:
            prev_group = models_cfg[prev]["group"]
            if prev_group == curr_group and curr_cfg.get("swap", True):
                raise SkipCheck(f"group '{curr_group}' has swap enabled")
            if prev_group != curr_group and curr_cfg.get("exclusive", True):
                raise SkipCheck(f"{curr} group '{curr_group}' is exclusive across groups")

    running = fetch_running(base_url, api_key, timeout)
    missing = [m for m in unique if m not in running]
    if missing:
        raise RuntimeError(f"expected {unique} in /running, missing {missing} (got {sorted(running)})")
    return f"coexisting in /running: {sorted(running)}"


def check_group_swap(
    base_url: str,
    api_key: str,
    timeout: float,
    active_model: str | None,
    prior_loaded: list[str],
    models_cfg: dict,
    groups_cfg: dict,
) -> str:
    if not (active_model and prior_loaded):
        raise SkipCheck("requires active model and at least one prior loaded model")

    group_name = models_cfg[active_model]["group"]
    group = groups_cfg.get(group_name, {})
    swaps = group.get("swap", True)
    exclusive = group.get("exclusive", True)

    expected_evicted = []
    expected_retained = []
    for model in prior_loaded:
        prior_group = models_cfg[model]["group"]
        if groups_cfg.get(prior_group, {}).get("persistent", False):
            expected_retained.append(model)
            continue
        same_group = prior_group == group_name
        if (same_group and swaps) or (not same_group and exclusive):
            expected_evicted.append(model)

    if not expected_evicted and not expected_retained:
        raise SkipCheck(f"group '{group_name}' does not swap/evict prior models")

    running = fetch_running(base_url, api_key, timeout)
    still_present = [m for m in expected_evicted if m in running]
    missing_persistent = [m for m in expected_retained if m not in running]
    if active_model not in running or still_present or missing_persistent:
        raise RuntimeError(
            f"expected {active_model} (evicting {expected_evicted}, retaining {expected_retained}), "
            f"got /running={sorted(running)}"
        )
    parts = [f"{active_model} active"]
    if expected_evicted:
        parts.append(f"evicted {', '.join(expected_evicted)}")
    if expected_retained:
        parts.append(f"retained persistent {', '.join(expected_retained)}")
    return f"{'; '.join(parts)} (/running={sorted(running)})"


def log_resources(cfg: dict) -> None:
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
    except WarnCheck as err:
        results.append(("WARN", name, str(err)))
        print(f"[WARN] {name}: {err}")
        return True
    except SkipCheck as err:
        results.append(("SKIP", name, str(err)))
        print(f"[WARN] {name}: {err}")
        return False
    except Exception as err:
        results.append(("FAIL", name, str(err)))
        print(f"[FAIL] {name}: {err}")
        return False


def print_summary(results: list[tuple[str, str, str]], mode: str) -> int:
    passed = sum(1 for s, _, _ in results if s == "PASS")
    warned = sum(1 for s, _, _ in results if s == "WARN")
    failed = sum(1 for s, _, _ in results if s == "FAIL")
    skipped = sum(1 for s, _, _ in results if s == "SKIP")
    print(f"\n=== Summary ({mode}) ===")
    for status, name, detail in results:
        print(f"  {status:<4}  {name:<20} {detail}")
    summary = f"\nTotal: {passed} passed, {failed} failed, {skipped} skipped"
    if warned:
        summary += f", {warned} warned"
    print(summary)
    return failed
