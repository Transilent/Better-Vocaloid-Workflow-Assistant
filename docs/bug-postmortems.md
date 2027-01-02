# VWA Active Bug Postmortems (`v4.3.0+`)

> **Sliding-window scar registry** shared across human contributors and AI agents (Antigravity, Codex, Claude Code).
> **Budget**: keep this file at **`<= 25` active entries and `<= 24 KB`** using the 3-line card format below.

## 3-Layer Memory Funnel & Anti-Recurrence SOP

Before editing code for any real bug report, answer three questions:
1. **Direct Root Cause** — what architectural or contract flaw caused the symptom (not just the last failing line)?
2. **Same-Family Blast Radius** — which sibling files, formats, controllers, or UI surfaces share the same assumption?
3. **Permanent Prevention (3-layer routing)**:
   - **L1 · Automated Guard (mandatory first)**: add a unit/offscreen regression test, `tests/test_architecture_guards.py` sentinel, or `docs/invariants.json` anchor — executable checks beat prose.
   - **L2 · Active Memory (bounded)**: append one **3-line `PM-NNN` card** below (`Root Cause` / `Fix & Sweep` / `Guard`). If a failure family recurs across modules, distill it into 1 rule inside the matching subsystem `AGENTS.md` (`src/quick_ui/`, `src/vwa/ui/`, `src/vwa/chorus/`, `packaging/`).
   - **L3 · Cold Archive (on minor release or when `> 25` entries / `> 24 KB`)**: move older test-hardened entries into `docs/archive/postmortems-vX.Y.md` and keep only the current active window here.

## Historical Archives

- **v4.0–v4.2 (`PM-001` – `PM-054`)**: [`docs/archive/postmortems-v4.0-v4.2.md`](archive/postmortems-v4.0-v4.2.md)

---

## Active Scars (`v4.3.0+`)

### PM-055 — Post-v4.2.4 deep audit: WAV bit-depth delivery, dock clearance, Chorus signal, shutdown join & Prism Frost contrast
- **Root Cause**: `_delivery('audio_ready')`/`_song_files()` prioritized internal float32 stems over exported PCM16/24 WAVs (and switching back to `float32` left stale PCM exports); `MasterDetailScaffold` missed `shellDockOccupiedHeight` and `MixdownEq` lacked a `ScrollView`; `reset_audio_output_sessions()` skipped `chorus.changed`; `QuickBridge.close()` did not join `_warm_thread`; light-mode `prism_frost` failed AA contrast (`2.77:1`); `fetch_ticket_statuses` ignored `{"ok":false}`; `vocal_3+` mapped onto `lead`.
- **Fix & Sweep**: Prioritized verified PCM WAV exports and retired stale WAV receipts on depth switch; reserved dock clearance across scaffolds and wrapped `MixdownEq` in `ScrollView`; emitted `chorus.changed` and joined `_warm_thread` on shutdown; kept `PageLoader` at `opacity: 1`, coerced `!!controller.workBusy`, deepened light `prism_frost` (`#0369a1`), enforced `ok !== false` in `feedback_client.py`, extended extra voice mapping via `EXTRA_VOICE_RE`, and added `flushBacking()`.
- **Guard**: `tests/test_project_exports.py`, `tests/test_feedback_v2_client.py`, `tests/test_tuning_tone_review.py`, `tests/test_ui_modal_and_atom_guards.py`, `tests/test_ui_experience_regressions.py`.

### PM-056 — Rapid page-switch & fast-scroll `0xc0000005` crashes at `Qt6Qml.dll + 0x41413` (`QV4::Heap::Object::prototype`)
- **Root Cause**: Qt 6.10.3 `Loader { asynchronous: true }` on `Main.qml:PageLoader` and `SettingsPage.qml:TabPane` corrupted `QV4::MemberData`/`Heap::Object` under rapid navigation; compounded by `core/TextEditContextMenu.qml` <-> root `UiMenu` circular import, scroll-toggled nested `ShaderEffectSource`/`MultiEffect` inside `shellBackdropProxy`, transient `UiToastStack` blur sources, `TuningEmptyLauncher` `ScrollView` binding loop, and stale `.qmlc` cache.
- **Fix & Sweep**: Switched `PageLoader` (with `Qt.callLater` deferred sync mount) and `TabPane` to `asynchronous: false`; replaced scroll-toggled header blur with a static 2D feathered veil; made `core/TextEditContextMenu.qml` self-contained without `import ".."`; added `keepBlurMounted: true` on `UiSurface`/`ShellActivityIsland`; reverted `UiToastStack` blurSource; replaced `TuningEmptyLauncher` `ScrollView` with `Flickable`; added `_ensure_fresh_qml_disk_cache()` in `quick_app.py`.
- **Guard**: `tests/test_ui_modal_and_atom_guards.py`, `tests/test_ui_experience_regressions.py`, and `src/quick_ui/AGENTS.md`.

