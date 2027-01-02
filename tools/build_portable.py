"""Build a ZIP64 release using explicit source and dependency inventories."""
import argparse
import copy
import hashlib
import json
import py_compile
import re
import struct
import sys
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

if __name__ == '__main__':
    sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from vwa.app.common import native_path
from vwa.preparation.preparation_languages import KASHI_G2P_MODEL, QWEN_MODEL, ROMAJI_MODEL, TIFA_MODEL

BLOCK = 4 * 1024**2
SEPARATION_NOTICE = 'models/来源说明.md'
WORLD_RUNTIME_PREFIX = 'dependencies/vocal2midi/python/Lib/site-packages/'
WORLD_RUNTIME_FILES = frozenset(row['file'] for row in json.loads(
    (ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))['features']['expression']['files'])
MODEL_GROUPS = {
    'separation': ('dependencies/models/', 'models/'),
    'japanese': ('dependencies/vocal2midi/' + ROMAJI_MODEL + '/',),
    'kashi_g2p': ('dependencies/vocal2midi2/' + KASHI_G2P_MODEL + '/',),
    'alignment': ('dependencies/vocal2midi2/' + TIFA_MODEL + '/',),
    'transcription': ('dependencies/vocal2midi/experiments/GAME-1.0.3-medium-onnx/',),
    'pitch': ('dependencies/vocal2midi/experiments/RMVPE/',),
    'chinese': (
        'dependencies/vocal2midi/' + QWEN_MODEL + '/',
        'dependencies/vocal2midi/inference/qwen3asr_dml/bin/',
    ),
}

FORBIDDEN = {'cache', 'jobs', 'publish-packages', 'user-presets', 'quality-test', 'work', '.git'}
LAYOUT_ROOTS = ('VWA',)
DEFAULT_LAYOUT_ROOT = 'VWA'
PORTABLE_PYCACHE = 'cache/pycache/portable/'
_PYCACHE_SUFFIX = re.compile(r'\.cpython-\d+\.pyc\Z')
RELEASE_POLICY = json.loads((ROOT / 'packaging/migration-rules.json').read_text(encoding='utf-8'))
PORTABLE_VARIANTS = RELEASE_POLICY['portable_variants']


PACK_POLICY = ROOT / 'packaging/pack-policy.json'
CORE_DICTIONARY = 'dependencies/vocal2midi2/resources/dictionaries/ds_cmudict-07b.txt'
DICTIONARY_INPUT = MODEL_GROUPS['alignment'][0] + 'dictionaries/ds_cmudict-07b.txt'


def _variant(variant):
    if variant == 'pure_core':
        return dict(PORTABLE_VARIANTS['core'], archive_suffix='-PureCore', model_groups=[])
    if variant not in PORTABLE_VARIANTS:
        raise ValueError('Unknown portable variant: ' + str(variant))
    return PORTABLE_VARIANTS[variant]


def pack_policy_inventory(files=None, policy=None):
    """Assign each portable destination exactly once, including the Core dictionary copy."""
    from tools.verify_packaging_safety import read_json
    policy = policy if isinstance(policy, dict) else read_json(Path(policy or PACK_POLICY))
    catalog = read_json(ROOT / 'components/catalog.json')['components']
    registry = read_json(ROOT / 'components/runtime-features.json')
    packs = policy['packs']
    defaults = {'core', 'pack_ai_base', 'pack_ja_lyrics'}
    if type(policy['schema']) is not int or policy['schema'] != 1 or set(packs) != defaults | {'pack_zh_lyrics', 'pack_optional'}:
        raise ValueError('Invalid pack policy')
    owners = {}
    for key, pack in packs.items():
        if (pack['mandatory'] is not (key == 'core') or pack['selected_by_default'] is not (key in defaults)
                or pack['individual_only'] is not (key == 'pack_optional') or not pack['components']):
            raise ValueError(f'Invalid pack flags: {key}')
        for component in pack['components']:
            if component in owners:
                raise ValueError('Duplicate component: ' + component)
            owners[component] = key
    if (set(owners) != set(catalog) | {'ort_webgpu', 'qwen_runtime'}
            or set(registry['features']) != {'expression', 'chinese'}
            or set(registry['core_repair_packs']) != {
                'game', 'rmvpe', 'romaji_asr', 'tifa', 'kashi_g2p', 'ffmpeg', 'export_engine', 'qwen_runtime'}
            or not registry['features']['chinese'].get('runtime_files')
            or set(packs['pack_zh_lyrics']['components']) != {'chinese', 'qwen_runtime'}
            or set(packs['pack_ja_lyrics']['components']) != {'romaji_asr', 'kashi_g2p'}
            or set(packs['pack_ai_base']['components']) != {'ort_webgpu', 'duality_kara2', 'game', 'rmvpe', 'tifa'}
            or set(packs['core']['components']) != {'ffmpeg', 'expression', 'export_engine'}):
        raise ValueError('Pack policy and component registries disagree')
    selectors = [(prefix, cid) for cid, item in catalog.items() for prefix in item.get('selectors', ())]
    for cid, feature in registry['features'].items():
        selectors.extend((row['file'], cid) for row in feature['files'])
        selectors.extend((row['file'], 'qwen_runtime') for row in feature.get('runtime_files', ()))
    selectors.extend((prefix, cid) for cid, prefix in (
        ('ort_webgpu', 'dependencies/runtimes/ort-webgpu/'),
        ('duality_kara2', 'dependencies/optional/duality-kara2-onnx/'),
        ('roformer_onnx', 'dependencies/optional/bs-roformer-onnx/'),
        ('roformer', 'dependencies/optional/bs-roformer/'),
        ('jizura_pv', 'dependencies/optional/jizura/'),
        ('pv_jianying', 'dependencies/optional/pv_jianying/'),
        ('pv_midivisualizer', 'dependencies/optional/midivisualizer/'),
        ('dereverb_foxjoy', 'dependencies/optional/dereverb-foxjoy/')))
    entries = read_json(ROOT / 'dependencies/manifest.json')['entries']
    declared = {row['file'] for row in entries}
    if len(declared) != len(entries) or CORE_DICTIONARY in declared:
        raise ValueError('Duplicate dependency or Core dictionary destination')
    declared.update(package_sources())
    declared.add(CORE_DICTIONARY)
    inventory = {key: [] for key in packs}
    seen = set()
    for name in sorted(declared if files is None else files):
        if any(part in ('', '.', '..') or ':' in part or '\\' in part for part in name.split('/')):
            raise ValueError('Invalid pack destination: ' + name)
        if name.casefold() in seen:
            raise ValueError('Duplicate pack destination: ' + name)
        seen.add(name.casefold())
        matches = [cid for prefix, cid in selectors
                   if name == prefix or (prefix.endswith('/') and name.startswith(prefix))]
        if len(matches) > 1:
            raise ValueError('Overlapping component selectors: ' + name)
        if not matches and (model_group(name) or name.startswith(('dependencies/optional/', 'dependencies/runtimes/'))
                            or (name not in declared and not name.startswith('runtime/qt6/'))):
            raise ValueError('Unowned pack file: ' + name)
        inventory[owners[matches[0]] if matches else 'core'].append(name)
    return inventory


