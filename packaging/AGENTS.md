# Packaging, Updater & Installer Rules (`packaging/`)

1. **Manifest parity**: Keep `packaging/package-rules.json`, `packaging/portable-files.json`, and `dependencies/manifest.json` aligned with `src/`. Update `portable-files.json` via `python -B tools/sync_package_manifests.py --write` and verify with `python -B tools/verify_packaging_safety.py` and `python -B tools/release_gate.py --mode preflight --strict-mirrors`.
2. **Single version entry**: Bump versions with `python -B tools/release_gate.py --mode sync-version --version <ver>`. Keep `README*.md`, `docs/Portable.*.md`, and `docs/UserGuide.*.md` free of hardcoded patch filenames so patch releases stay minimal.
3. **Zero-dependency Windows utilities**: Standalone installers/migrators (`packaging/online-installer/`, `packaging/MigrationRules.cs`) MUST compile cleanly with built-in `.NET Framework 4.8` `csc.exe` (C# 5.0 syntax, `/warn:4`, zero external DLLs) and smart-merge/backup `config.json` rather than blind overwrite.
4. **Canonical offline model filenames**: Always verify Qwen3-ASR / optional component filenames against `components/runtime-features.json` (never guess filenames).
5. **Update contract & two-stage mirror**:
   - Same-runtime `4.0.0+` hotfixes ship `VWA-Program-Update.zip` + `VWA-Setup-<ver>-x64.exe` without `full_package_required` or `portable_variants`.
   - Use `tools/release_orchestrator.py`: Stage 1 pins binaries to 40-char `rev_payload`; Stage 2 pins metadata to `rev_meta` and automatically updates `channels.json` to `rev_meta` so clients never read stale `release-assets.json`.
   - Silent background updates (`< 150 MB` threshold, `.partial` HTTP `Range` resume, busy-yield) apply on next launch only after flushing workspace drafts.
6. **Release safety**: Never bundle personal `jobs/`, `cache/accounts/`, `config.json`, or private credentials. Building/publishing releases requires explicit user confirmation.
