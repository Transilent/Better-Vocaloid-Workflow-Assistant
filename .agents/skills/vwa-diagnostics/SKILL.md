---
name: vwa-diagnostics
description: Troubleshoot VWA 4.x user issues, edit the consolidated DiagnosticsDialog, update build_local_agent_prompt, or test in-app hotfixes locally with serve_mock_update.py. Use when investigating crashes, logs, diagnostics UI, or updater behavior.
---

# VWA 4.x Diagnostics & Local Update Testing

## Real runtime log & state paths (under `DATA_ROOT`)
- Operation journal: `cache/diagnostics/operations.jsonl` (`LOG_DIR` in `src/vwa/app/operation_diagnostics.py`).
- Launcher log: `launcher.log` (startup failures only).
- Update status: `cache/updates/last-result.json`, `cache/updates/pending-rejected.json`.
- Crash dumps / tracebacks: `cache/crashes/`.
- Per-song task logs: `jobs/<song>/status.json` and `*.log`.
- **Never** read or print `cache/accounts/` or user Cookies, and never look for retired v3 files (`pipeline.py`, `separate_audio.py`, `Check-Dependencies.bat`).

## Diagnostics UI & prompt architecture
- Top-right permanent entry: `shellActivityButton` in `src/quick_ui/Main.qml` (status dot: `error` / `running` / `ready` / `idle`).
- Dialog: `src/quick_ui/DiagnosticsDialog.qml` — single primary action **`导出诊断包（.zip）`** (do NOT re-introduce the retired `Issue 包` JSON form asking users for code changes/rollback plans), secondary action **`复制 AI 排障提示词`**.
- Prompt builder: `build_local_agent_prompt()` in `src/vwa/app/operation_diagnostics.py`, called by `QuickSupport.copyAgentPrompt()` in `src/vwa/ui/quick_support.py`.
- Bundle exporter: `export_diagnostic_bundle()` in `src/vwa/app/operation_diagnostics.py` (always redacts user paths, song titles, lyrics, and tokens; attaches recent failed job `status.json` & `failure-trace.txt`).

## Local mock update server (test hotfix without publishing)
```powershell
.\VWA.ps1 py -B tools\serve_mock_update.py --mode normal --version 9.9.9 --port 8765
# Modes: normal | stale-sha | bad-html | throttle
```

## Hotfix docs allowlist reminder
`v4.0.5+` clients have `docs/QuickStart.zh-CN.md`, `docs/ROADMAP.md`, and `docs/UserGuide.zh-CN.md` pre-registered in `tools/update_apply.py::ROOT_FILES`. Keep them out of `packaging/package-rules.json` until you are ready to drop direct hotfix updates from `v4.0.0–v4.0.4` (which still validate against the old allowlist).

## Verify
```powershell
.\VWA.ps1 run-test test_operation_diagnostics test_updater_velopack_and_hotfix test_i18n
.\VWA.ps1 check
```
