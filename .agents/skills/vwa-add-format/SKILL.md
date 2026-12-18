---
name: vwa-add-format
description: Register a new vocal-synth project or lyric format in VWA across registry, conversion worker, export options, PV lyrics, UI, and tests. Use when adding or modifying project formats in src/vwa/formats/.
---

# Adding a Format in VWA 4.x

## Exact wiring checklist
1. `src/vwa/formats/conversion_registry.py` — add `FormatSpec` (`group`: `'core' | 'extended' | 'lyrics'`, `can_read`, `can_write`, etc.) and register its LibreSVIP or native converter in `CONVERTER_REGISTRY`.
2. `src/vwa/formats/project_io.py` — add format ID to `PROJECT_FORMATS` (only add to `NATIVE_INSPECT_FORMATS` if a native Python parser exists).
3. `src/vwa/formats/project_exports.py` — add `project_output_options` (if needed), `remove_pitch_data` branch (preserve key order where required by binary formats like CBOR), and non-4/4 meter shift guard.
4. `src/vwa/formats/project_convert_worker.py` — add `_build_output_options` if target needs explicit serialization options.
5. `src/vwa/ui/quick_results.py` — add suffix(es) to `OPENABLE_SUFFIXES`.
6. **UI**:
   - `src/quick_ui/PreparationPage.qml` — add pill to `project_formats` if user should export it from Preparation.
   - `src/quick_ui/DeliveryPage.qml` — append extension to `pvLyricsFile` `nameFilters`.
   - `src/vwa/ui/quick_bridge_preparation.py` — add companion-app handoff route if applicable (never overwrite unsaved work in the target app).
7. **Gotchas**:
   - Never eagerly import `libresvip` or `PySide6` at module import time inside `project_convert_service.py` or `conversion_registry.py` (guarded by `test_project_convert.py`).
   - Do not rewrite relative audio paths using `os.path.relpath` for formats with custom path semantics (e.g. TuneLab's `"../"` prefix means project dir).
   - Sync `packaging/portable-files.json` (`python -B tools/sync_package_manifests.py --write`) and add trilingual keys to `assets/i18n/{en,ja}/*.json`.
8. **Verify**:
   ```powershell
   .\VWA.ps1 run-test test_project_convert test_i18n
   .\VWA.ps1 check
   ```
