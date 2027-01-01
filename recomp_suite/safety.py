"""Hard safety guardrails, Copy-Only backups, blocklist enforcement, and Windows link helpers."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

# Hard-coded non-negotiable safety blocklist segments (case-insensitive)
IMMUTABLE_BLOCKLIST_FRAGMENTS: tuple[str, ...] = (
    "steamapps\\common",
    "steamapps/common",
    "system volume information",
    "$recycle.bin",
    "windows\\system32",
)

# Platforms & active local Switch 2 titles that MUST remain on local SSD (never moved to NAS)
DEFAULT_PC_ONLY_KEYWORDS: tuple[str, ...] = (
    "steamlibrary",
    "steamapps",
    "epic games",
    "xboxgames",
    "ps4",
    "ps5",
    "ps5e",
    "ps5g",
    "ns2games",
    "switch 2",
    "switch2",
    "orbitals-deluxe-edition",
    "the-duskbloods-network-test",
    "bloodborn",
    "infamous",
    "gow3port",
)


class SafetyViolationError(RuntimeError):
    """Raised when an operation attempts to touch a hard-blocked or protected path."""


def is_hard_blocked(path: Path | str, cfg: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Return (True, reason) if path falls inside any hard-blocked or personal protected directory."""
    norm = os.path.normcase(os.path.abspath(str(path)))
    norm_slash = norm.replace("\\", "/")

    for frag in IMMUTABLE_BLOCKLIST_FRAGMENTS:
        f_low = frag.lower()
        if f_low in norm or f_low.replace("\\", "/") in norm_slash:
            return True, f"Immutable hard-blocklist match: {frag}"

    if cfg:
        pc = cfg.get("pc", {})
        for frag in pc.get("hard_blocklist_paths", []):
            if frag and (frag.lower() in norm or frag.lower().replace("\\", "/") in norm_slash):
                return True, f"Configured hard_blocklist_paths match: {frag}"
        for pdir in pc.get("personal_protected_dirs", []):
            if not pdir:
                continue
            p_norm = os.path.normcase(os.path.abspath(str(pdir))).rstrip("\\/")
            if norm == p_norm or norm.startswith(p_norm + os.sep):
                return True, f"Configured personal_protected_dirs match: {pdir}"

    return False, ""


def assert_not_blocked(path: Path | str, cfg: dict[str, Any] | None = None) -> None:
    blocked, reason = is_hard_blocked(path, cfg)
    if blocked:
        raise SafetyViolationError(f"BLOCKED OPERATION on '{path}': {reason}")


def is_protected_project(project_id: str, cfg: dict[str, Any] | None = None) -> bool:
    """Protect custom-patched or Arabic-localized Recomp builds (e.g. gr2port, afterglow)."""
    protected = {"gr2port", "afterglow"}
    if cfg:
        for item in cfg.get("pc", {}).get("protected_projects", []):
            if item:
                protected.add(str(item).strip().lower())
    return project_id.strip().lower() in protected


def is_pc_ssd_only_path(path: Path | str, cfg: dict[str, Any] | None = None) -> bool:
    """Return True if path belongs to a PC/PS4/PS5/Switch 2 title that must stay on local SSD."""
    low = str(path).lower()
    keywords = set(DEFAULT_PC_ONLY_KEYWORDS)
    if cfg:
        for kw in cfg.get("pc", {}).get("keep_on_pc_ssd", []):
            if kw:
                keywords.add(str(kw).lower())
    return any(kw in low for kw in keywords)


def timestamped_backup(file_path: Path | str, suffix: str = "bak") -> Path:
    """Create a non-destructive timestamped copy next to file_path before any edit."""
    src = Path(file_path)
    if not src.exists():
        raise FileNotFoundError(f"Cannot back up missing file: {src}")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = src.with_name(f"{src.name}.{suffix}_{ts}")
    idx = 1
    while dst.exists():
        dst = src.with_name(f"{src.name}.{suffix}_{ts}_{idx}")
        idx += 1
    shutil.copy2(src, dst)
    return dst


def is_network_path(path: Path | str) -> bool:
    """Detect UNC paths (\\\\host\\share) or mapped network drives (Windows GetDriveTypeW == 4)."""
    s = str(path)
    if s.startswith("\\\\") or s.startswith("//"):
        return True
    if os.name == "nt" and len(s) >= 2 and s[1] == ":":
        try:
            import ctypes

            drive_root = s[:2] + "\\"
            DRIVE_REMOTE = 4
            return ctypes.windll.kernel32.GetDriveTypeW(drive_root) == DRIVE_REMOTE
        except Exception:
            return False
    return False


def create_safe_directory_link(link_path: Path, target_path: Path, dry_run: bool = True) -> str:
    """
    Enforce the Windows Link Rule:
    - Local target -> NTFS Junction (`mklink /J`)
    - Network/SMB target -> Directory Symlink (`os.symlink(..., target_is_directory=True)`)
      to prevent `WinError 2` loader failures.
    """
    assert_not_blocked(link_path)
    assert_not_blocked(target_path)
    if not target_path.exists():
        raise FileNotFoundError(f"Link target does not exist: {target_path}")

    is_net = is_network_path(target_path)
    kind = "Directory Symlink (SMB)" if is_net else "NTFS Junction (Local)"
    if dry_run:
        return f"[DRY-RUN] Would create {kind}: {link_path} -> {target_path}"

    if link_path.exists() or link_path.is_symlink():
        raise FileExistsError(f"Link path already exists: {link_path}")

    if is_net:
        os.symlink(str(target_path), str(link_path), target_is_directory=True)
    else:
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise OSError(f"mklink /J failed: {res.stderr or res.stdout}")
    return f"[CREATED] {kind}: {link_path} -> {target_path}"


def pre_flight_disk_check(target_path: Path | str, required_gb: float = 25.0) -> tuple[bool, float]:
    """Check available free space (GB) before large extraction/build operations."""
    p = Path(target_path)
    anchor = Path(p.anchor) if p.anchor else p
    usage = shutil.disk_usage(anchor if anchor.exists() else Path.cwd())
    free_gb = usage.free / (1024**3)
    return free_gb >= required_gb, round(free_gb, 2)


def get_running_processes(names: tuple[str, ...]) -> list[str]:
    """Return subset of process image names currently running on Windows."""
    if os.name != "nt":
        return []
    running: list[str] = []
    try:
        res = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        out_low = res.stdout.lower()
        for name in names:
            if f'"{name.lower()}"' in out_low:
                running.append(name)
    except Exception:
        pass
    return running


def assert_processes_closed(names: tuple[str, ...], context: str = "config edit") -> None:
    """Prevent race conditions (e.g. steam.exe + steamwebhelper.exe overwriting VDF/cloud JSON)."""
    running = get_running_processes(names)
    if running:
        joined = ", ".join(running)
        raise SafetyViolationError(
            f"Refusing {context} while processes are running: {joined}. "
            "Close them completely first (Wait 3s after taskkill) to prevent overwrite."
        )
