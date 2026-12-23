# Architecture Decision Records (ADRs)

Short, durable 1-page records explaining **why** VWA 4.0 is designed the way it is—so future contributors and AI agents do not repeat hard-won mistakes.

| ID | Title | Status |
|---|---|---|
| [ADR-0001](0001-chorus-signalsmith-continuous-pitch.md) | Signalsmith Stretch 8 kHz & Unified Continuous Pitch Pipeline | Accepted |
| [ADR-0002](0002-workerlane-isolation-and-page-hibernation.md) | 8-Domain WorkerLane Isolation & Page Leave Hibernation | Accepted |
| [ADR-0003](0003-song-centric-handoffs-and-draft-boundaries.md) | Song-Centric State, Zero-Race Navigation & Zero Orphan `jobs/` | Accepted |
| [ADR-0004](0004-silent-resumable-updates-and-catalog-compat.md) | Silent Resumable Updates (`< 150 MB`) & Backward-Compatible Catalogs | Accepted |
| [ADR-0005](0005-dual-layer-project-memory-and-scoped-agents.md) | Dual-Layer Project Memory & Scoped `AGENTS.md` for Multi-Agent Continuity | Accepted |
| [ADR-0006](0006-production-hub-anti-nih-and-declarative-backends.md) | Song Production Hub Positioning, Scout-Before-Build Gate & Declarative Backends | Accepted |
| [ADR-0007](0007-whitebox-vocal-pivot-and-phrase-centric-editing.md) | White-Box Vocal Engine Pivot, Shared Acoustic Core & Phrase-Centric Editing | Accepted |

## Adding a New ADR
Keep each ADR under ~60 lines: **Context → Decision → Alternatives Rejected → Consequences & Guardrails**.
