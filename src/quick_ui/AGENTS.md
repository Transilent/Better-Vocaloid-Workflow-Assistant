# Qt Quick UI Rules (`src/quick_ui/`)

1. **Zero QML warnings**: Every view must mount cleanly with 0 QML console warnings under offscreen and desktop Qt 6.
2. **Verified icons only**: Every `UiIcon` / `glyph` / `leadingGlyph` / `trailingGlyph` name MUST exist in `src/quick_ui/core/IconPaths.js`. Never guess glyph names.
3. **Trilingual i18n parity**: Every new user-visible Chinese string passed to `t()`, `vwaTr()`, or `qsTr()` MUST have matching `en` and `ja` translations in `assets/i18n/{en,ja}/*.json` and pass `python -B tools/extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0`.
4. **UiSlider & binding integrity**: Never imperatively overwrite bound slider `value` properties in a way that breaks live QML bindings after track switches or drags; test continuous drag behavior.
5. **Continuous curve rendering**: `TuningParameterLane.qml` and `ChorusPitchLane.qml` must render continuous curves (never regress to disconnected scatter dots).
6. **UI responsiveness**: Never run blocking file I/O, FFmpeg, DSP, or model inference on the UI thread; delegate through controller slots backed by domain `WorkerLane`s.
7. **Loader & bulk-layout integrity**: When wrapping QML blocks in `Loader` or refactoring layouts, never bulk-strip `Layout.fillWidth` / `Layout.*` properties; verify stripped-indent `Layout.*` parity, keep `FileDialog.currentFolder` paired with `selectedFile`, and guard key views with offscreen geometry non-overlap assertions.
8. **Dark-first Liquid Glass & Anti-Clutter Guardrails** (see `docs/UiRedesignLiquidGlassPlan.zh-CN.md`):
   - **No modal-on-modal & no raw `Dialog`**: Every blocking dialog must use `UiDialog` (never raw `Dialog` or hardcoded dark scrims) and chain transitions via `openAfterClosed()`; prefer inline expansion, non-blocking sheets, or anchored glass popovers over fullscreen dimming for lightweight edits.
   - **No nested cards & no manual-style wall of text**: Never nest `UiCard`/`UiGroupedSection` inside another bordered card; keep inline `detail` text concise (move long explanations to hover tooltips/help text) and avoid duplicating status/progress across multiple surfaces.
   - **No new features in global right `ArtifactDrawer`**: The push-layout global right artifact sidebar is scheduled for retirement in favor of `SongHubPopover` + enhanced `StagePeekPopover` (Wave U2).
   - **Liquid Glass fidelity (`CNDY1390/liquid-glass-surfaces`)**: Keep dark mode as the default release baseline, reserve true optical refraction/G2 continuous corners/specular bevels for floating chrome & interactive pills (Layer 2/3), and keep static content surfaces (Layer 1) calm matte without heavy rims.
