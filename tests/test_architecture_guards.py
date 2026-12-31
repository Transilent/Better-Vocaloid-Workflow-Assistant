"""AST-based architectural guardrails to prevent backend regressions."""
from __future__ import annotations

import ast
from functools import cache
from itertools import chain
import gc
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT
TESTS_DIR = ROOT / 'tests'
for directory in (SRC, TESTS_DIR):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

# Ratchet ceiling for circular imports across application modules.
# Both direct 2-way pairs AND multi-hop Tarjan SCCs are locked at 0.
MAX_CIRCULAR_IMPORT_PAIRS = 0
MAX_SCC_COUNT = 0

HEAVY_FORBIDDEN_IN_STARTUP = frozenset({'torch', 'onnxruntime', 'scipy', 'librosa', 'playwright'})
QT_MODULES = frozenset({'PySide6', 'PyQt6', 'PyQt5'})


# One read-only snapshot per isolated guard run. Never mutate the shared trees.
@cache
def _text(path: Path) -> str:
    return path.read_text(encoding='utf-8')


@cache
def _tree(path: Path) -> ast.Module:
    return ast.parse(_text(path), filename=str(path))


@cache
def _nodes(path: Path):
    # Index each tree once. Only guards concerned with module-level order read tree.body.
    groups = {kind: [] for kind in (ast.Import, ast.ImportFrom, ast.Call, ast.ExceptHandler,
                                    ast.BinOp, ast.Attribute, ast.Constant)}
    pending = [_tree(path)]
    while pending:
        node = pending.pop()
        kind = type(node)
        group = groups.get(kind)
        if group is not None:
            group.append(node)
        # Names and literals have no descendants of interest (only context or scalar data).
        if kind is ast.Name or kind is ast.Constant or not isinstance(node, ast.AST):
            continue
        for field in node._fields:
            value = getattr(node, field, None)
            if isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, ast.AST):
                pending.append(value)
    return {kind: tuple(nodes) for kind, nodes in groups.items()}


@cache
def _iter_source_py():
    modules = sorted(path for path in (SRC / 'vwa').rglob('*.py') if path.name != '__init__.py')
    return (SRC / 'launch.py', *modules)


def _imports(path: Path):
    nodes = _nodes(path)
    return chain(nodes[ast.Import], nodes[ast.ImportFrom])


def test_core_domains_do_not_import_chorus():
    offenders = []
    for domain in ('app', 'analysis', 'preparation', 'tuning', 'mixdown', 'delivery', 'formats', 'state'):
        for path in (SRC / 'vwa' / domain).rglob('*.py'):
            for node in _imports(path):
                if isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = path.relative_to(SRC).parts[:-node.level] if node.level else ()
                    prefix = '.'.join((*base, node.module or '')).rstrip('.')
                    names = [prefix + '.' + item.name for item in node.names]
                else:
                    continue
                if any(name == 'vwa.chorus' or name.startswith('vwa.chorus.') for name in names):
                    offenders.append(f'{path.relative_to(SRC)}:{node.lineno}')
    assert not offenders, offenders


def assert_no_qt_loaded():
    loaded = [name for name in sys.modules if name.split('.')[0] in QT_MODULES]
    assert not loaded, loaded


def test_no_qt_in_domain_modules():
    offenders = []
    for path in _iter_source_py():
        mod = path.stem
        if path.parent.name == 'ui' or mod in ('launch', 'main', 'gui', 'app', 'desktop'):
            continue
        for node in _imports(path):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split('.')[0] in QT_MODULES:
                        offenders.append(path.name)
                        break
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split('.')[0] in QT_MODULES:
                    offenders.append(path.name)
                    break
    assert not offenders, f'Domain/DSP modules must not import Qt: {sorted(set(offenders))}'


def test_no_silent_except_exception():
    offenders = []
    for path in _iter_source_py():
        for node in _nodes(path)[ast.ExceptHandler]:
            if isinstance(node, ast.ExceptHandler):
                if node.type is None:
                    offenders.append(f'{path.name}:{node.lineno} (bare except)')
                elif isinstance(node.type, ast.Name) and node.type.id == 'Exception':
                    if len(node.body) == 1 and isinstance(node.body[0], (ast.Pass, ast.Continue)):
                        offenders.append(f'{path.name}:{node.lineno}')
    assert not offenders, f'Silent except Exception: pass/continue forbidden: {offenders}'


