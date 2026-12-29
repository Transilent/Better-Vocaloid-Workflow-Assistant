"""Read-only portable preflight. CI verifies the plan; builds must verify the actual input bytes."""
import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import build_portable as portable
from tools.package_inventory import REQUIRED_QT_FILES
from tools.verify_source_layout import verify as verify_source
from vwa.app.common import native_path
from vwa.app.vwa_paths import TOOL_PATHS

GATES = ('required_assets', 'forbidden_assets', 'inventories_sha256',
         'tier_policy_budget', 'third_party_notices', 'isolated_layout_imports')
MIB = 1024**2
QT_PREFIX = 'runtime/qt6/'
QT_PLAN_RESERVE = 256 * MIB
GENERATED_PLAN_RESERVE = 16 * MIB
UNPINNED_FILE_LIMIT = 16 * MIB
GENERATED = {'VWA.exe', 'Start-Quick.bat', 'components/native-audio/vwa_native_output.dll',
             'components/native-audio/vwa_chorus_pitch.dll', 'components/native-audio/chorus-pitch.json',
             'components/native-audio/native-audio.json',
             'components/native-audio/vwa_mixdown_core.dll', 'components/native-audio/mixdown-core.json'}
NATIVE = {
    'components/native-audio/vwa_native_output.dll': 'components/native-audio/native-audio.json',
    'components/native-audio/vwa_chorus_pitch.dll': 'components/native-audio/chorus-pitch.json',
    'components/native-audio/vwa_mixdown_core.dll': 'components/native-audio/mixdown-core.json',
}
PYTHON = 'dependencies/vocal2midi/python/'
QWEN_BIN = 'dependencies/vocal2midi/inference/qwen3asr_dml/bin/'
V2 = 'dependencies/vocal2midi2/'
ROOT_NOTICES = ('THIRD_PARTY_NOTICES.md', 'THIRD_PARTY_NOTICES.zh-CN.md')
EXCLUDED = {'browser', '1218_hfa_model_new_dict', 'hubertfa', 'jobs', 'cache', 'accounts', 'user-presets',
            'publish-packages', '.git', '__pycache__', 'work', 'quality-test', '.ssh', '.gnupg', '.aws', '.codex'}
PUBLIC_CA = {PYTHON + 'Lib/site-packages/' + name for name in ('certifi/cacert.pem', 'pip/_vendor/certifi/cacert.pem')}
PRIVATE = re.compile(
    r'^(?:\.env(?:\..*)?|\.netrc|\.npmrc|id_(?:rsa|ed25519)(?:\.pub)?|'
    r'(?:[\w-]+[-_])?(?:tokens?|cookies?|credentials?|secrets?|accounts|keyring|oauth|auth[_-]state)'
    r'(?:[-_][\w-]+)?(?:\.(?:json|txt|dat|db|sqlite3?|yml|yaml|ini|pkl|pickle))?)$', re.I)
RUNTIME_MODEL_EXAMPLES = {
    'components/swift-f0/model.onnx',
    *(PYTHON + 'Lib/site-packages/' + name for name in (
        'distutils-precedence.pth', 'pywin32.pth', 'onnxruntime/datasets/logreg_iris.onnx',
        'onnxruntime/datasets/mul_1.onnx', 'onnxruntime/datasets/sigmoid.onnx',
    )),
}
WEIGHT = re.compile(r'\.(?:onnx(?:_data)?|gguf|safetensors|ckpt|pth|pt|pb|tflite|ort|h5|mlx|engine)$', re.I)
SHA256 = re.compile(r'[a-f0-9]{64}', re.I)

