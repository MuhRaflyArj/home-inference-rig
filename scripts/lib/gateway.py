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
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml
from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_PATH = REPO_ROOT / "configs" / "llama-swap" / "config.generated.yaml"
ENV_PATH = REPO_ROOT / ".env"

SD_WEIGHT_FLAGS = (
    ("model", "--model"),
    ("diffusion_model", "--diffusion-model"),
    ("llm", "--llm"),
    ("llm_vision", "--llm_vision"),
    ("t5xxl", "--t5xxl"),
    ("clip_l", "--clip_l"),
    ("clip_g", "--clip_g"),
    ("vae", "--vae"),
)

BASALT_SAMPLING_FLAGS = (
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "presence_penalty",
    "frequency_penalty",
    "repetition_penalty",
)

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
    api_key = (dotenv_values(ENV_PATH).get("SERVER_API_KEY") or "").strip()
    if not api_key or api_key == "<token_here>":
        raise SystemExit("[gateway] ERROR: SERVER_API_KEY is missing, empty, or placeholder in .env")

    return api_key

def runtime_path(p: str) -> str:
    p = p.rstrip("/")
    return "${env.HOME}" + p[1:] if p.startswith("~") else p

def quote_path(p: str) -> str:
    # Quote the whole string: llama-swap expands ${env.HOME} before shlex-splitting,
    # so only whole-string quotes protect spaces in $HOME as well as in the suffix.
    return shlex.quote(p)

def build_llama_cmd(cfg: dict, model: dict, use_ram: bool, base_dir: str) -> str:
    model_dir = f"{base_dir}/{model['source']['subdir'].strip('/')}"
    p = model.get("params", {})

    model_path = f"{model_dir}/{p['model_file']}"
    cmd = [
        quote_path(f"{runtime_path(cfg['server']['bin_dir'])}/llama-server"),
        "--host 127.0.0.1",
        "--port ${PORT}",
        f"--model {quote_path(model_path)}",
    ]

    if not use_ram:
        cmd.append("--load-mode none")

    if p.get("mmproj_file"):
        mmproj_path = f"{model_dir}/{p['mmproj_file']}"
        cmd.append(f"--mmproj {quote_path(mmproj_path)}")

    if "context_window" in p:
        cmd.append(f"--ctx-size {p['context_window']}")

    if "batch_size" in p:
        cmd.append(f"--batch-size {p['batch_size']}")

    if "ubatch_size" in p:
        cmd.append(f"--ubatch-size {p['ubatch_size']}")

    if "gpu_layers" in p:
        cmd.append(f"--n-gpu-layers {p['gpu_layers']}")
        if not isinstance(p["gpu_layers"], bool) and p["gpu_layers"] == 0:
            cmd.append("--device none")

    if "flash_attention" in p:
        cmd.append(f"--flash-attn {'on' if p['flash_attention'] else 'off'}")

    if p.get("kv_cache_type"):
        cache_type = shlex.quote(str(p['kv_cache_type']))
        cmd.append(f"--cache-type-k {cache_type} --cache-type-v {cache_type}")

    if p.get("jinja"):
        cmd.append("--jinja")

    if p.get("reasoning_format"):
        cmd.append(f"--reasoning-format {shlex.quote(str(p['reasoning_format']))}")

    if p.get("default_lang"):
        cmd.append(f"--tts-lang {shlex.quote(str(p['default_lang']))}")

    if p.get("default_voice"):
        cmd.append(f"--tts-voice {shlex.quote(str(p['default_voice']))}")

    if p.get("embeddings"):
        cmd.append("--embeddings")

    if p.get("pooling"):
        cmd.append(f"--pooling {shlex.quote(str(p['pooling']))}")

    if p.get("reranking"):
        cmd.append("--reranking")

    return " ".join(cmd)

def _extra_args(raw: object) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [shlex.quote(str(arg)) for arg in raw]
    return [shlex.quote(arg) for arg in shlex.split(str(raw))]

def build_sd_cmd(cfg: dict, model: dict, use_ram: bool, base_dir: str) -> str:
    p = model.get("params", {})

    cmd = [
        quote_path(f"{runtime_path(cfg['server']['bin_dir'])}/sd-server"),
        "--listen-ip 127.0.0.1",
        "--listen-port ${PORT}",
    ]

    for key, flag in SD_WEIGHT_FLAGS:
        if p.get(key):
            weight_path = f"{base_dir}/{str(p[key]).lstrip('/')}"
            cmd.append(f"{flag} {quote_path(weight_path)}")

    if p.get("lora_model_dir"):
        raw_lora = str(p["lora_model_dir"])
        lora_dir = runtime_path(raw_lora) if raw_lora.startswith(("~", "/")) else f"{base_dir}/{raw_lora.lstrip('/')}"
        cmd.append(f"--lora-model-dir {quote_path(lora_dir)}")

    if use_ram:
        cmd.append("--mmap")

    if p.get("offload_to_cpu"):
        cmd.append("--offload-to-cpu")

    if p.get("eager_load"):
        cmd.append("--eager-load")

    if "flash_attn" in p and p["flash_attn"] is not None:
        fa = p["flash_attn"]
        if fa is True or fa == "on":
            cmd.append("--flash-attn on")
        elif fa == "diffusion":
            cmd.append("--flash-attn off,diffusion=on")
        elif fa is False or fa == "off":
            cmd.append("--flash-attn off")
        else:
            raise SystemExit(f"[gateway] ERROR: unsupported flash_attn value '{fa}' (expected on|diffusion|off)")
    elif p.get("diffusion_fa"):
        cmd.append("--flash-attn off,diffusion=on")

    if p.get("vae_tiling"):
        cmd.append("--vae-tiling")

    for key, flag in (
        ("steps", "--steps"),
        ("cfg_scale", "--cfg-scale"),
        ("flow_shift", "--flow-shift"),
        ("sampling_method", "--sampling-method"),
    ):
        if key in p and p[key] is not None and p[key] != "":
            cmd.append(f"{flag} {shlex.quote(str(p[key]))}")

    cmd.extend(_extra_args(p.get("extra_args")))
    return " ".join(cmd)

