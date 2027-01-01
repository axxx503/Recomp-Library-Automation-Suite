"""
Atomic Steam Binary VDF & Cloud Collection Engine (v1.0).

Implements hard-won field lessons:
- Refuses edits while EITHER `steam.exe` OR `steamwebhelper.exe` is running.
- Creates timestamped backups before every edit (NEVER blindly restores stale backups).
- Handles Signed int32 (`shortcuts.vdf`) vs Unsigned 32-bit (`appid & 0xFFFFFFFF`) for
  `cloud-storage-namespace-1.json` and `localconfig.vdf`.
- Dynamically discovers the account's real cloud collection key (e.g. `user-collections.uc-*`)
  by matching the collection name instead of hardcoding a private key.
- Bumps `version = max + 100` and `timestamp = now + 10000` across
  `cloud-storage-namespace-1.json`, `.modified.json`, and `cloud-storage-namespaces.json`.
- Normalizes `StartDir` to Steam's native unquoted trailing-backslash style.
- Supports enforcing `UseSteamControllerConfig = "2"` (Steam Input).
"""

from __future__ import annotations

import json
import re
import struct
import time
from pathlib import Path
from typing import Any

from .config import get_steam_config_dir, load_config
from .safety import assert_processes_closed, timestamped_backup

STEAM_PROCESSES = ("steam.exe", "steamwebhelper.exe")


def parse_vdf(data: bytes, idx: int = 0) -> tuple[dict[str, Any], int]:
    obj: dict[str, Any] = {}
    while idx < len(data):
        t = data[idx]
        idx += 1
        if t == 0x08:  # end of map
            return obj, idx
        end = data.index(0, idx)
        key = data[idx:end].decode("utf-8", errors="replace")
        idx = end + 1
        if t == 0x00:
            val, idx = parse_vdf(data, idx)
            obj[key] = (0x00, val)
        elif t == 0x01:
            end_v = data.index(0, idx)
            val = data[idx:end_v].decode("utf-8", errors="replace")
            idx = end_v + 1
            obj[key] = (0x01, val)
        elif t == 0x02:
            (val,) = struct.unpack_from("<i", data, idx)
            idx += 4
            obj[key] = (0x02, val)
        else:
            raise ValueError(f"Unsupported VDF type 0x{t:02x} for key {key}")
    return obj, idx


def serialize_vdf(obj: dict[str, Any]) -> bytes:
    out = bytearray()
    for k, (t, val) in obj.items():
        out.append(t)
        out.extend(k.encode("utf-8") + b"\x00")
        if t == 0x00:
            out.extend(serialize_vdf(val))
        elif t == 0x01:
            out.extend(val.encode("utf-8") + b"\x00")
        elif t == 0x02:
            out.extend(struct.pack("<i", val))
    out.append(0x08)
    return bytes(out)


def to_unsigned_appid(signed_appid: int) -> int:
    """Convert Steam shortcuts.vdf signed int32 appid to unsigned 32-bit appid."""
    return signed_appid & 0xFFFFFFFF


def to_rungameid(signed_appid: int) -> int:
    """Compute Steam 64-bit rungameid for `steam://rungameid/<id>`."""
    return (to_unsigned_appid(signed_appid) << 32) | 0x02000000


def normalize_start_dir(start_dir: str) -> str:
    """Steam expects unquoted StartDir with a trailing backslash."""
    clean = start_dir.strip().strip('"').strip()
    if not clean:
        return clean
    if not clean.endswith("\\"):
        clean += "\\"
    return clean


def discover_collection_key(
    cs_data: list[Any],
    collection_name: str,
    override_key: str = "",
) -> tuple[str, str]:
    """
    Dynamically discover the existing Steam Cloud collection key matching `collection_name`
    (e.g. `user-collections.uc-...`). Never hardcodes private account keys in source code.
    Returns (full_key, short_id).
    """
    if override_key:
        full_k = override_key if override_key.startswith("user-collections.") else f"user-collections.{override_key}"
        return full_k, full_k.removeprefix("user-collections.")

    want = collection_name.strip().lower()
    for item in cs_data:
        if not (isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)):
            continue
        k, meta = item
        if not k.startswith("user-collections.") or not isinstance(meta, dict):
            continue
        raw_val = meta.get("value")
        if not isinstance(raw_val, str):
            continue
        try:
            parsed = json.loads(raw_val)
            name = str(parsed.get("name", "")).strip().lower()
            if name == want or (want == "recomp" and name in {"recomp", "recomp library"}):
                short_id = str(parsed.get("id") or k.removeprefix("user-collections."))
                return k, short_id
        except Exception:
            continue

    slug = re.sub(r"[^a-z0-9]+", "-", want).strip("-") or "recomp-library"
    return f"user-collections.{slug}", slug


