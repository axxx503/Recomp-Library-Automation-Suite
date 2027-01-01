#!/usr/bin/env python3
"""
nvidia_15day_archiver.py (v1.0) — Copy-Only Default Tiered NVIDIA ShadowPlay Archiver.

Upgrades over v0.6:
- Loads destination (`Z:\\NVIDIA_GeForce` / 10G UNC) & retention threshold from `config.json`.
- **COPY-ONLY by default** under `--execute`; local originals are ONLY deleted when
  explicitly passing `--delete-verified` after full SHA-256 verification.
- Checks exclusive Windows file lock (skips clips open in editors/players).
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recomp_suite.config import get_server_root, load_config
from recomp_suite.safety import is_hard_blocked

CHUNK_SIZE = 1024 * 1024  # 1 MB
CAPTURE_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".png", ".jpg", ".jpeg", ".webp", ".jxr", ".hdr"}
SHADOWPLAY_NAME_RE = re.compile(
    r"^(.+?)[\s_]+\d{4}\.\d{2}\.\d{2}\s*-\s*\d{2}\.\d{2}\.\d{2}(?:\.\d+)?(?:\.DVR)?$",
    re.IGNORECASE,
)
GENERIC_PARENTS = {"nvidia", "geforce", "shadowplay", "videos", "captures", "pictures"}


def setup_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("nvidia_archiver")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def detect_local_nvidia_folders(cfg: dict[str, Any]) -> list[Path]:
    candidates: list[Path] = []
    configured = cfg.get("pc", {}).get("local_nvidia_captures", "")
    if configured:
        candidates.append(Path(configured))

    if os.name == "nt":
        import winreg

        for rp in (
            r"Software\NVIDIA Corporation\Global\ShadowPlay\NVSPCAPS",
            r"Software\NVIDIA Corporation\NVIDIA Share\Highlights",
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rp) as key:
                    for val_name in ("DefaultPathW", "DefaultPath", "SavePath"):
                        try:
                            val, _ = winreg.QueryValueEx(key, val_name)
                            if isinstance(val, bytes):
                                val = val.decode("utf-16-le", errors="ignore").rstrip("\x00")
                            if isinstance(val, str) and val.strip():
                                candidates.append(Path(val.strip()))
                        except OSError:
                            continue
            except OSError:
                continue

    home = Path.home()
    candidates.extend(
        [
            home / "Videos" / "NVIDIA",
            home / "Videos" / "GeForce",
            home / "Videos" / "ShadowPlay",
            home / "Pictures" / "NVIDIA",
        ]
    )

    unique: list[Path] = []
    seen: set[str] = set()
    for c in candidates:
        try:
            if not c.exists() or not c.is_dir() or is_hard_blocked(c, cfg)[0]:
                continue
            rc = str(c.resolve()).lower()
            if rc not in seen:
                seen.add(rc)
                unique.append(c.resolve())
        except OSError:
            continue
    return unique


def is_file_locked_windows(file_path: Path) -> bool:
    if os.name != "nt":
        return False
    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    handle = ctypes.windll.kernel32.CreateFileW(
        str(file_path), GENERIC_READ, 0, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None
    )
    if handle == INVALID_HANDLE_VALUE:
        return True
    ctypes.windll.kernel32.CloseHandle(handle)
    return False


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(CHUNK_SIZE):
            h.update(chunk)
    return h.hexdigest()


def extract_game_folder_name(file_path: Path) -> str:
    m = SHADOWPLAY_NAME_RE.match(file_path.stem)
    if m and m.group(1).strip(" ._-"):
        return re.sub(r'[<>:"/\\|?*]', "_", m.group(1).strip(" ._-"))
    parent = file_path.parent.name.strip()
    if parent and parent.lower() not in GENERIC_PARENTS:
        return re.sub(r'[<>:"/\\|?*]', "_", parent)
    return "Uncategorized_NVIDIA"


def run_archiver(
    cfg: dict[str, Any],
    execute: bool,
    delete_verified: bool,
    days: int,
    log_path: Path,
) -> int:
    logger = setup_logger(log_path)
    mode = "EXECUTE-PRUNE" if (execute and delete_verified) else ("EXECUTE-COPY-ONLY" if execute else "DRY-RUN")
    logger.info(f"=== NVIDIA {days}-Day Tiered Archiver [{mode}] ===")

    local_folders = detect_local_nvidia_folders(cfg)
    if not local_folders:
        logger.info("No local NVIDIA capture folders detected. Exiting.")
        return 0
    logger.info(f"Detected local NVIDIA folders: {[str(p) for p in local_folders]}")

    srv_root = get_server_root(cfg)
    if srv_root is None:
        logger.warning("10G NAS target (Z:\\ / UNC) unreachable. Skipping run.")
        return 1
    target_root = srv_root / "NVIDIA_GeForce"
    logger.info(f"Network destination: {target_root}")

    cutoff_seconds = days * 24 * 60 * 60
    now_ts = time.time()
    eligible = skipped_recent = skipped_locked = archived_ok = pruned = 0
    freed_bytes = 0

    for folder in local_folders:
        for dirpath, _, filenames in os.walk(folder):
            for fname in filenames:
                if fname.startswith(".") or fname.lower().endswith((".tmp", ".part", ".crdownload")):
                    continue
                src = Path(dirpath) / fname
                if src.suffix.lower() not in CAPTURE_EXTENSIONS:
                    continue
                try:
                    st = src.stat()
                except OSError:
                    continue
                if (now_ts - st.st_mtime) < cutoff_seconds:
                    skipped_recent += 1
                    continue
                if is_file_locked_windows(src):
                    skipped_locked += 1
                    logger.warning(f"[SKIP-LOCKED] File in use: {src}")
                    continue

                eligible += 1
                dest_dir = target_root / extract_game_folder_name(src)
                dest_file = dest_dir / src.name

                if not execute:
                    logger.info(f"[DRY-RUN] Would copy ({st.st_size / (1024**2):.1f} MB): {src} -> {dest_file}")
                    continue

                try:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    local_hash = compute_sha256(src)
                    if dest_file.exists():
                        if dest_file.stat().st_size == st.st_size and compute_sha256(dest_file) == local_hash:
                            archived_ok += 1
                            if delete_verified:
                                src.unlink()
                                pruned += 1
                                freed_bytes += st.st_size
                            logger.info(f"[ALREADY_VERIFIED] {src} == {dest_file}")
                            continue
                        stem, suffix = dest_file.stem, dest_file.suffix
                        idx = 1
                        while (dest_dir / f"{stem}_copy{idx}{suffix}").exists():
                            idx += 1
                        dest_file = dest_dir / f"{stem}_copy{idx}{suffix}"

                    tmp_dest = dest_dir / f".{dest_file.name}.archiving.tmp"
                    shutil.copy2(src, tmp_dest)
                    if tmp_dest.stat().st_size != st.st_size or compute_sha256(tmp_dest) != local_hash:
                        tmp_dest.unlink(missing_ok=True)
                        logger.error(f"[HASH_MISMATCH] Aborted for {src}")
                        continue
                    tmp_dest.replace(dest_file)
                    archived_ok += 1
                    if delete_verified:
                        src.unlink()
                        pruned += 1
                        freed_bytes += st.st_size
                    logger.info(f"[ARCHIVED_VERIFIED] {src} -> {dest_file} (pruned={delete_verified})")
                except OSError as exc:
                    logger.error(f"[ERROR] Failed archiving {src}: {exc}")

    logger.info(
        f"Summary [{mode}]: eligible(>={days}d)={eligible}, skipped_recent={skipped_recent}, "
        f"skipped_locked={skipped_locked}, verified={archived_ok}, pruned={pruned}, "
        f"freed={freed_bytes / (1024**3):.2f} GB"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="15-Day Tiered NVIDIA Archiver (Copy-Only default, v1.0)")
    ap.add_argument("--config", type=Path, default=None)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True, help="Preview only (default)")
    g.add_argument("--execute", action="store_true", help="Copy & SHA-256 verify (Copy-Only unless --delete-verified)")
    ap.add_argument("--delete-verified", action="store_true", help="Opt-in: remove local clip after SHA-256 match")
    ap.add_argument("--days", type=int, default=None, help="Age threshold in days (default from config: 15)")
    ap.add_argument("--log", type=Path, default=Path(__file__).resolve().parent.parent / "logs" / "nvidia_archiver.log")
    args = ap.parse_args()

    cfg = load_config(args.config)
    days = args.days if args.days is not None else int(cfg.get("pc", {}).get("nvidia_offload_days", 15))
    return run_archiver(cfg, execute=args.execute, delete_verified=args.delete_verified, days=days, log_path=args.log)


if __name__ == "__main__":
    sys.exit(main())