def test_circular_import_ratchet():
    py_files = _iter_source_py()
    local_mods = {p.stem for p in py_files}
    graph = {}
    for path in py_files:
        mod = path.stem
        deps = set()
        for node in _imports(path):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.rsplit('.', 1)[-1]
                    if alias.name.startswith('vwa.') and root in local_mods and root != mod:
                        deps.add(root)
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('vwa.'):
                parts = node.module.split('.')
                names = ({alias.name for alias in node.names}
                         if parts[0] == 'vwa' and len(parts) < 3 else {parts[-1]})
                deps.update((names & local_mods) - {mod})
        graph[mod] = deps
    cycles = set()
    for a, deps in graph.items():
        for b in deps:
            if a in graph.get(b, ()):
                cycles.add(tuple(sorted((a, b))))
    assert len(cycles) <= MAX_CIRCULAR_IMPORT_PAIRS, (
        f'Circular import count increased to {len(cycles)} (max {MAX_CIRCULAR_IMPORT_PAIRS}): '
        f'{sorted(cycles)}'
    )

    # Full-graph Tarjan SCC check catches arbitrary multi-hop import cycles (A -> B -> C -> A).
    index_counter = [0]
    stack = []
    on_stack = set()
    indices = {}
    lowlink = {}
    sccs = []

    def strongconnect(v):
        indices[v] = lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                sccs.append(sorted(comp))

    for mod in sorted(local_mods):
        if mod not in indices:
            strongconnect(mod)

    assert len(sccs) <= MAX_SCC_COUNT, (
        f'Multi-hop circular import SCCs detected ({len(sccs)} > {MAX_SCC_COUNT}): {sccs}'
    )


def test_no_eager_heavy_imports_in_ui_and_mdx():
    offenders = []
    for path in _iter_source_py():
        mod = path.stem
        if not (mod.startswith('quick_') or mod in ('launch', 'mdx')):
            continue
        tree = _tree(path)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split('.')[0]
                    if root in HEAVY_FORBIDDEN_IN_STARTUP:
                        offenders.append(f'{path.name}:{node.lineno} ({root})')
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split('.')[0]
                if root in HEAVY_FORBIDDEN_IN_STARTUP:
                    offenders.append(f'{path.name}:{node.lineno} ({root})')
    assert not offenders, f'Heavy AI/scientific libraries must be lazy-imported: {offenders}'


def test_chorus_cache_never_inside_src():
    if (ROOT / 'src').is_dir():
        assert not (ROOT / 'src' / 'cache').exists(), 'Cache directory leaked into src/cache/'
    from vwa.chorus import chorus_cache
    import os

    prev_test = os.environ.pop('VWA_TESTING', None)
    prev_btest = os.environ.pop('BVWA_TESTING', None)
    prev_dir = os.environ.pop('VWA_CAS_CACHE_DIR', None)
    try:
        resolved = chorus_cache._cache_root()
        assert resolved is not None
        assert 'src' not in resolved.parts[:-1] or resolved.parent.name != 'src', (
            f'chorus_cache root must not resolve inside src/: {resolved}'
        )
    finally:
        if prev_test is not None:
            os.environ['VWA_TESTING'] = prev_test
        if prev_btest is not None:
            os.environ['BVWA_TESTING'] = prev_btest
        if prev_dir is not None:
            os.environ['VWA_CAS_CACHE_DIR'] = prev_dir


# Generous sanity ceiling only to catch accidental generated-file dumps (not a tight per-file ratchet).
MAX_SOURCE_FILE_LINES = 5000


def test_file_size_ratchet():
    offenders = []
    targets = list(_iter_source_py())
    qml_dir = SRC / 'quick_ui'
    if qml_dir.is_dir():
        targets.extend(sorted(qml_dir.rglob('*.qml')))
    for path in targets:
        rel = path.relative_to(SRC).as_posix()
        lines = len(_text(path).splitlines())
        if lines > MAX_SOURCE_FILE_LINES:
            offenders.append(f'{rel}: {lines} lines > sanity limit {MAX_SOURCE_FILE_LINES}')
    assert not offenders, (
        'Source file exceeds sanity limit: ' + ', '.join(offenders)
    )


@cache
def _repository_python():
    return tuple(path for sub in ('src', 'tools', 'tests')
                 for path in sorted((ROOT / sub).rglob('*.py')) if '__pycache__' not in path.parts)


