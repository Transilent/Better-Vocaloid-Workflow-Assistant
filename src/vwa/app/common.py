"""Small, dependency-free facade over vwa_paths, vwa_io, and vwa_net plus job/signature helpers."""
import json
import hashlib
import os
import re
import unicodedata
import urllib.request
from functools import lru_cache
from pathlib import Path

from vwa.app.vwa_paths import (
    ROOT,
    TOOL_PATHS,
    app_path,
    canonical_kind,
    dependency_manifest,
    environment_value,
    legacy_tool_paths,
    native_path,
    saved_path,
    strip_extended_prefix,
)
from vwa.app.vwa_io import (
    PausedError,
    SidecarBusy,
    _write_json,
    atomic_json,
    bundled_export_module,
    cancellation_requested,
    cancelled,
    checked_tree,
    exclusive_sidecar,
    file_hash,
    fingerprint,
    hard_cancellation_requested,
    locked,
    pause_requested,
    preserve_changed_file,
)
from vwa.app import vwa_net

BV_PATTERN = re.compile(r"(?<![A-Za-z0-9])BV1[A-Za-z0-9]{9}(?![A-Za-z0-9])")


def network_proxy_mode():
    """Return 'system' only when explicitly enabled in config.json; default stays 'direct'."""
    try:
        mode = load_config(False).get('network_proxy_mode', 'direct')
        return 'system' if mode == 'system' else 'direct'
    except (OSError, ValueError, TypeError):
        return 'direct'


def direct_urlopen(request, timeout=30, *, allow_system_proxy=False, public_download=False):
    """Open public metadata/downloads; honor system proxy only when explicitly opted in."""
    return vwa_net.direct_urlopen(
        request, timeout=timeout, allow_system_proxy=allow_system_proxy, public_download=public_download,
    )


def workspace_state():
    from vwa.state.ui_state import load_ui_state
    return load_ui_state(ROOT)


_FORBIDDEN_JOB_ROOT_DIRS = frozenset({
    'src', 'dependencies', 'cache', 'packaging', 'vendor', 'components', 'models', '.git', 'scripts', 'tests',
})


_LINK_REPARSE_TAGS = frozenset((0xA000000C, 0xA0000003))


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(os.path, 'isjunction') and os.path.isjunction(native_path(path)):
            return True
        info = os.lstat(native_path(path))
        tag = getattr(info, 'st_reparse_tag', None)
        if tag is not None:
            return tag in _LINK_REPARSE_TAGS
        return bool(getattr(info, 'st_file_attributes', 0) & 1024)
    except OSError:
        return False


def _has_reparse_ancestor(path: Path) -> bool:
    current = Path(os.path.abspath(os.fspath(path)))
    for candidate in (current, *current.parents):
        if _is_reparse_or_symlink(candidate):
            return True
    return False


def _legacy_install_roots() -> list[Path]:
    roots: list[Path] = []
    manifest_legacy = dependency_manifest().get('legacy_application_root')
    for candidate in (manifest_legacy, environment_value('VWA_LEGACY_INSTALL')):
        if isinstance(candidate, str) and candidate.strip():
            try:
                roots.append(Path(candidate).expanduser().resolve())
            except OSError:
                continue
    return roots


def validate_job_root(value) -> Path:
    """Validate that a folder is safe to use as a custom task storage root."""
    directory = output_directory(value)
    if directory.exists() and not directory.is_dir():
        raise ValueError('保存位置是文件，请选择用于存放任务的文件夹。')
    if _has_reparse_ancestor(directory):
        raise ValueError('任务目录不能使用符号链接或目录联接，请选择普通本地文件夹。')
    root_resolved = ROOT.resolve()
    if directory == root_resolved:
        raise ValueError('不能将程序根目录直接设为任务目录，请选择独立文件夹。')
    if directory.is_relative_to(root_resolved):
        rel = directory.relative_to(root_resolved)
        if rel.parts and rel.parts[0].casefold() in _FORBIDDEN_JOB_ROOT_DIRS:
            raise ValueError('不能将程序内部目录设为任务保存位置，请选择独立文件夹。')
    for legacy_root in _legacy_install_roots():
        if legacy_root != root_resolved and (directory == legacy_root or directory.is_relative_to(legacy_root)):
            raise ValueError('不能将旧版只读安装目录设为任务保存位置，请选择独立文件夹。')
    return directory


