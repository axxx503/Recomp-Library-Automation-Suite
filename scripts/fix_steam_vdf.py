#!/usr/bin/env python3
"""
fix_steam_vdf.py (v1.0) — Safe Steam binary shortcuts.vdf auditor & updater.

Upgrades over v0.6:
- Loads active Steam account & paths dynamically from `config.json` / `loginusers.vdf` (zero placeholders).
- Removed dangerous unconditional overwrite from `shortcuts.vdf.bak_phase4`.
- Refuses to write while EITHER `steam.exe` OR `steamwebhelper.exe` is running.
- Creates a timestamped backup before any write, verifies byte-exact VDF round-trip,
  and normalizes `StartDir` to Steam's native unquoted trailing-backslash style.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recomp_suite.config import load_config
from recomp_suite.vdf_steam import audit_and_fix_shortcuts, parse_vdf, serialize_vdf  # noqa: F401


def main() -> int:
    ap = argparse.ArgumentParser(description="Safe binary Steam shortcuts.vdf auditor & updater (v1.0)")
    ap.add_argument("--config", type=Path, default=None, help="Optional path to config.json")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True, help="Audit only (default)")
    g.add_argument("--execute", action="store_true", help="Apply updates with timestamped backup (Steam must be closed)")
    ap.add_argument("--no-normalize-startdir", action="store_true", help="Skip StartDir unquoting normalization")
    args = ap.parse_args()

    cfg = load_config(args.config)
    result = audit_and_fix_shortcuts(
        cfg,
        execute=args.execute,
        normalize_startdir=not args.no_normalize_startdir,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
