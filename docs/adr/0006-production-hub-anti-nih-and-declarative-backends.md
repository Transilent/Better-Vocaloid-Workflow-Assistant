# ADR-0006: Song Production Hub Positioning, Scout-Before-Build Gate & Evidence-Gated Backends

- **Status**: Accepted (Audited & Revised 2026-12-20; Decision 5 partially superseded by [ADR-0007](0007-whitebox-vocal-pivot-and-phrase-centric-editing.md) on 2026-12-23)
- **Date**: 2026-12-20
- **Anchor**: `AGENTS.md`, `docs/ROADMAP.md`, `.agents/skills/vwa-tech-scout/SKILL.md`, `docs/invariants.json`

## Context
During VWA 4.0's rapid expansion, several structural pains emerged:
1. **Fragmented separation stack & checkpoint hazards**: Separation logic spanned four separate scripts (`mdx.py`, `roformer.py`, `roformer_onnx.py`, `roformer_onnx_component.py`), while in-place overwrites in `pipeline.py` (`duality_karaoke` pass2 and mandatory `vocal_partition.repair()`) invalidated earlier stage checkpoints and destroyed immutable baselines.
2. **Thin editor bridges & unsafe live-GUI concurrency**: Only `chorus_ops` exposed fine-grained Agent controls, while offline MCP disk writes could silently race with unsaved desktop GUI memory states.
3. **NIH drift & runtime bloat risks**: Format adapters grew past 11,000 lines alongside LibreSVIP, legacy PyTorch CUDA wheels cost 6.14 GB (`deprecated: true`), and unvetted upstream models risked reintroducing PyTorch dependencies or incompatible non-commercial licenses (`CC BY-NC-SA 4.0`) into default bundles.

## Decision
1. **Product Positioning**: Focus VWA as a **Song Production Hub & Open Orchestration Bridge** anchored by **Cross-Engine White-Box Vocal Mimicry (next-gen open VocaListener)**—translating reference vocals into editable curves across SynthV, OpenUtau, TuneLab, VOCALOID, and ACE Studio, explicitly rejecting black-box voice cloning and never competing head-on with full synthesis editors or DAWs.
2. **Mandatory Scout-Before-Build Gate**: Enforce Rule 7 in `AGENTS.md` and `.agents/skills/vwa-tech-scout/SKILL.md` (15-minute upstream & license check + explicit Adopt / Wrap / Port Algorithm / Build decision).
3. **ONNX-First Isolated Separation & Evidence-Gated Promotion**:
   - Production separation runs strictly in isolated ONNX Runtime workers (DirectML/WebGPU/CPU). `pymss` / PyTorch is an optional external research/reference backend only; **no production separation preset may require PyTorch or CUDA**.
   - Separation stages (`pass1`, `pass2`, `partition`) persist immutable stage outputs with full weight/adapter SHA-256 signatures before atomic publication to `job/audio/`, with optional leakage correction decoupled from MIDI shared-note suppression.
   - Model recommendations are strictly gated by exact weight contract, output semantics, real-device qualification (`inference_verified` + `device_qualified`), license audit, and matched-level blind listening.
4. **Host Capability Negotiation**: Cross-engine expression mapping and editor bridges (`commonnote`, REAPER `.rpp`, TuneLab CLI, SynthV 2 Pro Lua bridge) negotiate actual host/voicebank capabilities and emit explicit partial-mapping or degradation receipts instead of assuming universal parameter schemas or unverified auto-bounce APIs.
5. **Qt-Free Shared Command Layer** *(partially superseded by [ADR-0007](0007-whitebox-vocal-pivot-and-phrase-centric-editing.md))*: Song-Level MCP 2.0 and desktop editing share a Qt-free domain command layer (`song_commands`, `song_revision`, `command_journal`), with idempotency keys (`command_id`) and optimistic revision checks (`if_revision`). The originally planned Stage 5 local-mailbox live GUI bridge has been **retired** in ADR-0007 in favor of focusing VWA on white-box vocal acoustics, phrase-centric review/styling, and external editor handoff.

## Alternatives Rejected
- Pulling `pymss` / PyTorch back into default production separation (reintroduces multi-GB runtime bloat and cross-vendor deployment failures).
- Promoting unexported `.ckpt` weights, misclassified `vocals/other` models as karaoke splitters, or `CC BY-NC-SA` models as default bundled components.
- Letting external MCP processes mutate disk project files while an unsaved desktop GUI session is open.
- Splitting the ~19k-line Chorus workbench into a separate distributed sister product before proving independent user demand and shared-runtime upgrade safety (stay with progressive same-repo decoupling first).

## Consequences & Guardrails
- Core installers remain lightweight and cross-vendor (NVIDIA/AMD/Intel/CPU) without PyTorch regressions.
- Every major capability milestone budgets explicit retirement of superseded glue code and updates stale invariants (`runtime.amd_roformer_onnx_isolation`) so CI guards always reflect current truth.
