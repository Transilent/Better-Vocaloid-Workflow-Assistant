# Architecture (VWA 4.x)

[English](Architecture.en.md) | [简体中文](Architecture.zh-CN.md) | [Developer Guide (ZH)](DeveloperGuide.zh-CN.md) | [Roadmap](ROADMAP.md) | [ADRs](adr/README.md) | [README](../README.md)

## 1. Layered Package Layout & Hard Boundaries

VWA 4.x runs directly from a single canonical source tree under `src/` (never generating root mirror copies). CI enforces the following structural invariants via `tests/test_architecture_guards.py`:

- **Zero circular imports**: Tarjan strongly-connected component count `SCC == 0` across `src/vwa/`.
- **Strict UI isolation**: `PySide6` / `PyQt*` imports are forbidden outside `src/vwa/ui/`.
- **Chorus same-repo decoupling & shared extraction**: Core domains (`app`, `analysis`, `preparation`, `tuning`, `mixdown`, `delivery`, `formats`, `state`) must never import `vwa.chorus` (shared worker batching lives in `src/vwa/app/model_batch.py`; shared score extensions `SCORE_SUFFIXES` live in `src/vwa/formats/score_contract.py`; per [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md), reusable acoustic, music-theory, and score-matching kernels are extracted down into `src/vwa/analysis/` with thin Chorus re-exports).
- **License & runtime guardrails**: Zero GPL `pedalboard` or `CC BY-NC-SA` model weights in default bundles; production separation runs strictly in isolated ONNX Runtime workers (no PyTorch / CUDA dependency required; see [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md)).

## 2. End-to-End Pipeline & Subsystems

```text
Bilibili BV/URL or Local Media ─▶ Immutable Input Snapshot ─▶ Declarative ONNX Separation (immutable pass1/pass2/partition checkpoints)
                                                                       │
        ┌──────────────────────────────────────────────────────────────┴────────────────────────────────────┐
        ▼                                                                                                   ▼
  Transcription, Lyrics & Vocal Analysis (Vocal2Midi2 + RMVPE)                                   15s Matched-Level A/B Audition
        │                                                                                        & 4 Non-Destructive Repair Policies
        ▼
  16+ Format Export / Non-Destructive 3-Layer Tuning / commonnote Clipboard / Send to TuneLab & ACE Studio
        │
        ▼
  Vocal Repair (optional workspace, hideable in Settings) ─▶ 16-Track Native Mixdown & REAPER .rpp ─▶ JIZURA / Still PV & Delivery
```

### Domain Map (`src/vwa/`)

