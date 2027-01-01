"""
Mandatory Pre-Release Zero-PII Gate (`recomp zero-pii` v1.0).

Scans every Git-tracked file (`git ls-files`) for personal/private leaks BEFORE
pushing to GitHub:
- Concrete Windows local user paths (`C:\\Users\\<real_user>` instead of `<USER>`)
- Concrete private RFC1918 LAN IPs (`192.168.x.x` except documentation placeholders like `192.168.x.x`)
- Concrete Steam userdata AccountIDs (`userdata\\<digits>`)
- Private Steam Cloud collection keys (`uc-[A-Za-z0-9_-]{8,}`)
- Private local drive personal folders or extra local denylist terms loaded from
  untracked `.pii_local.txt` or `--extra` CLI flags.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from .config import REPO_ROOT

TEXT_EXTS = {
    ".py",
    ".md",
    ".json",
    ".txt",
    ".yml",
    ".yaml",
    ".toml",
    ".ini",
    ".cfg",
    ".ps1",
    ".bat",
    ".sh",
    ".svg",
    ".gitignore",
}

BUILTIN_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "windows_real_username_path",
        re.compile(r"C:\\\\?Users\\\\?(?!<USER>|Public|Default|All Users)[A-Za-z0-9._-]{2,}", re.IGNORECASE),
    ),
    (
        "lan_192_168_concrete_ip",
        re.compile(r"(?<!\d)192\.168\.\d{1,3}\.\d{1,3}(?!\d)"),
    ),
    (
        "steam_concrete_userdata_id",
        re.compile(r"userdata[\\/]+\d{6,}", re.IGNORECASE),
    ),
    (
        "steam_private_collection_key",
        re.compile(r"user-collections\.uc-[A-Za-z0-9_-]{6,}|\buc-[A-Za-z0-9_-]{10,}\b"),
    ),
    (
        "home_linux_real_user",
        re.compile(r"/home/(?!<SERVER_USER>|<USER>|user\b)[a-zA-Z0-9._-]{2,}/"),
    ),
    (
        "private_share_name_or_ssh",
        re.compile(r"\b[a-zA-Z0-9._-]+@192\.168\.\d{1,3}\.\d{1,3}\b"),
    ),
]


def _get_tracked_files(repo_root: Path) -> list[Path]:
    res = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        files = [repo_root / line.strip() for line in res.stdout.splitlines() if line.strip()]
    else:
        files = [
            p
            for p in repo_root.rglob("*")
            if p.is_file() and ".git" not in p.parts
        ]
    # Also include untracked non-ignored files that will be staged
    st = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=False,
    )
    if st.returncode == 0 and st.stdout.strip():
        for line in st.stdout.splitlines():
            p = repo_root / line.strip()
            if p.exists() and p not in files:
                files.append(p)
    return sorted(set(files))


def run_zero_pii_scan(
    repo_root: Path = REPO_ROOT,
    extra_terms: list[str] | None = None,
) -> dict[str, Any]:
    terms: list[str] = list(extra_terms or [])
    local_deny = repo_root / ".pii_local.txt"
    if local_deny.exists():
        for line in local_deny.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                terms.append(s)

    compiled_extras = [
        (f"extra_term:{t}", re.compile(re.escape(t), re.IGNORECASE))
        for t in terms
        if t
    ]

    files = _get_tracked_files(repo_root)
    matches: list[dict[str, Any]] = []
    scanned = 0

    for fp in files:
        if not fp.exists() or not fp.is_file():
            continue
        if fp.suffix.lower() not in TEXT_EXTS and fp.name not in {".gitignore", "LICENSE", "README"}:
            continue
        scanned += 1
        rel = str(fp.relative_to(repo_root))
        try:
            lines = fp.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        for lineno, line in enumerate(lines, start=1):
            for rule_name, pat in BUILTIN_PII_PATTERNS + compiled_extras:
                # Skip regex definition lines inside zero_pii.py itself for builtin rules
                if rel.replace("\\", "/") == "recomp_suite/zero_pii.py" and rule_name != f"extra_term:{rule_name}":
                    if not rule_name.startswith("extra_term:"):
                        continue
                m = pat.search(line)
                if m:
                    matches.append(
                        {
                            "file": rel,
                            "line": lineno,
                            "rule": rule_name,
                            "match": m.group(0),
                        }
                    )

    return {
        "repo_root": str(repo_root),
        "files_scanned": scanned,
        "pii_matches_count": len(matches),
        "clean": len(matches) == 0,
        "matches": matches,
    }
