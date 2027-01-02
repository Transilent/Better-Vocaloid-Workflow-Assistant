"""Unified configuration schema, validation, self-healing, and idempotent migration.

Zero upward dependencies (imports only stdlib + vwa_paths + vwa_io).
Unknown fields are preserved verbatim so version rollbacks never discard user settings.
"""
from __future__ import annotations

import copy
import math
import os
import re
import time
from pathlib import Path
from typing import Any

from vwa.app.vwa_io import (
    FutureSchemaError,
    StatCache,
    atomic_json,
    exclusive_sidecar,
    installation_version_data,
    preserve_corrupt_file,
    read_json_with_recovery,
)
from vwa.app.i18n import normalize_language
from vwa.state import legacy_reader
from vwa.app.vwa_paths import DATA_ROOT, ROOT, app_resource, effective_data_root

CONFIG_SCHEMA_VERSION = 4
_CONFIG_CACHE = StatCache()

CONFIG_DEFAULTS: dict[str, Any] = {
    "schema_version": CONFIG_SCHEMA_VERSION,
    "python": "dependencies/vocal2midi/python/python.exe",
    "vocal2midi": "dependencies/vocal2midi2",
    "ffmpeg": "dependencies/ffmpeg/ffmpeg.exe",
    "mdx_model": "dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx",
    "mdx_metadata": "dependencies/models/mdx-model-data.json",
    "default_source": "",
    "attribution": "source_and_upstream",
    "separation_device": "dml",
    "midi_device": "dml",
    "chorus_model": "models/UVR_MDXNET_KARA_2.onnx",
    "chorus_metadata": "models/mdx-model-data.json",
    "mdx_overlap": 0.5,
    "mdx_denoise": True,
    "download_source": "auto",
    "network_proxy_mode": "system",
    "check_for_updates": True,
    "show_chorus_workspace": True,
    "auto_download_updates": True,
    "auto_restart_updates": True,
    "theme": "dark",
    "download_workers": 2,
    "audio_output_device": "",
    "audio_buffer_profile": "balanced",
    "audio_exclusive_mode": False,
}

CONFIG_CHOICES: dict[str, tuple[Any, ...]] = {
    "theme": ("light", "dark", "system"),
    "network_proxy_mode": ("direct", "system", "custom"),
    "separation_device": ("cpu", "dml"),
    "midi_device": ("cpu", "dml"),
    "attribution": ("source_and_upstream", "source_only", "none"),
    "audio_buffer_profile": ("low", "balanced", "safe"),
}

_BOOL_KEYS = ("show_chorus_workspace", "mdx_denoise", "check_for_updates", "auto_download_updates", "auto_restart_updates", "audio_exclusive_mode")
_STRING_KEYS = (
    "python",
    "vocal2midi",
    "ffmpeg",
    "mdx_model",
    "mdx_metadata",
    "default_source",
    "chorus_model",
    "chorus_metadata",
    "download_source",
    "audio_output_device",
)

_SECTIONS = {
    'general': {'language': 'zh_CN', 'theme': 'dark', 'material': 'auto',
                'accent_palette': 'prism_frost',
                'ui_scale': 1.0, 'reduced_motion': False, 'show_chorus_workspace': True},
    'hardware': {'audio_device_id': 'auto', 'audio_buffer_profile': 'balanced',
                 'audio_exclusive_mode': False, 'gpu_backend': 'auto', 'cpu_threads': 0,
                 'qt_graphics_api': 'auto',
                 'alignment_engine': 'tifa'},
    'network_storage': {'proxy_mode': 'system', 'proxy_url': '', 'preferred_mirror': 'auto',
                        'max_parallel_downloads': 2, 'default_jobs_dir': '',
                        'registered_job_roots': [], 'registered_jobs': []},
    'updates': {'auto_check': True, 'auto_download': True, 'channel': 'stable'},
}
_ALIASES = {
    'ui_language': ('general', 'language'), 'theme': ('general', 'theme'),
    'material': ('general', 'material'), 'accent_palette': ('general', 'accent_palette'),
    'ui_scale': ('general', 'ui_scale'),
    'show_chorus_workspace': ('general', 'show_chorus_workspace'),
    'reduce_motion': ('general', 'reduced_motion'), 'render_backend': ('hardware', 'qt_graphics_api'),
    'audio_output_device': ('hardware', 'audio_device_id'),
    'audio_buffer_profile': ('hardware', 'audio_buffer_profile'),
    'audio_exclusive_mode': ('hardware', 'audio_exclusive_mode'),
    'network_proxy_mode': ('network_storage', 'proxy_mode'),
    'download_source': ('network_storage', 'preferred_mirror'),
    'network_proxy_url': ('network_storage', 'proxy_url'),
    'download_workers': ('network_storage', 'max_parallel_downloads'),
    'output_directory': ('network_storage', 'default_jobs_dir'),
    'registered_job_roots': ('network_storage', 'registered_job_roots'),
    'registered_jobs': ('network_storage', 'registered_jobs'),
    'check_for_updates': ('updates', 'auto_check'), 'auto_download_updates': ('updates', 'auto_download'),
    'update_channel': ('updates', 'channel'),
    'gpu_backend': ('hardware', 'gpu_backend'), 'cpu_threads': ('hardware', 'cpu_threads'),
    'alignment_engine': ('hardware', 'alignment_engine'),
}


