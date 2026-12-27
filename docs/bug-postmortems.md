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
- **Automated Guard / Invariant**: `tuning.field_level_explicit_locks` in `docs/invariants.json`; `tests/test_tuning_review_and_diff.py` & `tests/test_ui_piano_roll_and_review.py`.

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

### PM-007 — Render QA `vocal_render_diff` ±5s alignment cap, bogus `1.0` manual correlation & missing input guardrails
- **Symptom**: Real-material E2E audit on no-intro cover audio (`-10.26s` offset) and full-mix float32 clipping (`+4.98 dBFS`) clamped auto-alignment at `-5.0s` (producing ~250¢ bogus errors), returned `offset_correlation: 1.0` even for wrong-sign manual offsets, and emitted zero warnings for clipped/full-mix inputs.
- **Root Cause**: `estimate_global_offset()` hardcoded `max_lag_s=5.0`; manual `global_offset_s` bypassed correlation computation and returned `1.0`; `analyze_vocal_render_diff()` lacked input-health checks.
- **Same-Family Sweep**: Widened default `max_lag_s=30.0`, added `_correlation_at_offset()` to compute true normalized correlation on manual offsets, and added `warnings` + `input_health` (`rendered_peak_dbfs`, `rendered_clipped_samples`, `low_alignment_confidence`, `suspected_full_mix`).
- **Automated Guard / Invariant**: `tests/test_e2e_audit_p0_root_causes.py` (`test_render_diff_handles_large_offset_manual_corr_and_input_health`).

### PM-008 — VSQX/VPR cumulative `split_note` crashes with `PHONEME_REBIND_REQUIRED` on hold `'-'`
- **Symptom**: Performing a second note edit after splitting a VOCALOID note threw `PHONEME_REBIND_REQUIRED`.
- **Root Cause**: `NoteEditEngine.run('add')` passed `lyric='-'` to `score_phoneme(lang, '-')` (which returns `''`) instead of assigning `'-'` directly as `tuning_score_edits._new_note()` does.
- **Same-Family Sweep**: Handled `lyric == '-'` directly as phoneme `'-'` and added anchor-note language fallback in `NoteEditEngine.run('add')`.
- **Automated Guard / Invariant**: `tests/test_e2e_audit_p0_root_causes.py` (`test_vsqx_add_hold_dash_note_succeeds`).

### PM-009 — Split-layout / Velopack `export_runtime()` missed `COMPONENTS_ROOT`
- **Symptom**: In split/Velopack layouts (`VWA_COMPONENTS_DIR`), `validate_dependencies()` passed while `exports` crashed after GPU transcription because `export_runtime()` only checked `root` and `root.parent`.
- **Root Cause**: `conversion_registry.export_runtime()` did not consult `resolve_layout_roots(root).components_root` like `runtime_deps.export_runtime_dir()`.
- **Same-Family Sweep**: Added `resolve_layout_roots(root).components_root / 'dependencies/export'` lookup to `conversion_registry.export_runtime()`.
- **Automated Guard / Invariant**: `tests/test_e2e_audit_p0_root_causes.py` (`test_export_runtime_discovers_components_root`).

### PM-010 — `Setup-AgentMCP.ps1` lacked UTF-8 BOM, picked Python-less source checkouts, and failed on new `-ExchangeRoot`
- **Symptom**: Running `Setup-AgentMCP.ps1` on Windows PowerShell 5.1 threw parse errors on Chinese strings without UTF-8 BOM, auto-detected source checkouts lacking embedded Python, and failed if `-ExchangeRoot` / `-JobsDir` did not yet exist.
- **Root Cause**: File saved as UTF-8 without BOM; `Find-VwaRoot` checked only `server.py`; `Get-Item` failed on non-existent directories.
- **Same-Family Sweep**: Saved `tools/Setup-AgentMCP.ps1` with UTF-8 BOM, required usable Python inside `Find-VwaRoot` (plus Velopack `current/` check), and auto-created missing `-ExchangeRoot`/`-JobsDir`.
- **Automated Guard / Invariant**: `tests/test_e2e_audit_p0_root_causes.py` (`test_setup_agent_mcp_ps1_has_utf8_bom_and_syntax_valid`).

### PM-011 — MCP contract mismatches (`--jobs-dir` leak, `partition_policy` Catch-22, silent `export_mixdown` unknown-key drop, missing op discovery)
- **Symptom**: Black-box MCP agents hit four blocking contract mismatches: `run_preparation` ignored `--jobs-dir`; `partition_policy` enum conflicted with `normalize_partition_policy()`; `export_mixdown` silently dropped `"instrumental"` while requiring 6 undocumented DSP keys; `song_ops` required a dummy `project` for `describe_capabilities` and omitted valid op names on invalid `edit_notes`/`edit_curves` ops.
- **Root Cause**: Schema definitions in `server.py` drifted from backend helpers (`pipeline.create_job`, `separation_artifacts`, `mixdown_request`, `song_edit_contract`, `mcp_runtime_tier`).
- **Same-Family Sweep**: Forwarded `parent=scope.jobs_dir` in `run_preparation`; added canonical+alias `partition_policy` normalization; added `normalize_mcp_mixdown_request()` rejecting unknown keys with hints and filling safe DSP defaults; made `project` optional for `describe_capabilities`; exposed `edit_note_ops` & `edit_curve_ops` in `capabilities()` and error messages.
- **Automated Guard / Invariant**: `tests/test_e2e_audit_p0_root_causes.py` (MCP contract tests) + `tests/test_mcp_contracts.py`.

