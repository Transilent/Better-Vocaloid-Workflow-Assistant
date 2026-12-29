"""Feature-scoped dependency checks and an install plan using original weights."""
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG

from vwa.app.vwa_paths import dependency_manifest, effective_components_root, relative_file_stat, resolved_root
from vwa.preparation.preparation_languages import (
    KASHI_G2P_MODEL, PROFILES, QWEN_FEATURE, QWEN_MODEL, QWEN_TITLE,
    ROMAJI_MODEL, TIFA_MODEL,
)

from vwa import APP_ROOT as PACKAGE_ROOT

LABELS = {'core': '基础运行库', 'uvr_inst': '人声伴奏基础分离（UVR Inst HQ 3）',
          'builtin': '内置快速分离（Karaoke 2）', 'midi': 'MIDI 提取',
          'tifa': 'TiFA 歌词对齐', 'kashi-g2p': '日语读音', QWEN_FEATURE: QWEN_TITLE,
          'japanese': '日语歌词识别', 'pitch': '音高分析（RMVPE）', 'projects': '工程转换'}

_STARTUP_FILES = frozenset({
    'dependencies/vocal2midi2/application/pipeline.py',
    'dependencies/vocal2midi2/inference/pipeline/auto_lyric_hybrid.py',
    'dependencies/export/libresvip/__init__.py',
})
_STARTUP_SEGMENTS = ('/experiments/', f'/{TIFA_MODEL}/', f'/{KASHI_G2P_MODEL}/')


def group(name):
    if name.startswith('dependencies/models/'): return 'uvr_inst'
    if name.startswith('models/') and name != 'models/来源说明.md': return 'builtin'
    if name.startswith('dependencies/export/'): return 'projects'
    if f'/{QWEN_MODEL}/' in name or '/inference/qwen3asr_dml/bin/' in name: return QWEN_FEATURE
    if f'/{ROMAJI_MODEL}/' in name: return 'japanese'
    if f'/{TIFA_MODEL}/' in name: return 'tifa'
    if f'/{KASHI_G2P_MODEL}/' in name: return 'kashi-g2p'
    if '/experiments/RMVPE/' in name: return 'pitch'
    if '/experiments/GAME-' in name: return 'midi'
    return 'core'


@lru_cache(maxsize=4)
def manifest_index(load_manifest, root=None):
    """Index exact names, directory prefixes and readiness groups in one pass."""
    by_path, by_group = defaultdict(list), defaultdict(list)
    startup = []
    manifest = load_manifest() if root is None else load_manifest(root)
    for item in manifest.get('entries', ()):
        name = item['file']
        by_path[name].append(item)
        for index, char in enumerate(name):
            if char == '/':
                by_path[name[:index + 1]].append(item)
        by_group[group(name)].append(item)
        if name in _STARTUP_FILES or any(segment in name for segment in _STARTUP_SEGMENTS):
            startup.append(item)
    return dict(by_path), dict(by_group), tuple(startup)


def status(features=None, *, file_filter=None, check=None):
    """Report target-file presence without hashing multi-gigabyte weights.

    The Qwen row additionally reports resumable cache bytes. The explicit
    ComponentsPage action performs the full pinned SHA-256 verification.
    """
    chosen = set(LABELS) if features is None else set(features)
    unknown = chosen - set(LABELS)
    if unknown:
        raise ValueError('未知的依赖功能：' + ', '.join(sorted(unknown)))
    rows = {key: {'title': LABELS[key], 'bytes': 0, 'installed_bytes': 0,
                  'partial_bytes': 0, 'resumable_bytes': 0, 'downloaded_bytes': 0,
                  'missing': [], 'files': 0, 'complete_files': 0,
                  'state': 'missing', 'feature_error': False} for key in chosen}
    _, by_group, _ = manifest_index(dependency_manifest)
    pkg_root = resolved_root(PACKAGE_ROOT)
    comp_root = resolved_root(effective_components_root(PACKAGE_ROOT))
    verified_pkg, verified_comp = set(), set()
    for key in sorted(chosen):
        _check_group(rows[key], by_group.get(key, ()), pkg_root, comp_root, verified_pkg, verified_comp, file_filter, check)
    if 'chinese' in chosen:
        try:
            from vwa.app.feature_components import status as feature_status
            detail = feature_status('chinese', root=None if comp_root != pkg_root else PACKAGE_ROOT)
        except InterruptedError:
            raise
        except (OSError, ValueError, KeyError, TypeError):
            detail = {}
        if detail and detail.get('error'):
            rows['chinese']['state'] = 'error'
            rows['chinese']['feature_error'] = True
            rows['chinese']['error'] = detail.get('error')
        elif detail:
            rows['chinese'].update({
                'bytes': detail.get('bytes', rows['chinese']['bytes']),
                'installed_bytes': detail.get('complete_bytes', rows['chinese']['installed_bytes']),
                'partial_bytes': detail.get('partial_bytes', 0),
                'resumable_bytes': detail.get('resumable_bytes', 0),
                'downloaded_bytes': detail.get('downloaded_bytes', 0),
                'missing': detail.get('missing', rows['chinese']['missing']),
                'files': detail.get('files', rows['chinese']['files']),
                'complete_files': detail.get('complete_files', rows['chinese']['complete_files']),
                'present_files': detail.get('present_files', 0),
                'installed': detail.get('installed', detail.get('ready', False)),
                'invalid_files': detail.get('invalid_files', []),
                'verified': detail.get('verified', False),
                'revision': detail.get('revision'),
                'state': detail.get('state', rows['chinese']['state']),
            })
    for key, row in rows.items():
        row['ready'] = not row['missing'] and not row.get('feature_error')
        if row['ready']:
            row['state'] = 'ready'
        elif row.get('feature_error'):
            row['state'] = 'error'
        elif row.get('state') != 'damaged' and (row['downloaded_bytes'] or row.get('complete_files')):
            row['state'] = 'partial'
    return rows


