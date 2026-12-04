# ADR-0003: Song-Centric State, Zero-Race Navigation & Zero Orphan `jobs/`

- **Status**: Accepted
- **Anchor**: `src/vwa/ui/quick_bridge.py`, `src/vwa/ui/quick_song_workspace.py`, `src/vwa/ui/quick_recovery.py`, `src/vwa/state/draft_recovery.py`

## Context
VWA 4.0 unified all stages around `jobs/<song>/project.vwa.json` (schema v4) with automatic `songs.apply_to_page(route)` loading on navigation. However, legacy 3.x two-step handoffs (`navigate(route); panel.load(file)`) raced against `apply_to_page()` and silently dropped target files when the worker became busy. Additionally, autosaving standalone external files via `song_directory()` minted empty orphan directories inside `jobs/`, and `draft_recovery.py` initially omitted 4.0 per-track Mixdown `fx` and `bypass`.

## Decision
1. **Zero-race navigation**: `bridge.navigate(route, *, tuning_source=None, skip_song_apply=False)` suppresses competing default song loads on explicit file handoffs; `QuickTuning._load()` queues and supersedes in-flight loads via `_pending_load`.
2. **Single stage-output writeback bus**: Tuning, Chorus, Mixdown, and Delivery exports persist via `QuickSongWorkspace.record_stage_output()`, immediately refreshing `project.vwa.json`, pipeline counters, and `ArtifactDrawer`.
3. **Strict song ownership boundary**: Autosave/recovery checks `existing_song_for()` / `_existing_song_dir()` first; standalone external files save crash drafts under `cache/recovery/` and NEVER create orphan folders under `jobs/`.
4. **Full state serialization parity**: `mixdown_state_to_draft()` / `apply_mixdown_draft()` round-trip per-track `fx` (4-band EQ, dynamics, reverb) and `bypass`.

## Consequences & Guardrails
- Covered by `tests/test_workflow_handoff_wiring.py` (11 tests) and invariants `ui.zero_race_navigation`, `ui.stage_output_no_orphan_jobs`, and `mixdown.per_track_fx_persistence`.