def validate_job_folder(value) -> Path:
    """Validate a single existing task folder for registration."""
    folder = validate_job_root(value)
    if not folder.is_dir():
        raise ValueError('所选任务目录不存在。')
    if not any((folder / name).is_file() for name in ('request.json', 'project.vwa.json')):
        raise ValueError('所选目录不是有效的任务目录（缺少 request.json 或 project.vwa.json）。')
    return folder


def _saved_root_list(config=None, state=None) -> list[str]:
    cfg = config if isinstance(config, dict) else load_config(False)
    ui = state if isinstance(state, dict) else workspace_state()
    raw_cfg = cfg.get('registered_job_roots', [])
    raw_ui = ui.get('job_roots', [])
    items = []
    for source in (raw_cfg, raw_ui):
        if isinstance(source, list):
            for value in source:
                if isinstance(value, str) and value.strip():
                    items.append(value.strip())
    return list(dict.fromkeys(items))


def output_directory(value=None):
    """Resolve the chosen output parent; an empty field uses the bundled jobs folder."""
    if value is None:
        value = load_config(False).get('output_directory', '')
        if not isinstance(value, str):
            value = ''
    text = str(value).strip().strip('"')
    if not text:
        return (ROOT / 'jobs').resolve()
    if text.startswith('@/'):
        return app_path(text)
    path = Path(text).expanduser()
    return (path if path.is_absolute() else ROOT / path).resolve()


def save_output_directory(value):
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    directory = validate_job_root(value)
    old = saved_path(output_directory())
    new_saved = saved_path(directory)
    roots = list(dict.fromkeys([*_saved_root_list(), old, new_saved]))
    save_config_changes({'output_directory': new_saved, 'registered_job_roots': roots}, ROOT)
    save_ui_state({'job_roots': roots}, ROOT)
    return directory


def reset_output_directory():
    """Restore the default bundled jobs folder while keeping prior custom roots registered."""
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    old = saved_path(output_directory())
    default_dir = (ROOT / 'jobs').resolve()
    roots = list(dict.fromkeys([*_saved_root_list(), old, saved_path(default_dir)]))
    save_config_changes({'output_directory': '', 'registered_job_roots': roots}, ROOT)
    save_ui_state({'job_roots': roots}, ROOT)
    return default_dir


def register_job_folder(value):
    """Durably register either a single task folder or a parent folder containing tasks."""
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    folder = validate_job_root(value)
    if not folder.is_dir():
        raise ValueError('请选择已存在的文件夹。')
    cfg = load_config(False)
    is_single_job = any((folder / name).is_file() for name in ('request.json', 'project.vwa.json'))
    if is_single_job:
        saved_job = saved_path(folder)
        jobs = list(dict.fromkeys([*(cfg.get('registered_jobs') or []), saved_job]))
        roots = list(dict.fromkeys([*_saved_root_list(cfg), saved_path(folder.parent)]))
        save_config_changes({'registered_jobs': jobs, 'registered_job_roots': roots}, ROOT)
        save_ui_state({'job_roots': roots}, ROOT)
        return {'kind': 'job', 'path': str(folder), 'found': 1}
    saved_root = saved_path(folder)
    roots = list(dict.fromkeys([*_saved_root_list(cfg), saved_root]))
    save_config_changes({'registered_job_roots': roots}, ROOT)
    save_ui_state({'job_roots': roots}, ROOT)
    found = 0
    try:
        with os.scandir(native_path(folder)) as entries:
            for entry in entries:
                if (entry.is_dir(follow_symlinks=False) and not entry.is_symlink()
                        and not getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0) & 1024
                        and any((Path(entry.path) / name).is_file() for name in ('request.json', 'project.vwa.json'))):
                    found += 1
    except OSError:
        found = 0
    return {'kind': 'root', 'path': str(folder), 'found': found}