### PM-012 — `inject_reference_to_score` crashed on pre-curved SVP & ignored short `expression_options` keys
- **Symptom**: Injecting reference vocal curves into an SVP that already had curves crashed with `UNREPRESENTABLE_CURVE: outside_interpolation_changed`, and short keys like `{"tension": true, "breathiness": true, "voicing": true}` wrote 0 timbre points.
- **Root Cause**: `score_vocal_injection.py` invoked `set_anchors` without clearing existing cubic lane points in the visible placement range first, and `requested_expression()` only checked `reference_*` keys.
- **Same-Family Sweep**: Prepended `clear_region(..., clear_mode='reveal_underlay')` per `(placement_id, channel)` before SVP `set_anchors` and added `_normalize_expression_options()` mapping short feature keys (`pitch`, `loudness`, `dynamics`, `tension`, `breathiness`, `voicing`, `mouthOpening`, `falsetto`) to canonical keys while preserving canonical key precedence.
- **Automated Guard / Invariant**: `tests/test_e2e_audit_p0_root_causes.py` (`test_inject_reference_on_precurved_svp_and_short_option_keys`).

### PM-013 — Mixdown lanes collapsed and the style library opened stale
- Flexible ruler sizing crowded the lane viewport. Lazy loading also bypassed the library refresh. Constrain the ruler, reserve lane space and refresh before opening either loader path.
- Guards in `test_perf_p0p1_startup_and_nav.py` check geometry and library contents. `test_i18n.py` covers the shorter track and render labels.

### PM-014 — Tempo aliases and false pitch splits
- A single autocorrelation lag favored a 4/3 alias. Check longer multiples and use regular onset intervals to resolve half tempo. Midpoint and hint-based splits mistook scoops for note changes. Require stable voiced regions, a real transition and distinct scale-aware targets. Keep energy-only reattacks reviewable.
- Guards in `test_audit_regressions.py` and `test_tuning_review_and_diff.py` cover competing lags, click trains, short steps and scoops.

### PM-015 — Preparation over-requested WORLD and transcribed backing bleed
- Project export alone triggered WORLD validation. Resolve expression options at job creation and component review. Check backing activity before scheduling transcription and publish empty tracks through the existing worker. Filter copyright and AI training notices before lyric alignment.
- Reference text still requires chunk assignment. Bundled `inference/pipeline/lyric_alignment.py` calls `batch_transcribe_asr` before `process_asr_to_phonemes` and TiFA. The preparation API has no verified per-chunk text input or coverage retry contract.
- Guards in `test_audit_regressions.py` and `test_manual_bpm.py` exercise tier selection, quiet stems, empty MIDI and native project timing.

### PM-016 — High confidence on a tiny score fragment
- Audio-side confidence could hide missing score regions. Count distinct score frames supported by aligned pitch across each track. Warn below 35% and block unattended publication below 10%.
- Guards in `test_audit_regressions.py` and `test_mcp_whitebox_workflows.py` cover thresholds and rejection before publication.

### PM-017 — `editable` curves emitted dense 5 ms walls and doubled pre-existing points
- **Root Cause**: `finalize_expression()` skipped `pitchDelta`, `curve_fit.py` computed `anchor_budget` without enforcing it, `score_vocal_injection.py` applied a uniform `0.015` tolerance across dB/MIDI-CC channels, and `arrange_phrase_styles` stacked on top of existing curves.
- **Fix & Guard**: Unified unit-aware editable tolerances & hard budget enforcement across `curve_fit.py`, `tuning_expression_helpers.py`, `score_vocal_injection.py`, and `arrange_phrase_styles` (replacing styled spans + returning `curve_summary`), plus added `decimate_curve` across all curve codecs. Guarded by `tests/test_audit_regressions.py`.

### PM-018 — Repeated 2–3 minute reference analysis stalls across Preview → Distill → Export
- **Root Cause**: `setStudioReference`, `learn_phrases`, and `exportStudioProject` re-ran full-song RMVPE/loudness/WORLD analysis independently without sharing a cache or slicing selected phrase spans.
- **Fix & Guard**: Added `reference_analysis()` ContextVar + in-process LRU + job disk cache (`tuning/.ref_analysis_cache/`) across `vocal_analyzer.py` / `vocal_timbre.py` and span-cropped `phrase_recording()` in `style_authoring.py` (avoiding circular imports with `tuning_sources.py`). Guarded by `tests/test_audit_regressions.py` and `test_circular_import_ratchet`.

### PM-019 — Render QA adjacent-phrase syllable leaks, raw channel prefix, and overwriting reports
- **Root Cause**: Fallback phrase note filtering used `start - 0.02 <= n.start < end + 0.02` (leaking neighboring boundary notes), advice prepended raw `pitchDelta · `, and `diff_rendered_vocal` always overwrote `tuning/render_diff_report.json`.
- **Fix & Guard**: Switched fallback note ownership to midpoint containment, routed pitch prefixes through `_channel_label()` (preserving host tokens like `PIT`), tuned alert thresholds, and accepted scoped relative paths in `save_report`. Guarded by `tests/test_audit_regressions.py`.

### PM-020 — Hot `+5 dBFS` float32 mixdowns exceeded `-1.0 dBTP` inter-sample peak & MCP state omitted tracks
- **Root Cause**: Sample-peak `-1.0 dBFS` limiting allowed inter-sample peaks up to `-0.2 dBTP`, and MCP `export_mixdown` only persisted `last_export_path` without track metadata.
- **Fix & Guard**: Added 4× polyphase oversampled `_guard_true_peak()` in `mixdown_export.py` and `mixdown_export_state()` sync in `mixdown_request.py`/`server.py` (keeping `src/vwa/mcp/*.py <= 500` lines). Guarded by `tests/test_audit_regressions.py`.

### PM-021 — Score inspection and edits disagreed about native data

Inspection projected only selected SVP channels and repeated field lists. The note writer
treated misspellings like known host limitations and converted seconds without placement
offsets. Use native anchors, validate against the shared field registry and convert both
ends with the tempo map. Wave 3 tests cover summaries, audit proposals and edit round trips.

### PM-022 — Desktop selection and preparation receipts lost execution context

Checkout identity gated desktop tools, saved stage state obscured skips, and style writes
ignored job isolation. Match the bundled executable, report actual pipeline decisions and
share the scoped library resolver. Wave 3 tests cover cross-tree discovery, stem scope,
resume receipts and library selection.