def test_no_bare_temporary_directory():
    """Enforce Windows-resilient temp dirs (vwa_io.resilient_tempdir or ignore_cleanup_errors=True)."""
    offenders = []
    for path in _repository_python():
        if path.is_relative_to(ROOT / 'tests/fixtures'):
            continue
        for node in _nodes(path)[ast.Call]:
            func = node.func
            is_td = (
                (isinstance(func, ast.Name) and func.id == 'TemporaryDirectory')
                or (isinstance(func, ast.Attribute) and func.attr == 'TemporaryDirectory')
            )
            if not is_td:
                continue
            has_ignore = any(
                kw.arg == 'ignore_cleanup_errors' and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in node.keywords
            )
            if not has_ignore:
                offenders.append(f'{path.relative_to(ROOT)}:{node.lineno}')
    assert not offenders, (
        'Bare TemporaryDirectory() risks Windows [WinError 32] on cleanup; '
        f'use vwa_io.resilient_tempdir() or ignore_cleanup_errors=True: {offenders}'
    )


def test_no_unguarded_open_url_from_local_file():
    """Enforce Windows \\\\?\\ extended-prefix stripping on every QDesktopServices.openUrl(QUrl.fromLocalFile(...))."""
    allowed_cleaners = frozenset({'strip_extended_prefix', 'clean_local_path', 'local_file_path'})
    offenders = []
    for path in _iter_source_py():
        for node in _nodes(path)[ast.Call]:
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == 'openUrl' and node.args):
                continue
            arg0 = node.args[0]
            if not (
                isinstance(arg0, ast.Call)
                and isinstance(arg0.func, ast.Attribute)
                and arg0.func.attr == 'fromLocalFile'
                and arg0.args
            ):
                continue
            inner = arg0.args[0]
            clean_name = ''
            if isinstance(inner, ast.Call):
                if isinstance(inner.func, ast.Name):
                    clean_name = inner.func.id
                elif isinstance(inner.func, ast.Attribute):
                    clean_name = inner.func.attr
            if clean_name not in allowed_cleaners:
                offenders.append(f'{path.name}:{node.lineno}')
    assert not offenders, (
        'Unguarded QDesktopServices.openUrl(QUrl.fromLocalFile(...)) breaks on Windows \\\\?\\ paths; '
        f'wrap argument with strip_extended_prefix(): {offenders}'
    )


def test_no_unsafe_yaml_load():
    """Forbid yaml.unsafe_load() and unsafe yaml.load() loaders across src/, tools/, and tests/."""
    unsafe_loaders = frozenset({'UnsafeLoader', 'FullLoader', 'Loader', 'CLoader'})
    offenders = []
    for path in _repository_python():
        rel = path.relative_to(ROOT).as_posix()
        for node in _nodes(path)[ast.Call]:
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if func.attr == 'unsafe_load':
                offenders.append(f'{rel}:{node.lineno} (yaml.unsafe_load)')
            elif func.attr == 'load' and isinstance(func.value, ast.Name) and func.value.id == 'yaml':
                loader_kw = next((kw for kw in node.keywords if kw.arg == 'Loader'), None)
                if loader_kw is None:
                    offenders.append(f'{rel}:{node.lineno} (yaml.load without Loader=)')
                elif isinstance(loader_kw.value, ast.Attribute) and loader_kw.value.attr in unsafe_loaders:
                    offenders.append(f'{rel}:{node.lineno} (yaml.load with unsafe {loader_kw.value.attr})')
    assert not offenders, (
        'Unsafe YAML deserialization is forbidden (use yaml.safe_load or a SafeLoader subclass): '
        f'{offenders}'
    )


def test_ci_workflow_guardrails_intact():
    from runner_contract import assert_ci_workflow_guardrails
    assert_ci_workflow_guardrails(ROOT)


def test_no_nested_native_file_dialog_chains():
    """Forbid chaining a second native FileDialog/FolderDialog.open() inside another dialog's onAccepted."""
    import re
    qml_dir = SRC / 'quick_ui'
    if not qml_dir.is_dir():
        return
    offenders = []
    for path in sorted(qml_dir.rglob('*.qml')):
        text = _text(path)
        # Collect ids of all FileDialog / FolderDialog blocks in this file
        dialog_ids = set(re.findall(r'\b(?:FileDialog|FolderDialog)\s*\{[^}]*?\bid\s*:\s*([A-Za-z_]\w*)', text, re.S))
        if not dialog_ids:
            continue
        for m in re.finditer(r'\b(?:FileDialog|FolderDialog)\s*\{([^}]*)\}', text, re.S):
            body = m.group(1)
            for acc in re.finditer(r'onAccepted\s*:([^\n]+(?:\n[^\n}]+)*)', body):
                snippet = acc.group(1)
                for did in dialog_ids:
                    if re.search(rf'\b{re.escape(did)}\.open\s*\(', snippet):
                        offenders.append(f'{path.name}: onAccepted opens native dialog {did}')
    assert not offenders, f'Nested native FileDialog/FolderDialog chains freeze Qt6 on Windows: {offenders}'


