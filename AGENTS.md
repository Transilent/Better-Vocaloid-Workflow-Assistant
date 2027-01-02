# VWA — Notes for AI Agents & Contributors

> Universal repository entry point for Codex, Antigravity, Claude Code, and human contributors.
> Keep this file short and **scar-driven**: record behaviour rules and sentinel checks, never exhaustive capability lists, page counts, or "cannot do X" claims (those drift silently; read the code or registries for what exists).

## Repository layout

- `src/launch.py` — Application entry point (loads directly from `src/`; never create root mirror copies).
- `src/vwa/` — Python backend, organized by domain (`app`, `analysis`, `preparation`, `tuning`, `chorus`, `mixdown`, `delivery`, `formats`, `state`, `ui`, `mcp`). Strictly Qt-free outside `src/vwa/ui/`.
- `src/quick_ui/` — Qt 6 Quick / QML views and shared controls (`core/`).
- `src/native/` — C/C++ native audio DLLs (`CMakeLists.txt` + CTest).
- `packaging/` — `version.json`, `package-rules.json`, `portable-files.json`, installer, and launcher.
- `assets/i18n/` — Split domain UI catalogs (`zh-CN` source in code; `en` and `ja` under `assets/i18n/{en,ja}/*.json`).
- `docs/invariants.json` — Machine-checkable hard domain invariants (anchors verified by CI).

## Scoped subsystem rules (read before editing)

- `src/vwa/chorus/` → [`src/vwa/chorus/AGENTS.md`](src/vwa/chorus/AGENTS.md)
- `src/vwa/ui/` or `src/vwa/state/` → [`src/vwa/ui/AGENTS.md`](src/vwa/ui/AGENTS.md)
- `src/quick_ui/` → [`src/quick_ui/AGENTS.md`](src/quick_ui/AGENTS.md)
- `packaging/` or release/updater tools → [`packaging/AGENTS.md`](packaging/AGENTS.md)

## Hard rules & sentinel guards

Sentinel tests are alarms, not obstacles. When one fires, fix the root cause (or retire an obsolete rule explicitly with rationale) instead of mechanically widening allowlists.