def _canonical(raw, *, override_flat=False):
    raw = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    # The settings UI historically writes proxy_url. It takes precedence over
    # network_proxy_url when both flat spellings are supplied.
    if 'proxy_url' in raw:
        raw['network_proxy_url'] = raw.pop('proxy_url')
    result = {key: value for key, value in raw.items() if key not in _ALIASES and key not in _SECTIONS}
    result.setdefault('schema_version', CONFIG_SCHEMA_VERSION)
    for section, defaults in _SECTIONS.items():
        values = raw.get(section)
        values = values if isinstance(values, dict) else {}
        result[section] = {**defaults, **values}
        if section == 'updates' and 'channel' not in values and 'update_channel' not in raw:
            try:
                version_info = installation_version_data(ROOT)
                declared = str(version_info.get('channel') or '').strip().lower()
                if declared in ('beta', 'prerelease'):
                    result[section]['channel'] = 'beta'
                elif declared == 'stable':
                    result[section]['channel'] = 'stable'
                elif isinstance(version_info.get('version'), str) and '-' in version_info['version']:
                    result[section]['channel'] = 'beta'
                else:
                    result[section]['channel'] = 'stable'
            except (OSError, ValueError, TypeError):
                pass
        for old, (group, key) in _ALIASES.items():
            if group != section or old not in raw or (key in values and not override_flat):
                continue
            value = raw[old]
            if old == 'ui_language' and value == 'zh-CN':
                value = 'zh_CN'
            if old == 'ui_scale' and type(value) is int:
                value = value / 100 if 50 <= value <= 300 else defaults[key]
            if old == 'audio_output_device' and value == '':
                value = 'auto'
            result[section][key] = value
    general = result['general']
    scale = general['ui_scale']
    if type(scale) not in (int, float) or not .5 <= scale <= 3.:
        general['ui_scale'] = _SECTIONS['general']['ui_scale']
    network = result['network_storage']
    if network['preferred_mirror'] in ('ghfast', 'ghfast.top', 'gh_fast'):
        network['preferred_mirror'] = 'mirror'
    return result


def _compat_view(config):
    result = dict(config)
    for old, (section, key) in _ALIASES.items():
        value = config[section][key]
        if old == 'ui_language' and value == 'zh_CN':
            value = 'zh-CN'
        if old == 'ui_scale' and type(value) in (int, float) and math.isfinite(value):
            value = round(value * 100)
        if old == 'audio_output_device' and value == 'auto':
            value = ''
        result[old] = value
    result['proxy_url'] = result['network_proxy_url']
    return result


def _clean_obsolete_fields(doc: dict[str, Any]) -> bool:
    cleaned = False
    if doc.get('chorus_pitch_engine') == 'signalsmith_8khz':
        doc.pop('chorus_pitch_engine', None)
        cleaned = True
    hw = doc.get('hardware')
    if isinstance(hw, dict) and hw.get('chorus_pitch_engine') == 'signalsmith_8khz':
        hw.pop('chorus_pitch_engine', None)
        cleaned = True
    return cleaned


def save_config_changes(changes, root=None):
    root = effective_data_root(Path(os.path.abspath(DATA_ROOT if root is None else root)))
    target = root / 'config.json'
    with exclusive_sidecar(root / 'config.json.lock', blocking=True):
        current, warnings, prior_version, _ = _cached_config(root)
        if any(w.startswith('config_parse_error:') for w in warnings):
            preserve_corrupt_file(target)
        stored = _canonical({**_canonical(current), **changes}, override_flat=True)
        if type(prior_version) is int and prior_version > CONFIG_SCHEMA_VERSION:
            # Preserve higher schema_version and unknown keys across Beta -> Stable rollback.
            stored['schema_version'] = prior_version
        _clean_obsolete_fields(stored)
        _backup_config(target, prior_version)
        atomic_json(target, stored, backups=2)
        _CONFIG_CACHE.invalidate(root)


