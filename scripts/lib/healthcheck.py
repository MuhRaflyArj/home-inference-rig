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
import re
import shutil
import stat
import subprocess
import sys
import urllib.error
from pathlib import Path

from dotenv import dotenv_values

from check_common import (
    ENV_PATH,
    REPO_ROOT,
    SETTINGS_PATH,
    SkipCheck,
    WarnCheck,
    check_loopback_binding,
    check_unauth,
    fetch_models,
    http_request,
    load_config,
    parse_listen,
    print_summary,
    run_check,
)
from ram_cache import is_tmpfs_mounted

GENERATED_CONFIG_PATH = REPO_ROOT / "configs" / "llama-swap" / "config.generated.yaml"
SERVICE_UNIT = "llama-swap.service"
LAUNCHD_LABEL = "com.home-inference-rig.llama-swap"
BACKEND_PROCS = ("llama-server", "sd-server", "basalt", "qev")


def check_config_files() -> str:
    if not SETTINGS_PATH.is_file():
        raise RuntimeError("settings.yaml not found")
    if not ENV_PATH.is_file():
        raise RuntimeError(".env not found")

    mode = stat.S_IMODE(ENV_PATH.stat().st_mode)
    if mode != 0o600:
        raise RuntimeError(f".env permissions must be 0600, got {oct(mode)}")

    api_key = (dotenv_values(ENV_PATH).get("SERVER_API_KEY") or "").strip()
    if not api_key or api_key == "<token_here>":
        raise RuntimeError("SERVER_API_KEY is missing, empty, or placeholder in .env")

    if not GENERATED_CONFIG_PATH.is_file():
        raise RuntimeError(f"{GENERATED_CONFIG_PATH.relative_to(REPO_ROOT)} not found (run scripts/install/gateway.sh)")

    if SETTINGS_PATH.stat().st_mtime > GENERATED_CONFIG_PATH.stat().st_mtime:
        raise WarnCheck("settings.yaml is newer than config.generated.yaml (re-run scripts/install/gateway.sh)")

    return "settings.yaml, .env (0600), and config.generated.yaml present"


def check_service() -> str:
    system = platform.system()
    if system == "Linux":
        enabled = subprocess.run(
            ["systemctl", "--user", "is-enabled", SERVICE_UNIT],
            capture_output=True,
            text=True,
        )
        if enabled.returncode != 0:
            detail = (enabled.stderr or enabled.stdout).strip() or "disabled"
            raise RuntimeError(f"{SERVICE_UNIT} is not enabled ({detail})")

        active = subprocess.run(
            ["systemctl", "--user", "is-active", SERVICE_UNIT],
            capture_output=True,
            text=True,
        )
        if active.returncode != 0:
            detail = (active.stderr or active.stdout).strip() or "inactive"
            raise RuntimeError(f"{SERVICE_UNIT} is not active ({detail})")

        return f"{SERVICE_UNIT} enabled and active"

    if system == "Darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        if not plist.is_file():
            raise RuntimeError(f"launchd plist not found: {plist}")

        domain_target = f"gui/{os.getuid()}/{LAUNCHD_LABEL}"
        res = subprocess.run(["launchctl", "print", domain_target], capture_output=True, text=True)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip() or "not loaded"
            raise RuntimeError(f"{LAUNCHD_LABEL} is not loaded ({detail})")
        if "state = running" not in res.stdout:
            raise RuntimeError(f"{LAUNCHD_LABEL} is loaded but not running")

        return f"{LAUNCHD_LABEL} running"

    raise RuntimeError(f"unsupported OS: {system}")


