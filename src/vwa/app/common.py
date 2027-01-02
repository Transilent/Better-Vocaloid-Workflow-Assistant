"""Small, dependency-free facade over vwa_paths, vwa_io, and vwa_net plus job/signature helpers."""
import json
import hashlib
import os
import stat
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from vwa.app.vwa_paths import (
    COMPONENTS_ROOT,
    DATA_ROOT as DATA_ROOT,
    DEFAULT_JOBS_ROOT as DEFAULT_JOBS_ROOT,
    ROOT,
    TOOL_PATHS,
    app_path,
    canonical_kind as canonical_kind,
    component_install_path as component_install_path,
    data_path as data_path,
    dependency_manifest,
    effective_components_root,
    effective_data_root,
    effective_jobs_root,
    environment_value,
    is_device_or_drive_relative,
    is_drive_root,
    is_link_reparse as is_link_reparse,
    is_unc_path,
    is_windows_system_dir,
    legacy_tool_paths,
    native_path,
    resolve_component_path,
    saved_path,
    strip_extended_prefix,
)
from vwa.app.vwa_io import (
    PausedError as PausedError,
    SidecarBusy as SidecarBusy,
    _write_json as _write_json,
    atomic_json as atomic_json,
    bundled_export_module as bundled_export_module,
    cancellation_requested as cancellation_requested,
    cancelled as cancelled,
    checked_tree as checked_tree,
    exclusive_sidecar as exclusive_sidecar,
    file_hash,
    fingerprint,
    hard_cancellation_requested as hard_cancellation_requested,
    locked as locked,
    pause_requested as pause_requested,
    preserve_changed_file as preserve_changed_file,
)
from vwa.app import vwa_net

BV_PATTERN = re.compile(r"(?<![A-Za-z0-9])BV1[A-Za-z0-9]{9}(?![A-Za-z0-9])")


def network_proxy_mode():
    return vwa_net.network_proxy_mode()


def direct_urlopen(request, timeout=30, *, allow_system_proxy=True, public_download=False, on_redirect=None):
    """Open a request using the configured proxy and redirect policy."""
    return vwa_net.direct_urlopen(
        request, timeout=timeout, allow_system_proxy=allow_system_proxy, public_download=public_download,
        on_redirect=on_redirect,
    )


def workspace_state():
    from vwa.state.ui_state import load_ui_state
    return load_ui_state(effective_data_root(ROOT))


_FORBIDDEN_JOB_ROOT_DIRS = frozenset({
    'src', 'dependencies', 'cache', 'packaging', 'vendor', 'components', 'models', '.git', 'scripts', 'tests',
    'work', 'outputs', 'user-presets', 'publish-packages', 'tools', 'docs', 'logs', 'dist', 'build', 'runtime',
})
_SKIPPED_JOB_DIRS = frozenset({
    '$recycle.bin', 'system volume information', 'tuning-sessions', '.git', 'node_modules', '__pycache__',
})
_JOB_MARKERS = ('request.json', 'project.vwa.json')


def _legacy_install_roots() -> list[Path]:
    roots = []
    manifest_legacy = dependency_manifest().get('legacy_application_root')
    for value in (manifest_legacy, environment_value('VWA_LEGACY_INSTALL')):
        if isinstance(value, str) and value.strip() and not is_device_or_drive_relative(value):
            roots.append(Path(os.path.abspath(Path(value).expanduser())))
    return roots


def _job_path(value, *, default=False):
    text = str(value if value is not None else '').strip().strip('"').strip()
    if not text:
        if default:
            return effective_jobs_root(ROOT)
        raise ValueError('请选择用于存放任务的文件夹。')
    if is_device_or_drive_relative(text):
        raise ValueError('请选择使用完整路径的本地任务文件夹。')
    text = strip_extended_prefix(text)
    if text == '@jobs' or text.startswith(('@/', '@jobs/')):
        return app_path(text, resolve_links=False)
    try:
        path = Path(text).expanduser()
    except RuntimeError as error:
        raise ValueError('无法展开任务目录中的用户路径。') from error
    return Path(os.path.abspath(ROOT / path))


def _job_key(value):
    try:
        return str(_job_path(value, default=True)).casefold()
    except (OSError, ValueError):
        return str(value).strip().strip('"').replace('/', os.sep).casefold()


def _saved_job_path(path):
    return saved_path(path, resolve_links=False)


