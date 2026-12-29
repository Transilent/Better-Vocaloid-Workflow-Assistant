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
   .\VWA.ps1 run-test test_release_gate_and_catalog test_protocol_v2_and_signing test_updater_velopack_and_hotfix
   .\VWA.ps1 git --worktree vwa add -- <explicit files>
   .\VWA.ps1 git --worktree vwa commit -m "chore(release): freeze VWA 4.3.0 release"
   .\VWA.ps1 git --worktree vwa push origin HEAD:refs/heads/main HEAD:refs/heads/dev/workspace-20261026
   ```
4. **Build, sign & two-stage ModelScope mirror** (clear `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` in-process; write release notes via UTF-8 file):
   - Use `--mode cutover` for v4.3.0 or `--mode native` for v4.3.1+ with `--signing-key C:\vwa\workspace\tools\signing\vwa-release-01.private.xml`.
   - Confirm `MODELSCOPE-RECEIPT.json` records 40-char `rev_payload` and `rev_meta`, `release-assets.json.sig` verifies against `packaging/release-signing-keys.json`, and `channels.json` stays `schema: 1` with `mirror_bases[0]` pinned to **`rev_meta`**.
5. **Wait for GitHub CI** (`VWA CI` + `CodeQL Security Analysis`) to pass green on the exact pushed 40-char SHA (`gh run watch <id> --exit-status`).
6. **Publish & verify live E2E**:
   - Resume `release_orchestrator.py` without `--through` (`gh_publish` → `sync_channels` → `live_verify` → `finalize`). Include `--update-winget` to finalize the local Setup checksum from `UPLOAD_MANIFEST.json`.
   - Simulate `4.0.0..prev → target` with `updater.check_release(source='auto', channel=...)`, download `VWA-Program-Update.zip` from `candidate[0]`, and verify exact byte length + SHA-256.
   - Verify ModelScope and GitHub `channels.json` match byte-for-byte and point to `rev_meta`.
   - Run `.\VWA.ps1 sync-preview` and verify `drift_after.diff == 0`.
