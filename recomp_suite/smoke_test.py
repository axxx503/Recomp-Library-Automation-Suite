"""
Safe Launch Smoke-Tester (`recomp smoke-test` v1.0).

Supports `--game <name>`, `--limit N`, `--seconds 5`, and `--dry-run` (default).
NEVER launches all 75+ games simultaneously; verifies process stays alive for `seconds`
without exiting with a non-zero error code, then cleanly terminates the test process.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import load_config
from .safety import is_protected_project


def run_smoke_test(
    cfg: dict[str, Any] | None = None,
    execute: bool = False,
    game_filter: str = "",
    limit: int = 1,
    seconds: float = 5.0,
) -> dict[str, Any]:
    resolved = cfg or load_config()
    rl = Path(resolved.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))
    lib_p = Path(resolved.get("pc", {}).get("recomp_launcher_appdata", "")) / "library.json"
    if not lib_p.exists():
        raise FileNotFoundError(f"RecompLauncher library.json not found: {lib_p}")

    data = json.loads(lib_p.read_text(encoding="utf-8"))
    installed = data.get("installed", {})

    candidates: list[dict[str, Any]] = []
    for proj_id, meta in sorted(installed.items()):
        if not isinstance(meta, dict) or not meta.get("verified"):
            continue
        if game_filter and game_filter.lower() not in proj_id.lower():
            continue
        base_dir = Path(meta.get("path", "")) if meta.get("path") else (rl / proj_id)
        rel_exe = meta.get("exe", "")
        exe_path = (base_dir / rel_exe) if rel_exe and not Path(rel_exe).is_absolute() else Path(rel_exe)
        candidates.append(
            {
                "project": proj_id,
                "exe": str(exe_path),
                "exe_exists": bool(rel_exe and exe_path.exists()),
                "cwd": str(exe_path.parent) if rel_exe else str(base_dir),
                "protected": is_protected_project(proj_id, resolved),
            }
        )

    selected = candidates[: max(1, limit)] if limit > 0 else candidates
    results: list[dict[str, Any]] = []

    for item in selected:
        if not item["exe_exists"]:
            results.append({**item, "status": "MISSING_EXE"})
            continue
        if not execute:
            results.append({**item, "status": "DRY_RUN_READY"})
            continue

        proc = None
        try:
            proc = subprocess.Popen(
                [item["exe"]],
                cwd=item["cwd"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(seconds)
            rc = proc.poll()
            if rc is None:
                status = "ALIVE_PASS"
            else:
                status = f"EXITED_EARLY(code={rc})"
            results.append({**item, "status": status, "pid": proc.pid, "wait_seconds": seconds})
        except Exception as exc:
            results.append({**item, "status": f"LAUNCH_ERROR({exc})"})
        finally:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    return {
        "mode": "EXECUTE" if execute else "DRY-RUN",
        "total_verified_matching": len(candidates),
        "tested_count": len(results),
        "results": results,
    }