def test_no_raw_reparse_bitmask_outside_vwa_paths():
    """Forbid raw 0x400 / FILE_ATTRIBUTE_REPARSE_POINT checks outside vwa_paths.py (breaks OneDrive cloud files)."""
    offenders = []
    for path in sorted((SRC / 'vwa').rglob('*.py')):
        if path.name == 'vwa_paths.py':
            continue
        for node in chain(_nodes(path)[ast.BinOp], _nodes(path)[ast.Attribute], _nodes(path)[ast.Constant]):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitAnd):
                for side in (node.left, node.right):
                    if isinstance(side, ast.Constant) and side.value == 0x400:
                        offenders.append(f'{path.name}:{node.lineno}')
            elif isinstance(node, ast.Attribute) and node.attr == 'FILE_ATTRIBUTE_REPARSE_POINT':
                offenders.append(f'{path.name}:{node.lineno}')
            elif isinstance(node, ast.Constant) and side_str(node) == 'FILE_ATTRIBUTE_REPARSE_POINT':
                offenders.append(f'{path.name}:{node.lineno}')
    assert not offenders, f'Use vwa.app.vwa_paths.is_link_reparse instead of raw 0x400 bitmask: {offenders}'


def side_str(node):
    return node.value if isinstance(node.value, str) else None


def test_no_raw_os_replace_outside_vwa_io():
    """Forbid bare os.replace() outside vwa_io.py (use vwa_io.replace_file for Windows retry semantics)."""
    allowed = {'vwa_io.py'}
    offenders = []
    for path in sorted((SRC / 'vwa').rglob('*.py')):
        if path.name in allowed:
            continue
        for node in _nodes(path)[ast.Call]:
            if (isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'replace'
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == 'os'):
                offenders.append(f'{path.name}:{node.lineno}')
    assert not offenders, f'Use vwa.app.vwa_io.replace_file instead of bare os.replace(): {offenders}'


def _module_bindings(tree):
    names = set()

    def bind(target):
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                bind(item)
        elif isinstance(target, ast.Starred):
            bind(target.value)

    pending = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name.split('.')[0] for a in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                bind(target)
                if isinstance(target, ast.Name) and target.id == '__all__' and node.value:
                    names.update(n.value for n in ast.walk(node.value) if isinstance(n, ast.Constant))
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.ExceptHandler)):
            for field in ('body', 'orelse', 'handlers', 'finalbody'):
                pending.extend(getattr(node, field, ()))
    return names


def test_all_tests_import_existing_vwa_symbols():
    """Check all tiers without importing optional dependencies or executing module code."""
    exports = {}
    missing = []
    for path in TESTS_DIR.glob('test_*.py'):
        for node in _nodes(path)[ast.ImportFrom]:
            module = node.module or ''
            if node.level or not (module == 'vwa' or module.startswith('vwa.')):
                continue
            base = SRC.joinpath(*module.split('.'))
            if module not in exports:
                source = base / '__init__.py' if base.is_dir() else base.with_suffix('.py')
                exports[module] = _module_bindings(_tree(source)) if source.is_file() else None
            names = exports[module]
            for item in node.names:
                name = item.name
                if names is not None and (name in names or name == '*' or
                                          (name.startswith('__') and name.endswith('__')) or
                                          (base / (name + '.py')).is_file() or
                                          (base / name / '__init__.py').is_file()):
                    continue
                missing.append(f'{path.name}:{node.lineno} {module}.{name}')
    assert not missing, missing


def test_no_pedalboard_import_in_src():
    """Guard retired dependencies even in UI modules and dynamic imports."""
    offenders = []
    for path in (SRC / 'vwa').rglob('*.py'):
        for node in chain(_imports(path), _nodes(path)[ast.Call]):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or '']
            elif (getattr(node.func, 'id', getattr(node.func, 'attr', '')) in
                  ('import_module', 'find_spec', '__import__') and node.args
                  and isinstance(node.args[0], ast.Constant)):
                names = [str(node.args[0].value)]
            else:
                continue
            for name in names:
                if name.split('.')[0] in ('pedalboard', 'PyQt5'):
                    offenders.append(f'{path.name}:{node.lineno} {name}')
    assert not offenders, offenders
    catalog = json.loads((ROOT / 'components/catalog.json').read_text(encoding='utf-8-sig'))
    assert 'pedalboard' not in catalog['components']


