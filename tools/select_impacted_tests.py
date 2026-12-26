"""Select registered tests impacted by modified files via static Python AST import graph."""
from __future__ import annotations

import ast
from collections import defaultdict, deque
import importlib.util
import json
from pathlib import Path
import sys


def _imports_of(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith('vwa.'):
                    found.add(alias.name.rsplit('.', 1)[-1])
                elif alias.name.startswith('tools.'):
                    found.add('tools.' + alias.name.split('.', 2)[1])
        elif isinstance(node, ast.ImportFrom) and node.module:
            parts = node.module.split('.')
            if parts[0] == 'vwa':
                if len(parts) < 3:
                    found.update(alias.name for alias in node.names)
                else:
                    found.add(parts[-1])
            elif node.module in ('tests.factories', 'tests.qt_harness'):
                found.add(node.module)
            elif parts[0] == 'tools':
                if len(parts) == 1:
                    found.update('tools.' + alias.name for alias in node.names)
                else:
                    found.add('tools.' + parts[1])
        elif isinstance(node, ast.Call) and node.args:
            name = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
            target = node.args[0]
            if name in ('import_module', '__import__') and isinstance(target, ast.Constant) and isinstance(target.value, str):
                if target.value.startswith('vwa.'):
                    found.add(target.value.rsplit('.', 1)[-1])
                elif target.value.startswith('tools.'):
                    found.add('tools.' + target.value.split('.', 2)[1])
    return found


def registered_tests(repo: Path) -> list[str]:
    """Source candidate tests directly from tests/run_tests.py auto-discovery."""
    repo = Path(repo).resolve()
    runner_path = repo / 'tests/run_tests.py'
    if runner_path.is_file():
        spec = importlib.util.spec_from_file_location('_vwa_run_tests_discovery', runner_path)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            discover = getattr(mod, 'discover_tests', None)
            if callable(discover):
                return list(discover(repo / 'tests'))
    return sorted(p.name for p in (repo / 'tests').glob('test_*.py') if p.is_file())


_TOOL_TEST_MAP: dict[str, tuple[str, ...]] = {
    'tools/release_gate.py': ('test_stage3_catalog_and_release_gate.py', 'test_tier2_infra.py'),
    'tools/sync_package_manifests.py': ('test_source_layout.py', 'test_stage3_catalog_and_release_gate.py', 'test_packaging_safety.py'),
    'tools/verify_source_layout.py': ('test_source_layout.py', 'test_stage3_catalog_and_release_gate.py'),
    'tools/verify_qml_bindings.py': ('test_governance_guards.py', 'test_stage3_catalog_and_release_gate.py'),
    'tools/verify_invariants.py': ('test_governance_guards.py',),
    'tools/verify_packaging_safety.py': ('test_packaging_safety.py', 'test_portable_variants.py'),
    'tools/extract_i18n.py': ('test_i18n.py', 'test_tier1_infra.py'),
    'tools/ci_hygiene_check.py': ('test_architecture_guards.py',),
    'tools/select_impacted_tests.py': ('test_source_layout.py',),
}


def impacted_tests(repo: Path, changed_paths: list[str]) -> list[str]:
    repo = Path(repo).resolve()
    known = set(registered_tests(repo))
    files = [repo / 'src/launch.py', *(repo / 'src/vwa').rglob('*.py')]
    files = [path for path in files if path.is_file() and path.stem != '__init__']
    src_modules = {path.stem for path in files}
    tool_files = [path for path in (repo / 'tools').glob('*.py') if path.is_file() and path.stem != '__init__']
    tool_modules = {'tools.' + path.stem for path in tool_files}
    shared = {'tests.factories', 'tests.qt_harness'}
    all_modules = src_modules | tool_modules | shared

    rev_graph: dict[str, set[str]] = defaultdict(set)
    for module in shared:
        for imp in _imports_of(repo / (module.replace('.', '/') + '.py')) & all_modules:
            rev_graph[imp].add(module)
    for py in files:
        for imp in _imports_of(py):
            if imp in src_modules and imp != py.stem:
                rev_graph[imp].add(py.stem)
    for py in tool_files:
        mod_id = 'tools.' + py.stem
        for imp in _imports_of(py):
            if imp in all_modules and imp != mod_id:
                rev_graph[imp].add(mod_id)

    # Test -> imported src/tool modules
    test_imports: dict[str, set[str]] = {}
    for name in known:
        p = repo / 'tests' / name
        if p.is_file():
            test_imports[name] = _imports_of(p) & all_modules

    seed_modules: set[str] = set()
    direct_tests: set[str] = set()
    for raw in changed_paths:
        rel = raw.replace('\\', '/').strip()
        if not rel:
            continue
        if rel.startswith('tests/') and Path(rel).name in known:
            direct_tests.add(Path(rel).name)
        elif rel in ('tests/factories.py', 'tests/qt_harness.py'):
            seed_modules.add('tests.' + Path(rel).stem)
        elif rel in ('tests/run_tests.py', 'tests/isolation.py', 'tests/runner_contract.py', 'tests/conftest.py'):
            direct_tests.update(('test_runner_contract.py', 'test_test_isolation.py'))
        elif rel.startswith('src/') and rel.endswith('.py'):
            seed_modules.add(Path(rel).stem)
        elif rel.startswith('src/quick_ui/') and rel.endswith('.qml'):
            direct_tests.update(('test_governance_guards.py', 'test_wave3_qml_zero_warning_gate.py',
                                 'test_qml_loader_and_dialog_matrix.py'))
            name = Path(rel).stem.lower()
            if 'chorus' in name:
                seed_modules.add('quick_chorus')
                direct_tests.add('test_chorus_workbench.py')
            elif 'tuning' in name or 'workshop' in name:
                seed_modules.update({'quick_tuning', 'quick_style_board'})
                direct_tests.add('test_tuning_lyric_panel.py')
            elif 'mixdown' in name:
                seed_modules.add('quick_mixdown')
                direct_tests.add('test_v400_beta1_ux_regressions.py')
            else:
                direct_tests.add('test_workspace_routes.py')
                if 'delivery' in name:
                    direct_tests.update(('test_delivery_history_presentation.py', 'test_delivery_preflight_presentation.py'))
                elif 'settings' in name:
                    direct_tests.add('test_ui_experience_regressions.py')
                elif 'diagnostic' in name:
                    direct_tests.update(('test_operation_diagnostics.py', 'test_feedback_channel.py'))
        elif rel.startswith('assets/i18n/'):
            direct_tests.add('test_i18n.py')
        elif rel.startswith('packaging/'):
            direct_tests.update((
                'test_source_layout.py',
                'test_packaging_safety.py',
                'test_portable_variants.py',
                'test_stage3_catalog_and_release_gate.py',
            ))
            if rel.endswith('migration-rules.json'):
                direct_tests.add('test_migration_rules.py')
        elif rel.startswith('tools/'):
            if rel in _TOOL_TEST_MAP:
                direct_tests.update(_TOOL_TEST_MAP[rel])
            if rel.endswith('.py'):
                tool_mod = 'tools.' + Path(rel).stem
                if tool_mod in tool_modules:
                    seed_modules.add(tool_mod)
                else:
                    direct_tests.add('test_source_layout.py')
                if Path(rel).name.startswith(('build_', 'update_', 'generate_')):
                    direct_tests.update(('test_packaging_safety.py', 'test_portable_variants.py', 'test_updates.py'))
                elif 'modelscope' in rel:
                    direct_tests.update(('test_modelscope_components.py', 'test_modelscope_maintainer.py'))
            elif rel.startswith('tools/Prepare-Source'):
                direct_tests.add('test_source_layout.py')
        elif rel.startswith('.github/workflows/'):
            direct_tests.add('test_architecture_guards.py')
        elif rel.startswith('src/native/vwa_chorus_pitch'):
            seed_modules.add('chorus_pitch_dsp')

    # Transitive closure over src/tool modules (bounded depth=2, stopping fan-out
    # through app-wide hub modules unless the hub itself was directly edited).
    hub_modules = {'common', 'quick_bridge', 'quick_app', 'workspace_controller', 'i18n', 'storage'}
    affected = set(seed_modules)
    queue = deque((m, 0) for m in seed_modules)
    while queue:
        mod, depth = queue.popleft()
        if depth >= 2:
            continue
        for dependent in rev_graph.get(mod, ()):
            if dependent in hub_modules and dependent not in seed_modules:
                continue
            if dependent not in affected:
                affected.add(dependent)
                queue.append((dependent, depth + 1))

    selected = set(direct_tests)
    for tname, imps in test_imports.items():
        if imps & affected:
            selected.add(tname)
    return sorted(selected & known)


if __name__ == '__main__':
    repo_root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    paths = sys.argv[2:]
    print(json.dumps(impacted_tests(repo_root, paths)))