def unregister_job_root(value) -> bool:
    """Remove a custom registered root from config/ui-state without deleting files on disk."""
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    target = output_directory(value)
    default_dir = (ROOT / 'jobs').resolve()
    active_dir = output_directory().resolve()
    if target in (default_dir, active_dir):
        raise ValueError('默认目录和当前生效的输出目录不可移除。')
    target_key = str(target).casefold()
    cfg = load_config(False)
    old_roots = _saved_root_list(cfg)
    kept_roots = []
    removed = False
    for raw in old_roots:
        try:
            resolved = output_directory(raw)
            if str(resolved).casefold() == target_key:
                removed = True
                continue
        except (OSError, ValueError):
            if raw.strip().casefold() == str(value).strip().casefold():
                removed = True
                continue
        kept_roots.append(raw)
    old_jobs = [item for item in (cfg.get('registered_jobs') or []) if isinstance(item, str)]
    kept_jobs = []
    for raw in old_jobs:
        try:
            resolved = app_path(raw)
            if str(resolved).casefold() == target_key or str(resolved.parent).casefold() == target_key:
                removed = True
                continue
        except (OSError, ValueError):
            pass
        kept_jobs.append(raw)
    if removed:
        save_config_changes({'registered_job_roots': kept_roots, 'registered_jobs': kept_jobs}, ROOT)
        save_ui_state({'job_roots': kept_roots}, ROOT)
    return removed


def registered_job_roots() -> list[dict]:
    """Return all default, active, and durably registered task root folders for UI display."""
    default_dir = (ROOT / 'jobs').resolve()
    active_dir = output_directory().resolve()
    candidates = [saved_path(default_dir), saved_path(active_dir), *_saved_root_list()]
    rows = []
    seen = set()
    for raw in candidates:
        try:
            resolved = output_directory(raw)
            key = str(resolved).casefold()
        except (OSError, ValueError):
            resolved = None
            key = raw.strip().casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        exists = False
        if resolved is not None:
            try:
                exists = resolved.is_dir()
            except OSError:
                exists = False
        is_default = resolved == default_dir
        is_active = resolved == active_dir
        rows.append({
            'raw': raw,
            'path': str(resolved) if resolved is not None else raw,
            'exists': exists,
            'isDefault': is_default,
            'isActive': is_active,
            'removable': not is_default and not is_active,
        })
    return rows


def remember_job(job):
    from vwa.app.vwa_config import save_config_changes
    from vwa.state.ui_state import save_ui_state

    job = app_path(job)
    parent_saved = saved_path(job.parent)
    cfg = load_config(False)
    roots = list(dict.fromkeys([*_saved_root_list(cfg), parent_saved]))
    if parent_saved not in (cfg.get('registered_job_roots') or []):
        try:
            save_config_changes({'registered_job_roots': roots}, ROOT)
        except (OSError, ValueError):
            pass
    save_ui_state({'job_roots': roots,
                   'last_song_id': job.name, 'last_song_path': saved_path(job)}, ROOT)


def job_directories():
    """Read immediate task folders from default, active, and durably registered locations."""
    cfg = load_config(False)
    state = workspace_state()
    roots = {(ROOT / 'jobs').resolve(), output_directory().resolve()}
    for value in _saved_root_list(cfg, state):
        try:
            roots.add(output_directory(value).resolve())
        except (OSError, ValueError):
            continue
    try:
        last = state.get('last_song_path')
        if last is None:
            last = (ROOT / 'last_job.txt').read_text(encoding='utf-8').strip()
        if last:
            roots.add(app_path(last).parent.resolve())
    except (OSError, ValueError):
        pass
    jobs = set()
    for directory in roots:
        try:
            if _has_reparse_ancestor(directory):
                continue
            with os.scandir(native_path(directory)) as entries:
                for entry in entries:
                    if (entry.is_dir(follow_symlinks=False) and not entry.is_symlink()
                            and not getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0) & 1024
                            and any((Path(entry.path) / name).is_file() for name in ('request.json', 'project.vwa.json'))):
                        jobs.add(Path(strip_extended_prefix(entry.path)).resolve())
        except OSError:
            continue
    for raw in cfg.get('registered_jobs', []) if isinstance(cfg.get('registered_jobs'), list) else []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            folder = app_path(raw)
            if (folder.is_dir() and not _has_reparse_ancestor(folder)
                    and any((folder / name).is_file() for name in ('request.json', 'project.vwa.json'))):
                jobs.add(folder.resolve())
        except (OSError, ValueError):
            continue
    return sorted(jobs, key=lambda p: p.name, reverse=True)


def load_config(resolve_paths=True):
    from vwa.app.vwa_config import load_validated_config

    config, _ = load_validated_config(ROOT)
    return resolve_tools(config) if resolve_paths else config


