#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///

from __future__ import annotations

import argparse
import os
import platform
import shlex
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

SOURCE_LINE = '[ -f "$HOME/.config/server.env" ] && . "$HOME/.config/server.env"'


def normalize_url(raw: str) -> str:
    parsed = urlsplit(raw.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
        raise SystemExit(f"[client] ERROR: invalid URL '{raw}'")

    path = parsed.path.rstrip("/")
    while path == "/v1" or path.endswith("/v1"):
        path = path[:-3].rstrip("/")

    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def write_env_file(env_path: Path, values: dict[str, str]) -> None:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(f"export {k}={shlex.quote(v)}" for k, v in values.items()) + "\n"
    fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.chmod(env_path, 0o600)


def detect_rc_file() -> Path:
    shell = Path(os.environ.get("SHELL", "")).name
    if shell == "zsh":
        return Path.home() / ".zshrc"
    if shell == "bash":
        return Path.home() / ".bashrc"
    return Path.home() / (".zshrc" if platform.system() == "Darwin" else ".bashrc")


def ensure_rc_sourcing(rc_path: Path) -> bool:
    existing = rc_path.read_text(encoding="utf-8") if rc_path.is_file() else ""
    if ".config/server.env" in existing:
        return False

    rc_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = "\n" if existing and not existing.endswith("\n") else ""
    with rc_path.open("a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{SOURCE_LINE}\n")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(prog="client.sh")
    parser.add_argument("--url", help="Gateway base URL (fallback: SERVER_BASE_URL)")
    parser.add_argument("--api-key", help="Gateway API key (fallback: SERVER_API_KEY)")
    rc_group = parser.add_mutually_exclusive_group()
    rc_group.add_argument("--rc-file", help="Shell startup file to update")
    rc_group.add_argument("--no-rc", action="store_true", help="Skip updating shell startup file")
    args = parser.parse_args()

    raw_url = (args.url or os.environ.get("SERVER_BASE_URL", "")).strip()
    api_key = (args.api_key or os.environ.get("SERVER_API_KEY", "")).strip()
    if not raw_url:
        raise SystemExit("[client] ERROR: --url (or SERVER_BASE_URL) is required")
    if not api_key:
        raise SystemExit("[client] ERROR: --api-key (or SERVER_API_KEY) is required")
    if api_key == "<token_here>":
        raise SystemExit("[client] ERROR: --api-key (or SERVER_API_KEY) is still placeholder '<token_here>'")

    base_url = normalize_url(raw_url)
    env_path = Path.home() / ".config" / "server.env"
    write_env_file(
        env_path,
        {
            "SERVER_BASE_URL": base_url,
            "GATEWAY_URL": base_url,
            "OPENAI_BASE_URL": f"{base_url}/v1",
            "SERVER_API_KEY": api_key,
            "OPENAI_API_KEY": api_key,
        },
    )

    print(f"[client] Wrote {env_path} (0600)")
    print(f"[client] SERVER_BASE_URL={base_url}")
    print(f"[client] OPENAI_BASE_URL={base_url}/v1")

    if not args.no_rc:
        rc_path = Path(args.rc_file).expanduser() if args.rc_file else detect_rc_file()
        if ensure_rc_sourcing(rc_path):
            print(f"[client] Added sourcing line to {rc_path}")


if __name__ == "__main__":
    main()