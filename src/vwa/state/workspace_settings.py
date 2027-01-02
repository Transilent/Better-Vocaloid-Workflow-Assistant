"""Settings and startup choices shared by the Quick application and its views."""
from __future__ import annotations

import json
from functools import cached_property
import os
from pathlib import Path
from urllib.parse import urlsplit

from vwa.app.vwa_io import installation_version_data

from vwa.app import vwa_config as appearance_state
from vwa.app.vwa_paths import effective_data_root
from vwa.app.common import DATA_ROOT, ROOT, atomic_json, load_config, output_directory
from vwa.preparation.download_sources import COMPONENT_SOURCES
from vwa.app.support_info import QQ_GROUP
from vwa.state.task_store import format_size

from vwa.app import updater
from vwa.app.updater_errors import classify_update_error, format_update_error, normalize_update_error_code


_UI_SCALE_MIN = 75
_UI_SCALE_MAX = 200
_PROXY_SCHEMES = ('http', 'https', 'socks5', 'socks5h')


def _max_cpu_threads() -> int:
    return max(64, int(os.cpu_count() or 64))


_CHOICES = {
    'theme': ('light', 'dark', 'system'),
    'material': ('auto', 'solid', 'glass'),
    'accent_palette': ('prism_frost', 'iris'),
    'ui_language': ('zh-CN', 'en', 'ja'),
    'render_backend': ('auto', 'd3d11', 'opengl', 'software'),
    'network_proxy_mode': ('direct', 'system', 'custom'),
    'gpu_backend': ('auto', 'cuda', 'webgpu', 'dml', 'cpu'),
    'alignment_engine': ('tifa',),
    'update_channel': ('stable', 'beta'),
    'download_workers': tuple(range(1, 9)),
    'audio_buffer_profile': ('low', 'balanced', 'safe'),
}
_BOOL = {'show_chorus_workspace', 'reduce_motion', 'check_for_updates', 'auto_download_updates', 'auto_restart_updates', 'audio_exclusive_mode'}
_CONFIG = {'mcp_exchange_dir', 'theme', 'download_source', 'download_workers', 'network_proxy_mode', 'check_for_updates',
           'auto_download_updates', 'auto_restart_updates', 'proxy_url', 'gpu_backend', 'dml_adapter', 'cpu_threads',
           'alignment_engine', 'update_channel', 'audio_buffer_profile', 'audio_exclusive_mode'}
_UPDATE_RECEIPT_LIMIT = 64 * 1024
_UPDATE_NOTICE_LIMIT = 256 * 1024
_TEXT_LIMIT = 60000
_COMPONENT_DOWNLOAD_KEY = 'component_download_sources'
_DOWNLOADED_COMPONENTS = ('roformer', 'roformer_onnx', 'chinese', 'expression')


def _choice_validator(key):
    def _validate(_state, value):
        if isinstance(value, bool) or value not in _CHOICES[key]:
            raise ValueError('设置选项无效。')
        return value
    return _validate


def _validate_bool(_state, value):
    if type(value) is not bool:
        raise ValueError('设置开关无效。')
    return value


def _validate_ui_scale(_state, value):
    if isinstance(value, bool) or type(value) is not int or not (_UI_SCALE_MIN <= value <= _UI_SCALE_MAX):
        raise ValueError('界面缩放范围应为 75%–200%。')
    return value


def _validate_cpu_threads(_state, value):
    if isinstance(value, bool) or type(value) is not int or not (0 <= value <= _max_cpu_threads()):
        raise ValueError('CPU 线程数设置无效。')
    return value


def _validate_mcp_exchange_dir(_state, value):
    value = str(value).strip()
    if value and (not Path(value).is_absolute() or Path(value).drive.startswith('\\')):
        raise ValueError('请选择本机目录。')
    return value


def _validate_proxy_url(_state, value):
    value = str(value).strip()
    if value:
        if any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
            raise ValueError('代理地址不能包含空格或控制字符。')
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in _PROXY_SCHEMES or not parsed.hostname
                or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
            raise ValueError('请输入有效的 HTTP / HTTPS / SOCKS5 代理地址。')
        _ = parsed.port
    return value


def _validate_download_source(state, value):
    if value not in state.sources:
        raise ValueError('下载来源无效。')
    return value


def _validate_dml_adapter(_state, value):
    if value in ('auto', '', None):
        return 'auto'
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    if type(value) is not int or value < 0:
        raise ValueError('显卡适配器选择无效。')
    return value