def test_project_format_ssot_consistency():
    """Keep all exportable project format/suffix registries derived from conversion_registry."""
    import re
    from vwa.formats import conversion_registry, project_io
    from vwa.state import project_state, task_contract
    from vwa.ui import quick_results

    expected_ids = {
        spec.id for spec in conversion_registry.FORMAT_SPECS
        if spec.can_write and spec.group in ('core', 'extended')
    }
    assert set(conversion_registry.PROJECT_FORMATS) == expected_ids, (
        f'PROJECT_FORMATS drifted from FORMAT_SPECS: '
        f'missing={sorted(expected_ids - set(conversion_registry.PROJECT_FORMATS))}, '
        f'extra={sorted(set(conversion_registry.PROJECT_FORMATS) - expected_ids)}'
    )
    assert project_io.PROJECT_FORMATS is conversion_registry.PROJECT_FORMATS
    assert project_state.PREPARATION_SCORE_SUFFIXES == conversion_registry.PROJECT_PRIMARY_SUFFIXES
    assert task_contract._EDITOR_PROJECT_SUFFIXES == conversion_registry.EDITOR_PROJECT_SUFFIXES
    assert conversion_registry.PROJECT_PRIMARY_SUFFIXES <= quick_results.OPENABLE_SUFFIXES

    prep_qml = _text(SRC / 'quick_ui' / 'PreparationPage.qml')
    qml_ids = set(re.findall(r'\{id:\s*"([a-z0-9_]+)",\s*label:', prep_qml))
    ui_expected = expected_ids - {'tlp'}  # .tlp is legacy TuneLab JSON; Prep UI exposes .tlpx
    assert ui_expected <= qml_ids, f'PreparationPage.qml missing export formats: {sorted(ui_expected - qml_ids)}'


def test_preset_schema_in_sync():
    """Keep packaging/preset.schema.json synchronized with preset_documents.schema_document()."""
    from vwa.tuning import preset_documents

    schema_path = ROOT / 'packaging' / 'preset.schema.json'
    assert schema_path.is_file(), f'Missing {schema_path}'
    expected = preset_documents.schema_document()
    actual = json.loads(schema_path.read_bytes())
    assert actual == expected, (
        'packaging/preset.schema.json is out of sync with preset_documents.schema_document()'
    )


def test_wave3c_controller_facade_line_bounds():
    """Enforce UI controller & MCP facade line ceilings (single source of truth)."""
    ceilings = {
        'quick_tuning.py': 2250,
        'quick_bridge.py': 1750,
        'quick_chorus.py': 1500,
        'quick_mixdown.py': 1500,
    }
    offenders = []
    for name, ceiling in ceilings.items():
        lines = len(_text(SRC / 'vwa' / 'ui' / name).splitlines())
        if lines > ceiling:
            offenders.append(f'{name}: {lines} > {ceiling}')
    mcp_server_lines = len(_text(SRC / 'vwa' / 'mcp' / 'server.py').splitlines())
    if mcp_server_lines > 500:
        offenders.append(f'src/vwa/mcp/server.py: {mcp_server_lines} > 500')
    mcp_lines = sum(len(_text(p).splitlines()) for p in (SRC / 'vwa' / 'mcp').glob('*.py'))
    if mcp_lines > 750:
        offenders.append(f'src/vwa/mcp/*.py total: {mcp_lines} > 750')
    assert not offenders, f'UI controller / MCP facade line ceiling exceeded: {offenders}'


def _qt_importing_ui_modules() -> frozenset[str]:
    qt_mods = set()
    for path in sorted((SRC / 'vwa' / 'ui').glob('*.py')):
        tree = _tree(path)
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                if any(a.name.split('.')[0] in QT_MODULES for a in stmt.names):
                    qt_mods.add(path.stem)
                    break
            elif isinstance(stmt, ast.ImportFrom) and stmt.module:
                if stmt.module.split('.')[0] in QT_MODULES:
                    qt_mods.add(path.stem)
                    break
    return frozenset(qt_mods)


