"""AST-based architectural guardrails to prevent backend regressions."""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Ratchet ceiling for circular imports across application modules.
# Both direct 2-way pairs AND multi-hop Tarjan SCCs are locked at 0.
MAX_CIRCULAR_IMPORT_PAIRS = 0
MAX_SCC_COUNT = 0

HEAVY_FORBIDDEN_IN_STARTUP = frozenset({'torch', 'onnxruntime', 'scipy', 'librosa', 'playwright'})
QT_MODULES = frozenset({'PySide6', 'PyQt6', 'PyQt5'})


def _iter_source_py():
    return [SRC / 'launch.py', *sorted(path for path in (SRC / 'vwa').rglob('*.py')
                                            if path.name != '__init__.py')]


def test_no_qt_in_domain_modules():
    offenders = []
    for path in _iter_source_py():
        mod = path.stem
        if path.parent.name == 'ui' or mod in ('launch', 'main', 'gui', 'app', 'desktop'):
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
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
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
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
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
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
        tree = ast.parse(path.read_text(encoding='utf-8'))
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


NEW_FILE_MAX_LINES = 800
# Per-file ratchet ceilings for existing >800-line legacy files (only allowed to shrink).
LEGACY_FILE_LINE_CEILINGS = {
    'vwa/mixdown/audio_mixdown.py': 1751,
    'vwa/chorus/chorus_analysis.py': 980,
    'vwa/chorus/chorus_audio.py': 958,
    'vwa/chorus/chorus_pitch_dsp.py': 814,
    'vwa/chorus/chorus_score_match.py': 962,
    'vwa/mixdown/mixdown_realtime_renderer.py': 1481,
    'vwa/mixdown/mixdown_realtime_service.py': 1212,
    'vwa/mixdown/mixdown_workspace_state.py': 1202,
    'vwa/preparation/pipeline.py': 1350,
    'vwa/analysis/pitch_accuracy.py': 1226,
    'vwa/tuning/tuning_timeline.py': 1116,
    'vwa/state/preset_store.py': 1688,
    'vwa/formats/project_exports.py': 848,
    'vwa/delivery/publication_draft_service.py': 1005,
    'vwa/ui/quick_bridge.py': 1853,
    'vwa/ui/quick_chorus.py': 2363,
    'vwa/ui/quick_mixdown.py': 1812,
    'vwa/ui/quick_publication.py': 2046,
    'vwa/ui/quick_support.py': 1322,
    'vwa/ui/quick_tuning.py': 2320,
    'quick_ui/ChorusPage.qml': 2128,
    'quick_ui/ChorusPitchLane.qml': 1017,
    'quick_ui/Main.qml': 895,
    'quick_ui/MixdownEq.qml': 880,
    'quick_ui/MixdownPage.qml': 3055,
    'quick_ui/PreparationPage.qml': 2249,
    'quick_ui/ProjectConvertPage.qml': 854,
    'quick_ui/PublicationPage.qml': 2330,
    'quick_ui/ResultsPage.qml': 2537,
    'quick_ui/StartupDialogs.qml': 868,
    'quick_ui/TuningPage.qml': 1850,
    'quick_ui/TuningTimeline.qml': 1783,
    'quick_ui/VideoPage.qml': 1562,
    'quick_ui/WorkshopStylePane.qml': 888,
    'vwa/ui/quick_video.py': 1314,
    'vwa/ui/quick_workshop.py': 829,
    'vwa/state/task_contract.py': 972,
    'vwa/analysis/transcription_quality.py': 1175,
}


def test_file_size_ratchet():
    offenders = []
    targets = list(_iter_source_py())
    qml_dir = SRC / 'quick_ui'
    if qml_dir.is_dir():
        targets.extend(sorted(qml_dir.glob('*.qml')))
    for path in targets:
        rel = path.relative_to(SRC).as_posix()
        lines = len(path.read_text(encoding='utf-8').splitlines())
        ceiling = LEGACY_FILE_LINE_CEILINGS.get(rel, NEW_FILE_MAX_LINES)
        if lines > ceiling:
            offenders.append(f'{rel}: {lines} lines > ceiling {ceiling}')
    assert not offenders, (
        'File-size ratchet violated (split new/modified code into smaller modules): '
        + ', '.join(offenders)
    )


def test_no_bare_temporary_directory():
    """Enforce Windows-resilient temp dirs (vwa_io.resilient_tempdir or ignore_cleanup_errors=True)."""
    offenders = []
    for path in _iter_source_py():
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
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
                offenders.append(f'{path.name}:{node.lineno}')
    assert not offenders, (
        'Bare TemporaryDirectory() risks Windows [WinError 32] on cleanup; '
        f'use vwa_io.resilient_tempdir() or ignore_cleanup_errors=True: {offenders}'
    )


def test_no_unguarded_open_url_from_local_file():
    """Enforce Windows \\\\?\\ extended-prefix stripping on every QDesktopServices.openUrl(QUrl.fromLocalFile(...))."""
    allowed_cleaners = frozenset({'strip_extended_prefix', 'clean_local_path', 'local_file_path'})
    offenders = []
    for path in _iter_source_py():
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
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
    for sub in ('src', 'tools', 'tests'):
        folder = ROOT / sub
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob('*.py')):
            if '__pycache__' in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            rel = path.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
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
    """Ensure .github/workflows/ci.yml retains least-privilege permissions and core L0/security checks."""
    ci_path = ROOT / '.github/workflows/ci.yml'
    assert ci_path.is_file(), 'Missing .github/workflows/ci.yml'
    text = ci_path.read_text(encoding='utf-8')
    required_snippets = (
        'contents: read',
        'tools/verify_source_layout.py',
        'tools/ci_hygiene_check.py',
        'ruff check src tools tests',
        'tools/extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0',
        'tests/test_source_layout.py',
        'tests/test_architecture_guards.py',
        'tests/test_wave0_shell_journeys.py',
        'tests/test_wave8_marathon_journeys.py',
        'tests/test_amd_gpu_foundation.py',
        'tests/test_hotfix_v211_regressions.py',
        'tests/test_roformer_onnx_experimental.py',
    )
    missing = [item for item in required_snippets if item not in text]
    assert not missing, f'Required CI guardrails removed from .github/workflows/ci.yml: {missing}'


def main():
    test_no_qt_in_domain_modules()
    test_no_silent_except_exception()
    test_circular_import_ratchet()
    test_no_eager_heavy_imports_in_ui_and_mdx()
    test_chorus_cache_never_inside_src()
    test_file_size_ratchet()
    test_no_bare_temporary_directory()
    test_no_unguarded_open_url_from_local_file()
    test_no_unsafe_yaml_load()
    test_ci_workflow_guardrails_intact()
    print('PASS test_architecture_guards')


if __name__ == '__main__':
    main()