### PM-023 — Agent-exported host projects lacked voicebank bindings and portable audio refs
- **Root Cause**: Exported SVP/USTX projects had empty voicebank/singer bindings, VSQX/VPR carried auto-filled default placeholders (`Tianyi_CHN`, `Luo_Tianyi_Wan`), and ACEP/SVP/USTX could carry absolute or silent instrumental paths, leaving no honest final readiness gate before handoff.
- **Fix & Guard**: Added `src/vwa/state/host_finalizer.py` and `song_ops(action="finalize_host_project")` (registered in `WHITEBOX_ACTIONS`, `tools/build_vwa_mcp_wheel.py`, and all 4 MCP docs) to validate voicebank bindings, audio portability/silence, curve density, and unresolved high reviews, support voicebank binding + relative `package_dir` bundling, and honestly emit `host_ready: false` with exact blockers whenever any prerequisite is unmet. Guarded by `tests/test_host_finalization.py`, `tests/test_mcp_song_ops_host_finalizer.py`, and `tests/test_mcp_whitebox_workflows.py`.

### PM-024 — Merged single-vocal mode allowed `duality_karaoke` harmony refinement and crashed at `pipeline.py:83`
- **Root Cause**: `PreparationPage.qml` kept the 3rd tier (`和声精修` / `duality_karaoke`) selectable under `voice_mode='single'`, `PreparationDraft.edit()` did not normalize `duality_karaoke -> duality` when switching to `single`, and `preparation_recommendation.py` recommended `duality_karaoke` even under `single`, causing `_job_arguments()` to pass `single_separator='duality_karaoke'` into `pipeline.py:83` (`ValueError`).
- **Fix & Guard**: Normalized `single + duality_karaoke -> duality` in `PreparationDraft.edit()`, `_job_arguments()`, and `preparation_recommendation.py`, preserved `single_separator` in `with_options()`, and switched `PreparationPage.qml` single-vocal separation tiers to 2 clear options (`内置轻量` / `高质分离（推荐）`). Guarded by `tests/test_preparation_ux.py`.

### PM-025 — `ResultsPage` top-of-panel `NegotiationReceiptCard` cluttered history view with raw debug sampling counts
- **Root Cause**: `NegotiationReceiptCard.qml` sat above metadata, actions, and files in `ResultsPage.qml` with a centered header button, always-visible curve control-point counts (`174212 → 174212`), and raw `建议采样点 24080` proposal dumps, pushing core files off-screen while stacking action buttons vertically.
- **Fix & Guard**: Consolidated `ResultsPage.qml` header metadata + unified single action bar so files appear immediately above the fold; moved `NegotiationReceiptCard` below file groups inside `detailScroll`, left-aligned its single-row summary header (`参数写入摘要`), hid raw `proposals` by default (`showProposals: false`), and added deduplicated `summary`/`curve_summary` in `negotiation_summary.py`. Guarded by `tests/test_preparation_ux.py` and `tests/test_ui_user_journeys.py`.

### PM-026 — Editing parameters on `PreparationPage` after completion hid the re-run CTA
- **Root Cause**: `startPreparation` used `visible: !page.busy && !page.done`, and `setPreparationField()` / `setPreparationExportFormat()` did not track draft modification after completion, stranding users on the `done` bar with no way to re-prepare using updated settings without removing and re-adding the song.
- **Fix & Guard**: Recorded `completed_draft_revision` in `quick_bridge_preparation.py`, exposed `redoPreparation()` (reusing downloaded source/cache via `reprocess`), surfaced a primary `以当前设置重新准备` CTA whenever `draftChangedAfterDone` is true, and added a permanent redo entry in the `更多` menu. Guarded by `tests/test_preparation_ux.py`.

### PM-027 — `PreparationPage` bottom completion bar wrapped into two rows
- **Root Cause**: `preparationDoneActions` used a wrapping `Flow` inside a clamped `RowLayout`, so 5 verbose buttons wrapped onto two lines at 1280–1440px widths.
- **Fix & Guard**: Replaced `Flow` with a strictly single-row `RowLayout` and concise button labels (with full tooltips), guaranteeing single-row alignment across desktop widths. Guarded by `tests/test_preparation_ux.py`.

### PM-028 — `PreparationPage` project formats section poked 12px left after lazy `Loader` refactor
- **Root Cause**: Wrapping `preparationProjectFormats` in `Loader` left `Layout.leftMargin: 12` on the `sourceComponent` root `ColumnLayout`, which Qt Quick Layouts ignores because `Layout.*` attached properties only apply to the direct child (`Loader`).
- **Fix & Guard**: Moved `Layout.*Margin` onto the outer `Loader` and added permanent static guard `test_no_qml_loader_inner_layout_margins()` in `tests/test_architecture_guards.py` scanning all `src/quick_ui/**/*.qml`.

### PM-029 — Modal dialogs buried `UiToastStack` behind the scrim and failed silently on confirm
- **Root Cause**: `UiToastStack` sat in `ApplicationWindow.contentItem` (`z: 95`) underneath `Overlay.overlay`, so toasts fired while modal dialogs were open appeared dimmed and unclickable behind the modal backdrop. Meanwhile `ResultsPage` cleanup/rename dialogs lacked inline error banners and `page.busy` omitted `workBusy`, causing confirm buttons to silently `return False` while keeping modals frozen open.
- **Fix & Guard**: Parented `UiToastStack` to `Overlay.overlay` (`z: 10000`, extended alert duration to 4.6s), synced `workBusy` in `ResultsPage.page.busy`, added `preflightClear()` and inline error banners + skip-blocked action to cleanup/rename/import/framePicker dialogs, and guarded `Dialog.Ok` inputs in Chorus/Mixdown/Settings. Guarded by `tests/test_ux_contradictions_p0_p2.py`.