def check_ram_cache(cfg: dict) -> str:
    if platform.system() == "Darwin":
        raise SkipCheck("RAM cache is Linux-only (macOS no-op)")

    uses_ram = any(m.get("enabled") and m.get("cache_mode") == "ram" for m in cfg.get("models", {}).values())
    if not uses_ram:
        raise SkipCheck("no enabled models use cache_mode: ram")

    ram_cache_dir = Path(cfg["server"]["ram_cache_dir"]).expanduser().resolve()
    if not is_tmpfs_mounted(ram_cache_dir):
        raise RuntimeError(f"{ram_cache_dir} is not mounted as tmpfs")

    return f"tmpfs mounted at {ram_cache_dir}"


def is_strict_loopback_addr(addr: str) -> bool:
    ip, sep, port = addr.rpartition(":")
    return bool(sep and ip == "127.0.0.1" and port.isascii() and port.isdigit() and 1 <= int(port) <= 65535)


def _is_whisper_pid(pid: str) -> bool:
    if not pid.isdigit():
        return False
    system = platform.system()
    if system == "Linux":
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", errors="ignore")
        except OSError:
            return False
        return "whisper_server.py" in cmdline
    if system == "Darwin":
        res = subprocess.run(["ps", "-p", pid, "-o", "args="], capture_output=True, text=True)
        return res.returncode == 0 and "whisper_server.py" in res.stdout
    return False


def check_backend_bindings() -> str:
    system = platform.system()
    if system == "Linux":
        res = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout).strip() or "ss -ltnpH failed")

        addrs = []
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) <= 3:
                continue
            matched = any(f'"{proc}"' in line for proc in BACKEND_PROCS)
            if not matched:
                matched = any(_is_whisper_pid(pid) for pid in re.findall(r"pid=(\d+)", line))
            if matched:
                addrs.append(parts[3])
    elif system == "Darwin":
        cmd = ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-a"]
        for proc in BACKEND_PROCS:
            cmd.extend(["-c", proc])
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 and not (res.returncode == 1 and not res.stdout.strip() and not res.stderr.strip()):
            raise RuntimeError((res.stderr or res.stdout).strip() or "lsof failed")

        addrs = [
            parts[8]
            for line in res.stdout.splitlines()[1:]
            if len(parts := line.split()) > 8
        ]
        py_res = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True)
        if py_res.returncode == 0:
            for line in py_res.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) > 8 and _is_whisper_pid(parts[1]) and parts[8] not in addrs:
                    addrs.append(parts[8])
    else:
        raise RuntimeError(f"unsupported OS: {system}")

    if not addrs:
        return "no backend listeners running"

    bad = [a for a in addrs if not is_strict_loopback_addr(a)]
    if bad:
        raise RuntimeError(f"non-loopback backend listeners detected: {', '.join(bad)}")

    return f"{len(addrs)} backend listener(s) strictly on 127.0.0.1"


def check_all_enabled_models(base_url: str, api_key: str, timeout: float, models_cfg: dict) -> str:
    expected = [mid for mid, m in models_cfg.items() if m.get("enabled")]
    listed = set(fetch_models(base_url, api_key, timeout))
    missing = [m for m in expected if m not in listed]
    if missing:
        raise RuntimeError(f"enabled models missing from /v1/models: {', '.join(missing)}")
    return f"{len(expected)} enabled model(s) present ({len(listed)} total)"