# The directories follow the runtime asset selectors. Entry points below pin
# individual files so a partial tree cannot stand in for a complete model.
QWEN_RUNTIME_DLLS = (
    'ggml-base.dll', 'ggml-cpu-alderlake.dll', 'ggml-cpu-cannonlake.dll', 'ggml-cpu-cascadelake.dll',
    'ggml-cpu-cooperlake.dll', 'ggml-cpu-haswell.dll', 'ggml-cpu-icelake.dll', 'ggml-cpu-ivybridge.dll',
    'ggml-cpu-piledriver.dll', 'ggml-cpu-sandybridge.dll', 'ggml-cpu-sapphirerapids.dll',
    'ggml-cpu-skylakex.dll', 'ggml-cpu-sse42.dll', 'ggml-cpu-x64.dll', 'ggml-cpu-zen4.dll',
    'ggml-vulkan.dll', 'ggml.dll', 'libomp140.x86_64.dll', 'llama.dll',
)
MODEL_FILES = {
    'separation': (('UVR-MDX-NET-Inst_HQ_3.onnx', 'mdx-model-data.json'),
                   ('UVR_MDXNET_KARA_2.onnx', 'mdx-model-data.json')),
    'japanese': (('model.onnx', 'model.meta.json', 'phoneme_vocab.json', 'README.md'),),
    'kashi_g2p': (('model.onnx', 'lexicon.txz', 'LICENSE', 'THIRD_PARTY_NOTICES.md'),),
    'alignment': (('model.onnx', 'prepare.onnx', 'score.onnx', 'select.onnx', 'spectrogram.onnx',
                   'config.json', 'vocabulary.json', 'SOURCE.json', 'UPSTREAM-CODE-LICENSE',
                   'assets/LstmG2p-Eng/decoder.onnx', 'assets/LstmG2p-Eng/encoder.onnx',
                   'assets/LstmG2p-Eng/char.json', 'assets/LstmG2p-Eng/config.json',
                   'assets/LstmG2p-Eng/phonemes.json', 'dictionaries/ds-zh-pinyin-lite.txt',
                   'dictionaries/ds_cmudict-07b.txt', 'dictionaries/japanese_dict_full.txt',
                   'dictionaries/jyutping_dict.txt'),),
    'transcription': (('config.json', 'bd2dur.onnx', 'dur2bd.onnx', 'encoder.onnx',
                       'estimator.onnx', 'segmenter.onnx'),),
    'pitch': (('rmvpe.onnx',),),
    'chinese': (
        ('qwen3_asr_encoder_backend.fp16.onnx', 'qwen3_asr_encoder_frontend.fp16.onnx',
         'qwen3_asr_llm.f16.gguf'),
        QWEN_RUNTIME_DLLS,
    ),
}
BASE_FILES = set(portable.WORLD_RUNTIME_FILES) | {portable.SEPARATION_NOTICE} | {PYTHON + f for f in ('python.exe', 'python312.dll', 'LICENSE.txt')} | {
    'dependencies/ffmpeg/ffmpeg.exe', 'dependencies/export/libresvip/__init__.py',
    V2 + 'application/pipeline.py', V2 + 'inference/API/game_api.py',
    V2 + 'inference/API/rmvpe_api.py', V2 + 'inference/ja_onnx_g2p.py',
    V2 + 'inference/qwen3asr_dml/llama.py', V2 + 'LICENSE', V2 + 'ACKNOWLEDGEMENTS.md',
}
IMPORTS = ('vwa.app.vwa_config', 'vwa.app.component_operations', 'vwa.formats.score_ir',
           'vwa.formats.conversion_registry', 'vwa.state.project_state', 'vwa.ui.quick_runtime')
NOTICE_TERMS = (
    'UVR-MDX-NET-Inst_HQ_3.onnx', 'UVR_MDXNET_KARA_2.onnx', 'TRvlvr/model_repo',
    'openvpi/GAME', 'Dream-High/RMVPE', 'Xiantaidu/RomajiASR', 'openvpi/TIFA',
    'Xiantaidu/kashi-g2p', 'Qwen3-ASR-1.7B-DML', 'Jellyfin', 'LibreSVIP', 'Python', 'Qt',
)