### PM-030 — `_start_task_mutation` never cleared `self._notice`, leaving a permanent green-dot `"正在…"` island bar
- **Root Cause**: `QuickBridge._start_task_mutation` set `self._notice = message` (a `"正在…"` string) and never cleared it on completion/cancel, while `Main.qml`'s `issueRow` popped up whenever `!operationCount && !!shellNotice` with a green dot and `"本机诊断"` button. Similar stuck `"正在…"` states existed in `quick_render_diff.py`, `quick_tuning_phrases.py`, and `quick_tuning_studio.py`.
- **Fix & Guard**: Cleared `self._notice` inside `_start_task_mutation.complete()` and start failure, restricted `issueRow` diagnostics button & red/green tone strictly to error notices, converted routine success notices to toasts, and cleared panel-local `"正在…"` strings on cancel/error/busy. Guarded by `tests/test_ux_contradictions_p0_p2.py`.

### PM-031 — Idle visited panels permanently blocked project deletion with no unload path
- **Root Cause**: `_task_reference_groups()` treated passively loaded idle Mixdown/Tuning/Delivery/Chorus panels as hard delete blockers even when nothing was playing, running, or unsaved, and none of those panels exposed an unload action.
- **Fix & Guard**: Added `hard_only=True` separation in `task_reference_groups()` (blocking only active/playing/dirty operations) plus `_release_idle_references(jobs)` before permanent deletion to cleanly release idle panel references and file handles, while pruning `ResultsPage` bulk `checked` selection across filter changes. Guarded by `tests/test_ux_contradictions_p0_p2.py`.

### PM-032 — `"保存并退出"` discarded unsaved edits on save failure and crash-draft discard lacked confirmation
- **Root Cause**: Exit dialogs set `discardChorusOnExit = true` before `safeSaveAndClose()`, and `safeSaveAndClose()` ignored `_save_all_and_flush()`'s failure return value and emitted `closeReady` anyway; `RecoveryBanner` also permanently deleted unsaved crash drafts on one click.
- **Fix & Guard**: Made `safeSaveAndClose()` return `bool` and abort window close with an error toast when saving fails, gated `discardChorusOnExit` on its `true` return, and added a confirmation dialog in `RecoveryBanner.qml`. Guarded by `tests/test_ux_contradictions_p0_p2.py`.

### PM-033 — `vwa-mcp` wheel missed transitive imports (`process_control`, `artifact_cache`, `workflow`, `multi_file_commit`) and imported `ctypes.wintypes` unconditionally
- **Root Cause**: `tools/build_vwa_mcp_wheel.py` staged `worker_runner`, `project_convert_service`, `export_receipts`, `project_exports`, and `vocal_partition` without staging their direct imports, and `process_control.py` imported `ctypes.wintypes` at top level (breaking Linux/macOS wheel imports). Existing smoke tests only exercised `inspect_tuning`/`edit_notes`/`arrange_phrase_styles` and never verified importing all staged modules in isolation.
- **Fix & Guard**: Guarded `ctypes.wintypes` inside `_job_kernel32()`, added all missing top-level and lazy wheel modules to `build_vwa_mcp_wheel.py`, added `SERVER_INFO['version']` parity checks to `publish-vwa-mcp.yml` and `test_vwa_mcp_package.py`, and added `test_wheel_staged_modules_import_in_isolation()` importing every `.py` module inside a clean `python -I` subprocess.

### PM-034 — `finalize_host_project` cross-host conversion read wrong result key (`'output'`) and static `UNRESOLVED_HIGH_REVIEWS` could never clear
- **Root Cause**: `convert_project_file()` returns `{'outputs': [{'path': ...}]}`, whereas `host_finalizer.py` read `conv.get('output')`, causing every `target_host != source_format` call to fail and resolving relative audio against the temp conversion dir instead of the original score dir. Additionally `_load_high_reviews()` only read static `midi/report.json` flags that no workflow ever rewrote, leaving `host_ready=False` forever on real songs; VSQX regex patching also interpolated raw replacement strings and overwrote multi-voice tables.
- **Fix & Guard**: Added `mcp_runtime_tier.require(..., 'convert_score_project')`, read `conv['outputs'][0]['path']`, resolved relative audio against original `snap.path`, reconciled static high-severity review items against tuning draft resolutions and live score remediation, switched VSQX patching to lambda-safe multi-voice/per-`wavPart` edits, enabled `dry_run=True` patch simulation, and enforced non-overwriting audio copy + full rollback. Guarded by `tests/test_host_finalization.py`.

### PM-035 — Idle release called nonexistent panel methods, hard locks missed active Chorus/Tuning/Delivery state, and `safeSaveAndClose` swallowed sub-panel save errors
- **Root Cause**: `_release_idle_references()` invoked nonexistent `mixdown.clearTracks()` / `tuning.clearProject()`, `deleteSelectedTask()` bypassed idle release, `QuickHistory.clear()` released panels before checking cross-song references, `hard_only=True` checked nonexistent `chorus.playing` while missing `tuning._dirty`/review playback and `delivery.pending`, and `QuickRecoveryBridge.flush_all()` / `QuickDelivery.flush()` / `QuickTuning._flush_draft()` returned `None`/`True` on failure.
- **Fix & Guard**: Implemented real `clearTracks()` / `clearProject()` release methods, unified hard-lock checks, moved cross-song reference verification into `preflightClear()`, propagated real `bool` save outcomes through `flush_all()` / `flush()` / `_flush_draft()` / `_save_all_and_flush()` (with `'success'` toast kind), and replaced string-only checks with runtime tests in `tests/test_ux_contradictions_p0_p2.py`.

### PM-036 — Chorus `Ctrl+S` threw `Insufficient arguments` and `RecoveryBanner` raced `songs.apply_to_page()` to wipe restored mixdown drafts
- **Root Cause**: `QuickChorus.saveProject` only declared `@Slot(QUrl)` while `ChorusPage.qml` invoked 0-arg `saveProject()` on `Ctrl+S`; `RecoveryBanner.qml` called unguarded `controller.navigate("audio_mixdown")` (queuing `songs.apply_to_page` on the next tick) before synchronously restoring and deleting the mixdown crash draft.
- **Fix & Guard**: Added `@Slot()` overload on `QuickChorus.saveProject`, moved zero-race `navigate(..., skip_song_apply=True)` + busy guards inside `QuickRecoveryBridge.restoreChorusDraft()` / `restoreMixdownDraft()`, and added `QMetaObject` signature + runtime recovery tests in `tests/test_ux_contradictions_p0_p2.py`.

