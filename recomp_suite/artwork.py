"""
SteamGridDB Artwork Fetcher & Steam Grid Provisioning (v1.0, stdlib-only).

Populates Steam's 4 grid slots inside `userdata/<AccountID>/config/grid/`:
- `<appid>p.png`      (vertical capsule 600x900)
- `<appid>_hero.png`  (hero banner)
- `<appid>.png`       (wide horizontal grid)
- `<appid>_icon.png`  (icon / logo)

Uses `STEAMGRIDDB_API_KEY` from environment (never hardcoded) with graceful dry-run
and local cover fallback when API key is absent.
"""

from __future__ import annotations

import json
import os
import shutil
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import get_steam_config_dir, load_config
from .vdf_steam import parse_vdf, to_unsigned_appid

SGDB_API = "https://www.steamgriddb.com/api/v2"


def _sgdb_get(endpoint: str, api_key: str) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{SGDB_API}{endpoint}",
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": "RecompSuite/1.0"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "RecompSuite/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        dest.write_bytes(resp.read())


def sync_artwork(
    cfg: dict[str, Any] | None = None,
    execute: bool = False,
    game_filter: str = "",
    limit: int = 0,
) -> dict[str, Any]:
    resolved = cfg or load_config()
    steam_cfg = get_steam_config_dir(resolved)
    if not steam_cfg:
        raise RuntimeError("Could not resolve active Steam userdata/<AccountID>/config directory.")
    sc_path = steam_cfg / "shortcuts.vdf"
    grid_dir = steam_cfg / "grid"
    covers_dir = Path(resolved.get("pc", {}).get("recomp_launcher_appdata", "")) / "covers"

    env_name = resolved.get("steam", {}).get("steamgriddb_api_key_env", "STEAMGRIDDB_API_KEY")
    api_key = os.environ.get(env_name, "").strip()

    parsed, _ = parse_vdf(sc_path.read_bytes())
    shortcuts = parsed.get("shortcuts", (0x00, {}))[1]

    missing_items: list[dict[str, Any]] = []
    fetched = 0
    local_copied = 0

    for _, (_, entry) in shortcuts.items():
        if "appid" not in entry or "AppName" not in entry:
            continue
        app_name = str(entry["AppName"][1])
        if game_filter and game_filter.lower() not in app_name.lower():
            continue
        aid = to_unsigned_appid(int(entry["appid"][1]))

        slots = {
            "portrait": grid_dir / f"{aid}p.png",
            "hero": grid_dir / f"{aid}_hero.png",
            "wide": grid_dir / f"{aid}.png",
            "icon": grid_dir / f"{aid}_icon.png",
        }
        missing = [k for k, p in slots.items() if not p.exists()]
        if not missing:
            continue

        item_rec: dict[str, Any] = {
            "app_name": app_name,
            "appid": aid,
            "missing_slots": missing,
            "action": "planned",
        }
        missing_items.append(item_rec)

        if limit and len(missing_items) >= limit:
            break

        if not execute:
            continue

        grid_dir.mkdir(parents=True, exist_ok=True)
        # 1. Try SteamGridDB if API key is provided
        if api_key:
            try:
                clean_title = app_name.split("(")[0].strip()
                sr = _sgdb_get(f"/search/autocomplete/{urllib.parse.quote(clean_title)}", api_key)
                if sr.get("success") and sr.get("data"):
                    gid = sr["data"][0]["id"]
                    endpoints = {
                        "portrait": f"/grids/game/{gid}?dimensions=600x900",
                        "wide": f"/grids/game/{gid}?dimensions=460x215,920x430",
                        "hero": f"/heroes/game/{gid}",
                        "icon": f"/icons/game/{gid}",
                    }
                    for slot in missing:
                        res = _sgdb_get(endpoints[slot], api_key)
                        if res.get("success") and res.get("data"):
                            _download_file(res["data"][0]["url"], slots[slot])
                            fetched += 1
                    item_rec["action"] = "fetched_sgdb"
                    continue
            except Exception as exc:
                item_rec["sgdb_error"] = str(exc)

        # 2. Local cover fallback from RecompLauncher covers cache
        if covers_dir.exists() and "portrait" in missing:
            slug = "".join(ch for ch in app_name.lower() if ch.isalnum())
            for cand in covers_dir.iterdir():
                if cand.is_file() and slug[:10] in "".join(ch for ch in cand.stem.lower() if ch.isalnum()):
                    shutil.copy2(cand, slots["portrait"])
                    local_copied += 1
                    item_rec["action"] = f"copied_local:{cand.name}"
                    break

    return {
        "grid_dir": str(grid_dir),
        "steamgriddb_key_configured": bool(api_key),
        "shortcuts_missing_artwork": len(missing_items),
        "fetched_from_sgdb": fetched,
        "copied_from_local_cache": local_copied,
        "sample": missing_items[:15],
        "executed": execute,
    }