def safe_name(name):
    if not isinstance(name, str) or not name:
        raise ValueError('Invalid empty or non-string path')
    parts = name.split('/')
    if any(not part or part in {'.', '..'} or part.endswith(('.', ' '))
           or re.search(r'[<>:"\\|?*\x00-\x1f]', part) or PureWindowsPath(part).is_reserved()
           for part in parts):
        raise ValueError(f'Invalid or traversing path: {name}')
    return parts


def safe_path(root, name):
    path = root
    for part in safe_name(name):
        path = path / part
        try:
            info = Path(native_path(path)).lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError(f'Symbolic link or junction: {name}')
    return Path(native_path(path))


def real_root(path):
    path = Path(path).absolute()
    if not path.is_dir():
        raise ValueError(f'Input directory missing: {path}')
    if path.parent != path:
        safe_path(Path(path.anchor), path.relative_to(path.anchor).as_posix())
    return path


def forbidden(name):
    parts = [part.casefold() for part in safe_name(name)]
    if (set(parts) & EXCLUDED or any(PRIVATE.fullmatch(part) for part in parts) or
            (name not in PUBLIC_CA and Path(parts[-1]).suffix in {'.pyc', '.pyo', '.pem', '.key', '.pfx', '.p12', '.kdbx'})):
        raise ValueError(f'Forbidden or private payload: {name}')
    if parts[:2] == ['dependencies', 'vocal2midi'] and not (
            parts[2:3] == ['python']
            or any(name.startswith(prefix) for prefixes in portable.MODEL_GROUPS.values() for prefix in prefixes)
            or (name.startswith(QWEN_BIN) and len(parts) == 6 and parts[-1].endswith('.dll'))):
        raise ValueError(f'Retired Vocal2Midi v1 payload: {name}')
    if name.startswith('dependencies/optional/'):
        raise ValueError(f'Optional download payload in portable inputs: {name}')


def indexed(rows, field):
    found = {}
    folded = set()
    for row in rows:
        name = row[field]
        normalized = unicodedata.normalize('NFC', name).casefold()
        if normalized in folded:
            raise ValueError(f'Duplicate Windows path: {name}')
        folded.add(normalized)
        found[name] = row
    return found


def read_json(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('Duplicate JSON key')
        return result
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)


def pin(row):
    if type(row.get('bytes')) is not int or row['bytes'] < 0 or not SHA256.fullmatch(str(row.get('sha256', ''))):
        raise ValueError(f'Invalid size or SHA-256: {row.get("file", row.get("target"))}')
    return row['bytes'], row['sha256'].lower()


def verify_bytes(path, row):
    expected_size, expected_sha = pin(row)
    if not path.is_file() or path.stat().st_size != expected_size:
        raise ValueError(f'Missing file or byte count mismatch: {row.get("file", row.get("target"))}')
    if portable.digest(path) != expected_sha:
        raise ValueError(f'SHA-256 mismatch: {row.get("file", row.get("target"))}')


def require_names(expected, available, scope):
    missing = sorted(set(expected) - set(available))
    if missing:
        raise ValueError(f'{scope} missing {len(missing)} input(s): ' + ', '.join(missing[:15]))


def detached_import_smoke(sources, root):
    # Only copy selected Python sources. No writable links or runtime mounts.
    with tempfile.TemporaryDirectory(prefix='vwa-portable-import-', ignore_cleanup_errors=True) as folder:
        stage = Path(folder)
        for target, source in sources.items():
            if target.startswith('src/') and target.endswith('.py'):
                path = stage / target
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(safe_path(root, source).read_bytes())
        code = ('from importlib import import_module; import sys; from pathlib import Path; '
                'src = Path.cwd() / "src"; sys.path.insert(0, str(src)); '
                f'modules = [import_module(n) for n in {IMPORTS!r}]; '
                'assert all(Path(m.__file__).is_relative_to(src) for m in modules)')
        result = subprocess.run([sys.executable, '-I', '-B', '-c', code], cwd=stage,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=25)
        if result.returncode:
            raise ValueError('Isolated import failed: ' + result.stderr[-1600:])


