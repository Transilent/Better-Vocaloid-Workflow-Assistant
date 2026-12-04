# VWA Project Guide for AI Agents & Contributors

> Universal entry point for Codex, Antigravity, Claude Code, and human contributors working in this repository.

## 1. Architecture Map (VWA 4.0)

VWA (Vocaloid Workflow Assistant) is a song-centric desktop vocal production suite (`project.vwa.json`, schema v4):

- `src/launch.py` — Application entry point (loads directly from `src/`; no root Python mirror copies exist in 4.0).
- `src/vwa/` — Domain-packaged Python backend (strictly Qt-free outside `src/vwa/ui/`):
  - `app/` — Configuration, logging, i18n, updater (`< 150 MB` silent resumable lane), crash dumps.
  - `preparation/` — Stem separation, transcription, lyric alignment, multi-song `PrepQueueStore`, hardware recommendations.
  - `tuning/` — Non-destructive 3-layer vocal synth tuning (`note_edits -> style_regions/reference -> pitch_strokes`), style authoring (RMVPE + YIN dry-vocal analysis).
  - `chorus/` — Vocal pitch/timing/gain repair (Signalsmith Stretch 8 kHz continuous pitch pipeline, score alignment).
  - `mixdown/` — Resident realtime preview + Pedalboard per-track EQ/dynamics/reverb + WAV export/registration.
  - `delivery/` — Audio/video offset muxing (MP4/MKV/MOV) & local publish packs.
  - `formats/` — Multi-format project conversion & fidelity adapters (SVP, USTX, VSQX, VPR, ACEP, MusicXML, MIDI, CCS, SVIP3, etc.).
  - `state/` — Portable `project.vwa.json`, `draft_recovery.py`, preset store, task contracts.
  - `ui/` — Qt 6 Quick controllers (`quick_*.py`), 8-domain `WorkerLane` isolation, song workspace bus.
  - `mcp/` — Thin local MCP server.
- `src/quick_ui/` — Qt 6 QML views & shared controls (`Main.qml`, 11 pages, `core/`).
- `src/native/` — C/C++ native audio DLLs (`CMakeLists.txt` + CTest).
- `packaging/` — Source/portable manifests (`source-files.json`, `portable-files.json`), installer & migrator.
- `assets/i18n/` — Trilingual UI catalogs (`zh-CN` source + `en` / `ja` in `additions.json`).
- `docs/invariants.json` — Machine-checkable hard domain invariants (never silently violate).

## 2. Scoped Domain Rules (Read Before Editing a Subsystem)

- Editing `src/vwa/chorus/` → read [`src/vwa/chorus/AGENTS.md`](src/vwa/chorus/AGENTS.md)
- Editing `src/vwa/ui/` or `src/vwa/state/` → read [`src/vwa/ui/AGENTS.md`](src/vwa/ui/AGENTS.md)
- Editing `src/quick_ui/` → read [`src/quick_ui/AGENTS.md`](src/quick_ui/AGENTS.md)
- Editing `packaging/` or release/updater code → read [`packaging/AGENTS.md`](packaging/AGENTS.md)

## 3. Canonical Rules & Guardrails

1. **Single source tree**: Edit only `src/`; never create root `*.py` or `quick_ui/` mirror copies. Register every new `src/vwa/**/*.py` or `src/quick_ui/**/*.{qml,js}` in both `packaging/source-files.json` and `packaging/portable-files.json`.
2. **Architecture & hygiene guards**: Zero circular imports (Tarjan guard), Qt imports forbidden outside `src/vwa/ui/`, no bare `except Exception: pass`, always pass `ignore_cleanup_errors=True` to `tempfile.TemporaryDirectory()`.
3. **Trilingual parity**: Every new user-facing string in `t()` / `qsTr()` / `tr()` MUST add both `en` and `ja` entries in `assets/i18n/additions.json`.
4. **Honest 4-dimensional verification**: Always report `unit_isolated`, `real_material_dsp`, `quick_offscreen`, and `human_listening` separately. Never claim offscreen/unit checks as human ear acceptance or release sign-off.
5. **No secrets or personal data**: Never commit tokens, user configs, models, songs, or local memory files.

## 4. Local Verification Commands (Aligned with `.github/workflows/ci.yml`)

```powershell
# Source layout, hygiene, lint & i18n
python -B tools/verify_source_layout.py
python -B tools/ci_hygiene_check.py
ruff check src tools tests
python -B tools/extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0

# Isolated L0 tests (set BVWA_TESTING=1, VWA_TESTING=1, PYTHONPATH=src;.)
python -B tests/test_architecture_guards.py
python -B tests/test_source_layout.py
python -B tests/test_i18n.py

# Native C/C++ audio libraries (when touching src/native/)
cmake -S src/native -B build/native -G "MinGW Makefiles" -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel
ctest --test-dir build/native --output-on-failure
```

> If operating inside a local maintenance root that provides `VWA.ps1` and a parent `AGENTS.md`, also follow that workspace's `VWA.ps1 session start` / `session handoff` / `sync-preview` workflow.