def _is_task_folder(directory):
    return any(os.path.isfile(native_path(directory / name)) for name in _JOB_MARKERS)


def _is_malformed_unc(raw: str) -> bool:
    if not is_unc_path(raw):
        return False
    cleaned = strip_extended_prefix(raw).replace('/', '\\').lstrip('\\')
    parts = [part for part in cleaned.split('\\') if part]
    return len(parts) < 2


def validate_job_root(value, *, allow_single_job=False) -> Path:
    """Validate that a folder is safe to use as a custom task storage root."""
    if value is None:
        value = output_directory()
    raw = str(value if value is not None else '').strip().strip('"').strip()
    if is_device_or_drive_relative(raw) or _is_malformed_unc(raw):
        raise ValueError('请选择使用完整路径的有效任务文件夹。')
    if is_drive_root(raw) or is_windows_system_dir(raw):
        raise ValueError('任务目录不能是磁盘根目录或系统目录。')
    directory = _job_path(value)
    if is_drive_root(directory) or is_windows_system_dir(directory):
        raise ValueError('任务目录不能是磁盘根目录或系统目录。')
    try:
        resolved = Path(os.path.realpath(os.fspath(directory)))
    except OSError:
        resolved = directory
    if is_drive_root(resolved) or is_windows_system_dir(resolved):
        raise ValueError('任务目录不能指向磁盘根目录或系统目录。')
    candidates = (directory, resolved)
    for protected_root in dict.fromkeys((ROOT, effective_data_root(ROOT), effective_components_root(ROOT))):
        try:
            protected_resolved = Path(os.path.realpath(os.fspath(protected_root)))
        except OSError:
            protected_resolved = protected_root
        for base in dict.fromkeys((protected_root, protected_resolved)):
            for cand in candidates:
                if cand == base:
                    raise ValueError('不能将程序根目录直接设为任务目录，请选择独立文件夹。')
                if cand.is_relative_to(base):
                    rel = cand.relative_to(base)
                    if rel.parts[0].casefold() in _FORBIDDEN_JOB_ROOT_DIRS or rel.parts[0].casefold() == 'components-data':
                        raise ValueError('不能将程序内部目录设为任务保存位置，请选择独立文件夹。')
    for legacy_root in _legacy_install_roots():
        try:
            legacy_resolved = Path(os.path.realpath(os.fspath(legacy_root)))
        except OSError:
            legacy_resolved = legacy_root
        for base in dict.fromkeys((legacy_root, legacy_resolved)):
            if base != ROOT and any(cand.is_relative_to(base) for cand in candidates):
                raise ValueError('不能将旧版只读安装目录设为任务保存位置，请选择独立文件夹。')
    try:
        info = os.stat(native_path(directory))
    except FileNotFoundError:
        return directory
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('保存位置是文件，请选择用于存放任务的文件夹。')
    if not allow_single_job and _is_task_folder(directory):
        raise ValueError('所选文件夹是单个任务，请选择其上级文件夹作为保存位置。')
    return directory


def validate_job_folder(value) -> Path:
    """Validate a single existing task folder for registration."""
    folder = validate_job_root(value, allow_single_job=True)
    if not folder.is_dir():
        raise ValueError('所选任务目录不存在。')
    if not _is_task_folder(folder):
        raise ValueError('所选目录不是有效的任务目录（缺少 request.json 或 project.vwa.json）。')
    return folder


def _saved_root_list(config, state) -> list[str]:
    rows = []
    for source in (config.get('registered_job_roots'), state.get('job_roots')):
        if isinstance(source, list):
            rows.extend(value.strip() for value in source if isinstance(value, str) and value.strip())
    return list(dict.fromkeys(rows))


def _root_candidates(config, state):
    return ['', config.get('output_directory') or '', *_saved_root_list(config, state)]


def output_directory(value=None):
    """Resolve the chosen output parent; an empty field uses the bundled jobs folder."""
    if value is None:
        value = load_config(False).get('output_directory') or ''
    return _job_path(value, default=True)


def _save_output_directory(directory, *, use_default=False):
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    cfg, state = load_config(False), workspace_state()
    roots = _saved_root_list(cfg, state)
    old = cfg.get('output_directory') or ''
    new_saved = _saved_job_path(directory)
    if old:
        try:
            roots.append(_saved_job_path(validate_job_root(old)))
        except ValueError:
            old_key = _job_key(old)
            roots = [raw for raw in roots if _job_key(raw) != old_key]
        except OSError:
            pass
    roots = list(dict.fromkeys([*roots, new_saved]))
    data_root = effective_data_root(ROOT)
    save_config_changes({'output_directory': '' if use_default else new_saved, 'registered_job_roots': roots}, data_root)
    save_ui_state({'job_roots': roots}, data_root)
    return directory


