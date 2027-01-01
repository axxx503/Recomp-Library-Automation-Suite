#!/usr/bin/env python3
"""
pc_to_server_migrator.py (v1.0) — Copy-Only Default Console Migrator to 10GbE NAS (Z:\\).

Upgrades over v0.6:
- Loads all paths and protected boundaries from `config.json` (zero hardcoded personal paths).
- **COPY-ONLY by default** even under `--execute`; local originals are ONLY deleted when
  BOTH `--execute` AND `--delete-verified` are explicitly provided AND 100% SHA-256 matches!
- Hard Blocklist enforces ZERO touch on `steamapps\\common`, personal protected dirs,
  PC games, PS4, PS5, and active Switch 2 SSD games (`orbitals-deluxe-edition`, `the-duskbloods-network-test`).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recomp_suite.config import get_server_root, load_config
from recomp_suite.safety import is_hard_blocked, is_pc_ssd_only_path

CHUNK_SIZE = 1024 * 1024  # 1 MB
HOMEWORK_EXTS = {".docx", ".pdf", ".pptx", ".xlsx", ".bat", ".exe"}


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while c := f.read(CHUNK_SIZE):
            h.update(c)
    return h.hexdigest()


def build_migration_plan(cfg: dict[str, Any], dest_root: Path) -> list[tuple[Path, Path, str]]:
    """Build safe migration plan strictly from `pc.local_roms_migration_sources` in config.json."""
    plan: list[tuple[Path, Path, str]] = []
    sources = cfg.get("pc", {}).get("local_roms_migration_sources", [])

    for entry in sources:
        if not isinstance(entry, dict):
            continue
        src_dir = Path(entry.get("source", ""))
        console = str(entry.get("console", "")).strip()
        role = str(entry.get("role", "games")).strip()
        skip_exts = set(entry.get("skip_exts", HOMEWORK_EXTS))
        if not src_dir.exists() or not console:
            continue
        if is_hard_blocked(src_dir, cfg)[0] or is_pc_ssd_only_path(src_dir, cfg):
            continue

        for dp, dns, fns in os.walk(src_dir):
            dns[:] = [
                d
                for d in dns
                if not d.startswith(".")
                and not is_hard_blocked(Path(dp) / d, cfg)[0]
                and not is_pc_ssd_only_path(Path(dp) / d, cfg)
            ]
            for fn in fns:
                if fn.startswith("."):
                    continue
                fp = Path(dp) / fn
                if fp.suffix.lower() in skip_exts:
                    continue
                if is_hard_blocked(fp, cfg)[0] or is_pc_ssd_only_path(fp, cfg):
                    continue
                rel = fp.relative_to(src_dir)
                dst = dest_root / console / role / rel
                plan.append((fp, dst, f"{console}/{role}"))

    return plan


def main() -> int:
    ap = argparse.ArgumentParser(description="Copy-Only default PC -> 10G NAS (Z:\\) Console Migrator (v1.0)")
    ap.add_argument("--config", type=Path, default=None)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True, help="Preview only (default)")
    g.add_argument("--execute", action="store_true", help="Copy and SHA-256 verify to Z:\\ (Copy-Only by default)")
    ap.add_argument(
        "--delete-verified",
        action="store_true",
        help="Opt-in: delete local source ONLY after 100%% SHA-256 match on Z:\\",
    )
    ap.add_argument("--workers", type=int, default=4, help="Parallel copy threads (default: 4)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    dest_root = get_server_root(cfg)
    if dest_root is None:
        print("ERROR: Server share (Z:\\ or configured 10G UNC) is not reachable.")
        return 1

    plan = build_migration_plan(cfg, dest_root)
    by_bucket: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    total_bytes = 0
    for src, _, label in plan:
        sz = src.stat().st_size if src.exists() else 0
        by_bucket[label][0] += 1
        by_bucket[label][1] += sz
        total_bytes += sz

    mode = "EXECUTE-PRUNE" if (args.execute and args.delete_verified) else ("EXECUTE-COPY-ONLY" if args.execute else "DRY-RUN")
    print(f"=== PC -> {dest_root} Console Migrator [{mode}] ===")
    print(f"Configured sources: {len(cfg.get('pc', {}).get('local_roms_migration_sources', []))}")
    print(f"Total files queued: {len(plan)} ({total_bytes / (1024**3):.2f} GB)")
    for label, (cnt, b) in sorted(by_bucket.items()):
        print(f"  {label:<28} {cnt:>6} files  ({b / (1024**3):.2f} GB)")

    if not args.execute or not plan:
        print("\n[DRY-RUN] No files copied or deleted. Configure `pc.local_roms_migration_sources` in config.json.")
        return 0

    if args.delete_verified:
        confirm = input("Type CONFIRM-DELETE to copy, SHA-256 verify, and delete local originals: ").strip()
        if confirm != "CONFIRM-DELETE":
            print("Aborted.")
            return 1

    log_dir = Path(__file__).resolve().parent.parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "pc_migration.log"
    lock = threading.Lock()
    stats = {"copied": 0, "pruned": 0, "errors": 0}

    with log_path.open("a", encoding="utf-8") as lf:
        def process_one(item: tuple[Path, Path, str]) -> None:
            src, dst, _ = item
            if not src.exists():
                return
            for attempt in range(4):
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    src_hash = sha256_file(src)
                    src_size = src.stat().st_size
                    if dst.exists() and dst.stat().st_size == src_size and sha256_file(dst) == src_hash:
                        if args.delete_verified:
                            src.unlink()
                            with lock:
                                stats["pruned"] += 1
                        with lock:
                            stats["copied"] += 1
                            lf.write(f"[VERIFIED_EXISTING] {src} == {dst} ({src_hash})\n")
                        return
                    tmp_dst = dst.with_name(f".{dst.name}.migrating.tmp")
                    shutil.copy2(src, tmp_dst)
                    if sha256_file(tmp_dst) != src_hash or tmp_dst.stat().st_size != src_size:
                        tmp_dst.unlink(missing_ok=True)
                        with lock:
                            stats["errors"] += 1
                            lf.write(f"[HASH_MISMATCH] {src}\n")
                        return
                    tmp_dst.replace(dst)
                    if args.delete_verified:
                        src.unlink()
                        with lock:
                            stats["pruned"] += 1
                    with lock:
                        stats["copied"] += 1
                        lf.write(f"[COPIED_VERIFIED] {src} -> {dst} ({src_hash})\n")
                    return
                except OSError as exc:
                    if attempt < 3:
                        time.sleep(3)
                        continue
                    with lock:
                        stats["errors"] += 1
                        lf.write(f"[ERROR] {src} -> {exc}\n")

        plan.sort(key=lambda it: it[0].stat().st_size if it[0].exists() else 0, reverse=True)
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            list(pool.map(process_one, plan))

    print(f"[DONE] copied_verified={stats['copied']}, pruned_local={stats['pruned']}, errors={stats['errors']}. Log: {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
