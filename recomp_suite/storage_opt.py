"""
Safe Storage Optimizer & Forgotten Archive Reporter (`recomp storage-opt` v1.0).

Strict Field-Experience Guardrails:
- Defaults strictly to **Report-Only** (`mode="report"`).
- Hard Blocklist prevents touching `steamapps\\common`, personal protected dirs,
  and modded folders (`mods`, `mod`, `arabic`, `patch`).
- Optional NTFS `XPRESS16K` compression (`compact /c /exe:xpress16k`) skips already-compressed
  file extensions.
- Rollback strictly uses **`compact /u /exe`** (plain `compact /u` fails to decompress WOF/XPRESS16K!).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from .config import load_config
from .safety import assert_not_blocked, is_hard_blocked

ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".pkg"}
SKIP_MOD_DIRS = {
    "mods",
    "mod",
    "patches",
    "arabic",
    "localization",
    ".backups",
    ".git",
    "romfs",
    "exefs",
    "cache",
    "shaders",
    "shader",
    "saves",
    "save",
    "nand",
    "sdmc",
    "game_data",
}


def scan_forgotten_archives(
    roots: list[Path],
    cfg: dict[str, Any],
    min_mb: float = 10.0,
    max_depth: int = 3,
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for root in roots:
        if not root.exists():
            continue
        blocked, _ = is_hard_blocked(root, cfg)
        if blocked:
            continue
        base_depth = str(root).rstrip("\\/").count(os.sep)
        for dp, dns, fns in os.walk(root, followlinks=False):
            cur_depth = dp.rstrip("\\/").count(os.sep) - base_depth
            if cur_depth >= max_depth:
                dns[:] = []
            else:
                kept = []
                for d in dns:
                    if d.lower() in SKIP_MOD_DIRS:
                        continue
                    sub = Path(dp) / d
                    if sub.is_symlink() or (hasattr(sub, "is_junction") and sub.is_junction()):
                        continue
                    if is_hard_blocked(sub, cfg)[0]:
                        continue
                    kept.append(d)
                dns[:] = kept
            for fn in fns:
                p = Path(dp) / fn
                if p.suffix.lower() in ARCHIVE_EXTS and not p.is_symlink():
                    try:
                        sz_mb = p.stat().st_size / (1024**2)
                        if sz_mb >= min_mb:
                            found.append({"path": str(p), "size_mb": round(sz_mb, 2)})
                    except OSError:
                        pass
    found.sort(key=lambda x: x["size_mb"], reverse=True)
    return found


def run_storage_opt(
    cfg: dict[str, Any] | None = None,
    action: str = "report",
    target_dir: Path | None = None,
    min_archive_mb: float = 10.0,
    execute: bool = False,
) -> dict[str, Any]:
    resolved = cfg or load_config()
    rl = Path(resolved.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))

    if action == "report":
        roots = [target_dir] if target_dir else [rl]
        archives = scan_forgotten_archives(roots, resolved, min_mb=min_archive_mb)
        total_mb = round(sum(a["size_mb"] for a in archives), 2)
        return {
            "action": "report",
            "roots_scanned": [str(r) for r in roots],
            "forgotten_archives_count": len(archives),
            "forgotten_archives_total_mb": total_mb,
            "archives": archives[:30],
            "note": "Report-only mode. No files compressed or deleted.",
        }

    if target_dir is None:
        raise ValueError(f"--target is required for action='{action}'.")

    # Enforce Hard Blocklist before ANY compact command
    assert_not_blocked(target_dir, resolved)
    if any(part.lower() in SKIP_MOD_DIRS for part in target_dir.parts):
        raise ValueError(f"Refusing to run compact on modded/backup directory: {target_dir}")
    if not target_dir.exists():
        raise FileNotFoundError(f"Target directory not found: {target_dir}")

    if action == "compress":
        cmd = ["compact", "/c", "/s", "/i", "/exe:xpress16k", str(target_dir)]
    elif action == "decompress":
        # CRITICAL Windows rule: WOF/XPRESS16K requires `/u /exe`, NOT plain `/u`!
        cmd = ["compact", "/u", "/s", "/i", "/exe", str(target_dir)]
    else:
        raise ValueError(f"Unsupported storage-opt action: {action}")

    if not execute:
        return {
            "action": action,
            "mode": "DRY-RUN",
            "target": str(target_dir),
            "planned_command": " ".join(cmd),
        }

    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return {
        "action": action,
        "mode": "EXECUTE",
        "target": str(target_dir),
        "command": " ".join(cmd),
        "returncode": res.returncode,
        "stdout_tail": res.stdout.splitlines()[-10:],
        "stderr": res.stderr.strip(),
    }