def save_output_directory(value):
    return _save_output_directory(validate_job_root(value))


def reset_output_directory():
    """Restore the bundled jobs folder and retain safe previous roots."""
    return _save_output_directory(effective_jobs_root(ROOT), use_default=True)


def _scan_job_root(directory, check=None, max_entries=2000):
    try:
        with os.scandir(native_path(directory)) as entries:
            for index, entry in enumerate(entries):
                if index >= max_entries or (check is not None and check()):
                    break
                if entry.name.casefold() in _SKIPPED_JOB_DIRS:
                    continue
                try:
                    info = entry.stat(follow_symlinks=True)
                    if stat.S_ISDIR(info.st_mode):
                        folder = directory / entry.name
                        if _is_task_folder(folder):
                            yield folder
                except OSError:
                    continue
    except OSError:
        return


def register_job_folder(value):
    """Durably register either a single task folder or a parent folder containing tasks."""
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    folder = validate_job_root(value, allow_single_job=True)
    if not folder.is_dir():
        raise ValueError('请选择已存在的文件夹。')
    cfg = load_config(False)
    data_root = effective_data_root(ROOT)
    if _is_task_folder(folder):
        jobs = list(dict.fromkeys([*(cfg.get('registered_jobs') or []), _saved_job_path(folder)]))
        save_config_changes({'registered_jobs': jobs}, data_root)
        return {'kind': 'job', 'path': str(folder), 'found': 1}
    roots = list(dict.fromkeys([*_saved_root_list(cfg, workspace_state()), _saved_job_path(folder)]))
    save_config_changes({'registered_job_roots': roots}, data_root)
    save_ui_state({'job_roots': roots}, data_root)
    return {'kind': 'root', 'path': str(folder), 'found': sum(1 for _ in _scan_job_root(folder))}


def unregister_job_root(value) -> bool:
    """Remove root registration without traversing the root or deleting files."""
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    target = _job_key(value)
    cfg, state = load_config(False), workspace_state()
    active = cfg.get('output_directory') or ''
    if target == _job_key(''):
        raise ValueError('默认目录和当前生效的输出目录不可移除。')
    reset_active = target == _job_key(active)
    if reset_active:
        try:
            validate_job_root(active)
        except (OSError, ValueError):
            pass
        else:
            raise ValueError('默认目录和当前生效的输出目录不可移除。')
    roots = _saved_root_list(cfg, state)
    kept = [raw for raw in roots if _job_key(raw) != target]
    if reset_active or len(kept) != len(roots):
        changes = {'registered_job_roots': kept}
        if reset_active:
            changes['output_directory'] = ''
        data_root = effective_data_root(ROOT)
        save_config_changes(changes, data_root)
        save_ui_state({'job_roots': kept}, data_root)
        return True
    return False


def registered_job_roots() -> list[dict]:
    """Describe configured roots, including legacy entries excluded from scans."""
    cfg, state = load_config(False), workspace_state()
    default_key, active_key = _job_key(''), _job_key(cfg.get('output_directory') or '')
    rows, seen = [], set()
    for raw in _root_candidates(cfg, state):
        key = _job_key(raw)
        if key in seen:
            continue
        seen.add(key)
        is_default, is_active = key == default_key, key == active_key
        resolved, warning, exists = None, '', False
        try:
            resolved = _job_path(raw, default=True)
            validate_job_root(resolved)
            exists = resolved.is_dir()
        except ValueError as error:
            warning = str(error)
        except OSError:
            pass
        rows.append({
            'raw': raw or '@/jobs',
            'path': str(resolved) if resolved is not None else raw,
            'exists': exists,
            'isDefault': is_default,
            'isActive': is_active,
            'unsafe': bool(warning),
            'warningText': warning,
            'removable': not is_default and (not is_active or bool(warning)),
        })
    return rows