def resolve_tools(tools):
    """Resolve portable paths and redirect only known historical installations.

    Requests keep their original values, so migration does not change completed
    MIDI signatures. An explicitly selected custom or missing tool stays selected.
    """
    current = load_config(False)
    legacy = legacy_tool_paths()
    result = dict(tools)
    for key in TOOL_PATHS:
        value = result.get(key)
        if not value:
            continue
        if key in legacy and str(value).replace("\\", "/").casefold() == str(legacy[key]).replace("\\", "/").casefold():
            value = current.get(key, value)
        path = Path(value)
        result[key] = str(path if path.is_absolute() else ROOT / path)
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
    if path.is_relative_to(ROOT):
        name = path.relative_to(ROOT).as_posix()
        entries = [item for key, item in catalog.items()
                   if key == name or key.startswith(name + '/')]
        if entries:
            identities = []
            for item in sorted(entries, key=lambda entry: entry['file']):
                try:
                    size = (ROOT / item['file']).stat().st_size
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
    candidate = backend / path
    if candidate.exists() or not (backend / 'backend-version.json').is_file():
        return candidate
    adjacent = backend.parent / 'vocal2midi' / path
    return adjacent if adjacent.exists() else ROOT / 'dependencies/vocal2midi' / path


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
        alignment_models['tifa_model'] = backend / TIFA_MODEL
        if language == 'ja':
            alignment_models['kashi_g2p_model'] = backend / KASHI_G2P_MODEL
        models[profile.asr_settings_key] = profile.asr_model
    if analyze_pitch:
        models['rmvpe_model'] = 'experiments/RMVPE/rmvpe.onnx'
    identities = {}
    for key, default in models.items():
        identities[key] = model_identity(inference_model_path(backend, settings.get(key, default)))
    identities.update({key: model_identity(path) for key, path in alignment_models.items()})
    code = [(str(p.relative_to(backend)), file_hash(p))
            for directory in ('application', 'inference') for p in sorted((backend / directory).rglob('*.py'))]
    cross_voice = {}
    if voice == 'backing' and analyze_pitch and (backend / 'backend-version.json').is_file():
        peer = Path(job) / 'midi/lead/lead.pitch.npz'
        partition = Path(job) / 'separation-report.json'
        cross_voice = {'lead_signature': fingerprint(inference_inputs(job, request, 'lead')),
                       'lead_pitch': file_hash(peer) if peer.is_file() else None,
                       'partition_report': file_hash(partition) if partition.is_file() else None,
                       'adapter': file_hash(ROOT / 'src/vwa/tuning/vocal_partition.py')}
    return {'schema': 8, 'audio': file_hash(Path(job) / 'audio' / (voice + '.wav')),
            **({'cross_voice': cross_voice} if cross_voice else {}),
            'worker_code': {Path(name).name: file_hash(ROOT / name) for name in ('src/vwa/formats/midi_bridge.py', 'src/vwa/app/v2m_runtime.py', 'src/vwa/formats/music_timing.py')},
            **({'pitch_adapter': [file_hash(ROOT / 'src/vwa/analysis' / name) for name in ('pitch_accuracy.py', 'vocal_analyzer.py')]} if analyze_pitch and (backend / 'backend-version.json').is_file() else {}),
            **({'transcription_adapter': file_hash(ROOT / 'src/vwa/analysis/transcription_quality.py')}
               if (backend / 'backend-version.json').is_file() else {}),
            'voice': voice, 'language': language, 'recognize_lyrics': recognize,
            'lyrics': request.get('backing_lyrics', '') if voice == 'backing' else request.get('lyrics', ''),
            'lyric_mode': lyric_output_mode(request, settings.get),
            'native_project': bool(request.get('project_formats')), 'pitch': pitch,
            'alignment': DEFAULT_ALIGNMENT_ENGINE, 'models': identities, 'code': code,
            'parameters': effective, 'device': tools.get('midi_device', 'dml'), 'adapter': tools.get('dml_adapter', 'auto')}


def midi_signature(job, request, voice):
    return fingerprint(inference_inputs(job, request, voice))


def completed_voice(job, request, voice):
    folder = Path(job) / "midi" if voice == "vocals" else Path(job) / "midi" / voice
    try:
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        if request.get('project_formats'):
            # English VSQX is produced by VWA's project export, not by the
            # per-voice backend. Require the artifacts that extraction writes.
            native_vsqx = request.get('midi_backend') == 'v2' and request.get('language') != 'en'
            for suffix in (('ustx', 'vsqx') if native_vsqx else ('ustx',)):
                artifact = folder / (voice + '.' + suffix)
                if not artifact.is_file() or artifact.stat().st_size == 0:
                    return False
                if report.get('native_sha256',{}).get(suffix) not in (None,file_hash(artifact)):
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
