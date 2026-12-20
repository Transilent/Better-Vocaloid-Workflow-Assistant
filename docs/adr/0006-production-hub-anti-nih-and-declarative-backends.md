# ADR-0006: Song Production Hub Positioning, Scout-Before-Build Gate & Declarative Backends

- **Status**: Accepted
- **Date**: 2026-12-20
- **Anchor**: `AGENTS.md`, `docs/ROADMAP.md`, `.agents/skills/vwa-tech-scout/SKILL.md`

## Context
During VWA 4.0's rapid expansion, several structural pains emerged:
1. **Fragmented separation stack**: Four hand-rolled separation runners/installers (`mdx.py`, `roformer.py`, `roformer_onnx.py`, `roformer_onnx_component.py`) accumulated 1,700+ lines while defaulting users to aging MDX models or a single-pass distilled student model (`duality_kara2`) plus mandatory `vocal_partition.repair()`, causing recurring user reports of either over-cutting lead vocals or failing to separate harmonies.
2. **Thin editor bridges & uneven MCP surface**: Only `chorus_ops` exposed fine-grained closed-loop Agent controls, while tuning/preparation/mixdown/delivery remained coarse and offline-only (no live GUI Command Bridge), and live bridges to SynthV 2 / TuneLab rendering / REAPER were missing or one-way.
3. **NIH ("reinventing the wheel") drift**: Format adapters grew past 11,000 lines alongside LibreSVIP, and new problems often triggered ad-hoc in-repo patches without checking mature 2024–2026 community solutions (`pymss`, SOTA two-stage RoFormer/PolarFormer/HyperACE, official off-vocal phase inversion + invert-clean, `commonnote`, `synthv-agent-bridge`, `TuneLab 2.1` Command Plane, `producer-pal` DSL, `SOFA`/`ROSVOT`).

## Decision
1. **Product Positioning**: Focus VWA as a **Song Production Hub & Open Orchestration Bridge** anchored by **Cross-Engine White-Box Vocal Mimicry (next-gen open VocaListener)**—faithfully translating reference recordings or human guide vocals (pitch, phoneme timing, breath, dynamics, measured aspiration, vocal mode shifts) into editable curves across SynthV, OpenUtau, TuneLab, VOCALOID, and ACE Studio, while explicitly rejecting black-box voice cloning and never competing head-on with full synthesis editors, standalone DAWs, or 300-model separation suites.
2. **Mandatory Scout-Before-Build Gate**: Add Rule 7 to `AGENTS.md` and `.agents/skills/vwa-tech-scout/SKILL.md`. Any new feature, algorithm/model swap, format parser, or bridge requires a 15-minute upstream check and explicit Adopt / Wrap / Port / Build decision.
3. **Declarative Separation & Thin Adapters**: Converge separation backends toward a declarative SHA-256 model registry over unified ONNX/`pymss` execution, promote two-stage community SOTA + official-instrumental phase-inversion cleanup as first-class quality modes, and make `vocal_partition.repair()` opt-in.
4. **Live Bridges, Voicebank Profiles & Song-Level MCP 2.0**: Prioritize `commonnote` clipboard, TuneLab headless render round-trip, SynthV 2 Pro file-IPC Lua bridge (fingerprint + single Undo), REAPER `.rpp` export, reusable Voicebank Response Profiles + guide-vocal transfer (`Aspiration` / `SOFA` / mHuBERT alignment), and a unified live GUI Command Bridge + measurable acoustic diff loop (closed-loop VocaListener 2.0) across all workspaces.

## Alternatives Rejected
- Continuing to write bespoke per-model Python runners and forcing ultra-small distilled models as the sole recommended path (hurts quality and slows SOTA adoption).
- Competing directly with SynthV/TuneLab/OpenUtau on deep synthesis editing or with REAPER on full DAW mixing (high maintenance tax, low differentiation).

## Consequences & Guardrails
- Core installers stay lightweight while high-quality SOTA separation weights live in shared on-demand component runtimes.
- Every major capability milestone budgets explicit retirement of superseded glue code.
- Whether the 19k-line Vocal Repair (`Chorus`) workbench stays as a loosely coupled module or splits into a sibling standalone app is tracked as a dedicated architectural evaluation before any structural move.