def load_appearance(root=None):
    config, _ = load_validated_config(DATA_ROOT if root is None else root)
    return normalize_appearance(config)


def save_appearance(values):
    config, _ = load_validated_config(DATA_ROOT)
    prior = normalize_appearance(config)
    prepared = normalize_appearance({**prior, **values})
    save_config_changes({key: prepared[key] for key in values if key in prepared}, DATA_ROOT)


def validate_and_migrate(raw: Any) -> tuple[dict[str, Any], list[str], bool]:
    """Validate and migrate a raw config dict to CONFIG_SCHEMA_VERSION.

    Returns ``(clean_config, warnings, migrated)``. Unknown keys are preserved
    so downgrades never lose user fields; malformed known keys heal to safe defaults.
    """
    warnings: list[str] = []
    migrated = not isinstance(raw, dict)
    if migrated:
        warnings.append("config_root_invalid: reset to defaults")
        raw = {}
    else:
        raw_mirror = raw.get('download_source')
        nested_mirror = raw.get('network_storage', {}).get('preferred_mirror') if isinstance(raw.get('network_storage'), dict) else None
        if raw_mirror in ('ghfast', 'ghfast.top', 'gh_fast') or nested_mirror in ('ghfast', 'ghfast.top', 'gh_fast'):
            migrated = True

    result = _compat_view(_canonical(raw))
    if _clean_obsolete_fields(result):
        migrated = True

    raw_ver = result.get("schema_version")
    if type(raw_ver) is not int or raw_ver < CONFIG_SCHEMA_VERSION:
        result["schema_version"] = CONFIG_SCHEMA_VERSION
        migrated = True

    # Ensure defaults exist without clobbering unknown keys
    for key, default in CONFIG_DEFAULTS.items():
        if key not in result:
            result[key] = copy.deepcopy(default)
            if key in ("schema_version", "network_proxy_mode"):
                migrated = True

    # Validate enum choices
    for key, allowed in CONFIG_CHOICES.items():
        val = result.get(key)
        if val not in allowed:
            warnings.append(f"config_invalid_{key}: {val!r} -> {CONFIG_DEFAULTS[key]!r}")
            result[key] = CONFIG_DEFAULTS[key]

    # Validate booleans
    for key in _BOOL_KEYS:
        val = result.get(key)
        if type(val) is not bool:
            warnings.append(f"config_invalid_{key}: {val!r} -> {CONFIG_DEFAULTS[key]!r}")
            result[key] = CONFIG_DEFAULTS[key]

    # Validate string fields
    for key in _STRING_KEYS:
        val = result.get(key)
        if not isinstance(val, str):
            warnings.append(f"config_invalid_{key}: reset to default")
            result[key] = CONFIG_DEFAULTS[key]

    # Validate download_workers (1..8)
    workers = result.get("download_workers")
    if type(workers) is not int or not (1 <= workers <= 8):
        result["download_workers"] = CONFIG_DEFAULTS["download_workers"]
        warnings.append(f"config_invalid_download_workers: {workers!r} -> {result['download_workers']}")

    # Validate mdx_overlap (0.0 <= x < 1.0)
    overlap = result.get("mdx_overlap")
    if type(overlap) not in (int, float) or not (0.0 <= overlap < 1.0):
        warnings.append(f"config_invalid_mdx_overlap: {overlap!r} -> 0.5")
        result["mdx_overlap"] = 0.5
    else:
        result["mdx_overlap"] = float(overlap)

    # Validate registered job paths lists
    for key in ("registered_job_roots", "registered_jobs"):
        raw_list = result.get(key)
        if not isinstance(raw_list, list):
            if raw_list is not None:
                warnings.append(f"config_invalid_{key}: reset to empty list")
            result[key] = []
        else:
            cleaned = list(dict.fromkeys(
                item.strip() for item in raw_list if isinstance(item, str) and item.strip()
            ))
            result[key] = cleaned

    cleaned = _compat_view(_canonical(result, override_flat=True))
    if _clean_obsolete_fields(cleaned):
        migrated = True
    return cleaned, warnings, migrated