def _is_qt_import_node(node: ast.AST, qt_ui_mods: frozenset[str]) -> str | None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split('.')[0]
            if top in QT_MODULES:
                return alias.name
            if alias.name.startswith('vwa.ui.') and alias.name.split('.')[2] in qt_ui_mods:
                return alias.name
    elif isinstance(node, ast.ImportFrom) and node.module:
        top = node.module.split('.')[0]
        if top in QT_MODULES:
            return f'from {node.module}'
        if node.module == 'vwa.ui':
            for alias in node.names:
                if alias.name in qt_ui_mods:
                    return f'from vwa.ui import {alias.name}'
        if node.module.startswith('vwa.ui.') and node.module.split('.')[2] in qt_ui_mods:
            return f'from {node.module}'
    return None


def _has_qt_skip_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> bool:
    for dec in node.decorator_list:
        text = ast.unparse(dec)
        if 'skipUnless' in text or 'skipIf' in text or 'pytest.mark.skip' in text:
            if any(tok in text for tok in ('QT', 'Qt', 'PYSIDE', 'PySide', 'HAS_QT', 'HAS_PYSIDE')):
                return True
    return False


def _walk_unguarded_qt_imports(
    stmts: list[ast.stmt],
    qt_ui_mods: frozenset[str],
    out: list[tuple[int, str]],
    *,
    in_import_try: bool = False,
) -> None:
    for stmt in stmts:
        hit = _is_qt_import_node(stmt, qt_ui_mods)
        if hit and not in_import_try:
            out.append((stmt.lineno, hit))
            continue
        if isinstance(stmt, ast.Try):
            catches_import = any(
                h.type is None or 'ImportError' in ast.unparse(h.type) or 'ModuleNotFoundError' in ast.unparse(h.type)
                for h in stmt.handlers
            )
            _walk_unguarded_qt_imports(stmt.body, qt_ui_mods, out, in_import_try=in_import_try or catches_import)
            for h in stmt.handlers:
                _walk_unguarded_qt_imports(h.body, qt_ui_mods, out, in_import_try=in_import_try)
            _walk_unguarded_qt_imports(stmt.orelse, qt_ui_mods, out, in_import_try=in_import_try)
            _walk_unguarded_qt_imports(stmt.finalbody, qt_ui_mods, out, in_import_try=in_import_try)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if _has_qt_skip_decorator(stmt):
                continue
            body_text = ast.unparse(stmt) if not isinstance(stmt, ast.ClassDef) else ''
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                'skipTest' in body_text and any(tok in body_text for tok in ('PySide6', 'PYSIDE', 'find_spec'))
            ):
                continue
            _walk_unguarded_qt_imports(stmt.body, qt_ui_mods, out, in_import_try=in_import_try)
        elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
            if isinstance(stmt, ast.If):
                test_text = ast.unparse(stmt.test)
                if any(tok in test_text for tok in ('HAS_QT', 'HAS_PYSIDE', 'PySide6', 'find_spec')):
                    continue
            _walk_unguarded_qt_imports(stmt.body, qt_ui_mods, out, in_import_try=in_import_try)
            if hasattr(stmt, 'orelse') and stmt.orelse:
                _walk_unguarded_qt_imports(stmt.orelse, qt_ui_mods, out, in_import_try=in_import_try)


def test_ci_l0_tests_have_no_top_level_qt_imports():
    """Prevent pure-Python CI --ci-l0 tests from executing unguarded PySide6 or Qt UI imports."""
    import run_tests

    qt_ui_mods = _qt_importing_ui_modules()
    offenders = []
    for name in run_tests.SHARED_TEST_MODULES:
        tree = _tree(TESTS_DIR / name)
        # Factories must be Qt-free even inside functions. The harness loads bindings on demand.
        nodes = ast.walk(tree) if name == 'factories.py' else tree.body
        for node in nodes:
            if label := _is_qt_import_node(node, qt_ui_mods):
                offenders.append(f'{name}:{node.lineno} ({label})')
    for name in (*run_tests.classify_tests(TESTS_DIR)['l0_shared'], *run_tests.CI_L0_HYBRID_TESTS):
        path = TESTS_DIR / name
        if not any(_is_qt_import_node(node, qt_ui_mods) for node in _imports(path)):
            continue
        tree = _tree(path)
        hits: list[tuple[int, str]] = []
        _walk_unguarded_qt_imports(tree.body, qt_ui_mods, hits)
        for lineno, label in hits:
            offenders.append(f'{name}:{lineno} ({label})')
    assert not offenders, (
        'Pure-Python --ci-l0 tests must not execute unguarded Qt / Qt-dependent vwa.ui imports '
        '(guard with @unittest.skipUnless(_HAS_PYSIDE6, ...), try/except ImportError, or classify in QT6_TESTS): '
        + ', '.join(offenders)
    )