def build_qev_cmd(cfg: dict, name: str, model: dict, base_dir: str) -> str:
    p = model.get("params", {})
    model_dir = f"{base_dir}/{model['source']['subdir'].strip('/')}"
    model_path = f"{model_dir}/{p['model_file']}"

    cmd = [
        quote_path(f"{runtime_path(cfg['server']['bin_dir'])}/qev"),
        "serve",
        f"--name {shlex.quote(name)}",
        f"--gguf {quote_path(model_path)}",
        f"--llama-server {quote_path(runtime_path(cfg['server']['bin_dir']) + '/llama-server')}",
        "--host 127.0.0.1",
        "--port ${PORT}",
    ]

    if p.get("mmproj_file"):
        mmproj_path = f"{model_dir}/{p['mmproj_file']}"
        cmd.append(f"--mmproj {quote_path(mmproj_path)}")

    if "context_window" in p:
        cmd.append(f"--max-branch-tokens {p['context_window']}")

    return " ".join(cmd)

def build_basalt_cmd(cfg: dict, name: str, model: dict, base_dir: str) -> str:
    p = model.get("params", {})
    if p.get("model_path"):
        model_path = runtime_path(str(p["model_path"]))
    elif model.get("source"):
        model_path = f"{base_dir}/{model['source']['subdir'].strip('/')}/{p['model_file']}"
    elif p.get("model_file"):
        model_path = f"{base_dir}/{str(p['model_file']).lstrip('/')}"
    else:
        raise SystemExit(f"[gateway] ERROR: basalt model '{name}' requires params.model_path or params.model_file")

    cmd = [
        quote_path(f"{runtime_path(cfg['server']['bin_dir'])}/basalt"),
        "serve",
        quote_path(model_path),
        "--host 127.0.0.1",
        "--port ${PORT}",
    ]

    for key, flag in (
        ("alias", "--alias"),
        ("max_context", "--max-context"),
        ("kv", "--kv"),
        ("ple_io", "--ple-io"),
        ("spec", "--spec"),
        ("vram_reserve_mib", "--vram-reserve-mib"),
    ):
        if key in p and p[key] is not None and p[key] != "":
            cmd.append(f"{flag} {shlex.quote(str(p[key]))}")

    vision = p.get("vision")
    if vision is True:
        cmd.append("--vision")
    elif isinstance(vision, str) and vision.strip():
        cmd.append(f"--vision {shlex.quote(vision.strip())}")

    for key in BASALT_SAMPLING_FLAGS:
        if key in p and p[key] is not None:
            cmd.append(f"--{key.replace('_', '-')} {shlex.quote(str(p[key]))}")

    cmd.extend(_extra_args(p.get("extra_args")))
    return " ".join(cmd)

def build_custom_cmd(cfg: dict, name: str, model: dict, base_dir: str) -> str:
    p = model.get("params", {})
    raw_cmd = p.get("cmd")
    if not raw_cmd:
        raise SystemExit(f"[gateway] ERROR: custom model '{name}' requires params.cmd")

    tokens = {
        "bin_dir": runtime_path(cfg["server"]["bin_dir"]),
        "models_dir": runtime_path(cfg["server"]["models_dir"]),
        "base_dir": base_dir,
        "name": name,
        "port": "${PORT}",
    }
    if isinstance(raw_cmd, list):
        parts = [quote_path(str(part).format(**tokens)) for part in raw_cmd]
    else:
        parts = [str(raw_cmd).format(**tokens)]

    parts.extend(_extra_args(p.get("extra_args")))
    rendered = " ".join(parts)

    if "0.0.0.0" in rendered:
        raise SystemExit(f"[gateway] ERROR: custom model '{name}' must not bind to 0.0.0.0")
    if "127.0.0.1" not in rendered or "${PORT}" not in rendered:
        raise SystemExit(
            f"[gateway] ERROR: custom model '{name}' cmd must bind strictly to 127.0.0.1 and use ${{PORT}}"
        )
    return rendered

