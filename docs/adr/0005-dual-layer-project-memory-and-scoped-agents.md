# ADR-0005: Dual-Layer Project Memory & Scoped `AGENTS.md` for Multi-Agent Continuity

- **Status**: Accepted
- **Anchor**: `AGENTS.md`, `CLAUDE.md`, `docs/invariants.json`, `tools/verify_invariants.py`, `tools/verify_qml_bindings.py`

## Context
Keeping all rules, invariants, and architectural notes solely in an external machine-local maintenance directory caused immediate context loss whenever a contributor cloned GitHub `main`, switched agents (Codex / Antigravity / Claude Code), or worked in a separate checkout. Conversely, committing machine-specific paths, runtime logs, or private session handoffs into Git pollutes open-source history.

## Decision
Split project continuity cleanly into two layers:
1. **Repository-canonical public memory (in Git, CI-enforced)**:
   - Concise root `AGENTS.md` + thin `CLAUDE.md` bridge + 4 scoped domain `AGENTS.md` files (`src/vwa/chorus/`, `src/vwa/ui/`, `src/quick_ui/`, `packaging/`).
   - Machine-checkable `docs/invariants.json` validated on every PR by `tools/verify_invariants.py` (0 broken anchors).
   - Static QML ↔ Python / IconPaths / shortcut guard in `tools/verify_qml_bindings.py`.
   - Concise 1-page ADRs under `docs/adr/`.
2. **Machine-local private state (outside Git, disposable/prunable)**:
   - Local tool paths (`paths.json`), CUDA/Qt6 preview sync (`VWA.ps1 sync-preview` & `doctor`), short-lived experimental worktrees (`VWA.ps1 worktree new/close`), and rolling session handoffs (`work/handoffs/`).

## Consequences & Guardrails
- Any human contributor or AI agent gets the complete architectural brain immediately upon `git clone`.
- CI prevents invariants, icon glyphs, shortcuts, and QML bindings from silently rotting over time.
