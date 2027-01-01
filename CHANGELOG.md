# Changelog

All notable changes to **Recomp Library Automation Suite** are documented in this file.

## [v1.0.0] — 2027-01-01

### Added
- **Unified Modular Package & CLI (`recomp_suite/` + `recomp_cli.py`)**:
  - `recomp doctor`: Comprehensive read-only health check covering 10GbE `Z:\` (`10.10.10.2`), Windows `SMB Multichannel` constraint, `library.json`, broken symlinks & versioned-subfolder/exe drift, NVMe locality warnings (Shader Cache / Saves / Keys on SMB), Switch 1/2 separation & Firmware/Keys pack, Flycast `emu.cfg` (`DumpTextures` / `AutoLoadState`), `C:\` pre-flight free space, `AGENTS_SYNC.json`, forgotten archives, and CLI tools.
  - `recomp zero-pii`: Mandatory pre-release Git PII gate scanning all tracked/staged files for personal usernames, concrete LAN IPs, Steam AccountIDs, private Steam Cloud `uc-*` keys, and custom denylist terms.
  - `recomp steam-sync`: Atomic binary `shortcuts.vdf` & Steam Cloud collection engine with dual-process lock check (`steam.exe` + `steamwebhelper.exe`), signed int32 vs unsigned 32-bit `AppID` handling (`appid & 0xFFFFFFFF`), dynamic collection-key discovery, `version = max + 100` & `timestamp = now + 10000` bumps across `cloud-storage-namespace-1.json`, `.modified.json`, and `cloud-storage-namespaces.json`, unquoted `StartDir` normalization, and optional `UseSteamControllerConfig = "2"` (Steam Input).
  - `recomp switch`: Switch 1 (`0100...` — `eden`/`yuzu`) vs. Switch 2 (`0400...` — `Eglantine`/`Lichii`) Title-ID classifier, cryptographic key-revision auto-selector (ranks `prod.keys` by highest hex index of `key_area_key_application_*` / `master_key_*`, never by file size), portable `user` isolation audit, and unified Firmware/Keys pack inspector.
  - `recomp artwork`: Stdlib-only SteamGridDB 4-slot grid artwork fetcher (`p.png`, `_hero.png`, `.png`, `_icon.png`) with local cover fallback.
  - `recomp smoke-test`: Safe live-boot verifier (`--game`, `--limit`, `--seconds`, `--dry-run` default) checking process survival without launching an entire library at once.
  - `recomp storage-opt`: Report-Only forgotten archive scanner and optional safe NTFS `XPRESS16K` compressor/decompressor strictly enforcing `compact /u /exe` for decompression and hard-blocking `steamapps\common`, personal dirs, and modded folders.
- **Hard Safety Guardrails (`recomp_suite/safety.py`)**:
  - Immutable hard blocklist for `steamapps\common` and system/personal protected directories.
  - `protected_projects` registry (e.g. custom-patched/localized builds like `gr2port` and `afterglow`).
  - Automatic timestamped backups before every live config write.
  - Strict local `NTFS Junction` vs. SMB `Directory Symlink` rule.
- **Repository Hygiene**: Added `.gitignore` (keeping real `config.json` & logs untracked) and removed duplicate nested clone + unused raw assets.

### Changed
- **Upgraded all 6 legacy scripts in `scripts/`**:
  - All scripts now load `config.json` (with safe auto-detection fallbacks) instead of crashing on hardcoded `<PLACEHOLDER>` strings.
  - `pc_to_server_migrator.py` and `nvidia_15day_archiver.py` now default strictly to **Copy-Only** (`--delete-verified` required explicitly after SHA-256 verification).
  - `fix_steam_vdf.py` no longer blindly overwrites `shortcuts.vdf` from `shortcuts.vdf.bak_phase4`.
  - `relink_phase4.py` now defaults to `--dry-run`, creates timestamped backups, and supports `AppData\Dolphin Emulator`, `DuckStation`, and `RPCS3`.
  - `server_organizer.py` protects unpacked atomic app directories (`PS3_GAME`, `USRDIR`, `sce_sys`, `PARAM.SFO`, `eboot.bin`, `.exe`+`.dll`/`.pak`) while strictly maintaining `ZERO DELETION`.
- Updated `README.md`, `README.ar.md`, and all `docs/{en,ar}/*.md` playbooks for direct **10GbE SFP+ DAC (`10.10.10.1 <-> 10.10.10.2`)** architecture and v1.0 field lessons.

## [v0.6] — 2026-11-20
- Added initial standalone Python automation scripts (`server_organizer.py`, `pc_to_server_migrator.py`, `nvidia_15day_archiver.py`, `relink_phase4.py`, `fix_steam_vdf.py`, `restore_recomp_collection.py`) and `config.example.json`.

## [v0.5] — 2026-11-16
- Initial public release with bilingual AI Agent Playbooks (`01`–`04`), Mermaid architecture diagram, troubleshooting matrix, and `CREDITS.md`.