def verify_native_sources(root, receipt):
    pins = read_json(receipt).get('sources_sha256')
    if not isinstance(pins, dict) or not pins:
        raise ValueError(f'Missing sources_sha256 in {receipt.name}')
    for name, expected in pins.items():
        if not name.startswith('src/native/') or not isinstance(expected, str):
            raise ValueError(f'Invalid native source pin: {name}')
        if portable.digest(safe_path(root, name)) != expected.lower():
            raise ValueError(f'Native source SHA-256 mismatch: {name} ({receipt.name})')


def qt_receipt(receipt, files, version, root):
    lock = safe_path(root, 'packaging/requirements-quick.lock.txt').read_text(encoding='utf-8')
    pins = dict(re.findall(r'^([\w-]+)==[^ ]+ --hash=sha256:([a-f0-9]{64})$', lock, flags=re.M))
    wheels = {row['project']: row['sha256'] for row in receipt['wheels']}
    licenses = receipt['license_files']
    if receipt['version'] != version or not pins or wheels != pins or not licenses:
        raise ValueError('Qt receipt differs from the reviewed wheel lock or lacks notices')
    if any(not name.startswith(QT_PREFIX) or '/licenses/' not in name for name in licenses):
        raise ValueError('Qt receipt contains an invalid license path')
    require_names([*licenses, *(QT_PREFIX + name for name in REQUIRED_QT_FILES)], files, 'Qt runtime')


def read_archive(archive):
    manifest = portable.DEFAULT_LAYOUT_ROOT + '/release-inventory.json'
    if archive.getinfo(manifest).file_size > 32 * MIB:
        raise ValueError('Base ZIP inventory exceeds its size limit')
    layout, rows = portable._read_portable_base(archive)
    by_name = indexed(rows, 'file')
    members = indexed([{'file': i.filename, 'info': i} for i in archive.infolist()], 'file')
    for name, row in members.items():
        safe_name(name)
        if (not name.startswith(layout + '/') or row['info'].is_dir()
                or row['info'].external_attr & 0x400
                or stat.S_IFMT(row['info'].external_attr >> 16) not in (0, stat.S_IFREG)):
            raise ValueError(f'Invalid base ZIP member: {name}')
        relative = name.removeprefix(layout + '/')
        source = portable.portable_bytecode_source(relative)
        if source is None:
            forbidden(relative)
        else:
            forbidden(source)
            if source not in by_name or relative not in by_name:
                raise ValueError(f'Portable bytecode has no paired inventoried source: {relative}')
            if not 16 < row['info'].file_size <= UNPINNED_FILE_LIMIT:
                raise ValueError(f'Invalid portable bytecode size: {relative}')
            verify_archive_member(archive, layout, relative, by_name[relative])
    expected = {layout + '/' + name for name in by_name} | {layout + '/release-inventory.json'}
    if members.keys() != expected:
        raise ValueError('Base ZIP members differ from its inventory')
    return layout, by_name


def verify_archive_member(archive, layout, name, row):
    size, digest = pin(row)
    member = layout + '/' + name
    if archive.getinfo(member).file_size != size:
        raise ValueError(f'Base ZIP byte count mismatch: {name}')
    with archive.open(member) as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
            raise ValueError(f'Base ZIP SHA-256 mismatch: {name}')


