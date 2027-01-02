"""Qt UX hub for global MRU recent items and window-level smart file routing."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Property, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QKeySequence

from vwa.mixdown import audio_device_recovery as _audio_rec
from vwa.app.i18n import tr
from vwa.preparation.preparation_queue import PrepQueueStore
from vwa.state import ui_state as recent_items
from vwa.app import vwa_config
from vwa.app.vwa_paths import DATA_ROOT
from vwa.ui.quick_work import WorkerLane

_LOG = logging.getLogger(__name__)


_SHORTCUTS = {
    '全局': {
        'spotlight': ('搜索歌曲与操作', 'Ctrl+K'),
        'artifacts': ('显示或收起产物栏', 'Ctrl+B'),
        'sidebar_toggle': ('折叠或展开侧边栏', 'Ctrl+\\'),
        'focus_mode': ('专注画布模式', 'F11'),
        'help': ('查看快捷键', 'F1', 'Ctrl+/'),
        'nav_processing': ('去准备', 'Alt+1'),
        'nav_tuning': ('前往校对与快速调教', 'Alt+2'),
        'nav_chorus': ('去人声修音', 'Alt+3'),
        'nav_mixdown': ('去混音', 'Alt+4'),
        'nav_delivery': ('去交付', 'Alt+5'),
    },
    '校对与快速调教': {
        'tuning_open': ('打开虚拟歌手工程', 'Ctrl+O'),
        'tuning_save': ('保存虚拟歌手工程', 'Ctrl+S'),
        'tuning_export': ('导出虚拟歌手工程', 'Ctrl+E'),
        'tuning_lyrics': ('批量贴词', 'Ctrl+L'),
        'tuning_find': ('搜索歌词', 'Ctrl+F'),
        'tuning_undo': ('撤销', 'Ctrl+Z'),
        'tuning_redo': ('重做', 'Ctrl+Y', 'Ctrl+Shift+Z'),
        'tuning_delete': ('删除所选片段', 'Del'),
        'tuning_parameters': ('显示或隐藏参数轨', 'P'),
    },
    '人声修音': {
        'chorus_pitch': ('音高', 'Alt+Q'),
        'chorus_timing': ('节奏', 'Alt+W'),
        'chorus_gain': ('力度', 'Alt+E'),
        'chorus_export': ('导出修后分轨 WAV', 'Ctrl+E'),
        'chorus_save': ('保存修音工程', 'Ctrl+S'),
        'chorus_tool_1': ('选择第一个工具', '1'),
        'chorus_tool_2': ('选择第二个工具', '2'),
        'chorus_tool_3': ('选择第三个工具', '3'),
        'chorus_review': ('跳到下一处待核对', 'N'),
        'chorus_loop': ('开启或关闭循环试听', 'L'),
        'chorus_follow': ('跟随播放位置', 'F'),
        'chorus_play': ('播放或暂停', 'Space'),
        'chorus_find': ('搜索歌词', 'Ctrl+F'),
        'chorus_delete': ('删除所选修改', 'Del', 'Backspace'),
        'chorus_undo': ('撤销', 'Ctrl+Z'),
        'chorus_redo': ('重做', 'Ctrl+Y', 'Ctrl+Shift+Z'),
    },
    '混音': {
        'mix_eq': ('打开音色 EQ', 'Ctrl+1'),
        'mix_dynamics': ('打开响度平衡与去齿音', 'Ctrl+2'),
        'mix_reverb': ('打开混响空间', 'Ctrl+3'),
        'mix_alignment': ('打开节拍对齐', 'Ctrl+4'),
        'mix_play': ('播放或暂停', 'Space'),
        'mix_undo': ('撤销', 'Ctrl+Z'),
        'mix_export': ('导出混音 WAV', 'Ctrl+E'),
    },
}
_SHORTCUT_DEFAULTS = {key: list(row[1:]) for entries in _SHORTCUTS.values() for key, row in entries.items()}
_SHORTCUT_LABELS = {key: row[0] for entries in _SHORTCUTS.values() for key, row in entries.items()}
_SHORTCUT_GROUP = {key: group for group, entries in _SHORTCUTS.items() for key in entries}
_NAV_WITH_MIX_TABS = {'nav_processing', 'nav_tuning', 'nav_chorus', 'nav_mixdown'}
_RESERVED_SHORTCUTS = {'Esc', 'Tab', 'Shift+Tab', 'Backtab', 'Alt+F4'}


def _overlap(first, second):
    a, b = _SHORTCUT_GROUP[first], _SHORTCUT_GROUP[second]
    return a == b or '全局' in (a, b)


def _portable_key(value):
    if not isinstance(value, str) or not value or len(value) > 48:
        return ''
    seq = QKeySequence.fromString(value, QKeySequence.SequenceFormat.PortableText)
    if seq.count() != 1 or seq[0].key() == Qt.Key.Key_unknown:
        return ''
    return seq.toString(QKeySequence.SequenceFormat.PortableText)


def _to_local_path(value) -> str:
    if isinstance(value, QUrl):
        return value.toLocalFile() if value.isLocalFile() else ''
    from vwa.app.vwa_paths import strip_extended_prefix
    text = str(value or '').strip()
    if text.startswith('file://'):
        return strip_extended_prefix(QUrl(text).toLocalFile())
    return text


@dataclass(frozen=True)
class _DropRouteRule:
    target_id: str
    route: str
    dispatch: Callable[[Any, list[str], Any], None]
    recent_kind: str = ''
    guard_panel: str = ''
    check_dirty: bool = False
    dirty_toast: str = ''
    busy_toast: str = ''


def _import_chorus_audio_and_score(bridge: Any, audio_paths: list[str], score_path: str) -> None:
    chorus = bridge.chorus
    if not audio_paths:
        if score_path:
            from vwa.ui.quick_runtime import local_file_url
            chorus.importScore(local_file_url(score_path))
        return
    if score_path:
        pending = {'done': False}

        def _after_audio():
            if pending['done'] or getattr(chorus.worker, 'kind', ''):
                return
            pending['done'] = True
            try:
                chorus.worker.changed.disconnect(_after_audio)
            except (RuntimeError, TypeError):
                pass
            if not getattr(chorus, '_closed', False):
                from vwa.ui.quick_runtime import local_file_url
                chorus.importScore(local_file_url(score_path))

        chorus.worker.changed.connect(_after_audio)
    from vwa.ui.quick_runtime import local_file_url
    chorus.importAudio('vocal', [local_file_url(p) for p in audio_paths])


def _dispatch_chorus_audio(bridge: Any, clean: list[str], _first_url: Any) -> None:
    from vwa.ui.quick_runtime import local_file_url
    bridge.chorus.importAudio('vocal', [local_file_url(p) for p in clean])


def _dispatch_chorus_audio_and_score(bridge: Any, clean: list[str], _first_url: Any) -> None:
    audio_paths = [p for p in clean if Path(p).suffix.lower() in recent_items.AUDIO_EXTS]
    midi_paths = [p for p in clean if Path(p).suffix.lower() in recent_items.MIDI_EXTS]
    _import_chorus_audio_and_score(bridge, audio_paths, midi_paths[0] if midi_paths else '')


def _dispatch_chorus_score(bridge: Any, clean: list[str], _first_url: Any) -> None:
    from vwa.ui.quick_runtime import local_file_url
    midi_or_proj = next(
        (p for p in clean if Path(p).suffix.lower() in (recent_items.MIDI_EXTS | recent_items.VOCAL_PROJECT_EXTS)),
        clean[0],
    )
    bridge.chorus.importScore(local_file_url(midi_or_proj))


_CHORUS_BUSY_MSG = '修音工作台正在处理，请稍候再试'
_CHORUS_DIRTY_MSG = '修音工作台有未保存修改，请先保存或放弃后再打开其他工程'
_DROP_ROUTE_RULES: tuple[_DropRouteRule, ...] = (
    _DropRouteRule('style_import', 'tuning_workshop', lambda b, _c, u: b.tuning.styleBoard.importBoardStyle(u)),
    _DropRouteRule(
        'chorus_project', 'chorus', lambda b, _c, u: b.chorus.openProject(u, False),
        recent_kind='chorus', guard_panel='chorus', check_dirty=True,
        dirty_toast=_CHORUS_DIRTY_MSG, busy_toast=_CHORUS_BUSY_MSG,
    ),
    _DropRouteRule(
        'chorus_audio', 'chorus', _dispatch_chorus_audio,
        guard_panel='chorus', busy_toast=_CHORUS_BUSY_MSG,
    ),
    _DropRouteRule(
        'chorus_audio_and_score', 'chorus', _dispatch_chorus_audio_and_score,
        guard_panel='chorus', busy_toast=_CHORUS_BUSY_MSG,
    ),
    _DropRouteRule(
        'chorus_score', 'chorus', _dispatch_chorus_score,
        guard_panel='chorus', busy_toast=_CHORUS_BUSY_MSG,
    ),
    _DropRouteRule('tuning_project', 'tuning', lambda b, _c, u: b.tuning.chooseProject(u), recent_kind='tuning'),
    _DropRouteRule(
        'convert_project', 'project_convert', lambda b, _c, u: b.converter.loadSource(u),
        recent_kind='project_convert', guard_panel='converter', busy_toast='工程互转正在处理，请稍候再试',
    ),
    _DropRouteRule('prep_audio', 'processing', lambda b, c, _u: b.acceptPreparationFiles(c), recent_kind='preparation'),
    _DropRouteRule('mixdown_vocal', 'audio_mixdown', lambda b, _c, u: b.mixdown.chooseSource('vocal-1', u), recent_kind='mixdown'),
    _DropRouteRule('video_source', 'video_mixdown', lambda b, _c, u: b.delivery.pick('video_path', u), recent_kind='video'),
)
_DROP_ROUTE_BY_ID: dict[str, _DropRouteRule] = {rule.target_id: rule for rule in _DROP_ROUTE_RULES}


class QuickUxHub(QObject):
    recentChanged = Signal()
    audioDevicesChanged = Signal()
    prepQueueChanged = Signal()
    shortcutsChanged = Signal()
    shortcutRecordingChanged = Signal()

    def __init__(self, bridge, *, root: Path = DATA_ROOT):
        super().__init__(bridge)
        self._bridge = bridge
        self._root = Path(root).resolve()
        self._shortcut_overrides = {}
        self._shortcut_recording = False
        config, _ = vwa_config.load_validated_config(self._root)
        saved = config.get('keyboard_shortcuts', {})
        if isinstance(saved, dict):
            self._shortcut_overrides = {
                identity: key for identity, value in saved.items()
                if identity in _SHORTCUT_DEFAULTS and identity != 'help'
                and (key := _portable_key(value)) and key not in _RESERVED_SHORTCUTS
            }
            while invalid := [identity for identity, key in self._shortcut_overrides.items()
                              if self._shortcut_collision(identity, key)]:
                for identity in invalid:
                    self._shortcut_overrides.pop(identity)
        self._last_recorded: dict[str, str] = {}
        self._prep_queue = PrepQueueStore(self._root)
        self._was_prep_busy = False
        self._queue_running = False
        self._selected_audio_device = str(config.get('audio_output_device') or '')
        self._audio_devices_cache: list[dict] | None = None
        self._audio_devices_requested = False
        self._audio_devices_pending = False
        self._recent_cache: list[dict] | None = None
        self._recent_prune_requested = False
        self._device_lane = WorkerLane(self, 'ux-audio-devices')
        self._recent_lane = WorkerLane(self, 'ux-recent-items')
        if hasattr(self._bridge, 'activityChanged'):
            self._bridge.activityChanged.connect(self._watch_preparation_queue)
        for name in ('chorus', 'tuning', 'converter', 'mixdown'):
            if (panel := self._panel(name)) is not None:
                self.observe_panel(name, panel)

    @Slot(str, result=str)
    def text(self, label):
        return tr(label)

    @Property('QVariantMap', notify=shortcutsChanged)
    def shortcutKeys(self):
        return {identity: [self._shortcut_overrides[identity]] if identity in self._shortcut_overrides else keys
                for identity, keys in _SHORTCUT_DEFAULTS.items()}

    @Property('QVariantMap', notify=shortcutsChanged)
    def mixNavigationKeys(self):
        keys = self.shortcutKeys
        in_use = {key for identity in _SHORTCUTS['混音'] for key in keys[identity]}
        return {identity: [key for key in keys[identity] if key not in in_use] for identity in _NAV_WITH_MIX_TABS}

    @Property('QVariantList', notify=shortcutsChanged)
    def shortcutGroups(self):
        keys = self.shortcutKeys
        return [{'group': tr(group), 'items': [
            {'id': identity, 'desc': tr(entry[0]), 'keys': ' / '.join(keys[identity]), 'editable': identity != 'help'}
            for identity, entry in entries.items()]} for group, entries in _SHORTCUTS.items()]

    @Property(bool, notify=shortcutRecordingChanged)
    def shortcutRecording(self):
        return self._shortcut_recording

    @Slot(bool)
    def setShortcutRecording(self, enabled):
        if enabled != self._shortcut_recording:
            self._shortcut_recording = enabled
            self.shortcutRecordingChanged.emit()

    def _shortcut_collision(self, identity, key):
        return next((other for other, keys in self.shortcutKeys.items()
                     if other != identity and key in keys and _overlap(identity, other)), '')

    def _save_shortcuts(self, overrides):
        try:
            vwa_config.save_config_changes({'keyboard_shortcuts': overrides}, self._root)
        except (OSError, ValueError):
            return tr('快捷键未保存。请检查设置目录是否可写。')
        self._shortcut_overrides = overrides
        QTimer.singleShot(0, self.shortcutsChanged.emit)
        return ''

    @Slot(str, int, int, result=str)
    def recordShortcut(self, identity, key, modifiers):
        if key in (Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta, Qt.Key.Key_AltGr):
            return tr('请再按一个键完成组合。')
        combo = QKeySequence(key | modifiers).toString(QKeySequence.SequenceFormat.PortableText)
        combo = _portable_key(combo)
        if not combo or combo in _RESERVED_SHORTCUTS or identity not in _SHORTCUT_DEFAULTS or identity == 'help':
            return tr('这个按键组合不能分配，请换一个。')
        if collision := self._shortcut_collision(identity, combo):
            return tr('与“{0}”的快捷键冲突。', tr(_SHORTCUT_LABELS[collision]))
        changed = dict(self._shortcut_overrides)
        if [combo] == _SHORTCUT_DEFAULTS[identity]:
            changed.pop(identity, None)
        else:
            changed[identity] = combo
        return self._save_shortcuts(changed)

    @Slot(result=str)
    def resetShortcuts(self):
        return self._save_shortcuts({})

    def _panel(self, name):
        lookup = getattr(self._bridge, 'loaded_panel', None)
        return lookup(name) if lookup else getattr(self._bridge, '_' + name, None)

    def observe_panel(self, name, panel):
        if name == 'chorus':
            panel.changed.connect(self._watch_chorus)
        elif name == 'tuning':
            panel.changed.connect(self._watch_tuning)
        elif name == 'converter':
            panel.changed.connect(self._watch_converter)
        elif name == 'mixdown':
            panel.tracksChanged.connect(self._watch_mixdown)
            panel.viewChanged.connect(self._watch_mixdown_device)

    def _auto_record(self, slot_key: str, path: str, kind: str, title: str = '', fmt: str = ''):
        if os.environ.get('VWA_TESTING') == '1':
            return
        clean = str(path or '').strip()
        if not clean or self._last_recorded.get(slot_key) == clean:
            return
        if not Path(clean).is_file():
            return
        self._last_recorded[slot_key] = clean
        try:
            recent_items.record_recent(clean, kind, title=title, fmt=fmt, root=self._root)
            self.recentChanged.emit()
        except (OSError, ValueError) as exc:
            _LOG.debug('MRU auto-record skipped: %s', exc)

    def _watch_chorus(self):
        chorus = self._panel('chorus')
        path = getattr(chorus, '_path', None)
        if path:
            title = getattr(getattr(chorus, 'project', None), 'title', '')
            self._auto_record('chorus', str(path), 'chorus', title=str(title or ''), fmt='VWACHORUS')

    def _watch_tuning(self):
        tuning = self._panel('tuning')
        proj = getattr(tuning, 'project', None)
        raw = proj.project if proj is not None and hasattr(proj, 'project') else None
        if isinstance(raw, dict) and raw.get('path'):
            self._auto_record(
                'tuning',
                str(raw['path']),
                'tuning',
                title=Path(str(raw['path'])).stem,
                fmt=str(raw.get('format') or ''),
            )

    def _watch_converter(self):
        conv = self._panel('converter')
        info = getattr(conv, '_inspection', None)
        if isinstance(info, dict) and info.get('path'):
            self._auto_record(
                'converter',
                str(info['path']),
                'project_convert',
                title=Path(str(info['path'])).stem,
                fmt=str(info.get('formatShort') or info.get('format') or ''),
            )

    def _watch_mixdown(self):
        mixdown = self._panel('mixdown')
        state = getattr(mixdown, '_state', None)
        if state is None:
            return
        for row in state.tracks:
            if row.get('id') == 'vocal-1' and row.get('path'):
                self._auto_record('mixdown', str(row['path']), 'mixdown', title=Path(str(row['path'])).stem)
                break

    def _schedule_recent_prune(self):
        if self._recent_lane.is_closed or self._recent_lane.kind:
            return
        self._recent_prune_requested = True

        def work(_stop, _send):
            return recent_items.list_recent(root=self._root, prune_missing=True)

        def finish(rows, error):
            if error is None and isinstance(rows, list):
                changed = rows != self._recent_cache
                self._recent_cache = rows
                if changed:
                    self.recentChanged.emit()

        self._recent_lane.start('ux-recent-prune', work, finish)

    @Property('QVariantList', notify=recentChanged)
    def recentItems(self):
        if self._recent_cache is None:
            self._recent_cache = recent_items.list_recent(root=self._root, prune_missing=False)
        if not self._recent_prune_requested:
            self._schedule_recent_prune()
        return [
            {
                **row,
                'kindLabel': tr(row['kindLabel']),
            }
            for row in (self._recent_cache or ())
        ]

    @Slot(str, str)
    @Slot(str, str, str, str)
    def recordRecent(self, path, kind, title='', fmt=''):
        local = _to_local_path(path)
        if not local or not Path(local).is_file():
            return
        try:
            self._recent_cache = recent_items.record_recent(
                local, str(kind), title=str(title), fmt=str(fmt), root=self._root,
            )
            self.recentChanged.emit()
        except (OSError, ValueError) as exc:
            _LOG.debug('recordRecent skipped: %s', exc)

    @Slot()
    def clearRecentItems(self):
        recent_items.clear_recent(self._root)
        self._recent_cache = []
        self._last_recorded.clear()
        self.recentChanged.emit()
        self._bridge.pushToast('已清空最近使用记录', 'info')

    @Slot(str, str)
    def openRecentItem(self, path, kind):
        local = _to_local_path(path)
        if not local or not Path(local).is_file():
            self._bridge.pushToast('文件已不存在，已从最近列表中移除', 'warning')
            self._recent_prune_requested = False
            self._schedule_recent_prune()
            return
        from vwa.ui.quick_runtime import local_file_url
        url = local_file_url(local)
        k = str(kind or '').strip()
        if k == 'chorus':
            chorus = self._bridge.chorus
            if getattr(chorus, 'dirty', False):
                self._bridge.navigate('chorus')
                self._bridge.pushToast(tr('真人人声修音有未保存修改，请先保存或放弃后再打开其他工程'), 'warning')
                return
            if getattr(getattr(chorus, 'worker', None), 'kind', ''):
                self._bridge.navigate('chorus')
                self._bridge.pushToast(tr('真人人声修音正在处理，请稍候再试'), 'warning')
                return
            self._bridge.navigate('chorus', skip_song_apply=True)
            chorus.openProject(url, False)
        elif k == 'tuning':
            self._bridge.navigate('tuning', skip_song_apply=True)
            self._bridge.tuning.chooseProject(url)
        elif k == 'project_convert':
            conv = self._bridge.converter
            if getattr(getattr(conv, 'worker', None), 'kind', ''):
                self._bridge.navigate('project_convert')
                self._bridge.pushToast(tr('格式互转正在处理，请稍候再试'), 'warning')
                return
            self._bridge.navigate('project_convert', skip_song_apply=True)
            conv.loadSource(url)
        elif k == 'mixdown':
            self._bridge.navigate('audio_mixdown', skip_song_apply=True)
            self._bridge.mixdown.chooseSource('vocal-1', url)
        elif k == 'video':
            self._bridge.navigate('video_mixdown', skip_song_apply=True)
            self._bridge.delivery.pick('video_path', url)
        else:
            self._bridge.navigate('processing', skip_song_apply=True)
            self._bridge.chooseMusic(url)
        self._bridge.pushToast(tr('已打开：{0}', Path(local).name), 'info')

    @Slot('QVariantList', result='QVariantMap')
    def inspectDropUrls(self, urls):
        paths = [p for p in (_to_local_path(u) for u in (urls or ())) if p]
        if paths and all(Path(path).suffix.casefold() == '.vwastyle' for path in paths):
            return {'category': 'singing_style', 'paths': paths, 'primaryName': Path(paths[0]).name,
                    'targets': [{'id': 'style_import', 'label': tr('导入唱腔风格')}]}
        info = recent_items.classify_dropped_files(paths)
        show_chorus = bool((getattr(getattr(self._bridge, 'support', None), 'settings', None) or {}).get('show_chorus_workspace', True))
        if not show_chorus:
            filtered = [row for row in info.get('targets', ()) if not str(row.get('id', '')).startswith('chorus')]
            info['targets'] = filtered
            if info.get('defaultTarget') and not any(row['id'] == info['defaultTarget'] for row in filtered):
                info['defaultTarget'] = filtered[0]['id'] if filtered else ''
        preferred = {'processing': 'prep_audio', 'chorus': 'chorus_audio',
                     'audio_mixdown': 'mixdown_vocal', 'video_mixdown': 'video_source',
                     'publishing': 'video_source'}.get(getattr(self._bridge, 'route', ''))
        if info['category'] in ('audio', 'video') and any(row['id'] == preferred for row in info['targets']):
            info['defaultTarget'] = preferred
        return info

    def _import_chorus_audio_and_score(self, audio_paths: list[str], score_path: str):
        _import_chorus_audio_and_score(self._bridge, audio_paths, score_path)

    @Slot(str, 'QVariantList')
    def routeDroppedFiles(self, target_id, paths):
        clean = [p for p in (_to_local_path(v) for v in (paths or ())) if p and Path(p).is_file()]
        if not clean:
            return
        rule = _DROP_ROUTE_BY_ID.get(str(target_id or '').strip())
        if rule is None:
            return
        if rule.guard_panel:
            panel = getattr(self._bridge, rule.guard_panel)
            if rule.check_dirty and getattr(panel, 'dirty', False):
                self._bridge.navigate(rule.route)
                self._bridge.pushToast(rule.dirty_toast, 'warning')
                return
            if rule.busy_toast and getattr(getattr(panel, 'worker', None), 'kind', ''):
                self._bridge.navigate(rule.route)
                self._bridge.pushToast(rule.busy_toast, 'warning')
                return
        from vwa.ui.quick_runtime import local_file_url
        first_url = local_file_url(clean[0])
        self._bridge.navigate(rule.route, skip_song_apply=True)
        rule.dispatch(self._bridge, clean, first_url)
        if rule.recent_kind:
            self.recordRecent(clean[0], rule.recent_kind)
        self._bridge.pushToast(f'已导入：{Path(clean[0]).name}', 'success')

    # --- T3-M5: WASAPI device enumeration, hot-swap reconnect & multi-song prep queue ---

    def _watch_mixdown_device(self):
        if os.environ.get('VWA_TESTING') == '1':
            return
        mixdown = self._panel('mixdown')
        if mixdown is None or getattr(mixdown, '_closed', False):
            return
        player = getattr(mixdown, '_player', None)
        state = getattr(mixdown, '_state', None)
        if player is None or state is None:
            return
        if not getattr(player, 'failed', False):
            if getattr(player, 'ready', False) and hasattr(mixdown, '_reconnect_guard'):
                mixdown._reconnect_guard.reset()
            return
        msg = str(getattr(state, 'message', '') or '')
        schedule_fn = getattr(mixdown, 'schedule_device_reconnect', None)
        if callable(schedule_fn):
            was_playing = bool(getattr(player, 'play_intent', False))
            schedule_fn(
                msg,
                was_playing=was_playing,
                on_reconnected=lambda: self._bridge.pushToast('音频输出设备已变动，已自动切换并恢复试听', 'info'),
            )

    @Property('QVariantList', notify=audioDevicesChanged)
    def audioOutputDevices(self):
        if not self._audio_devices_requested:
            self._audio_devices_requested = True
            if self._audio_devices_cache is None:
                self._audio_devices_cache = []
            if os.environ.get('VWA_TESTING') != '1':
                self.refreshAudioDevices()
        return [
            {'index': -1, 'name': '', 'label': tr('跟随系统默认'), 'is_default': True},
            *[
                {
                    'index': int(row.get('index', idx)),
                    'name': str(row.get('name') or ''),
                    'label': str(row.get('name') or ''),
                    'is_default': bool(row.get('is_default', False)),
                }
                for idx, row in enumerate(self._audio_devices_cache or ())
                if row.get('name')
            ],
        ]

    @Property(str, notify=audioDevicesChanged)
    def selectedAudioOutputDevice(self) -> str:
        return self._selected_audio_device

    @Slot()
    def refreshAudioDevices(self):
        if self._device_lane.is_closed:
            return
        self._audio_devices_requested = True
        if self._device_lane.kind:
            self._audio_devices_pending = True
            return

        def work(_stop, _send):
            devices = _audio_rec.list_wasapi_devices(root=self._root)
            cfg, _ = vwa_config.load_validated_config(root=self._root, persist_migration=False)
            selected = str(cfg.get('audio_output_device') or '')
            return devices, selected

        def finish(result, error):
            if self._device_lane.is_closed:
                return
            if self._audio_devices_pending:
                self._audio_devices_pending = False
                self.refreshAudioDevices()
                return
            if error is None and result is not None:
                devices, selected = result
                self._audio_devices_cache = list(devices)
                self._selected_audio_device = selected
                self.audioDevicesChanged.emit()

        self._device_lane.start('ux-audio-devices', work, finish)

    @Slot(str)
    def selectAudioOutputDevice(self, device_name: str):
        clean = str(device_name or '').strip()
        if self._selected_audio_device == clean:
            return
        try:
            vwa_config.save_config_changes({'audio_output_device': clean}, self._root)
        except (OSError, ValueError):
            self._bridge.pushToast(tr('音频输出设备未能保存，请检查设置目录。'), 'warning')
            return
        self._selected_audio_device = clean
        self.audioDevicesChanged.emit()
        reset_audio = getattr(self._bridge, 'reset_audio_output_sessions', None)
        if callable(reset_audio):
            reset_audio()
        self._bridge.pushToast(tr('音频输出设备已更新'), 'success')

    @Property('QVariantList', notify=prepQueueChanged)
    def prepQueue(self):
        return self._prep_queue.list_items()

    @Slot('QVariant')
    def enqueuePreparation(self, path_or_url):
        local = _to_local_path(path_or_url)
        if not local or not Path(local).is_file():
            return
        try:
            item = self._prep_queue.enqueue(local)
        except (OSError, ValueError) as exc:
            self._bridge.pushToast(str(exc), 'warning')
            return
        self.prepQueueChanged.emit()
        self._bridge.pushToast(tr('已加入准备队列') + f'：{item["title"]}', 'info')

    @Slot(result=bool)
    def startPrepQueue(self):
        if self._bridge.workBusy:
            return False
        draft = getattr(getattr(self._bridge, 'state', None), 'draft', None)
        music_path = str(getattr(draft, 'music_path', '') or '').strip() if draft is not None else ''
        input_mode = str(draft.fields.get('input_mode', 'local') or 'local') if draft is not None else 'local'
        injecting = bool(getattr(draft, 'injecting', False)) if draft is not None else False
        voice_mode = str(getattr(draft, 'voice_mode', 'dual') or 'dual') if draft is not None else 'dual'
        task_state = str((getattr(self._bridge, 'preparationTask', None) or {}).get('state') or '')
        queued = self._prep_queue.list_items()
        if (input_mode == 'local' and not injecting and voice_mode != 'import'
                and music_path and Path(music_path).is_file() and task_state != 'done'):
            current_key = str(Path(music_path).resolve()).casefold()
            queued_keys = {str(Path(row.get('music_path') or '').resolve()).casefold()
                           for row in queued if row.get('music_path')}
            if current_key not in queued_keys and hasattr(self._bridge, 'startPreparation'):
                self._queue_running = bool(queued)
                self._bridge.startPreparation()
                return True
        self._queue_running = self._advance_preparation_queue()
        return self._queue_running

    @Slot(str)
    def removeQueuedPreparation(self, item_id: str):
        if self._prep_queue.remove(str(item_id)):
            QTimer.singleShot(0, self.prepQueueChanged.emit)

    @Slot(str, int)
    def moveQueuedPreparation(self, item_id: str, delta: int):
        if self._prep_queue.move(str(item_id), int(delta)):
            QTimer.singleShot(0, self.prepQueueChanged.emit)

    @Slot()
    def clearPrepQueue(self):
        if self._prep_queue.clear() > 0:
            QTimer.singleShot(0, self.prepQueueChanged.emit)
            self._bridge.pushToast(tr('已清空准备队列'), 'info')

    def _watch_preparation_queue(self):
        busy = bool(getattr(self._bridge, 'preparationBusy', False))
        finished = self._was_prep_busy and not busy
        self._was_prep_busy = busy
        if not finished or getattr(self._bridge, '_closed', False):
            return
        task_state = str(getattr(self._bridge, 'preparationTask', {}).get('state') or '')
        if not self._queue_running:
            return
        if task_state != 'done':
            if self._prep_queue.list_items():
                notice = '已安全暂停当前任务，批量队列已同步暂停' if task_state == 'paused' else '已取消当前任务，批量队列已暂停'
                self._bridge.pushToast(tr(notice), 'info')
            self._queue_running = False
            return
        self._queue_running = self._advance_preparation_queue()

    def _advance_preparation_queue(self) -> bool:
        if getattr(self._bridge, '_closed', False) or getattr(self._bridge, 'preparationBusy', False):
            return False
        skipped: list[str] = []
        while True:
            nxt = self._prep_queue.dequeue()
            if nxt is None:
                self.prepQueueChanged.emit()
                if skipped:
                    self._bridge.pushToast(tr('已跳过缺失的队列文件') + f'：{"、".join(skipped[:3])}', 'warning')
                return False
            music_path = str(nxt.get('music_path') or '')
            if music_path and Path(music_path).is_file():
                self.prepQueueChanged.emit()
                if skipped:
                    self._bridge.pushToast(tr('已跳过缺失的队列文件') + f'：{"、".join(skipped[:3])}', 'warning')
                opts = nxt.get('options') if isinstance(nxt.get('options'), dict) else {}
                if hasattr(self._bridge, 'setPreparationField'):
                    state_obj = getattr(self._bridge, 'state', None)
                    cur_draft = getattr(state_obj, 'draft', None)
                    if cur_draft is not None and getattr(cur_draft, 'injecting', False):
                        self._bridge.setPreparationField('preparation_mode', 'audio')
                    if cur_draft is not None and getattr(cur_draft, 'voice_mode', '') == 'import':
                        target_vm = opts.get('voice_mode') if opts.get('voice_mode') in ('dual', 'single') else 'dual'
                        self._bridge.setPreparationField('voice_mode', target_vm)
                    self._bridge.setPreparationField('input_mode', 'local')
                    self._bridge.setPreparationField('lyrics', str(opts.get('lyrics') or ''))
                    self._bridge.setPreparationField('backing_lyrics', str(opts.get('backing_lyrics') or ''))
                    if opts.get('language') in ('zh', 'ja', 'en', 'yue'):
                        self._bridge.setPreparationField('language', opts['language'])
                from vwa.ui.quick_runtime import local_file_url
                self._bridge.chooseMusic(local_file_url(music_path))
                if hasattr(self._bridge, 'startPreparation'):
                    self._bridge.startPreparation()
                return True
            skipped.append(str(nxt.get('fileName') or nxt.get('title') or Path(music_path).name))
