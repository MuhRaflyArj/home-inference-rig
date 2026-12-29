#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "python-dotenv>=1.0",
# ]
# ///

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import yaml

from check_common import (
    SkipCheck,
    base_arg_parser,
    enabled_default,
    load_api_key,
    load_config,
    log_resources,
    print_summary,
    resolve_target,
    run_check,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "scripts" / "checks" / "fixtures" / "stt_sample_en.wav"
EXPECTED_KEYWORDS = ("hello", "multimodal", "verification", "check")


def parse_args() -> argparse.Namespace:
    parser = base_arg_parser("stt.sh")
    return parser.parse_args()


def multipart_request(
    url: str,
    timeout: float,
    api_key: str | None,
    fields: dict[str, str],
    file_bytes: bytes,
) -> tuple[int, str]:
    boundary = f"----stt-check-{uuid.uuid4().hex}"
    body = bytearray()
    for key, value in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="file"; filename="stt_sample_en.wav"\r\n'
    body += b"Content-Type: audio/wav\r\n\r\n"
    body += file_bytes
    body += f"\r\n--{boundary}--\r\n".encode()

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=bytes(body), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="replace")


def check_transcription(base_url: str, api_key: str, timeout: float, model: str, fixture: Path) -> str:
    if not fixture.is_file():
        raise RuntimeError(f"fixture missing: {fixture} (see scripts/checks/fixtures/README.md)")
    status, body = multipart_request(
        f"{base_url}/v1/audio/transcriptions",
        timeout,
        api_key,
        {
            "model": model,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
            "vad_filter": "true",
        },
        fixture.read_bytes(),
    )
    if status != 200:
        raise RuntimeError(f"{model} returned HTTP {status}: {body[:160]}")

    data = json.loads(body)
    text = str(data.get("text") or "").strip()
    if not text:
        raise RuntimeError(f"{model} returned empty transcription")
    missing = [k for k in EXPECTED_KEYWORDS if k not in text.lower()]
    if missing:
        raise RuntimeError(f"transcription missing keywords {missing}: {text[:120]!r}")

    duration = float(data.get("duration") or 0)
    segments = data.get("segments") or []
    words = data.get("words") or []
    if duration <= 0 or not segments or not words:
        raise RuntimeError(
            f"verbose_json missing duration/segments/words (duration={duration}, segments={len(segments)}, words={len(words)})"
        )
    if any(w["start"] < 0 or w["end"] < w["start"] for w in words) or any(
        b["start"] < a["start"] for a, b in zip(words, words[1:])
    ):
        raise RuntimeError("word timestamps are non-monotonic or invalid")

    return f"{model} -> {duration:.2f}s, {len(segments)} segments, {len(words)} words: {text[:60]!r}"


def check_response_formats(base_url: str, api_key: str, timeout: float, model: str, fixture: Path) -> str:
    if not fixture.is_file():
        raise RuntimeError(f"fixture missing: {fixture} (see scripts/checks/fixtures/README.md)")
    audio = fixture.read_bytes()
    status, body = multipart_request(
        f"{base_url}/v1/audio/transcriptions",
        timeout,
        api_key,
        {"model": model, "response_format": "json"},
        audio,
    )
    if status != 200 or not json.loads(body).get("text"):
        raise RuntimeError(f"json format failed: HTTP {status}: {body[:120]}")

    status, body = multipart_request(
        f"{base_url}/v1/audio/transcriptions",
        timeout,
        api_key,
        {"model": model, "response_format": "text"},
        audio,
    )
    if status != 200 or not body.strip():
        raise RuntimeError(f"text format failed: HTTP {status}: {body[:120]}")
    return "json + text response formats OK"


def check_unauth(base_url: str, timeout: float, model: str, fixture: Path) -> str:
    audio = fixture.read_bytes() if fixture.is_file() else b"RIFF"
    missing_status, _ = multipart_request(
        f"{base_url}/v1/audio/transcriptions",
        timeout,
        None,
        {"model": model, "response_format": "json"},
        audio,
    )
    invalid_status, _ = multipart_request(
        f"{base_url}/v1/audio/transcriptions",
        timeout,
        "invalid-api-key",
        {"model": model, "response_format": "json"},
        audio,
    )
    if missing_status not in (401, 403) or invalid_status not in (401, 403):
        raise RuntimeError(
            f"expected 401/403 for unauth requests, got missing={missing_status}, invalid={invalid_status}"
        )
    return f"missing={missing_status}, invalid={invalid_status}"


def check_ttl_config(cfg: dict, model: str) -> str:
    generated = REPO_ROOT / "configs" / "llama-swap" / "config.generated.yaml"
    if not generated.is_file():
        raise SkipCheck("configs/llama-swap/config.generated.yaml missing; run scripts/install/gateway.sh")
    entry = yaml.safe_load(generated.read_text(encoding="utf-8")).get("models", {}).get(model, {})
    if not entry.get("ttl") or entry.get("checkEndpoint") != "/health":
        raise RuntimeError(f"generated entry missing ttl/checkEndpoint: {entry}")
    return f"ttl={entry['ttl']}s, checkEndpoint={entry['checkEndpoint']}"


def main() -> None:
    args = parse_args()
    cfg = load_config()
    api_key = load_api_key()
    base_url, _ = resolve_target(cfg, args.remote)
    timeout = float(cfg.get("gateway", {}).get("health_check_timeout", 600))
    short_timeout = min(timeout, 30.0)

    model = enabled_default(cfg, "stt_model")
    if not model:
        raise SystemExit("[check] ERROR: defaults.stt_model is missing or disabled in settings.yaml")

    print(f"[check] Running STT verification ({'remote' if args.remote else 'local'}) against {base_url}")
    results: list[tuple[str, str, str]] = []
    run_check(results, "transcription-verbose", lambda: check_transcription(base_url, api_key, timeout, model, FIXTURE))
    run_check(results, "response-formats", lambda: check_response_formats(base_url, api_key, timeout, model, FIXTURE))
    run_check(results, "unauth-rejected", lambda: check_unauth(base_url, short_timeout, model, FIXTURE))
    run_check(results, "ttl-config", lambda: check_ttl_config(cfg, model))

    if not args.remote:
        log_resources(cfg)

    if print_summary(results, "remote" if args.remote else "local"):
        sys.exit(1)


if __name__ == "__main__":
    main()