| Package | Key Modules | Responsibilities |
| :--- | :--- | :--- |
| `src/vwa/app/` | `common.py`, `vwa_paths.py`, `vwa_io.py`, `vwa_net.py`, `vwa_config.py`, `process_control.py`, `worker_runner.py`, `model_batch.py`, `updater.py`, `updater_errors.py`, `release_signing.py`, `capability_registry.py`, `pack_installer.py`, `component_operations.py`, `component_health.py`, `component_engine.py`, `multi_file_commit.py`, `crash_dump.py` | Zero-SCC foundation, Split Layout v2 anti-shadowing paths, Win32 Job Object process trees, shared isolated model runner, Protocol v2 RSA-SHA256 signed updater, unified `CapabilityRegistry` & setup pack installer, and redacted diagnostics |
| `src/vwa/analysis/` | `vocal_analyzer.py`, `score_matching.py`, `vocal_structure.py`, `phrase_segmenter.py`, `transcription_quality.py`, `vocal_render_diff.py` | Decoupled white-box vocal analysis core: RMVPE/SwiftF0 pitch & expression analysis, shared score-matching & vocal-structure primitives (re-exported by Chorus), 3-tier authoritative phrase segmentation & spaced pinyin formatting, transcription QA, and rendered-vs-reference vocal diff critic |
| `src/vwa/preparation/` | `pipeline.py`, `score_vocal_injection.py`, `lyrics_sources.py`, `separation_registry.py`, `separation_plan.py`, `separation_onnx.py`, `separation_spectrogram.py`, `separation_artifacts.py`, `separation_audition.py`, `separation_ablation.py`, `vocal_partition.py`, `mdx.py`, `midi_bridge.py`, `preparation_queue.py` | Declarative ONNX registry (with license guard), bounded rolling overlap-add, per-chunk non-finite CPU fallback, immutable stage checkpoints, 4 harmony policies, 15s excerpt audition, NetEase YRC/LRC authoritative lyrics, and lossless "Inject Reference Vocal into Existing Score" |
| `src/vwa/tuning/` | `tuning_engine.py`, `tuning_workflow.py`, `style_catalog.py`, `style_authoring.py`, `style_presets.py`, `expression_proposal.py`, `expression_controls.py`, `lyric_fill.py` | Engine-agnostic white-box expression proposals, lossless sparse `ScoreEditEngine` (3–6 pts/note default), multi-style phrase arrangement & batch style distillation, batch lyric fill & banded-DP Hanzi↔Pinyin comparison |
| `src/vwa/chorus/` | `chorus_project.py`, `chorus_audio.py`, `chorus_pitch_dsp.py`, `chorus_review_service.py`, `chorus_score_match.py` | Human vocal repair workbench (Signalsmith Stretch 8 kHz continuous pitch, thin wrappers over `vwa.analysis`, take comping, region cleanup, syllable dynamics) |
| `src/vwa/mixdown/` | `mixdown_workspace_state.py`, `mixdown_preview_controller.py`, `mixdown_nodes.py`, `mixdown_export.py`, `mixdown_native_core.py`, `audio_device_recovery.py`, `reaper_rpp.py` | 16-track realtime mixer (native `vwa_mixdown_core.dll`), pure-NumPy analytical EQ frequency response (zero main-thread `scipy`), ±30 s auto alignment, WASAPI hot-plug recovery, and REAPER v7 `.rpp` export; see [Mixdown Architecture](MixdownArchitecture.zh-CN.md) |
| `src/vwa/delivery/` | `jizura_studio.py`, `still_pv.py`, `video_mux.py`, `publication.py`, `cover_art.py` | Offline JIZURA kinetic-text PV (local token-authenticated bridge server), still-image PV, A/V offset muxing, and publishing bundles |
| `src/vwa/formats/` | `conversion_registry.py`, `host_capabilities.py`, `project_io.py`, `score_ir.py`, `score_contract.py`, `commonnote.py`, `tunelab_bridge.py`, `acep_adapter.py` | 16+ format SSOT registry & 6-host native sparse lossless codecs, 3-state host capability negotiation, `commonnote` clipboard JSON, and isolated TuneLab probe/launcher bridge |
| `src/vwa/state/` | `project_state.py`, `song_whitebox_ops.py`, `host_finalizer.py`, `mcp_runtime_tier.py`, `workspace_settings.py`, `workspace_routes.py`, `preset_library.py`, `draft_recovery.py`, `task_contract.py`, `task_index.py` | Portable `project.vwa.json`, 25 `song_ops` incl. 7 white-box vocal/readiness actions, `lightweight_score`/`desktop_full` runtime tiers, cached `ShellAccelerator` & typed route aliases, preset library, crash draft recovery, and rebuildable SQLite task index |
| `src/vwa/ui/` & `src/quick_ui/` | `quick_app.py`, `quick_runtime.py`, `quick_bridge.py`, `quick_work.py`, `quick_render_diff.py`, `Main.qml`, `PreparationPage.qml`, `TuningPage.qml`, `TuningInlineDistillCard.qml`, `TuningRenderDiffCard.qml` | Qt 6 Quick desktop shell (lazy `Loader` decomposition, zero-`numpy` cold start & OpenBLAS thread cap), 8-domain `WorkerLane` isolation, retired legacy fullscreen `StyleWorkshop.qml` unified into the 3-tab Review & Quick Tune workbench; see [Frontend Architecture](Frontend.en.md) |
| `src/vwa/mcp/` | `server.py` | Local stdio MCP server (10 stable tools, `server.py <= 500` lines, 25+ `song_ops` actions covering the white-box vocal loop, tone-melody QA, auto-harmony, `audit_score`, `finalize_host_project` & `chorus_ops`; lightweight **`vwa-mcp 4.3.3`** published via OIDC to PyPI & Official MCP Registry; see [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)) |
| `src/native/` | `vwa_native_output.c`, `vwa_mixdown_core.cpp`, `vwa_chorus_pitch.cpp` | MIT-licensed C/C++ native audio DLLs (built & tested via CMake + CTest) |

## 3. State, Updates & Safety Boundaries

- **Split Layout v2 three-zone isolation**: Immutable binaries (`app/`), mutable user data (`data/`: `config.json`, `jobs/`, `cache/`, `user-presets/`, `publish-packages/`), and reusable AI components (`components-data/`) are physically separated with anti-shadowing leaf resolution; user data is excluded from Git and release archives.
- **Declarative manifests & pack policy**: `packaging/package-rules.json` drives `tools/sync_package_manifests.py` to generate `packaging/portable-files.json`, while `packaging/pack-policy.json` declares Pure Core vs. optional model packs with zero drift enforced in CI.
- **Protocol v2 signed delta & WAL updates (v4.3+)**: `release-assets.json` pairs with RSA-SHA256 `release-assets.json.sig` (verified independently in pure Python and `.NET 4.8` against pinned keys in `packaging/release-signing-keys.json`, fail-closed on mismatch). Detached `VWA-Setup.exe --apply-update --transaction <uuid>` applies atomic WAL commits with rollback while keeping frozen `v4.0–v4.2.4` cutover compatibility. See [Update Protocol](UpdateProtocol.en.md).
- **Task receipts & cache safety**: `task_contract.py` indexes stage receipts and protects referenced upstream files during disk cleanup. See [Task Contracts](TaskContracts.en.md).
