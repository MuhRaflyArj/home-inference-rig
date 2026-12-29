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
import os
import sys

import yaml

from check_common import (
    SETTINGS_PATH,
    check_embeddings,
    check_tool_calling,
    enabled_default,
    fetch_models,
    normalize_base_url,
    print_summary,
    run_check,
)

NON_CHAT_TOKENS = ("embed", "tts", "flux", "image", "whisper", "rerank", "onejev", "krea")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="client.sh")
    parser.add_argument("--url", help="Override gateway base URL (default: SERVER_BASE_URL)")
    parser.add_argument("--model", help="Override chat model ID for tool-calling check")
    parser.add_argument("--embedding-model", help="Override embedding model ID for embeddings check")
    return parser.parse_args()


def load_optional_config() -> dict | None:
    if not SETTINGS_PATH.is_file():
        return None
    return yaml.safe_load(stream=SETTINGS_PATH.read_text(encoding="utf-8"))


def check_env_vars() -> str:
    required = ("SERVER_API_KEY", "SERVER_BASE_URL", "GATEWAY_URL", "OPENAI_BASE_URL", "OPENAI_API_KEY")
    values = {k: os.environ.get(k, "").strip() for k in required}

    missing = [k for k, v in values.items() if not v]
    if missing:
        raise RuntimeError(f"missing env vars: {', '.join(missing)}")
    if values["SERVER_API_KEY"] == "<token_here>":
        raise RuntimeError("SERVER_API_KEY is still placeholder '<token_here>'")
    if values["OPENAI_API_KEY"] == "<token_here>":
        raise RuntimeError("OPENAI_API_KEY is still placeholder '<token_here>'")
    if values["OPENAI_API_KEY"] != values["SERVER_API_KEY"]:
        raise RuntimeError("OPENAI_API_KEY != SERVER_API_KEY")

    server_url = normalize_base_url(values["SERVER_BASE_URL"])
    gateway_url = normalize_base_url(values["GATEWAY_URL"])
    openai_url = values["OPENAI_BASE_URL"].rstrip("/")

    if gateway_url != server_url:
        raise RuntimeError(f"GATEWAY_URL ({gateway_url}) != SERVER_BASE_URL ({server_url})")
    if openai_url != f"{server_url}/v1":
        raise RuntimeError(f"OPENAI_BASE_URL ({openai_url}) != {server_url}/v1")

    return f"exported and consistent ({server_url})"


def pick_standalone_embedding_model(models: list[str]) -> str | None:
    return next((m for m in models if "embed" in m.lower()), None)


def pick_standalone_chat_model(models: list[str]) -> str | None:
    return next((m for m in models if not any(tok in m.lower() for tok in NON_CHAT_TOKENS)), None)


def main() -> None:
    args = parse_args()
    cfg = load_optional_config()
    results: list[tuple[str, str, str]] = []

    run_check(results, "env-vars", check_env_vars)

    raw_url = (args.url or os.environ.get("SERVER_BASE_URL", "")).strip()
    api_key = os.environ.get("SERVER_API_KEY", "").strip()
    if not raw_url or not api_key or api_key == "<token_here>":
        print_summary(results, "client")
        sys.exit(1)

    try:
        base_url = normalize_base_url(raw_url)
    except ValueError as err:
        raise SystemExit(f"[check] ERROR: {err}")

    timeout = float((cfg or {}).get("gateway", {}).get("health_check_timeout", 600))
    short_timeout = min(timeout, 30.0)
    models_cfg = (cfg or {}).get("models", {})
    expected_models = [mid for mid, m in models_cfg.items() if m.get("enabled")] if cfg else []

    mode = "settings.yaml" if cfg else "standalone"
    print(f"[check] Running client connectivity check ({mode}) against {base_url}")

    listed_models: list[str] = []

    def check_models() -> str:
        nonlocal listed_models
        listed_models = fetch_models(base_url, api_key, short_timeout)
        if not listed_models:
            raise RuntimeError("/v1/models returned an empty model list")
        missing = [m for m in expected_models if m not in set(listed_models)]
        if missing:
            raise RuntimeError(f"enabled models missing from /v1/models: {', '.join(missing)}")
        return f"{len(listed_models)} models listed"

    if not run_check(results, "models-list", check_models):
        print_summary(results, "client")
        sys.exit(1)

    embedding_model = (
        args.embedding_model
        or (enabled_default(cfg, "embedding_model") if cfg else pick_standalone_embedding_model(listed_models))
    )
    chat_model = (
        args.model
        or (enabled_default(cfg, "chat_model") if cfg else pick_standalone_chat_model(listed_models))
    )

    run_check(
        results,
        "embeddings",
        lambda: check_embeddings(base_url, api_key, timeout, embedding_model),
    )
    run_check(
        results,
        "tool-calling",
        lambda: check_tool_calling(
            base_url,
            api_key,
            timeout,
            chat_model,
            models_cfg if cfg and not args.model else None,
        ),
    )

    if print_summary(results, "client"):
        sys.exit(1)


if __name__ == "__main__":
    main()
