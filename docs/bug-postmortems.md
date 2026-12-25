# VWA Bug Postmortems & Anti-Recurrence Registry

> **Scar-driven engineering memory** shared across human contributors and AI agents (Antigravity, Codex, Claude Code).
> Whenever a user or developer reports a real bug, **fix the root cause**, sweep the same-family blast radius, add an automated guard/regression test, and append a concise entry below so the failure class cannot recur silently.

## Root-Cause-First 3-Question SOP

Before editing code for any bug report:
1. **Direct Root Cause**: What architectural or contract flaw caused the visible symptom (not just the last failing line)?
2. **Same-Family Blast Radius**: Which sibling files, formats, controllers, or UI surfaces share the exact same assumption or script pattern?
3. **Permanent Prevention**: Which automated guard (`tests/test_architecture_guards.py`, unit/offscreen regression test, or `docs/invariants.json` entry) guarantees a future regression fails immediately in `.\VWA.ps1 check` and CI?

---

## Scar Registry

### PM-001 — Field-level locks flattened into global hard lock + review `canFix` divergence (`523bc90`)
- **Symptom**: Clicking 「改为 E4」 in the Tuning review panel on a `voices.vsqx` track appeared unresponsive while repeatedly showing `此音符或片段有手工时序、曲线或音素，已保护原位置和时长。`
- **Root Cause**:
  1. `LOCK_KEYS` treated VOCALOID phoneme locks (`isProtected` from `<phnms lock="1">`) and part timing locks (`timingProtected` from `<sCtrl>` / singer switches) as global hard locks blocking pitch-only edits in both `ScoreEdits` and `NoteEditEngine`.
  2. `QuickTuning.reviewItems` computed `canFix` with an incomplete check separate from `applyReviewFix()`, lighting up primary action buttons that were guaranteed to fail with zero visual error on the clicked card.
- **Same-Family Sweep**: Unified `explicit_lock_violated()` across `edit_policy.py`, `tuning_score_edits.py`, `note_edit_engine.py`, `note_field_specs.py`, `score_edit_engine.py`, and `edit_bindings.py`; unlocked pitch-only edits on melisma (`-`) notes across supported formats; unified `reviewItems` and `applyReviewFix` through `_review_fix_block_reason()` with per-card red error text + warning toast.
- **Automated Guard / Invariant**: `tuning.field_level_explicit_locks` in `docs/invariants.json`; `tests/test_field_lock_and_review_fix.py` & `tests/test_p0_review_ui.py`.

### PM-002 — Silent tuning export failures & avoidable format rejections (`f608f61`)
- **Symptom**: Users reported clicking 「导出工程」 had "no reaction" across ACEP, UFData, SVP, and VOCALOID projects.
- **Root Cause**:
  1. `export_processed_project()` used `os.rename()` (`_publish_new_file`), throwing `WinError 183` whenever overwriting an existing exported copy (`xxx_已调音.*`).
  2. `TuningPage.qml` set `selectedFile` without `currentFolder`, causing Windows `FileDialog` to open in the wrong directory; `ufdata` was mistakenly subjected to ACEP's same-directory rule; ACEP cross-dir export failed with a dead-end error instead of offering one-click redirect.
  3. VOCALOID reference/manual pitch edits hard-failed on default `PBS=2` overflow instead of auto-raising `PBS`; multi-track projects hard-failed when backing tracks lacked reference audio.
  4. `exportStudioProject()` silently `return`ed on busy worker / failed draft flush, and `finish()` swallowed concrete `ValueError` messages into a generic string placed in a hidden/occluded bottom caption.
- **Same-Family Sweep**: Replaced overwrite publication with `vwa_io.replace_file`; unblocked `ufdata` cross-dir; added `tuningAcepRedirectDialog` one-click redirect; auto-raised VOCALOID `PBS` (with proportional PIT rescaling for untouched regions); scoped multi-track `reference` mode to bound tracks only; removed all silent `return`s and routed every outcome to `pushToast`.
- **Automated Guard / Invariant**: `tuning.export_explicit_feedback_and_atomic_replace` in `docs/invariants.json`; `test_no_raw_os_replace_outside_vwa_io` & `test_export_processed_project_uses_replace_file` in `tests/test_architecture_guards.py`; `tests/test_tuning_export_root_causes.py` & `tests/test_vpr_tuning.py`.

