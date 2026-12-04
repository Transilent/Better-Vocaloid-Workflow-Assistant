# UI Controllers & State Rules (`src/vwa/ui/`, `src/vwa/state/`)

1. **Zero-race cross-page navigation**: `bridge.navigate(route)` normally triggers `songs.apply_to_page(route)` which starts async loading of the active song. Any explicit file handoff (from Preparation, Convert, History, ArtifactDrawer, Drag-Drop, or Recent Items) MUST call `bridge.navigate(route, skip_song_apply=True)` (or pass `tuning_source=path` for Tuning) before invoking target loaders.
2. **Supersede rapid loads**: In `QuickTuning._load()`, incoming loads during `'tuning-loading'`/`'tuning-load'` queue in `_pending_load` and cancel the superseded load instead of silently returning.
3. **8-domain WorkerLane isolation & page hibernation**: Never share one `WorkerLane` across unrelated workspaces. Always call `leave()` when navigating away from `Chorus` or `Mixdown` so 30 Hz audio timers and incomplete preview handles sleep cleanly.
4. **Stage export writeback & zero orphan `jobs/` directories**:
   - Stage exports (Tuning, Chorus, Mixdown, Delivery) MUST persist via `QuickSongWorkspace.record_stage_output()` so `project.vwa.json`, pipeline counters, and `ArtifactDrawer` refresh immediately.
   - NEVER call `song_directory(source, jobs)` on standalone external files when autosaving drafts—use `existing_song_for()` / `_existing_song_dir()` and route standalone external files to `cache/recovery/` via `draft_recovery.py`.
5. **State serialization parity**: Whenever adding editable workspace/track fields (such as per-track `fx` and `bypass` in `MixdownWorkspaceState`), update both `mixdown_state_to_draft()` and `apply_mixdown_draft()` in `src/vwa/state/draft_recovery.py`.
6. **Qt6 test hygiene**: Multi-suite offscreen Qt tests in the same process MUST initialize `QGuiApplication` (never `QCoreApplication`, which lacks `platformName()`).