### PM-037 — Lazy-loaded panels made startup `RecoveryBanner` restore a no-op, and `data_migration` wiped legacy `jobs/` roots
- **Root Cause**: `QuickBridge` lazily instantiates `_chorus`/`_mixdown`, leaving `QuickRecoveryBridge._chorus`/`_mixdown` as `None` on startup until the page is visited; `migrate_legacy_data()` updated nested `network_storage.*` while leaving stale flat aliases (`registered_job_roots=[]`, `output_directory=''`) intact, which `save_config_changes()` (`_canonical(..., override_flat=True)`) overwrote back to empty.
- **Fix & Guard**: Triggered lazy panel initialization (`getattr(bridge, 'chorus'|'mixdown')`) inside `restoreChorusDraft()`/`restoreMixdownDraft()`, kept flat/nested config keys synchronized during legacy migration, and added runtime regression tests in `tests/test_ux_contradictions_p0_p2.py`.

### PM-038 — Cross-thread JIZURA `QTimer.singleShot(0, fn)` callbacks dropped silently and `project_io.library()` poisoned `APPDATA`/`LOCALAPPDATA`
- **Root Cause**: `QuickDelivery._on_jizura_*_saved()` ran on `ThreadingHTTPServer`'s Python thread (no Qt event loop) and omitted the `QObject` receiver argument in `QTimer.singleShot(0, _apply)`; `project_io.library()` mutated `os.environ['APPDATA']`/`LOCALAPPDATA` permanently in-process, breaking TuneLab discovery and subprocess env inheritance.
- **Fix & Guard**: Passed `self` as QObject receiver (`QTimer.singleShot(0, self, _apply)`) with song-ownership check, scoped `APPDATA`/`LOCALAPPDATA` temporarily with `try/finally` restoration inside `project_io.library()`, and added regression assertions in `tests/test_ux_contradictions_p0_p2.py`.

### PM-039 — `host_finalizer` ignored `item['category']`, `QuickTuning.clearProject()` leaked `QFileSystemWatcher`, and `QuickMixdown.clearTracks()` suppressed UI signals
- **Root Cause**: Real `report.json` stores `'ghost_note'`/`'octave_or_pitch'` in `category` while `reason` holds Chinese text; `load_song_project('', '')` skipped `_watch_editor()`, leaving directory handles open on Windows; `clearTracks()` mutated `_tracks`/`_bands` prior to `_recompute_and_emit()`, suppressing diff signals; `updater.pending_update()` passed `APP_ROOT` instead of `DATA_ROOT` to `velopack_bridge`.
- **Fix & Guard**: Checked `category` + `voice` scoping in `host_finalizer.py`, invoked `_watch_editor()` on unload, let `_recompute_and_emit()` emit track/band/alignment changes in `clearTracks()`, resolved `DATA_ROOT` + stale-version pruning in `pending_update()`, and cached cross-song refs in `preflightClear()`.

### PM-040 — Function-level Qt imports bypassed `--ci-l0` guard and `verify_qml_bindings` missed 21 QML controllers
- **Root Cause**: `test_ci_l0_tests_have_no_top_level_qt_imports()` only inspected module `tree.body`, allowing unguarded Qt imports inside `l0_shared` test methods; `verify_qml_bindings.py` only mapped 11 QML pages, hiding broken `controller.*` bindings in secondary dialogs/banners.
- **Fix & Guard**: Upgraded `test_architecture_guards.py` to walk unguarded function-level Qt imports across all `l0_shared` tests, expanded `verify_qml_bindings.py` to 32 QML files (665 controller refs), centralized facade/MCP caps in `test_architecture_guards.py`, and ran installed-wheel all-module imports in `test_vwa_mcp_package.py --installed`.

### PM-041 — v4.2.0 default `editable` curve fit flattened subtle `voicing` curves (`exit_code=1` in `phase=exports`), diagnostic bundle missed `project.vwa.json`, and `recommendationDialog` threw `ReferenceError` on apply
- **Root Cause**: Switching `DEFAULT_OPTIONS['expression_density']` from `'dense'` to `'editable'` in v4.2.0 fed `vocal_timbre` curves (where `voicing` is marked `'applied'` down to `0.003` excursion and peaks near `<= 0.04` at default `strength=0.6`) into `fit_editable_curve(..., enforce_budget=True)` with fixed `EDITABLE_TOLERANCES['voicing'] = 0.04`, collapsing valid 24k-point curves into 2-point flat neutral lines that immediately failed `curve_statistics(..., require_variation=True)` in `legacy_export() -> primary_report()`. Meanwhile, excessive neutral rest-gap `protected_times` in `finalize_expression()` could also fill 100% of `budget` before heap fitting started. Simultaneously, `operation_diagnostics._read_job_status_doc()` checked misspelled `'vwa-project.json'` instead of `project_state.PROJECT_FILE` (`'project.vwa.json'`), dropping `last-failed-job/status.json` and `exports.log` tracebacks from user diagnostic ZIPs; and `PreparationPage.qml` `Repeater` delegates referenced `recommendationDialog.close()` after `applyRecommendationCard()` triggered delegate destruction.
- **Fix & Guard**: Calibrated `EDITABLE_TOLERANCES['voicing'] = 0.015`, added amplitude-relative tolerance capping (`min(peak, max(1e-5, ptp * 0.35))`), non-flat salient extremum preservation, and 50% heap-budget reservation in `curve_fit.py`; restricted rest-gap shoulders in `tuning_expression_helpers.py` to varying boundaries and serialized integer blicks via `_serialized_position()`. Updated `operation_diagnostics.py` to read `'project.vwa.json'` first (with legacy fallbacks) and captured `recommendationDialogLoader.item` before mutating actions in `PreparationPage.qml`. Guarded by subtle-curve + guard-starvation tests in `tests/test_tuning_whitebox_core.py`, `project.vwa.json` bundle tests in `tests/test_operation_diagnostics.py`, and real dual-voice SVP (`sv1_compat` + `sv2_native`) export verification.