def _layout_root(value):
    if value not in LAYOUT_ROOTS:
        raise ValueError('Unknown portable layout root: ' + str(value))
    return value


def portable_archive_name(variant='full', layout_root=DEFAULT_LAYOUT_ROOT):
    """Return the canonical archive name for a portable variant."""
    layout_root = _layout_root(layout_root)
    suffix = _variant(variant)['archive_suffix']
    return f'{layout_root}-Windows-x64{suffix}.zip'

def digest(path):
    h = hashlib.sha256()
    with Path(native_path(path)).open('rb') as stream:
        for chunk in iter(lambda: stream.read(BLOCK), b''):
            h.update(chunk)
    return h.hexdigest()

def checked_path(root, name):
    if '\\' in name or Path(name).is_absolute():
        raise ValueError('Invalid release path: ' + name)
    path = (root / name).resolve()
    if not path.is_relative_to(root) or set(Path(name).parts) & FORBIDDEN:
        raise ValueError('Private or escaping release path: ' + name)
    return Path(native_path(path))

def runtime_input_name(runtime, name):
    if name == CORE_DICTIONARY and not checked_path(runtime, name).is_file():
        return DICTIONARY_INPUT
    if name in WORLD_RUNTIME_FILES and not checked_path(runtime, name).is_file():
        relative = name.removeprefix(WORLD_RUNTIME_PREFIX)
        return 'dependencies/optional/vocal-expression/current/packages/' + relative
    return name


def package_sources():
    entries = json.loads(inventory_path('portable-files.json').read_text(encoding='utf-8'))['entries']
    if len({entry['file'] for entry in entries}) != len(entries):
        raise ValueError('Duplicate portable destination')
    for entry in entries:
        checked_path(ROOT, entry['file'])
        checked_path(ROOT, entry['source'])
        name, source = entry['file'], entry['source']
        if source == 'src/launch.py' or source.startswith(('src/vwa/', 'src/quick_ui/')):
            if name != source:
                raise ValueError('Application source must retain its relative path: ' + source)
    return {entry['file']: entry['source'] for entry in entries}


def inventory_path(name):
    canonical = ROOT / 'packaging' / name
    return canonical if canonical.is_file() else ROOT / name


def _desktop_identity():
    from tools.update_apply import desktop_identity
    return desktop_identity(json.loads(inventory_path('version.json').read_text(encoding='utf-8-sig')))


def _quick_runtime_files(runtime):
    """Take the pinned, isolated runtime, never Qt from the processing Python."""
    from tools.package_inventory import REQUIRED_QT_FILES
    identity = _desktop_identity()
    if not identity:
        return {}
    folder = Path(runtime).resolve() / 'runtime/qt6'
    receipt = folder / 'WHEELS.json'
    if (not receipt.is_file()
            or json.loads(receipt.read_text(encoding='utf-8-sig')).get('version') != identity['qt_version']
            or any(not (folder / file).is_file() for file in REQUIRED_QT_FILES)):
        raise ValueError('A verified runtime/qt6 candidate is required for a Quick portable build.')
    return {p.relative_to(folder.parent.parent).as_posix(): p
            for p in sorted(folder.rglob('*'))
            if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(folder.resolve())
            and p.suffix not in ('.pyc', '.pyo') and '__pycache__' not in p.parts}


def release_notes(version):
    changelog = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
    for section in changelog.split('\n## ')[1:]:
        heading, _, notes = section.partition('\n')
        if heading.split(' ', 1)[0] == version:
            return notes.strip()
    raise ValueError('Missing changelog section for release ' + version)

def model_group(name):
    if name == SEPARATION_NOTICE:
        return None
    return next((group for group, prefixes in MODEL_GROUPS.items() if name.startswith(prefixes)), None)


def variant_budget(variant):
    return _variant(variant)['max_uncompressed_mib'] * 1024**2


