# ADR-0004: Silent Resumable Updates (`< 150 MB`) & Backward-Compatible Catalogs

- **Status**: Accepted
- **Anchor**: `src/vwa/app/updater.py`, `src/vwa/ui/quick_support.py`, `tools/build_update_catalog.py`

## Context
Interrupting creators mid-session with mandatory update dialogs hurts desktop UX, while silently downloading multi-hundred-MB full packages without consent wastes bandwidth. Meanwhile, installed v0.4.0, v1.x, v2.x, and v3.x/v4.x clients all read `release-assets.json` with different historical schemas.

## Decision
1. Run an idle-yielding `silent_update_lane` that downloads eligible updates **under 150 MB** automatically in the background using `.partial` files + HTTP `Range` resumption and SHA-256 verification.
2. For updates **>= 150 MB**, show a non-intrusive opt-in banner rather than auto-downloading.
3. Once verified and staged, prompt via `shellPendingUpdateBanner` on next launch to flush all drafts (`saveAllAndFlush()`) and restart into the update cleanly.
4. Preserve simultaneous backward-compatible schemas in `release-assets.json` and dual-channel (`stable` / `beta`) graduation via `channels.json`.

## Consequences & Guardrails
- Covered by `tests/test_updater_and_infra_upgrade.py`, `tests/test_update_channels.py`, and `tests/test_updates.py`.
- Protected by `packaging/AGENTS.md` and `docs/invariants.json`.
