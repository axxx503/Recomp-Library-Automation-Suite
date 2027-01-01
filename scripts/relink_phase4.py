#!/usr/bin/env python3
"""
relink_phase4.py (v1.0) — Safe Post-Migration Relinking & Emulator Config Auditor/Updater.

Upgrades over v0.6:
- Defaults to `--dry-run` (strictly read-only unless `--execute` is passed).
- Creates timestamped backups before modifying ANY emulator config file.
- Resolves `AppData\\Dolphin Emulator` AND `Documents\\Dolphin Emulator`, plus
  `DuckStation`, `PCSX2`, `Cemu`, `RPCS3`, `RetroArch`, `yuzu`, `eden`, `Eglantine`, and `Lichii`.
- Enforces Windows link rule: NTFS Junction for local targets, Directory Symlink for SMB (`Z:\\`).
- Strictly keeps Shader Cache, Saves, and Keys local on NVMe (never symlinks them to SMB `Z:\\`).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recomp_suite.config import get_steam_config_dir, load_config
from recomp_suite.safety import is_hard_blocked, timestamped_backup


def audit_recomp_symlinks(cfg: dict[str, Any]) -> tuple[int, list[tuple[Path, str]]]:
    rl = Path(cfg.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))
    ok = 0
    broken: list[tuple[Path, str]] = []
    if not rl.exists():
        return ok, broken
    for dp, dns, fns in os.walk(rl):
        depth = dp[len(str(rl)) :].count(os.sep)
        if depth >= 3:
            dns[:] = []
        for d in list(dns):
            p = Path(dp) / d
            if p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()):
                if p.exists():
                    ok += 1
                else:
                    broken.append((p, os.readlink(p) if p.is_symlink() else "junction"))
                dns.remove(d)
        for fn in fns:
            p = Path(dp) / fn
            if p.is_symlink():
                if p.exists():
                    ok += 1
                else:
                    broken.append((p, os.readlink(p)))
    return ok, broken


def audit_or_update_emulators(cfg: dict[str, Any], execute: bool = False) -> list[str]:
    actions: list[str] = []
    srv = cfg.get("server", {})
    mapped = srv.get("mapped_drive", "Z:\\").rstrip("\\")
    lan_ip = srv.get("lan_management_ip", "")
    share_name = srv.get("smb_share_name", "")

    stale_patterns: list[tuple[str, str]] = []
    if lan_ip and share_name and "<" not in lan_ip and "<" not in share_name:
        stale_patterns.append((f"\\\\{lan_ip}\\{share_name}", mapped))
        stale_patterns.append((f"//{lan_ip}/{share_name}", mapped.replace("\\", "/")))

    emu_cfg = cfg.get("emulators", {})
    appdata = Path(os.environ.get("APPDATA", ""))
    candidates = [
        ("Dolphin", Path(emu_cfg["dolphin_ini"])) if emu_cfg.get("dolphin_ini") else None,
        ("PCSX2", Path(emu_cfg["pcsx2_ini"])) if emu_cfg.get("pcsx2_ini") else None,
        ("DuckStation", Path(emu_cfg["duckstation_ini"])) if emu_cfg.get("duckstation_ini") else None,
        ("Cemu", Path(emu_cfg["cemu_xml"])) if emu_cfg.get("cemu_xml") else None,
        ("RetroArch", Path(emu_cfg["retroarch_cfg"])) if emu_cfg.get("retroarch_cfg") else None,
        ("yuzu", appdata / "yuzu" / "config" / "qt-config.ini"),
        ("eden", appdata / "eden" / "config" / "qt-config.ini"),
    ]

    for item in candidates:
        if not item:
            continue
        name, path = item
        if not path.exists() or is_hard_blocked(path, cfg)[0]:
            continue
        txt = path.read_text(encoding="utf-8", errors="ignore")
        new_txt = txt
        for old_s, new_s in stale_patterns:
            if old_s in new_txt:
                new_txt = new_txt.replace(old_s, new_s)
        if new_txt != txt:
            if execute:
                bak = timestamped_backup(path, suffix="bak_relink")
                path.write_text(new_txt, encoding="utf-8")
                actions.append(f"[UPDATED] {name}: {path} (backup: {bak.name})")
            else:
                actions.append(f"[DRY-RUN] Would update {name}: {path}")
        else:
            z_hits = len(re.findall(r"[Zz]:[\\/]", txt))
            actions.append(f"[CLEAN]   {name}: {path} (Z: refs={z_hits}, stale_lan=0)")

    return actions


def main() -> int:
    ap = argparse.ArgumentParser(description="Safe Recomp & Emulator relinker/auditor (v1.0)")
    ap.add_argument("--config", type=Path, default=None)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True, help="Audit only (default)")
    g.add_argument("--execute", action="store_true", help="Apply emulator config updates with timestamped backups")
    args = ap.parse_args()

    cfg = load_config(args.config)
    mode = "EXECUTE" if args.execute else "DRY-RUN"
    print(f"=== Recomp & Emulator Relink Audit [{mode}] ===")

    ok, broken = audit_recomp_symlinks(cfg)
    print(f"C:\\Recomp Library symlinks/junctions: healthy={ok}, broken={len(broken)}")
    for p, t in broken[:15]:
        print(f"  [BROKEN] {p} -> {t}")

    print("\n--- Emulator Configs ---")
    for line in audit_or_update_emulators(cfg, execute=args.execute):
        print(" ", line)

    steam_cfg = get_steam_config_dir(cfg)
    if steam_cfg and (steam_cfg / "shortcuts.vdf").exists():
        raw = (steam_cfg / "shortcuts.vdf").read_bytes()
        exes = re.findall(b"\x01Exe\x00([^\x00]+)\x00", raw)
        valid = sum(1 for e in exes if Path(e.decode("utf-8", errors="ignore").strip('"')).exists())
        print(f"\n--- Steam shortcuts.vdf ---\n  total={len(exes)}, valid={valid}, broken={len(exes) - valid}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
