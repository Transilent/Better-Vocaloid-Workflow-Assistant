# Update compatibility

[English](UpdateProtocol.en.md) | [简体中文](UpdateProtocol.zh-CN.md) | [Verification](Verification.en.md) | [README](../README.md)

This document records update and naming compatibility in the development source. It does not announce a release or imply that every described asset is available.

## Canonical names

`VWA.exe` is the canonical application launcher and `VWA-Updater.exe` is the canonical one-time compatibility updater. Fresh complete packages contain `VWA.exe`; they do not include a `BVWA.exe` launcher.

When the updater migrates an eligible existing installation that already contains the released `BVWA.exe` launcher, it may retain a hidden `BVWA.exe` shortcut alias. The alias uses the same launcher bytes so existing shortcuts can open the upgraded application. It is never added to a fresh portable package and is not a second application.

The VWA name is a product and package rename. The remote repository remains `Transilent/Better-Vocaloid-Workflow-Assistant`, including its Release URLs. Update identifiers that released clients consume also remain available in the compatibility layer.

## Portable packages and metadata

Canonical VWA package discovery uses `portable_downloads.full` and `portable_downloads.jpn` in the release catalog. These entries identify `VWA-Windows-x64.zip` and `VWA-Windows-x64-JPN.zip` respectively.

Split packages have variant-specific metadata. Use `portable-metadata-full.json` with the canonical full parts and `portable-metadata-jpn.json` with the JPN parts. The helper supplied with each package verifies those matching parts and metadata.

The top-level `archive` and `parts` fields in `release-assets.json` are retained as the metadata for a BVWA-root legacy compatibility full ZIP. The frozen `tools/Install-Runtime.ps1` path still consumes that legacy projection. Do not use those fields to identify canonical VWA full or JPN parts.

## Update inventory and state

`release-assets.json` continues to identify a supported base runtime by the SHA-256 of its installed `dependencies/manifest.json`. A version label alone does not identify the runtime. The `updates` array provides one route per source runtime and records the first-hop archive, runtime/program delta, sizes and SHA-256 values.

Reused runtime files are checked by size and SHA-256 before staging and again before installation. The current installed version prevents stale plans from downgrading or repeating an installed target. A matching `upgrade_pending` marker is the only same-version exception, allowing a verified first hop to finish.

Private state schemas written by released clients remain readable. Compatibility identifiers remain where installed clients expect them, so the visible rename does not require a destructive reset of settings, tasks or sign-in profiles. Unchanged model files remain in place.

## 4.0+ Editions, In-Place Hotfixes & `VWA-Setup`

Starting with VWA 4.0, official releases ship **Core** (`VWA-Windows-x64-Core.zip`) and **Full** (`VWA-Windows-x64.zip.001`–`.003`) editions paired with the unified **`VWA-Setup-<version>-x64.exe`** assistant (retiring the legacy `VWA-Online-Installer-3.0.0-x64.exe` and `JPN` variant):

- **Same-runtime in-place hotfixes (e.g. `4.0.x` → `4.1.0`)**: When the `dependencies/manifest.json` SHA-256 is unchanged, the release includes a compact `VWA-Program-Update.zip` (~3.5 MB) applied directly in-app after SHA-256 verification.
- **Post-apply health verification & automatic rollback (v4.1+)**: Before marking a program update or runtime patch as `passed`, `tools/update_apply.py` executes `verify_installed_health()` (verifying required entry files, written file sizes/SHA-256 digests, `version.json` version/Qt identity, runtime manifest digest, and core script syntax). Any failure automatically rolls back all modified/removed/added files and writes structured `error_code`, `reason`, `rolled_back`, and `installed_version` fields to `cache/updates/last-result.json`.
- **Decoupled error codes & localized UI copy (v4.1+)**: `src/vwa/app/updater_errors.py` maps machine error codes to actionable zh-CN/en/ja UI copy without exposing raw OS tracebacks in Settings, while keeping exact error codes in `last-result.json` and Local Diagnostics.
- **Cross-runtime or legacy upgrades (older major / `4.0.0-beta.*`)**: Run `VWA-Setup-<version>-x64.exe` pointed at the existing folder for a non-destructive in-place upgrade (or use its built-in **Offline Migration** tab), preserving all user data and cleaning obsolete runtime files per `migration-rules.json`.
- **Two-stage pinned ModelScope mirrors**: Every release uploads binary payloads first to `Transilent/vwa-release-mirror/<tag>/` to lock an immutable commit hash, then stamps pinned `mirror_bases` into `release-assets.json`, `portable-metadata-*.json`, and `channels.json` so both in-app updates and `VWA-Setup` route to ModelScope first.

## Historical: 3.0.0 2-Hop Full-Package Auto-Migrator & Online Installer

When a major release upgrades the base portable runtime (changing the `dependencies/manifest.json` SHA-256, as in v3.0.0), VWA uses a dual **2-Hop Auto-Migrator + Online Bootstrapper Installer** architecture:

1. **Hop-1 compatibility bridges (matched to frozen client schemas)**:
   - `v2.0.0` / `v2.1.0` (Quick): consumes `program_update` (`VWA-Program-Update.zip`).
   - `v1.0.0` / `v1.1.0` (Widgets): consumes the `updates` catalog route (`VWA-App-Update-v3.0.0.zip` strict 3-file bootstrap + `VWA-Runtime-Upgrade-v3.0.0.zip` bridge payload).
   - `v0.4.0`: falls back to top-level `update` (`BVWA-App-Update.zip`).
2. **Hop-2 zero-dependency loopback Web UI migrator (`full_package_migrator_ui.py`)**:
   - Runs directly on Windows Embeddable Python (zero `tkinter` or Qt coupling), bound strictly to `127.0.0.1` with a per-session CSRF token and an idle-tab watchdog.
   - Auto-detects Full vs JPN, races mirrors with multi-threaded HTTP Range resume and SHA-256 verification, extracts into a new folder, migrates `config.json` (rewriting old paths while preserving internal keys), `jobs/`, `user-presets/`, `cache/accounts/`, `publish-packages/`, `dependencies/optional/`, and downloaded Qwen3-ASR weights, and launches v3.0.0 while keeping the old folder intact.
3. **Online Bootstrapper Installer (`VWA-Online-Installer-3.0.0-x64.exe`)**:
   - Recommended for new users and earliest cohorts (`v0.3.x` / `v0.4.1`); single zero-dependency executable with Full/JPN selection, target-drive chunk resume cache, and non-destructive user-data preservation on existing folders.

## Frozen first hop and legacy aliases

The compatibility first hop is frozen to exactly three files: `app.py`, `version.json`, and `tools/update_apply.py`. `version.json` binds that small archive to the target version, while the replacement `app.py` starts the migration window before the newer display modules are installed. The first hop verifies itself, prepares the matching runtime/program delta, and installs the rest of the transaction before one restart.

Canonical bootstrap archives can also be published through optional BVWA-named alias files whose bytes, sizes and SHA-256 values match the canonical archive. These aliases exist only for clients that cannot read the new filename. The legacy top-level fixed update fields continue to name the BVWA archives:

| Installed client | Compatibility entry |
| --- | --- |
| Current VWA client | Selects a runtime-hash route from `updates` |
| Released 0.4.1 client | `update`: `BVWA-App-Update.zip`, followed by the migration window |
| Released 0.4.0 client | `program_update`: `BVWA-Program-Update.zip`, followed by the migration window |
| 0.3.0 / 0.3.1 | One-time `VWA-Updater.exe`, when supplied by the official release |

The fixed BVWA filenames are intentional legacy protocol names. They are not the names of a fresh installation or of the canonical VWA package.

## Locks and installation safety

The application and compatibility paths use dual locks. `cache/BVWA.lock` and `cache/VWA.lock` are acquired together before startup or update preparation. If either lock is busy, any lock already acquired is released and the operation stops. This interlock prevents a canonical launcher and an upgraded shortcut alias from running separate instances.

Installation also respects active task, publication-browser, component-installation and download locks. Files are staged and verified before replacement, backups are retained during the transaction, and a failed replacement restores the previous files. The updater never forcibly closes an active user process.

## Compatibility updater

Download `VWA-Updater.exe` only from the official release that supplies it. Close the assistant and its processing or upload windows, then run the tool next to the installed `VWA.exe` or select the existing application folder when prompted. An upgraded installation may still be located through its retained `BVWA.exe` alias.

Choose GitHub directly, GitProxy, or automatic fallback. Check for updates, download the verified delta, then choose **Install and launch**. The tool does not publish content or perform periodic background checks. Errors are recorded in `cache/updates/compatibility.log`; installation results are recorded in `cache/updates/last-result.json`.

## Maintainer checks

1. Keep `packaging/update-clients.json` and the released-client fixtures and hashes unchanged.
   This registry records the 0.3.0, 0.4.0 and 0.4.1 snapshots of `src/updater.py` and
   `tools/update_apply.py` with their historical root and tool allowlists. The 4.x updater
   lives in `src/vwa/app/updater.py`. Its Velopack and hotfix tests live in
   `tests/test_updater_velopack_and_hotfix.py` and do not load this registry.
2. Preserve the first-hop allowlist as exactly `app.py`, `version.json`, and `tools/update_apply.py`; do not add new display modules to that hop.
3. Publish canonical VWA packages through `portable_downloads.full` and `portable_downloads.jpn`. For split delivery, publish the matching full or JPN portable metadata and header without mixing variants.
4. Keep top-level `release-assets.json` `archive` and `parts` compatible with the frozen BVWA-root `Install-Runtime` path. That projection is separate from canonical VWA package discovery.
5. Keep `BVWA-App-Update.zip` and `BVWA-Program-Update.zip` as the fixed top-level legacy update names. Any BVWA-named bootstrap alias must be byte-identical to its canonical archive.
6. Verify that a fresh package contains `VWA.exe` only and that a hidden `BVWA.exe` alias is created solely during migration of an existing installation.