_SETTINGS_FIELD_SPECS = {
    **{key: _choice_validator(key) for key in _CHOICES},
    **{key: _validate_bool for key in _BOOL},
    'ui_scale': _validate_ui_scale,
    'cpu_threads': _validate_cpu_threads,
    'mcp_exchange_dir': _validate_mcp_exchange_dir,
    'proxy_url': _validate_proxy_url,
    'download_source': _validate_download_source,
    'dml_adapter': _validate_dml_adapter,
}


def enumerate_gpu_adapters(translate=None):
    """Safely enumerate non-software DXGI GPU adapters for the hardware settings selector."""
    _tr = translate if callable(translate) else (lambda text: text)
    rows = [{'label': _tr('自动选择（默认）'), 'value': 'auto'}]
    try:
        from vwa.app import runtime_devices
        items = runtime_devices.adapters() or ()
    except Exception:
        items = ()
    for adapter in items:
        if getattr(adapter, 'is_software', False):
            continue
        name = str(getattr(adapter, 'name', '') or '').strip()
        lowered = name.casefold()
        if any(token in lowered for token in ('microsoft basic render', 'warp', 'swiftshader', 'llvmpipe', 'software')):
            continue
        try:
            idx = int(getattr(adapter, 'index', 0))
        except (TypeError, ValueError):
            continue
        if idx < 0:
            continue
        vram_gib = int(getattr(adapter, 'dedicated_vram_bytes', 0) or 0) / float(1 << 30)
        shared_gib = int(getattr(adapter, 'shared_vram_bytes', 0) or 0) / float(1 << 30)
        mem = f' ({vram_gib:.1f} GiB)' if vram_gib >= 0.5 else (f' (共享 {shared_gib:.1f} GiB)' if shared_gib >= 0.5 else '')
        rows.append({'label': f'{idx} · {name or f"GPU {idx}"}{mem}', 'value': idx})
    return rows


def component_source_preferences(config):
    saved = config.get(_COMPONENT_DOWNLOAD_KEY)
    if not isinstance(saved, dict):
        return {}
    return {component: source for component, source in saved.items()
            if component in _DOWNLOADED_COMPONENTS and source in COMPONENT_SOURCES}


def save_component_source_preferences(preferences):
    appearance_state.save_config_changes({_COMPONENT_DOWNLOAD_KEY: preferences}, DATA_ROOT)


