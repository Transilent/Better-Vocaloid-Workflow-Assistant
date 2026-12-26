---
name: vwa-release
description: Run a VWA 4.x hotfix or beta release safely (version bump, two-stage ModelScope mirror, GitHub Release, channels.json rev_meta pinning, and live E2E SHA-256 verification). Use whenever publishing a new VWA version or debugging release_orchestrator.py.
---

# VWA 4.x Release Workflow

## Channel policy
- Small features and bug fixes → ship directly to **`stable`**.
- Large new features, architecture/runtime changes, or risky refactors → ship to **`beta`** first.

## Exact steps (from `C:\vwa`)
1. **Bump version** (sync all seven targets including Winget and the root project together). Keep release docs version agnostic.
   ```powershell
   .\VWA.ps1 bump 4.0.5
   ```
   Update `CHANGELOG.md` top section.
2. **Check hotfix allowlist**: `v4.0.0–v4.0.4` clients validate `VWA-Program-Update.zip` using their *existing* `tools/update_apply.py`. Do NOT add new files outside `src/vwa/`, `src/quick_ui/`, `assets/i18n/` to `packaging/package-rules.json` unless you have verified old clients accept them (or pre-register them in `update_apply.py::ROOT_FILES` one release earlier).
3. **Verify & push**:
   ```powershell
   .\VWA.ps1 check
   .\VWA.ps1 run-test test_release_gate_and_catalog test_updater_velopack_and_hotfix
   .\VWA.ps1 git --worktree vwa add -- <explicit files>
   .\VWA.ps1 git --worktree vwa commit -m "chore(release): freeze VWA 4.0.5 stable hotfix"
   .\VWA.ps1 git --worktree vwa push origin HEAD:refs/heads/main HEAD:refs/heads/dev/workspace-20261026
   ```
4. **Build & two-stage ModelScope mirror** (clear `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` in-process; write release notes via UTF-8 file to avoid PowerShell 5.1 codepage issues):
   - Run `tools/release_orchestrator.py --version 4.0.5 --mode hotfix --channel stable --notes <utf8> --through ms_stage2 --skip-ci-check`.
   - Confirm `MODELSCOPE-RECEIPT.json` records 40-char `rev_payload` and `rev_meta`, and `channels.json` has `stable.mirror_bases[0]` pinned to **`rev_meta`** (NOT `rev_payload`).
   - Write user-facing `C:\vwa\outputs\releases\v4.0.5\RELEASE_NOTES.md` with the pinned `rev_payload` direct link for `VWA-Setup-4.0.5-x64.exe`.
5. **Wait for GitHub CI** (`VWA CI` + `CodeQL Security Analysis`) to pass green on the exact pushed 40-char SHA (`gh run watch <id> --exit-status`).
6. **Publish & verify live E2E**:
   - Resume `release_orchestrator.py` without `--through` (`gh_publish` → `sync_channels` → `live_verify` → `finalize`). Include `--update-winget` to finalize the local Setup checksum from `UPLOAD_MANIFEST.json`.
   - Simulate `4.0.0..prev → target` with `updater.check_release(source='auto', channel=...)`, download `VWA-Program-Update.zip` from `candidate[0]`, and verify exact byte length + SHA-256.
   - Verify ModelScope and GitHub `channels.json` match byte-for-byte and point to `rev_meta`.
   - Run `.\VWA.ps1 sync-preview` and verify `drift_after.diff == 0`.