def build_whisper_cmd(cfg: dict, model: dict, use_ram: bool, base_dir: str) -> str:
    p = model.get("params", {})
    model_dir = f"{base_dir}/{model['source']['subdir'].strip('/')}"
    cmd = [
        quote_path(f"{runtime_path(cfg['server']['bin_dir'])}/uv"),
        "run",
        "--script",
        quote_path(f"{REPO_ROOT / 'scripts' / 'engines' / 'whisper_server.py'}"),
        "--host 127.0.0.1",
        "--port ${PORT}",
        f"--model-dir {quote_path(model_dir)}",
        f"--model-size {shlex.quote(str(p.get('model_size', 'large-v3-turbo')))}",
        f"--device {shlex.quote(str(p.get('device', 'auto')))}",
        f"--compute-type {shlex.quote(str(p.get('compute_type', 'float16')))}",
    ]
    return " ".join(cmd)

def build_model_entry(cfg: dict, name: str, model: dict, default_ttl: int) -> dict:
    use_ram = model.get("cache_mode", "disk") == "ram" and platform.system() != "Darwin"
    base_dir = runtime_path(cfg["server"]["ram_cache_dir"]) + "/hir" if use_ram else runtime_path(cfg["server"]["models_dir"])
    engine = model.get("engine")
    ttl = int(model.get("ttl", default_ttl))

    if engine == "llama-server":
        entry: dict = {"cmd": build_llama_cmd(cfg, model, use_ram, base_dir), "ttl": ttl}
    elif engine == "sd-server":
        entry = {
            "cmd": build_sd_cmd(cfg, model, use_ram, base_dir),
            "ttl": ttl,
            "checkEndpoint": str(model.get("check_endpoint", "/v1/models")),
        }
    elif engine == "qev":
        qev_bin = Path(cfg["server"]["bin_dir"]).expanduser() / "qev"
        if not os.access(qev_bin, os.X_OK):
            raise SystemExit(
                '[gateway] ERROR: qev not found in bin_dir; run: uv tool install "qev @ git+https://github.com/OmniJev/OneJev.git"'
            )
        entry = {
            "cmd": build_qev_cmd(cfg, name, model, base_dir),
            "ttl": ttl,
            "checkEndpoint": "/health",
        }
    elif engine == "basalt":
        entry = {
            "cmd": build_basalt_cmd(cfg, name, model, base_dir),
            "ttl": ttl,
            "checkEndpoint": "/health",
        }
    elif engine == "custom":
        entry = {
            "cmd": build_custom_cmd(cfg, name, model, base_dir),
            "ttl": ttl,
            "checkEndpoint": "/health",
        }
    elif engine == "faster-whisper":
        entry = {
            "cmd": build_whisper_cmd(cfg, model, use_ram, base_dir),
            "ttl": ttl,
            "checkEndpoint": "/health",
        }
    else:
        raise SystemExit(f"[gateway] ERROR: unsupported engine '{engine}' for {name}")

    if model.get("check_endpoint"):
        entry["checkEndpoint"] = str(model["check_endpoint"])
    if model.get("aliases"):
        entry["aliases"] = [str(a) for a in model["aliases"]]
    return entry

def main():
    cfg = load_config()
    api_key = ensure_env()
    ttl = cfg.get("gateway", {}).get("model_ttl", 1800)

    groups = {
        name: {
            "swap": bool((g or {}).get("swap", True)),
            "exclusive": bool((g or {}).get("exclusive", True)),
            "persistent": bool((g or {}).get("persistent", False)),
            "members": [],
        }
        for name, g in cfg.get("groups", {}).items()
    }

    models = {}
    for name, model in cfg.get("models", {}).items():
        if not model.get("enabled"):
            continue

        group = model.get("group")
        if group not in groups:
            raise SystemExit(f"[gateway] ERROR: model '{name}' references undefined group '{group}'")
        models[name] = build_model_entry(cfg, name, model, ttl)
        groups[group]["members"].append(name)

    groups = {name: g for name, g in groups.items() if g["members"]}

    rendered = {
        "healthCheckTimeout": cfg.get("gateway", {}).get("health_check_timeout", 600),
        "apiKeys": ["${env.SERVER_API_KEY}"],
        "groups": groups,
        "models": models,
    }

    bin_dir = Path(cfg["server"]["bin_dir"]).expanduser().resolve()
    configured_bin = bin_dir / "llama-swap"
    llama_swap = str(configured_bin) if os.access(configured_bin, os.X_OK) else shutil.which("llama-swap")
    if not llama_swap:
        raise SystemExit("[gateway] ERROR: llama-swap not found. Run scripts/install/core.sh first.")

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUTPUT_PATH.parent) as staging:
        candidate = Path(staging) / OUTPUT_PATH.name
        candidate.write_text(yaml.safe_dump(rendered, sort_keys=False), encoding="utf-8")
        res = subprocess.run(
            [llama_swap, "-config", str(candidate), "-validate"],
            env={**os.environ, "SERVER_API_KEY": api_key},
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise SystemExit(
                f"[gateway] ERROR: validation failed:\n{(res.stderr or res.stdout).strip()}"
            )
        candidate.replace(OUTPUT_PATH)

    print(f"[gateway] Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