def audit(variants=('core', 'jpn', 'full'), *, runtime=None, base=None):
    root = portable.ROOT
    physical = runtime is not None or base is not None
    if physical and len(variants) != 1:
        raise ValueError('Physical audit requires exactly one variant')
    report = {'schema': 1, 'mode': 'physical_inputs' if physical else 'source_plan',
              'scope': ('actual bytes, pinned runtime and isolated source imports' if physical
                        else 'manifest pins, planned sizes and isolated source imports; runtime payloads unopened'),
              'build_ready': False, 'gates': {name: {'status': 'pending'} for name in GATES}, 'variants': {}}
    current_gate = GATES[1]

    def passed(gate, **details):
        report['gates'][gate] = {'status': 'passed', **details}

    try:
        if runtime is not None:
            runtime = real_root(runtime)
        for path in ('dependencies/manifest.json', 'packaging/portable-files.json',
                     'components/runtime-features.json', 'packaging/migration-rules.json'):
            safe_path(root, path)
        deps = indexed(read_json(safe_path(root, 'dependencies/manifest.json'))['entries'], 'file')
        mappings = indexed(read_json(safe_path(root, 'packaging/portable-files.json'))['entries'], 'file')
        source_paths = {row['source'] for row in mappings.values()}
        source = indexed([{'file': name} for name in source_paths], 'file')
        for name in set(deps) | set(mappings) | source_paths:
            forbidden(name)
        # Source files are present in the checkout. Large dependency files are
        # deliberately left unopened in a source-only CI or developer audit.
        for name in source_paths:
            if name not in deps or physical:
                safe_path(root, name)
        passed(current_gate, checked_declared_paths=len(set(deps) | set(mappings) | source_paths))

        current_gate = GATES[0]
        declared_models = {group: {prefix + leaf for prefix, leaves in
                                   zip(portable.MODEL_GROUPS[group], folders, strict=True) for leaf in leaves}
                           for group, folders in MODEL_FILES.items()}
        essentials = BASE_FILES | set().union(*declared_models.values())
        require_names(essentials, deps, 'Dependency manifest')
        require_names(['src/launch.py', 'src/quick_ui/Main.qml', 'VWA.exe', 'config.json', 'version.json'], mappings,
                      'Portable source manifest')
        if mappings['config.json']['source'] != 'packaging/config.example.json':
            raise ValueError('Portable config must come from the checked-in example')
        config = read_json(safe_path(root, mappings['config.json']['source']))
        private_keys = {'authorization', 'cookie', 'cookies', 'access_token', 'refresh_token', 'token', 'sessdata'}
        def private_config(values):
            return any(
                key.casefold() in private_keys and bool(value)
                or isinstance(value, dict) and private_config(value)
                for key, value in values.items()
            )
        if private_config(config) or config.get('network', {}).get('proxy_url'):
            raise ValueError('Portable config example contains private or machine-specific settings')
        configured = {config[key] for key in TOOL_PATHS if key != 'vocal2midi'}
        require_names(configured, essentials, 'Runtime config asset contract')
        if config['vocal2midi'].rstrip('/') + '/' != V2:
            raise ValueError('Runtime config must use the Vocal2Midi 2 package')
        passed(current_gate, model_and_runtime_anchors=len(essentials), required_qt_files=len(REQUIRED_QT_FILES),
               qt_files_present_checked=False)

        current_gate = GATES[2]
        for name, row in deps.items():
            if name.startswith(QT_PREFIX) or name in {'release-inventory.json', 'config.json'}:
                raise ValueError(f'Dependency manifest claims a generated or reserved target: {name}')
            pin(row)
        features = read_json(safe_path(root, 'components/runtime-features.json'))['features']
        rules = read_json(safe_path(root, 'packaging/migration-rules.json'))
        for feature, specification in features.items():
            pins = indexed(specification['files'], 'file')
            if sum(pin(row)[0] for row in pins.values()) != specification['bytes']:
                raise ValueError(f'Feature size mismatch: {feature}')
            for name, row in pins.items():
                if name not in deps or pin(row) != pin(deps[name]):
                    raise ValueError(f'Feature and dependency pins differ: {name}')
            if specification.get('runtime_files'):
                rt_pins = indexed(specification['runtime_files'], 'file')
                if sum(pin(row)[0] for row in rt_pins.values()) != specification.get('runtime_bytes'):
                    raise ValueError(f'Feature runtime size mismatch: {feature}')
                for name, row in rt_pins.items():
                    if name not in deps or pin(row) != pin(deps[name]):
                        raise ValueError(f'Feature runtime and dependency pins differ: {name}')
        if (rules != portable.RELEASE_POLICY or
                rules['qwen_weight_files'] != [row['file'] for row in features['chinese']['files']] or
                rules.get('qwen_runtime_files', []) != [row['file'] for row in features['chinese'].get('runtime_files', [])] or
                set(rules['config']['protected_keys']) != set(TOOL_PATHS)):
            raise ValueError('Migration rules disagree with runtime feature or config contract')
        for name, row in mappings.items():
            mapped = row['source']
            if mapped not in source and mapped not in deps and mapped not in GENERATED:
                raise ValueError(f'Portable source not registered: {mapped}')
            if mapped in deps and name != mapped:
                raise ValueError(f'Dependency aliased by portable mapping: {name} -> {mapped}')
            if name in deps and name != mapped:
                raise ValueError(f'Portable mapping shadows pinned dependency: {name}')
            if name == 'release-inventory.json' or name.startswith(QT_PREFIX):
                raise ValueError(f'Portable source overrides generated payload: {name}')
        passed(current_gate, dependency_pins=len(deps), physical_hashes_checked=0)

        current_gate = GATES[4]
        for notice in ROOT_NOTICES:
            require_names([notice], mappings, 'Third-party notices')
            content = safe_path(root, mappings[notice]['source']).read_text(encoding='utf-8')
            require_names(NOTICE_TERMS, {term for term in NOTICE_TERMS if term in content}, notice)
        for group in ('alignment', 'kashi_g2p', 'japanese'):
            for name in declared_models[group]:
                if name.startswith(V2) and WEIGHT.search(name) and not str(deps[name].get('source', '')).startswith('https://'):
                    raise ValueError(f'Missing upstream model provenance: {name}')
        passed(current_gate, notices=list(ROOT_NOTICES), qt_wheel_lock_checked=False)

        current_gate = GATES[3]
        baseline = set().union(*declared_models.values())
        for name in deps.keys() | mappings.keys():
            group = portable.model_group(name)
            if (group is not None and name not in baseline
                    or group is None and name.startswith(V2 + 'models/')
                    or WEIGHT.search(name) and group is None and name not in RUNTIME_MODEL_EXAMPLES):
                raise ValueError(f'Unapproved model asset: {name}')
        expected_groups = {'core': {'kashi_g2p', 'alignment'}, 'jpn': set(MODEL_FILES) - {'chinese'}, 'full': set(MODEL_FILES)}
        if set(rules['portable_variants']) != set(expected_groups):
            raise ValueError('Unexpected portable tier names')
        for variant, groups in expected_groups.items():
            rule = rules['portable_variants'][variant]
            if (set(rule['model_groups']) != groups or len(rule['model_groups']) != len(groups)
                    or rule['include_qwen'] is not ('chinese' in groups)
                    or type(rule['max_uncompressed_mib']) is not int or rule['max_uncompressed_mib'] <= 0):
                raise ValueError(f'Invalid tier policy: {variant}')
        if 'components/catalog.json' in mappings or 'pure_core' in variants or (root / 'packaging/pack-policy.json').exists():
            policy = read_json(safe_path(root, 'packaging/pack-policy.json'))
            inventory = portable.pack_policy_inventory(policy=policy)
            if set(inventory['core']) & baseline or portable.CORE_DICTIONARY not in inventory['core']:
                raise ValueError('Invalid Pure Core partition')
            report['pack_files'] = {name: len(files) for name, files in inventory.items()}
        expected_groups['pure_core'] = set()
        selections = {variant: portable.package_selection(variant) for variant in variants}
        for variant, (sources, dependencies, omitted) in selections.items():
            planned_models = set().union(*(declared_models[g] for g in expected_groups[variant]))
            names = set(sources) | set(dependencies)
            if names & baseline != planned_models or {entry['file'] for entry in omitted} != baseline - planned_models:
                raise ValueError(f'Wrong model selection or omission list: {variant}')
            if variant == 'pure_core' and names != set(inventory['core']):
                raise ValueError('Pure Core selection differs from pack policy')
            require_names(BASE_FILES, names, variant)
            sizes = {name: row['bytes'] for name, row in dependencies.items()}
            source_paths = {}
            generated_missing = []
            for name in sorted(sources):
                if name in dependencies and not physical:
                    continue
                source_name = sources[name]
                path = safe_path(root, source_name)
                if not path.is_file() and runtime is not None:
                    path = safe_path(runtime, name)
                if path.is_file():
                    size = path.stat().st_size
                    if name in dependencies and size != dependencies[name]['bytes']:
                        raise ValueError(f'Mapped dependency byte count mismatch: {name}')
                    if name not in dependencies and size > UNPINNED_FILE_LIMIT:
                        raise ValueError(f'Large portable input lacks a pinned inventory entry: {name}')
                    sizes[name] = size
                    source_paths[name] = path
                elif source_name in GENERATED and not physical:
                    generated_missing.append(name)
                else:
                    raise ValueError(f'Input file missing: {name}')
            for receipt in NATIVE.values():
                if receipt in source_paths:
                    verify_native_sources(root, source_paths[receipt])
            reserve = QT_PLAN_RESERVE + (GENERATED_PLAN_RESERVE if generated_missing else 0)
            budget = portable.variant_budget(variant)
            subtotal = sum(sizes.values())
            report['variants'][variant] = {
                'files_without_qt': len(names), 'planned_bytes_without_reserve': subtotal,
                'reserve_bytes': reserve if not physical else 0, 'budget_bytes': budget,
                'budgeted_bytes': subtotal + (reserve if not physical else 0),
                'omitted_bytes': sum(row['bytes'] for row in omitted),
                'omitted_files': sorted(row['file'] for row in omitted),
                'generated_inputs_pending': generated_missing,
            }
            if subtotal + (reserve if not physical else 0) > budget:
                raise ValueError(f'{variant} uncompressed budget exceeded: {subtotal} bytes + reserves > {budget}')
        passed(current_gate, selected_variants=list(selections))

        current_gate = GATES[5]
        verify_source(root)
        detached_import_smoke(next(iter(selections.values()))[0], root)
        if physical:
            current_gate = GATES[1]
            variant, (sources, dependencies, _) = next(iter(selections.items()))
            version = read_json(safe_path(root, sources['version.json']))['qt_version']
            with (zipfile.ZipFile(base) if base is not None else nullcontext()) as archive:
                if archive is not None:
                    layout, archived = read_archive(archive)
                    qt = {name: row for name, row in archived.items() if name.startswith(QT_PREFIX)}
                    read_receipt = lambda: json.loads(archive.read(layout + '/' + QT_PREFIX + 'WHEELS.json'))
                else:
                    qt_root = safe_path(runtime, QT_PREFIX.rstrip('/'))
                    for folder, dirs, files in os.walk(qt_root):
                        for child in dirs + files:
                            name = QT_PREFIX + (Path(folder) / child).relative_to(qt_root).as_posix()
                            forbidden(name)
                            safe_path(runtime, name)
                    qt = portable._quick_runtime_files(runtime)
                    read_receipt = lambda: read_json(safe_path(runtime, QT_PREFIX + 'WHEELS.json'))
                if any(WEIGHT.search(name) for name in qt):
                    raise ValueError('Unexpected model in Qt runtime')
                if qt.keys() & (sources.keys() | dependencies.keys()):
                    raise ValueError('Qt assets collide with portable inputs')
                current_gate = GATES[0]
                require_names({QT_PREFIX + 'WHEELS.json', *(QT_PREFIX + n for n in REQUIRED_QT_FILES)}, qt, 'Qt runtime')
                report['gates'][current_gate]['qt_files_present_checked'] = True
                current_gate = GATES[4]
                qt_receipt(read_receipt(), qt, version, root)
                report['gates'][current_gate]['qt_wheel_lock_checked'] = True
                current_gate = GATES[3]
                total = report['variants'][variant]['budgeted_bytes'] + sum(
                    pin(row)[0] if archive is not None else row.stat().st_size for row in qt.values())
                report['variants'][variant]['budgeted_bytes'] = total
                if total > portable.variant_budget(variant):
                    raise ValueError(f'{variant} uncompressed budget exceeded: {total} bytes')
                current_gate = GATES[2]
                for dll, receipt in NATIVE.items():
                    if dll not in source_paths or receipt not in source_paths:
                        raise ValueError(f'Missing native DLL or its pinned build receipt: {dll}')
                    expected_sha = read_json(source_paths[receipt])['dll_sha256'].lower()
                    if not SHA256.fullmatch(expected_sha) or portable.digest(source_paths[dll]) != expected_sha:
                        raise ValueError(f'Native DLL SHA-256 mismatch: {dll}')
                if archive is not None:
                    for name, row in (dependencies | qt).items():
                        if name not in archived or pin(archived[name]) != pin(row):
                            raise ValueError(f'Packed runtime pin changed or missing: {name}')
                        if name in source_paths:
                            verify_bytes(source_paths[name], row)
                        verify_archive_member(archive, layout, name, row)
                else:
                    candidate = read_json(safe_path(runtime, 'quick-candidate.json'))
                    qt_pins = indexed([row for row in candidate['files'] if row['target'].startswith(QT_PREFIX)], 'target')
                    if qt_pins.keys() != qt.keys():
                        raise ValueError('Qt runtime and candidate file pins differ')
                    for name, path in qt.items():
                        verify_bytes(path, qt_pins[name])
                    for name, row in dependencies.items():
                        path = safe_path(root, name)
                        verify_bytes(path if path.is_file() else safe_path(runtime, portable.runtime_input_name(runtime, name)), row)
                passed(current_gate, dependency_pins=len(deps), physical_hashes_checked=len(dependencies) + len(qt) + len(NATIVE))
        passed(GATES[5], imported=list(IMPORTS), runtime_copied=False)
        report['build_ready'] = physical
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        report['gates'][current_gate] = {'status': 'failed', 'error': str(exc)}
    report['status'] = 'passed' if all(g['status'] == 'passed' for g in report['gates'].values()) else 'failed'
    return report


