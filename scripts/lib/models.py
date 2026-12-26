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
import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from huggingface_hub import hf_hub_download

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR_PARAMS = ("voices_dir",)

@dataclass
class DownloadItem:
    repo: str
    filename: str
    subdir: str
    dest_dir: Path
    dest_paht: Path
    models: list[str] = field(default_factory=list)

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="models.sh")

    parser.add_argument("--profile", action="append", help="Filter by model profile")
    parser.add_argument("--force", action="store_true", help="Redownload files even if they already exists.")

    return parser.parse_args()

def load_config() -> dict:
    settings = REPO_ROOT / "settings.yaml"
    if not settings.is_file():
        shutil.copyfile(REPO_ROOT / "settings.example.yaml", settings)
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
    token: str | None,
    force: bool
):
    dest = dest_dir / filename
    if not force and dest.is_file() and dest.stat().st_size > 0:
        print(f"[Download] skipped: {name} | {repo} :: {filename} -> {dest}")
        return

    print(f"[Download] downloading: {name} | {repo} :: {filename} -> {dest}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    hf_hub_download(
        repo_id=repo,
        filename=filename,
        local_dir=str(dest_dir),
        token=token,
        force_download=force,
    )

def ensure_dirs(cfg: dict, profiles: set[str]) -> None:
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
                target.mkdir(parents=True, exist_ok=True)
                
                print(f"[models] {key} ready: {target}")

def main():
    args = parse_args()
    cfg = load_config()

    models_dir = Path(cfg["server"]["models_dir"]).expanduser().resolve()
    token = os.environ.get("HF_TOKEN", "").strip() or None
    
    profiles = set()
    for raw in args.profile or []:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                profiles.add(cleaned)

    ensure_dirs(cfg, profiles)

    for name, repo, filename, dest_dir in iter_files(cfg, models_dir, profiles):
        download_file(name, repo, filename, dest_dir, token, args.force)

if __name__ == "__main__":
    main()
