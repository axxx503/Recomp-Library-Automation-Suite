"""
Nintendo Switch 1 (0100...) vs. Switch 2 (0400...) Manager & Key-Revision Auto-Selector (v1.0).

Implements field experience lessons:
- Classifies Switch 1 (`0100...` -> eden / yuzu) vs Switch 2 (`0400...` -> Eglantine / Lichii)
  strictly by Title ID prefix.
- Ranks discovered `prod.keys` files by highest hex index of `key_area_key_application_*`
  and `master_key_*` — NEVER by file size alone (a smaller Switch 2 keys file can hold
  newer app13/app14 keys than a larger legacy file!).
- Audits isolated portable `user` directories for Switch 2 emulators and verifies the unified
  Firmware & Keys Pack archive (read-only).
"""

from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from typing import Any

from .config import load_config

TITLE_ID_RE = re.compile(r"(0100[0-9A-Fa-f]{12}|0400[0-9A-Fa-f]{12})")
KEY_APP_RE = re.compile(r"^\s*key_area_key_application_([0-9a-fA-F]{2})\s*=", re.MULTILINE)
MASTER_KEY_RE = re.compile(r"^\s*master_key_([0-9a-fA-F]{2})\s*=", re.MULTILINE)


def classify_title_id(text: str) -> dict[str, str]:
    """Classify a filename or Title ID string into Switch 1 (0100...) or Switch 2 (0400...)."""
    m = TITLE_ID_RE.search(text)
    if not m:
        return {"title_id": "", "generation": "unknown", "recommended_emulators": ""}
    tid = m.group(1).upper()
    if tid.startswith("0400"):
        return {
            "title_id": tid,
            "generation": "switch2",
            "recommended_emulators": "Eglantine / Lichii (keep strictly on local SSD)",
        }
    return {
        "title_id": tid,
        "generation": "switch1",
        "recommended_emulators": "eden / yuzu (ROMs on 10G NAS Z:\\)",
    }


def inspect_prod_keys_file(key_path: Path) -> dict[str, Any]:
    """Parse a prod.keys file and determine its real cryptographic revision (highest hex key index)."""
    if not key_path.exists():
        return {"path": str(key_path), "exists": False}
    txt = key_path.read_text(encoding="utf-8", errors="ignore")
    app_indices = [int(x, 16) for x in KEY_APP_RE.findall(txt)]
    master_indices = [int(x, 16) for x in MASTER_KEY_RE.findall(txt)]
    max_app = max(app_indices) if app_indices else -1
    max_master = max(master_indices) if master_indices else -1
    return {
        "path": str(key_path),
        "exists": True,
        "size_bytes": key_path.stat().st_size,
        "max_key_area_app_hex": f"0x{max_app:02x}" if max_app >= 0 else "none",
        "max_key_area_app_idx": max_app,
        "max_master_key_hex": f"0x{max_master:02x}" if max_master >= 0 else "none",
        "max_master_key_idx": max_master,
        "supports_switch2_app13_plus": max_app >= 0x13 or max_master >= 0x12,
    }


def discover_and_rank_keys(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Find all prod.keys files across standard Switch 1 / Switch 2 locations and rank by revision."""
    appdata = Path(os.environ.get("APPDATA", ""))
    home = Path.home()
    candidates = [
        home / ".switch" / "prod.keys",
        home / ".switch" / "prod_sw2.keys",
        appdata / "eden" / "keys" / "prod.keys",
        appdata / "yuzu" / "keys" / "prod.keys",
        appdata / "Ryujinx" / "system" / "prod.keys",
        Path(r"D:\Keys & Firmware\Switch\prod.keys"),
        Path(r"Z:\Nintendo Switch\keys\prod.keys"),
    ]
    emu = cfg.get("emulators", {})
    for group in ("switch1_emulators", "switch2_emulators"):
        for _, base in (emu.get(group) or {}).items():
            if base:
                bp = Path(base)
                candidates.append(bp / "user" / "keys" / "prod.keys")
                candidates.append(bp / "keys" / "prod.keys")

    # Also auto-check common local Switch 2 portable paths inside recomp_library_dir
    rl = Path(cfg.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))
    for p in (
        Path(r"C:\Eglantine nx2 build 92\user\keys\prod.keys"),
        rl / "the-duskbloods-network-test" / "lichii" / "Lichii-Duskbloods" / "user" / "keys" / "prod.keys",
        Path(r"D:\MovedFromC\eden\keys\prod.keys"),
        Path(r"D:\MovedFromC\yuzu\keys\prod.keys"),
    ):
        candidates.append(p)

    seen: set[str] = set()
    results: list[dict[str, Any]] = []
    for c in candidates:
        if not c.exists():
            continue
        norm = os.path.normcase(str(c.resolve()))
        if norm in seen:
            continue
        seen.add(norm)
        results.append(inspect_prod_keys_file(c))

    # Rank strictly by highest cryptographic key index, NOT by file size!
    results.sort(
        key=lambda r: (r["max_key_area_app_idx"], r["max_master_key_idx"], r["size_bytes"]),
        reverse=True,
    )
    return results


def audit_switch_ecosystem(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read-only audit of Switch 1 vs Switch 2 emulators, portable isolation, keys, and unified pack."""
    resolved = cfg or load_config()
    pack_path = Path(
        resolved.get("server", {}).get(
            "firmware_keys_pack",
            r"Z:\Backups\Nintendo_Switch_1_and_2_Firmware_and_Keys_Pack.zip",
        )
    )
    pack_info: dict[str, Any] = {"path": str(pack_path), "exists": pack_path.exists()}
    if pack_path.exists():
        try:
            with zipfile.ZipFile(pack_path, "r") as zf:
                names = zf.namelist()
                nca_count = sum(1 for n in names if n.lower().endswith(".nca"))
                key_files = [n for n in names if n.lower().endswith(".keys")]
                pack_info.update(
                    {
                        "size_mb": round(pack_path.stat().st_size / (1024**2), 2),
                        "total_files": len(names),
                        "nca_files": nca_count,
                        "key_files": key_files,
                    }
                )
        except Exception as exc:
            pack_info["error"] = str(exc)

    # Audit portable isolation for known Switch 1 & Switch 2 emulator roots
    rl = Path(resolved.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))
    emulator_checks = [
        ("Eglantine (Switch 2)", "switch2", Path(r"C:\Eglantine nx2 build 92")),
        ("Lichii (Switch 2)", "switch2", rl / "the-duskbloods-network-test" / "lichii" / "Lichii-Duskbloods"),
        ("Eden (Switch 1)", "switch1", Path(r"D:\MovedFromC\eden")),
        ("Yuzu (Switch 1)", "switch1", Path(r"D:\MovedFromC\yuzu")),
    ]
    emu_status: list[dict[str, Any]] = []
    for label, gen, base in emulator_checks:
        exists = base.exists()
        portable_user = (base / "user").exists() if exists else False
        local_keys = ((base / "user" / "keys").exists() or (base / "keys").exists()) if exists else False
        emu_status.append(
            {
                "name": label,
                "generation": gen,
                "path": str(base),
                "exists": exists,
                "portable_user_isolated": portable_user,
                "has_local_keys": local_keys,
            }
        )

    ranked_keys = discover_and_rank_keys(resolved)
    best_key = ranked_keys[0] if ranked_keys else None

    return {
        "firmware_keys_pack": pack_info,
        "emulators": emu_status,
        "ranked_prod_keys": ranked_keys,
        "recommended_prod_keys": best_key,
    }