### PM-042 — Trailing semicolon after inline QML object binding broke `ChorusPitchLane.qml` / `ChorusPage.qml` in Qt 6.10
- **Root Cause**: `ChorusPitchLane.qml:204-206` wrote single-line `UiTextField { ...; validator: DoubleValidator { ... }; onTextChanged: precise.syncOk() }`. In Qt 6 QML grammar, an inline object property assignment (`prop: Type { ... }`) cannot be followed by a semicolon `;` on the same line, causing `Unexpected token ';'` and making `ChorusPitchLane` / `ChorusPage` fail to load at runtime. Headless CI had no QML syntax check for this pattern.
- **Fix & Guard**: Split the three `UiTextField` declarations into multi-line bindings in `src/quick_ui/ChorusPitchLane.qml`, added a static inline-object semicolon syntax guard to `tools/verify_qml_bindings.py` across all `.qml` files (runs on headless CI and `VWA.ps1 check`), and verified full offscreen lazy-route navigation in `tests/test_perf_p0p1_startup_and_nav.py`.

### PM-042 — Legacy ModelScope channel manifest stayed at v4.0.0-beta.5
- The release job uploaded only `channels/channels.json` and checked that path against GitHub. The public root `channels.json` retained a beta-only manifest after the stable release.
- Restored the root copy from the verified v4.2.0 manifest. The orchestrator stages both paths together and compares each public copy and GitHub against the local release bytes. Tests in `test_updater_velopack_and_hotfix.py` cover upload paths and independent endpoint drift.

### PM-043 — Core edition preparation preflight omitted `game`/`uvr_inst`, misclassified missing-component errors, and leaked raw paths in `dependency-quick-check.json`
- **Root Cause**: `QuickBridge.componentTaskPlan` checked `ffmpeg`, `rmvpe`, `export_engine`, `tifa`, `romaji_asr`, and `kashi_g2p` for preparation tasks, but omitted `game` (`GAME-1.0.3-medium-onnx`, MIDI extraction) and `uvr_inst` (`UVR-MDX-NET-Inst_HQ_3.onnx` for built-in separation). On Core installs where users installed `builtin` + `chinese` + `rmvpe`, preparation reported ready and immediately crashed at 0.11s inside `pipeline.py`'s `validate_dependencies()`. Furthermore, `check_dependencies.missing_guidance()` emitted `"同时缺少：MIDI 提取。运行库与模型可在配套文件中恢复。"` even for a single missing item, which neither `error_recovery.explain()` (missing-component rule) nor `operation_diagnostics.failure_fields()` matched, degrading the failure into generic `"处理未完成"` / `code=unexpected` with no one-click recovery; `operation_diagnostics._COMPONENTS` omitted core repair IDs, `NativeOutputError` logged as `unexpected`, and `export_diagnostic_bundle()` serialized `dependency-quick-check.json` `file`/`reason` fields without `redact_diagnostic_text()`.
- **Fix & Guard**: Added `game`, `uvr_inst` (when using built-in separator), and injection `rmvpe` to `QuickBridge.componentTaskPlan` (suppressing redundant `builtin` when only `uvr_inst` is missing), added `@Slot() installMissingPreparationComponents()` to sequentially install all missing core/optional components via ModelScope, upgraded `PreparationPage.qml`'s `missingComponentDialog` and failed action bar (`preparationFixComponents`) for dynamic multi-component one-click install, fixed `check_dependencies.missing_guidance()` phrasing and `error_recovery.explain()` + `operation_diagnostics.failure_fields()` classification (`dependency`/`device` + full core `_COMPONENTS`), and redacted `dependency-quick-check.json` paths. Guarded by regression tests in `tests/test_operation_diagnostics.py` and `tests/test_ux_contradictions_p0_p2.py`.

### PM-044 — Portable (`flat`) installs under `Program Files`/`AppData`/`%TEMP%` generated self-rejecting default jobs roots, `PreparationPage.qml` swallowed pre-job error messages, and `replace_verified_tree` lacked Windows lock retries (`VWA-20261227-B65BB7`)
- **Root Cause**: `resolve_layout_roots()` only redirected `default_jobs_root` to `Documents/VWA/jobs` for `velopack_installed` and `split` (AppData), leaving `flat` and `velopack_portable` installs extracted under `Program Files`, `ProgramData`, or `AppData\Local\Temp` (e.g., launching directly from an archive tool) pointing at a `<root>/jobs` path that `validate_job_root()` immediately rejected with `ValueError` at `pipeline.py -> common.py`. Worse, `run_preparation()` called `create_from_draft()` outside its `try/except`, so `quick_bridge_preparation.py` populated only `task['message']` without `recovery_message`, and `PreparationPage.qml` read only `page.task.recovery_message`, hiding the actual error behind generic `"准备未完成"` and causing users to retry dozens of times. Separately, `optional_components.replace_verified_tree()` called `stage.replace(destination)` without retrying transient Windows `PermissionError` (`WinError 5/32/33`) right after subprocess DLL probes (e.g. `ort_webgpu_runtime` / `duality_kara2`).
- **Fix & Guard**: Added `_is_unsafe_default_jobs_root()` in `src/vwa/__init__.py` to auto-redirect unsafe `flat`/`velopack_portable` default jobs roots to `Documents/VWA/jobs`; added `'output_directory'` recovery classification in `error_recovery.py`, wired `explain()` into `quick_bridge_preparation.py`'s failure handler, surfaced `page.task.message` fallback and a one-click `preparationFixOutputDir` button in `PreparationPage.qml`, and added bounded `_replace_tree_with_retry()` / retry cleanup in `optional_components.py`. Guarded by tests in `tests/test_storage_paths_and_recovery.py` and `tests/test_operation_diagnostics.py`.

