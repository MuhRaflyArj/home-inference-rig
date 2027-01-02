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
import urllib.request
import uuid
from pathlib import Path

from PIL import Image, ImageDraw

from check_common import (
    REPO_ROOT,
    SkipCheck,
    base_arg_parser,
    check_chat,
    check_coresidency,
    check_embeddings,
    check_group_swap,
    check_models_list,
    check_rerank,
    check_stt,
    check_systemone,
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
STT_FIXTURE = REPO_ROOT / "scripts" / "checks" / "fixtures" / "stt_sample_en.wav"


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


def make_edit_fixture() -> bytes:
    """Build a deterministic red circle on a white background for edit checks."""
    w, h = EXPECTED_IMAGE_SIZE
    image = Image.new("RGB", (w, h), "white")
    margin_x = w // 4
    margin_y = h // 4
    ImageDraw.Draw(image).ellipse(
        (margin_x, margin_y, w - margin_x, h - margin_y),
        fill=(220, 30, 30),
    )
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def check_image_edit(
    base_url: str,
    api_key: str,
    timeout: float,
    model: str | None,
    artifacts_dir: Path,
    model_cfg: dict | None = None,
) -> str:
    if not model:
        raise SkipCheck("defaults.image_edit_model or defaults.image_model is missing or disabled in settings.yaml")
    if model_cfg is not None and not (model_cfg.get("params") or {}).get("llm_vision"):
        raise SkipCheck(f"{model} has no params.llm_vision; configure an edit-capable model in defaults.image_edit_model")

    w, h = EXPECTED_IMAGE_SIZE
    src_bytes = make_edit_fixture()

    boundary = f"----image-edit-check-{uuid.uuid4().hex}"
    fields = {
        "model": model,
        "prompt": "change the red circle to a blue square on a solid white background",
        "size": f"{w}x{h}",
        "n": "1",
        "response_format": "b64_json",
    }
    body = bytearray()
    for key, value in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="image[]"; filename="input.png"\r\n'
    body += b"Content-Type: image/png\r\n\r\n"
    body += src_bytes
    body += f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        f"{base_url}/v1/images/edits",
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
        raise RuntimeError(f"{model} /v1/images/edits returned HTTP {status}: {raw[:160]}")

    items = json.loads(raw).get("data") or []
    b64_data = items[0].get("b64_json") if items else None
    if not b64_data:
        raise RuntimeError(f"{model} /v1/images/edits response missing data[0].b64_json")

    img_bytes = base64.b64decode(b64_data)
    png_path = artifacts_dir / "image-edit-check.png"
    png_path.write_bytes(img_bytes)

    with Image.open(io.BytesIO(img_bytes)) as img:
        img_format = img.format
        img_size = img.size
        img.load()

    if img_format != "PNG":
        raise RuntimeError(f"expected PNG image, got {img_format!r}")
    if img_size != EXPECTED_IMAGE_SIZE:
        raise RuntimeError(f"expected {w}x{h}, got {img_size[0]}x{img_size[1]}")

    return f"{model} -> edited PNG {w}x{h} ({len(img_bytes)} bytes)"


def probe_model(
    base_url: str,
    api_key: str,
    timeout: float,
    model_id: str,
    model_cfg: dict,
    artifacts_dir: Path,
    audio_path: Path | None,
) -> str:
    profile = model_cfg.get("profile")
    if profile == "embeddings":
        return check_embeddings(base_url, api_key, timeout, model_id)
    if profile == "reranker":
        return check_rerank(base_url, api_key, timeout, model_id)
    if profile == "decision":
        return check_systemone(base_url, api_key, timeout, model_id, with_image=bool(model_cfg.get("params", {}).get("mmproj_file")))
    if profile == "tts":
        return check_tts(base_url, api_key, timeout, model_id, artifacts_dir)
    if profile == "stt":
        return check_stt(base_url, api_key, timeout, model_id, audio_path)
    if profile == "image":
        return check_image_gen(base_url, api_key, timeout, model_id, artifacts_dir)
    return check_chat(base_url, api_key, timeout, model_id, max_tokens=256)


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
    stt_model = enabled_default(cfg, "stt_model")
    image_model = enabled_default(cfg, "image_model")
    image_edit_model = enabled_default(cfg, "image_edit_model")
    embedding_model = enabled_default(cfg, "embedding_model")
    reranker_model = enabled_default(cfg, "reranker_model")
    decision_model = enabled_default(cfg, "decision_model")
    light_model = enabled_default(cfg, "light_chat_model")
    chat_model = enabled_default(cfg, "chat_model")

    persistent_models = [
        mid
        for mid, m in models_cfg.items()
        if m.get("enabled") and groups_cfg.get(m.get("group"), {}).get("persistent", False)
    ]

    all_defaults = (
        tts_model,
        stt_model,
        image_model,
        image_edit_model,
        embedding_model,
        reranker_model,
        decision_model,
        light_model,
        chat_model,
    )
    if not any((*all_defaults, *persistent_models)):
        raise SystemExit("[check] ERROR: no enabled default or persistent models found in settings.yaml")

    mode = "remote" if args.remote else "local"
    print(f"[check] Running multimodal verification ({mode}) against {base_url}")

    try:
        http_request("GET", f"{base_url}/v1/models", timeout=short_timeout, api_key=api_key)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise SystemExit(f"[check] ERROR: cannot reach gateway at {base_url}: {err}")

    artifacts_dir = Path(tempfile.mkdtemp(prefix="multimodal-check-"))
    results: list[tuple[str, str, str]] = []
    try:
        expected_models = list(dict.fromkeys(m for m in (*all_defaults, *persistent_models) if m))
        run_check(results, "models-list", lambda: check_models_list(base_url, api_key, short_timeout, expected_models))

        tts_loaded = run_check(results, "tts", lambda: check_tts(base_url, api_key, timeout, tts_model, artifacts_dir))
        tts_wav = artifacts_dir / "tts-check.wav"
        stt_audio = tts_wav if tts_wav.is_file() else (STT_FIXTURE if STT_FIXTURE.is_file() else None)
        stt_loaded = run_check(results, "stt", lambda: check_stt(base_url, api_key, timeout, stt_model, stt_audio))

        light_loaded = run_check(results, "light-chat", lambda: check_chat(base_url, api_key, timeout, light_model, max_tokens=256))
        embedding_loaded = run_check(results, "embeddings", lambda: check_embeddings(base_url, api_key, timeout, embedding_model))
        reranker_loaded = run_check(results, "rerank", lambda: check_rerank(base_url, api_key, timeout, reranker_model))
        decision_with_img = bool(decision_model and models_cfg.get(decision_model, {}).get("params", {}).get("mmproj_file"))
        decision_loaded = run_check(
            results,
            "decision",
            lambda: check_systemone(base_url, api_key, timeout, decision_model, with_image=decision_with_img),
        )

        loaded_map = [
            (tts_model, tts_loaded),
            (stt_model, stt_loaded),
            (light_model, light_loaded),
            (embedding_model, embedding_loaded),
            (reranker_model, reranker_loaded),
            (decision_model, decision_loaded),
        ]
        loaded_non_heavy = list(
            dict.fromkeys(
                m
                for m, ok in loaded_map
                if m and ok and not groups_cfg.get(models_cfg[m]["group"], {}).get("exclusive", True)
            )
        )
        loaded_persistent = [
            m for m in loaded_non_heavy if groups_cfg.get(models_cfg[m]["group"], {}).get("persistent", False)
        ]

        # If a persistent model is enabled but wasn't covered by defaults, warm it before heavy swaps.
        if not loaded_persistent and persistent_models:
            probe_id = persistent_models[0]
            if run_check(
                results,
                "persistent-pre",
                lambda: probe_model(base_url, api_key, timeout, probe_id, models_cfg[probe_id], artifacts_dir, stt_audio),
            ):
                loaded_persistent.append(probe_id)
                loaded_non_heavy.append(probe_id)

        run_check(
            results,
            "light-coresidency",
            lambda: check_coresidency(
                base_url,
                api_key,
                short_timeout,
                loaded_non_heavy,
                models_cfg,
                groups_cfg,
            ),
        )

        image_loaded = run_check(results, "image-gen", lambda: check_image_gen(base_url, api_key, timeout, image_model, artifacts_dir))
        edit_model = image_edit_model or image_model
        run_check(
            results,
            "image-edit",
            lambda: check_image_edit(
                base_url,
                api_key,
                timeout,
                edit_model,
                artifacts_dir,
                models_cfg.get(edit_model, {}) if edit_model else {},
            ),
        )
        prior_light = [m for m in loaded_non_heavy if m != image_model]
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

        if loaded_persistent:
            pid = loaded_persistent[0]
            run_check(
                results,
                "persistent-mid",
                lambda: probe_model(base_url, api_key, short_timeout, pid, models_cfg[pid], artifacts_dir, stt_audio),
            )

        chat_loaded = run_check(results, "chat", lambda: check_chat(base_url, api_key, timeout, chat_model))
        prior_heavy_and_perm = list(
            dict.fromkeys(
                [m for m in ([image_model] if image_model and image_loaded and image_model != chat_model else [])]
                + [m for m in loaded_persistent if m != chat_model]
            )
        )
        run_check(
            results,
            "swap-heavy-to-heavy",
            lambda: check_group_swap(
                base_url,
                api_key,
                short_timeout,
                chat_model if chat_loaded else None,
                prior_heavy_and_perm,
                models_cfg,
                groups_cfg,
            ),
        )

        if loaded_persistent:
            pid = loaded_persistent[0]
            run_check(
                results,
                "persistent-post",
                lambda: probe_model(base_url, api_key, short_timeout, pid, models_cfg[pid], artifacts_dir, stt_audio),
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
