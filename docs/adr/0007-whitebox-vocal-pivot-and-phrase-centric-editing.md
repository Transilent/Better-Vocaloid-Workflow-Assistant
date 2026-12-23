# ADR-0007: White-Box Vocal Engine Pivot, Shared Acoustic Core & Phrase-Centric Editing

- **Status**: Accepted
- **Date**: 2026-12-23
- **Anchor**: `docs/ROADMAP.md`, `tests/test_architecture_guards.py`, `src/vwa/analysis/`, `src/vwa/preparation/lyrics_sources.py`
- **Partially Supersedes**: `ADR-0006` Decision 5 (retires the Stage 5 Desktop GUI Command Bridge mailbox)

## Context
After shipping Stage 1–4B (`ScoreEditEngine`, 6-host sparse codecs, and `vwa-mcp` on PyPI / Official MCP Registry), a code and product audit revealed three structural mismatches:
1. **Heavyweight editor mismatch**: The tuning workspace grew to ~32k lines (~3x Preparation), yet without commercial voicebank synthesis inside VWA, hand-drawing curves in a silent piano roll cannot compete with SynthV / ACE / OpenUtau / TuneLab, while review actions suffered silent click/edit failures.
2. **Middleman risk in Agent tooling**: Commercial editors increasingly expose native MCP/bridges (e.g., `tunelab mcp`, `synthv-agent-bridge`). Building a local GUI mailbox bridge (Stage 5) to drive VWA's silent piano roll would duplicate editor CRUD without a defensible moat.
3. **Underused existing assets**: `src/vwa/chorus/` already houses mature pure-NumPy score matching (`chorus_score_match.py`), local-scale/body-pitch/phrase analysis (`chorus_analysis.py`), and dual-audio phoneme alignment (`chorus_precision.py`), while `lyrics_sources.py` fetched NetEase `YRC`/`LRC` timestamps only to strip word timings and newlines.

## Decision
1. **White-Box Vocal Three-Layer Positioning**: Center VWA on what commercial editors and text-only LLMs cannot do alone—**Signal-Level White-Box** (separation, pitch/breath/energy/phoneme extraction) → **Performance & Style-Gene White-Box** (authoritative phrases, sparse control curves, portable JSON Style Recipes distilled from real vocals for humans and audio-blind LLMs) → **Compiler & Acoustic Critic White-Box** (lossless cross-host sparse compilation + rendered-vs-reference vocal acoustic diff).
2. **Cancel Stage 5 GUI Mailbox Bridge & Retire Heavy Piano Roll Ambitions**: Keep Qt-free shared commands, revision checks, and idempotency for offline `song_ops`, but **cancel the Stage 5 GUI mailbox bridge** and stop expanding VWA into a silent full-featured DAW.
3. **Downstream-Safe Reuse of Chorus Core**: Extract pure acoustic/music-theory/matching kernels from `chorus_score_match.py` and `chorus_analysis.py` down into shared `src/vwa/analysis/` modules (`score_matching.py`, `vocal_structure.py`), keeping `src/vwa/chorus/` as thin re-exports so `test_core_domains_do_not_import_chorus` and `SCC == 0` remain intact.
4. **Authoritative-First Phrase Segmentation & Punctuation Preservation**: Preserve full NetEase `YRC` word/line timestamps, `LRC` cues, and raw punctuation/newlines in Preparation lyric inputs; segment phrases by authoritative sources first (`YRC/LRC` → punctuated text → acoustic/score fallback), letting algorithms only calibrate offset, trim interlude tails, and split extreme >12s legato runs.
5. **Product UX Convergence**:
   - **Preparation**: Dual top-level tabs (`Auto-Transcribe from Audio` vs `Inject Reference Vocal into Existing Score`, preserving original notes/lyrics 100%).
   - **Tuning → Phrase-Focused Review & Multi-Style Arrangement**: Left phrase list + right 4–8s focused mini-roll (`±1.5s` context), auditioning with `Reference Vocal` / `Reference + Soft Piano` / `Piano Only` (**no pitch-shifted vocal audition**), 5 reliable atomic note fixes + edge-drag/double-click add + re-lyric alignment, plus track-default + phrase-capsule multi-style cards and one-click handoff to external editors.

## Alternatives Rejected
- Porting TuneLab (C#/Avalonia, GPL-3.0) or OpenUtau UI into VWA (license/stack mismatch and still lacks licensed voicebank synthesis).
- Pitch-shifting real vocal stems during review audition (sounds unnatural and degrades pitch error detection).
- Dropping StyleWorkshop entirely (its note-relative Style Recipe concept is essential for reusable white-box styling and audio-blind LLM orchestration).

## Consequences & Guardrails
- Phase A prioritizes shared acoustic/matching extraction, authoritative phrase segmentation, review silent-failure eradication, and existing-score reference injection before Phase B UI consolidation and Phase C render-diff & white-box MCP upgrades.
- All Chorus isolation, zero-SCC, and `src/vwa/mcp/*.py <= 500` guardrails stay strictly enforced in CI.