def test_qml_no_stripped_layout_double_indent():
    """Catch accidental bulk-stripping of Layout.fillWidth/Layout.* lines (PM-003)."""
    prop_re = re.compile(r'^(?:Layout\.)?[a-z][A-Za-z0-9_.]*\s*:')
    cont_end = ('?', ':', '(', '[', '+', '-', '*', '/', '||', '&&', ',', '=')
    offenders = []
    for path in sorted((SRC / 'quick_ui').rglob('*.qml')):
        lines = _text(path).splitlines()
        for idx in range(1, len(lines)):
            cur, prev = lines[idx], lines[idx - 1]
            s_cur, s_prev = cur.strip(), prev.strip()
            if not s_cur or not s_prev or s_cur.startswith('//') or s_prev.startswith('//'):
                continue
            prev_ind = len(prev) - len(prev.lstrip(' '))
            cur_ind = len(cur) - len(cur.lstrip(' '))
            if prev_ind == 0 or s_prev.endswith(cont_end):
                continue
            if cur_ind - prev_ind >= 8 and prop_re.match(s_cur):
                offenders.append(f'{path.relative_to(SRC / "quick_ui").as_posix()}:{idx + 1}')
    assert not offenders, (
        'Suspicious >=8-space indentation jump on QML property lines (possible stripped Layout.* line): '
        + ', '.join(offenders[:10])
    )


