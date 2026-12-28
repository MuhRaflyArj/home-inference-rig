#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
# ]
# ///

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_PATH = REPO_ROOT / "settings.yaml"
EXAMPLE_PATH = REPO_ROOT / "settings.example.yaml"

def load_config() -> dict:
    if not SETTINGS_PATH.is_file():
        shutil.copyfile(EXAMPLE_PATH, SETTINGS_PATH)
        print("[tailscale] Created settings.yaml from settings.example.yaml")

    return yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8"))

def parse_listen(address: str, field: str) -> tuple[str, int]:
    ip, sep, port_str = address.strip().rpartition(":")
    if not sep or ip != "127.0.0.1" or not port_str.isascii() or not port_str.isdigit() or not 1 <= int(port_str) <= 65535:
        raise SystemExit(f"[tailscale] ERROR: {field} must be 127.0.0.1:<port>, got '{address}'")

    return ip, int(port_str)

def get_tailscale_dns() -> str:
    if not shutil.which("tailscale"):
        raise SystemExit(f"[tailscale] ERROR: tailscale CLI not found")

    res = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"[tailscale] ERROR: tailscale status failed")

    status = json.loads(res.stdout)
    if status.get("BackendState") != "Running":
        raise SystemExit(f"[tailscale] ERROR: Tailscale is not connected, run 'tailscale up' first")

    dns_name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    if not dns_name:
        raise SystemExit("[tailscale] ERROR: MagicDNS name is empty. Enable MagicDNS and HTTPS in the tailnet")

    return dns_name

def run_serve(args: list[str]):
    res = subprocess.run(["tailscale", "serve", *args], capture_output=True, text=True)
    if res.returncode == 0:
        return

    detail = res.stderr.strip() or res.stdout.strip()
    raise SystemExit(f"[tailscale] ERROR: tailscale serve failed: {detail}")

def update_settings_urls(base_url: str, render_base_url: str) -> None:
    text = SETTINGS_PATH.read_text(encoding="utf-8")
    for key, val in (("base_url", base_url), ("render_base_url", render_base_url)):
        text, count = re.subn(
            rf"^(\s+{key}:\s*)[^\n#]*?(\s*(?:#.*)?)$",
            rf'\g<1>"{val}"\g<2>',
            text,
            count=1,
            flags=re.MULTILINE,
        )
        if not count:
            text = re.sub(r"^(server:\s*(?:#.*)?\n)", rf'\g<1>  {key}: "{val}"\n', text, count=1, flags=re.MULTILINE)

    SETTINGS_PATH.write_text(text, encoding="utf-8")

def main():
    cfg = load_config()
    server = cfg["server"]

    _, gateway_port = parse_listen(str(server.get("gateway_listen", "127.0.0.1:8080")), "server.gateway_listen")
    _, worker_port = parse_listen(str(server.get("worker_listen", "127.0.0.1:3001")), "server.worker_listen")

    dns_name = get_tailscale_dns()
    run_serve(["--bg", f"http://127.0.0.1:{gateway_port}"])
    run_serve(["--bg", "--set-path=/render", f"http://127.0.0.1:{worker_port}"])

    base_url = f"https://{dns_name}"
    render_base_url = f"{base_url}/render"
    update_settings_urls(base_url, render_base_url)

    print(f"SERVER_BASE_URL={base_url}")
    print(f"RENDER_BASE_URL={render_base_url}")

if __name__ == "__main__":
    main()