1. **Single source tree & manifest parity**: Edit only `src/`. Whenever adding/removing files under `src/`, run `python -B tools/sync_package_manifests.py --write` to update `packaging/portable-files.json` (do not hand-edit it).
2. **Architecture & hygiene guards** (`tests/test_architecture_guards.py`):
   - Zero circular imports (direct pairs and Tarjan SCCs).
   - No `PySide6` / `PyQt*` imports outside `src/vwa/ui/`.
   - No core-domain imports of `vwa.chorus` (`test_core_domains_do_not_import_chorus`).
   - No GPL `pedalboard` imports (retired in Wave 4).
   - No bare `except:` or silent `except Exception: pass/continue/return <literal>`.
   - Two-tier file-size ratchet (`<= 1000` lines new `.py`, `<= 800` lines new `.qml`, downward-only grandfathered ceilings), downward-only cross-object private `._x` coupling ratchet, and non-core QML `#hex`/`radius:` design-token ratchet.
   - Always pass `ignore_cleanup_errors=True` to `tempfile.TemporaryDirectory()`.
   - Use `vwa_io.replace_file` (never bare `os.replace`) and `vwa_paths.is_link_reparse` (never raw `0x400`).
   - Strip Windows `\\?\` prefixes before `QDesktopServices.openUrl(QUrl.fromLocalFile(...))`.
3. **Trilingual UI parity**: Every user-visible Chinese string in `t()` / `vwaTr()` / `qsTr()` must have matching `en` and `ja` entries in `assets/i18n/{en,ja}/*.json` (keep JSON files LF `\n`).
4. **Honest 4-dimensional verification**: Always report `unit_isolated`, `real_material_dsp`, `quick_offscreen`, and `human_listening` separately. Never pass off unit/offscreen checks as human ear acceptance or live installer verification.
5. **Version & release discipline**:
   - Bump versions with `python -B tools/release_gate.py --mode sync-version --version <ver>` (never hand-edit individual packaging files).
   - Keep `README*.md`, `docs/Portable.*.md`, and `docs/UserGuide.*.md` version-agnostic (use `<version>` placeholders and `releases/latest` links) so patch releases do not churn docs.
   - Publish via `python -B tools/release_orchestrator.py` (never fabricate mirrors or skip Stage 2 `rev_meta` pinning).
6. **No secrets or personal data**: Never commit tokens, `config.json`, `jobs/`, models, songs, or local memory files.
7. **Scout-Before-Build (anti-NIH gate)**: Before adding a new feature, algorithm/model, format parser, or editor bridge, load `.agents/skills/vwa-tech-scout/SKILL.md`, spend 15 minutes checking mature upstream solutions, and record an explicit **Adopt / Wrap / Port Algorithm / Build** decision. Do not hand-roll new per-model separation runners or duplicate upstream format/bridge ecosystems; keep adapters thin and retire superseded glue code.
8. **Root-Cause-First & 3-Layer Memory SOP (`docs/bug-postmortems.md`)**: On any user or developer bug report, never stop at a symptom patch. Before editing, answer three questions: (a) what is the architectural root cause, (b) what sibling files/formats/UI surfaces share the same failure family, and (c) what automated sentinel or regression test prevents recurrence. After landing the fix, follow the 3-layer funnel: **L1** add the regression test / architecture guard / `docs/invariants.json` entry first; **L2** append one 3-line `PM-NNN` card to `docs/bug-postmortems.md` (and distill recurring cross-module rules into the matching subsystem `AGENTS.md`); **L3** when `docs/bug-postmortems.md` exceeds 25 entries or 24 KB (or at each minor release), archive test-hardened older entries to `docs/archive/postmortems-vX.Y.md` rather than growing an unbounded append-only log.
9. **Agent Engineering Contract**:
   - **Red -> Green for bugs & core logic**: Reproduce the real root cause with a failing test first (never mock away the failing layer), then fix. For exploratory UI layout/visual work, prototype first and add behavior-level offscreen tests once settled (prefer real behavior assertions over brittle `.read_text()` regex tests).
   - **Anti-over-defense (Warn-by-Default, Block-Only-Bucket-C)**: Only hard-block on safety/data-integrity invariants (release RSA-SHA256 signing & asset SHA-256, zip-slip/XXE, `output == input` overwrite protection, `NaN`/`Inf` audio guards, PII/token redaction, human-only final publication). For everything else (external edits, format quirks, non-fatal metadata), prefer recoverable fallback + explicit warning/toast.
   - **SSOT & Extension-First**: Prefer declarative registries/protocols over multi-way `if/elif` chains, duplicated extension tuples, cross-object private `._x` access, or hardcoded QML colors/radii outside `core/` and `VwaTheme`.
   - **Separate Structural vs Behavioral commits (thematic local commits by default)**: Keep pure refactors/splits separate from feature or bugfix commits. After each self-contained change passes its verification gates, proactively create a clean local `git commit` with explicit file paths (never `git add .` / `git add -A`); only push to remote when explicitly requested.
   - **Explicit Definition of Done (DoD)**: A task is done only when wired into real entry points, errors preserve diagnostic context (no silent swallowing), regression guards exist, 4-dimension verification is reported honestly, and `tests/run_tests.py --ci-l0` + `.\VWA.ps1 check` pass locally before any push.

## Verification commands (aligned with `.github/workflows/ci.yml`)

- Inside a local maintenance root providing `VWA.ps1`, prefer **`.\VWA.ps1 check`** (parallel 1-line PASS; `--fast` skips packaging safety when untouched; auto-runs `tier1_infra`/`source_layout` on infra diffs), **`.\VWA.ps1 run-test <name...>`** (parallel isolated runner), and **`.\VWA.ps1 map <path>`** / **`--refs <token>`** (compact Python/QML line-number skeleton before reading large files).
- Reusable task workflows live in **`.agents/skills/`** (`vwa-tech-scout`, `vwa-release`, `vwa-add-format`, `vwa-ui-change`, `vwa-diagnostics`); load only the matching skill when needed.

```powershell
# Preflight gate (covers source layout, version sync, release docs, manifests, i18n, pyc hygiene, QML bindings, component catalog)
python -B tools/release_gate.py --mode preflight --strict-mirrors

# Hygiene, invariants, packaging safety & lint
python -B tools/ci_hygiene_check.py
python -B tools/verify_invariants.py
python -B tools/verify_packaging_safety.py
ruff check src tools tests

# Isolated L0 tests (set BVWA_TESTING=1, VWA_TESTING=1, PYTHONPATH=src;.)
python -B tests/run_tests.py --ci-l0 --jobs 4

# Native C/C++ audio libraries (when touching src/native/)
cmake -S src/native -B build/native -G "MinGW Makefiles" -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel
ctest --test-dir build/native --output-on-failure
```

> Inside a local maintenance root providing `VWA.ps1`, use `.\VWA.ps1 py -B`, `.\VWA.ps1 git --worktree vwa`, and `.\VWA.ps1 sync-preview`.