def test_export_processed_project_uses_replace_file():
    """Ensure tuning export overwrites existing copies atomically via vwa_io.replace_file (PM-002)."""
    tree = _tree(SRC / 'vwa' / 'tuning' / 'tuning_workflow.py')
    fn = next(
        (node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'export_processed_project'),
        None,
    )
    assert fn is not None, 'export_processed_project() missing in tuning_workflow.py'
    calls = {
        node.func.id for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert '_publish_file' in calls, 'export_processed_project() must publish via _publish_file(..., overwrite=True)'
    assert '_publish_new_file' not in calls, (
        'export_processed_project() must not call _publish_new_file() directly (WinError 183 on overwrite)'
    )


POSTMORTEM_MAX_ACTIVE_ENTRIES = 25
POSTMORTEM_MAX_BYTES = 24 * 1024


def test_i18n_json_lf_and_postmortem_registry():
    """Enforce LF line endings on all i18n JSON catalogs (PM-004) and active scar registry budget."""
    crlf_files = []
    for lang in ('en', 'ja'):
        for path in sorted((ROOT / 'assets' / 'i18n' / lang).glob('*.json')):
            if b'\r\n' in path.read_bytes():
                crlf_files.append(path.relative_to(ROOT).as_posix())
    assert not crlf_files, f'i18n JSON files must use LF line endings (newline="\\n"): {crlf_files}'
    registry = ROOT / 'docs' / 'bug-postmortems.md'
    assert registry.is_file(), 'Missing scar registry docs/bug-postmortems.md'
    raw_bytes = registry.read_bytes()
    assert b'\r\n' not in raw_bytes, 'docs/bug-postmortems.md must use LF line endings (newline="\\n")'
    text = raw_bytes.decode('utf-8')
    pm_ids = re.findall(r'^### (PM-\d{3})\b', text, re.MULTILINE)
    assert pm_ids, 'docs/bug-postmortems.md must contain PM-NNN entries'
    dups = sorted({pid for pid in pm_ids if pm_ids.count(pid) > 1})
    assert not dups, f'Duplicate PM identifiers in docs/bug-postmortems.md: {dups}'
    assert len(pm_ids) <= POSTMORTEM_MAX_ACTIVE_ENTRIES, (
        f'docs/bug-postmortems.md has {len(pm_ids)} active entries (budget <= {POSTMORTEM_MAX_ACTIVE_ENTRIES}); '
        'archive older test-hardened entries to docs/archive/postmortems-vX.Y.md'
    )
    assert len(raw_bytes) <= POSTMORTEM_MAX_BYTES, (
        f'docs/bug-postmortems.md is {len(raw_bytes)} bytes (budget <= {POSTMORTEM_MAX_BYTES}); '
        'compact entries to 3-line cards or archive older entries to docs/archive/postmortems-vX.Y.md'
    )
    archive = ROOT / 'docs' / 'archive' / 'postmortems-v4.0-v4.2.md'
    assert archive.is_file(), 'Missing historical postmortem archive docs/archive/postmortems-v4.0-v4.2.md'


def test_no_qml_loader_inner_layout_margins():
    """Ensure QML Loader sourceComponent roots never declare ineffective Layout.*Margin properties (PM-028)."""
    pattern = re.compile(r'sourceComponent:\s*\w+\s*\{[^{}]{0,400}Layout\.(?:left|right|top|bottom)?Margin')
    offenders = []
    for path in sorted((SRC / 'quick_ui').rglob('*.qml')):
        text = _text(path)
        for match in pattern.finditer(text):
            line = text[:match.start()].count('\n') + 1
            offenders.append(f'{path.relative_to(ROOT).as_posix()}:{line}')
    assert not offenders, (
        'Layout.*Margin inside Loader sourceComponent root is ignored by Qt Quick Layouts; '
        f'place Layout.*Margin on the outer Loader instead: {offenders}'
    )


def test_ui_state_never_uses_bare_app_root():
    """Ensure load_ui_state/save_ui_state never receive bare APP_ROOT/ROOT (must use effective_data_root/DATA_ROOT)."""
    offenders = []
    targets = (*sorted((SRC / 'vwa').rglob('*.py')), *sorted((ROOT / 'tools').glob('*.py')))
    for path in targets:
        for node in _nodes(path)[ast.Call]:
            func_name = (
                node.func.id if isinstance(node.func, ast.Name)
                else node.func.attr if isinstance(node.func, ast.Attribute)
                else ''
            )
            if func_name not in ('load_ui_state', 'save_ui_state'):
                continue
            root_arg = None
            if func_name == 'load_ui_state' and node.args:
                root_arg = node.args[0]
            elif func_name == 'save_ui_state' and len(node.args) >= 2:
                root_arg = node.args[1]
            for kw in node.keywords:
                if kw.arg == 'root':
                    root_arg = kw.value
            if root_arg is None:
                continue
            is_bare_root = (
                (isinstance(root_arg, ast.Name) and root_arg.id in ('ROOT', 'APP_ROOT'))
                or (isinstance(root_arg, ast.Attribute) and root_arg.attr in ('ROOT', 'APP_ROOT'))
            )
            if is_bare_root:
                offenders.append(f'{path.relative_to(ROOT).as_posix()}:{node.lineno}')
    assert not offenders, (
        'load_ui_state/save_ui_state must target effective_data_root(...) or DATA_ROOT, '
        f'never bare ROOT/APP_ROOT (breaks Split Layout v2 persistence): {offenders}'
    )


def main():
    # The snapshot lives for the entire run. Avoid repeated GC scans of retained ASTs.
    enabled = gc.isenabled()
    gc.disable()
    try:
        _run_guards()
    finally:
        _iter_source_py.cache_clear()
        _repository_python.cache_clear()
        _nodes.cache_clear()
        _tree.cache_clear()
        _text.cache_clear()
        if enabled:
            gc.enable()


def test_no_era_named_test_files():
    era = re.compile(r'^test_(?:wave|phase|stage|tier|m\d|p0_)', re.I)
    offenders = sorted(p.name for p in TESTS_DIR.glob('test_*.py') if era.match(p.name))
    assert not offenders, f'Name tests by domain and behavior instead of milestone: {offenders}'


def _run_guards():
    test_no_era_named_test_files()
    test_core_domains_do_not_import_chorus()
    test_no_qt_in_domain_modules()
    test_no_silent_except_exception()
    test_circular_import_ratchet()
    test_no_eager_heavy_imports_in_ui_and_mdx()
    test_chorus_cache_never_inside_src()
    test_file_size_ratchet()
    test_no_bare_temporary_directory()
    test_all_tests_import_existing_vwa_symbols()
    test_no_unguarded_open_url_from_local_file()
    test_no_unsafe_yaml_load()
    test_ci_workflow_guardrails_intact()
    test_no_nested_native_file_dialog_chains()
    test_no_raw_reparse_bitmask_outside_vwa_paths()
    test_no_raw_os_replace_outside_vwa_io()
    test_no_pedalboard_import_in_src()
    test_project_format_ssot_consistency()
    test_preset_schema_in_sync()
    test_wave3c_controller_facade_line_bounds()
    test_ci_l0_tests_have_no_top_level_qt_imports()
    test_qml_no_stripped_layout_double_indent()
    test_export_processed_project_uses_replace_file()
    test_i18n_json_lf_and_postmortem_registry()
    test_no_qml_loader_inner_layout_margins()
    test_ui_state_never_uses_bare_app_root()
    print('PASS test_architecture_guards')


if __name__ == '__main__':
    main()
