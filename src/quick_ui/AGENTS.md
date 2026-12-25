# Qt Quick UI Rules (`src/quick_ui/`)

1. **Zero QML warnings**: Every view must mount cleanly with 0 QML console warnings under offscreen and desktop Qt 6.
2. **Verified icons only**: Every `UiIcon` / `glyph` / `leadingGlyph` / `trailingGlyph` name MUST exist in `src/quick_ui/core/IconPaths.js`. Never guess glyph names.
3. **Trilingual i18n parity**: Every new user-visible Chinese string passed to `t()`, `vwaTr()`, or `qsTr()` MUST have matching `en` and `ja` translations in `assets/i18n/{en,ja}/*.json` and pass `python -B tools/extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0`.
4. **UiSlider & binding integrity**: Never imperatively overwrite bound slider `value` properties in a way that breaks live QML bindings after track switches or drags; test continuous drag behavior.
5. **Continuous curve rendering**: `TuningParameterLane.qml` and `ChorusPitchLane.qml` must render continuous curves (never regress to disconnected scatter dots).
6. **UI responsiveness**: Never run blocking file I/O, FFmpeg, DSP, or model inference on the UI thread; delegate through controller slots backed by domain `WorkerLane`s.
7. **Loader & bulk-layout integrity**: When wrapping QML blocks in `Loader` or refactoring layouts, never bulk-strip `Layout.fillWidth` / `Layout.*` properties; verify stripped-indent `Layout.*` parity, keep `FileDialog.currentFolder` paired with `selectedFile`, and guard key views with offscreen geometry non-overlap assertions.
