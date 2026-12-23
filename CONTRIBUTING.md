# Contributing to VWA

[中文贡献规范](CONTRIBUTING.zh-CN.md) · [Developer Guide (ZH)](docs/DeveloperGuide.zh-CN.md) · [Roadmap](docs/ROADMAP.md) · [Docs Index](docs/README.md) · [AMD/Intel GPU Guide (ZH)](docs/AmdGpuAdaptation.zh-CN.md) · [Feedback & Support](.github/SUPPORT.md)

Chinese, English, and Japanese are welcome in issues and pull requests.

---

## High-Impact Contribution Tracks (White-Box Vocal Pivot · v4.2+)

VWA 4.1–4.2 completed Stage 1 separation reliability, declarative ONNX separation, 15s audition, full 6-host lossless sparse codecs, offline Song-Level MCP 2.0, and the lightweight `vwa-mcp` package on PyPI and the Official MCP Registry. Per [ADR-0007](docs/adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md), the Stage 5 GUI mailbox bridge has been **retired** so VWA stays focused on white-box vocal capabilities that external editors and text-only LLMs cannot do alone (full context in [ROADMAP.md](docs/ROADMAP.md) and [ADR-0006](docs/adr/0006-production-hub-anti-nih-and-declarative-backends.md)):

1. **Phase A · Shared Chorus Acoustic Core, Authoritative Phrases, Review Fixes & Score Vocal Injection (Top Priority)**
   - Extract pure-NumPy score matching and music-theory/structure kernels from `chorus_score_match.py` and `chorus_analysis.py` down into `src/vwa/analysis/` (preserving zero core-to-Chorus imports) to upgrade transcription pitch stability, local-scale awareness, harmony phrase protection, and score anomaly checks;
   - Preserve NetEase `YRC` word/line timestamps, `LRC` cues, and punctuation/newlines in Preparation lyric inputs to drive authoritative-first phrase segmentation;
   - Route review fixes through lossless `ScoreEditEngine` to eliminate silent click/edit failures, and ship the **"Inject Reference Vocal into Existing Score"** backend (keeping original notes/lyrics 100% untouched).
2. **Phase B · Dual-Mode Preparation, Phrase-Focused Review & White-Box Multi-Style Arrangement**
   - Add dual top-level Preparation tabs (`Auto-Transcribe from Audio` / `Inject Reference Vocal into Existing Score`) with punctuation-preserving lyric input;
   - Consolidate the tuning workspace into a **phrase-focused review workbench** (left phrase/issue list + right 4–8s focused mini-roll + Reference / Reference+Soft-Piano / Piano audition without pitch-shifted vocals + re-lyric alignment + one-click external editor handoff);
   - Upgrade StyleWorkshop into **distillable white-box Style Cards + phrase-capsule multi-style arrangement** readable and editable by both humans and text-only LLMs.
3. **Phase C · Rendered-vs-Reference Acoustic Diff & White-Box Vocal MCP Upgrade**
   - Reuse `chorus_precision.py` dual-audio phoneme alignment for word/phrase-level acoustic diff diagnostics between reference vocals and editor-rendered stems;
   - Evolve `vwa-mcp` (`song_ops`) toward white-box vocal analysis, existing-score reference injection, style distillation/phrase arrangement, and render-diff critique rather than generic editor CRUD.
4. **Format Fidelity & Ecosystem Interop**
   - Real-host round-trip verification and edge-case fixes across VWA's 16+ project formats (`SVP`, `USTX`, `VPR`/`VPRX`, `VSQX`, `ACEP`, `TLPX`, etc.), `commonnote` companion scripts, and REAPER `.rpp` workflows.
5. **Cross-Vendor GPU (AMD / Intel) & ONNX Model Qualification**
   - Real-hardware RDNA2/3/4 or Intel Arc WebGPU/DirectML benchmarks, `llama.cpp` Vulkan checks for Qwen3-ASR, or license-clean (no `CC BY-NC-SA` / GPL) ONNX separation candidates verified under `separation_onnx.py` (see [AMD/Intel GPU Guide](docs/AmdGpuAdaptation.zh-CN.md) & [M4 Report](docs/SeparationM4QualificationReport.zh-CN.md)).
6. **Localization (EN / JA), Docs & Walkthrough Videos**
   - Improve English/Japanese UI catalogs (`assets/i18n/{en,ja}/*.json`) and user docs, contribute Mandarin/Cantonese phoneme gold samples, or create short end-to-end tutorials.

