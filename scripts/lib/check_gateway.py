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

import sys
import urllib.error

from check_common import (
    SkipCheck,
    base_arg_parser,
    chat_completion,
    check_chat,
    check_coexistence,
    check_group_swap,
    check_loopback_binding,
    check_models_list,
    check_rerank,
    check_systemone,
    check_tool_calling,
    check_unauth,
    enabled_default,
    fetch_running,
    http_request,
    load_api_key,
    load_config,
    log_resources,
    make_mock_image,
    print_summary,
    resolve_target,
    run_check,
)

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
    args = base_arg_parser("gateway.sh").parse_args()
    cfg = load_config()
    api_key = load_api_key()
    base_url, local_port = resolve_target(cfg, args.remote)

    timeout = float(cfg.get("gateway", {}).get("health_check_timeout", 600))
    short_timeout = min(timeout, 30.0)

    models_cfg = cfg.get("models", {})
    groups_cfg = cfg.get("groups", {})

    chat_model = enabled_default(cfg, "chat_model")
    light_model = enabled_default(cfg, "light_chat_model")
    vision_model = enabled_default(cfg, "vision_model")
    reranker_model = enabled_default(cfg, "reranker_model")
    decision_model = enabled_default(cfg, "decision_model")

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
        [m for m in (chat_model, light_model, vision_model, reranker_model, decision_model) if m],
    )

    chat_ok = run_chat_check(results, base_url, api_key, timeout, chat_model)
    tool_ok = run_tool_calling_check(results, base_url, api_key, timeout, chat_model, models_cfg)

    chat_loaded = chat_ok or tool_ok
    if chat_loaded and chat_model:
        run_running_check(results, base_url, api_key, short_timeout, chat_model)

    light_loaded = run_light_chat_check(results, base_url, api_key, timeout, light_model)
    run_check(results, "rerank", lambda: check_rerank(base_url, api_key, timeout, reranker_model))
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

    decision_loaded = run_check(
        results, "decision",
        lambda: check_systemone(base_url, api_key, timeout, decision_model, with_image=False),
    )
    # Check the actual resident model immediately before switching. A successful
    # earlier chat may already have been evicted by the decision model.
    candidates = ((decision_model, decision_loaded), (light_model, light_loaded), (chat_model, chat_loaded))
    prior = next((m for m, ok in candidates if m and ok), None)
    prior_loaded = []
    if prior and vision_model and prior != vision_model and run_check(
        results, "running-before-swap", lambda: check_running(base_url, api_key, short_timeout, prior)
    ):
        prior_loaded.append(prior)
    vision_loaded = run_vision_check(results, base_url, api_key, timeout, vision_model)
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

    if print_summary(results, mode):
        sys.exit(1)

if __name__ == "__main__":
    main()