def collect_recomp_appids(shortcuts_map: dict[str, Any], tag_filter: str = "recomp") -> list[int]:
    """Return sorted unique unsigned 32-bit AppIDs for shortcuts matching tag_filter."""
    appids: set[int] = set()
    want = tag_filter.lower()
    for _, (_, entry) in shortcuts_map.items():
        if "appid" not in entry:
            continue
        tags = entry.get("tags", (0x00, {}))[1]
        if not isinstance(tags, dict):
            continue
        for _, (_, tv) in tags.items():
            if want in str(tv).lower():
                appids.add(to_unsigned_appid(int(entry["appid"][1])))
                break
    return sorted(appids)


def audit_and_fix_shortcuts(
    cfg: dict[str, Any],
    execute: bool = False,
    normalize_startdir: bool = True,
    path_replacements: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Inspect and optionally update shortcuts.vdf safely with round-trip verification & backup."""
    steam_cfg = get_steam_config_dir(cfg)
    if not steam_cfg:
        raise RuntimeError("Could not resolve active Steam userdata/<AccountID>/config directory.")
    sc_path = steam_cfg / "shortcuts.vdf"
    if not sc_path.exists():
        raise FileNotFoundError(f"shortcuts.vdf not found: {sc_path}")

    raw = sc_path.read_bytes()
    parsed, _ = parse_vdf(raw)
    re_serialized = serialize_vdf(parsed)
    roundtrip_ok = re_serialized == raw
    if not roundtrip_ok:
        raise RuntimeError(f"Binary VDF round-trip mismatch ({len(re_serialized)} != {len(raw)}). Aborting.")

    shortcuts_map = parsed.get("shortcuts", (0x00, {}))[1]
    replacements = path_replacements or []

    # Auto-add LAN IP -> mapped drive / 10G replacement if configured
    srv = cfg.get("server", {})
    lan_ip = srv.get("lan_management_ip", "")
    share_name = srv.get("smb_share_name", "")
    mapped_drive = srv.get("mapped_drive", "Z:\\").rstrip("\\")
    if lan_ip and share_name and "<" not in lan_ip and "<" not in share_name:
        replacements.append((f"\\\\{lan_ip}\\{share_name}\\", f"{mapped_drive}\\"))
        replacements.append((f"\\\\{lan_ip}\\{share_name}", mapped_drive))

    updated_fields: list[str] = []
    broken_exes: list[str] = []
    valid_exes = 0

    for idx_k, (_, entry) in shortcuts_map.items():
        if "Exe" in entry and entry["Exe"][0] == 0x01:
            exe_raw = entry["Exe"][1]
            new_exe = exe_raw
            for old_s, new_s in replacements:
                if old_s in new_exe:
                    new_exe = new_exe.replace(old_s, new_s)
            if new_exe != exe_raw and Path(new_exe.strip('"')).exists():
                entry["Exe"] = (0x01, new_exe)
                updated_fields.append(f"{idx_k}.Exe: {exe_raw} -> {new_exe}")
                exe_raw = new_exe

            if Path(exe_raw.strip('"')).exists():
                valid_exes += 1
            else:
                broken_exes.append(exe_raw)

        if "StartDir" in entry and entry["StartDir"][0] == 0x01:
            sd_raw = entry["StartDir"][1]
            new_sd = sd_raw
            for old_s, new_s in replacements:
                if old_s in new_sd:
                    new_sd = new_sd.replace(old_s, new_s)
            if normalize_startdir and new_sd:
                norm_sd = normalize_start_dir(new_sd)
                if norm_sd != new_sd:
                    new_sd = norm_sd
            if new_sd != sd_raw:
                entry["StartDir"] = (0x01, new_sd)
                updated_fields.append(f"{idx_k}.StartDir: {sd_raw} -> {new_sd}")

    recomp_appids = collect_recomp_appids(shortcuts_map)
    backup_path: str | None = None

    if execute and updated_fields:
        assert_processes_closed(STEAM_PROCESSES, "shortcuts.vdf write")
        backup_path = str(timestamped_backup(sc_path, suffix="bak_v1"))
        sc_path.write_bytes(serialize_vdf(parsed))

    return {
        "shortcuts_path": str(sc_path),
        "total_entries": len(shortcuts_map),
        "valid_exes": valid_exes,
        "broken_exes": broken_exes,
        "recomp_tagged_appids": len(recomp_appids),
        "roundtrip_ok": roundtrip_ok,
        "planned_or_applied_updates": len(updated_fields),
        "updates_sample": updated_fields[:15],
        "backup_path": backup_path,
        "executed": bool(execute and updated_fields),
    }


def sync_recomp_cloud_collection(
    cfg: dict[str, Any],
    execute: bool = False,
    enable_steam_input: bool = False,
) -> dict[str, Any]:
    """
    Synchronize Steam Cloud collection for Recomp shortcuts using:
    - Dynamic collection-key discovery (`user-collections.uc-*`)
    - Unsigned 32-bit AppIDs (`appid & 0xFFFFFFFF`)
    - `version = max + 100` and `timestamp = now + 10000` in:
      * `cloud-storage-namespace-1.json`
      * `cloud-storage-namespace-1.modified.json` (in `[key, obj]` pair format)
      * `cloud-storage-namespaces.json`
    """
    steam_cfg = get_steam_config_dir(cfg)
    if not steam_cfg:
        raise RuntimeError("Could not resolve active Steam userdata/<AccountID>/config directory.")

    sc_path = steam_cfg / "shortcuts.vdf"
    parsed, _ = parse_vdf(sc_path.read_bytes())
    appids = collect_recomp_appids(parsed.get("shortcuts", (0x00, {}))[1])

    cs_dir = steam_cfg / "cloudstorage"
    cs_path = cs_dir / "cloud-storage-namespace-1.json"
    mod_path = cs_dir / "cloud-storage-namespace-1.modified.json"
    ns_path = cs_dir / "cloud-storage-namespaces.json"

    if not cs_path.exists():
        raise FileNotFoundError(f"Steam cloud storage file not found: {cs_path}")

    cs_data = json.loads(cs_path.read_text(encoding="utf-8"))
    col_name = cfg.get("steam", {}).get("collection_name", "RECOMP")
    override_k = cfg.get("steam", {}).get("collection_key_override", "")
    full_key, short_id = discover_collection_key(cs_data, col_name, override_key=override_k)

    max_ver = 1
    for item in cs_data:
        if isinstance(item, list) and len(item) == 2 and isinstance(item[1], dict) and "version" in item[1]:
            try:
                max_ver = max(max_ver, int(item[1]["version"]))
            except Exception:
                pass

    new_version = str(max_ver + 100)
    new_ts = int(time.time()) + 10000

    col_value = json.dumps(
        {
            "id": short_id,
            "name": col_name,
            "added": appids,
            "removed": [],
        },
        separators=(",", ":"),
    )
    new_meta = {
        "key": full_key,
        "timestamp": new_ts,
        "value": col_value,
        "version": new_version,
        "conflictResolutionMethod": "custom",
        "strMethodId": "union-collections",
    }
    new_pair = [full_key, new_meta]

    backups: list[str] = []
    steam_input_updated = 0

    if execute:
        assert_processes_closed(STEAM_PROCESSES, "Steam cloud collection sync")
        backups.append(str(timestamped_backup(cs_path, suffix="bak_v1")))
        updated_cs = [it for it in cs_data if not (isinstance(it, list) and it and it[0] == full_key)]
        updated_cs.append(new_pair)
        cs_path.write_text(json.dumps(updated_cs, separators=(",", ":")), encoding="utf-8")

        # Update .modified.json in [key, meta] pair format
        mod_data: list[Any] = []
        if mod_path.exists():
            backups.append(str(timestamped_backup(mod_path, suffix="bak_v1")))
            try:
                raw_mod = json.loads(mod_path.read_text(encoding="utf-8"))
                if isinstance(raw_mod, list):
                    mod_data = raw_mod
            except Exception:
                mod_data = []
        mod_data = [
            it
            for it in mod_data
            if not (it == full_key or (isinstance(it, list) and it and it[0] == full_key))
        ]
        mod_data.append(new_pair)
        mod_path.write_text(json.dumps(mod_data, separators=(",", ":")), encoding="utf-8")

        # Bump namespace-1 version in cloud-storage-namespaces.json if present
        if ns_path.exists():
            backups.append(str(timestamped_backup(ns_path, suffix="bak_v1")))
            try:
                ns_data = json.loads(ns_path.read_text(encoding="utf-8"))
                if isinstance(ns_data, list):
                    for entry in ns_data:
                        if isinstance(entry, list) and len(entry) == 2 and entry[0] == 1:
                            entry[1] = new_version
                ns_path.write_text(json.dumps(ns_data, separators=(",", ":")), encoding="utf-8")
            except Exception:
                pass

        # Optionally enforce UseSteamControllerConfig = "2" in localconfig.vdf
        if enable_steam_input:
            lc_path = steam_cfg / "localconfig.vdf"
            if lc_path.exists():
                backups.append(str(timestamped_backup(lc_path, suffix="bak_v1")))
                txt = lc_path.read_text(encoding="utf-8", errors="ignore")
                for aid in appids:
                    pat = rf'("{aid}"\s*\{{[^}}]*?"UseSteamControllerConfig"\s+)"[^"]*"'
                    new_txt, n = re.subn(pat, r'\1"2"', txt, count=1, flags=re.DOTALL)
                    if n:
                        txt = new_txt
                        steam_input_updated += 1
                lc_path.write_text(txt, encoding="utf-8")

    return {
        "steam_config_dir": str(steam_cfg),
        "collection_name": col_name,
        "discovered_key": full_key,
        "unsigned_appids_count": len(appids),
        "next_version": new_version,
        "next_timestamp": new_ts,
        "steam_input_updated": steam_input_updated,
        "backups": backups,
        "executed": execute,
    }


def run_steam_sync(cfg: dict[str, Any] | None = None, execute: bool = False, enable_steam_input: bool = False) -> dict[str, Any]:
    resolved = cfg or load_config()
    vdf_res = audit_and_fix_shortcuts(resolved, execute=execute)
    col_res = sync_recomp_cloud_collection(resolved, execute=execute, enable_steam_input=enable_steam_input)
    return {"shortcuts": vdf_res, "cloud_collection": col_res}