def remember_job(job):
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    job = _job_path(job)
    cfg, state = load_config(False), workspace_state()
    saved = _saved_job_path(job)
    try:
        parent_saved = _saved_job_path(validate_job_root(job.parent))
    except (OSError, ValueError):
        roots = _saved_root_list(cfg, state)
        jobs = list(dict.fromkeys([*(cfg.get('registered_jobs') or []), saved]))
        changes = {'registered_jobs': jobs}
    else:
        roots = list(dict.fromkeys([*_saved_root_list(cfg, state), parent_saved]))
        changes = {'registered_job_roots': roots}
    data_root = effective_data_root(ROOT)
    if any(cfg.get(key) != value for key, value in changes.items()):
        try:
            save_config_changes(changes, data_root)
        except (OSError, ValueError):
            pass
    save_ui_state({'job_roots': roots, 'last_song_id': job.name, 'last_song_path': saved}, data_root)


def _individual_jobs(config, state):
    last = state.get('last_song_path')
    if last is None:
        try:
            last = (effective_data_root(ROOT) / 'last_job.txt').read_text(encoding='utf-8').strip()
        except OSError:
            last = ''
    return [*config.get('registered_jobs', []), last] if last else config.get('registered_jobs', [])


def is_registered_job(path):
    """Check a task or its immediate parent's registration without scanning siblings."""
    cfg, state = load_config(False), workspace_state()
    try:
        folder = validate_job_folder(path)
    except (OSError, ValueError):
        return False
    if _job_key(folder) in {_job_key(raw) for raw in _individual_jobs(cfg, state)}:
        return True
    parent = folder.parent
    if _job_key(parent) not in {_job_key(raw) for raw in _root_candidates(cfg, state)}:
        return False
    try:
        validate_job_root(parent)
    except (OSError, ValueError):
        return False
    return folder.name.casefold() not in _SKIPPED_JOB_DIRS


def job_directories(check=None, max_entries_per_root=2000):
    """Read bounded, immediate task folders from safe and registered locations."""
    cfg, state = load_config(False), workspace_state()
    jobs, roots = set(), set()
    for raw in _root_candidates(cfg, state):
        if check is not None and check():
            return []
        try:
            directory = validate_job_root(_job_path(raw, default=True))
        except (OSError, ValueError):
            continue
        if directory not in roots:
            roots.add(directory)
            jobs.update(_scan_job_root(directory, check, max_entries_per_root))
    for raw in _individual_jobs(cfg, state):
        if check is not None and check():
            return []
        try:
            jobs.add(validate_job_folder(raw))
        except (OSError, ValueError):
            continue
    return sorted(jobs, key=lambda p: p.name, reverse=True)


def load_config(resolve_paths=True):
    from vwa.app.vwa_config import load_validated_config

    config, _ = load_validated_config(effective_data_root(ROOT))
    return resolve_tools(config, config=config) if resolve_paths else config


def resolve_tools(tools, *, config=None):
    """Resolve portable paths and redirect only known historical installations.

    Requests keep their original values, so migration does not change completed
    MIDI signatures. An explicitly selected custom or missing tool stays selected.
    """
    current = config
    legacy = legacy_tool_paths()
    result = dict(tools)
    for key in TOOL_PATHS:
        value = result.get(key)
        if not value:
            continue
        if key in legacy and str(value).replace("\\", "/").casefold() == str(legacy[key]).replace("\\", "/").casefold():
            if current is None:
                current = load_config(False)
            value = current.get(key, value)
        path = Path(value)
        if str(value).startswith(('@app/', '@data/', '@components/', '@/')):
            result[key] = str(app_path(value))
        elif path.is_absolute():
            result[key] = str(path)
        elif key == 'vocal2midi':
            # Keep the Python backend code root anchored to APP_ROOT so split-root
            # model repairs under COMPONENTS_ROOT/dependencies/vocal2midi2/models
            # never shadow application/ and inference/.
            result[key] = str((ROOT / path).resolve())
        else:
            result[key] = str(resolve_component_path(path))
    return result


def extract_bv(text):
    ids = list(dict.fromkeys(BV_PATTERN.findall(text)))
    if len(ids) != 1:
        raise ValueError("请输入一个完整 BV 号或一个 B站视频链接（BV 号区分大小写）。")
    return ids[0]


def clean_lyrics(text, *, preserve_lines=False, language='zh'):
    # Content selection must happen before this function: removing punctuation
    # alone cannot distinguish actual lyrics from author names or STAFF.
    if preserve_lines:
        return '\n'.join(line for raw in text.splitlines() if (line := clean_lyrics(raw, language=language)))
    if language == 'en':
        from vwa.preparation.preparation_languages import english_words
        return ' '.join(english_words(text))
    return "".join(c for c in unicodedata.normalize("NFC", text)
                   if unicodedata.category(c)[0] in {"L", "N", "M"})


