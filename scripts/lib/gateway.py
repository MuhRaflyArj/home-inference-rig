#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "python-dotenv>=1.0",
# ]
# ///

from __future__ import annotations

import os
import platform
import secrets
import shutil
import subprocess
from pathlib import Path

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_PATH = REPO_ROOT / "configs" / "llama-swap" / "config.generated.yaml"
ENV_PATH = REPO_ROOT / ".env"

def load_config() -> dict:
    settings = REPO_ROOT / "settings.yaml"
    if not settings.is_file():
        shutil.copyfile(REPO_ROOT / "settings.example.yaml", settings)
        print("[gateway] Created settings.yaml from settings.example.yaml")

    return yaml.safe_load(settings.read_text(encoding="utf-8"))

def ensure_env() -> str:
    if not ENV_PATH.is_file():
        api_key = secrets.token_hex(32)
        ENV_PATH.write_text(f"SERVER_API_KEY={api_key}\n", encoding="utf-8")

        os.chmod(ENV_PATH, 0o600)
        return api_key

    os.chmod(ENV_PATH, 0o600)
    load_dotenv(ENV_PATH)

    api_key = os.environ.get("SERVER_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("[gateway] ERROR: SERVER_API_KEY is missing or empty in .env")

    return api_key

def runtime_path(p: str) -> str:
    p = p.rstrip("/")
    return "${env.HOME}" + p[1:] if p.startswith("~") else p

def build_cmd(cfg: dict, model: dict) -> str:
    use_ram = model.get("cache_mode", "disk") == "ram"

    base_dir = runtime_path(
        cfg["server"]["ram_cache_dir"] if use_ram and platform.system() != "Darwin" else cfg["server"]["models_dir"]
    )

    model_dir = f"{base_dir}/{model['source']['subdir'].strip('/')}"
    p = model.get("params", {})

    cmd = [
        f"{runtime_path(cfg['server']['bin_dir'])}/llama-server",
        "--host 127.0.0.1",
        "--port ${PORT}",
        f"--model {model_dir}/{p['model_file']}",
    ]

    if not use_ram:
        cmd.append("--load-mode none")

    if p.get("mmproj_file"):
        cmd.append(f"--mmproj {model_dir}/{p['mmproj_file']}")

    if "context_window" in p:
        cmd.append(f"--ctx-size {p['context_window']}")

    if "gpu_layers" in p:
        cmd.append(f"--n-gpu-layers {p['gpu_layers']}")

    if "flash_attention" in p:
        cmd.append(f"--flash-attn {'on' if p['flash_attention'] else 'off'}")

    if p.get("kv_cache_type"):
        cmd.append(f"--cache-type-k {p['kv_cache_type']} --cache-type-v {p['kv_cache_type']}")

    if p.get("jinja"):
        cmd.append("--jinja")

    if p.get("reasoning_format"):
        cmd.append(f"--reasoning-format {p['reasoning_format']}")

    return " ".join(cmd)

def main():
    cfg = load_config()
    api_key = ensure_env()
    ttl = cfg.get("gateway", {}).get("model_ttl", 1800)

    groups = {
        name: {
            "swap": bool(g.get("swap", True)),
            "exclusive": bool(g.get("exclusive", True)),
            "members": [],
        }
        for name, g in cfg.get("groups", {}).items()
    }

    models = {}
    for name, model in cfg.get("models", {}).items():
        if not model.get("enabled"):
            continue
        if model.get("engine") != "llama-server":
            raise SystemExit(
                f"[gateway] ERROR: unsupported engine '{model.get('engine')}' for {name}"
            )

        models[name] = {"cmd": build_cmd(cfg, model), "ttl": ttl}
        groups[model["group"]]["members"].append(name)

    rendered = {
        "healthCheckTimeout": cfg.get("gateway", {}).get("health_check_timeout", 600),
        "apiKeys": ["${env.SERVER_API_KEY}"],
        "groups": groups,
        "models": models,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(yaml.safe_dump(rendered, sort_keys=False), encoding="utf-8")

    print(f"[gateway] Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")

    llama_swap = shutil.which("llama-swap")
    if not llama_swap:
        print("[gateway] WARN: llama-swap not found, skipping validation")
        return

    res = subprocess.run(
        [llama_swap, "-config", str(OUTPUT_PATH), "-validate"],
        env={**os.environ, "SERVER_API_KEY": api_key},
        capture_output=True,
        text=True,
    )

    if res.returncode != 0:
        raise SystemExit(
            f"[gateway] ERROR: validation failed:\n{(res.stderr or res.stdout).strip()}"
        )
    
    print(f"[gateway] {res.stdout.strip()}")


if __name__ == "__main__":
    main()