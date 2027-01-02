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
import json
import os
import platform
import shutil
import subprocess
import tempfile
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
                if not dest.is_relative_to(ram_cache_dir) or ".." in dest.parts:
                    raise SystemExit(f"[ram-cache] Invalid cache path: {dest}")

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

def sync_file(src: Path, dst: Path, ram_cache_dir: Path, dry_run: bool) -> None:
    src_stat = src.stat()
    if dst.is_file():
        dst_stat = dst.stat()

        if dst_stat.st_size == src_stat.st_size and dst_stat.st_mtime_ns == src_stat.st_mtime_ns:
            prefix = "[ram-cache] [dry-run] skipped" if dry_run else "[ram-cache] skipped"
            print(f"{prefix}: {dst.relative_to(ram_cache_dir)}")
            return

    if dry_run:
        print(f"[ram-cache] [dry-run] would copy: {src} -> {dst}")
        return

    print(f"[ram-cache] copying: {dst.relative_to(ram_cache_dir)}")
    tmp = None

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as f:
            tmp = Path(f.name)
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except OSError as exc:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        if exc.errno == errno.ENOSPC:
            raise SystemExit(
                f"[ram-cache] ERROR: out of RAM (ENOSPC) while syncing {dst.relative_to(ram_cache_dir)} "
                f"into {ram_cache_dir}; partial file removed."
            ) from None

        raise SystemExit(f"[ram-cache] ERROR: failed to copy {src} -> {dst}: {exc.strerror or exc}") from None

def identity(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_ino, stat.st_ctime_ns]


def load_manifest(manifest: Path) -> dict[str, list[int]]:
    if not manifest.exists():
        return {}
    try:
        owned = json.loads(manifest.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"[ram-cache] ERROR: invalid manifest {manifest}: {exc}") from None
    if not isinstance(owned, dict) or any(
        not isinstance(name, str)
        or not isinstance(identity_value, list)
        or len(identity_value) != 2
        or any(not isinstance(part, int) for part in identity_value)
        for name, identity_value in owned.items()
    ):
        raise SystemExit(f"[ram-cache] ERROR: invalid manifest format: {manifest}")
    return owned


def sync_cache(root: Path, files: list[tuple[Path, Path]], dry_run: bool) -> None:
    """Only touch files we copied. Leave legacy files and user replacements alone."""
    manifest = root / ".hir-files.json"
    if root.is_symlink() or manifest.is_symlink():
        raise SystemExit(f"[ram-cache] Refusing symlink at {root} or {manifest}")
    owned = load_manifest(manifest)
    expected = {dst for _, dst in files}

    for path in expected | {root / name for name in owned}:
        if path == manifest or not path.is_relative_to(root) or path.resolve() != path:
            raise SystemExit(f"[ram-cache] Invalid managed path: {path}")
        if not path.exists():
            continue
        name = str(path.relative_to(root))
        if owned.get(name) != identity(path):
            if path in expected:
                raise SystemExit(f"[ram-cache] Refusing to overwrite unmanaged file: {path}")
            continue
        if path not in expected:
            if dry_run:
                print(f"[ram-cache] [dry-run] would prune: {name}")
            else:
                path.unlink()
                print(f"[ram-cache] pruned: {name}")

    if dry_run:
        for src, dst in files:
            sync_file(src, dst, root, True)
        return

    try:
        for src, dst in files:
            sync_file(src, dst, root, False)
    finally:
        # Remember completed copies even if a later model runs out of RAM.
        if root.is_dir():
            current = {str(p.relative_to(root)): identity(p) for p in expected if p.is_file()}
            with tempfile.TemporaryDirectory(dir=root) as staging:
                candidate = Path(staging) / "manifest"
                candidate.write_text(json.dumps(current))
                candidate.replace(manifest)

def main():
    if platform.system() == "Darwin":
        return

    if platform.system() != "Linux":
        raise SystemExit(f"[ram-cache] ERROR: unsupported OS: {platform.system()}")

    args = parse_args()
    cfg = load_config(args.dry_run)

    models_dir = Path(cfg["server"]["models_dir"]).expanduser().resolve()
    ram_cache_dir = Path(cfg["server"]["ram_cache_dir"]).expanduser().resolve()

    root = ram_cache_dir / "hir"
    files = collect_ram_files(cfg, models_dir, root)
    if not files and not args.mount_only:
        if is_tmpfs_mounted(ram_cache_dir):
            sync_cache(root, [], args.dry_run)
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

    if not args.dry_run and not is_tmpfs_mounted(ram_cache_dir):
        raise SystemExit(f"[ram-cache] ERROR: {ram_cache_dir} is not mounted as tmpfs")
    sync_cache(root, files, args.dry_run)

if __name__ == "__main__":
    main()
