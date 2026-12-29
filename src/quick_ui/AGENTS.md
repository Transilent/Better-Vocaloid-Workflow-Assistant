# Qt Quick UI Rules (`src/quick_ui/`)

1. **Zero QML warnings**: Every view must mount cleanly with 0 QML console warnings under offscreen and desktop Qt 6.
2. **Verified icons only**: Every `UiIcon` / `glyph` / `leadingGlyph` / `trailingGlyph` name MUST exist in `src/quick_ui/core/IconPaths.js`. Never guess glyph names.
3. **Trilingual i18n parity**: Every new user-visible Chinese string passed to `t()`, `vwaTr()`, or `qsTr()` MUST have matching `en` and `ja` translations in `assets/i18n/{en,ja}/*.json` and pass `python -B tools/extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0`.
4. **UiSlider & binding integrity**: Never imperatively overwrite bound slider `value` properties in a way that breaks live QML bindings after track switches or drags; test continuous drag behavior.
5. **Continuous curve rendering**: `TuningParameterLane.qml` and `ChorusPitchLane.qml` must render continuous curves (never regress to disconnected scatter dots).
6. **UI responsiveness**: Never run blocking file I/O, FFmpeg, DSP, or model inference on the UI thread; delegate through controller slots backed by domain `WorkerLane`s.
7. **Loader, shader & acyclic-import safety** (PM-003, PM-050, PM-056):
   - NEVER enable `Loader { asynchronous: true }` on `Main.qml:PageLoader` or `SettingsPage.qml:TabPane` (causes Qt 6.10.3 `QV4::Heap::Object::prototype` `0xc0000005` crashes on rapid navigation/scroll); use `Qt.callLater` deferred synchronous loading.
   - Keep `src/quick_ui/core/` strictly acyclic leaf atoms/molecules — NEVER `import ".."` from `core/`.
   - Never bind `UiDialog.qml` to `VwaTheme.backdropSource` (`shellBackdropProxy`) or dynamically toggle nested `ShaderEffectSource`/`MultiEffect` inside `shellBackdropProxy`; keep `keepBlurMounted: true` on persistent floating docks and gate all page `DropArea`s & canvas shortcuts on `!VwaTheme.hasActiveModal` / `!VwaTheme.hasActiveOverlay`.
   - When refactoring `Loader`s, preserve `Layout.fillWidth` / `Layout.*` on the outer `Loader` (not inside `sourceComponent` root) and pair `FileDialog.currentFolder` with `selectedFile`.
8. **Dark-first Prism Frost Liquid Glass & Anti-Clutter Guardrails** (archived spec: `docs/archive/UiRedesignLiquidGlassPlan.zh-CN.md`):
   - **No modal-on-modal & no raw `Dialog`**: Every blocking dialog must use `UiDialog` (never raw `Dialog` or hardcoded dark scrims) and chain transitions via `openAfterClosed()`; prefer inline expansion, `UiInspectorDrawer`, or anchored `UiPopover` for lightweight edits.
   - **No nested cards & no manual-style wall of text**: Never nest `UiCard`/`UiGroupedSection` inside another bordered card; keep inline `detail` text concise and reserve `shellDockOccupiedHeight` on scrollable scaffolds.
   - **No global right push sidebar**: The legacy `ArtifactDrawer` right sidebar is retired in favor of `SongHubPopover` + `StagePeekPopover`; do not reintroduce a persistent right push drawer. Preserve `UiSegmentedControl.qml` styling.
   - **Liquid Glass fidelity (`CNDY1390/liquid-glass-surfaces`)**: Keep dark mode as the default release baseline, reserve optical refraction/specular bevels for floating chrome & interactive pills (Layer 2/3), and keep static content surfaces (Layer 1) calm matte without heavy rims.