### PM-003 — Bulk QML `Loader` refactor stripped 34 `Layout.fillWidth: true` lines (`e5ec571`)
- **Symptom**: After P0+P1 lazy-loading commit `908e01e`, the entire 「风格与导出」 (`TuningArrangement.qml`) tab collapsed into overlapping controls piled in the top-left corner.
- **Root Cause**: A string replacement script meant to move `Layout.fillWidth: true` off the wrapped root element accidentally stripped all 34 inner `Layout.fillWidth: true\n` lines, gluing their leading whitespace onto the following lines; existing tests only checked `isVisible()`, not actual rendered layout geometry.
- **Same-Family Sweep**: Audited stripped-indent `Layout.*` diffs across all 8 QML files touched by `908e01e` (`TuningArrangement.qml` was the only affected file); restored all 34 bindings and verified via 1440×900 offscreen screenshot.
- **Automated Guard / Invariant**: `ui.qml_loader_layout_integrity` in `docs/invariants.json`; `test_qml_no_stripped_layout_double_indent` in `tests/test_architecture_guards.py`; offscreen geometry non-overlap assertions in `tests/test_perf_p0p1_startup_and_nav.py`.

### PM-004 — i18n JSON CRLF line endings & orphaned keys after error-message retirement (`602c062`)
- **Symptom**: Remote `VWA CI` failed `test_i18n.py` after updating `assets/i18n/{en,ja}/tuning.json` on Windows (CRLF written by default `Path.write_text()`) and retiring an obsolete PBS error string in `vpr_adapter.py`.
- **Root Cause**: Python `Path.write_text()` on Windows defaults to CRLF (`\r\n`) unless `newline='\n'` is passed; removing a user-facing error message without pruning its i18n entry trips `audit_unused()`.
- **Same-Family Sweep**: Always pass `newline='\n'` when writing i18n JSON files and run `test_i18n.py` whenever adding/removing user-facing strings.
- **Automated Guard / Invariant**: `test_i18n_json_lf_and_postmortem_registry` in `tests/test_architecture_guards.py` (catches CRLF immediately inside `.\VWA.ps1 check --fast`).

### PM-005 — CI-L0 pure-Python isolation mismatches (`c38d322`, `f608f61`)
- **Symptom**: Pure-Python `--ci-l0` tests passed locally (where Qt6 and full repo root exist) but failed on GitHub Actions Linux runners due to top-level `PySide6` / `vwa.ui` imports or uncopied repo assets (`llms.txt`, `skills/`).
- **Root Cause**: Local runs inherit Qt6 runtime and workspace files; CI-L0 runs in an isolated sandbox without Qt6.
- **Same-Family Sweep**: Enforced `test_ci_l0_tests_have_no_top_level_qt_imports` in `tests/test_architecture_guards.py` and mirrored required static assets in `tests/isolation.py`.
- **Automated Guard / Invariant**: `tests/test_architecture_guards.py` (`test_ci_l0_tests_have_no_top_level_qt_imports`).

### PM-006 — Project format SSOT drift (`tlpx` missing / extra formats exported) (`1428a5c`, `8bc5e7b`)
- **Symptom**: Selecting `.tlpx` produced no `.tlpx` file, while selecting `.svp` unexpectedly emitted extra formats and leaked intermediate MIDI drafts.
- **Root Cause**: Multiple hardcoded format lists across `conversion_registry.py`, `project_io.py`, `project_state.py`, `task_contract.py`, and `PreparationPage.qml` drifted out of sync.
- **Same-Family Sweep**: Consolidated all 16 project formats onto `conversion_registry.FORMAT_SPECS` as SSOT and isolated intermediate MIDI drafts.
- **Automated Guard / Invariant**: `test_project_format_ssot_consistency` in `tests/test_architecture_guards.py`.