def package_selection(variant='full'):
    """Select payloads without changing the installed or shipped runtime manifest.

    The manifest remains complete so the pinned Chinese model can be installed
    later and program-only updates retain the same runtime identity.
    """
    _variant(variant)
    sources = package_sources()
    dependency = json.loads((ROOT / 'dependencies/manifest.json').read_text(encoding='utf-8'))
    entries = dependency['entries']
    expected = {entry['file']: entry for entry in entries}
    if len(expected) != len(entries):
        raise ValueError('Duplicate dependency destination')
    if _desktop_identity():
        from vwa.ui.quick_runtime import legacy_widget_runtime_file
        expected = {name: entry for name, entry in expected.items() if not legacy_widget_runtime_file(name)}
        sources = {name: source for name, source in sources.items() if not legacy_widget_runtime_file(name)}
    specification = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))['features']['chinese']
    chinese = {}
    weight_bytes = 0
    for entry in specification['files']:
        name = entry['file']
        pinned = expected.get(name)
        if (model_group(name) != 'chinese' or name in chinese or not pinned
                or (entry['bytes'], entry['sha256']) != (pinned['bytes'], pinned['sha256'])):
            raise ValueError('Chinese feature and runtime inventories disagree: ' + name)
        chinese[name] = pinned
        weight_bytes += pinned['bytes']
    if not chinese or specification['bytes'] != weight_bytes:
        raise ValueError('Incomplete Chinese feature inventory')
    runtime_entries = specification.get('runtime_files') or ()
    runtime_bytes = 0
    for entry in runtime_entries:
        name = entry['file']
        pinned = expected.get(name)
        if (model_group(name) != 'chinese' or name in chinese or not pinned
                or (entry['bytes'], entry['sha256']) != (pinned['bytes'], pinned['sha256'])):
            raise ValueError('Chinese runtime feature and runtime inventories disagree: ' + name)
        chinese[name] = pinned
        runtime_bytes += pinned['bytes']
    if runtime_entries and specification.get('runtime_bytes') != runtime_bytes:
        raise ValueError('Incomplete Chinese runtime inventory')
    if any(model_group(name) == 'chinese' and name not in chinese for name in set(sources) | set(expected)):
        raise ValueError('Unreviewed Qwen files in portable inputs')

    for name, source in sources.items():
        if model_group(source) is not None and source != name:
            raise ValueError('Model payload aliased by portable mapping: ' + name)
    if variant == 'pure_core':
        core = set(pack_policy_inventory()['core'])
        omitted = [entry for name, entry in expected.items() if name not in core]
        selected = {name: entry for name, entry in expected.items() if name in core}
        selected[CORE_DICTIONARY] = dict(expected[DICTIONARY_INPUT], file=CORE_DICTIONARY)
        return {name: src for name, src in sources.items() if name in core}, selected, omitted
    groups = _variant(variant)['model_groups']
    omitted = {name: entry for name, entry in expected.items()
               if (group := model_group(name)) is not None and group not in groups}
    sources = {name: source for name, source in sources.items() if name not in omitted}
    expected = {name: entry for name, entry in expected.items() if name not in omitted}
    return sources, expected, list(omitted.values())


def portable_plan(variant='full', layout_root=DEFAULT_LAYOUT_ROOT, runtime=ROOT):
    """Read-only exact payload plan; no archives, stages or metadata are written."""
    layout_root = _layout_root(layout_root)
    from tools.verify_source_layout import verify
    verify(ROOT)
    runtime = Path(runtime).resolve()
    sources, dependencies, omitted = package_selection(variant)
    qt = _quick_runtime_files(runtime)
    entries = []
    for name in sorted(set(sources) | set(dependencies) | set(qt)):
        path = qt[name] if name in qt else checked_path(ROOT, sources.get(name, name))
        if name not in qt and not path.is_file():
            path = checked_path(runtime, runtime_input_name(runtime, name))
        if not path.is_file():
            raise FileNotFoundError(name)
        entries.append({'file': name, 'source': sources.get(name, name), 'bytes': path.stat().st_size})
    size = sum(item['bytes'] for item in entries)
    budget = variant_budget(variant)
    if size > budget:
        raise ValueError(f'{variant} uncompressed budget exceeded: {size} bytes > {budget}')
    return {'variant': variant, 'layout_root': layout_root, 'files': len(entries),
            'bytes': size, 'budget_bytes': budget,
            'runtime_sha256': digest(ROOT / 'dependencies/manifest.json'),
            'omitted': omitted, 'omitted_bytes': sum(item['bytes'] for item in omitted), 'entries': entries}


_CORE_NAME = re.compile(r'VWA-Core-(\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?)-x64\.zip')


def core_archive_name(version):
    name = f'VWA-Core-{version}-x64.zip'
    if not _CORE_NAME.fullmatch(name):
        raise ValueError('Invalid Core archive version')
    return name


def _check_output_variant(output, variant, layout_root=DEFAULT_LAYOUT_ROOT):
    _layout_root(layout_root)
    if variant == 'pure_core' and _CORE_NAME.fullmatch(output.name):
        return
    suffix = _variant(variant)['archive_suffix']
    if output.suffix.lower() != '.zip' or (suffix and not output.stem.casefold().endswith(suffix.casefold())):
        raise ValueError('Portable archive must have the edition-specific ZIP name: ' + portable_archive_name(variant))


def _normalize_sha256(value, label='--base-sha256'):
    text = str(value)
    if len(text) != 64 or any(character not in '0123456789abcdefABCDEF' for character in text):
        raise ValueError(label + ' must be exactly 64 hexadecimal characters')
    return text.lower()


