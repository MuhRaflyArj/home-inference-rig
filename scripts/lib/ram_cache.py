#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pyyaml>=6.0",
# ]
# ///

from __future__ import annotations

import argparse
import errno
import os
import platform
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TMPFS_SIZE_OPT = "90%"

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ram_cache.sh")

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mount-only", action="store_true", help="Only mount the tmpfs RAM cache directory.")
    mode.add_argument("--sync-only", action="store_true", help="Only sync/prune models into already mounted tmpfs.")
    parser.add_argument("--dry-run", action="store_true", help="Preview mount, sync, and prune actions.")

    return parser.parse_args()

def load_config(dry_run: bool) -> dict:
    settings = REPO_ROOT / "settings.yaml"
    example = REPO_ROOT / "settings.example.yaml"

    if settings.is_file():
        return yaml.safe_load(settings.read_text(encoding="utf-8"))

    if dry_run:
        print("[ram-cache] [dry-run] settings.yaml not found, reading settings.example.yaml")
        return yaml.safe_load(example.read_text(encoding="utf-8"))

    shutil.copyfile(example, settings)
    print("[ram-cache] Created settings.yaml from settings.example.yaml")
    return yaml.safe_load(settings.read_text(encoding="utf-8"))

def collect_ram_files(cfg: dict, models_dir: Path, ram_cache_dir: Path) -> list[tuple[Path, Path]]:
    seen = set()
    pairs = []

    for model in cfg.get("models", {}).values():
        if not model.get("enabled") or model.get("cache_mode", "disk") != "ram":
            continue
        if model.get("source_type") == "local" or (not model.get("sources") and not model.get("source")):
            continue

        sources = model.get("sources") or [model["source"]]
        for src in sources:
            subdir = src["subdir"].strip("/")
            
            for filename in src["files"]:
                dest = ram_cache_dir / subdir / filename

                if dest not in seen:
                    seen.add(dest)
                    pairs.append((models_dir / subdir / filename, dest))

    return pairs

def is_tmpfs_mounted(target: Path) -> bool:
    target_str = str(target)
    try:
        mounts = Path("/proc/mounts").read_text(encoding="utf-8")
    except OSError:
        return False

    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue

        mountpoint = parts[1].replace("\\040", " ")
        fstype = parts[2]
        if mountpoint == target_str and fstype == "tmpfs":
            return True

    return False

def run_privileged(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
    full_cmd = cmd if os.geteuid() == 0 else ["sudo", *cmd]
    return subprocess.run(full_cmd)

def ensure_mounted(ram_cache_dir: Path, dry_run: bool) -> None:
    if is_tmpfs_mounted(ram_cache_dir):
        print(f"[ram-cache] tmpfs already mounted at {ram_cache_dir}")
        return

    opts = f"uid={os.getuid()},gid={os.getgid()},mode=0755,size={TMPFS_SIZE_OPT}"

    if dry_run:
        print(f"[ram-cache] [dry-run] would mount tmpfs at {ram_cache_dir} ({opts})")
        return

    if not ram_cache_dir.is_dir():
        res = run_privileged(["mkdir", "-p", str(ram_cache_dir)])
        if res.returncode != 0:
            raise SystemExit(f"[ram-cache] ERROR: failed to create {ram_cache_dir} (exit {res.returncode})")

    res = run_privileged(["mount", "-t", "tmpfs", "-o", opts, "tmpfs", str(ram_cache_dir)])
    if res.returncode != 0:
        raise SystemExit(f"[ram-cache] ERROR: failed to mount tmpfs at {ram_cache_dir} (exit {res.returncode})")

    print(f"[ram-cache] Mounted tmpfs at {ram_cache_dir} ({opts})")

def sync_file(src: Path, dst: Path, ram_cache_dir: Path, dry_run: bool, mounted: bool) -> None:
    src_stat = src.stat()
    if mounted and dst.is_file():
        dst_stat = dst.stat()

        if dst_stat.st_size == src_stat.st_size and dst_stat.st_mtime_ns == src_stat.st_mtime_ns:
            prefix = "[ram-cache] [dry-run] skipped" if dry_run else "[ram-cache] skipped"
            print(f"{prefix}: {dst.relative_to(ram_cache_dir)}")
            return

    if dry_run:
        print(f"[ram-cache] [dry-run] would copy: {src} -> {dst}")
        return

    print(f"[ram-cache] copying: {dst.relative_to(ram_cache_dir)}")
    tmp = dst.with_name(f".{dst.name}.tmp")

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        if exc.errno == errno.ENOSPC:
            raise SystemExit(
                f"[ram-cache] ERROR: out of RAM (ENOSPC) while syncing {dst.relative_to(ram_cache_dir)} "
                f"into {ram_cache_dir}; partial file removed."
            ) from None

        raise SystemExit(f"[ram-cache] ERROR: failed to copy {src} -> {dst}: {exc.strerror or exc}") from None

def prune_stale(ram_cache_dir: Path, expected: set[Path], dry_run: bool):
    if not ram_cache_dir.is_dir():
        return

    for root, dirs, files in os.walk(ram_cache_dir, topdown=False):
        root_path = Path(root)

        for name in files:
            path = root_path / name

            if path not in expected:
                if dry_run:
                    print(f"[ram-cache] [dry-run] would prune: {path.relative_to(ram_cache_dir)}")
                else:
                    path.unlink()
                    print(f"[ram-cache] pruned: {path.relative_to(ram_cache_dir)}")

        for name in dirs:
            dir_path = root_path / name
            if not dry_run:
                try:
                    dir_path.rmdir()
                except OSError:
                    pass

def main():
    if platform.system() == "Darwin":
        return

    if platform.system() != "Linux":
        raise SystemExit(f"[ram-cache] ERROR: unsupported OS: {platform.system()}")

    args = parse_args()
    cfg = load_config(args.dry_run)

    models_dir = Path(cfg["server"]["models_dir"]).expanduser().resolve()
    ram_cache_dir = Path(cfg["server"]["ram_cache_dir"]).expanduser().resolve()

    files = collect_ram_files(cfg, models_dir, ram_cache_dir)
    if not files and not args.mount_only:
        if is_tmpfs_mounted(ram_cache_dir):
            prune_stale(ram_cache_dir, set(), args.dry_run)
            print("[ram-cache] No enabled models use cache_mode: ram; pruned stale tmpfs files.")
        else:
            print("[ram-cache] No enabled models use cache_mode: ram; nothing to do.")
        return

    if not args.mount_only:
        missing = [src for src, _ in files if not src.is_file() or src.stat().st_size == 0]
        if missing:
            listed = "\n  - ".join(str(p) for p in missing)
            raise SystemExit(
                f"[ram-cache] ERROR: missing source model file(s) in {models_dir}:\n  - {listed}\n"
                "Run scripts/install/models.sh first."
            )

    if args.sync_only:
        if not is_tmpfs_mounted(ram_cache_dir):
            raise SystemExit(
                f"[ram-cache] ERROR: {ram_cache_dir} is not a mounted tmpfs. "
                "Run scripts/install/ram_cache.sh (without --sync-only) first."
            )
    else:
        ensure_mounted(ram_cache_dir, args.dry_run)

    if args.mount_only:
        return

    mounted = is_tmpfs_mounted(ram_cache_dir)
    if mounted:
        expected = {dst for _, dst in files}
        prune_stale(ram_cache_dir, expected, args.dry_run)

    for src, dst in files:
        sync_file(src, dst, ram_cache_dir, args.dry_run, mounted)

if __name__ == "__main__":
    main()
