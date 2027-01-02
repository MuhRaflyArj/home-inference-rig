#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "python-dotenv>=1.0",
# ]
# ///

from __future__ import annotations

import getpass
import os
import platform
import shlex
import shutil
import socket
import subprocess
import time
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

import yaml
from dotenv import dotenv_values

from ram_cache import TMPFS_SIZE_OPT

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "configs" / "llama-swap" / "config.generated.yaml"
ENV_PATH = REPO_ROOT / ".env"

def load_config() -> dict:
    settings = REPO_ROOT / "settings.yaml"
    if not settings.is_file():
        shutil.copyfile(REPO_ROOT / "settings.example.yaml", settings)
        print("[services] Created settings.yaml from settings.example.yaml")

    return yaml.safe_load(settings.read_text(encoding="utf-8"))

def parse_listen(address: str) -> tuple[str, int]:
    ip, sep, port_str = address.strip().rpartition(":")
    if not sep or ip != "127.0.0.1" or not port_str.isascii() or not port_str.isdigit() or not 1 <= int(port_str) <= 65535:
        raise SystemExit(f"[services] ERROR: server.gateway_listen must be 127.0.0.1:<port>, got '{address}'")

    return ip, int(port_str)


def render(template: Path, subs: dict[str, str], *, xml: bool = False) -> str:
    text = template.read_text(encoding="utf-8")
    for k, v in subs.items():
        text = text.replace(f"__{k}__", xml_escape(v) if xml else v)
    return text


def wait_for_port(host: str, port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.25)

    raise SystemExit(f"[services] ERROR: gateway not listening on {host}:{port} after {timeout:.0f}s")


def run_privileged(cmd: list[str], *, input_text: str | None = None) -> None:
    full_cmd = cmd if os.geteuid() == 0 else ["sudo", *cmd]
    subprocess.run(
        full_cmd,
        input=input_text,
        text=input_text is not None,
        stdout=subprocess.DEVNULL if input_text is not None else None,
        check=True,
    )


def ensure_ram_mount_unit(ram_cache_dir: Path) -> None:
    unit_name = subprocess.run(
        ["systemd-escape", "--path", "--suffix=mount", str(ram_cache_dir)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    content = render(
        REPO_ROOT / "configs/systemd/ram-cache.mount.template",
        {
            "RAM_CACHE_DIR": str(ram_cache_dir),
            "UID": str(os.getuid()),
            "GID": str(os.getgid()),
            "TMPFS_SIZE": TMPFS_SIZE_OPT,
        },
    )

    mount_unit = Path("/etc/systemd/system") / unit_name
    run_privileged(["tee", str(mount_unit)], input_text=content)
    run_privileged(["systemctl", "daemon-reload"])
    run_privileged(["systemctl", "enable", "--now", unit_name])
    print(f"[services] Enabled persistent tmpfs mount {unit_name} at {ram_cache_dir}")


def gateway_command(bin_dir: Path, listen: str) -> list[str]:
    if load_config().get("scheduler", {}).get("enabled", False):
        uv = shutil.which("uv")
        if not uv:
            raise SystemExit("[services] uv required for scheduling")
        script = str(REPO_ROOT / "scripts/lib/scheduled_gateway.py")
        command = [uv, "run", "--script", script]
        # Resolve the environment before replacing a working service.
        subprocess.run([uv, "sync", "--script", script], check=True)
        return command
    return [str(bin_dir / "llama-swap"), "-config", str(CONFIG_PATH), "-listen", listen]


def systemd_quote(argument: str) -> str:
    escaped = argument.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    if not escaped or any(ch.isspace() or ch in "\"'\\;" for ch in escaped):
        return f'"{escaped}"'
    return escaped


def systemd_command(command: list[str]) -> str:
    """Quote an ExecStart command using systemd syntax, not shell syntax."""
    return " ".join(systemd_quote(argument) for argument in command)


def install_linux(cfg: dict, bin_dir: Path, ram_cache_dir: Path, listen: str, port: int):
    uses_ram = any(m.get("enabled") and m.get("cache_mode") == "ram" for m in cfg.get("models", {}).values())
    if uses_ram:
        ensure_ram_mount_unit(ram_cache_dir)

    unit = Path.home() / ".config/systemd/user/llama-swap.service"
    unit.parent.mkdir(parents=True, exist_ok=True)

    unit.write_text(
        render(
            REPO_ROOT / "configs/systemd/llama-swap.service.template",
            {
                "REPO_ROOT": str(REPO_ROOT),
                "ENV_FILE": str(ENV_PATH),
                "BIN_DIR": str(bin_dir),
                "COMMAND": systemd_command(gateway_command(bin_dir, listen)),
            },
        ),
        encoding="utf-8",
    )

    print(f"[services] Wrote {unit}")

    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", unit.name], check=True)
    subprocess.run(["systemctl", "--user", "restart", unit.name], check=True)

    linger = subprocess.run(
        ["loginctl", "enable-linger", getpass.getuser()],
        capture_output=True,
        text=True,
    )

    if linger.returncode != 0:
        print(f"[services] WARN: loginctl enable-linger failed: {(linger.stderr or linger.stdout).strip()}")

    subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit.name], check=True)
    wait_for_port("127.0.0.1", port)

    print(f"[services] {unit.name} active on {listen}")

