"""
Read-Only Comprehensive Ecosystem Health Checker (`recomp doctor` v1.0).

Verifies:
1. Direct 10GbE NAS (`Z:\\` -> `10.10.10.2`) & Windows `SMB Multichannel` constraint on `Ethernet 3`.
2. `library.json` installed/verified counts & protected projects status.
3. `C:\\Recomp Library` symlinks/junctions (reports broken links, versioned-subfolder drift,
   and exe-prefix drift — strictly read-only!).
4. Critical NVMe locality check: WARNS immediately if any `Shader Cache`, `Saves`, or `Keys`
   folder points to network `Z:\\` instead of local NVMe SSD.
5. Switch 1 (`0100...`) vs Switch 2 (`0400...`) separation & unified Firmware/Keys pack.
6. Flycast emulator health (`rend.DumpTextures = no` and `Dreamcast.AutoLoadState = no`).
7. Pre-flight free disk space on `C:\\` (`min_free_gb_before_build`).
8. Multi-agent coordination file (`AGENTS_SYNC.json`) & forgotten archives (`>= 10 MB`).
9. External CLI tools (`es.exe`, `hactool.exe`, `7z.exe`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import get_server_root, get_steam_config_dir, load_config
from .safety import is_network_path, is_protected_project, pre_flight_disk_check
from .switch_manager import audit_switch_ecosystem

ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".pkg"}
CACHE_SAVE_KEY_NAMES = {"cache", "shader", "shaders", "shader_cache", "saves", "save", "keys"}
VERSIONED_SUBDIR_RE = re.compile(r"[-_.]v?\d+\.\d+", re.IGNORECASE)


def _run_ps(cmd: str, timeout: int = 10) -> str:
    if os.name != "nt":
        return ""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        return res.stdout.strip()
    except Exception:
        return ""


def check_10g_and_smb(cfg: dict[str, Any]) -> dict[str, Any]:
    srv = cfg.get("server", {})
    direct_ip = srv.get("direct_10g_ip", "10.10.10.2")
    mapped = srv.get("mapped_drive", "Z:\\")
    drive_letter = mapped[:2] if len(mapped) >= 2 else "Z:"

    z_ok = Path(mapped).exists()
    net_use_out = _run_ps("net use")
    z_remote = ""
    for line in net_use_out.splitlines():
        if re.search(rf"(?:^|\s){re.escape(drive_letter)}(?:\s|$)", line, re.IGNORECASE):
            m = re.search(r"(\\\\[^\r\n]+?)\s{2,}Microsoft", line)
            if not m:
                m = re.search(r"(\\\\[^\s]+(?:\s+[^\s]+)?)", line)
            z_remote = m.group(1).strip() if m else line.strip()
            break
    if not z_remote and os.name == "nt":
        reg_out = _run_ps(
            f"(Get-ItemProperty -Path 'HKCU:\\Network\\{drive_letter[0]}' -ErrorAction SilentlyContinue).RemotePath"
        )
        if reg_out:
            z_remote = reg_out.strip()

    using_10g_ip = direct_ip in z_remote
    adapter_out = _run_ps(
        "Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'X520|82599' } | "
        "Select-Object -First 1 Name, Status, LinkSpeed | ConvertTo-Json -Compress"
    )
    adapter_info: dict[str, Any] = {}
    if adapter_out:
        try:
            adapter_info = json.loads(adapter_out)
        except Exception:
            adapter_info = {"raw": adapter_out}

    mc_out = _run_ps(
        f"Get-SmbMultichannelConstraint -ServerName '{direct_ip}' -ErrorAction SilentlyContinue | "
        "Select-Object ServerName, InterfaceAlias, InterfaceIndex | ConvertTo-Json -Compress"
    )
    mc_info: Any = None
    if mc_out:
        try:
            mc_info = json.loads(mc_out)
        except Exception:
            mc_info = mc_out

    return {
        "mapped_drive": mapped,
        "reachable": z_ok,
        "remote_target": z_remote,
        "using_direct_10g_ip": using_10g_ip,
        "expected_10g_ip": direct_ip,
        "adapter_10g": adapter_info,
        "smb_multichannel_constraint": mc_info if mc_info else "requires_admin_or_unset",
    }


def check_recomp_library_and_links(cfg: dict[str, Any]) -> dict[str, Any]:
    rl = Path(cfg.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))
    lib_p = Path(cfg.get("pc", {}).get("recomp_launcher_appdata", "")) / "library.json"

    lib_stats: dict[str, Any] = {"path": str(lib_p), "exists": lib_p.exists()}
    if lib_p.exists():
        try:
            data = json.loads(lib_p.read_text(encoding="utf-8"))
            inst = data.get("installed", {})
            roms = data.get("roms", {})
            verified = sum(1 for v in inst.values() if isinstance(v, dict) and v.get("verified"))
            protected_present = [k for k in inst if is_protected_project(k, cfg)]
            # Detect exe drift (missing exe or cache-prefixed standalone exe)
            exe_drift: list[dict[str, str]] = []
            for proj_id, meta in inst.items():
                if not isinstance(meta, dict):
                    continue
                p_dir = Path(meta.get("path", "")) if meta.get("path") else (rl / proj_id)
                rel_exe = meta.get("exe", "")
                if rel_exe:
                    full_exe = p_dir / rel_exe if not Path(rel_exe).is_absolute() else Path(rel_exe)
                    if meta.get("verified") and not full_exe.exists():
                        exe_drift.append({"project": proj_id, "missing_exe": str(full_exe)})
            lib_stats.update(
                {
                    "installed_count": len(inst),
                    "verified_count": verified,
                    "roms_indexed": len(roms),
                    "protected_projects_present": protected_present,
                    "verified_exe_drift": exe_drift,
                }
            )
        except Exception as exc:
            lib_stats["error"] = str(exc)

    ok_links = 0
    broken_links: list[dict[str, str]] = []
    network_cache_warnings: list[dict[str, str]] = []
    versioned_subdir_drift: list[dict[str, Any]] = []
    forgotten_archives: list[dict[str, Any]] = []

    if rl.exists():
        # Check top-level projects for multiple versioned subfolders (zip update drift)
        for proj_dir in rl.iterdir():
            if not proj_dir.is_dir() or proj_dir.name.startswith("."):
                continue
            v_subs = [
                c.name
                for c in proj_dir.iterdir()
                if c.is_dir() and VERSIONED_SUBDIR_RE.search(c.name)
            ]
            if len(v_subs) >= 2:
                versioned_subdir_drift.append({"project": proj_dir.name, "subfolders": v_subs})

        for dp, dns, fns in os.walk(rl):
            depth = dp[len(str(rl)) :].count(os.sep)
            if depth >= 3:
                dns[:] = []
            for d in list(dns):
                p = Path(dp) / d
                is_link = p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
                if is_link:
                    target = ""
                    try:
                        target = os.readlink(p)
                    except OSError:
                        pass
                    if p.exists():
                        ok_links += 1
                        if d.lower() in CACHE_SAVE_KEY_NAMES and is_network_path(target.lstrip("\\\\?\\")):
                            network_cache_warnings.append(
                                {"link": str(p), "target": target, "risk": "Latency-sensitive folder on SMB"}
                            )
                    else:
                        broken_links.append({"link": str(p), "target": target})
                    dns.remove(d)
            for fn in fns:
                p = Path(dp) / fn
                if p.is_symlink():
                    target = ""
                    try:
                        target = os.readlink(p)
                    except OSError:
                        pass
                    if p.exists():
                        ok_links += 1
                    else:
                        broken_links.append({"link": str(p), "target": target})
                elif p.suffix.lower() in ARCHIVE_EXTS and ".backups" not in dp.lower():
                    try:
                        sz_mb = p.stat().st_size / (1024**2)
                        if sz_mb >= 10.0:
                            forgotten_archives.append({"path": str(p), "size_mb": round(sz_mb, 1)})
                    except OSError:
                        pass

    # Also check local emulator AppData keys/saves symlinks for network warnings
    appdata = Path(os.environ.get("APPDATA", ""))
    for emu in ("yuzu", "eden"):
        for sub in ("keys", "shader", "cache"):
            ep = appdata / emu / sub
            if ep.is_symlink() or (hasattr(ep, "is_junction") and ep.is_junction()):
                try:
                    t = os.readlink(ep)
                    if is_network_path(t.lstrip("\\\\?\\")):
                        network_cache_warnings.append(
                            {
                                "link": str(ep),
                                "target": t,
                                "risk": f"{emu}/{sub} linked over SMB instead of local NVMe",
                            }
                        )
                except OSError:
                    pass

    return {
        "recomp_library_dir": str(rl),
        "library_json": lib_stats,
        "links_healthy": ok_links,
        "broken_links": broken_links,
        "network_cache_save_key_warnings": network_cache_warnings,
        "versioned_subfolder_drift": versioned_subdir_drift,
        "forgotten_archives": sorted(forgotten_archives, key=lambda x: x["size_mb"], reverse=True),
    }


def check_flycast_health(cfg: dict[str, Any]) -> dict[str, Any]:
    """Verify Flycast emu.cfg does not have DumpTextures=yes or AutoLoadState=yes."""
    candidates: list[Path] = []
    cfg_val = cfg.get("emulators", {}).get("flycast_cfg", "")
    if cfg_val:
        candidates.append(Path(cfg_val))
    srv = get_server_root(cfg)
    if srv:
        candidates.append(srv / "Retro_Arcade" / "games" / "Dreamcast" / "flycast" / "emu.cfg")
    candidates.append(Path(os.environ.get("APPDATA", "")) / "Flycast" / "emu.cfg")

    for c in candidates:
        if c.exists():
            txt = c.read_text(encoding="utf-8", errors="ignore")
            dump_tex = re.search(r"^\s*rend\.DumpTextures\s*=\s*(\S+)", txt, re.MULTILINE | re.IGNORECASE)
            auto_load = re.search(r"^\s*Dreamcast\.AutoLoadState\s*=\s*(\S+)", txt, re.MULTILINE | re.IGNORECASE)
            dt_val = dump_tex.group(1).lower() if dump_tex else "unset(default:no)"
            al_val = auto_load.group(1).lower() if auto_load else "unset(default:no)"
            ok = (dt_val not in {"yes", "1", "true"}) and (al_val not in {"yes", "1", "true"})
            return {
                "found": True,
                "path": str(c),
                "rend.DumpTextures": dt_val,
                "Dreamcast.AutoLoadState": al_val,
                "healthy": ok,
            }
    return {"found": False, "healthy": True, "note": "Flycast emu.cfg not detected"}


def check_agents_sync(cfg: dict[str, Any]) -> dict[str, Any]:
    rl = Path(cfg.get("pc", {}).get("recomp_library_dir", r"C:\Recomp Library"))
    sync_p = rl / "AGENTS_SYNC.json"
    if not sync_p.exists():
        return {"exists": False}
    try:
        data = json.loads(sync_p.read_text(encoding="utf-8"))
        in_prog = []
        raw_str = json.dumps(data)
        if '"in_progress"' in raw_str:
            # Collect any keys with status == in_progress
            def walk_obj(o: Any, prefix: str = ""):
                if isinstance(o, dict):
                    if o.get("status") == "in_progress":
                        in_prog.append(prefix or "root")
                    for k, v in o.items():
                        walk_obj(v, f"{prefix}.{k}" if prefix else str(k))
                elif isinstance(o, list):
                    for i, v in enumerate(o):
                        walk_obj(v, f"{prefix}[{i}]")

            walk_obj(data)
        return {
            "exists": True,
            "path": str(sync_p),
            "size_bytes": sync_p.stat().st_size,
            "active_in_progress_locks": in_prog,
        }
    except Exception as exc:
        return {"exists": True, "path": str(sync_p), "error": str(exc)}


def check_cli_tools(cfg: dict[str, Any]) -> dict[str, Any]:
    tools_cfg = cfg.get("tools", {})
    out: dict[str, Any] = {}
    for key, default_exe in (("everything_cli", "es.exe"), ("hactool", "hactool.exe"), ("seven_zip", "7z.exe")):
        exe = tools_cfg.get(key, default_exe)
        found = shutil.which(exe)
        out[key] = {"configured": exe, "resolved": found or "NOT_IN_PATH"}
    return out


def run_doctor(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    resolved = cfg or load_config()
    min_gb = float(resolved.get("pc", {}).get("min_free_gb_before_build", 25.0))
    disk_ok, c_free_gb = pre_flight_disk_check(Path("C:\\"), required_gb=min_gb)
    steam_cfg = get_steam_config_dir(resolved)

    report = {
        "disk_preflight_c": {
            "free_gb": c_free_gb,
            "required_gb": min_gb,
            "healthy": disk_ok,
        },
        "network_10g_smb": check_10g_and_smb(resolved),
        "recomp_library": check_recomp_library_and_links(resolved),
        "switch_1_and_2": audit_switch_ecosystem(resolved),
        "flycast": check_flycast_health(resolved),
        "steam": {
            "config_dir": str(steam_cfg) if steam_cfg else "NOT_FOUND",
            "shortcuts_vdf_exists": bool(steam_cfg and (steam_cfg / "shortcuts.vdf").exists()),
        },
        "agents_sync": check_agents_sync(resolved),
        "cli_tools": check_cli_tools(resolved),
    }
    return report


def format_doctor_summary(report: dict[str, Any]) -> str:
    lines: list[str] = ["=== RECOMP SUITE v1.0 DOCTOR REPORT (READ-ONLY) ==="]

    d = report["disk_preflight_c"]
    lines.append(f"[{'OK' if d['healthy'] else 'WARN'}] C:\\ Free Space: {d['free_gb']} GB (threshold >= {d['required_gb']} GB)")

    net = report["network_10g_smb"]
    net_tag = "OK" if (net["reachable"] and net["using_direct_10g_ip"]) else "WARN"
    lines.append(
        f"[{net_tag}] 10G NAS ({net['mapped_drive']}): reachable={net['reachable']} | "
        f"remote={net['remote_target']} | 10G_IP={net['using_direct_10g_ip']}"
    )
    if net.get("adapter_10g"):
        a = net["adapter_10g"]
        lines.append(f"     Adapter: {a.get('Name', '?')} | Status={a.get('Status', '?')} | LinkSpeed={a.get('LinkSpeed', '?')}")

    rl = report["recomp_library"]
    lj = rl["library_json"]
    lines.append(
        f"[OK] library.json: installed={lj.get('installed_count', '?')}, "
        f"verified={lj.get('verified_count', '?')}, roms={lj.get('roms_indexed', '?')}, "
        f"protected={lj.get('protected_projects_present', [])}"
    )
    bl = rl["broken_links"]
    lines.append(f"[{'OK' if not bl else 'WARN'}] C:\\Recomp Library Links: healthy={rl['links_healthy']}, broken={len(bl)}")
    for item in bl[:10]:
        lines.append(f"     BROKEN: {item['link']} -> {item['target']}")

    nw = rl["network_cache_save_key_warnings"]
    lines.append(f"[{'OK' if not nw else 'WARN'}] NVMe Locality (Shader/Saves/Keys): warnings={len(nw)}")
    for w in nw[:8]:
        lines.append(f"     WARN: {w['link']} -> {w['target']} ({w['risk']})")

    vd = rl["versioned_subfolder_drift"]
    if vd:
        lines.append(f"[WARN] Versioned Subfolder Drift: {len(vd)} projects")
        for item in vd[:5]:
            lines.append(f"     DRIFT: {item['project']} -> {item['subfolders']}")

    fa = rl["forgotten_archives"]
    lines.append(f"[INFO] Forgotten Archives (>=10 MB in Recomp Library): {len(fa)}")

    sw = report["switch_1_and_2"]
    pk = sw["firmware_keys_pack"]
    lines.append(
        f"[{'OK' if pk.get('exists') else 'WARN'}] Switch 1 & 2 Pack: exists={pk.get('exists')} "
        f"({pk.get('size_mb', 0)} MB, {pk.get('total_files', 0)} files, {pk.get('nca_files', 0)} NCAs)"
    )
    bk = sw.get("recommended_prod_keys")
    if bk:
        lines.append(
            f"[OK] Highest-Revision prod.keys: {bk['path']} "
            f"(app={bk['max_key_area_app_hex']}, master={bk['max_master_key_hex']}, sw2={bk['supports_switch2_app13_plus']})"
        )

    fc = report["flycast"]
    lines.append(
        f"[{'OK' if fc.get('healthy') else 'WARN'}] Flycast: found={fc.get('found')} | "
        f"DumpTextures={fc.get('rend.DumpTextures', 'n/a')} | AutoLoadState={fc.get('Dreamcast.AutoLoadState', 'n/a')}"
    )

    ag = report["agents_sync"]
    lines.append(
        f"[INFO] AGENTS_SYNC.json: exists={ag.get('exists')} | active_locks={len(ag.get('active_in_progress_locks', []))}"
    )

    tools = report["cli_tools"]
    tools_str = ", ".join(f"{k}={'OK' if v['resolved'] != 'NOT_IN_PATH' else 'MISSING'}" for k, v in tools.items())
    lines.append(f"[INFO] CLI Tools: {tools_str}")
    return "\n".join(lines)