### PM-057 — Updater & Core capability overhaul: GUI `reader is read_small` bypass, Chorus update-exit loss, busy/reparse races & Starter Bundle `uvr_inst` crash
- **Root Cause**: `quick_support.py:_check()` wrapped `read_small` in a lambda so `reader is read_small` was always `False` in GUI (bypassing ModelScope `channels.json`); transient `release-assets.json` errors silently downgraded to `can_full_migrate`; pending-update restart discarded dirty Chorus edits unconditionally; `update_apply.py` lacked busy/rollback retries and rejected OneDrive reparse folders (`st_file_attributes & 1024`); `pipeline.py` hardcoded `mdx_model` (`uvr_inst`) for `duality` Starter Bundles while controllers maintained diverging preflight lists.
- **Fix & Sweep**: Replaced identity routing with `updater.channel_sources(source)` and typed error statuses (`metadata_unavailable`/`metadata_invalid`); wired a data-safe update exit handshake across `Main.qml`/`ShellExitDialogs.qml`/`quick_bridge.py`/`quick_support.py`; hardened `update_apply.py`, `http_transfer.py:is_reparse_or_symlink`, and `parallel_download.py` corrupt `.segments` self-heal; introduced single-source `capability_registry.py` / `capability_inventory.py` / `preparation_capabilities.py` across all pages and MCP.
- **Guard**: `tests/test_updater_and_capability_registry.py`, `tests/test_updater_velopack_and_hotfix.py`.

### PM-058 — Partial component repairs shadowed bundled code and models
- **Root Cause**: Directory-existence checks selected a whole dependency tree after a single model download, hiding sibling bundled code/export tables/weights, while startup and update helpers treated immutable split app roots as writable.
- **Fix & Sweep**: Anchored split layout validation separately for code, data, and maintenance; switched component consumers to select complete leaf trees independently with isolated WebGPU runtime ownership.
- **Guard**: `tests/test_layout_and_component_paths.py` and `docs/invariants.json` (`layout.split.component_resolution`).

### PM-059 — Dual-track Velopack & unsigned manifest consolidation into Protocol v2
- **Root Cause**: Parallel `.NET 8` Velopack and unsigned flat v1 updaters duplicated packaging, required `.NET 8 SDK` in CI, left `release-assets.json` unsigned against mirror tampering, and risked breaking shipped `v4.0–v4.2.4` clients on schema changes.
- **Fix & Sweep**: Implemented zero-dependency RSA-SHA256 signing/verification (`src/vwa/app/release_signing.py`, `packaging/setup-v2/ManifestVerifier.cs`, fail-closed `signature_invalid`), cross-language `app-manifest.json` + file-level delta builder, detached `VWA-Setup.exe --apply-update` WAL engine, dual `cutover`/`native` orchestrator modes, frozen `v4.0–v4.2.4` client fixtures, and retired Velopack + `update-clients.json`.
- **Guard**: `tests/test_protocol_v2_and_signing.py` and `docs/invariants.json` (`release.legacy_cutover`, `release.signed_native_manifest`, `release.delta_base_identity`).

### PM-060 — Split installation ownership, WAL commit boundary & two-stage revision pins
- **Root Cause**: Backup ownership, migration, pack receipts, and Program overlays inferred file ownership independently; a mutable plan could override catalog trust, post-commit receipt faults could trigger rollback, and release routing mixed payload/metadata revisions.
- **Fix & Sweep**: Preserved unknown flat entries in `data/migrated-unclassified/`, journaled merged moves under a single per-installation lock and irreversible commit boundary, bound every payload to signed catalog metadata, and enforced separate `rev_payload`/`rev_meta` pins with installable Core archive verification.
- **Guard**: `tests/test_protocol_v2_and_signing.py`, `tests/test_setup_transactions_and_ui.py`, `tests/test_layout_and_component_paths.py`, `tests/test_release_gate_and_catalog.py`, and `docs/invariants.json` (`release.signed_transaction_assets`, `installation.irreversible_commit`).

### PM-061 — Diagnostic bundles missed failed jobs outside `root/jobs` and `child_exit` dropped allowlisted exception classes (`VWA-20261229-00B2D1`, `VWA-20261229-C44276`)
- **Root Cause**: `operation_diagnostics._recent_failed_job_bundle_entries()` scanned only `root/jobs` and `default_jobs_dir`/`output_directory`, missing redirected `DEFAULT_JOBS_ROOT` (`Documents\VWA Jobs`), `registered_job_roots`/`registered_jobs`, `cache/ui-state.json`, `last_job.txt`, and active failed jobs in memory; `failure_fields()` dropped allowlisted exception classes and `exit_code` from child `raw` text.
- **Fix & Sweep**: Expanded non-reparse redacted scanning across `failed_job_dir`, `DEFAULT_JOBS_ROOT` (scoped to `root == DATA_ROOT`), registered roots/jobs, `ui-state.json`, and `last_job.txt`; wired `_failed_job_hint()` from `QuickSupport` and `QuickFeedbackBridge`; added allowlisted `_safe_raw_exception()` + exit-code extraction in `failure_fields()`.
- **Guard**: `tests/test_operation_diagnostics.py`.

