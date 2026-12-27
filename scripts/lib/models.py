#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
#   "huggingface_hub>=0.25",
# ]
# ///

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import yaml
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


def iter_files(
    cfg: dict,
    models_dir: Path,
    profiles: set[str],
) -> Iterator[tuple[str, str, str, Path]]:
    seen = set()
    for name, model in cfg["models"].items():
        if not model.get("enabled") or (profiles and model["profile"] not in profiles):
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
) -> None:
    dest = dest_dir / filename
    if not force and dest.is_file() and dest.stat().st_size > 0:
        prefix = "[Download] [dry-run] skipped" if dry_run else "[Download] skipped"
        print(f"{prefix}: {name} | {repo} :: {filename} -> {dest}")
        return

    if dry_run:
        print(f"[Download] [dry-run] would download: {name} | {repo} :: {filename} -> {dest}")
        return

    print(f"[Download] downloading: {name} | {repo} :: {filename} -> {dest}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        hf_hub_download(
            repo_id=repo,
            filename=filename,
            local_dir=str(dest_dir),
            force_download=force,
        )
    except HfHubHTTPError:
        print(
            f"[Download] WARN: {name} | {repo} :: {filename} is unavailable or could not be downloaded.",
            file=sys.stderr,
        )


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


def main() -> None:
    args = parse_args()
    cfg = load_config(args.dry_run)

    models_dir = Path(cfg["server"]["models_dir"]).expanduser().resolve()

    profiles = set()
    for raw in args.profile or []:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                profiles.update(PROFILE_ALIASES.get(cleaned, (cleaned,)))

    files = list(iter_files(cfg, models_dir, profiles))
    if profiles and not files:
        raise SystemExit(
            f"[models] ERROR: no enabled models matched profile(s): {', '.join(sorted(profiles))}"
        )

    ensure_dirs(cfg, profiles, args.dry_run)

    for name, repo, filename, dest_dir in files:
        download_file(name, repo, filename, dest_dir, args.force, args.dry_run)


if __name__ == "__main__":
    main()