def legacy_midi_signature(job, request, voice):
    """Bind a completed voice to its audio and extraction parameters."""
    settings = Path(resolve_tools(request["tools"])["vocal2midi"]) / "settings/vocal2midi.ini"
    data = {"adapter_version": 4, "audio": file_hash(Path(job) / "audio" / (voice + ".wav")),
            "voice": voice, "language": request["language"],
            "lyrics": request.get("backing_lyrics", "") if voice == "backing" else request.get("lyrics", ""),
            "recognize_lyrics": request.get("recognize_lyrics", True),
            "midi_steps": request.get("midi_steps"), "tools": request["tools"],
            "settings": file_hash(settings) if settings.is_file() else None}
    if request.get('midi_backend') == 'v2' or request.get('project_formats'):
        data.update(adapter_version=5, project_formats=request.get('project_formats',[]),
                    export_pitch=request.get('export_pitch',False),alignment_engine=request.get('alignment_engine','hfa'))
    if request['language'] == 'zh' and 'zh_lyric_mode' in request:
        data['zh_lyric_mode'] = request['zh_lyric_mode']
    if request['language'] == 'yue' and 'yue_lyric_mode' in request:
        data['yue_lyric_mode'] = request['yue_lyric_mode']
    if request['language'] == 'ja' and 'ja_lyric_mode' in request:
        data['ja_lyric_mode'] = request['ja_lyric_mode']
    if request.get('bpm') is not None:
        from vwa.formats.music_timing import effective_bpm
        data['bpm'] = effective_bpm(request)
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def pinned_files():
    return {item['file']: item for item in dependency_manifest().get('entries', [])}


@lru_cache(maxsize=128)
def _custom_hash(path, size, modified):
    return file_hash(path)


def model_identity(value):
    """Use the verified distribution catalog for immutable bundled weights.

    Custom models are hashed once per size/mtime within the worker. The separate
    dependency check remains responsible for verifying the installed catalog.
    """
    path = Path(value).resolve()
    catalog = pinned_files()
    matched_base = next((base for base in (COMPONENTS_ROOT, ROOT) if path.is_relative_to(base)), None)
    if matched_base is not None:
        name = path.relative_to(matched_base).as_posix()
        entries = [item for key, item in catalog.items()
                   if key == name or key.startswith(name + '/')]
        if entries:
            identities = []
            for item in sorted(entries, key=lambda entry: entry['file']):
                try:
                    size = resolve_component_path(item['file']).stat().st_size
                except FileNotFoundError:
                    # Uninstalled assets must not be equivalent to the pinned weights.
                    size = None
                identities.append((item['file'].removeprefix(name), item['sha256'], size))
            return identities
    files = sorted(path.rglob('*')) if path.is_dir() else [path]
    return [(p.relative_to(path).as_posix() if path.is_dir() else p.name,
             _custom_hash(str(p), p.stat().st_size, p.stat().st_mtime_ns))
            for p in files if p.is_file()]


def inference_model_path(backend, value):
    path = Path(value)
    if path.is_absolute():
        return path
    if path.parts and path.parts[0] == 'experiments':
        repaired = resolve_component_path(Path('dependencies/vocal2midi') / path)
        if repaired.exists():
            return repaired
    candidate = backend / path
    if candidate.exists() or not (backend / 'backend-version.json').is_file():
        return candidate
    # Unified model directory lookup (Wave 4 layout) with seamless legacy fallback
    leaf = path.name if path.suffix else path.parts[-1]
    for role in ('analysis', 'lyrics', 'separation', 'dereverb'):
        unified = resolve_component_path(Path('dependencies/models') / role / leaf)
        if unified.exists():
            return unified
    adjacent = backend.parent / 'vocal2midi' / path
    return adjacent if adjacent.exists() else resolve_component_path(Path('dependencies/vocal2midi') / path)