### PM-062 — SVP reference breaths vanished during preparation and export (`VWA-20261230-750ABA`)
- **Root Cause** — A single gap maximum favored consonants and vowel edges. Stereo width and first-note filters discarded usable breaths. Selection and cache checks overlooked requests with all curves disabled.
- **Fix & Sweep** — Check local peaks against aligned phones, F0, spectrum and phrase level. Suppress quiet backing copies and carry detail-only selections through preparation, export and cache identity.
- **Guard** — `test_tuning_expression`, `test_vocal_expression`, `test_preparation_presets`, `test_preparation_audition` and `test_project_exports` exercise real detection, SV1/SV2 readback and rebasing.

### PM-063 — Split Layout v2 ui-state read/write root divergence & ShellTopBar pill rebound (`VWA-20261230-EE393B`, `VWA-20261230-9CC9B6`)
- **Root Cause**: 7 call sites passed bare `ROOT`/`APP_ROOT` to `load_ui_state`/`save_ui_state` while `workspace_state()` read `effective_data_root(ROOT)`, dropping preparation memory under Split Layout v2; `ShellTopBar` `syncPipelinePill()` broke on the first `active || currentStage` node and lagged behind `workPage`.
- **Fix & Sweep**: Routed all 7 `ui-state` call sites through `effective_data_root(...)`; prioritized `active > pressedStage > activeWorkPage` with layout coordinates and `OutCubic` easing in `ShellTopBar.qml` / `StagePeekPopover.qml`.
- **Guard**: `test_ui_state_never_uses_bare_app_root` in `test_architecture_guards.py`, Split Layout round-trip in `test_storage_paths_and_recovery.py`, and offscreen pill tracking in `test_ui_experience_regressions.py`.

### PM-064 — Delivery lost render origin, subtitle timing and browser session identity
- **Root Cause**: Render receipts omitted selection origin, subtitle extraction failures and low input cadence hid timing errors, and shared browser state treated every JSON download as the current song's project.
- **Fix & Sweep**: Carry hash-bound PCM origins through export and registration, retain word boundaries, fail requested subtitles explicitly, and bind project, AE and media saves to immutable sessions.
- **Guard**: The delivery timebase, choreography, PV timing and JIZURA session suites exercise selection, drift, stale inputs, JSON classification and queued callbacks.

### PM-065 — Qt 6.10.3 incremental QV4 GC `0xC0000005` crash on `DeliveryPage` load & reopen
- **Root Cause**: Qt 6.8–6.10 enables incremental QV4 JS garbage collection by default (`QV4_GC_TIMELIMIT > 0`), causing torn mark-stack access violations (`0xC0000005`) during `DeliveryPage` QML re-instantiation and PySide6 `QVariantMap` binding churn (hit in both `3599eb2a` baseline and `8cdfb189` `qt6-offscreen` CI).
- **Fix & Sweep**: Set `os.environ.setdefault("QV4_GC_TIMELIMIT", "0")` inside `src/vwa/ui/quick_runtime.py:configure_quick_runtime()` before importing `PySide6` / `QtQml` so both desktop runs and `qt6_bootstrap.py` use atomic synchronous QV4 GC.
- **Guard**: `test_delivery_preflight_presentation`, `test_delivery_wave_p1`, `test_delivery_history_presentation`, `test_delivery_handoff` (16/16 stress-verified) and `qt6-offscreen` CI.

### PM-066 — User bundle `3.zip` (v4.3.1): DirectML GBK decode masking, Win10 SSL CA failure, external-edit export deadlock, WASAPI `device` misrouting & OpenUtau romaji silence
- **Root Cause**: ONNX/DirectML Win32 GBK errors (`0xb2` / `0x887a0004`) raised `UnicodeDecodeError` outside the 4 hardcoded HRESULTs in `error_recovery._log_cause()`, bypassing GPU→CPU auto-fallback; `vwa_net.direct_urlopen()` relied solely on Windows cert store without `certifi`/direct fallback; `prepared_reference_handoff()` did not surface `base_verified`, trapping externally edited USTX/SVP in `PREPARED_BASE_UNAVAILABLE`; `NativeOutputError` was misclassified under GPU `device` (advising CPU) with swallowed `ma_device_init` codes and no `512/256`/`44100 Hz` fallback; Japanese USTX defaulted to romaji + `DefaultPhonemizer` with no OpenUtau kana guidance.
- **Fix & Sweep**: Classified ONNX/DML UTF-8 decode failures and `0x887a0001/4` as CPU-recoverable GPU faults; added verified `certifi` CA + direct retry in `vwa_net.py` and actionable `tls_error` guidance in `feedback_client.py`; exposed `base_verified`/`external_modified` in `tuning_workflow.py` so Tuning Studio gracefully falls back to `preserve` on external edits; split `audio_output` diagnostics with safe WASAPI `stderr_tail`, `512/256` period & `44100 Hz` test fallbacks; added OpenUtau Japanese kana switch hint in `PreparationLyricsSection.qml` and `ustx_adapter.Layout.notice`.
- **Guard**: `tests/test_user_diagnostics_regressions.py`, `tests/test_operation_diagnostics.py`, `tests/test_mixdown_sources_transport.py`.

