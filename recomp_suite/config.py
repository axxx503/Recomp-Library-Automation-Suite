"""Configuration loader with safe auto-detection and placeholder validation."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.json"
EXAMPLE_CONFIG_PATH = REPO_ROOT / "config.example.json"
PLACEHOLDER_RE = re.compile(r"<[A-Z0-9_]+>")


def is_placeholder(value: str | None) -> bool:
    if not value:
        return True
    return bool(PLACEHOLDER_RE.search(str(value)))


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def detect_active_steam_account_id(steam_dir: Path) -> str | None:
    """Resolve the active 32-bit Steam AccountID from loginusers.vdf (MostRecent=1)."""
    login_vdf = steam_dir / "config" / "loginusers.vdf"
    if login_vdf.exists():
        txt = login_vdf.read_text(encoding="utf-8", errors="ignore")
        blocks = re.finditer(r'"(7656119\d{10})"\s*\{([^}]*)\}', txt, re.DOTALL)
        fallback_id: int | None = None
        for m in blocks:
            steamid64 = int(m.group(1))
            body = m.group(2)
            acct32 = steamid64 - 76561197960265728
            if re.search(r'"MostRecent"\s+"1"', body, re.IGNORECASE):
                return str(acct32)
            if fallback_id is None:
                fallback_id = acct32
        if fallback_id is not None:
            return str(fallback_id)

    # Fallback: pick the userdata folder with most recently modified shortcuts.vdf
    ud = steam_dir / "userdata"
    if ud.exists():
        candidates = []
        for child in ud.iterdir():
            if child.is_dir() and child.name.isdigit() and child.name != "0":
                sc = child / "config" / "shortcuts.vdf"
                mtime = sc.stat().st_mtime if sc.exists() else child.stat().st_mtime
                candidates.append((mtime, child.name))
        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][1]
    return None


def _auto_detect_defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    appdata = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    docs = Path.home() / "Documents"

    pc = cfg.setdefault("pc", {})
    if not pc.get("recomp_launcher_appdata"):
        pc["recomp_launcher_appdata"] = str(appdata / "com.recomplauncher.app")
    if not pc.get("local_nvidia_captures"):
        pc["local_nvidia_captures"] = str(Path.home() / "Videos" / "NVIDIA")

    steam = cfg.setdefault("steam", {})
    steam_dir = Path(steam.get("steam_install_dir", r"C:\Program Files (x86)\Steam"))
    acct = steam.get("active_account_id", "auto")
    if not acct or acct == "auto" or is_placeholder(acct):
        detected = detect_active_steam_account_id(steam_dir)
        if detected:
            steam["active_account_id"] = detected

    emu = cfg.setdefault("emulators", {})
    if not emu.get("dolphin_ini"):
        for cand in (
            appdata / "Dolphin Emulator" / "Config" / "Dolphin.ini",
            docs / "Dolphin Emulator" / "Config" / "Dolphin.ini",
        ):
            if cand.exists():
                emu["dolphin_ini"] = str(cand)
                break
    if not emu.get("pcsx2_ini"):
        for cand in (
            docs / "PCSX2" / "inis" / "PCSX2.ini",
            appdata / "PCSX2" / "inis" / "PCSX2.ini",
        ):
            if cand.exists():
                emu["pcsx2_ini"] = str(cand)
                break
    if not emu.get("duckstation_ini"):
        for cand in (
            docs / "DuckStation" / "settings.ini",
            appdata / "DuckStation" / "settings.ini",
        ):
            if cand.exists():
                emu["duckstation_ini"] = str(cand)
                break
    if not emu.get("cemu_xml"):
        for cand in (
            appdata / "Cemu" / "settings.xml",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Cemu" / "settings.xml",
        ):
            if cand.exists():
                emu["cemu_xml"] = str(cand)
                break
    if not emu.get("retroarch_cfg"):
        for cand in (
            appdata / "RetroArch" / "retroarch.cfg",
            Path(r"C:\RetroArch-Win64\retroarch.cfg"),
        ):
            if cand.exists():
                emu["retroarch_cfg"] = str(cand)
                break

    return cfg


def load_config(config_path: Path | str | None = None) -> dict[str, Any]:
    """Load config.example.json merged with local config.json (if present) + auto-detected defaults."""
    base: dict[str, Any] = {}
    if EXAMPLE_CONFIG_PATH.exists():
        base = json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))

    target = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if target.exists():
        user_cfg = json.loads(target.read_text(encoding="utf-8"))
        base = _deep_merge(base, user_cfg)

    return _auto_detect_defaults(base)


def get_steam_config_dir(cfg: dict[str, Any]) -> Path | None:
    steam = cfg.get("steam", {})
    steam_dir = Path(steam.get("steam_install_dir", r"C:\Program Files (x86)\Steam"))
    acct = steam.get("active_account_id", "")
    if not acct or acct == "auto" or is_placeholder(acct):
        acct = detect_active_steam_account_id(steam_dir) or ""
    if not acct:
        return None
    return steam_dir / "userdata" / str(acct) / "config"


def get_server_root(cfg: dict[str, Any]) -> Path | None:
    """Resolve mapped drive (e.g. Z:\\) first, then direct 10G UNC if configured without placeholders."""
    srv = cfg.get("server", {})
    mapped = srv.get("mapped_drive", "Z:\\")
    if mapped and not is_placeholder(mapped):
        p = Path(mapped)
        if p.exists():
            return p
    unc = srv.get("smb_share_unc", "")
    if unc and not is_placeholder(unc):
        p = Path(unc)
        if p.exists():
            return p
    return None