MIDI_SIGNATURE_SCHEMA_VERSION = 11  # Bump when inference_inputs cache-key schema or worker/adapter contracts change.
MIDI_WORKER_VERSION = 1  # Bump when midi_bridge / v2m_runtime / music_timing worker behavior changes.
MIDI_PITCH_ADAPTER_VERSION = 5  # Keep aligned with pitch_accuracy.ALGORITHM_VERSION / vocal_analyzer.FORMAT_VERSION.
MIDI_TRANSCRIPTION_ADAPTER_VERSION = 15  # Keep aligned with transcription_quality.ALGORITHM_VERSION.
MIDI_PARTITION_ADAPTER_VERSION = 3  # Keep aligned with vocal_partition.ALGORITHM_VERSION.


def _backend_version_token(backend):
    version_path = backend / 'backend-version.json'
    if not version_path.is_file():
        return None
    try:
        return json.loads(version_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return file_hash(version_path)


def inference_inputs(job, request, voice):
    import configparser
    tools = resolve_tools(request['tools'])
    backend = Path(tools['vocal2midi'])
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(backend / 'settings/vocal2midi.ini', encoding='utf-8-sig')
    settings = dict(parser['General']) if parser.has_section('General') else {}
    # These are the values actually consumed by midi_bridge. GUI, export-list,
    # download and publishing preferences do not affect recognition.
    defaults = {'t0': 0., 'slice_min_sec': 5., 'slice_max_sec': 10.,
                'round_pitch': True, 'seg_thresh': .2, 'seg_rad': .02,
                'est_thresh': .2, 'batch_size': 1, 'asr_batch': 2}
    effective = {}
    for key, default in defaults.items():
        raw = settings.get(key, str(default))
        effective[key] = raw.lower() in ('true', '1') if isinstance(default, bool) else type(default)(raw)
    effective['nsteps'] = request.get('midi_steps', int(settings.get('nsteps', 8)))
    from vwa.formats.music_timing import effective_bpm
    effective['tempo'] = effective_bpm(request)
    recognize = request.get('recognize_lyrics', True)
    pitch = bool(request.get('export_pitch') and request.get('project_formats'))
    analyze_pitch = pitch or (backend / 'backend-version.json').is_file()
    from vwa.preparation.preparation_languages import (
        DEFAULT_ALIGNMENT_ENGINE, KASHI_G2P_MODEL, PROFILES, TIFA_MODEL, lyric_output_mode,
    )
    language = request['language']
    models = {'game_model': 'experiments/GAME-1.0.3-medium-onnx'}
    alignment_models = {}
    if recognize:
        profile = PROFILES[language]
        tifa_cand = resolve_component_path('dependencies/vocal2midi2/' + TIFA_MODEL)
        alignment_models['tifa_model'] = tifa_cand if tifa_cand.exists() else (backend / TIFA_MODEL)
        if language == 'ja':
            kashi_cand = resolve_component_path('dependencies/vocal2midi2/' + KASHI_G2P_MODEL)
            alignment_models['kashi_g2p_model'] = kashi_cand if kashi_cand.exists() else (backend / KASHI_G2P_MODEL)
        models[profile.asr_settings_key] = profile.asr_model
    if analyze_pitch:
        models['rmvpe_model'] = 'experiments/RMVPE/rmvpe.onnx'
    identities = {}
    for key, default in models.items():
        identities[key] = model_identity(inference_model_path(backend, settings.get(key, default)))
    identities.update({key: model_identity(path) for key, path in alignment_models.items()})
    code = _backend_version_token(backend)
    from vwa.app.vwa_io import cached_file_hash, file_hash as _raw_file_hash

    def _media_hash(path):
        return cached_file_hash(path) if file_hash is _raw_file_hash else file_hash(path)

    cross_voice = {}
    if voice == 'backing' and analyze_pitch and (backend / 'backend-version.json').is_file():
        peer = Path(job) / 'midi/lead/lead.pitch.npz'
        partition = Path(job) / 'separation-report.json'
        cross_voice = {'lead_signature': fingerprint(inference_inputs(job, request, 'lead')),
                       'lead_pitch': _media_hash(peer) if peer.is_file() else None,
                       'partition_report': _media_hash(partition) if partition.is_file() else None,
                       'adapter': MIDI_PARTITION_ADAPTER_VERSION}
    audio_path = Path(job) / 'audio' / (voice + '.wav')
    audio_hash = _media_hash(audio_path)
    analysis_audio_hash = None
    try:
        sep_report = json.loads((Path(job) / 'separation-report.json').read_text(encoding='utf-8'))
        derev = sep_report.get('analysis_dereverb') if isinstance(sep_report, dict) else None
        if (isinstance(derev, dict) and derev.get('status') == 'applied'
                and derev.get('voice') == voice and derev.get('source_sha256') == audio_hash):
            dry_file = Path(job) / str(derev.get('output') or '')
            if dry_file.is_file():
                dry_hash = _media_hash(dry_file)
                if dry_hash == derev.get('output_sha256'):
                    analysis_audio_hash = dry_hash
    except (OSError, ValueError, TypeError):
        pass
    backing_fill = None
    if (voice == 'backing' and recognize and bool(request.get('backing_fill_from_lead', False))
            and not str(request.get('backing_lyrics', '') or '').strip()
            and str(request.get('lyrics', '') or '').strip()):
        from vwa.tuning.backing_lyric_alignment import ALGORITHM_VERSION as BACKING_LYRIC_ALIGN_VERSION
        lead_midi_file = Path(job) / 'midi/lead/lead.mid'
        lead_quality_file = Path(job) / 'midi/lead/lead.quality.json'
        backing_fill = {
            'enabled': True,
            'algorithm_version': BACKING_LYRIC_ALIGN_VERSION,
            'lead_lyrics': request.get('lyrics', ''),
            'lead_midi': file_hash(lead_midi_file) if lead_midi_file.is_file() else None,
            'lead_quality': file_hash(lead_quality_file) if lead_quality_file.is_file() else None,
        }
    from vwa.formats.music_timing import resolve_midi_quantization
    q_step, q_mode, q_grid, q_simplicity = resolve_midi_quantization(request)
    if q_step > 0:
        if q_mode == 'smart':
            midi_quant = {'mode': 'smart', 'simplicity': q_simplicity}
        else:
            midi_quant = {'grid': q_grid, 'step': q_step, 'mode': q_mode}
    else:
        midi_quant = None
    return {'schema': MIDI_SIGNATURE_SCHEMA_VERSION, 'audio': audio_hash,
            **({'analysis_audio': analysis_audio_hash} if analysis_audio_hash else {}),
            **({'cross_voice': cross_voice} if cross_voice else {}),
            **({'backing_fill_from_lead': backing_fill} if backing_fill else {}),
            **({'midi_quantization': midi_quant} if midi_quant else {}),
            'worker_code': {'schema': MIDI_SIGNATURE_SCHEMA_VERSION, 'worker_version': MIDI_WORKER_VERSION},
            **({'pitch_adapter': MIDI_PITCH_ADAPTER_VERSION} if analyze_pitch and (backend / 'backend-version.json').is_file() else {}),
            **({'transcription_adapter': MIDI_TRANSCRIPTION_ADAPTER_VERSION}
               if (backend / 'backend-version.json').is_file() else {}),
            'voice': voice, 'language': language, 'recognize_lyrics': recognize,
            'lyrics': request.get('backing_lyrics', '') if voice == 'backing' else request.get('lyrics', ''),
            'lyric_mode': lyric_output_mode(request, settings.get),
            'native_project': bool(request.get('project_formats')), 'pitch': pitch,
            'alignment': DEFAULT_ALIGNMENT_ENGINE, 'models': identities, 'code': code,
            'parameters': effective}


def midi_signature(job, request, voice):
    return fingerprint(inference_inputs(job, request, voice))


def completed_voice(job, request, voice):
    folder = Path(job) / "midi" if voice == "vocals" else Path(job) / "midi" / voice
    try:
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        if request.get('project_formats'):
            # Only USTX is an input to VWA's final editor exports. Old
            # per-voice VSQX previews are not needed to resume extraction.
            artifact = folder / (voice + '.ustx')
            if not artifact.is_file() or artifact.stat().st_size == 0:
                return False
            if report.get('native_sha256', {}).get('ustx') not in (None, file_hash(artifact)):
                return False
        if report.get('pitch_source')=='absolute_rmvpe':
            artifact=folder/(voice+'.pitch.npz')
            if not artifact.is_file() or report.get('output_sha256',{}).get('pitch.npz') != file_hash(artifact):
                return False
        matches = report.get('input_signature') == midi_signature(job, request, voice)
        if not matches and 'cache_schema' not in report:
            matches = report.get('input_signature') == legacy_midi_signature(job, request, voice)
        return matches and report.get("midi_sha256") == file_hash(folder / (voice + ".mid"))
    except (OSError, ValueError, KeyError):
        return False