def _sha256_argument(value):
    try:
        return _normalize_sha256(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _candidate_output(output):
    output = Path(output).resolve()
    if output.suffix.casefold() != '.zip':
        raise ValueError('Candidate output must be a ZIP file')
    if not any('candidates' in part.casefold() for part in output.parent.parts):
        raise ValueError('Candidate output must be inside a directory whose name contains "candidates"')
    if output.with_name(output.name + '.candidate.json').exists():
        raise ValueError('Candidate marker already exists')
    return output


def _candidate_report(report, base_sha256=None):
    annotated = dict(report)
    annotated.update(
        build_kind='candidate',
        candidate={'status': 'unaccepted', 'manual_acceptance': 'pending',
                   'user_test_confirmed': False, 'published': False,
                   'release_ready': False, 'release_assets_manifest_created': False},
        notice='UNACCEPTED LOCAL CANDIDATE: not manually user-tested and not published.')
    if base_sha256 is not None:
        annotated['base_sha256'] = base_sha256
    return annotated


def write_candidate_marker(report, output, base_sha256=None):
    """Mark a local candidate and its final report as unaccepted and unpublished."""
    output = _candidate_output(output)
    annotated = _candidate_report(report, base_sha256)
    build_report = output.with_suffix('.build.json')
    build_report.write_text(json.dumps(annotated, indent=2), encoding='utf-8')
    marker = dict(annotated)
    marker['build_report'] = {'name': build_report.name, 'sha256': digest(build_report)}
    marker_path = output.with_name(output.name + '.candidate.json')
    with marker_path.open('x', encoding='utf-8') as stream:
        json.dump(marker, stream, ensure_ascii=False, indent=2)
    print(json.dumps(marker), flush=True)
    return annotated


def _portable_inventory(entries, variant, omitted, layout_root=DEFAULT_LAYOUT_ROOT):
    result = {'format': 1, 'layout_root': _layout_root(layout_root), 'entries': entries}
    result.update(variant=variant, omitted=omitted)
    return result


def portable_bytecode_source(name):
    """Return the paired source name for a portable bytecode member."""
    if name.startswith(PORTABLE_PYCACHE + 'src/'):
        relative = name.removeprefix(PORTABLE_PYCACHE)
        if _PYCACHE_SUFFIX.search(relative):
            return _PYCACHE_SUFFIX.sub('.py', relative)
    return None


def _add_portable_bytecode(archive, layout_root, sources, dependencies, remaining_bytes):
    # Use checked hashes: ZIP extraction can change source mtimes, and an
    # extracted installation can be moved or receive a source-only update.
    runtimes = {f'cpython-{match[1]}' for name in dependencies
                if (match := re.fullmatch(r'dependencies/vocal2midi/python/python(\d{2,})\.dll', name))}
    tag = sys.implementation.cache_tag
    if not tag or not re.fullmatch(r'cpython-\d+', tag) or (runtimes and runtimes != {tag}):
        raise ValueError('Run bytecode precompilation using the portable CPython version.')
    entries = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        compiled = Path(folder) / 'compiled.pyc'
        for name, path in sorted(sources.items()):
            if not name.startswith('src/') or not name.endswith('.py'):
                continue
            member = PORTABLE_PYCACHE + name.removesuffix('.py') + f'.{tag}.pyc'
            py_compile.compile(str(path), cfile=str(compiled), dfile=name, doraise=True,
                               optimize=0, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
            data = compiled.read_bytes()
            remaining_bytes -= len(data)
            if remaining_bytes < 0:
                raise ValueError('Portable bytecode exceeds the uncompressed variant budget.')
            archive.writestr(layout_root + '/' + member, data)
            entries.append({'file': member, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    return entries


def _write_release_inventory(archive, entries, variant, omitted, layout_root):
    data = _portable_inventory(entries, variant, omitted, layout_root)
    archive.writestr(layout_root + '/release-inventory.json',
                     json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def _delivery_routes(report):
    from vwa.preparation.download_sources import mirror_records, mirrored_asset
    for asset in (report['archive'], *report.get('parts', ())):
        mirrored_asset(asset)
    return {'mirror_bases': mirror_records(report['mirror_bases'], base=True)} if 'mirror_bases' in report else {}


def _portable_metadata(report):
    variant = report.get('variant', 'full')
    layout_root = _layout_root(report.get('layout_root', DEFAULT_LAYOUT_ROOT))
    release = {'variant': variant, 'layout_root': layout_root}
    version = json.loads(inventory_path('version.json').read_text(encoding='utf-8-sig'))['version']
    result = {'version': version, 'variant': variant, 'archive': report['archive'],
              'parts': report.get('parts', []), 'portable_release': release,
              'layout_root': layout_root, **_delivery_routes(report)}
    if 'runtime_sha256' in report:
        result['runtime_sha256'] = report['runtime_sha256']
    for key in ('build_kind', 'candidate', 'notice'):
        if key in report:
            result[key] = report[key]
    return result


def write_portable_metadata(report, target):
    """Write portable metadata separately from program update catalogs."""
    target = Path(target).resolve()
    if target.name.casefold() == 'release-assets.json':
        raise ValueError('Portable metadata must not replace release-assets.json')
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    download = _portable_metadata(report)
    data = dict(download)
    data['portable_downloads'] = {report.get('variant', 'full'): download}
    with target.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    return data


def _require_packaging_safety(variant, *, runtime=None, base=None, base_sha256=None):
    from tools.verify_packaging_safety import require_safe
    require_safe(variant, runtime=runtime, base=base, base_sha256=base_sha256)


def build(output, runtime, compression=6, variant='full', layout_root=DEFAULT_LAYOUT_ROOT, *,
          precompile_pycache=False):
    layout_root = _layout_root(layout_root)
    from tools.verify_source_layout import verify
    verify(ROOT)
    _check_output_variant(output, variant, layout_root)
    _require_packaging_safety(variant, runtime=runtime)
    source_names, expected, omitted = package_selection(variant)
    qt = _quick_runtime_files(runtime)
    names = sorted(set(source_names) | set(expected) | set(qt))
    sources = []
    total = 0
    for name in names:
        path = qt[name] if name in qt else checked_path(ROOT, source_names.get(name, name))
        if not path.is_file():
            path = checked_path(runtime, runtime_input_name(runtime, name))
        if not path.is_file():
            raise FileNotFoundError(name)
        sources.append((name, path))
        total += path.stat().st_size
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    inventory = []
    done = 0
    last = started = time.monotonic()
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=compression, allowZip64=True) as archive:
        for name, path in sources:
            h = hashlib.sha256()
            size = 0
            info = zipfile.ZipInfo.from_file(path, arcname=layout_root + '/' + name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info._compresslevel = compression
            with path.open('rb') as src, archive.open(info, 'w', force_zip64=True) as dst:
                for chunk in iter(lambda: src.read(BLOCK), b''):
                    h.update(chunk)
                    size += len(chunk)
                    dst.write(chunk)
            entry = {'file': name, 'bytes': size, 'sha256': h.hexdigest()}
            if name in expected and (entry['bytes'], entry['sha256']) != (expected[name]['bytes'], expected[name]['sha256']):
                raise ValueError('Dependency changed: ' + name)
            inventory.append(entry)
            done += size
            if time.monotonic() - last > 15:
                print(f'ZIP {done / 1024**3:.2f}/{total / 1024**3:.2f} GiB', flush=True)
                last = time.monotonic()
        if precompile_pycache:
            bytecode = _add_portable_bytecode(
                archive, layout_root, dict(sources), expected, variant_budget(variant) - total,
            )
            inventory.extend(bytecode)
            total += sum(entry['bytes'] for entry in bytecode)
        _write_release_inventory(archive, inventory, variant, omitted, layout_root)
    sha = digest(output)
    output.with_suffix(output.suffix + '.sha256').write_text(sha + '  ' + output.name + '\n', encoding='ascii')
    report = {'archive': {'name': output.name, 'bytes': output.stat().st_size, 'sha256': sha},
              'variant': variant, 'layout_root': layout_root,
              'runtime_sha256': digest(ROOT / 'dependencies/manifest.json'),
              'omitted_bytes': sum(item['bytes'] for item in omitted),
              'files': len(inventory) + 1, 'uncompressed_bytes': total, 'seconds': round(time.monotonic()-started, 2)}
    output.with_suffix('.build.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report), flush=True)
    return report

def split(archive, size_mib):
    parts = []
    with archive.open('rb') as source:
        number = 1
        while True:
            remaining = size_mib * 1024**2
            first = source.read(min(remaining, BLOCK))
            if not first:
                break
            path = archive.with_name(archive.name + f'.{number:03d}')
            if path.exists():
                raise FileExistsError(path)
            h = hashlib.sha256()
            written = 0
            with path.open('xb') as target:
                chunk = first
                while chunk:
                    target.write(chunk)
                    h.update(chunk)
                    written += len(chunk)
                    remaining -= len(chunk)
                    chunk = source.read(min(remaining, BLOCK)) if remaining else b''
            parts.append({'name': path.name, 'bytes': written, 'sha256': h.hexdigest()})
            print(f'Split part {number}: {written / 1024**2:.1f} MiB', flush=True)
            number += 1
    return parts


DEFAULT_FULL_PACKAGE_NOTICE = (
    '本次更新包含更新器核心、运行库与基础设施升级，请前往发布页下载最新完整便携包。'
    '迁移时请保留原目录中的 jobs、config.json 与 user-presets，即可完整保留任务与个人设置。'
)


def write_release_metadata(report, folder, *, full_package_required=False,
                           full_package_notice='', min_inplace_version='', runtime_patches=None):
    """Finalize existing archives without rebuilding the large portable ZIP."""
    if report.get('variant', 'full') != 'full':
        raise ValueError('Core and JPN metadata stay separate from the full update catalog')
    folder = Path(folder).resolve()
    version = json.loads(inventory_path('version.json').read_text(encoding='utf-8'))['version']
    runtime_sha = digest(ROOT / 'dependencies/manifest.json')
    notes = release_notes(version)
    notice = str(full_package_notice or '').strip()
    if full_package_required:
        notice = notice or DEFAULT_FULL_PACKAGE_NOTICE
        banner = f'【重要 · 本次需要全量更新】\n{notice}\n\n'
        if not notes.startswith('【重要'):
            notes = banner + notes
    public = {'version': version, 'archive': report['archive'], 'parts': report['parts'],
              'release_notes': notes, 'layout_root': report.get('layout_root', DEFAULT_LAYOUT_ROOT),
              **_delivery_routes(report)}
    if full_package_required:
        public['full_package_required'] = True
        public['full_package_notice'] = notice
        public['min_inplace_version'] = str(min_inplace_version or version)
    else:
        public['min_inplace_version'] = str(min_inplace_version or RELEASE_POLICY['v3_to_v4']['target_version'])
    from tools.update_apply import validate_destination
    destination = validate_destination(folder, 'release-assets.json')
    identity = _desktop_identity()
    if not identity:
        raise ValueError('VWA portable metadata must declare its Quick runtime identity.')
    from tools.build_app_update import build as build_app_update
    from tools.update_apply import desktop_identity, runtime_patch_name, validate_quick_program
    from vwa.app.common import atomic_json
    public.update(**identity)
    if not full_package_required:
        program = folder / 'VWA-Program-Update.zip'
        if program.is_file():
            with zipfile.ZipFile(program) as zipped:
                inventory = json.loads(zipped.read('update-inventory.json'))
            if (inventory['version'] != version or inventory['runtime_sha256'] != runtime_sha
                    or desktop_identity(inventory) != identity):
                raise ValueError('Existing Quick program archive does not match this release.')
            validate_quick_program(item['file'] for item in inventory['entries'])
            update = {'name': program.name, 'bytes': program.stat().st_size, 'sha256': digest(program),
                      'runtime_sha256': runtime_sha, **identity}
        else:
            update = build_app_update(program)
        public['program_update'] = update
        if runtime_patches:
            verified_patches = []
            for patch_path in runtime_patches:
                p = Path(patch_path).resolve()
                runtime_patch_name({'name': p.name})
                with zipfile.ZipFile(p) as zipped:
                    pdoc = json.loads(zipped.read('runtime-patch.json'))
                if (pdoc.get('version') != version or desktop_identity(pdoc) != identity
                        or pdoc.get('target_runtime_sha256') != runtime_sha):
                    raise ValueError('Runtime patch does not match this release: ' + p.name)
                verified_patches.append({
                    'name': p.name,
                    'bytes': p.stat().st_size,
                    'sha256': digest(p),
                    'source_runtime_sha256': pdoc['source_runtime_sha256'],
                    'target_runtime_sha256': runtime_sha,
                    **identity,
                })
            public['runtime_patches'] = verified_patches
    from tools.build_update_catalog import verify_catalog_assets
    verify_catalog_assets(public, folder)
    atomic_json(destination, public)
    from tools.generate_sbom import write_release_supply_chain
    write_release_supply_chain(ROOT, folder)
    return public


def _extra_has_id(extra, wanted):
    cursor = 0
    while cursor < len(extra):
        if len(extra) - cursor < 4:
            raise ValueError('Corrupt ZIP extra field')
        field_id, size = struct.unpack_from('<HH', extra, cursor)
        cursor += 4
        end = cursor + size
        if end > len(extra):
            raise ValueError('Corrupt ZIP extra field')
        if field_id == wanted:
            return True
        cursor = end
    return False


def _rewrite_portable_extra(extra, filename):
    """Remove stale ZIP64 values and refresh an Info-ZIP Unicode path."""
    encoded = filename.encode('utf-8')
    rewritten = []
    cursor = 0
    while cursor < len(extra):
        if len(extra) - cursor < 4:
            raise ValueError('Corrupt ZIP extra field')
        field_id, size = struct.unpack_from('<HH', extra, cursor)
        payload_start = cursor + 4
        end = payload_start + size
        if end > len(extra):
            raise ValueError('Corrupt ZIP extra field')
        payload = extra[payload_start:end]
        if field_id == 0x0001:
            pass
        elif field_id == 0x7075 and payload and payload[0] == 1:
            payload = b'\x01' + struct.pack('<L', zlib.crc32(encoded) & 0xffffffff) + encoded
            rewritten.append(struct.pack('<HH', field_id, len(payload)) + payload)
        else:
            rewritten.append(struct.pack('<HH', field_id, size) + payload)
        cursor = end
    return b''.join(rewritten)


def _read_portable_base(original):
    names = original.namelist()
    found = []
    for root in LAYOUT_ROOTS:
        member = root + '/release-inventory.json'
        matches = [name for name in names if name == member]
        if len(matches) > 1:
            raise ValueError('Duplicate portable inventory in base ZIP')
        if matches:
            found.append((root, member))
    if len(found) != 1:
        raise ValueError('Base ZIP must contain the canonical VWA portable root')
    root, member = found[0]
    data = json.loads(original.read(member))
    if data.get('format') != 1 or not isinstance(data.get('entries'), list):
        raise ValueError('Invalid portable inventory in base ZIP')
    declared = data.get('layout_root')
    if declared is not None and declared != root:
        raise ValueError('Portable inventory layout root does not match its path')
    entries = data['entries']
    if any(not isinstance(entry, dict) or not isinstance(entry.get('file'), str) for entry in entries):
        raise ValueError('Invalid portable inventory entry in base ZIP')
    if len({entry['file'] for entry in entries}) != len(entries):
        raise ValueError('Duplicate portable inventory entry in base ZIP')
    return root, entries


def _local_records(original):
    records = {}
    offsets = set()
    infos = sorted(original.infolist(), key=lambda info: info.header_offset)
    for index, info in enumerate(infos):
        if info.filename in records or info.header_offset in offsets:
            raise ValueError('Duplicate or overlapping portable ZIP record')
        end = infos[index + 1].header_offset if index + 1 < len(infos) else original.start_dir
        if end < info.header_offset:
            raise ValueError('Invalid portable ZIP local record order')
        records[info.filename] = (info, end)
        offsets.add(info.header_offset)
    return records


def _local_data_offset(original, info):
    original.fp.seek(info.header_offset)
    header = original.fp.read(30)
    if len(header) != 30:
        raise ValueError('Incomplete ZIP local header')
    fields = struct.unpack('<4s5H3L2H', header)
    signature, _, flags, compress_type, _, _, _, compress_size, file_size, name_len, extra_len = fields
    if signature != b'PK\x03\x04' or compress_type != info.compress_type:
        raise ValueError('Invalid ZIP local header')
    if flags & 0x0001:
        raise ValueError('Encrypted portable ZIP members are not supported')
    raw_name = original.fp.read(name_len)
    local_extra = original.fp.read(extra_len)
    if len(raw_name) != name_len or len(local_extra) != extra_len:
        raise ValueError('Incomplete ZIP local header')
    local_name = raw_name.decode('utf-8' if flags & 0x0800 else 'cp437')
    cursor = 0
    while cursor + 4 <= len(local_extra):
        field_id, size = struct.unpack_from('<HH', local_extra, cursor)
        payload_end = cursor + 4 + size
        if payload_end > len(local_extra):
            raise ValueError('Corrupt ZIP local extra field')
        if field_id == 0x7075:
            payload = local_extra[cursor + 4:payload_end]
            if len(payload) >= 5 and payload[0] == 1 and struct.unpack_from('<L', payload, 1)[0] == (
                    zlib.crc32(raw_name) & 0xffffffff):
                local_name = payload[5:].decode('utf-8')
        cursor = payload_end
    if local_name != info.filename:
        raise ValueError('ZIP local and central filenames disagree')
    zip64 = (compress_size == 0xffffffff or file_size == 0xffffffff
             or _extra_has_id(local_extra, 0x0001))
    return flags, zip64, info.header_offset + 30 + name_len + extra_len


def _copy_compressed_record(original, destination, source_info, record_end, new_name):
    flags, zip64, data_start = _local_data_offset(original, source_info)
    data_end = data_start + source_info.compress_size
    if record_end < data_end:
        raise ValueError('Incomplete compressed ZIP member')
    info = copy.copy(source_info)
    info.filename = new_name
    if hasattr(info, 'orig_filename'):
        info.orig_filename = new_name
    info.extra = _rewrite_portable_extra(info.extra, new_name)
    info.flag_bits = flags
    destination.fp.seek(destination.start_dir)
    info.header_offset = destination.fp.tell()
    destination._writecheck(info)
    destination._didModify = True
    destination.fp.write(info.FileHeader(zip64))
    original.fp.seek(data_start)
    remaining = record_end - data_start
    while remaining:
        chunk = original.fp.read(min(BLOCK, remaining))
        if not chunk:
            raise ValueError('Incomplete ZIP local record')
        destination.fp.write(chunk)
        remaining -= len(chunk)
    destination.filelist.append(info)
    destination.NameToInfo[new_name] = info
    destination.start_dir = destination.fp.tell()


def update_from_zip(output, base, compression=1, variant='full', layout_root=DEFAULT_LAYOUT_ROOT, *,
                    base_layout_root=None, base_sha256=None, precompile_pycache=False):
    """Reuse verified compressed runtime members when only source changes.

    Compressed data and data descriptors are copied byte-for-byte after
    validating the VWA layout, source version and runtime identity.
    """
    if base_layout_root is not None:
        _layout_root(base_layout_root)
    layout_root = _layout_root(layout_root)
    from tools.verify_source_layout import verify
    verify(ROOT)
    _check_output_variant(output, variant, layout_root)
    if base_sha256 is None:
        expected_base = base.with_suffix(base.suffix + '.sha256').read_text(encoding='ascii').split()[0]
    else:
        expected_base = _normalize_sha256(base_sha256)
    _require_packaging_safety(variant, base=base, base_sha256=expected_base)
    source_names, dependencies, omitted = package_selection(variant)
    identity = _desktop_identity()
    if identity:
        from tools.package_inventory import REQUIRED_QT_FILES
        from tools.update_apply import desktop_identity, require_inplace_versions
        # Inspect the already checksum-verified base before creating output.
        with zipfile.ZipFile(base) as archive:
            base_root, base_entries = _read_portable_base(archive)
            version = json.loads(archive.read(base_root + '/version.json'))
            require_inplace_versions(version['version'], RELEASE_POLICY['v3_to_v4']['target_version'])
            wheel_receipt = base_root + '/runtime/qt6/WHEELS.json'
            if (desktop_identity(version) != identity or wheel_receipt not in archive.namelist()
                    or json.loads(archive.read(wheel_receipt)).get('version') != identity['qt_version']):
                raise ValueError('Use a complete build when the portable Qt runtime has changed.')
            qt = {item['file']: item for item in base_entries if item['file'].startswith('runtime/qt6/')}
            if not all('runtime/qt6/' + file in qt for file in REQUIRED_QT_FILES):
                raise ValueError('The base ZIP has an incomplete Quick runtime.')
        dependencies.update(qt)
    names = sorted(set(source_names) | set(dependencies))
    if output.exists():
        raise FileExistsError(output)
    started = time.monotonic()
    inventory = []
    reused = changed = 0
    with zipfile.ZipFile(base) as original, zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=compression, allowZip64=True) as destination:
        base_root, base_entries = _read_portable_base(original)
        if base_layout_root is not None and base_root != base_layout_root:
            raise ValueError('Base ZIP layout root does not match --base-layout-root')
        old_entries = {entry['file']: entry for entry in base_entries}
        records = _local_records(original)
        for name in names:
            old = old_entries.get(name)
            if name in source_names:
                path = checked_path(ROOT, source_names[name])
                new = {'file': name, 'bytes': path.stat().st_size, 'sha256': digest(path)}
            else:
                # Match build()'s release inventory. The dependency manifest
                # additionally records provenance, which is not a byte change.
                row = dependencies[name]
                new = {'file': name, 'bytes': row['bytes'], 'sha256': row['sha256']}
            if name in dependencies and (new['bytes'], new['sha256']) != (dependencies[name]['bytes'], dependencies[name]['sha256']):
                raise ValueError('Frozen dependency source changed: ' + name)
            if old == new:
                old_member = base_root + '/' + name
                if old_member not in records:
                    raise ValueError('Portable inventory entry is missing from base ZIP: ' + name)
                source_info, record_end = records[old_member]
                _copy_compressed_record(original, destination, source_info, record_end,
                                        layout_root + '/' + name)
                reused += 1
            else:
                if name not in source_names:
                    raise ValueError('New binary dependency requires a complete build: ' + name)
                destination.write(path, arcname=layout_root + '/' + name)
                changed += 1
            inventory.append(new)
        if precompile_pycache:
            paths = {name: checked_path(ROOT, source) for name, source in source_names.items()}
            remaining = variant_budget(variant) - sum(entry['bytes'] for entry in inventory)
            inventory.extend(_add_portable_bytecode(destination, layout_root, paths, dependencies, remaining))
        _write_release_inventory(destination, inventory, variant, omitted, layout_root)
    sha = digest(output)
    output.with_suffix(output.suffix + '.sha256').write_text(sha + '  ' + output.name + '\n', encoding='ascii')
    report = {'archive': {'name': output.name, 'bytes': output.stat().st_size, 'sha256': sha},
              'variant': variant, 'layout_root': layout_root,
              'runtime_sha256': digest(ROOT / 'dependencies/manifest.json'),
              'omitted_bytes': sum(item['bytes'] for item in omitted),
              'files': len(inventory)+1, 'uncompressed_bytes': sum(e['bytes'] for e in inventory),
              'reused_compressed_files': reused, 'updated_source_files': changed,
              'seconds': round(time.monotonic()-started, 2)}
    if base_sha256 is not None:
        report['base_sha256'] = expected_base
    output.with_suffix('.build.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report), flush=True)
    return report
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--plan-profile',choices=('complete','music','japanese'),help='Inspect dependency space without creating an archive')
    parser.add_argument('--variant', choices=(*PORTABLE_VARIANTS, 'pure_core'))
    parser.add_argument('--pack-policy', nargs='?', const=PACK_POLICY, type=Path,
                        help='Validate pack ownership and select Pure Core by default')
    parser.add_argument('--layout-root', choices=LAYOUT_ROOTS, default=DEFAULT_LAYOUT_ROOT)
    parser.add_argument('--print-default-name', action='store_true',
                        help='Print the default archive name for the selected variant and layout root')
    parser.add_argument('--default-name', choices=tuple(LAYOUT_ROOTS), help=argparse.SUPPRESS)
    parser.add_argument('--plan-only', action='store_true', help='Print exact portable inputs without creating an archive')
    parser.add_argument('--mirror-bases', type=Path, help='JSON list of public mirror base routes')
    parser.add_argument('--portable-metadata', type=Path, help='Write separate portable metadata; never build a program update implicitly')
    parser.add_argument('--runtime-dir', type=Path, default=ROOT)
    parser.add_argument('--base-zip', type=Path, help='Reuse unchanged members from a checksum-verified previous ZIP')
    parser.add_argument('--base-sha256', type=_sha256_argument,
                        help='Expected SHA-256 of --base-zip; avoids requiring its .sha256 sidecar')
    parser.add_argument('--base-layout-root', choices=LAYOUT_ROOTS,
                        help='Require the base ZIP to use the canonical VWA root')
    parser.add_argument('--compression', type=int, choices=range(10), default=6)
    parser.add_argument('--precompile-pycache', action=argparse.BooleanOptionalAction, default=True,
                        help='Include a relocatable checked-hash bytecode cache for the portable Python runtime (default: enabled)')
    parser.add_argument('--split-mib', type=int, default=0)
    parser.add_argument('--full-package-required', action='store_true',
                        help='Push a universal full-package update notice to all existing clients (omit in-place update assets)')
    parser.add_argument('--full-package-notice', default='',
                        help='Custom Chinese migration guidance prepended to release notes when --full-package-required is set')
    parser.add_argument('--min-inplace-version', default='',
                        help='Minimum installed version eligible for in-place updates; older clients are guided to full package')
    parser.add_argument('--runtime-patch', dest='runtime_patches', type=Path, action='append', default=[],
                        help='Verified VWA-Runtime-Patch*.zip archive(s) to advertise for VWA 4.x clients')
    parser.add_argument('--user-test-confirmed', action='store_true', help='Use only after explicit user testing confirmation')
    parser.add_argument('--candidate-build', action='store_true',
                        help='Build an explicitly unaccepted local candidate under a candidates directory')
    args = parser.parse_args(argv)
    if args.pack_policy:
        selected = pack_policy_inventory(policy=args.pack_policy)
        if selected != pack_policy_inventory():
            parser.error('Pack ownership differs from the canonical release policy')
    args.variant = args.variant or ('pure_core' if args.pack_policy else 'full')
    if args.default_name is not None or args.print_default_name:
        selected_root = args.default_name or args.layout_root
        print(portable_archive_name(args.variant, selected_root))
        return 0
    if args.plan_only:
        print(json.dumps(portable_plan(args.variant, args.layout_root, args.runtime_dir), ensure_ascii=False, indent=2))
        return 0
    if args.plan_profile:
        from vwa.app.dependency_profiles import installation_plan
        print(json.dumps(installation_plan(args.plan_profile),indent=2))
        return 0
    if args.candidate_build and args.user_test_confirmed:
        parser.error('--candidate-build and --user-test-confirmed are mutually exclusive')
    if args.candidate_build:
        if args.output is None:
            parser.error('--candidate-build requires an explicit --output ZIP path')
        try:
            args.output = _candidate_output(args.output)
        except ValueError as exc:
            parser.error(str(exc))
    elif args.output is None:
        args.output = ROOT / portable_archive_name(args.variant, args.layout_root)
    if not (args.candidate_build or args.user_test_confirmed):
        parser.error('Local user testing must be confirmed before creating a portable release archive; '
                     'use --candidate-build only for an unaccepted local candidate.')
    if args.base_sha256 is not None and args.base_zip is None:
        parser.error('--base-sha256 requires --base-zip')
    if args.split_mib and not 1 <= args.split_mib < 2048:
        parser.error('Release parts must be between 1 and 2047 MiB')
    if args.variant != 'full' and args.split_mib and not args.portable_metadata:
        parser.error('Split Core and JPN archives require separate --portable-metadata')
    if args.portable_metadata:
        if args.candidate_build:
            try:
                args.portable_metadata.resolve().relative_to(args.output.parent)
            except ValueError:
                parser.error('Candidate portable metadata must stay inside the candidate output directory')
        if args.portable_metadata.name.casefold() == 'release-assets.json' or args.portable_metadata.exists():
            parser.error('Choose a new portable metadata file distinct from release-assets.json')
    mirror_bases = None
    if args.mirror_bases:
        from vwa.preparation.download_sources import mirror_records
        mirror_bases = mirror_records(json.loads(args.mirror_bases.read_text(encoding='utf-8')), base=True)
    _check_output_variant(args.output, args.variant, args.layout_root)
    report = (update_from_zip(args.output.resolve(), args.base_zip.resolve(), args.compression, args.variant,
                                  args.layout_root, base_layout_root=args.base_layout_root,
                                  base_sha256=args.base_sha256, precompile_pycache=args.precompile_pycache)
              if args.base_zip else build(args.output, args.runtime_dir.resolve(), args.compression,
                                          args.variant, args.layout_root,
                                          precompile_pycache=args.precompile_pycache))
    report['layout_root'] = args.layout_root
    if mirror_bases is not None:
        report['mirror_bases'] = mirror_bases
    if args.split_mib:
        report['parts'] = split(args.output.resolve(), args.split_mib)
        if not args.candidate_build and not args.portable_metadata:
            write_release_metadata(
                report, args.output.resolve().parent,
                full_package_required=args.full_package_required,
                full_package_notice=args.full_package_notice,
                min_inplace_version=args.min_inplace_version,
                runtime_patches=args.runtime_patches,
            )
    if args.candidate_build:
        report = write_candidate_marker(report, args.output, args.base_sha256)
    if args.portable_metadata:
        write_portable_metadata(report, args.portable_metadata)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
