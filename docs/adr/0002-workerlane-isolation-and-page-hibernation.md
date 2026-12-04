# ADR-0002: 8-Domain WorkerLane Isolation & Page Leave Hibernation

- **Status**: Accepted
- **Anchor**: `src/vwa/ui/quick_bridge.py`, `src/vwa/ui/quick_chorus.py`, `src/vwa/ui/quick_mixdown.py`

## Context
During the VWA 4.0 consolidation, multiple studios shared background worker channels and kept 30 Hz audio polling timers / WASAPI preview sessions active after navigation. Navigating from Chorus mid-edit into Mixdown caused permanent loading deadlocks and UI contention.

## Decision
1. Isolate background execution into **8 distinct domain `WorkerLane`s** (`processing`, `tuning`, `tuning-curves`, `style-board`, `chorus`, `mixdown`, `delivery`, `project_convert`) plus a dedicated low-priority `silent_update_lane` that yields while work is active.
2. Invoke explicit `leave()` lifecycle hooks when leaving `Chorus` or `Mixdown` to pause playback, cancel incomplete preview loads, and sleep 30 Hz timers.
3. Expose global `saveAllAndFlush()` and `safeSaveAndClose()` controls in `Main.qml` so users can safely persist all stages and exit cleanly from any page.

## Alternatives Rejected
- Global single worker queue (causes cross-page blocking and deadlocks).
- Destroying page controllers on every navigation (destroys editing state and resident audio sessions).

## Consequences & Guardrails
- Verified under 20x rapid-switch contention torture testing (Chorus → Mixdown `live_ready` in ~2.3s, 0 QML warnings).
- Documented in `src/vwa/ui/AGENTS.md`.
