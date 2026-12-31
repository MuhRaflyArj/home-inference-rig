#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "huggingface_hub>=0.25",
#   "python-dotenv>=1.0",
# ]
# ///

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import yaml
from dotenv import dotenv_values, load_dotenv
from huggingface_hub import hf_hub_download
from huggingface_hub.errors import HfHubHTTPError

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR_PARAMS = ("voices_dir",)
PROFILE_ALIASES = {"multimodal": ("tts", "image")}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="models.sh")

    parser.add_argument("--profile", action="append", help="Filter by model profile")
    parser.add_argument("--force", action="store_true", help="Redownload files even if they already exist.")
    parser.add_argument("--dry-run", action="store_true", help="Preview downloads without writing to disk.")

    return parser.parse_args()


def load_config(dry_run: bool = False) -> dict:
    settings = REPO_ROOT / "settings.yaml"
    example = REPO_ROOT / "settings.example.yaml"

    if settings.is_file():
        return yaml.safe_load(settings.read_text(encoding="utf-8"))

    if dry_run:
        print("[models] [dry-run] settings.yaml not found; reading settings.example.yaml")
        return yaml.safe_load(example.read_text(encoding="utf-8"))

    shutil.copyfile(example, settings)
    print("[models] Created settings.yaml from settings.example.yaml")
    return yaml.safe_load(settings.read_text(encoding="utf-8"))


def is_local_model(model: dict) -> bool:
    return model.get("source_type") == "local" or (not model.get("sources") and not model.get("source"))


def iter_files(
    cfg: dict,
    models_dir: Path,
    profiles: set[str],
) -> Iterator[tuple[str, str, str, Path]]:
    seen = set()
    for name, model in cfg["models"].items():
        if not model.get("enabled") or (profiles and model["profile"] not in profiles):
            continue
        if is_local_model(model):
            print(f"[models] skipped local-only model: {name}")
            continue

        sources = model.get("sources") or [model["source"]]
        for src in sources:
            dest_dir = models_dir / src["subdir"]

            for filename in src["files"]:
                key = (src["repo"], filename, dest_dir / filename)
                if key not in seen:
                    seen.add(key)
                    yield name, src["repo"], filename, dest_dir


def download_file(
    name: str,
    repo: str,
    filename: str,
    dest_dir: Path,
    force: bool,
    dry_run: bool,
) -> bool:
    dest = dest_dir / filename
    if not force and dest.is_file() and dest.stat().st_size > 0:
        prefix = "[Download] [dry-run] skipped" if dry_run else "[Download] skipped"
        print(f"{prefix}: {name} | {repo} :: {filename} -> {dest}")
        return True

    if dry_run:
        print(f"[Download] [dry-run] would download: {name} | {repo} :: {filename} -> {dest}")
        return True

    print(f"[Download] downloading: {name} | {repo} :: {filename} -> {dest}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        hf_hub_download(
            repo_id=repo,
            filename=filename,
            local_dir=str(dest_dir),
            force_download=force,
        )
    except HfHubHTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        hint = " Check HF_TOKEN in .env (and that the repo is not gated)." if status in (401, 403) else ""
        print(
            f"[Download] WARN: {name} | {repo} :: {filename} is unavailable or could not be downloaded"
            f"{f' (HTTP {status})' if status else ''}.{hint}",
            file=sys.stderr,
        )
        return False
    return True


def ensure_dirs(cfg: dict, profiles: set[str], dry_run: bool) -> None:
    seen = set()

    for model in cfg["models"].values():
        if not model.get("enabled") or (profiles and model["profile"] not in profiles):
            continue

        params = model.get("params", {})
        for key in MODEL_DIR_PARAMS:
            raw_dir = params.get(key)
            if not raw_dir:
                continue

            target = Path(raw_dir).expanduser().resolve()
            if target not in seen:
                seen.add(target)
                if dry_run:
                    status = "exists" if target.is_dir() else "would create"
                    print(f"[models] [dry-run] {key} ({status}): {target}")
                else:
                    target.mkdir(parents=True, exist_ok=True)
                    print(f"[models] {key} ready: {target}")


def warm_stt_env() -> None:
    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    print("[models] warming faster-whisper uv environment...")
    res = subprocess.run(
        [uv, "run", "--script", str(REPO_ROOT / "scripts/engines/whisper_server.py"), "--help"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise SystemExit(
            f"[models] ERROR: faster-whisper environment warmup failed:\n{(res.stderr or res.stdout).strip()}"
        )
    print("[models] faster-whisper uv environment ready")

def check_prerequisites(cfg: dict, matched: list[dict], env_path: Path) -> None:
    if env_path.is_file():
        key = (dotenv_values(env_path).get("SERVER_API_KEY") or "").strip()
        if not key or key == "<token_here>":
            raise SystemExit("[models] Set SERVER_API_KEY in .env before downloading models.")

    for model in matched:
        if model["engine"] not in {"basalt", "llama-server"}:
            continue
        binary = Path(cfg["server"]["bin_dir"]).expanduser() / model["engine"]
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise SystemExit(f"[models] Missing executable {binary}. See README or use settings.chat.yaml.")
        if model["engine"] == "basalt" and is_local_model(model):
            params = model["params"]
            path = (Path(params["model_path"]).expanduser() if params.get("model_path")
                    else Path(cfg["server"]["models_dir"]).expanduser() / params["model_file"])
            if not path.is_file() or not path.stat().st_size:
                raise SystemExit(f"[models] Missing local Basalt weights: {path}. See README or use settings.chat.yaml.")


def main() -> None:
    args = parse_args()
    env_path = REPO_ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=True)
    cfg = load_config(args.dry_run)

    models_dir = Path(cfg["server"]["models_dir"]).expanduser().resolve()

    profiles = set()
    for raw in args.profile or []:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                profiles.update(PROFILE_ALIASES.get(cleaned, (cleaned,)))

    matched = [
        m for m in cfg["models"].values()
        if m.get("enabled") and (not profiles or m["profile"] in profiles)
    ]
    if not args.dry_run:
        check_prerequisites(cfg, matched, env_path)
    files = list(iter_files(cfg, models_dir, profiles))
    if profiles and not matched:
        raise SystemExit(
            f"[models] ERROR: no enabled models matched profile(s): {', '.join(sorted(profiles))}"
        )
    if not files:
        if matched:
            print("[models] All matched enabled models are local-only; nothing to download.")
        return

    ensure_dirs(cfg, profiles, args.dry_run)

    failures: list[tuple[str, str, str]] = []
    for name, repo, filename, dest_dir in files:
        if not download_file(name, repo, filename, dest_dir, args.force, args.dry_run):
            failures.append((name, repo, filename))

    if failures:
        listed = "\n  - ".join(f"{name} | {repo} :: {filename}" for name, repo, filename in failures)
        raise SystemExit(f"[models] ERROR: {len(failures)} download(s) failed:\n  - {listed}")

    if not args.dry_run and (not profiles or "stt" in profiles) and any(
        m.get("enabled") and m.get("profile") == "stt" for m in cfg["models"].values()
    ):
        warm_stt_env()


if __name__ == "__main__":
    main()