def _check_group(row, items, pkg_root, comp_root, verified_pkg, verified_comp, file_filter, check):
    roots = (comp_root, pkg_root) if comp_root != pkg_root else (pkg_root,)
    verified = (verified_comp, verified_pkg) if comp_root != pkg_root else (verified_pkg,)
    for item in items:
        if check is not None and check():
            raise InterruptedError('已取消依赖检查。')
        name = item['file']
        if file_filter is not None and not file_filter(name):
            continue
        row['bytes'] += item['bytes']
        row['files'] += 1
        info = None
        for root_cand, ver_set in zip(roots, verified):
            try:
                _, cand_info = relative_file_stat(root_cand, name, ver_set)
            except (OSError, ValueError):
                cand_info = None
            if cand_info is not None and S_ISREG(cand_info.st_mode) and cand_info.st_size == item['bytes']:
                info = cand_info
                break
        if info is not None:
            row['installed_bytes'] += item['bytes']
            row['complete_files'] += 1
        else:
            row['missing'].append(name)


def task_features(request, stages):
    """Return only the runtime groups used by this task.

    Separation model groups derive strictly from SeparationPlan (so duality
    presets never require MDX), Japanese recognition uses Romaji ASR, and
    disabling lyrics recognition requests no language model at all.
    """
    features = {'core'}
    if 'separation' in stages and not request.get('imported_stems'):
        from vwa.preparation.preparation_capabilities import separation_uses_mdx
        needs_uvr, needs_karaoke = separation_uses_mdx(request, stages)
        if needs_uvr:
            features.add('uvr_inst')
        if needs_karaoke:
            features.add('builtin')
    if 'midi' in stages:
        features.add('midi')
        if request.get('recognize_lyrics', True):
            language = request.get('language', 'zh')
            features.update(('tifa', PROFILES[language].asr_feature))
            if language == 'ja':
                features.add('kashi-g2p')
        from vwa.app.common import resolve_tools
        tools = dict(request.get('tools', {}))
        tools.setdefault('vocal2midi', 'dependencies/vocal2midi2')
        backend = Path(resolve_tools(tools)['vocal2midi'])
        if ((backend / 'backend-version.json').is_file()
                or request.get('midi_backend') == 'v2'
                or request.get('project_formats') and request.get('export_pitch')):
            features.add('pitch')
    if 'exports' in stages and request.get('injection'):
        features.update(('pitch', 'projects'))
    if 'exports' in stages and request.get('project_formats'):
        features.add('projects')
    return features


def installation_plan(profile='complete'):
    selections = {'complete': set(LABELS), 'music': set(LABELS),
                  'japanese': set(LABELS) - {'chinese'}}
    if profile not in selections:
        raise ValueError('Unknown dependency profile')
    entries = dependency_manifest().get('entries', [])
    kept = [item for item in entries if group(item['file']) in selections[profile]]
    return {'profile': profile, 'features': sorted(selections[profile]), 'files': len(kept),
            'bytes': sum(item['bytes'] for item in kept),
            'omitted_bytes': sum(item['bytes'] for item in entries) - sum(item['bytes'] for item in kept)}
