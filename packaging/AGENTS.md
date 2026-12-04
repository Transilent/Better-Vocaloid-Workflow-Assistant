# Packaging, Updater & Installer Rules (`packaging/`)

1. **Manifest parity**: Keep `packaging/source-files.json`, `packaging/portable-files.json`, and `dependencies/manifest.json` strictly aligned with `src/` and verified by `python -B tools/verify_source_layout.py` and `tests/test_packaging_safety.py`.
2. **Zero-dependency Windows utilities**: Standalone installers/migrators (`packaging/online-installer/`, `packaging/MigrationRules.cs`) MUST compile cleanly with built-in `.NET Framework 4.8` `csc.exe` (C# 5.0 syntax, `/warn:4`, zero external DLLs) and smart-merge/backup `config.json` rather than blind overwrite.
3. **Canonical offline model filenames**: Always verify Qwen3-ASR / optional component filenames against `components/runtime-features.json` (never guess filenames in updaters, installers, or migrators).
4. **Update compatibility & silent download lane**:
   - Preserve historical `release-assets.json` schema compatibility in `tools/build_update_catalog.py`.
   - Silent background updates (`< 150 MB` threshold, `.partial` HTTP `Range` resume, busy-yield) apply on next launch only after flushing workspace drafts.
5. **Release safety**: Never bundle personal `jobs/`, `cache/accounts/`, `config.json`, or private credentials. Building/publishing releases requires explicit user confirmation.
