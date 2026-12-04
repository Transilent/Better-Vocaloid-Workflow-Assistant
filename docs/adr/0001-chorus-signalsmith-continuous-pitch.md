# ADR-0001: Signalsmith Stretch 8 kHz & Unified Continuous Pitch Pipeline

- **Status**: Accepted
- **Anchor**: `src/vwa/chorus/chorus_pitch_dsp.py`, `src/vwa/chorus/chorus_audio.py`

## Context
Early vocal pitch repair switched between different engines/window sizes depending on whether an edit was automatic, manual, split, or hand-drawn. This caused audible clicks at note splits, neighbor perturbation across silences, and severe 65/100 Hz low-band rumble (2x–4x RMS) whenever Signalsmith Stretch ran with default/lowered tonality limits.

## Decision
1. Lock Signalsmith Stretch to `tonalityLimit = 8000 Hz` and `formants = 1` as the default vocal pitch engine.
2. Compile **all** pitch edits (auto, manual, split, hand-drawn) through a single unified pipeline: `compile_pitch_spans()` → `render_continuous_pitch()`.
3. Enforce bit-exact PCM identity when splitting a note without changing its pitch curve, and strict isolation between non-continuous voiced spans.

## Alternatives Rejected
- Per-edit-type DSP branching (breaks continuity and creates boundary artifacts).
- Default/low `tonalityLimit` (introduces measurable low-band mud in sustained vocal passages).

## Consequences & Guardrails
- Protected by domain invariants `chorus.signalsmith.tonality_8khz`, `chorus.pitch.unified_span_path`, and `chorus.pitch.split_and_neighbor_exact` in `docs/invariants.json` and `src/vwa/chorus/AGENTS.md`.
- Cross-session CAS cache stays disabled under `BVWA_TESTING=1` unless `VWA_CAS_CACHE_DIR` is explicitly set.