### PM-045 — Mixdown preview `_force_stop()` permanently poisoned `_closing=True`, WASAPI init lacked fallback/stall tolerance, and `_player_error()` collapsed all failures into opaque `RuntimeError / unexpected` (`VWA-20261227-2B001A`)
- **Root Cause**: `ResidentProcessClient._force_stop()` (invoked when `start()` timed out at `8.0s` on cold Defender/HDD scans) permanently set `self._closing = True`, bricking every subsequent play attempt in the session with `ServiceUnavailable('常驻试听进程正在关闭')`. Simultaneously, `open` timeout was `15.0s`, WASAPI initialization did not fall back from stale `device_index` or `512`-frame low-latency periods to system default / `2048`-frame periods, and the `2.0s` callback watchdog did not reset after open/seek/pause and was absent from `_RECOVERABLE_KEYWORDS`. Finally, `RealtimePreviewPlayerCore` discarded `error_type`/`phase`/`returncode`/`stderr_tail` and `QuickMixdown._player_error()` wrapped every error in bare `RuntimeError(str(message))`, which `operation_diagnostics.failure_fields()` logged as opaque `code=unexpected`, while `MixdownPage.qml` hid `view.message` outside the EQ tab.
- **Fix & Guard**: Fixed `_force_stop()` to suppress only the aborted process without setting `_closing = True`, raised `startup_timeout` to `20.0s` and open timeout to `45.0s`, added shared `open_wasapi_output()` fallback (configured device -> system default -> `2048`-frame period) across Mixdown/Chorus/Settings, reset `callback_at` across open/pause/seek and added `'stopped responding'`/`'ma_device_init'` to `_RECOVERABLE_KEYWORDS`, preserved `last_error_info` through `RealtimePreviewPlayerCore` -> `QuickMixdown._player_error()` -> `QuickBridge.report_problem()`, expanded `failure_fields()` audio/worker classification, and added `mixdownErrorBanner` to `MixdownPage.qml` with full en/ja i18n. Guarded by tests in `tests/test_mixdown_sources_transport.py`, `tests/test_mixdown_realtime_core.py`, and `tests/test_operation_diagnostics.py`.

### PM-046 — `testAudioOutput()` omitted `seek(0, epoch=1)` causing 100% `NativeOutputError`, and `QuickChorus.playPianoNote()` referenced nonexistent `self._playing` (`VWA-20261227-A571F4`)
- **Root Cause**: `vwa_output_create_for_device` initializes `output->epoch = 0`, whereas `quick_support.py:testAudioOutput()` called `output.write(samples)` (default `epoch=1`, silently rejected returning `0`) followed by `output.mark_end(..., epoch=1)`, throwing `NativeOutputError` (`VWA_OUTPUT_ERR_STALE_EPOCH`) on every Windows machine with `vwa_native_output.dll`. Simultaneously, diagnostic logs revealed `quick_chorus_edits.py:playPianoNote()` checked `self._playing` instead of `self._intent`, throwing `AttributeError` whenever dragging/nudging notes in Chorus.
- **Fix & Guard**: Seek to `epoch=1` and verify full frame acceptance in `testAudioOutput()`, replace `self._playing` with `self._intent` in `quick_chorus_edits.py`, add configurable buffer profiles + optional WASAPI Exclusive Mode with automatic shared fallback (`VWA-20261227-C92F32`), skip `IAudioClient::GetCurrentPadding` / extra `IAudioClock` COM refs in `VWA_OUTPUT_SHARE_EXCLUSIVE` (preventing driver-level `0xC0000005` access violation on exclusive `ma_device_stop()`), and immediately release open Chorus/Mixdown WASAPI sessions via `QuickBridge.reset_audio_output_sessions()` whenever audio output device/buffer/exclusive settings change. Guarded by `tests/test_ui_piano_roll_and_review.py`, `tests/test_mixdown_native_output.py`, `tests/test_mixdown_sources_transport.py`, and invariant `audio.native_output_epoch`.

### PM-047 — `TuningTimeline.qml` `viewportWheel()` intercepted `Alt+Wheel`, making `zoomPitch()` unreachable dead code (`VWA-20261227-C148E1`)
- **Root Cause**: `TuningTimeline.qml:viewportWheel()` consumed all wheel events from `scoreMouse` and the piano gutter and routed `Alt+Wheel` to `movePitch()` instead of `zoomPitch()`, preventing `CoreTimelineCanvas.pitchZoomRequested` from firing while piano-gutter plain wheel panned horizontally; neither `TuningTimeline` nor `ChorusPitchLane` exposed visible vertical zoom buttons.
- **Fix & Guard**: Routed `Alt+Wheel` to `zoomPitch()`, restored piano-gutter wheel pitch scrolling (`Shift+Wheel` on canvas) and double-click reset, added compact corner vertical zoom buttons (`-` / `·` / `+`) to both `TuningTimeline.qml` and `ChorusPitchLane.qml`, and cleared stale failure metadata when switching feedback category to `feature`. Guarded by real Qt wheel/click tests in `tests/test_ui_piano_roll_and_review.py`, `tests/test_tuning_interop.py`, and `tests/test_feedback_v2_client.py`.

