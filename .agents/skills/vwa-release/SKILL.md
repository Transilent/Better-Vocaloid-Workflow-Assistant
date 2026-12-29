---
name: vwa-release
description: Run a VWA 4.3+ cutover or Protocol v2 native release safely (version bump, two-stage ModelScope mirror, RSA-SHA256 signing, GitHub Release, channels.json rev_meta pinning, live E2E verification, and post-release tidy/compaction). Use whenever publishing a new VWA version or debugging release_orchestrator.py.
---

# VWA 4.x Release Workflow

## Channel policy
- Small features and bug fixes → ship directly to **`stable`**.
- Large new features, architecture/runtime changes, or risky refactors → ship to **`beta`** first.

## Exact steps (from `C:\vwa`)
1. **Bump version** (sync all packaging targets, `pyproject.toml`, and Winget manifest together). Keep release docs version-agnostic.
   ```powershell
   .\VWA.ps1 bump 4.3.1 --channel stable
   ```
   Update `CHANGELOG.md` top section.
2. **Verify & push**:
   ```powershell
   .\VWA.ps1 check --jobs 4
   .\VWA.ps1 run-test test_release_gate_and_catalog test_protocol_v2_and_signing test_updater_velopack_and_hotfix
   .\VWA.ps1 git --worktree vwa add -- <explicit files>
   .\VWA.ps1 git --worktree vwa commit -m "chore(release): freeze VWA <ver> release"
   .\VWA.ps1 git --worktree vwa push origin HEAD:refs/heads/main HEAD:refs/heads/dev/workspace-20261026
   ```
3. **Wait for GitHub CI** (`VWA CI` + `CodeQL Security Analysis`) to pass green on the exact pushed 40-char SHA (`gh run watch <id> --exit-status`).
4. **Build, sign & two-stage ModelScope mirror** (clear `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` in-process; write release notes via UTF-8 file):
   - For `v4.3.1+`, run `tools/release_orchestrator.py --mode native --version <ver> --channel <ch> --base-app-manifest C:\vwa\outputs\releases\v<prev>\assets\app-manifest.json --signing-key C:\vwa\workspace\tools\signing\vwa-release-01.private.xml --update-winget`.
   - Confirm `MODELSCOPE-RECEIPT.json` records 40-char `rev_payload` and `rev_meta`, `release-assets.json.sig` verifies against `packaging/release-signing-keys.json`, and `channels.json` stays `schema: 1` with `mirror_bases[0]` pinned to **`rev_meta`**.
5. **Verify live E2E & finalize Winget**:
   - Confirm `release_orchestrator.py` completes `gh_publish` → `sync_channels` → `live_verify` → `finalize` (ModelScope and GitHub `channels.json` byte-identical on `rev_meta`).
   - Run live `updater.check_release(source='auto', channel=...)` simulation and commit the updated Winget Setup SHA-256 (`packaging/winget/Transilent.VWA.yaml`).
   - Run `.\VWA.ps1 sync-preview` and verify `drift_after.diff == 0`.
6. **Post-release tidy & memory compaction (mandatory closeout)**:
   - Prune `outputs/releases/v<ver>/.staged_app/` (keep `assets/app-manifest.json`, `VWA-Core-*.zip`, `VWA-Setup-*.exe`, and all receipts) and prune old release ZIPs from superseded versions.
   - Clean expired experiments in `C:\vwa\work\active\` and `C:\vwa\work\scratch\` (never touch `fixtures/`, `triage/`, `qsb-tool/`, `component-mirror-20261206/`).
   - Remove shipped items from `C:\vwa\workspace\memory\START_HERE.md`.
   - If `docs/bug-postmortems.md` exceeds **25 entries or 24 KB** (or after a minor release), archive test-hardened older entries into `docs/archive/postmortems-vX.Y.md` and run `.\VWA.ps1 doctor`.