def install_macos(bin_dir: Path, listen: str, port: int):
    label = "com.home-inference-rig.llama-swap"
    plist = Path.home() / f"Library/LaunchAgents/{label}.plist"
    log_path = Path.home() / "Library/Logs/home-inference-rig/llama-swap.log"

    plist.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    ram_cache_script = REPO_ROOT / "scripts/install/ram_cache.sh"
    launch_cmd = (
        f"set -a && . {shlex.quote(str(ENV_PATH))} && set +a && "
        f"{shlex.quote(str(ram_cache_script))} --sync-only && "
        f"exec {shlex.join(gateway_command(bin_dir, listen))}"
    )

    plist.write_text(
        render(
            REPO_ROOT / f"configs/launchd/{label}.plist.template",
            {
                "REPO_ROOT": str(REPO_ROOT),
                "BIN_DIR": str(bin_dir),
                "LAUNCH_CMD": launch_cmd,
                "LOG_PATH": str(log_path),
            },
            xml=True,
        ),
        encoding="utf-8",
    )

    print(f"[services] Wrote {plist}")

    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, str(plist)], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
    subprocess.run(["launchctl", "kickstart", "-k", f"{domain}/{label}"], check=True)
    subprocess.run(["launchctl", "print", f"{domain}/{label}"], check=True, stdout=subprocess.DEVNULL)

    wait_for_port("127.0.0.1", port)
    print(f"[services] {label} active on {listen} (logs: {log_path})")

def main() -> None:
    system = platform.system()
    if system not in ("Linux", "Darwin"):
        raise SystemExit(f"[services] ERROR: unsupported OS: {system}")

    cfg = load_config()
    server = cfg["server"]
    host, port = parse_listen(str(server.get("gateway_listen", "127.0.0.1:8080")))
    bin_dir = Path(server["bin_dir"]).expanduser().resolve()
    ram_cache_dir = Path(server["ram_cache_dir"]).expanduser().resolve()

    if not CONFIG_PATH.is_file() or not ENV_PATH.is_file():
        print("[services] Gateway config or .env missing: running scripts/install/gateway.sh")
        subprocess.run([str(REPO_ROOT / "scripts/install/gateway.sh")], check=True)

    os.chmod(ENV_PATH, 0o600)
    api_key = (dotenv_values(ENV_PATH).get("SERVER_API_KEY") or "").strip()
    if not api_key or api_key == "<token_here>":
        raise SystemExit("[services] ERROR: SERVER_API_KEY is missing, empty, or placeholder in .env")

    if not os.access(bin_dir / "llama-swap", os.X_OK):
        raise SystemExit(f"[services] ERROR: llama-swap not found in {bin_dir}. Run scripts/install/core.sh first.")

    if system == "Linux":
        install_linux(cfg, bin_dir, ram_cache_dir, f"{host}:{port}", port)
    else:
        install_macos(bin_dir, f"{host}:{port}", port)


if __name__ == "__main__":
    main()
