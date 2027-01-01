#!/usr/bin/env python3
"""
restore_recomp_collection.py (v1.0) — Atomic Steam Cloud Collection & Steam Input Sync.

Upgrades over v0.6:
- Removes hardcoded `sys.path.append` and `<STEAM_ACCOUNT_ID>` placeholders.
- Dynamically discovers the account's real cloud collection key (e.g. `user-collections.uc-*`).
- Uses Unsigned 32-bit AppIDs (`appid & 0xFFFFFFFF`) matching Steam Cloud & localconfig.vdf.
- Bumps `version = max + 100` and `timestamp = now + 10000` across
  `cloud-storage-namespace-1.json`, `.modified.json`, and `cloud-storage-namespaces.json`.
- Refuses edits while `steam.exe` or `steamwebhelper.exe` is running and creates timestamped backups.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recomp_suite.config import load_config
from recomp_suite.vdf_steam import sync_recomp_cloud_collection


def main() -> int:
    ap = argparse.ArgumentParser(description="Atomic Steam Cloud Recomp collection sync (v1.0)")
    ap.add_argument("--config", type=Path, default=None, help="Optional path to config.json")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True, help="Preview without modifying files (default)")
    g.add_argument("--execute", action="store_true", help="Apply with timestamped backups (Steam must be closed)")
    ap.add_argument("--steam-input", action="store_true", help="Also set UseSteamControllerConfig=2 in localconfig.vdf")
    args = ap.parse_args()

    cfg = load_config(args.config)
    res = sync_recomp_cloud_collection(cfg, execute=args.execute, enable_steam_input=args.steam_input)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