def require_safe(variant, *, runtime=None, base=None, base_sha256=None):
    if (runtime is None) == (base is None):
        raise ValueError('A physical runtime directory or a verified base ZIP is required for building')
    if base is not None and (not base_sha256 or portable.digest(base) != base_sha256):
        raise ValueError('Base ZIP checksum mismatch')
    report = audit((variant,), runtime=runtime, base=base)
    if not report['build_ready']:
        detail = next((f'{key}: {value["error"]}' for key, value in report['gates'].items()
                       if value['status'] == 'failed'), 'missing physical proof')
        raise ValueError('Packaging safety check failed: ' + detail)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--variant', choices=(*portable.PORTABLE_VARIANTS, 'pure_core'), action='append')
    parser.add_argument('--pack-policy', action='store_true', help='Include Pure Core in the safety audit')
    parser.add_argument('--runtime-dir', type=Path, help='Verify actual input bytes for one tier')
    parser.add_argument('--report', type=Path, help='Write JSON evidence')
    parser.add_argument('--quiet', action='store_true', help='Print 1-line summary when passed (full JSON on failure)')
    args = parser.parse_args(argv)
    if args.pack_policy:
        args.variant = list(dict.fromkeys([*(args.variant or ()), 'pure_core']))
    if args.runtime_dir and len(args.variant or ()) != 1:
        parser.error('--runtime-dir requires exactly one --variant')
    report = audit(tuple(args.variant or portable.PORTABLE_VARIANTS), runtime=args.runtime_dir)
    output = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output, encoding='utf-8')
    if args.quiet and report['status'] == 'passed':
        print(f"PASS verify_packaging_safety ({len(report['gates'])} gates, variants={','.join(report['variants'])})")
    else:
        print(output, end='')
    return int(report['status'] != 'passed')


if __name__ == '__main__':
    sys.exit(main())
