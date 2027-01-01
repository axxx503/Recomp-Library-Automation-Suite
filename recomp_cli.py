#!/usr/bin/env python3
"""
recomp_cli.py — Unified Command-Line Interface for Recomp Library Automation Suite v1.0.

Subcommands:
  doctor         Read-only health check (10G Z:\\, SMB Multichannel, symlinks, NVMe locality, Switch 1/2, Flycast, C: space)
  zero-pii       Pre-release Git PII scanner (ensures 0 personal leaks before GitHub push)
  steam-sync     Atomic shortcuts.vdf + Steam Cloud collection + Steam Input sync (checks steam + steamwebhelper closed)
  switch         Switch 1 (0100...) vs Switch 2 (0400...) audit, key-revision ranker, and Firmware/Keys pack verifier
  artwork        SteamGridDB 4-slot grid artwork fetcher with local fallback
  smoke-test     Safe live launch verifier (--game, --limit, --seconds, --dry-run default)
  storage-opt    Forgotten archive reporter & optional safe XPRESS16K compressor/decompressor (compact /u /exe)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from recomp_suite import __version__
from recomp_suite.artwork import sync_artwork
from recomp_suite.config import load_config
from recomp_suite.doctor import format_doctor_summary, run_doctor
from recomp_suite.smoke_test import run_smoke_test
from recomp_suite.storage_opt import run_storage_opt
from recomp_suite.switch_manager import audit_switch_ecosystem, classify_title_id
from recomp_suite.vdf_steam import run_steam_sync
from recomp_suite.zero_pii import run_zero_pii_scan


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="recomp_cli.py",
        description=f"Recomp Library Automation Suite v{__version__} — Unified CLI",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--config", type=Path, default=None, help="Path to custom config.json")
    sub = p.add_subparsers(dest="command", required=True)

    # 1. doctor
    p_doc = sub.add_parser("doctor", help="Read-only full ecosystem health check")
    p_doc.add_argument("--json", type=Path, default=None, help="Optional output path for JSON report")

    # 2. zero-pii
    p_pii = sub.add_parser("zero-pii", help="Scan Git tracked/staged files for personal data (PII)")
    p_pii.add_argument("--extra", action="append", default=[], help="Additional literal term to ban (repeatable)")

    # 3. steam-sync
    p_st = sub.add_parser("steam-sync", help="Audit or sync Steam shortcuts.vdf & Cloud Collection")
    g_st = p_st.add_mutually_exclusive_group()
    g_st.add_argument("--dry-run", action="store_true", default=True, help="Preview without modifying files (default)")
    g_st.add_argument("--execute", action="store_true", help="Apply with timestamped backups (requires Steam closed)")
    p_st.add_argument("--steam-input", action="store_true", help="Also set UseSteamControllerConfig=2 in localconfig.vdf")

    # 4. switch
    p_sw = sub.add_parser("switch", help="Switch 1 (0100...) vs Switch 2 (0400...) audit & key-revision selector")
    p_sw.add_argument("--classify", type=str, default="", help="Classify a Title ID or filename")

    # 5. artwork
    p_art = sub.add_parser("artwork", help="Audit or fetch SteamGridDB 4-slot grid artwork")
    g_art = p_art.add_mutually_exclusive_group()
    g_art.add_argument("--dry-run", action="store_true", default=True)
    g_art.add_argument("--execute", action="store_true")
    p_art.add_argument("--game", type=str, default="", help="Filter by game name substring")
    p_art.add_argument("--limit", type=int, default=0, help="Limit number of games processed")

    # 6. smoke-test
    p_smk = sub.add_parser("smoke-test", help="Safe live launch smoke-tester (defaults to --dry-run)")
    g_smk = p_smk.add_mutually_exclusive_group()
    g_smk.add_argument("--dry-run", action="store_true", default=True)
    g_smk.add_argument("--execute", action="store_true")
    p_smk.add_argument("--game", type=str, default="", help="Filter by Recomp project ID")
    p_smk.add_argument("--limit", type=int, default=1, help="Max games to test (default: 1)")
    p_smk.add_argument("--seconds", type=float, default=5.0, help="Alive check duration in seconds (default: 5)")

    # 7. storage-opt
    p_sto = sub.add_parser("storage-opt", help="Forgotten archive report & optional safe XPRESS16K compression")
    p_sto.add_argument(
        "--action",
        choices=("report", "compress", "decompress"),
        default="report",
        help="Default is report-only. Decompress uses `compact /u /exe`.",
    )
    p_sto.add_argument("--target", type=Path, default=None, help="Target folder (hard-blocklist enforced)")
    p_sto.add_argument("--min-mb", type=float, default=10.0, help="Archive reporting threshold in MB")
    p_sto.add_argument("--execute", action="store_true", help="Actually execute compress/decompress (default dry-run)")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)

    if args.command == "doctor":
        rep = run_doctor(cfg)
        print(format_doctor_summary(rep))
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"\nJSON report written to: {args.json}")
        return 0

    if args.command == "zero-pii":
        res = run_zero_pii_scan(extra_terms=args.extra)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["clean"] else 2

    if args.command == "steam-sync":
        res = run_steam_sync(cfg, execute=args.execute, enable_steam_input=args.steam_input)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "switch":
        if args.classify:
            print(json.dumps(classify_title_id(args.classify), indent=2, ensure_ascii=False))
        else:
            print(json.dumps(audit_switch_ecosystem(cfg), indent=2, ensure_ascii=False))
        return 0

    if args.command == "artwork":
        res = sync_artwork(cfg, execute=args.execute, game_filter=args.game, limit=args.limit)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "smoke-test":
        res = run_smoke_test(
            cfg,
            execute=args.execute,
            game_filter=args.game,
            limit=args.limit,
            seconds=args.seconds,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "storage-opt":
        res = run_storage_opt(
            cfg,
            action=args.action,
            target_dir=args.target,
            min_archive_mb=args.min_mb,
            execute=args.execute,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