def _bounded_json(path, *, limit):
    """Read one bounded regular JSON object without following links outside its folder."""
    path = Path(path)
    try:
        parent = path.parent.resolve()
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(parent) or not resolved.is_file() or resolved.stat().st_size > limit:
            return {}
        data = json.loads(resolved.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _bounded_text(value, limit=_TEXT_LIMIT):
    if isinstance(value, bytes):
        value = value.decode('utf-8', errors='replace')
    return str(value)[:limit] if isinstance(value, str) else ''


def _version_not_newer(target, installed):
    if not isinstance(target, str) or not isinstance(installed, str):
        return False
    try:
        return updater.version_key(target) <= updater.version_key(installed)
    except ValueError:
        return False


def _installed_version_for(root):
    try:
        ver_root = root if (root / 'version.json').is_file() else ROOT
        return installation_version_data(ver_root).get('version')
    except (OSError, ValueError, TypeError):
        return None


def load_update_recovery(root=None):
    """Return only validated executable pending state and a bounded failure receipt."""
    root = effective_data_root(ROOT if root is None else root).resolve()
    installed_ver = _installed_version_for(root)
    receipt = updater.pending_update(root)
    pending = None
    if isinstance(receipt, dict):
        version = receipt.get('version')
        plan = receipt.get('plan')
        if isinstance(version, str) and isinstance(plan, str) and Path(plan).is_absolute():
            notice = _bounded_json(root / 'cache/updates/last-notice.json', limit=_UPDATE_NOTICE_LIMIT)
            notes = ''
            if notice.get('version') == version:
                notes = _bounded_text(notice.get('notes'))
            pending = {'version': version, 'plan': plan, 'notes': notes}
    last = _bounded_json(root / 'cache/updates/last-result.json', limit=_UPDATE_RECEIPT_LIMIT)
    last_result = None
    just_updated = None
    rejected_path = root / 'cache/updates/pending-rejected.json'
    rejected = _bounded_json(rejected_path, limit=_UPDATE_RECEIPT_LIMIT)
    if pending is None and rejected.get('state') == 'superseded':
        updater.cleanup_stale_updates(root)
    if last.get('state') == 'failed':
        target = _bounded_text(last.get('version'), 80)
        raw_code = _bounded_text(last.get('error_code') or last.get('reason'), 160)
        if raw_code == 'target_not_newer' and _version_not_newer(target, installed_ver):
            try:
                atomic_json(root / 'cache/updates/last-result.json', {
                    'state': 'superseded', 'error_code': 'target_not_newer',
                    'reason': 'target_not_newer', 'rolled_back': False,
                    'version': target, 'installed_version': installed_ver,
                })
            except OSError:
                pass
            if (rejected.get('state') == 'rejected'
                    and (rejected.get('error_code') or rejected.get('reason')) == 'target_not_newer'
                    and _version_not_newer(_bounded_text(rejected.get('version'), 80), installed_ver)):
                rejected.update({
                    'state': 'superseded',
                    'error_code': 'target_not_newer',
                    'installed_version': installed_ver,
                    'message': f'更新目标 {rejected.get("version")} 不高于当前安装版本 {installed_ver}，'
                               '已按旧计划失效处理并清理暂存缓存。',
                })
                try:
                    atomic_json(rejected_path, rejected)
                except OSError:
                    pass
            if pending is None:
                updater.cleanup_stale_updates(root)
        else:
            raw_error = _bounded_text(last.get('error'), 1600)
            code = (normalize_update_error_code(raw_code) if raw_code
                    else classify_update_error(raw_error))
            last_result = {
                'state': 'failed',
                'version': target,
                'error': raw_error,
                'reason': raw_code or code,
                'error_code': code,
                'rolled_back': bool(last.get('rolled_back')),
            }
    elif last.get('state') == 'passed' and not last.get('acknowledged'):
        ver = _bounded_text(last.get('version'), 80)
        if ver and ver == installed_ver:
            notice = _bounded_json(root / 'cache/updates/last-notice.json', limit=_UPDATE_NOTICE_LIMIT)
            notes = _bounded_text(notice.get('notes')) if notice.get('version') == ver else ''
            just_updated = {
                'version': ver,
                'notes': notes,
                'runtime_patched': bool(last.get('runtime_patched')),
                'health_verified': bool(last.get('health_verified', True)),
            }
            if pending is None:
                updater.cleanup_stale_updates(root)
    elif last.get('state') == 'superseded' and pending is None:
        updater.cleanup_stale_updates(root)
    return {'pending': pending, 'last_result': last_result, 'just_updated': just_updated}


class SettingsState:
    def __init__(self, sources):
        from vwa.app.vwa_config import load_validated_config
        config, _cfg_warnings = load_validated_config(DATA_ROOT, persist_migration=False)
        self.sources = tuple(value for _, value in sources)
        self.values = appearance_state.normalize_appearance(config)
        directory = config.get('mcp_exchange_dir')
        self.values['mcp_exchange_dir'] = directory if isinstance(directory, str) else ''
        theme = config.get('theme')
        self.values['theme'] = theme if theme in _CHOICES['theme'] else 'dark'
        workers = config.get('download_workers', 4)
        self.values['download_workers'] = workers if type(workers) is int and 1 <= workers <= 8 else 4
        source = config.get('download_source', 'auto')
        self.values['download_source'] = source if source in self.sources else self.sources[0]
        proxy_mode = config.get('network_proxy_mode', 'direct')
        self.values['network_proxy_mode'] = proxy_mode if proxy_mode in _CHOICES['network_proxy_mode'] else 'direct'
        for key in ('gpu_backend', 'alignment_engine', 'audio_buffer_profile'):
            default_choice = 'balanced' if key == 'audio_buffer_profile' else _CHOICES[key][0]
            self.values[key] = config.get(key) if config.get(key) in _CHOICES[key] else default_choice
        raw_threads = config.get('cpu_threads', 0)
        self.values['cpu_threads'] = raw_threads if (type(raw_threads) is int and 0 <= raw_threads <= _max_cpu_threads()) else 0
        raw_adapter = config.get('dml_adapter', 'auto')
        if type(raw_adapter) is int and raw_adapter >= 0:
            self.values['dml_adapter'] = raw_adapter
        elif isinstance(raw_adapter, str) and raw_adapter.strip().isdigit():
            self.values['dml_adapter'] = int(raw_adapter.strip())
        else:
            self.values['dml_adapter'] = 'auto'
        self.values['audio_exclusive_mode'] = config.get('audio_exclusive_mode', False) is True
        raw_cfg_path = DATA_ROOT / 'config.json'
        explicit_channel = None
        if raw_cfg_path.is_file():
            try:
                raw_cfg = json.loads(raw_cfg_path.read_text(encoding='utf-8-sig'))
                if isinstance(raw_cfg, dict):
                    upd_sec = raw_cfg.get('updates')
                    if isinstance(upd_sec, dict) and upd_sec.get('channel') in _CHOICES['update_channel']:
                        explicit_channel = upd_sec['channel']
                    elif raw_cfg.get('update_channel') in _CHOICES['update_channel']:
                        explicit_channel = raw_cfg['update_channel']
            except (OSError, ValueError, TypeError):
                explicit_channel = None
        if explicit_channel is not None:
            self.values['update_channel'] = explicit_channel
        else:
            default_ch = updater.current_channel()
            self.values['update_channel'] = default_ch if default_ch in _CHOICES['update_channel'] else 'stable'
        self.values['proxy_url'] = str(config.get('proxy_url') or '')
        for key in ('check_for_updates', 'auto_download_updates', 'auto_restart_updates'):
            self.values[key] = config.get(key, True) is True
        raw_output = config.get('output_directory') or ''
        try:
            self.values['output_directory'] = str(output_directory(raw_output))
        except ValueError:
            self.values['output_directory'] = raw_output
        self.preferences = appearance_state.load_preferences(DATA_ROOT)
        self.release = {}
        self.update_plan = None
        self.pending_version = ''
        self.pending_notes = ''
        self.last_update_result = {}
        self.just_updated = {}
        self.restart_pending = False
        self.recovered_pending = False
        self.pending_banner_dismissed = False
        self.silent_download_state = ''
        self.silent_download_done = 0
        self.silent_download_total = 0
        self.large_update_available = False
        self.large_update_bytes = 0
        self.auto_restart_active = False
        self.restart_deferred = False
        self.restart_remaining = None
        self.operation_blockers = ()
        self.update = {'update_open': False, 'update_state': 'idle', 'message': '', 'done': 0, 'total': 0}
        self.tour_open = False
        self.tour_step = 0
        self.tour_mode = 'scenarios'
        self.whats_new_open = False

    @cached_property
    def installed_channel(self):
        return updater.current_channel()

    def _plan_target_is_newer(self, version=None):
        candidate = self.pending_version if version is None else version
        try:
            return (isinstance(candidate, str) and bool(candidate)
                    and updater.version_key(candidate) > updater.version_key(updater.current_version()))
        except (OSError, KeyError, TypeError, ValueError):
            return False

    def can_download_update(self):
        """Single UI/backend decision for whether a downloadable update exists."""
        return bool(self.release.get('available')
                    and isinstance(self.release.get('update'), dict)
                    and not self.release.get('full_package_required'))

    def invalidate_update_plan(self, message='更新计划已失效，请重新检查更新。', *, plan=None, error_code='plan_invalid'):
        """Drop an unusable plan, clear all apply UI state, and reclaim its cache."""
        target_plan = self.update_plan if plan is None else plan
        had_plan = target_plan is not None or self.restart_pending
        self.update_plan = None
        self.pending_version = ''
        self.pending_notes = ''
        self.restart_pending = False
        self.recovered_pending = False
        self.pending_banner_dismissed = False
        self.silent_download_state = ''
        self.silent_download_done = 0
        self.silent_download_total = 0
        self.large_update_available = False
        self.large_update_bytes = 0
        self.auto_restart_active = False
        self.restart_deferred = False
        self.restart_remaining = None
        self.operation_blockers = ()
        if target_plan is not None:
            try:
                updater.discard_pending_plan(updater.ROOT, target_plan)
            except (OSError, TypeError, ValueError):
                pass
        if self.release:
            self.release = dict(self.release)
            self.release.update(available=False, update=None, notes='',
                                full_package_required=False, full_package_notice='')
            self.release.pop('pending_plan', None)
        if message:
            self.update.update(update_state='failed', error_code=error_code, message=message, done=0, total=0)
        return had_plan

    @property
    def startup_view(self):
        apply_ready = bool(self.update_plan is not None and self.restart_pending
                           and self._plan_target_is_newer())
        return {
            **self.update,
            'tour_open': self.tour_open,
            'tour_step': self.tour_step,
            'tour_mode': getattr(self, 'tour_mode', 'scenarios'),
            'whats_new_open': bool(getattr(self, 'whats_new_open', False)),
            'version': self.release.get('version') or '',
            'notes': (_bounded_text(self.release.get('notes'))
                      if self.release.get('available') or self.release.get('legacy') else ''),
            'url': self.release.get('url') or '',
            'installed_channel': self.release.get('installed_channel') or self.installed_channel,
            'requested_channel': self.release.get('requested_channel') or self.values.get('update_channel', 'stable'),
            'release_channel': self.release.get('channel') or '',
            'awaiting_stable_graduation': bool(self.release.get('awaiting_stable_graduation')),
            'can_update': self.can_download_update(),
            'can_full_migrate': bool(
                self.release.get('available')
                and not self.release.get('update')
                and self.release.get('version')
                and self.release.get('status') not in ('metadata_unavailable', 'metadata_invalid', 'signature_invalid')
                and not self.restart_pending
                and not self.release.get('pending_plan')
                and self.installed_quick_frontend()
            ),
            'release_status': str(self.release.get('status') or ''),
            'is_runtime_patch': bool(isinstance(self.release.get('update'), dict)
                                     and self.release['update'].get('kind') == 'runtime_patch'),
            'full_package_required': bool(self.release.get('full_package_required')),
            'full_package_notice': _bounded_text(self.release.get('full_package_notice'), 1600),
            'just_updated_version': _bounded_text(getattr(self, 'just_updated', {}).get('version'), 80),
            'just_updated_notes': _bounded_text(getattr(self, 'just_updated', {}).get('notes')),
            'can_cancel': self.update['update_state'] == 'downloading' or self.auto_restart_active,
            'apply_ready': apply_ready,
            'restart_pending': self.restart_pending,
            'recovered_pending': self.recovered_pending,
            'pending_version': self.pending_version,
            'pending_banner_visible': bool(
                self.recovered_pending and apply_ready and not self.pending_banner_dismissed
            ),
            'silent_download_state': self.silent_download_state,
            'silent_download_done': int(self.silent_download_done),
            'silent_download_total': int(self.silent_download_total),
            'update_ready_in_session': bool(
                self.silent_download_state == 'ready' and apply_ready and not self.recovered_pending
            ),
            'large_update_available': bool(self.large_update_available and not self.restart_pending),
            'large_update_size': format_size(self.large_update_bytes) if self.large_update_bytes else '',
            'auto_restart_active': self.auto_restart_active,
            'restart_deferred': self.restart_deferred,
            'restart_remaining': self.restart_remaining,
            'operation_blockers': list(self.operation_blockers),
            'last_update_state': self.last_update_result.get('state', ''),
            'last_update_error_code': self.last_update_result.get('error_code', ''),
            'last_update_rolled_back': bool(self.last_update_result.get('rolled_back')),
            'error_code': str(self.update.get('error_code') or self.last_update_result.get('error_code') or ''),
            'qq_group': QQ_GROUP,
        }

    def restore_update_recovery(self, recovery):
        """Load a pending installer plan or the last bounded update failure."""
        recovery = recovery if isinstance(recovery, dict) else {}
        self.last_update_result = dict(recovery.get('last_result') or {})
        self.just_updated = dict(recovery.get('just_updated') or {})
        pending = recovery.get('pending')
        stale_pending_plan = None
        if isinstance(pending, dict):
            version = pending.get('version')
            plan = pending.get('plan')
            if (isinstance(version, str) and isinstance(plan, str)
                    and self._plan_target_is_newer(version)):
                self.update_plan = Path(plan)
                self.pending_version = version
                self.pending_notes = _bounded_text(pending.get('notes'))
                self.release = {
                    'version': version,
                    'available': True,
                    'update': None,
                    'notes': self.pending_notes,
                    'url': updater.RELEASES + '/tag/v' + version.removeprefix('v'),
                    'pending_plan': plan,
                }
                self.restart_pending = True
                self.recovered_pending = True
                self.pending_banner_dismissed = False
                self.auto_restart_active = False
                self.restart_deferred = False
                self.restart_remaining = None
                self.update.update(
                    update_open=False,
                    update_state='downloaded',
                    error_code='',
                    message=f'更新 {version} 已准备就绪；点击“立即重启并安装”即可完成更新。',
                    done=0,
                    total=0,
                )
                return True
            stale_pending_plan = plan if isinstance(plan, str) else None
        if stale_pending_plan is not None:
            self.invalidate_update_plan('更新计划已失效，请重新检查更新。', plan=stale_pending_plan)
        if self.last_update_result.get('state') == 'failed':
            code = (self.last_update_result.get('error_code')
                    or self.last_update_result.get('reason')
                    or classify_update_error(self.last_update_result.get('error')))
            rolled_back = bool(self.last_update_result.get('rolled_back'))
            version = str(self.last_update_result.get('version') or '')
            friendly = format_update_error(code, rolled_back=rolled_back, version=version)
            self.update.update(update_state='failed', error_code=code, message=friendly)
        elif self.just_updated.get('version'):
            ver = self.just_updated['version']
            self.update.update(update_state='current', error_code='', message=f'已成功更新至 v{ver}。')
        return False

    def acknowledge_just_updated(self, root=DATA_ROOT):
        if not getattr(self, 'just_updated', None):
            return False
        self.just_updated = {}
        path = effective_data_root(root).resolve() / 'cache/updates/last-result.json'
        data = _bounded_json(path, limit=_UPDATE_RECEIPT_LIMIT)
        if data.get('state') == 'passed' and not data.get('acknowledged'):
            data['acknowledged'] = True
            try:
                atomic_json(path, data)
            except OSError:
                pass
        return True

    def open_recovered_pending(self):
        if not self.restart_pending or not self.pending_version:
            return False
        if not appearance_state.reminder_due(self.pending_version, self.preferences):
            self.pending_banner_dismissed = True
            return False
        self.pending_banner_dismissed = False
        # Surface the non-blocking top banner on launch instead of popping a modal dialog.
        self.update['update_open'] = False
        return True

    def dismiss_pending_banner(self):
        self.pending_banner_dismissed = True

    def save(self, name, value, *, persist=None):
        validator = _SETTINGS_FIELD_SPECS.get(name) if isinstance(name, str) else None
        if validator is None:
            raise ValueError('未知的设置选项。')
        value = validator(self, value)
        if self.values.get(name) == value:
            return False
        if persist is not None:
            persist({name: value})
        elif name in _CONFIG:
            appearance_state.save_config_changes({name: value}, DATA_ROOT)
        else:
            appearance_state.save_appearance({name: value})
        self.values[name] = value
        return True

    def show_tour(self, *, mode='scenarios'):
        self.tour_step = 0
        self.tour_mode = 'tour' if mode == 'tour' else 'scenarios'
        self.tour_open = True
        self.whats_new_open = False

    def start_full_tour(self):
        self.tour_step = 0
        self.tour_mode = 'tour'
        self.tour_open = True

    def finish_tour(self, result):
        self.preferences = appearance_state.finish_tour(DATA_ROOT, result)
        self.tour_open = False

    def show_whats_new(self):
        self.whats_new_open = True

    def dismiss_whats_new(self, version):
        self.preferences = appearance_state.dismiss_whats_new(DATA_ROOT, version)
        self.whats_new_open = False

    def set_release(self, release, *, startup):
        release = updater.normalize_release(release)
        version = release.get('version')
        if version:
            updater.version_key(version)
        if self.update_plan is not None and (
                not self.restart_pending or not self._plan_target_is_newer()):
            self.invalidate_update_plan('更新计划已失效，请重新检查更新。')
        available = bool(version and release.get('available'))
        if (self.update_plan is not None and self.restart_pending and self.pending_version
                and (not available or version == self.pending_version)):
            self.release = {
                'version': self.pending_version,
                'available': True,
                'update': None,
                'notes': self.pending_notes,
                'url': updater.RELEASES + '/tag/v' + self.pending_version.removeprefix('v'),
                'pending_plan': str(self.update_plan) if self.update_plan else '',
            }
            self.update.update(
                update_state='downloaded',
                error_code='',
                update_open=(not startup or appearance_state.reminder_due(self.pending_version, self.preferences)),
                message=f'更新 {self.pending_version} 已下载并通过校验；确认后会重启安装。',
                done=0,
                total=0,
            )
            return
        if available and version != self.pending_version and self.update_plan is not None:
            self.invalidate_update_plan('')
        self.release = dict(release)
        if available and version != self.pending_version:
            self.pending_version = ''
            self.pending_notes = ''
            self.restart_pending = False
            self.recovered_pending = False
            self.pending_banner_dismissed = False
            self.silent_download_state = ''
            self.silent_download_done = 0
            self.silent_download_total = 0
            self.auto_restart_active = False
            self.restart_deferred = False
            self.restart_remaining = None
        elif not self.restart_pending:
            self.pending_version = ''
            self.pending_notes = ''
        # This separately shipped Quick trial uses the official Release page.
        # In-place installation requires a Quick-aware official launcher and update route.
        if not self.installed_quick_frontend():
            self.release['update'] = None
        dl_bytes = updater.update_download_bytes(self.release)
        self.large_update_available = bool(
            available and self.release.get('update') and dl_bytes >= updater.SILENT_UPDATE_MAX_BYTES
        )
        self.large_update_bytes = dl_bytes if self.large_update_available else 0
        will_silent_download = bool(
            startup and available and self.values.get('auto_download_updates', True)
            and updater.is_silent_download_eligible(self.release)
        )
        full_notice = str(self.release.get('full_package_notice') or '').strip()
        target_channel = str(self.release.get('channel') or 'stable')
        installed_channel = str(self.release.get('installed_channel') or updater.current_channel())
        requested_channel = str(self.release.get('requested_channel') or self.values.get('update_channel', 'stable'))
        awaiting_graduation = bool(self.release.get('awaiting_stable_graduation'))
        metadata_status = str(self.release.get('status') or '')
        if available:
            if target_channel == 'beta':
                heading = f'发现内测版 {version}'
            elif installed_channel == 'beta' and target_channel == 'stable':
                heading = f'发现正式版 {version}（升级后自动并轨回正式版）'
            else:
                heading = f'发现新版本 {version}'
            upd = self.release.get('update')
            if isinstance(upd, dict):
                kind_label = (
                    '（增量更新）' if upd.get('is_delta')
                    else '（含运行库增量补丁）' if upd.get('kind') == 'runtime_patch'
                    else ''
                )
                msg = f'{heading}{kind_label}。'
            elif metadata_status == 'signature_invalid':
                msg = format_update_error('signature_invalid')
            elif metadata_status == 'metadata_unavailable':
                msg = f'{heading}，但暂时无法读取更新清单（网络波动或下载源暂不可用）。请切换下载源或稍后重试。'
            elif metadata_status == 'metadata_invalid':
                msg = f'{heading}，但更新清单格式异常。请切换下载源后重新检查更新。'
            elif self.release.get('full_package_required') and full_notice:
                msg = f'{heading}（需要全量更新）：{full_notice}'
            else:
                msg = f'{heading}，请从发布页面获取适用的完整包。'
        elif awaiting_graduation:
            msg = '当前已安装内测版，已切换至正式版频道；待下一更高正式版发布后将自动并轨，不再推送后续内测版。'
        elif requested_channel == 'beta':
            msg = '当前已是最新内测版。'
        else:
            msg = '暂无可用更新。'
        next_error_code = (
            'signature_invalid' if metadata_status == 'signature_invalid'
            else 'network_error' if metadata_status == 'metadata_unavailable'
            else 'package_integrity_failed' if metadata_status == 'metadata_invalid'
            else ''
        )
        self.update.update(
            update_state='available' if available else 'current',
            error_code=next_error_code,
            update_open=available and not will_silent_download and not self.large_update_available and (
                not startup or appearance_state.reminder_due(version, self.preferences)
            ),
            message=msg,
            done=0, total=0,
        )

    def set_update_plan(self, plan, version):
        if not self._plan_target_is_newer(version):
            self.invalidate_update_plan(plan=plan)
            return False
        self.update_plan = Path(plan)
        self.pending_version = str(version or '')
        self.pending_notes = (_bounded_text(self.release.get('notes'))
                              if self.release.get('version') == self.pending_version else '')
        self.restart_pending = True
        self.large_update_available = False
        self.large_update_bytes = 0
        self.auto_restart_active = False
        self.restart_deferred = False
        self.restart_remaining = None
        self.update.update(update_state='downloaded', error_code='', message='下载完成，可重启安装更新。')
        return True

    def set_silent_update_plan(self, plan, version):
        if not self._plan_target_is_newer(version):
            self.invalidate_update_plan(plan=plan)
            return False
        self.update_plan = Path(plan)
        self.pending_version = str(version or '')
        self.pending_notes = (_bounded_text(self.release.get('notes'))
                              if self.release.get('version') == self.pending_version else '')
        self.restart_pending = True
        self.silent_download_state = 'ready'
        self.large_update_available = False
        self.large_update_bytes = 0
        self.auto_restart_active = False
        self.restart_deferred = False
        self.restart_remaining = None
        self.update.update(
            update_open=False,
            update_state='downloaded',
            error_code='',
            message=f'更新 {version} 已在后台静默下载并校验完成；下次启动将提示重启安装，也可立即在设置中安装。',
        )
        return True

    def begin_auto_restart(self):
        if not self.restart_pending or self.update_plan is None:
            return False
        if not self._plan_target_is_newer():
            self.invalidate_update_plan()
            return False
        self.auto_restart_active = True
        self.restart_deferred = False
        self.restart_remaining = 10
        self.update.update(
            update_state='downloaded',
            message='更新已校验，将在 10 秒后自动重启安装。',
        )
        return True

    def defer_auto_restart(self, reason=''):
        if not self.restart_pending or self.update_plan is None:
            return False
        self.auto_restart_active = False
        self.restart_deferred = True
        self.restart_remaining = None
        message = '自动安装已暂缓；更新文件会保留，可稍后手动重启安装。'
        if reason:
            message = reason + ' ' + message
        self.update.update(update_state='downloaded', message=message)
        return True

    def block_manual_restart(self, blockers):
        self.operation_blockers = tuple(blockers or ())
        self.update.update(
            update_state='downloaded',
            message='请等待' + '、'.join(self.operation_blockers) + '结束后再重启安装。',
        )

    def tick_auto_restart(self, blockers):
        blockers = tuple(blockers or ())
        self.operation_blockers = blockers
        if not self.auto_restart_active or not self.restart_pending or self.update_plan is None:
            return False
        if not self._plan_target_is_newer():
            self.invalidate_update_plan()
            return False
        if blockers:
            self.defer_auto_restart('当前操作已开始（' + '、'.join(blockers) + '），自动安装已暂缓。')
            return False
        if self.restart_remaining is None:
            self.restart_remaining = 10
        if self.restart_remaining > 0:
            current = self.restart_remaining
            self.restart_remaining -= 1
            self.update.update(
                update_state='downloaded',
                message=f'更新已校验，将在 {current} 秒后自动重启安装。',
            )
            return False
        self.auto_restart_active = False
        self.update.update(update_state='applying', message='正在重启并安装更新…')
        return True

    @staticmethod
    def installed_quick_frontend():
        from vwa.ui.quick_runtime import installed_for_program_update
        return installed_for_program_update(ROOT)

    def defer(self, seconds):
        self.update['update_open'] = False
        if self.release.get('version'):
            self.preferences = appearance_state.defer_reminder(DATA_ROOT, self.release['version'], seconds)


class ShellAccelerator:
    """Cache the GPU badge until settings, runtime or catalog change."""

    def __init__(self):
        self.invalidate()

    def invalidate(self):
        self._key = None
        self._value = None

    def get(self, state, support):
        key = (state.runtime, id(state.rows), support is not None)
        if self._key != key:
            self._value = self._probe(state, support)
            self._key = key
        return self._value

    def _probe(self, state, support):
        from vwa.app import gpu_backend
        if support is not None:
            gpu_pref = support.settings.get('gpu_backend', 'auto')
        else:
            try:
                gpu_pref = load_config(False).get('gpu_backend', 'auto')
            except (OSError, ValueError, TypeError):
                gpu_pref = 'auto'
        webgpu_ready = False
        if state.rows:
            webgpu_ready = any(
                isinstance(row, dict)
                and row.get('id') in ('duality_kara2', 'roformer_onnx')
                and row.get('status') == 'ready'
                for row in state.rows
            )
        else:
            try:
                from vwa.preparation import ort_webgpu_runtime
                webgpu_ready = bool(ort_webgpu_runtime.status().get('ready'))
            except (OSError, ValueError, TypeError, ImportError):
                webgpu_ready = False
        return gpu_backend.describe_shell_accelerator(
            gpu_pref,
            cuda_ready=(state.runtime == 'cuda'),
            webgpu_runtime_ready=webgpu_ready,
        )
