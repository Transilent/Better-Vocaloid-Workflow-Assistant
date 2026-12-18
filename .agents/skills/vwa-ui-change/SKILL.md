---
name: vwa-ui-change
description: Safely edit Qt Quick QML views, UI icons, i18n strings, in-app docs, and desktop preview assets in VWA. Use whenever modifying src/quick_ui/ or src/vwa/ui/.
---

# VWA UI / QML Change Checklist

1. **Icons**: Only use glyphs that exist in `src/quick_ui/core/IconPaths.js`.
2. **Qt 6 Markdown / RichText link contrast**: Do not rely on `TextEdit.palette.link` or `Text.linkColor` for `MarkdownText` (Qt 6 emits inline `color:#0000ff`). Convert via `QTextDocument.toHtml()` and explicitly replace `color:` inside `<a ...><span style="...">` (see `QuickBridge.userManualHtml`).
3. **Windows `openUrl` guard**: Always wrap local file paths with `strip_extended_prefix(...)` before `QDesktopServices.openUrl(QUrl.fromLocalFile(...))`.
4. **No nested native dialogs**: Never call `FileDialog.open()` / `FolderDialog.open()` inside another dialog's `onAccepted`.
5. **Trilingual i18n**:
   - Add `en` and `ja` translations in `assets/i18n/{en,ja}/*.json` (sorted keys, LF `\n`).
   - When removing UI strings, run `python -B tools/extract_i18n.py --prune-unused` so `test_i18n.py` reports 0 unused keys.
6. **Manifests & preview**:
   - If adding/removing/renaming any `.py`/`.qml`/`.js`, run `python -B tools/sync_package_manifests.py --write`.
   - Run `.\VWA.ps1 sync-preview` before desktop testing (also syncs `docs/QuickStart.zh-CN.md`, `UserGuide.zh-CN.md`, `ROADMAP.md`, and `docs/images/manual/*.png`).
7. **Verify**:
   ```powershell
   .\VWA.ps1 run-test test_i18n test_wave3_qml_zero_warning_gate
   .\VWA.ps1 check
   ```
   - Before a release (not on every edit), refresh manual screenshots with `.\VWA.ps1 py -B tools/capture_manual_screenshots.py` and visually inspect changed screens.