> **Mandatory Scout-Before-Build Gate (`ADR-0006` & `ADR-0007`)**: Before building a new feature, algorithm/model, format parser, or editor bridge, follow [`.agents/skills/vwa-tech-scout/SKILL.md`](.agents/skills/vwa-tech-scout/SKILL.md) (15-minute upstream & license check) and record an explicit **Adopt / Wrap / Port Algorithm / Build** decision. Check the **Won't-Do** boundaries in [ROADMAP.md](docs/ROADMAP.md) (no black-box voice cloning, no silent full-featured DAW piano roll, no middleman editor-CRUD proxy, no PyTorch/CUDA in production separation).

---

## Issues

Search [existing issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues), then use the [issue chooser](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose):

- **Bug report**: version/commit, install source, Windows version, expected vs actual behavior, reproduction steps, and relevant hardware/options.
- **Feature request**: workflow goal, current friction, desired behavior, and optional upstream references.
- **Help**: goal, page/options used, messages shown, and what you already tried.

Public issues and attachments are public. Prefer VWA's top-right **Local Diagnostics → Export diagnostic bundle (`.zip`)** (automatically redacted) or redact excerpts per [SUPPORT.md](.github/SUPPORT.md). Never upload accounts, cookies, tokens, full configs, private projects, songs, models, or voicebanks.

---

## Pull Requests & Commits

1. Fork or branch from `main` (e.g., `fix/mixdown-seek`, `feat/m6-expression-negotiation`), targeting `main`.
2. Keep one focused purpose per PR; open an issue first for major architecture, dependency, or schema changes.
3. Fill in the PR template and report verification honestly across all **4 dimensions**: `unit_isolated`, `real_material_dsp`, `quick_offscreen`, and `human_listening`.
4. Commit titles follow `type(scope): concise result` (`feat`, `fix`, `refactor`, `perf`, `docs`, `test`, `build`, `ci`, `chore`).

---

## Local Development & Pre-PR Checks

Edit application code strictly in `src/` (never create root mirror copies), native C/C++ audio libraries in `src/native/` (CMake + CTest), and packaging metadata in `packaging/`.

- Whenever adding/removing files under `src/vwa/` or `src/quick_ui/`, run `python -B tools/sync_package_manifests.py --write` to update `packaging/portable-files.json` (do not hand-edit it).
- Add matching `en` and `ja` translations in `assets/i18n/{en,ja}/*.json` (LF `\n`) for every new Chinese UI string.
- For pure-Python L0 development, run `python -m pip install -e ".[dev]"`.

Run the CI-aligned checks (`.github/workflows/ci.yml`) before opening a PR:

```powershell
python -B tools/release_gate.py --mode preflight --strict-mirrors
python -B tools/ci_hygiene_check.py
python -B tools/verify_invariants.py
python -B tools/verify_packaging_safety.py
ruff check src tools tests

$env:VWA_TESTING = '1'; $env:BVWA_TESTING = '1'
$env:PYTHONPATH = "$((Resolve-Path src).Path);$((Resolve-Path .).Path)"
python -B tests/run_tests.py --ci-l0 --jobs 4
```

Key enforced guardrails (`tests/test_architecture_guards.py` & `tests/test_governance_guards.py`):
- **Zero circular imports & strict layering**: Tarjan `SCC == 0`, zero `PySide6` outside `src/vwa/ui/`, zero core-domain imports of `vwa.chorus`, and zero GPL `pedalboard` imports.
- **Invariants & QML bindings**: every anchor in `docs/invariants.json` resolves cleanly; all QML icons, shortcuts, and controller bindings verify cleanly.
- **100% EN/JA i18n parity**: `extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0` and zero unused keys (`test_i18n.py`).
- **Exception & tempdir hygiene**: no bare `except:` / `except Exception: pass`; all `TemporaryDirectory()` calls pass `ignore_cleanup_errors=True`.

---

## Release Process

PR merges do not authorize a release. Releases require automated + real-machine verification and explicit maintainer confirmation before running `tools/release_orchestrator.py` (`--user-test-confirmed`) with two-stage pinned ModelScope mirrors. Small features and bug fixes ship directly to `stable`; large architectural or runtime changes stage on `beta` first.