### PM-067 — Tuning bidirectional host collaboration & curve fluidity reform (`Wave T1 + T2 + T3`)
- **Root Cause**: 24 over-defensive guards (SHA-locked in-place/copy/brush/undo paths, UUID external clones, `PREPARED_BASE_UNAVAILABLE` deadlocks, `_origin/_confirmed` & `_legacy`/`_preset` UI locks, `allow_curve_edits=False` & whole-track read-only cascades, 256-stroke expression cliffs, double `.vpr` whole-archive SHA passes, `1e-10` cubic spline drift rejections, rigid exact-only retained matching, and over-strict `host_finalizer` blockers) obstructed real VWA ↔ OpenUtau/SynthV/VOCALOID/ACE Studio workflows.
- **Fix & Sweep**: Delivered in-place save with `.vwa-backups/` rolling backup, canonical external handoff, per-channel reference overwrite, debounced auto-reload & draft rebinding (T1); removed UI deadlocks, whole-track read-only cascades, score-edit & multitrack locks, with auto-detach SVP shared groups & VOCALOID polyphone defaults (T2); eliminated per-stroke/undo/Save-As disk-SHA aborts and double `.vpr` archive hashing, added chronological expression gesture compaction, unlocked VSQX/ACEP/trimmed-SVP painting & cross-dir ACEP save/register, relaxed spline drift/dead-zones/pre-existing overlaps, added fuzzy retained matching, lightweight structural export verification, and downgraded placeholder voicebanks & dense curves to warnings (T3), while preserving all 8 Bucket C safety invariants.
- **Guard**: `tests/test_tuning_bidirectional_sync.py`, `tests/test_tuning_wave_t2_unlocks.py`, `tests/test_tuning_wave_t3_curves_and_perf.py`, `tests/test_host_finalization.py`, `tests/test_tuning_whitebox_core.py`, `tests/test_tuning_export_root_causes.py`.

### PM-068 — Full-codebase over-defense & artificial-lock reform (`Wave U1–U4`)
- **Root Cause**: 48 Bucket A and 36 Bucket B over-defensive locks across infrastructure, Chorus/Mixdown, Preparation/Formats/Results, and Delivery/JIZURA/Publishing (permanent soft-render & `VWA.lock` traps, ancestor-reparse/`appdata`/UNC bans, SHA-locked external edits & no-overwrite refusals, full-stream `-xerror` + redundant multi-GB hashing + UI-thread hashing, over-broad privacy/handoff regexes, JIZURA silent project resets & 409 tab evictions, and artificial format/spec/length ceilings) repeatedly obstructed real creative workflows.
- **Fix & Sweep**: Cleared all 4 domains across Waves U1–U4: unlocked GPU probe/lock/reparse/UNC/config/cleanup/privacy/MCP infra (U1); unlocked Chorus/Mixdown external edits, atomic overwrite, soft peak guard, parallel decode & DSP ceilings (U2); unlocked Results external edits & corrupt-job recovery, FFmpeg stem alignment, Bilibili `?p=N`, structural readback & Type 1 MIDI split (U3); and unlocked Publishing staleness/length/missing-path blockers + off-UI-thread stamps, JIZURA always-resume/song-keyed autosave/multi-tab writeback, compressed-audio handoff & graceful no-lyrics Still PV, atomic MP4/ContactSheet/MidiVis overwrite + fast verification, handoff regex/stem/Jianying/IR clamping, and frame-picker/low-confidence/hardlink/format parity (U4), while preserving every Bucket C safety invariant.
- **Guard**: `tests/test_infra_wave_u1_unlocks.py`, `tests/test_chorus_mixdown_wave_u2_unlocks.py`, `tests/test_prep_convert_results_wave_u3_unlocks.py`, `tests/test_delivery_publishing_wave_u4_unlocks.py`, `tests/test_i18n.py`, and `tests/test_ui_modal_and_atom_guards.py`.
