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
import io
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.error
from pathlib import Path

from PIL import Image

from check_common import (
    SkipCheck,
    base_arg_parser,
    check_chat,
    check_coresidency,
    check_group_swap,
    check_models_list,
    enabled_default,
    http_request,
    load_api_key,
    load_config,
    log_resources,
    print_summary,
    resolve_target,
    run_check,
)

EXPECTED_IMAGE_SIZE = (512, 512)


def parse_args() -> argparse.Namespace:
    parser = base_arg_parser("multimodal.sh")
    parser.add_argument(
        "--keep-artifacts",
        action="store_true",
        help="Keep generated WAV and PNG test files instead of deleting them",
    )
    return parser.parse_args()


def check_tts(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    artifacts_dir: Path,
) -> str:
    if not model:
        raise SkipCheck("defaults.tts_model is missing or disabled in settings.yaml")
    if not shutil.which("ffprobe"):
        raise RuntimeError("ffprobe not found in PATH")

    status, body = http_request(
        "POST",
        f"{base_url}/v1/audio/speech",
        timeout=timeout,
        api_key=api_key,
        payload={
            "model": model,
            "input": "Hello, this is a multimodal verification check.",
            "response_format": "wav",
        },
        accept="audio/wav, application/octet-stream",
        raw=True,
    )
    assert isinstance(body, bytes)
    if status != 200:
        raise RuntimeError(f"{model} returned HTTP {status}: {body[:160].decode('utf-8', errors='replace')}")
    if not body:
        raise RuntimeError(f"{model} returned empty audio response")

    wav_path = artifacts_dir / "tts-check.wav"
    wav_path.write_bytes(body)

    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=format_name,duration",
            "-show_entries",
            "stream=codec_type,codec_name,sample_rate",
            "-of",
            "json",
            str(wav_path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {(res.stderr or res.stdout).strip()}")

    probe = json.loads(res.stdout)
    fmt = probe.get("format", {})
    format_name = str(fmt.get("format_name", ""))
    if "wav" not in format_name.split(","):
        raise RuntimeError(f"expected WAV container, got format_name={format_name!r}")

    audio_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio_streams:
        raise RuntimeError("ffprobe found no audio stream in WAV output")

    duration = float(fmt.get("duration") or 0)
    if duration <= 0:
        raise RuntimeError(f"expected positive WAV duration, got {duration}")

    sample_rate = audio_streams[0].get("sample_rate", "?")
    return f"{model} -> wav {duration:.2f}s @ {sample_rate}Hz ({len(body)} bytes)"


def check_image_gen(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    artifacts_dir: Path,
) -> str:
    if not model:
        raise SkipCheck("defaults.image_model is missing or disabled in settings.yaml")

    w, h = EXPECTED_IMAGE_SIZE
    status, body = http_request(
        "POST",
        f"{base_url}/v1/images/generations",
        timeout=timeout,
        api_key=api_key,
        payload={
            "model": model,
            "prompt": "a simple red circle on a solid white background",
            "size": f"{w}x{h}",
            "n": 1,
            "response_format": "b64_json",
        },
    )
    if status != 200:
        raise RuntimeError(f"{model} returned HTTP {status}: {body[:160]}")

    items = json.loads(body).get("data") or []
    b64_data = items[0].get("b64_json") if items else None
    if not b64_data:
        raise RuntimeError(f"{model} response missing data[0].b64_json")

    img_bytes = base64.b64decode(b64_data)
    png_path = artifacts_dir / "image-check.png"
    png_path.write_bytes(img_bytes)

    with Image.open(io.BytesIO(img_bytes)) as img:
        img_format = img.format
        img_size = img.size
        img.load()

    if img_format != "PNG":
        raise RuntimeError(f"expected PNG image, got {img_format!r}")
    if img_size != EXPECTED_IMAGE_SIZE:
        raise RuntimeError(f"expected {w}x{h}, got {img_size[0]}x{img_size[1]}")

    return f"{model} -> PNG {w}x{h} ({len(img_bytes)} bytes)"


def check_embeddings(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
) -> str:
    if not model:
        raise SkipCheck("defaults.embedding_model is missing or disabled in settings.yaml")

    status, body = http_request(
        "POST",
        f"{base_url}/v1/embeddings",
        timeout=timeout,
        api_key=api_key,
        payload={
            "model": model,
            "input": "Hello, this is an embedding verification check.",
        },
    )
    if status != 200:
        raise RuntimeError(f"{model} returned HTTP {status}: {body[:160]}")

    items = json.loads(body).get("data") or []
    vector = items[0].get("embedding") if items else None
    if not isinstance(vector, list) or not vector or not all(isinstance(v, (int, float)) for v in vector):
        raise RuntimeError(f"{model} returned invalid embedding vector")

    return f"{model} -> {len(vector)}-dim vector"


def main() -> None:
    args = parse_args()
    cfg = load_config()
    api_key = load_api_key()
    base_url, _ = resolve_target(cfg, args.remote)

    timeout = float(cfg.get("gateway", {}).get("health_check_timeout", 600))
    short_timeout = min(timeout, 30.0)
    models_cfg = cfg.get("models", {})
    groups_cfg = cfg.get("groups", {})

    tts_model = enabled_default(cfg, "tts_model")
    image_model = enabled_default(cfg, "image_model")
    embedding_model = enabled_default(cfg, "embedding_model")
    light_model = enabled_default(cfg, "light_chat_model")
    chat_model = enabled_default(cfg, "chat_model")

    if not any((tts_model, image_model, embedding_model)):
        raise SystemExit(
            "[check] ERROR: no enabled multimodal/embedding defaults (tts_model, image_model, embedding_model) in settings.yaml"
        )

    mode = "remote" if args.remote else "local"
    print(f"[check] Running multimodal verification ({mode}) against {base_url}")

    try:
        http_request("GET", f"{base_url}/v1/models", timeout=short_timeout, api_key=api_key)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise SystemExit(f"[check] ERROR: cannot reach gateway at {base_url}: {err}")

    artifacts_dir = Path(tempfile.mkdtemp(prefix="multimodal-check-"))
    results: list[tuple[str, str, str]] = []
    try:
        expected_models = [m for m in (tts_model, image_model, embedding_model, light_model, chat_model) if m]
        run_check(results, "models-list", lambda: check_models_list(base_url, api_key, short_timeout, expected_models))

        tts_loaded = run_check(results, "tts", lambda: check_tts(base_url, api_key, timeout, tts_model, artifacts_dir))
        light_loaded = run_check(results, "light-chat", lambda: check_chat(base_url, api_key, timeout, light_model, max_tokens=256))
        embedding_loaded = run_check(
            results,
            "embeddings",
            lambda: check_embeddings(base_url, api_key, timeout, embedding_model),
        )
        loaded_light = [
            m
            for m, ok in ((tts_model, tts_loaded), (light_model, light_loaded), (embedding_model, embedding_loaded))
            if m and ok
        ]
        run_check(
            results,
            "light-coresidency",
            lambda: check_coresidency(
                base_url,
                api_key,
                short_timeout,
                loaded_light,
                models_cfg,
                groups_cfg,
            ),
        )

        image_loaded = run_check(results, "image-gen", lambda: check_image_gen(base_url, api_key, timeout, image_model, artifacts_dir))
        prior_light = [m for m in loaded_light if m != image_model]
        run_check(
            results,
            "swap-light-to-heavy",
            lambda: check_group_swap(
                base_url,
                api_key,
                short_timeout,
                image_model if image_loaded else None,
                prior_light,
                models_cfg,
                groups_cfg,
            ),
        )

        chat_loaded = run_check(results, "chat", lambda: check_chat(base_url, api_key, timeout, chat_model))
        prior_heavy = [image_model] if image_model and image_loaded and image_model != chat_model else []
        run_check(
            results,
            "swap-heavy-to-heavy",
            lambda: check_group_swap(
                base_url,
                api_key,
                short_timeout,
                chat_model if chat_loaded else None,
                prior_heavy,
                models_cfg,
                groups_cfg,
            ),
        )
    finally:
        if args.keep_artifacts:
            print(f"[check] Kept artifacts in {artifacts_dir}")
        else:
            shutil.rmtree(artifacts_dir, ignore_errors=True)

    if not args.remote:
        log_resources(cfg)

    if print_summary(results, mode):
        sys.exit(1)


if __name__ == "__main__":
    main()