### PM-048 — MIDI-only (and non-`TUNING_SUFFIXES`) dual-track jobs silently handed single-track `midi/lead/lead.ustx` (`Track1`) to Tuning, dropping harmony and causing 60/60 `声部未匹配` (`VWA-20261227-E6F04C`)
- **Root Cause**: `TUNING_SUFFIXES` excludes `.mid` (and `musicxml`/`tlpx`/`ust`/`ds`/`svip`/`ccs`/`dspx`). When users selected only MIDI in dual-track mode, `exports/voices.mid` was filtered out of `quick_media_handoff.studio_targets()`, leaving the internal single-voice intermediate `midi/lead/lead.ustx` (named `Track1`) as `targets['tuning'][0]` without `prepared_reference_handoff` bindings. All `backing` review items then failed track matching (`声部未匹配`), `quick_tuning_review._review_item_row()` overwrote `reason` with `block_reason` causing `TuningPage.qml` to display the error twice, and `pipeline.py` truncated combined review items at 60 without per-voice quotas so noisy backing starved lead.
- **Fix & Guard**: Added pure-Python `ustx_adapter.rename_default_track()` and `merge_voice_ustx()` to generate `midi/voices.ustx` (`主唱` + `和声`) during dual-track MIDI merge, indexed it in `task_contract.index_stage()`, added lazy legacy auto-heal `pipeline.ensure_merged_review_ustx()` (invoked on MIDI cache-hit, `_open_prepared('tuning')`, and `quick_bridge_tasks.rebuildSelectedTaskArtifacts()`), prioritized `exports/voices.* -> midi/voices.ustx` while excluding single-voice intermediates in `studio_targets()`, wired `midi/voices.ustx` into `tuning_workflow.prepared_reference_handoff()` and `job_projects()`, balanced dual-track review quotas via `midi_io.merge_voice_review_items()`, and preserved original review `reason` separately from `fixBlockReason` in `quick_tuning_review.py` + `TuningPage.qml`. Guarded by `tests/test_tuning_tone_review.py`.

### PM-049 — Stacked Quick dialogs and shortcuts behind modal overlays

Independent dialogs owned their scrims and opened successors before exit animations completed. Manual feedback, reference ranges and preset confirmations could stack, while shortcuts and navigation ignored the active overlay. UiDialog now registers visibility with VwaTheme and defers handoffs until closed. Range and preset edits stay inline. The same lifecycle covers Spotlight, Diagnostics and Preparation. `tests/test_ui_modal_and_atom_guards.py` checks ownership, keyboard gating, route cleanup and the manual-to-feedback transition.

### PM-050 — Page-nested `UiDialog` binding `ShaderEffectSource` to ancestor `shellBackdropProxy` during async `PageLoader` incubation & legacy updater directory allowlist

- **Symptom**: (1) Placing extracted shell QML files in a new `src/quick_ui/shell/` subdirectory failed `tools/update_apply.py:_QUICK_UI_RE` (which would break in-place updates for already-shipped v4.2.0–v4.2.4 clients). (2) Binding `UiDialog.qml`'s `background: UiGlassSurface` unconditionally to singleton `VwaTheme.backdropSource` (`shellBackdropProxy`) caused deterministic `0xC0000005` access violations in `test_qml_loader_and_dialog_matrix.py` when `shellLoader_chorus` asynchronously incubated `ChorusPage.qml` (a descendant of `shellBackdropProxy` containing 6 page-nested `UiDialog`s).
- **Fix & Guard**: (1) Extracted shell components live directly in `src/quick_ui/` (matching `GlobalDropOverlay.qml`, `DiagnosticsDialog.qml`, `FeedbackDialog.qml`, and legacy `_QUICK_UI_RE`), keeping `src/quick_ui/core/` strictly acyclic for leaf atoms/molecules. (2) Keep `UiDialog.qml` free of default `VwaTheme.backdropSource` binding so page-nested modals incubated inside `shellBackdropProxy` never reference their ancestor in `ShaderEffectSource`; only top-level shell overlays outside `shellBackdropProxy` (`SongHubPopover`, `StagePeekPopover`, `SpotlightPalette`, `ShellActivityIsland`) bind `backdropSource` when visible/opened. Guarded by `tests/test_ui_modal_and_atom_guards.py` and `packaging.inplace_updater_quick_ui_path_compat` in `docs/invariants.json`.

### PM-051 — Overlay Popover dismissal/reposition, unblurred glass modal bleed-through, and dark-mode `warningInk` misuse

- **Symptom**: Full-suite and D3D11 visual audit of Wave U0–U2 uncovered: (1) `SongHubPopover` used `Popup.CloseOnPressOutsideParent` while parented to full-window `Overlay.overlay`, making outside clicks inside the window unable to close it; (2) `StagePeekPopover` reopened on release when clicking the same pipeline node to close and lacked resize/compact repositioning; (3) `Main.qml:confirmExit()` armed `pendingExitConfirmation` even when only a `pageScoped: false` shell dialog was open, causing an unexpected delayed close when that dialog was later dismissed/cancelled; (4) `UiSurface` Path B (glass without Gaussian `blurSource`) used 0.68 alpha, letting crisp underlying page text bleed through `FeedbackDialog`/`DiagnosticsDialog`; (5) four dark-background warning labels used `warningInk` (`#1d1404`, intended only for solid yellow `warningFill` badges/buttons) instead of `warning`.
- **Fix & Guard**: Switched `SongHubPopover` to `CloseOnPressOutside` with resize/compact/height clamping; added `_closedAtMs`/`_closedStage` debounce and viewport clamping to `StagePeekPopover`; gated `pendingExitConfirmation` strictly on `activeModalCount` reduction after `closePageModalsRequested()` plus `onRejected` handlers on all 3 exit dialogs; raised Path B unblurred glass surface opacity to 0.94 (dark) / 0.97 (light); converted `UiCard` root to `Item` to avoid double-painting over `UiSurface`; gated `UiFloatingDock` parent anchoring behind `dockToParent`; replaced all 4 dark-background `warningInk` labels with `warning`. Guarded in `tests/test_ui_modal_and_atom_guards.py`.

## Release and migration drift after independent metadata changes

Duplicated defaults and file lists let worker validation, ticket migration and release metadata diverge. Validation now uses the configured default. Both migration paths preserve the local ticket store. Release checks compare MCP versions and native source hashes and require a valid metadata revision before channel publication. Regression coverage lives in `tests/test_backend_contracts.py`, `tests/test_storage_paths_and_recovery.py`, `tests/test_packaging_safety.py` and `tests/test_release_gate_and_catalog.py`. CI hygiene checks test references after suite renames.