def _read_config(root):
    cfg_path = root / 'config.json'
    warnings = []
    prior_version = None
    validation_state = {'non_dict': False}

    def _validate(parsed: Any) -> bool:
        if not isinstance(parsed, dict):
            validation_state['non_dict'] = True
            return False
        ver = parsed.get('schema_version')
        if type(ver) is int and ver > CONFIG_SCHEMA_VERSION:
            raise FutureSchemaError(f'future config schema_version={ver}')
        return True

    data, source = read_json_with_recovery(cfg_path, backups=2, validator=_validate)
    if source == 'missing':
        example = root / 'packaging/config.example.json'
        if not example.is_file():
            example = root / 'config.example.json'
        if not example.is_file():
            example = app_resource('packaging/config.example.json')
        if not example.is_file():
            example = app_resource('config.example.json')
        raw = legacy_reader.read_object(example)
    elif source == 'corrupt':
        if not validation_state['non_dict']:
            warnings.append('config_parse_error: invalid_or_corrupt')
        raw = None
    elif source == 'future_schema':
        prior_version = data.get('schema_version')
        warnings.append(f'config_future_schema: {prior_version}')
        raw = data
    else:
        if source.startswith('bak-'):
            warnings.append(f'config_recovered_from_{source}')
        raw = data
        prior_version = raw.get('schema_version', 1) if isinstance(raw, dict) else 1
        if isinstance(raw, dict) and (type(prior_version) is not int or prior_version < CONFIG_SCHEMA_VERSION):
            raw = legacy_reader.read_config(root, raw)

    clean, val_warnings, migrated = validate_and_migrate(raw)
    return clean, warnings + val_warnings, prior_version, migrated


def _cached_config(root):
    dependencies = (
        root / 'config.json', root / 'packaging/config.example.json', root / 'config.example.json',
        root / 'cache/workspace.json', root / 'cache/appearance.json',
    )
    return _CONFIG_CACHE.read(root, dependencies, lambda: _read_config(root))


def _backup_config(path, prior_version):
    if prior_version is None or not path.is_file():
        return
    version = prior_version if type(prior_version) is int else 1
    if version != CONFIG_SCHEMA_VERSION:
        backup = path.with_name(f'config.json.v{version}.bak')
        if not backup.exists():
            backup.write_bytes(path.read_bytes())


def load_validated_config(root=DATA_ROOT, *, persist_migration=False) -> tuple[dict[str, Any], list[str]]:
    """Read and validate configuration with optional locked migration."""
    root = effective_data_root(Path(os.path.abspath(root)))
    clean, warnings, prior_version, migrated = _cached_config(root)
    needs_write = prior_version is not None and (
        type(prior_version) is not int
        or prior_version < CONFIG_SCHEMA_VERSION
        or (prior_version == CONFIG_SCHEMA_VERSION and migrated)
    )
    if persist_migration and needs_write:
        target = root / 'config.json'
        try:
            with exclusive_sidecar(root / 'config.json.lock', blocking=True):
                clean, warnings, prior_version, migrated = _cached_config(root)
                needs_write = prior_version is not None and (
                    type(prior_version) is not int
                    or prior_version < CONFIG_SCHEMA_VERSION
                    or (prior_version == CONFIG_SCHEMA_VERSION and migrated)
                )
                if needs_write:
                    _backup_config(target, prior_version)
                    atomic_json(target, _canonical(clean), backups=2)
                    _CONFIG_CACHE.invalidate(root)
        except OSError as exc:
            warnings.append(f'config_migration_persist_failed: {type(exc).__name__}')
    return clean, warnings


def unified_config_snapshot(root=DATA_ROOT) -> dict[str, Any]:
    """Return a redacted, non-path configuration snapshot for diagnostics."""
    root = Path(root).resolve()
    cfg, warnings = load_validated_config(root, persist_migration=False)
    safe_keys = (
        "schema_version",
        "theme",
        "download_source",
        "download_workers",
        "network_proxy_mode",
        "check_for_updates",
        "auto_restart_updates",
        "separation_device",
        "midi_device",
        "attribution",
    )
    snapshot: dict[str, Any] = {
        "config": {k: cfg.get(k) for k in safe_keys},
        "warnings": warnings[:20],
    }
    snapshot["appearance"] = load_appearance(root)
    return snapshot


