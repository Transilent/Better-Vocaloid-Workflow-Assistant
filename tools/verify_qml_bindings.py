"""Static QML <-> Python binding, shortcut, and IconPaths glyph audit for CI.

Pure standard-library AST + regex audit (zero PySide6 dependency) that catches:
1. Nonexistent UiIcon glyph literals in src/quick_ui/**/*.qml vs IconPaths.js.
2. Unbound shortcut IDs declared in src/vwa/ui/quick_ux_hub.py.
3. Missing Python @Slot / @Property / Signal members referenced from QML pages.
4. Unknown VwaTheme tokens and missing style-module QML files.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]

PAGE_CONTROLLERS: dict[str, str] = {
    'Main.qml': 'bridge',
    'ComponentsPage.qml': 'bridge',
    'ShellActivityIsland.qml': 'bridge',
    'ShellExitDialogs.qml': 'bridge',
    'ShellSidebar.qml': 'bridge',
    'ShellTopBar.qml': 'bridge',
    'SongHubPopover.qml': 'bridge',
    'SpotlightPalette.qml': 'bridge',
    'StagePeekPopover.qml': 'bridge',
    'DiagnosticsDialog.qml': 'support',
    'GlobalDropOverlay.qml': 'bridge',
    'PreparationPage.qml': 'bridge',
    'PreparationSourcesDialog.qml': 'sources',
    'RecoveryBanner.qml': 'bridge',
    'ResultsPage.qml': 'bridge',
    'RoformerOnnxBar.qml': 'bridge',
    'RoformerRuntimeBar.qml': 'bridge',
    'StartupCards.qml': 'bridge',
    'UiToastStack.qml': 'bridge',
    'TuningPage.qml': 'tuning',
    'TuningCanvas.qml': 'tuning',
    'TuningInspectorPane.qml': 'tuning',
    'TuningToolbar.qml': 'tuning',
    'TuningTimeline.qml': 'tuning',
    'TuningParameterLane.qml': 'tuning',
    'TuningLyricBatchDialog.qml': 'tuning',
    'TuningStyleReferences.qml': 'styleBoard',
    'TuningInlineDistillCard.qml': 'tuning',
    'TuningArrangement.qml': 'tuning',
    'TuningHarmonyDialog.qml': 'tuning',
    'TuningEmptyLauncher.qml': 'tuning',
    'TuningPhraseDirectory.qml': 'tuning',
    'TuningRenderDiffCard.qml': 'tuning',
    'ShortcutSheetDialog.qml': 'ux',
    'ChorusPage.qml': 'chorus',
    'ChorusCanvas.qml': 'chorus',
    'ChorusInspectorPane.qml': 'chorus',
    'ChorusToolbar.qml': 'chorus',
    'ChorusTransportDock.qml': 'chorus',
    'ChorusPairLane.qml': 'chorus',
    'ChorusPitchLane.qml': 'chorus',
    'ChorusTimeline.qml': 'chorus',
    'MixdownPage.qml': 'mixdown',
    'MixdownInspectorPane.qml': 'mixdown',
    'MixdownToolbar.qml': 'mixdown',
    'MixdownTrackDeck.qml': 'mixdown',
    'MixdownTransportDock.qml': 'mixdown',
    'MixdownAlignment.qml': 'mixdown',
    'MixdownEq.qml': 'mixdown',
    'DeliveryPage.qml': 'delivery',
    'ProjectConvertPage.qml': 'converter',
    'ProjectConvertReceiptCard.qml': 'converter',
    'SettingsPage.qml': 'support',
    'SettingsPresetLibrary.qml': 'support',
    'PreparationControls.qml': 'bridge',
    'SettingsControls.qml': 'support',
    'ProjectConvertControls.qml': 'converter',
    'ResultsControls.qml': 'bridge',
    'ComponentsControls.qml': 'bridge',
    'DeliveryControls.qml': 'delivery',
    'PreparationMediaSourceSection.qml': 'bridge',
    'PreparationOutputParamsSection.qml': 'bridge',
    'PreparationLyricsSection.qml': 'bridge',
    'PreparationAdvancedSection.qml': 'bridge',
    'PreparationActionDock.qml': 'bridge',
    'PreparationRecommendationDialog.qml': 'bridge',
    'SettingsGeneralTab.qml': 'support',
    'SettingsHardwareTab.qml': 'support',
    'SettingsStorageTab.qml': 'support',
    'SettingsAgentTab.qml': 'support',
    'SettingsAboutTab.qml': 'support',
    'ProjectConvertForm.qml': 'converter',
    'ResultsTaskList.qml': 'bridge',
    'ResultsDetailPane.qml': 'bridge',
    'ComponentsBundleGrid.qml': 'bridge',
    'ComponentsDetailPane.qml': 'bridge',
    'DeliveryVideoPanel.qml': 'delivery',
    'DeliveryPublicationPanel.qml': 'delivery',
}

CONTROLLER_FILES: dict[str, str] = {
    'bridge': 'src/vwa/ui/quick_bridge.py',
    'songs': 'src/vwa/ui/quick_song_workspace.py',
    'history': 'src/vwa/ui/quick_history.py',
    'delivery': 'src/vwa/ui/quick_delivery.py',
    'ux': 'src/vwa/ui/quick_ux_hub.py',
    'tuning': 'src/vwa/ui/quick_tuning.py',
    'styleBoard': 'src/vwa/ui/quick_style_board.py',
    'chorus': 'src/vwa/ui/quick_chorus.py',
    'mixdown': 'src/vwa/ui/quick_mixdown.py',
    'converter': 'src/vwa/ui/quick_convert.py',
    'support': 'src/vwa/ui/quick_support.py',
    'sources': 'src/vwa/ui/quick_preparation_sources.py',
}

_GLYPH_PROP_RE = re.compile(r'\b(?:glyph|leadingGlyph|trailingGlyph|fileIcon)\s*:\s*"([A-Za-z0-9_]+)"')
_ICON_KEY_RE = re.compile(r'^\s*([A-Za-z0-9_]+)\s*:\s*"M', re.MULTILINE)
_SHORTCUT_ID_RE = re.compile(r"'([a-z0-9_]+)'\s*:\s*\(")
_CTRL_REF_RE = re.compile(r'\b(?:page\.)?controller\.([A-Za-z_][A-Za-z0-9_]*)')
_QML_ID_RE = re.compile(r'\bid\s*:\s*([A-Za-z_][A-Za-z0-9_]*)')
_VISIBLE_CHILD_REF_RE = re.compile(r'\b([A-Za-z_][A-Za-z0-9_]*)\.visible\b')
_QOBJECT_BUILTIN = frozenset({'objectName', 'parent', 'destroy'})


def _extract_python_qt_members(path: Path, _seen: set[Path] | None = None) -> set[str]:
    seen = _seen if _seen is not None else set()
    resolved = path.resolve()
    if resolved in seen or not resolved.is_file():
        return set()
    seen.add(resolved)
    tree = ast.parse(resolved.read_text(encoding='utf-8-sig'), filename=str(resolved))
    members: set[str] = set()
    ui_dir = resolved.parent
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('vwa.ui.'):
            mod_name = node.module.rsplit('.', 1)[-1]
            candidate = ui_dir / f'{mod_name}.py'
            if candidate.is_file():
                # Follow decomposed controller mixin modules (vwa.ui.quick_*).
                if any('Mixin' in alias.name for alias in node.names):
                    members.update(_extract_python_qt_members(candidate, seen))
        elif isinstance(node, ast.FunctionDef):
            for dec in node.decorator_list:
                text = ast.unparse(dec)
                if 'Slot' in text or 'Property' in text:
                    members.add(node.name)
        elif isinstance(node, ast.Assign):
            if isinstance(node.value, ast.Call):
                call_text = ast.unparse(node.value.func)
                if call_text.endswith('Signal') or call_text.endswith('Property'):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            members.add(target.id)
    return members


def check_icon_glyphs(root: Path) -> tuple[int, list[str]]:
    icon_js = root / 'src/quick_ui/core/IconPaths.js'
    valid = set(_ICON_KEY_RE.findall(icon_js.read_text(encoding='utf-8-sig')))
    errors: list[str] = []
    checked = 0
    for qml in sorted((root / 'src/quick_ui').rglob('*.qml')):
        text = qml.read_text(encoding='utf-8-sig')
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith('//'):
                continue
            for match in _GLYPH_PROP_RE.finditer(line):
                name = match.group(1)
                checked += 1
                if name not in valid:
                    rel = qml.relative_to(root).as_posix()
                    errors.append(f'Unknown IconPaths glyph {name!r} at {rel}:{lineno}')
    return checked, errors


def check_shortcuts(root: Path) -> tuple[int, list[str]]:
    ux_path = root / 'src/vwa/ui/quick_ux_hub.py'
    ux_text = ux_path.read_text(encoding='utf-8-sig')
    start = ux_text.find('_SHORTCUTS = {')
    end = ux_text.find('_SHORTCUT_DEFAULTS =', start)
    block = ux_text[start:end] if start >= 0 and end > start else ''
    ids = _SHORTCUT_ID_RE.findall(block)
    all_qml = '\n'.join(p.read_text(encoding='utf-8-sig') for p in (root / 'src/quick_ui').rglob('*.qml'))
    missing = [sid for sid in ids if f'"{sid}"' not in all_qml and f"'{sid}'" not in all_qml]
    errors = [f'Shortcut ID {sid!r} declared in quick_ux_hub._SHORTCUTS is never bound in QML' for sid in missing]
    return len(ids), errors


def _qml_code(text: str) -> str:
    """Mask comments and strings while retaining line numbers for diagnostics."""
    pattern = r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`'
    return re.sub(pattern, lambda match: re.sub(r'[^\n]', ' ', match[0]), text)


def check_theme_tokens(root: Path) -> tuple[int, list[str]]:
    qml_root = root / 'src/quick_ui'
    theme = qml_root / 'VwaTheme/VwaTheme.qml'
    code = _qml_code(theme.read_text(encoding='utf-8-sig'))
    tokens = set(re.findall(r'\bproperty\s+[\w<>]+\s+(\w+)\s*:', code))
    tokens.update(re.findall(r'\b(?:function|signal)\s+(\w+)\s*\(', code))
    errors: list[str] = []
    checked = 0
    for qml in sorted(qml_root.rglob('*.qml')):
        code = _qml_code(qml.read_text(encoding='utf-8-sig'))
        for match in re.finditer(r'\bVwaTheme\s*\.\s*(\w+)', code):
            checked += 1
            token = match[1]
            if token not in tokens:
                lineno = code.count('\n', 0, match.start()) + 1
                rel = qml.relative_to(root).as_posix()
                errors.append(f'Unknown VwaTheme token {token!r} at {rel}:{lineno}')
    return checked, errors


def check_style_modules(root: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    checked = 0
    for module in ('VwaControls', 'VwaTheme'):
        folder = root / 'src/quick_ui' / module
        qmldir = folder / 'qmldir'
        if not qmldir.is_file():
            errors.append(f'Missing style module qmldir: {qmldir.relative_to(root).as_posix()}')
            continue
        for lineno, line in enumerate(qmldir.read_text(encoding='utf-8-sig').splitlines(), 1):
            fields = line.split('#', 1)[0].split()
            if not fields or fields[0] in {'module', 'plugin', 'optional', 'classname', 'typeinfo', 'depends', 'import', 'prefer', 'designersupported', 'static', 'system', 'linktarget'}:
                continue
            checked += 1
            target = folder / fields[-1]
            if target.suffix != '.qml' or not target.is_file():
                rel = qmldir.relative_to(root).as_posix()
                errors.append(f'Missing style module QML file {fields[-1]!r} at {rel}:{lineno}')
    return checked, errors


def check_qml_controller_bindings(root: Path) -> tuple[int, list[str]]:
    py_members = {
        key: _extract_python_qt_members(root / rel) | _QOBJECT_BUILTIN
        for key, rel in CONTROLLER_FILES.items()
    }
    errors: list[str] = []
    checked_refs = 0

    for qname, cname in PAGE_CONTROLLERS.items():
        qpath = root / 'src/quick_ui' / qname
        if not qpath.is_file():
            continue
        text = qpath.read_text(encoding='utf-8-sig')
        refs = sorted(set(_CTRL_REF_RE.findall(text)))
        checked_refs += len(refs)
        known = py_members[cname]
        for ref in refs:
            if ref not in known:
                errors.append(f'{qname} references missing {cname}.{ref}')

    # Verify direct bridge.* references in Main.qml & core/*.qml
    main_files = [root / 'src/quick_ui/Main.qml', *sorted((root / 'src/quick_ui/core').rglob('*.qml'))]
    bridge_re = re.compile(r'\bbridge\.([A-Za-z_][A-Za-z0-9_]*)')
    for qpath in main_files:
        if not qpath.is_file():
            continue
        refs = sorted(set(bridge_re.findall(qpath.read_text(encoding='utf-8-sig'))))
        checked_refs += len(refs)
        for ref in refs:
            if not ref.startswith('on') and ref not in py_members['bridge']:
                errors.append(f'{qpath.name} references missing bridge.{ref}')

    return checked_refs, errors


def check_parent_child_visible_deadlocks(root: Path) -> tuple[int, list[str]]:
    """Detect QML parent `visible:` bindings that depend on a descendant's `.visible`.

    In Qt Quick, `child.visible` returns effective visibility (`ownVisible && parent.visible`).
    Once the parent becomes `visible: false`, no child can emit `visibleChanged(true)`,
    permanently deadlocking the entire subtree invisible.
    """
    errors: list[str] = []
    checked = 0
    for qml in sorted((root / 'src/quick_ui').rglob('*.qml')):
        lines = qml.read_text(encoding='utf-8-sig').splitlines()
        # Stack of (open_brace_depth, visible_bindings: list[(lineno, referenced_ids)], child_ids: set[str])
        stack: list[tuple[int, list[tuple[int, set[str]]], set[str]]] = []
        depth = 0
        for lineno, raw in enumerate(lines, 1):
            code = raw.split('//', 1)[0]
            opens = code.count('{')
            closes = code.count('}')
            if opens:
                for _ in range(opens):
                    depth += 1
                    stack.append((depth, [], set()))
            if stack:
                # Record id declared directly on current object into its parent's descendant set
                for m in _QML_ID_RE.finditer(code):
                    cid = m.group(1)
                    for ancestor in stack[:-1]:
                        ancestor[2].add(cid)
                # Record `visible: ... <id>.visible ...` bindings on the current object
                m_vis = re.search(r'(?<!\.)\bvisible\s*:\s*(.+)', code)
                if m_vis:
                    checked += 1
                    refs = set(_VISIBLE_CHILD_REF_RE.findall(m_vis.group(1)))
                    if refs:
                        stack[-1][1].append((lineno, refs))
            if closes:
                for _ in range(closes):
                    if stack:
                        _d, vis_bindings, desc_ids = stack.pop()
                        for vline, refs in vis_bindings:
                            deadlocked = sorted(refs & desc_ids)
                            if deadlocked:
                                rel = qml.relative_to(root).as_posix()
                                errors.append(
                                    f'Parent-to-child visible deadlock at {rel}:{vline} '
                                    f'(references descendant .visible: {", ".join(deadlocked)})'
                                )
                    depth = max(0, depth - 1)
    return checked, errors


_INLINE_OBJECT_SEMI_RE = re.compile(r'\b[a-z][A-Za-z0-9_]*\s*:\s*[A-Z][A-Za-z0-9_.]*\s*\{[^}]*\}\s*;')


def check_inline_object_semicolons(root: Path) -> tuple[int, list[str]]:
    """Reject Qt 6 QML syntax error: trailing ';' after inline object property binding."""
    errors: list[str] = []
    checked = 0
    for qml in sorted((root / 'src/quick_ui').rglob('*.qml')):
        checked += 1
        rel = qml.relative_to(root).as_posix()
        for lineno, raw in enumerate(qml.read_text(encoding='utf-8-sig').splitlines(), 1):
            code = raw.split('//', 1)[0]
            if _INLINE_OBJECT_SEMI_RE.search(code):
                errors.append(
                    f'Illegal semicolon after inline QML object binding at {rel}:{lineno} '
                    '(split across lines instead of `prop: Type { ... };`)'
                )
    return checked, errors


def verify(root: Path = ROOT) -> dict[str, int]:
    root = Path(root).resolve()
    glyph_count, glyph_errs = check_icon_glyphs(root)
    shortcut_count, shortcut_errs = check_shortcuts(root)
    ref_count, ref_errs = check_qml_controller_bindings(root)
    vis_count, vis_errs = check_parent_child_visible_deadlocks(root)
    theme_count, theme_errs = check_theme_tokens(root)
    module_count, module_errs = check_style_modules(root)
    _qml_files, semi_errs = check_inline_object_semicolons(root)
    errors = [*glyph_errs, *shortcut_errs, *ref_errs, *vis_errs, *theme_errs, *module_errs, *semi_errs]
    if errors:
        raise ValueError('QML binding audit failed:\n  - ' + '\n  - '.join(errors))
    return {
        'glyphs': glyph_count,
        'shortcuts': shortcut_count,
        'controller_refs': ref_count,
        'visible_bindings': vis_count,
        'theme_refs': theme_count,
        'style_module_entries': module_count,
    }


def main() -> int:
    try:
        stats = verify(ROOT)
    except (OSError, ValueError) as exc:
        print(f'FAIL verify_qml_bindings: {exc}', file=sys.stderr)
        return 1
    print(
        f"PASS verify_qml_bindings (glyphs={stats['glyphs']}, "
        f"shortcuts={stats['shortcuts']}, controller_refs={stats['controller_refs']}, "
        f"theme_refs={stats['theme_refs']}, style_module_entries={stats['style_module_entries']})"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