def check_gpu_ram(cfg: dict) -> str:
    system = platform.system()
    if system == "Linux":
        if not shutil.which("nvidia-smi"):
            raise RuntimeError("nvidia-smi not found")

        gpu_res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader"],
            capture_output=True,
            text=True,
        )
        if gpu_res.returncode != 0 or not gpu_res.stdout.strip():
            raise RuntimeError((gpu_res.stderr or gpu_res.stdout).strip() or "nvidia-smi returned no GPU info")

        gpus = [line.strip() for line in gpu_res.stdout.splitlines() if line.strip()]
        for line in gpus:
            print(f"GPU: {line}")

        if shutil.which("free"):
            mem_res = subprocess.run(["free", "-h"], capture_output=True, text=True)
            if mem_res.returncode == 0 and mem_res.stdout.strip():
                print(mem_res.stdout.strip())

        ram_dir = Path(cfg["server"].get("ram_cache_dir", "")).expanduser()
        if str(ram_dir) and is_tmpfs_mounted(ram_dir) and shutil.which("df"):
            df_res = subprocess.run(["df", "-h", str(ram_dir)], capture_output=True, text=True)
            if df_res.returncode == 0 and df_res.stdout.strip():
                print(df_res.stdout.strip())

        return "; ".join(gpus)

    if system == "Darwin":
        mem_res = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True)
        if mem_res.returncode != 0 or not mem_res.stdout.strip().isdigit():
            raise RuntimeError("failed to query hw.memsize")
        gib = int(mem_res.stdout.strip()) / (1024**3)
        print(f"Unified Memory Total: {gib:.1f} GiB")

        if shutil.which("memory_pressure"):
            mp_res = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True)
            if mp_res.returncode == 0 and mp_res.stdout.strip():
                print(mp_res.stdout.strip())
        elif shutil.which("vm_stat"):
            vs_res = subprocess.run(["vm_stat"], capture_output=True, text=True)
            if vs_res.returncode == 0 and vs_res.stdout.strip():
                print("\n".join(vs_res.stdout.strip().splitlines()[:6]))

        return f"unified memory {gib:.1f} GiB"

    raise RuntimeError(f"unsupported OS: {system}")


def check_ollama_contention() -> str:
    if not shutil.which("systemctl"):
        raise SkipCheck("systemctl not found")
    res = subprocess.run(["systemctl", "is-active", "--quiet", "ollama.service"])
    if res.returncode == 0:
        raise WarnCheck("ollama.service is active and may contend for VRAM")
    return "ollama.service inactive"


def main() -> None:
    results: list[tuple[str, str, str]] = []
    config_ok = run_check(results, "config-files", check_config_files)
    if not SETTINGS_PATH.is_file():
        print_summary(results, "healthcheck")
        sys.exit(1)

    cfg = load_config()
    host, port = parse_listen(str(cfg["server"].get("gateway_listen", "127.0.0.1:8080")))
    base_url = f"http://{host}:{port}"
    short_timeout = min(float(cfg.get("gateway", {}).get("health_check_timeout", 600)), 30.0)
    models_cfg = cfg.get("models", {})
    api_key = (dotenv_values(ENV_PATH).get("SERVER_API_KEY") or "").strip() if ENV_PATH.is_file() else ""

    print(f"[check] Running unified healthcheck against {base_url}")

    run_check(results, "service", check_service)
    run_check(results, "ram-cache", lambda: check_ram_cache(cfg))
    run_check(results, "loopback-binding", lambda: check_loopback_binding(port))
    run_check(results, "backend-bindings", check_backend_bindings)

    try:
        unauth_status, raw_body = http_request("GET", f"{base_url}/v1/models", timeout=short_timeout)
        unauth_body = raw_body if isinstance(raw_body, str) else raw_body.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        msg = f"gateway unreachable: {err}"
        results.append(("FAIL", "unauth-rejection", msg))
        print(f"[FAIL] unauth-rejection: {msg}")
        results.append(("SKIP", "models-list", "gateway unreachable"))
        print("[WARN] models-list: gateway unreachable")
    else:
        run_check(results, "unauth-rejection", lambda: check_unauth(base_url, short_timeout, unauth_status, unauth_body))
        if config_ok and api_key:
            run_check(results, "models-list", lambda: check_all_enabled_models(base_url, api_key, short_timeout, models_cfg))
        else:
            results.append(("SKIP", "models-list", "valid .env SERVER_API_KEY required"))
            print("[WARN] models-list: valid .env SERVER_API_KEY required")

    run_check(results, "gpu-ram", lambda: check_gpu_ram(cfg))
    if platform.system() == "Linux":
        run_check(results, "ollama-contention", check_ollama_contention)

    if print_summary(results, "healthcheck"):
        sys.exit(1)


if __name__ == "__main__":
    main()
