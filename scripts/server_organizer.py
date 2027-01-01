#!/usr/bin/env python3
"""
server_organizer.py (v1.0) — Full Server Reorganization & Standardized Console Layout (ZERO DELETION).

Enforces:
1. STRICT ZERO DELETION on storage root (default `/media/storage`).
2. Standardized 4-folder console layout (`<Console>/{keys,texture,saves,games}/`)
   for server-bound consoles (strictly excluding PC, SteamLibrary, PS4, PS5, Switch 2,
   and unpacked atomic app dirs containing `PS3_GAME`/`USRDIR`/`sce_sys`/`PARAM.SFO`/`eboot.bin`).
3. Consolidates NVIDIA GeForce captures into `NVIDIA_GeForce/<Game>/`
   and duplicates into `NVIDIA_GeForce/Duplicate_Videos/<Game>/`.
4. Moves non-NVIDIA, non-console duplicates >= 5 MB into `Duplicates_Archive/<Category>/`
   with adjacent `.root_source.txt` provenance sidecars.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

COOLDOWN_SECONDS = 15 * 60
PARTIAL_CHUNK_SIZE = 64 * 1024
FULL_HASH_CHUNK_SIZE = 1024 * 1024

CONSOLES = [
    "PlayStation 3",
    "PlayStation 2",
    "PlayStation 1",
    "PSP",
    "PS_Vita",
    "Nintendo Switch",
    "Nintendo Wii",
    "Nintendo Wii U",
    "Nintendo 3DS",
    "Nintendo DS",
    "GBA",
    "Retro_Arcade",
]

CONSOLE_SUBFOLDERS = ("keys", "texture", "saves", "games")

EXCLUDED_TOP_DIRS = {
    "SteamLibrary",
    "steamapps",
    "PS4",
    "PS5",
    "System Volume Information",
    "$RECYCLE.BIN",
    "msdownld.tmp",
    "lost+found",
    "Recomp_Built_Games",
    "Games_Saves_Backup",
    "Unified_Saves_Sync",
    "Backups",
}

EXCLUDED_NAMES = {
    "docker",
    "overlay2",
    "containers",
    "volumes",
    "casaos",
    "@eaDir",
    "#recycle",
    ".Trash",
    ".Trash-1000",
    "__pycache__",
}

# Unpacked application/game directory markers that MUST NEVER be disassembled by dedup
ATOMIC_APP_MARKERS = {"ps3_game", "usrdir", "sce_sys", "param.sfo", "eboot.bin", "romfs", "exefs"}

NVIDIA_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".png", ".jpg", ".jpeg", ".webp", ".jxr", ".hdr"}
NVIDIA_KW = {"nvidia", "geforce", "shadowplay", "nvidia_geforce"}
SHADOWPLAY_RE = re.compile(
    r"^(.+?)[\s_]+\d{4}\.\d{2}\.\d{2}\s*-\s*\d{2}\.\d{2}\.\d{2}(?:\.\d+)?(?:\.DVR)?$",
    re.IGNORECASE,
)

EXT_MAP = {
    "Videos": {".mkv", ".mp4", ".avi", ".mov", ".srt", ".ass"},
    "Photos_and_Images": {".jpg", ".jpeg", ".png", ".webp", ".heic", ".raw", ".cr2"},
    "Games_and_ROMs": {".pkg", ".iso", ".nsp", ".xci", ".bin", ".cue", ".chd", ".rom", ".vpk", ".wbfs", ".rvz", ".3ds", ".cia", ".nds", ".gba"},
    "Documents_and_Books": {".pdf", ".epub", ".docx", ".xlsx", ".pptx", ".txt", ".md"},
}


def is_atomic_app_dir(dp: Path, dirnames: list[str], filenames: list[str]) -> bool:
    names_low = {x.lower() for x in dirnames} | {x.lower() for x in filenames}
    if names_low & ATOMIC_APP_MARKERS:
        return True
    has_exe = any(f.lower().endswith(".exe") for f in filenames)
    has_runtime = any(f.lower().endswith((".dll", ".pak", ".psarc")) for f in filenames)
    return has_exe and has_runtime


def detect_console_from_path(p: Path) -> str | None:
    s = str(p).lower()
    parts = [x.lower() for x in p.parts]
    if any(k in parts for k in ("ps4", "ps5", "ps5g", "ns2games", "switch 2", "switch2", "steamapps", "steamlibrary")):
        return None
    if any(k in s for k in ("ps3", "playstation 3", "ps3_game", "ps3_discs")):
        return "PlayStation 3"
    if any(k in s for k in ("ps2", "playstation 2", "pcsx2", "psx2")):
        return "PlayStation 2"
    if any(k in s for k in ("ps1", "playstation 1", "psx")):
        return "PlayStation 1"
    if any(k in parts for k in ("psp",)):
        return "PSP"
    if any(k in s for k in ("psvita", "ps vita", "ps_vita")):
        return "PS_Vita"
    if any(k in s for k in ("wii u", "wiiu", "cemu", "botw wii u")):
        return "Nintendo Wii U"
    if any(k in parts for k in ("wii", "nintendo wii")):
        return "Nintendo Wii"
    if any(k in parts for k in ("3ds", "nintendo 3ds")) or p.suffix.lower() in {".3ds", ".cia"}:
        return "Nintendo 3DS"
    if any(k in parts for k in ("ds", "nds", "nintendo ds")) or p.suffix.lower() == ".nds":
        return "Nintendo DS"
    if any(k in parts for k in ("gba",)) or p.suffix.lower() == ".gba":
        return "GBA"
    if any(k in parts for k in ("switch", "nintendo switch")) or p.suffix.lower() in {".nsp", ".xci"}:
        return "Nintendo Switch"
    if any(k in parts for k in ("dreamcast", "gamecube", "xbox360", "xbox", "retro_arcade", "retroarch")):
        return "Retro_Arcade"
    return None


def detect_console_role(p: Path) -> str:
    s = str(p).lower()
    name = p.name.lower()
    if name.endswith((".keys", ".rap")) or any(k in s for k in ("/keys", "\\keys", "firmware", "bios")):
        return "keys"
    if name.endswith((".dds", ".htc", ".hts")) or any(k in s for k in ("/texture", "/textures", "/load", "/mods", "/patches")):
        return "texture"
    if any(k in s for k in ("/saves", "/save", "games_saves_backup")):
        return "saves"
    return "games"


def is_nvidia(p: Path) -> bool:
    if p.suffix.lower() not in NVIDIA_EXTS:
        return False
    if any(any(kw in part.lower() for kw in NVIDIA_KW) for part in p.parts[:-1]):
        return True
    return bool(SHADOWPLAY_RE.match(p.stem) or "shadowplay" in p.stem.lower())


def nvidia_game_name(p: Path, share_name: str = "") -> str:
    m = SHADOWPLAY_RE.match(p.stem)
    if m and m.group(1).strip(" ._-"):
        return re.sub(r'[<>:"/\\|?*]', "_", m.group(1).strip(" ._-"))
    par = p.parent.name.strip()
    skip = {"nvidia", "geforce", "shadowplay", "nvidia_geforce", "duplicate_videos", "videos", "organized"}
    if share_name:
        skip.add(share_name.lower())
    if par.lower() not in skip:
        return re.sub(r'[<>:"/\\|?*]', "_", par)
    return "Uncategorized_NVIDIA"


def partial_blake2b(p: Path, sz: int) -> str | None:
    h = hashlib.blake2b(digest_size=32)
    try:
        with p.open("rb") as f:
            if sz <= PARTIAL_CHUNK_SIZE * 2:
                h.update(f.read())
            else:
                h.update(f.read(PARTIAL_CHUNK_SIZE))
                f.seek(sz - PARTIAL_CHUNK_SIZE)
                h.update(f.read(PARTIAL_CHUNK_SIZE))
        return h.hexdigest()
    except OSError:
        return None


def full_sha256(p: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with p.open("rb") as f:
            while c := f.read(FULL_HASH_CHUNK_SIZE):
                h.update(c)
        return h.hexdigest()
    except OSError:
        return None


def dup_category(p: Path) -> str:
    ext = p.suffix.lower()
    for cat, exts in EXT_MAP.items():
        if ext in exts:
            return cat
    return "Unknown_Unrecognized"


def unique_dest(dest_dir: Path, name: str, copy_style: bool = True) -> Path:
    cand = dest_dir / name
    if not cand.exists():
        return cand
    stem, suf = Path(name).stem, Path(name).suffix
    i = 1
    while True:
        alt = dest_dir / (f"{stem}_copy{i}{suf}" if copy_style else f"{stem}_{i}{suf}")
        if not alt.exists():
            return alt
        i += 1


def run_server(target: Path, execute: bool, min_size_mb: float, log_dir: Path, share_name: str = "") -> int:
    target = target.resolve()
    min_bytes = int(min_size_mb * 1024 * 1024)
    now_ts = time.time()
    mode = "EXECUTE" if execute else "DRY-RUN"

    print(f"=== Server Full Reorganizer v1.0 [{mode}] (STRICT ZERO DELETION) ===")
    print(f"Target: {target}")

    atomic_console_moves: list[tuple[Path, Path, str, str]] = []
    console_file_counts: dict[str, int] = defaultdict(int)
    nvidia_files: list[tuple[Path, int, float]] = []
    nvidia_size_groups: dict[int, list[tuple[Path, float]]] = defaultdict(list)
    regular_size_groups: dict[int, list[tuple[Path, float]]] = defaultdict(list)
    scanned_files = 0
    protected_atomic_dirs = 0

    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        dp = Path(dirpath)
        if dp != target and is_atomic_app_dir(dp, dirnames, filenames):
            protected_atomic_dirs += 1
            dirnames[:] = []
            continue

        pruned = []
        for d in dirnames:
            if d.startswith(".") or d in EXCLUDED_NAMES:
                continue
            if dp == target and d in EXCLUDED_TOP_DIRS:
                continue
            if dp == target and d in CONSOLES:
                pruned.append(d)
                continue
            sub_p = dp / d
            console = detect_console_from_path(sub_p)
            if console and dp != target and not any(c in sub_p.parts for c in CONSOLES):
                if dp.name in {"Emulators_ROMs", "ps3"}:
                    role = detect_console_role(sub_p)
                    dest = target / console / role / d
                    atomic_console_moves.append((sub_p, dest, console, role))
                    cnt = sum(len(fs) for _, _, fs in os.walk(sub_p))
                    console_file_counts[f"{console}/{role}"] += cnt
                    scanned_files += cnt
                    continue
            pruned.append(d)
        dirnames[:] = pruned

        for fn in filenames:
            if fn.startswith(".") or fn.endswith(".root_source.txt") or fn.lower().endswith((".tmp", ".part", ".crdownload", ".!qb")):
                continue
            fp = dp / fn
            if fp.is_symlink():
                continue
            scanned_files += 1
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size == 0 or (now_ts - st.st_mtime) < COOLDOWN_SECONDS:
                continue

            if is_nvidia(fp):
                nvidia_files.append((fp, st.st_size, st.st_mtime))
                nvidia_size_groups[st.st_size].append((fp, st.st_mtime))
            else:
                console = detect_console_from_path(fp)
                if console:
                    role = detect_console_role(fp)
                    dest = target / console / role / fn
                    if fp.parent != dest.parent:
                        atomic_console_moves.append((fp, dest, console, role))
                    console_file_counts[f"{console}/{role}"] += 1
                elif st.st_size >= min_bytes:
                    regular_size_groups[st.st_size].append((fp, st.st_mtime))

    nv_dups: set[Path] = set()
    nv_dup_bytes = 0
    for sz, grp in nvidia_size_groups.items():
        if len(grp) < 2:
            continue
        pb = defaultdict(list)
        for p, mt in grp:
            h = partial_blake2b(p, sz)
            if h:
                pb[h].append((p, mt))
        for p_grp in pb.values():
            if len(p_grp) < 2:
                continue
            fb = defaultdict(list)
            for p, mt in p_grp:
                fh = full_sha256(p)
                if fh:
                    fb[fh].append((p, mt))
            for f_grp in fb.values():
                if len(f_grp) < 2:
                    continue
                f_grp.sort(key=lambda x: (0 if "/NVIDIA_GeForce/" in str(x[0]) else 1, x[1], len(str(x[0]))))
                for d, _ in f_grp[1:]:
                    nv_dups.add(d)
                    nv_dup_bytes += sz

    dup_archive_moves: list[dict] = []
    dup_bytes = 0
    for sz, grp in regular_size_groups.items():
        if len(grp) < 2:
            continue
        pb = defaultdict(list)
        for p, mt in grp:
            h = partial_blake2b(p, sz)
            if h:
                pb[h].append((p, mt))
        for p_grp in pb.values():
            if len(p_grp) < 2:
                continue
            fb = defaultdict(list)
            for p, mt in p_grp:
                fh = full_sha256(p)
                if fh:
                    fb[fh].append((p, mt))
            for fh, f_grp in fb.items():
                if len(f_grp) < 2:
                    continue
                f_grp.sort(key=lambda x: (x[1], len(str(x[0])), str(x[0])))
                master = str(f_grp[0][0])
                for d, _ in f_grp[1:]:
                    if "Duplicates_Archive" in d.parts:
                        continue
                    cat = dup_category(d)
                    dup_archive_moves.append(
                        {
                            "source": str(d),
                            "master": master,
                            "sha256": fh,
                            "size_bytes": sz,
                            "category": cat,
                            "dest_dir": str(target / "Duplicates_Archive" / cat),
                        }
                    )
                    dup_bytes += sz

    nv_primary = len(nvidia_files) - len(nv_dups)
    print(f"\n================ SERVER AUDIT SUMMARY [{mode}] ================")
    print(f"Total files scanned:               {scanned_files}")
    print(f"Protected atomic app dirs skipped: {protected_atomic_dirs}")
    print(f"Files deleted (ZERO DELETION):     0")
    print(f"Console items -> 4-folder layout:  {len(atomic_console_moves)} moves")
    print(f"NVIDIA GeForce primary captures:   {nv_primary}")
    print(f"NVIDIA GeForce duplicate captures: {len(nv_dups)} ({nv_dup_bytes / (1024**3):.2f} GB)")
    print(f"Non-NVIDIA duplicates (>={min_size_mb:g}MB):   {len(dup_archive_moves)} ({dup_bytes / (1024**3):.2f} GB)")

    if not execute:
        print("\n[DRY-RUN] No files moved. Re-run with --execute to apply.")
        return 0

    confirm = input("Type CONFIRM to execute server reorganization (ZERO DELETION): ").strip()
    if confirm != "CONFIRM":
        print("Aborted.")
        return 1

    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "server_reorg_execute.log"
    moved = 0

    for c in CONSOLES:
        for sub in CONSOLE_SUBFOLDERS:
            (target / c / sub).mkdir(parents=True, exist_ok=True)

    with log_path.open("a", encoding="utf-8") as lf:
        lf.write(f"\n=== RUN {datetime.now(timezone.utc).isoformat()} ===\n")
        for src, dst, _, _ in atomic_console_moves:
            if not src.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            final_dst = unique_dest(dst.parent, dst.name, copy_style=False) if dst.exists() else dst
            shutil.move(str(src), str(final_dst))
            moved += 1
            lf.write(f"[CONSOLE] {src} -> {final_dst}\n")

        for fp, _, _ in nvidia_files:
            if not fp.exists():
                continue
            g = nvidia_game_name(fp, share_name=share_name)
            ddir = (target / "NVIDIA_GeForce" / "Duplicate_Videos" / g) if fp in nv_dups else (target / "NVIDIA_GeForce" / g)
            if fp.parent == ddir:
                continue
            ddir.mkdir(parents=True, exist_ok=True)
            fdst = unique_dest(ddir, fp.name, copy_style=True)
            shutil.move(str(fp), str(fdst))
            moved += 1
            lf.write(f"[NVIDIA] {fp} -> {fdst}\n")

        for item in dup_archive_moves:
            src = Path(item["source"])
            if not src.exists():
                continue
            ddir = Path(item["dest_dir"])
            ddir.mkdir(parents=True, exist_ok=True)
            fdst = unique_dest(ddir, src.name, copy_style=True)
            shutil.move(str(src), str(fdst))
            fdst.with_name(fdst.name + ".root_source.txt").write_text(
                f"Master/Root Source Path: {item['master']}\n"
                f"Original Duplicate Path: {item['source']}\n"
                f"SHA-256: {item['sha256']}\n"
                f"Size (bytes): {item['size_bytes']}\n",
                encoding="utf-8",
            )
            moved += 1
            lf.write(f"[DUP_ARCHIVE] {src} -> {fdst} (master={item['master']})\n")

    print(f"[DONE] Moved {moved} items (0 deletions). Log: {log_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Zero-Deletion Server Reorganizer (v1.0)")
    ap.add_argument("--target", type=Path, default=Path("/media/storage"))
    ap.add_argument("--share-name", type=str, default="", help="Optional share folder name to ignore in NVIDIA naming")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True)
    g.add_argument("--execute", action="store_true")
    ap.add_argument("--min-size-mb", type=float, default=5.0)
    ap.add_argument("--log-dir", type=Path, default=Path(__file__).resolve().parent.parent / "logs")
    a = ap.parse_args()
    sys.exit(run_server(a.target, a.execute, a.min_size_mb, a.log_dir, share_name=a.share_name))