APPEARANCE_DEFAULTS = {
    'theme': 'dark',
    'ui_scale': 100,
    'material': 'auto',
    'accent_palette': 'prism_frost',
    'reduce_motion': False,
    'show_chorus_workspace': True,
    'ui_language': 'zh-CN',
    'render_backend': 'auto',
}


def normalize_appearance(values):
    values = values if isinstance(values, dict) else {}
    result = dict(APPEARANCE_DEFAULTS)
    result['ui_language'] = normalize_language(values.get('ui_language'))
    if values.get('theme') in CONFIG_CHOICES['theme']:
        result['theme'] = values['theme']
    if type(values.get('ui_scale')) is int and 75 <= values['ui_scale'] <= 200:
        result['ui_scale'] = values['ui_scale']
    if values.get('material') in ('auto', 'glass', 'solid'):
        result['material'] = values['material']
    if values.get('accent_palette') in ('prism_frost', 'iris'):
        result['accent_palette'] = values['accent_palette']
    for key in ('reduce_motion', 'show_chorus_workspace'):
        if type(values.get(key)) is bool:
            result[key] = values[key]
    if values.get('render_backend') in ('auto', 'd3d11', 'opengl', 'software'):
        result['render_backend'] = values['render_backend']
    return result


TOUR_VERSION = 2
_VERSION = re.compile(r'v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\Z')


def _config(root):
    config, warnings = load_validated_config(root)
    if any(warning.startswith(('config_parse_error:', 'config_root_invalid:')) for warning in warnings):
        if (Path(root) / 'config.json').is_file():
            raise ValueError('程序设置格式无效。')
    return config


def load_preferences(root):
    try:value=_config(root).get('startup_experience',{})
    except (OSError,ValueError):return {}
    return dict(value) if isinstance(value,dict) else {}


def tour_due(preferences):
    value=preferences.get('tour_version')
    return type(value) is not int or value<TOUR_VERSION


def _save(root,changes):
    config=_config(root)
    previous=config.get('startup_experience',{})
    value=dict(previous) if isinstance(previous,dict) else {}
    value.update(changes)
    save_config_changes({'startup_experience': value}, root)
    return value


def finish_tour(root,outcome):
    if outcome not in ('completed','skipped'):return load_preferences(root)
    return _save(root,{'tour_version':TOUR_VERSION,'tour_outcome':outcome})


def _version(value):
    if not isinstance(value,str) or len(value)>80 or _VERSION.fullmatch(value) is None:
        raise ValueError('更新提醒缺少有效版本号。')
    return value.removeprefix('v')


def reminder_due(version,preferences,*,now=None):
    version=_version(version)
    reminder=preferences.get('update_reminder')
    if not isinstance(reminder,dict) or reminder.get('version')!=version:return True
    if reminder.get('ignored') is True:return False
    until=reminder.get('until',0)
    if type(until) not in (int,float) or not math.isfinite(until):return True
    return until<=(time.time() if now is None else now)


def defer_reminder(root,version,seconds,*,now=None):
    version=_version(version)
    if type(seconds) is not int or seconds < -1 or seconds>366*86400:
        raise ValueError('更新提醒的延后时间无效。')
    instant=time.time() if now is None else now
    if type(instant) not in (int,float) or not math.isfinite(instant):raise ValueError('更新时间无效。')
    reminder={'version':version,'ignored':seconds==-1,'until':instant+seconds if seconds>0 else 0}
    return _save(root,{'update_reminder':reminder})


def reset_reminder(root):
    return _save(root,{'update_reminder':{}})


def whats_new_due(version, preferences):
    """Return True for existing users who finished the tour but haven't seen *version*'s highlights."""
    if tour_due(preferences):
        return False
    seen = preferences.get('whats_new_seen_version')
    return not isinstance(seen, str) or seen != str(version)


def dismiss_whats_new(root, version):
    return _save(root, {'whats_new_seen_version': str(version)})


def page_tip_seen(preferences, page_id):
    seen = preferences.get('seen_page_tips')
    return isinstance(seen, list) and str(page_id) in seen


def mark_page_tip_seen(root, page_id):
    prefs = load_preferences(root)
    seen = prefs.get('seen_page_tips')
    items = [str(x) for x in seen if isinstance(x, str)] if isinstance(seen, list) else []
    key = str(page_id)
    if key not in items:
        items.append(key)
    return _save(root, {'seen_page_tips': items})


def reset_page_tips(root):
    return _save(root, {'seen_page_tips': []})
