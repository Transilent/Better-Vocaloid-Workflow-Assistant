"""The single-song delivery workflow used by the Quick workspace."""
from os.path import normcase, normpath
from pathlib import Path
import re
import stat
from threading import Event
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication, QImage

from vwa.app.common import DATA_ROOT, extract_bv
from vwa.app.i18n import tr
from vwa.delivery import publication, pv_sections, pv_templates
from vwa.delivery.pv_still import probe_audio_clock
from vwa.delivery.pv_clip_slicer import CLIP_MODES, CLIP_SUSTAINS, ClipSliceConfig, ClipSource
from vwa.delivery.pv_sprite import SPRITE_PRESETS, SPRITE_STATES, SpriteConfig
from vwa.delivery.choreography_sources import SCORE_EXTENSIONS, build_song_choreography, score_candidates
from vwa.delivery.pv_pianoroll import PIANOROLL_LAYOUTS, PianoRollConfig
from vwa.delivery.pv_midivisualizer import detect_midivisualizer
from vwa.delivery.choreography_sources import cues_for_rendered_mix
from vwa.app.vwa_io import cached_file_hash, json_digest, replace_file, resilient_tempdir
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.state.project_state import read_project, resolve_paths, song_writes, update_project
from vwa.state.ui_state import VIDEO_EXTS
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, WorkerLane


from vwa.delivery import pv_lyrics as _pv_lyrics
VIDEO_EXTENSIONS = VIDEO_EXTS
AUDIO_EXTENSIONS = {'.wav', '.flac', '.mp3', '.m4a', '.aac', '.ogg'}
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.bmp'}
LYRIC_SOURCE_EXTENSIONS = _pv_lyrics.ALL_LYRIC_SOURCE_EXTENSIONS

_CLIP_PATHS = tuple(f'pv_clip_source_{i}' for i in range(1, 5))
_SPRITE_PATHS = tuple(f'pv_sprite_{state}_path' for state in SPRITE_STATES[:4])


_ROLL_PATHS = ('pv_pianoroll_score_path', 'pv_midivisualizer_path')
_PV_SWITCHES = ('pv_clip_enabled', 'pv_sprite_enabled', 'pv_pianoroll_enabled')


def _roll_config(view):
    return PianoRollConfig(layout=view['pv_pianoroll_layout'], show_f0=view['pv_pianoroll_show_f0'])


def _clip_sources(view):
    return [ClipSource(view[key]) for key in _CLIP_PATHS if view[key]]


def _clip_config(view):
    return ClipSliceConfig(mode=view['pv_clip_mode'], sustain_policy=view['pv_clip_sustain'],
                           flip_on_note=view['pv_clip_flip_on_note'])


def _sprite_config(view):
    return SpriteConfig(preset=view['pv_sprite_preset'], flip_on_note=view['pv_sprite_flip_on_note'],
                        bounce_enabled=view['pv_sprite_bounce_enabled'],
                        **{key.removeprefix('pv_sprite_'): view[key] for key in _SPRITE_PATHS})


def _files(project, groups):
    mix = project.get('mixdown', {}).get('last_export_path', '')
    source = project.get('source', {}).get('media_path', '')
    if not source or Path(source).suffix.lower() not in VIDEO_EXTENSIONS or not Path(source).is_file():
        source = ''
    audio = dict.fromkeys([mix])
    for group in groups:
        for row in group['files']:
            path = row['path']
            if Path(path).suffix.lower() in AUDIO_EXTENSIONS:
                audio[path] = None
            if not source and group['stage'] == 'source' and Path(path).suffix.lower() in VIDEO_EXTENSIONS:
                source = path
            if not mix and group['stage'] == 'mixdown' and Path(path).suffix.lower() == '.wav':
                mix = path
    return (mix, source,
            [{'value': path, 'label': Path(path).name} for path in audio if path and Path(path).is_file()])

def _file_stamp(path):
    try:
        info = Path(path).stat()
        if stat.S_ISREG(info.st_mode):
            return [info.st_size, info.st_mtime_ns]
    except (OSError, ValueError):
        pass
    return None


def _path_key(path):
    return normcase(normpath(strip_extended_prefix(path))) if path else ''


def _digest(path):
    return cached_file_hash(path) if path and Path(path).is_file() else ''


def _stamp_token(path):
    if not path:
        return ''
    stamp = _file_stamp(path)
    return f'{_path_key(path)}:{stamp[0]}:{stamp[1]}' if stamp is not None else ''


def _pv_inputs(mode, draft, *, use_hash=True):
    from vwa.delivery.jizura_studio import JIZURA_SPEC
    from vwa.state.project_state import STAGES

    token = _digest if use_hash else _stamp_token
    values = {**STAGES['delivery'], **draft}
    options = ['pv_aspect']
    if mode == 'still':
        options.extend(('pv_still_subtitles', 'pv_still_zoom', 'pv_still_spectrum', 'pv_template',
                        'pv_lyric_style', 'pv_audio_visual', 'pv_range_mode', 'pv_range_start_frame',
                        'pv_range_end_frame'))
    elif mode == 'jizura':
        options.extend(('pv_jizura_use_cover', 'pv_director_enabled', 'pv_flash_enabled',
                        'pv_jizura_restore_mode'))
    else:
        options = ['offset_ms']
    preset = {key: values[key] for key in options}
    if mode == 'still' and values['pv_clip_enabled']:
        preset.update(clip_mode=values['pv_clip_mode'], sustain=values['pv_clip_sustain'],
                      flip_on_note=values['pv_clip_flip_on_note'],
                      clip_files={key: token(values[key]) for key in _CLIP_PATHS})
    else:
        if mode == 'still' and values['pv_pianoroll_enabled']:
            roll_engine = values.get('pv_pianoroll_engine') or 'builtin'
            preset.update(pianoroll_engine=roll_engine,
                          pianoroll_layout=values['pv_pianoroll_layout'], show_f0=values['pv_pianoroll_show_f0'],
                          score_sha256=token(values['pv_pianoroll_score_path'] or values.get('pianoroll_score')),
                          pitch_sha256=token(values.get('pianoroll_pitch')) if values['pv_pianoroll_show_f0'] else '')
            if roll_engine == 'midivisualizer':
                preset['midivisualizer_path'] = values.get('pv_midivisualizer_path', '')
        if mode == 'still' and values['pv_sprite_enabled']:
            preset.update(sprite_preset=values['pv_sprite_preset'], flip_on_note=values['pv_sprite_flip_on_note'],
                          bounce_enabled=values['pv_sprite_bounce_enabled'],
                          sprite_images={key: token(values[key]) for key in _SPRITE_PATHS})
    if mode != 'remux':
        preset['translation_sha256'] = token(values['pv_translation_path'])
    lyrics = values['pv_lyrics_path'] or values['pv_auto_lyrics_path']
    # Decouple publishing cover_path from Still PV provenance so changing cover never marks Still PV stale.
    image = values['pv_still_image'] if mode == 'still' else (values['pv_still_image'] or values['cover_path'])
    if mode == 'still' and values['pv_clip_enabled']:
        image = ''
    if mode == 'still' and not values['pv_still_subtitles']:
        lyrics = values['pv_lyrics_path'] if values['pv_clip_enabled'] else ''
    if mode == 'jizura' and not values['pv_jizura_use_cover']:
        image = ''
    if mode == 'remux':
        lyrics = image = ''
    choreography = values.get('choreography_path', '') if mode != 'remux' else ''
    return dict(mode=mode, mix_sha256=token(values['mix_audio_path']),
                lyrics_sha256=token(lyrics), image_sha256=token(image),
                choreography_sha256=token(choreography),
                preset_sha256=json_digest(preset),
                renderer_version=values.get('jizura_version') or JIZURA_SPEC['version'] if mode == 'jizura' else '1',
                lyrics_path=lyrics, choreography_path=choreography)


def _pv_provenance(path, mode, draft=None, *, inputs=None):
    stamps = _pv_inputs(mode, draft, use_hash=False) if draft is not None else None
    receipt = {**(inputs or _pv_inputs(mode, draft or {})), 'format': 3,
               'output_path': path, 'output_sha256': _digest(path), 'output_stamp': _file_stamp(path)}
    if stamps is not None:
        receipt['input_stamps'] = stamps
    return receipt


def _export_provenance(path, video, audio, offset_ms, inputs):
    draft = dict(mix_audio_path=audio, offset_ms=offset_ms)
    receipt = _pv_provenance(path, 'remux', draft)
    return dict(receipt, video_path=video, video_sha256=_digest(video), mix_audio_path=audio,
                offset_ms=offset_ms, video_stamp=inputs[0], mix_stamp=inputs[1])


class _SubtitleError(ValueError):
    """Surface a localized subtitle failure through the delivery worker."""


def _export_status(draft, *, use_hash=True):
    output = draft['last_mp4_path']
    if not output:
        return 'none'
    receipt = draft.get('export_provenance')
    if not isinstance(receipt, dict):
        return 'unknown'
    if receipt.get('format') == 3:
        mode = receipt.get('mode')
        if mode not in ('remux', 'still', 'jizura') or _path_key(receipt.get('output_path')) != _path_key(output):
            return 'unknown'
        try:
            old_out, now_out = receipt.get('output_stamp'), _file_stamp(output)
            if now_out is None:
                return 'stale'
            if isinstance(old_out, list) and len(old_out) == 2 and old_out != now_out:
                return 'stale'
            if not use_hash:
                # UI-thread fast path: rely exclusively on (size, mtime_ns) stamps and paths, never full file_hash.
                saved_stamps = receipt.get('input_stamps')
                if isinstance(saved_stamps, dict):
                    current_stamps = _pv_inputs(mode, draft, use_hash=False)
                    if any(saved_stamps.get(k) != v for k, v in current_stamps.items() if not k.endswith('_path')):
                        return 'stale'
                if mode == 'remux':
                    if (any(_path_key(receipt.get(key)) != _path_key(draft.get(key))
                            for key in ('video_path', 'mix_audio_path'))
                            or receipt.get('offset_ms') != draft.get('offset_ms')):
                        return 'stale'
                    for field, stamp_key in (('video_path', 'video_stamp'), ('mix_audio_path', 'mix_stamp')):
                        old, now = receipt.get(stamp_key), _file_stamp(draft.get(field))
                        if isinstance(old, list) and len(old) == 2 and old != now:
                            return 'stale'
                return 'current'
            if not receipt.get('output_sha256') or _digest(output) != receipt['output_sha256']:
                return 'stale'
            current = _pv_inputs(mode, draft, use_hash=True)
            if any(receipt.get(k) != v for k, v in current.items() if not k.endswith('_path')):
                return 'stale'
            if mode == 'remux' and _digest(draft.get('video_path')) != receipt.get('video_sha256'):
                return 'stale'
            return 'current'
        except (OSError, ValueError):
            return 'unknown'
    if receipt.get('format') == 2 and receipt.get('mode') in ('still', 'jizura'):
        if _path_key(receipt.get('output_path')) != _path_key(output):
            return 'unknown'
        old, now = receipt.get('output_stamp'), _file_stamp(output)
        if not isinstance(old, list) or len(old) != 2 or any(type(v) is not int for v in old) or now is None:
            return 'unknown'
        return 'current' if old == now else 'stale'
    if receipt.get('format') != 1:
        return 'unknown'
    if any(not isinstance(receipt.get(key), str) or not receipt[key]
           for key in ('output_path', 'video_path', 'mix_audio_path')) or type(receipt.get('offset_ms')) is not int:
        return 'unknown'
    if _path_key(receipt['output_path']) != _path_key(output):
        return 'unknown'
    # A different selection is definitively stale. Avoid hashing large media
    # in a GUI binding; size and nanosecond mtime detect ordinary replacement.
    if (any(_path_key(receipt[key]) != _path_key(draft[key]) for key in ('video_path', 'mix_audio_path'))
            or receipt['offset_ms'] != draft['offset_ms']):
        return 'stale'
    verified = True
    for field, stamp_key in (('video_path', 'video_stamp'), ('mix_audio_path', 'mix_stamp'),
                             ('last_mp4_path', 'output_stamp')):
        old, now = receipt.get(stamp_key), _file_stamp(draft[field])
        if not isinstance(old, list) or len(old) != 2 or any(type(v) is not int for v in old) or now is None:
            verified = False
        elif old != now:
            return 'stale'
    return 'current' if verified else 'unknown'


def _range(view):
    if view.get('pv_range_mode', 'full') == 'full':
        return None, None
    return view['pv_range_start_frame'], view['pv_range_end_frame']


def _translations(view, job):
    path = view.get('pv_translation_path')
    if not path:
        return []
    return cues_for_rendered_mix(job, view['mix_audio_path'], _pv_lyrics.load_timed_cues(path))


class QuickDelivery(QObject):
    changed = Signal()

    def __init__(self, bridge, worker):
        super().__init__(bridge)
        self.bridge, self.worker = bridge, worker
        self._handoff_worker = WorkerLane(self, 'vwa-delivery-handoff')
        self._adapter = {}
        self._has_score = False
        self._roll_score = ''
        self._visualizer = False
        self._visualizer_path = ''
        self._mix_clock = ('', None)
        self._pv_frame = self._pv_clip = ''
        self._probe_worker = WorkerLane(self, 'vwa-delivery-probe')
        self.job = ''
        self.draft, self.pending, self.info = {}, {}, {}
        self._clips = []
        self._timing = ""
        self.audio_options = []
        self._suggested_offset = self._preview_input = None
        self.prepared_bv = ""
        self._reference_edited = False
        self.default_mix = self.prepared_video = self.message = self.cover_preview = self._probed = ''
        self._frame_probed = ''
        self._frame_info = {}
        self._probe_error = ''
        self._frame_error = ''
        self.lyric_sources = []
        self._jizura_server = None
        self._jizura_cues = 0
        self._jizura_inputs_by_session = {}
        self._jizura_ready_cache = None
        self._async_flush = None
        self._save = QTimer(self, singleShot=True, interval=240)
        self._save.timeout.connect(self.flush)
        bridge.songs.changed.connect(self._reload)
        worker.changed.connect(self.changed)
        self._probe_worker.changed.connect(self.changed)
        self._reload()

    def _probe_handoff(self):
        from vwa.delivery.handoff_jianying import jianying_adapter_status
        audio = self.draft.get('mix_audio_path') or self.default_mix
        handoff = self.draft.get('delivery_task') == 'handoff'
        if self._handoff_worker.kind or not (handoff or self.draft.get('pv_pianoroll_enabled')):
            return

        job, source = self.job, self.draft.get('pv_lyrics_path')
        chosen = self.draft.get('pv_pianoroll_score_path')
        root = Path(job) if job else Path(audio or chosen).parent if audio or chosen else None

        def work(stop, send):
            score = Path(chosen) if chosen else next(score_candidates(root.resolve() if root else None, source), None)
            vis = detect_midivisualizer()
            return (jianying_adapter_status() if handoff else {}, probe_audio_clock(Path(audio)) if audio else None,
                    str(score) if score and score.is_file() else '',
                    bool(vis.get('available')), str(vis.get('path') or ''))

        def finish(result, error):
            if (job != self.job or source != self.draft.get('pv_lyrics_path')
                    or audio != (self.draft.get('mix_audio_path') or self.default_mix)
                    or chosen != self.draft.get('pv_pianoroll_score_path')
                    or handoff != (self.draft.get('delivery_task') == 'handoff')):
                QTimer.singleShot(0, self._probe_handoff)
            elif not error:
                self._adapter, clock, self._roll_score, self._visualizer, self._visualizer_path = result
                self._has_score = bool(self._roll_score)
                self._mix_clock = audio, clock
                self.changed.emit()

        self._handoff_worker.start('handoff-probe', work, finish)

    @Property('QVariantMap', notify=changed)
    def view(self):
        from vwa.delivery.handoff_alpha import estimate_alpha_overlay_bytes
        from vwa.state.project_state import STAGES
        from vwa.delivery import jizura_studio
        draft = {**STAGES['delivery'], **self.draft}
        if self.job:
            draft['choreography_path'] = str(Path(self.job) / 'delivery' / 'choreography.json')
        draft['mix_audio_path'] = draft['mix_audio_path'] or self.default_mix
        score = draft['pv_pianoroll_score_path'] or self._roll_score
        root = self.job or (Path(draft['mix_audio_path'] or score).parent if draft['mix_audio_path'] or score else None)
        pitch = Path(root) / 'midi/lead/lead.pitch.npz' if root else None
        draft['pianoroll_score'] = score
        draft['pianoroll_pitch'] = str(pitch) if pitch else ''
        draft.setdefault('pv_pianoroll_engine', 'builtin')
        if draft['pv_pianoroll_engine'] not in ('builtin', 'midivisualizer'):
            draft['pv_pianoroll_engine'] = 'builtin'
        draft['pianoroll_ready'] = bool((score and Path(score).is_file()) or (
            not draft['pv_pianoroll_score_path'] and draft['mix_audio_path'] and draft['pv_pianoroll_show_f0']
            and pitch and pitch.is_file()))
        configured_vis = str(draft.get('pv_midivisualizer_path') or '')
        effective_vis = (configured_vis if configured_vis and Path(configured_vis).is_file()
                         else self._visualizer_path)
        draft['midivisualizer_effective_path'] = effective_vis
        draft['midivisualizer_available'] = bool(effective_vis) or self._visualizer
        draft['sprite_ready'] = bool(draft['pv_sprite_closed_path'] and Path(draft['pv_sprite_closed_path']).is_file())
        clips = _clip_sources(draft)
        draft['clip_ready'] = bool(clips) and all(Path(s.path).is_file() for s in clips)
        if draft['pv_clip_mode'] == 'vocal_switch':
            draft['clip_ready'] = draft['clip_ready'] and bool(draft['pv_clip_source_1'] and draft['pv_clip_source_2'])
        estimate = 0
        audio, clock = self._mix_clock
        if clock and audio == draft['mix_audio_path']:
            start, end = _range(draft)
            duration = ((end or clock[1]) - (start or 0)) / clock[0]
            if duration > 0:
                estimate = estimate_alpha_overlay_bytes(duration, draft['handoff_alpha_preset'],
                                                        draft['handoff_alpha_fps'])
                estimate *= (1 + int(draft['sprite_ready'] and draft['handoff_include_sprite_overlay'])
                             + int(draft['pianoroll_ready'] and draft['handoff_include_pianoroll_overlay']))
        media = (draft['video_path'], draft['mix_audio_path'], draft['offset_ms'])
        suggestion = self._suggested_offset
        if self._jizura_ready_cache is None:
            self._jizura_ready_cache = jizura_studio.jizura_status()
        j_stat = self._jizura_ready_cache
        draft['jizura_version'] = j_stat.get('version')
        export_status = _export_status(draft, use_hash=False)
        stale = export_status == 'stale'
        blocker = publication.pack_blocker(draft)
        pack_warnings = [tr(w) for w in publication.pack_warnings(draft)]
        frame_source = self._frame_source(draft)
        frame_info = self._frame_info if (frame_source and _path_key(frame_source) == _path_key(self._frame_probed)) else self.info
        pv_proj = Path(self.job) / 'delivery' / 'pv.jizura.json' if self.job else None
        effective_still_img = draft['pv_still_image'] or draft.get('cover_path', '')
        effective_lyrics = draft['pv_lyrics_path'] or draft['pv_auto_lyrics_path']
        return {**draft, 'audio_options': self.audio_options, 'prepared_video': self.prepared_video,
                'video_info': self.info, 'frame_video_info': frame_info, 'frame_source_video': frame_source,
                'cover_preview': self.cover_preview, 'message': self.message,
                'busy': bool(self.worker.kind), 'job': self.job,
                'probing': bool(self._probe_worker.kind),
                'video_probe_error': self._probe_error,
                'frame_error': self._frame_error,
                'pack_blocker': tr(blocker) if blocker else '',
                'pack_warnings': pack_warnings,
                'pack_warning_text': '\n'.join(pack_warnings),
                'suggested_offset_ms': suggestion[1] if suggestion and suggestion[0] == media[:2] else None,
                'suggested_offset_low_confidence': bool(suggestion and suggestion[0] == media[:2] and len(suggestion) > 2 and not suggestion[2]),
                'preview_ready': self._preview_input == media,
                'export_stale': stale, 'export_status': export_status,
                'reference_bv': draft['reference_bv'] if self._reference_edited else draft['reference_bv'] or self.prepared_bv,
                'has_output_folder': self._best_folder() is not None,
                'title_limit': publication.DELIVERY_TITLE_LIMITS.get(draft['platform'], 80),
                'jizura_ready': bool(j_stat.get('ready')),
                'jizura_version': str(j_stat.get('version') or j_stat.get('expected_version') or ''),
                'pv_recommended_clips': self._clips, 'pv_timing_level': self._timing,
                'pv_lyric_options': self.lyric_sources,
                'pv_preview_image': self._pv_frame, 'pv_preview_clip': self._pv_clip,
                'handoff_has_score': self._has_score,
                'handoff_jianying_available': bool(self._adapter.get('available')),
                'handoff_jianying_reason': '' if self._adapter.get('available') else tr('尚未安装剪映草稿导出组件，点击下方按钮可一键下载（约 12.6 MB）。'),
                'handoff_alpha_estimate_mb': max(1, round(estimate / 1e6)) if estimate else 0,
                'pv_effective_lyrics': effective_lyrics,
                'pv_effective_still_image': effective_still_img,
                'pv_jizura_cues': self._jizura_cues,
                'pv_jizura_has_ae': bool(pv_proj and pv_proj.with_name('jizura-ae.json').is_file()),
                'pv_jizura_has_project': bool(pv_proj and pv_proj.is_file()),
                'pv_jizura_running': self._jizura_server is not None}

    def _reload(self):
        song = self.bridge.songs.current
        job = song.get('id', '')
        if job != self.job:
            self.flush()
            self.job = job
            self._has_score = False
            self._roll_score = ''
            self._reference_edited = False
            self._jizura_cues = 0
            self._pv_frame = self._pv_clip = ''
            self._clips = []
            self._timing = ""
            self.draft, self.info = {}, {}
            self._frame_info = {}
            self.message = self.cover_preview = self._probed = self._frame_probed = ''
            self._probe_error = ''
            self._suggested_offset = self._preview_input = None
        try:
            project = resolve_paths(job, read_project(job)) if job else {}
            self.draft = {**self.draft, **project.get('delivery', {}), **self.pending}
            self.default_mix, self.prepared_video, self.audio_options = _files(project, self.bridge.songs.files)
            from vwa.delivery import pv_lyrics
            self.lyric_sources = [
                {'value': row['path'], 'label': row['label']}
                for row in pv_lyrics.discover_song_lyric_sources(job)
            ]
            candidates = [row['value'] for row in self.lyric_sources]
            previous = self.draft.get('pv_auto_lyrics_path')
            self.draft['pv_auto_lyrics_path'] = previous if previous in candidates else next(iter(candidates), '')
            self._jizura_ready_cache = None
            self.prepared_bv = ''
            source = project.get('source', {}).get('origin_ref', '')
            try:
                self.prepared_bv = extract_bv(str(source or ''))
            except ValueError:
                cached = publication.cached_source_info(job) if job else {}
                self.prepared_bv = cached.get('bvid') or ''
            if self.prepared_video and not self.draft.get('video_path'):
                self.draft['video_path'] = self.prepared_video
        except (OSError, ValueError):
            self.message = tr('无法读取这首歌的交付资料，请检查工程目录。')
        self._probe_handoff()
        self.changed.emit()
        if self.bridge.route in ('video_mixdown', 'publishing'):
            QTimer.singleShot(0, self.inspect)

    @Slot()
    def clearProject(self):
        """Release idle delivery references when the bound song is deleted."""
        if self.worker.kind:
            return
        self._save.stop()
        self._pv_frame = self._pv_clip = ''
        self._probe_worker.cancel()
        self._roll_score = ''
        self._has_score = False
        if self._jizura_server is not None:
            self._jizura_server.close()
            self._jizura_server = None
            self._jizura_cues = 0
        self.job = ''
        self.draft, self.pending, self.info = {}, {}, {}
        self._frame_info = {}
        self._clips = []
        self._timing = ""
        self.audio_options = []
        self._suggested_offset = self._preview_input = None
        self.prepared_bv = ''
        self._reference_edited = False
        self.default_mix = self.prepared_video = self.message = self.cover_preview = self._probed = self._frame_probed = ''
        self._probe_error = ''
        self._frame_error = ''
        self.lyric_sources = []
        self.changed.emit()

    @Slot(result=bool)
    def flush(self):
        self._save.stop()
        record = self._async_flush
        if record is not None and not record['done'].is_set():
            if (record['lane'] is not None and record['lane'].is_closed
                    and not record['started'].is_set()):
                # The flush lane was force-closed before the worker ran: reclaim it.
                self.pending = {**record['pending'], **self.pending}
                self._async_flush = None
            elif not record['done'].wait(2.0):
                # The worker is still writing; do not race it from the UI thread.
                if self.pending and self.job:
                    self._save.start()
                return False
        if record is not None:
            if record['job'] == self.job:
                # Include the async snapshot so a worker failure cannot leave those
                # keys unwritten; newer pending edits win on overlapping keys.
                self.pending = {**record['pending'], **self.pending}
                record['synced'] = True
            if self._async_flush is record:
                self._async_flush = None
        if self.job and self.pending:
            try:
                update_project(self.job, {'delivery': self.pending})
            except (OSError, ValueError):
                self.bridge.pushToast(tr('交付资料未能保存，请检查工程目录是否可写。'), 'warning')
                return False
        self.pending = {}
        return True

    def flush_async(self, lane):
        """Persist the pending delivery patch on *lane*, off the navigation click frame.

        The patch is snapshotted and cleared before the worker writes, so the debounce
        timer and :meth:`flush` never race a second write of the same keys. The commit
        runs on the UI thread and only drops keys still equal to the snapshot; newer
        edits or a different song keep their own pending state.
        """
        if lane.kind or not self.job or not self.pending:
            return False
        self._save.stop()
        job, pending = self.job, dict(self.pending)
        self.pending = {}
        started = Event()
        done = Event()
        record = {'job': job, 'pending': pending, 'started': started, 'done': done, 'lane': lane}
        self._async_flush = record

        def work(_stop, _send):
            started.set()
            try:
                update_project(job, {'delivery': pending})
            finally:
                done.set()

        def restore():
            if self.job == job:
                self.pending = {**pending, **self.pending}
                if self.pending:
                    self._save.start()
            else:
                try:
                    update_project(job, {'delivery': pending})
                except (OSError, ValueError):
                    pass

        def finish(_value, error):
            if self._async_flush is record:
                self._async_flush = None
            if error is not None:
                if not isinstance(error, InterruptedError):
                    self.bridge.pushToast('交付资料未能保存，请检查工程目录是否可写。', 'warning')
                if not record.get('synced'):
                    restore()
                return
            for key, value in pending.items():
                if self.pending.get(key) == value:
                    self.pending.pop(key, None)
            if self.pending and self.job:
                self._save.start()

        if lane.start('delivery-flush', work, finish):
            return True
        done.set()
        self._async_flush = None
        restore()
        return False

    def _change(self, **values):
        values = {key: value for key, value in values.items() if self.draft.get(key) != value}
        if not values:
            return
        if 'mix_audio_path' in values or ('pv_pianoroll_score_path' in values and not (
                self.draft.get('mix_audio_path') or self.default_mix)):
            values.update(pv_range_mode='full', pv_range_start_frame=0, pv_range_end_frame=None)
        if 'mix_audio_path' in values or 'pv_lyrics_path' in values:
            self._clips = []
            self._timing = ''
        if any(key.startswith('pv_') or key in ('mix_audio_path', 'cover_path') for key in values):
            self._pv_frame = self._pv_clip = ''
        self.draft.update(values)
        if values.keys() & {'delivery_task', 'mix_audio_path', 'pv_lyrics_path',
                            'pv_pianoroll_score_path', 'pv_pianoroll_enabled'}:
            self._roll_score = ''
            self._has_score = False
            self._probe_handoff()
        self.pending.update(values)
        if self.job:
            self._save.start()
        self.changed.emit()

    @Slot(str, 'QVariant')
    def edit(self, key, value):
        if key == 'platform' and value in publication.DELIVERY_TITLE_LIMITS:
            self._change(platform=value)
        elif key == 'reference_bv':
            self._reference_edited = True
            self._change(reference_bv=str(value).strip())
        elif key in ('title', 'description'):
            self._change(**{key: str(value)})
        elif key == 'tags':
            if isinstance(value, str):
                raw_tags = re.split(r'[,，、;；\s]+', value)
            elif isinstance(value, (list, tuple)):
                raw_tags = value
            else:
                return
            tags = [str(tag).strip().lstrip('#').strip() for tag in raw_tags]
            self._change(tags=list(dict.fromkeys(filter(None, tags))))
        elif key == 'offset_ms':
            try:
                offset = round(float(value))
            except (ValueError, TypeError, OverflowError):
                return
            self._change(offset_ms=max(-3600000, min(3600000, offset)))
        elif key == 'ai_declaration':
            self._change(ai_declaration=bool(value))
        elif key == 'delivery_task' and value in ('render', 'handoff'):
            self._change(delivery_task=value)
        elif key == 'pv_template' and value in pv_templates.PV_TEMPLATES:
            config = pv_templates.resolve_template_config(value)
            self._change(pv_template=value, pv_aspect=config['aspect'], pv_lyric_style=config['lyric_style'])
        elif key == 'pv_lyric_style' and value in pv_templates.LYRIC_STYLES:
            self._change(pv_lyric_style=value)
        elif key == 'pv_audio_visual' and value in pv_templates.AUDIO_VISUAL_MODES:
            self._change(pv_audio_visual=value, pv_still_spectrum=value != 'none')
        elif key == 'pv_sprite_preset' and value in SPRITE_PRESETS:
            self._change(pv_sprite_preset=value)
        elif key == 'pv_clip_mode' and value in CLIP_MODES:
            self._change(pv_clip_mode=value)
        elif key == 'pv_clip_sustain' and value in CLIP_SUSTAINS:
            self._change(pv_clip_sustain=value)
        elif key == 'pv_pianoroll_layout' and value in PIANOROLL_LAYOUTS:
            self._change(pv_pianoroll_layout=value)
        elif key == 'pv_pianoroll_engine' and value in ('builtin', 'midivisualizer'):
            self._change(pv_pianoroll_engine=value)
        elif key == 'pv_clip_enabled' and value:
            self._change(pv_clip_enabled=True, pv_sprite_enabled=False, pv_pianoroll_enabled=False)
        elif key in ('pv_sprite_enabled', 'pv_pianoroll_enabled') and value:
            self._change(**{key: True, 'pv_clip_enabled': False})
        elif key == 'last_mp4_path' and not value:
            self._frame_info = {}
            self._frame_probed = ''
            self._change(last_mp4_path='', export_provenance=None)
        elif key == 'cover_path' and not value:
            self.cover_preview = ''
            self._change(cover_path='')
        elif key == 'video_path' and not value:
            self.info = {}
            self._probed = self._probe_error = ''
            self._change(video_path='')
        elif key in _SPRITE_PATHS + _CLIP_PATHS + _ROLL_PATHS and not value:
            self._change(**{key: ''})
        elif key in ('pv_pianoroll_enabled', 'pv_pianoroll_show_f0', 'handoff_include_pianoroll_overlay',
                     'pv_sprite_enabled', 'pv_sprite_flip_on_note', 'pv_sprite_bounce_enabled',
                     'handoff_include_sprite_overlay', 'pv_clip_enabled', 'pv_clip_flip_on_note',
                     'handoff_include_clip_timeline'):
            self._change(**{key: bool(value)})
        elif key == 'pv_translation_path' and not value:
            self._change(pv_translation_path='')
        elif key == 'pv_jizura_restore_mode' and value in ('auto', 'resume', 'fresh'):
            self._change(pv_jizura_restore_mode=value)
        elif key == 'handoff_alpha_preset' and value in ('none', 'prores_4444', 'png_sequence'):
            self._change(handoff_alpha_preset=value)
        elif key == 'handoff_alpha_fps' and value in (24, 25, 30, 60):
            self._change(handoff_alpha_fps=int(value))
        elif key in ('pv_director_enabled', 'pv_flash_enabled', 'handoff_include_cover', 'handoff_include_stems',
                     'handoff_include_ae', 'handoff_include_otio', 'handoff_include_jianying'):
            self._change(**{key: bool(value)})
        elif key == 'pv_mode' and value in ('remux', 'jizura', 'still'):
            self._change(pv_mode=value)
        elif key == 'pv_aspect' and value in ('16:9', '9:16'):
            self._change(pv_aspect=value)
        elif key in ('pv_still_subtitles', 'pv_still_zoom', 'pv_still_spectrum', 'pv_jizura_use_cover'):
            self._change(**{key: bool(value)})

    @staticmethod
    def _media_path(key, url):
        allowed = {
            'video_path': VIDEO_EXTENSIONS,
            'last_mp4_path': {'.mp4', '.mkv', '.mov'},
            'mix_audio_path': AUDIO_EXTENSIONS,
            'cover_path': IMAGE_EXTENSIONS,
            'pv_still_image': IMAGE_EXTENSIONS,
            'pv_pianoroll_score_path': SCORE_EXTENSIONS,
            'pv_midivisualizer_path': {'.exe'},
            **dict.fromkeys(_CLIP_PATHS, VIDEO_EXTENSIONS),
            **dict.fromkeys(_SPRITE_PATHS, IMAGE_EXTENSIONS),
            'pv_lyrics_path': LYRIC_SOURCE_EXTENSIONS,
            'pv_translation_path': {'.lrc', '.srt', '.vtt', '.ass', '.ssa', '.csv', '.yrc'},
        }
        if not isinstance(url, QUrl):
            url = QUrl(url) if isinstance(url, str) else QUrl()
        if not url.isLocalFile():
            return None
        path = Path(url.toLocalFile())
        supported = path.suffix.lower() in allowed.get(key, ())
        if key == 'pv_lyrics_path' and path.name == 'lead.quality.json':
            supported = True
        return path if supported and path.is_file() else None

    @Slot(str, 'QVariantList', result=bool)
    def canDropMedia(self, key, urls):
        return not self.worker.kind and len(urls) == 1 and self._media_path(key, urls[0]) is not None

    @Slot(str, QUrl)
    def pick(self, key, url):
        if self.worker.kind:
            return
        path = self._media_path(key, url)
        if path is None:
            self.bridge.pushToast('请选用支持的本地文件格式。', 'warning')
            return
        if key == 'cover_path':
            if QImage(strip_extended_prefix(path)).isNull():
                self.bridge.pushToast('无法打开图片，请更换封面。', 'warning')
                return
            self.cover_preview = ''
        if key == 'video_path':
            self.info = {}
            self._probed = self._probe_error = ''
        if key == 'last_mp4_path':
            self._frame_info = {}
            self._frame_probed = ''
        if key in _CLIP_PATHS + _ROLL_PATHS and self.draft.get(key) == str(path.resolve()):
            self._pv_frame = self._pv_clip = ''
            self.changed.emit()
            return
        self._change(**{key: str(path.resolve())})
        if key in ('video_path', 'last_mp4_path'):
            self.inspect()

    @Slot()
    def openPublishing(self):
        self.bridge.navigate('publishing')

    @Slot()
    def openPvStudio(self):
        self.bridge.navigate('video_mixdown')

    @Slot(QUrl)
    def pickFinishedVideo(self, url):
        self.pick('last_mp4_path', url)

    def accept_handoff(self, route, job, rows):
        if self.worker.kind or not rows:
            return False
        if job and self.job != str(job):
            try:
                self.bridge.songs._set_job(job, persist=True)
            except (OSError, ValueError):
                return False
        if route == 'video_mixdown':
            self.info = {}
            self._probed = self._probe_error = ''
            self._change(mix_audio_path=rows[0]['path'], **({'video_path': rows[1]['path']} if len(rows) > 1 else {}))
        else:
            self._change(last_mp4_path=rows[0]['path'])
        return True

    def _frame_source(self, draft=None):
        d = self.draft if draft is None else draft
        mp4 = str(d.get('last_mp4_path') or '').strip()
        if mp4 and Path(mp4).is_file():
            return mp4
        vid = str(d.get('video_path') or '').strip()
        if vid and Path(vid).is_file():
            return vid
        return mp4 or vid

    @Slot()
    def retryInspect(self):
        self._probed = ''
        self._frame_probed = ''
        self._probe_error = ''
        self.inspect()

    @Slot()
    def inspect(self):
        from vwa.formats.project_io import inspect_video
        if self._probe_worker.kind:
            return
        path = self.draft.get('video_path')
        if path and path != self._probed:
            self._probed = path
            self.info = {}
            self._probe_error = ''
            job = self.job

            def done(value, error):
                if job == self.job and path == self.draft.get('video_path'):
                    if error is None:
                        self._set_info(path, value)
                    elif not isinstance(error, InterruptedError):
                        self._probe_error = tr('无法读取原视频。请点击重试或重新选择可播放的视频。')
                self.changed.emit()
                latest = self.draft.get('video_path')
                if latest and latest != self._probed and not self._probe_worker.kind:
                    self.inspect()

            self._probe_worker.start(
                'delivery-probe',
                lambda *_: inspect_video(path, require_audio=False),
                done,
                route='video_mixdown',
                label=tr('读取视频资料'),
            )
            return
        frame_src = self._frame_source()
        if frame_src and frame_src != self._frame_probed and _path_key(frame_src) != _path_key(path):
            self._frame_probed = frame_src
            self._frame_info = {}
            job = self.job

            def done_frame(value, error):
                if job == self.job and frame_src == self._frame_source() and error is None:
                    self._frame_info = value
                self.changed.emit()

            self._probe_worker.start(
                'delivery-frame-probe',
                lambda *_: inspect_video(frame_src, require_audio=False),
                done_frame,
                route='publishing',
                label=tr('读取视频资料'),
            )

    @Slot()
    def cancel(self):
        self._probe_worker.cancel()
        if self.worker.kind:
            self.worker.cancel()

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        deadline = monotonic() + max(0.0, float(timeout))
        if self._jizura_server is not None:
            self._jizura_server.close()
            self._jizura_server = None
            self._jizura_cues = 0
        self.flush()
        self._handoff_worker.close(timeout=max(0.0, deadline - monotonic()))
        self._probe_worker.close(timeout=max(0.0, deadline - monotonic()))

    def _set_info(self, path, info):
        if path == self.draft.get('video_path'):
            self.info = info

    def _start(self, action, label, work, finish, failure, *, quiet=False):
        job = self.job
        if self.worker.kind:
            return
        if action == 'cover':
            self._frame_error = ''
        self.message = '' if quiet else tr(label) + '…'
        def done(value, error):
            if job != self.job:
                return
            if error is None:
                self.message = ''
                if action == 'cover':
                    self._frame_error = ''
                finish(value)
            elif not isinstance(error, InterruptedError) and not quiet:
                self.message = str(error) if isinstance(error, _SubtitleError) else tr(failure)
                if action == 'cover':
                    self._frame_error = tr(failure)
            else:
                self.message = ''
            self.changed.emit()
        route = 'publishing' if self.bridge.route == 'publishing' else 'video_mixdown'
        self.worker.start('delivery-' + action, work, done, route=route, label=tr(label),
                          facts={'job': job} if job else None)
        self.changed.emit()

    def _reference(self, source):
        try:
            # Strip ?p=... and query parameters cleanly when looking up Bilibili BV credits/covers.
            cleaned = str(source or '').strip().split('?', 1)[0].split('#', 1)[0]
            return extract_bv(cleaned)
        except ValueError:
            self.bridge.pushToast(tr('请输入有效的本家 BV 号或 B 站视频链接。'), 'warning')
            return ''

    @Slot(str)
    def readReference(self, source):
        bv = self._reference(source)
        if not bv or self.worker.kind:
            return
        job, saved = self.job, self.draft.get('reference_info', {})
        def work(stop, _send):
            info = publication.get_bilibili_reference(bv, job, saved)
            if stop.is_set():
                raise InterruptedError
            return info, publication.reference_text(info)
        def finish(result):
            info, text = result
            current = self.draft.get('description', '').rstrip()
            if text not in current:
                current = '\n\n'.join(filter(None, (current, text)))
            self._change(reference_bv=bv, reference_info=info, description=current)
            self.message = tr('已将本家资料加到简介。')
        self._start('reference', '读取本家资料', work, finish,
                    '未能读取本家资料，请核对 BV 号和网络连接后重试。')

    @Slot(str)
    def fetchOriginalCover(self, source):
        bv = self._reference(source)
        if not bv or self.worker.kind:
            return
        from vwa.delivery.cover_art import cached_cover, original_cover
        job, saved = self.job, self.draft.get('reference_info', {})
        folder = (Path(job) / 'delivery' if job else DATA_ROOT / 'cache' / 'delivery') / 'original-covers' / bv
        def work(stop, _send):
            info = publication.get_bilibili_reference(bv, job, saved)
            found = cached_cover(info, folder)
            if found is None and job:
                found = cached_cover(info, job)
            if stop.is_set():
                raise InterruptedError
            image, _record = found or original_cover(info, folder)
            if stop.is_set():
                raise InterruptedError
            return info, image
        def finish(result):
            info, image = result
            self.cover_preview = ''
            self._change(reference_bv=bv, reference_info=info, cover_path=str(image))
            self.message = tr('已选用本家原始封面。')
        self._start('original-cover', '获取本家原始封面', work, finish,
                    '未能取得本家封面，请检查网络，或选择本地图片。')

    def _media(self):
        view = self.view
        return view['video_path'], view['mix_audio_path'], view['offset_ms'] / 1000

    @Slot()
    def align(self):
        from vwa.delivery import video_mixdown
        video, audio, _offset = self._media()
        if not self.worker.kind:
            self._suggested_offset = None
        def work(stop, send):
            def progress(row):
                if stop.is_set():
                    raise InterruptedError
                send(row)

            with resilient_tempdir(prefix='delivery-align-') as job:
                report = video_mixdown.analyze_alignment(job, video, audio, progress=progress)
                if stop.is_set():
                    raise InterruptedError
                return report
        def finish(report):
            if report.get('accepted'):
                self._suggested_offset = ((video, audio), round(report['offset_seconds'] * 1000), True)
            elif (report.get('diagnostics') or {}).get('valid_candidates', 0) > 0:
                self._suggested_offset = ((video, audio), round(report['offset_seconds'] * 1000), False)
                self.message = tr('对齐置信度较低，已保留参考偏移供试看，请确认或手动微调。')
            else:
                self._suggested_offset = None
                self.message = tr('没找到可靠的对齐位置，请手动微调偏移。')
        self._start('align', '计算音画对齐', work, finish,
                    '无法自动对齐，请确认原视频里有声音，再试一次或手动微调。')

    @Slot()
    def adoptOffset(self):
        video, audio, _ = self._media()
        if self._suggested_offset and self._suggested_offset[0] == (video, audio) and not self.worker.kind:
            offset = self._suggested_offset[1]
            self._suggested_offset = None
            self.edit('offset_ms', offset)

    @Slot()
    def preview(self):
        from vwa.delivery.video_mixdown import preview_alignment
        video, audio, offset = self._media()
        # Keep the preview available to the external player after this worker returns.
        def work(stop, _send):
            output = self._preview_directory() / (uuid4().hex + '.mp4')
            return preview_alignment(video, audio, offset, output, stop.is_set)
        def finish(path):
            self._preview_input = (video, audio, round(offset * 1000))
            self._open(path)
        self._start('preview', '生成 5 秒试看片段', work,
                    finish, '无法生成试看片段，请检查视频、混音和偏移量。')

    def _preview_directory(self):
        folder = Path(self.job or DATA_ROOT) / 'cache' / 'delivery-preview'
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @Slot(QUrl)
    def export(self, url):
        from vwa.delivery import video_mixdown
        video, audio, offset = self._media()
        if url.isLocalFile():
            output = Path(url.toLocalFile())
        elif self.job:
            output = Path(self.job) / 'delivery' / '成品.mp4'
            if output.exists():
                output = output.with_stem('成品-' + uuid4().hex[:8])
        else:
            return
        duration = self.info.get('duration', 0)

        def work(stop, send):
            ranges = {'muxing': (.05, .80, '正在封装成品 MP4'),
                      'validation': (.85, .13, '正在检查成品能否播放')}

            def progress(row):
                if stop.is_set():
                    raise InterruptedError
                phase = row.get('phase')
                if phase in ranges:
                    start, width, label = ranges[phase]
                elif phase == 'hashing':
                    start, width, label = .98, 0, '正在核对成品文件'
                else:
                    start, width, label = 0, 0, '正在检查视频与混音'
                position = row.get('media_seconds', 0)
                fraction = start + width * min(1, position / duration) if duration else 0
                send({'phase': phase, 'message': label, 'done': fraction,
                      'total': 1 if duration else 0, 'unit': 'fraction'})

            inputs = (_file_stamp(video), _file_stamp(audio))
            with resilient_tempdir(prefix='delivery-mux-') as job:
                if stop.is_set():
                    raise InterruptedError
                with song_writes.writing(output):
                    video_mixdown.render(job, video, audio, output, offset=offset, progress=progress)
            return _export_provenance(str(output.resolve()), video, audio, round(offset * 1000), inputs)
        def finish(receipt):
            self._change(last_mp4_path=receipt['output_path'], export_provenance=receipt)
            self.flush()
            self.bridge.songs.refreshFiles()
            self.message = tr('成品 MP4 已导出，可用外部播放器检查。')
        self._start('export', '封装成品 MP4', work, finish,
                    '未能封装 MP4，请检查原视频、混音文件和输出目录。')

    @Slot()
    def recommendClips(self):
        view = self.view
        audio = view['mix_audio_path']
        job = self.job or Path(audio).parent

        def work(stop, send):
            ir = build_song_choreography(job, mix_audio_path=audio, lyrics_source=view['pv_lyrics_path'])
            clips = pv_sections.recommend_clip_ranges(ir, audio)
            return clips, any(line.tokens for line in ir.lyrics), bool(ir.lyrics)

        def finish(result):
            self._clips, words, lyrics = result
            self._timing = 'word' if words else 'line' if lyrics else 'none'

        self._start('clips', tr('分析推荐片段'), work, finish, tr('无法分析片段，请检查混音和歌词。'))

    @Slot(float, float, str)
    def applyClipRange(self, start_frame, end_frame, mode):
        if mode == 'full':
            self._change(pv_range_mode='full', pv_range_start_frame=0, pv_range_end_frame=None)
        elif mode in ('custom', 'recommended') and 0 <= round(start_frame) < round(end_frame):
            self._change(pv_range_mode=mode, pv_range_start_frame=round(start_frame),
                         pv_range_end_frame=round(end_frame))

    @Slot(float, float)
    def applyClipSeconds(self, start, end):
        view = self.view
        audio = view['mix_audio_path']

        def work(stop, send):
            if not audio and view['pv_pianoroll_enabled'] and view['pianoroll_score']:
                score = view['pianoroll_score']
                ir = build_song_choreography(view['job'] or Path(score).parent, score_path=score)
                rate, frames = ir.clock.sample_rate, ir.clock.duration_frames
            else:
                rate, frames = probe_audio_clock(Path(audio)) or (0, 0)
            if not 0 <= round(start * rate) < round(end * rate) <= frames:
                raise ValueError('Invalid range')
            return start * rate, end * rate

        self._start('range', tr('设置片段'), work, lambda pair: self.applyClipRange(*pair, 'custom'),
                    tr('请检查片段起止时间和混音采样率。'))

    @Slot(QUrl)
    def exportHandoffPack(self, url):
        from vwa.delivery.handoff import build_handoff_pack
        view, job = self.view, self.job
        folder = url.toLocalFile() if isinstance(url, QUrl) and url.isLocalFile() else None
        if not view['mix_audio_path'] or not (job or folder):
            return
        start, end = _range(view)

        def work(stop, send):
            return build_handoff_pack(
                job, output_dir=folder, mix_audio_path=view['mix_audio_path'], lyrics_source=view['pv_lyrics_path'],
                start_frame=start, end_frame=end, cover_path=view['cover_path'] or view['pv_still_image'],
                include_cover=view['handoff_include_cover'], include_stems=view['handoff_include_stems'],
                translation_cues=_translations(view, job), aspect=view['pv_aspect'],
                include_ae=view['handoff_include_ae'], include_otio=view['handoff_include_otio'],
                alpha_preset=view['handoff_alpha_preset'], alpha_fps=view['handoff_alpha_fps'],
                sprite_config=_sprite_config(view) if view.get('sprite_ready') and (
                    view['pv_sprite_enabled'] or view['handoff_include_sprite_overlay']) else None,
                clip_sources=_clip_sources(view), clip_config=_clip_config(view),
                include_clip_timeline=view['handoff_include_clip_timeline'] and view['clip_ready'],
                pianoroll_config=_roll_config(view),
                include_pianoroll_overlay=view['handoff_include_pianoroll_overlay'],
                pianoroll_engine=view.get('pv_pianoroll_engine', 'builtin'),
                midivisualizer_path=view.get('midivisualizer_effective_path') or view.get('pv_midivisualizer_path') or None,
                score_path=view['pv_pianoroll_score_path'] if view['handoff_include_pianoroll_overlay'] else None,
                include_sprite_overlay=view.get('handoff_include_sprite_overlay', False),
                include_jianying_draft=view['handoff_include_jianying'],
                jizura_ae_path=Path(job) / 'delivery/jizura-ae.json' if job else None,
                progress=lambda row: send(dict(row, done=row['media_seconds'], total=row['duration'])),
                lyric_style=view['pv_lyric_style'], cancel=stop.is_set)

        def finish(path):
            changes = dict(last_handoff_path=str(path))
            self._change(**changes)
            if job:
                self.flush()
                self.bridge.songs.record_stage_output('delivery', changes, job=job)
            self.bridge.songs.refreshFiles()
            self.bridge.pushToast(tr('剪辑交接包已生成。'), 'success')

        self._start('handoff', tr('生成交接包'), work, finish, tr('交接包生成失败，请检查素材和输出目录。'))

    @Slot()
    def openHandoffFolder(self):
        path = self.view['last_handoff_path']
        if path and Path(path).is_dir():
            self._open(path)

    @Slot()
    def previewStillFrame(self):
        self.exportStillPv(None, preview='frame')

    @Slot()
    def previewStillClip(self):
        self.exportStillPv(None, preview='clip')

    @Slot(QUrl)
    def exportStillPv(self, url, *, preview=None):
        from vwa.delivery import pv_lyrics, pv_still
        view = self.view
        image = view.get('pv_effective_still_image', '')
        audio = view.get('mix_audio_path', '')
        clips = view.get('pv_clip_enabled', False)
        if clips and not view.get('clip_ready'):
            self.bridge.pushToast(tr('请先选择视频片段。'), 'warning')
            return
        sprite = not clips and view.get('pv_sprite_enabled', False)
        if sprite and not view.get('sprite_ready'):
            self.bridge.pushToast(tr('请先选择闭嘴 / 常态图。'), 'warning')
            return
        roll = view.get('pv_pianoroll_enabled', False)
        if roll and not view.get('pianoroll_ready'):
            self.bridge.pushToast(tr('请先选择乐谱。'), 'warning')
            return
        if not roll and not clips and not sprite and (not image or not Path(image).is_file()):
            self.bridge.pushToast('请先选择曲绘图片或封面。', 'warning')
            return
        if (not audio and not roll) or (audio and not Path(audio).is_file()):
            self.bridge.pushToast('请先选择成品混音音频。', 'warning')
            return
        if preview:
            folder = Path(self.job) / 'delivery/previews' if self.job else DATA_ROOT / 'cache/delivery-preview'
            output = folder / (uuid4().hex + ('.png' if preview == 'frame' else '.mp4'))
        elif isinstance(url, QUrl) and url.isLocalFile():
            output = Path(url.toLocalFile())
        elif self.job:
            stem = 'PianoRoll' if roll else 'ClipPV' if clips else '曲绘PV'
            output = Path(self.job) / 'delivery' / (stem + '.mp4')
            if output.exists():
                output = output.with_stem(stem + '-' + uuid4().hex[:8])
        else:
            return
        aspect = view.get('pv_aspect', '16:9')
        use_subs = bool(view.get('pv_still_subtitles')) and (not roll or bool(view.get('pv_effective_lyrics')))
        use_zoom = bool(view.get('pv_still_zoom'))
        start, end = _range(view)
        template = view.get('pv_template', 'classic')
        aspect = pv_templates.resolve_template_config(template, aspect=aspect)['aspect']
        lyrics_src = view.get('pv_lyrics_path', '')
        job_dir = self.job

        def work(stop, send):
            clock = probe_audio_clock(Path(audio)) if audio else (48000, None)
            rate = clock[0] if clock else None
            ass_text = None
            source = ''
            cues = []
            subtitle_warning = ''
            if use_subs:
                try:
                    cues, source = pv_lyrics.extract_song_cues(job_dir, lyrics_src or None)
                    cues = cues_for_rendered_mix(job_dir, audio, cues)
                    w, h = pv_still.ASPECT_DIMENSIONS[aspect]
                    translations = _translations(view, job_dir)
                    if start is not None and rate:
                        cues = pv_sections.slice_cues_range(cues, start / rate, end / rate)
                        translations = pv_sections.slice_cues_range(translations, start / rate, end / rate)
                    if not cues:
                        subtitle_warning = tr('当前范围无歌词，已导出无字幕画面')
                    else:
                        ass_text = pv_lyrics.render_ass(
                            cues, width=w, height=h, style_mode=view.get('pv_lyric_style', 'karaoke'),
                            translation_cues=translations, sample_rate=rate or 48000)
                        if not ass_text or not ass_text.strip():
                            subtitle_warning = tr('当前范围无歌词，已导出无字幕画面')
                            ass_text = None
                except Exception as exc:
                    raise _SubtitleError(tr('无法生成歌词字幕，请检查歌词文件和时间轴。')) from exc
            cancel_cb = stop.is_set if stop is not None else (lambda: False)
            options = dict(aspect=aspect, ass_text=ass_text, subtle_zoom=use_zoom, template=template,
                           audio_visual=view.get('pv_audio_visual'), start_frame=start, end_frame=end,
                           sample_rate=rate if start is not None else None, cancel=cancel_cb)
            media = image
            if clips:
                from vwa.delivery import pv_clip_render
                media = _clip_sources(view)
                options.update(clip_config=_clip_config(view), job_dir=job_dir, lyrics_source=lyrics_src or None)
                render = {'frame': pv_clip_render.render_clip_preview_frame,
                          'clip': pv_clip_render.render_clip_preview_clip}.get(preview, pv_clip_render.render_clip_pv)
            elif roll and sprite:
                from vwa.delivery import pv_pianoroll, pv_sprite_render
                from vwa.delivery.choreography_sources import load_aligned_pitch_curve
                from vwa.delivery.pv_sections import slice_choreography_range

                root_dir = job_dir or Path(audio or view['pv_pianoroll_score_path'] or output).parent
                ir = build_song_choreography(root_dir, mix_audio_path=audio or None,
                                             lyrics_source=lyrics_src or None,
                                             score_path=view['pv_pianoroll_score_path'] or None)
                clip_ir = slice_choreography_range(ir, start or 0, ir.clock.duration_frames if end is None else end)
                roll_cfg = _roll_config(view)
                curve = load_aligned_pitch_curve(root_dir, clip_ir) if roll_cfg.show_f0 else None
                spr_cfg = _sprite_config(view)
                vocal_path = None
                if job_dir and not (clip_ir.notes or clip_ir.vocal_activity):
                    stems = resolve_paths(job_dir, read_project(job_dir)).get('preparation', {}).get('stems', {})
                    vocal_path = pv_sprite_render.aligned_vocal(stems, ir.clock)

                def _roll_frames(w, h, r, off, cnt, _ff):
                    return pv_pianoroll.pianoroll_frames(
                        clip_ir, roll_cfg, width=w, height=h, fps=r, pitch_curve=curve,
                        start_frame=off, end_frame=off + cnt, cancel=stop.is_set,
                    )

                def _spr_frames(w, h, r, off, cnt, ff):
                    return pv_sprite_render.sprite_frames(
                        clip_ir, spr_cfg, width=w, height=h, fps=r, ffmpeg_path=ff,
                        start_frame=off, end_frame=off + cnt, audio_offset_samples=start or 0,
                        vocal_audio_path=vocal_path, mix_audio_path=audio or None, cancel=stop.is_set,
                    )

                options.update(piano_frames=_roll_frames, sprite_frames=_spr_frames,
                               silent_clock=ir.clock if not audio else None)

                def render(img_arg, aud_arg, out_arg, **kw):
                    if preview == 'frame':
                        return Path(pv_still.render_still_pv(img_arg, aud_arg, out_arg, preview_kind='frame', **kw)['output'])
                    if preview == 'clip':
                        return Path(pv_still.render_still_pv(img_arg, aud_arg, out_arg, preview_kind='clip', **kw)['output'])
                    return pv_still.render_still_pv(img_arg, aud_arg, out_arg, **kw)
            elif roll:
                from vwa.delivery import pv_midivisualizer, pv_pianoroll
                roll_engine = view.get('pv_pianoroll_engine', 'builtin')
                vis_exe = view.get('midivisualizer_effective_path') or view.get('pv_midivisualizer_path') or ''
                use_midivis = (roll_engine == 'midivisualizer' and bool(vis_exe) and Path(vis_exe).is_file())
                roll_options = dict(config=_roll_config(view), job_dir=job_dir, lyrics_source=lyrics_src or None,
                                    score_path=view['pv_pianoroll_score_path'] or None)
                builtin_render = {'frame': pv_pianoroll.render_pianoroll_preview_frame,
                                  'clip': pv_pianoroll.render_pianoroll_preview_clip}.get(preview, pv_pianoroll.render_pianoroll_pv)
                if use_midivis:
                    vis_render = {'frame': pv_midivisualizer.render_midivisualizer_preview_frame,
                                  'clip': pv_midivisualizer.render_midivisualizer_preview_clip}.get(
                                      preview, pv_midivisualizer.render_midivisualizer_pv)

                    def render(img_arg, aud_arg, out_arg, **kw):
                        vis_kw = {k: v for k, v in kw.items() if k != 'config'}
                        try:
                            return vis_render(img_arg, aud_arg, out_arg, exe_path=vis_exe, **vis_kw)
                        except (RuntimeError, ValueError, OSError) as exc:
                            fallback = builtin_render(img_arg, aud_arg, out_arg, **kw)
                            if isinstance(fallback, dict):
                                fallback['fallback_from'] = 'midivisualizer'
                                fallback['fallback_reason'] = str(exc)
                            return fallback
                else:
                    render = builtin_render
                options.update(roll_options)
            elif sprite:
                from vwa.delivery import pv_sprite_render
                options.update(sprite_config=_sprite_config(view), job_dir=job_dir, lyrics_source=lyrics_src or None)
                render = {'frame': pv_sprite_render.render_sprite_preview_frame,
                          'clip': pv_sprite_render.render_sprite_preview_clip}.get(preview, pv_sprite_render.render_sprite_pv)
            else:
                render = {'frame': pv_still.render_still_preview_frame,
                          'clip': pv_still.render_still_preview_clip}.get(preview, pv_still.render_still_pv)
            if preview:
                timestamp = min(cues[0].start + .35, (cues[0].start + cues[0].end) / 2) if cues else 0.
                rendered_path = render(media, audio or None, output, timestamp_seconds=timestamp, **options)
                return {'preview_path': str(rendered_path), 'subtitle_warning': subtitle_warning}
            still_draft = dict(view, pv_auto_lyrics_path=source)
            inputs = _pv_inputs('still', still_draft)

            def progress(row):
                if stop.is_set():
                    raise InterruptedError
                dur = float(row.get('duration') or 0.0)
                pos = float(row.get('media_seconds') or 0.0)
                phase = row.get('phase')
                frac = 0.90 if phase == 'validation' else (0.05 + 0.82 * min(1.0, pos / dur) if dur > 0 else 0.0)
                send({'phase': phase, 'message': row.get('message', '正在生成一图流 PV…'),
                      'done': frac, 'total': 1 if dur > 0 else 0, 'unit': 'fraction'})

            with song_writes.writing(output):
                receipt = render(media, audio or None, output, progress=progress, **options)

            receipt['provenance'] = _pv_provenance(receipt['output'], 'still', still_draft, inputs=inputs)
            if subtitle_warning:
                receipt['subtitle_warning'] = subtitle_warning
            return receipt

        def finish(receipt):
            sub_warn = receipt.get('subtitle_warning', '') if isinstance(receipt, dict) else ''
            if preview == 'frame':
                self._pv_frame = str(receipt['preview_path'] if isinstance(receipt, dict) else receipt)
                if sub_warn:
                    self.message = sub_warn
                    self.bridge.pushToast(sub_warn, 'warning')
                return
            if preview == 'clip':
                self._pv_clip = str(receipt['preview_path'] if isinstance(receipt, dict) else receipt)
                if sub_warn:
                    self.message = sub_warn
                    self.bridge.pushToast(sub_warn, 'warning')
                self._open(self._pv_clip)
                return
            provenance = receipt['provenance']
            if use_subs and not lyrics_src and provenance.get('lyrics_path'):
                self._change(pv_auto_lyrics_path=provenance['lyrics_path'])
            changes = dict(last_mp4_path=receipt['output'], export_provenance=provenance)
            self._change(**changes)
            self.flush()
            if not (roll and job_dir and self.bridge.songs.record_stage_output('delivery', changes, job=job_dir)):
                self.bridge.songs.refreshFiles()
            enc_map = {
                'h264_nvenc': 'NVIDIA 显卡加速',
                'h264_amf': 'AMD 显卡加速',
                'h264_qsv': 'Intel 核显加速',
                'libx264': 'CPU 渲染',
            }
            enc_label = enc_map.get(receipt.get('encoder', 'h264'), receipt.get('encoder', 'h264'))
            if sub_warn:
                self.bridge.pushToast(sub_warn, 'warning')
            if roll:
                if receipt.get('fallback_from') == 'midivisualizer':
                    reason = str(receipt.get('fallback_reason') or '').strip()
                    self.message = tr('MIDIVisualizer 渲染失败，已自动回退至内置 2D 卷帘：{0}', reason) if reason else tr('MIDIVisualizer 渲染失败，已自动回退至内置 2D 卷帘。')
                    self.bridge.pushToast(self.message, 'warning')
                else:
                    self.message = sub_warn or tr('音高卷帘 PV 已导出（{0}）。', enc_label)
                    if not sub_warn:
                        self.bridge.pushToast(self.message, 'success')
                return
            if clips:
                self.message = sub_warn or tr('切片 PV 已导出（{0}）。', enc_label)
                if not sub_warn:
                    self.bridge.pushToast(self.message, 'success')
                return
            self.message = sub_warn or tr('一图流 PV 已导出（{0}），可直接检查或整理投稿资料包。', enc_label)
            if not sub_warn:
                self.bridge.pushToast('一图流 PV 导出完成。', 'success')

        if roll:
            self._start('still-pv', tr('生成音高卷帘 PV'), work, finish, tr('请检查乐谱、音高数据和导出范围。'))
            return
        if clips:
            self._start('still-pv', tr('生成切片 PV'), work, finish, tr('切片 PV 生成失败，请检查视频片段、混音和磁盘空间。'))
            return
        self._start('still-pv', '生成一图流 PV', work, finish,
                    '未能生成一图流 PV，请检查曲绘图片、音频文件与磁盘空间。')

    def _on_jizura_saved(self, kind, saved_path, song_id, session_id):
        server = self._jizura_server
        has_session = (server.has_session(session_id) if hasattr(server, 'has_session')
                       else server.session['session_id'] == session_id) if server else False
        if not server or not has_session:
            return
        by_sess = getattr(self, '_jizura_inputs_by_session', None) or {}
        inputs_entry = by_sess.get(session_id)
        if isinstance(inputs_entry, tuple):
            inputs, jizura_draft = inputs_entry
        else:
            inputs, jizura_draft = getattr(self, '_jizura_inputs', None), None
        receipt = _pv_provenance(str(saved_path.resolve()), 'jizura', jizura_draft, inputs=inputs) if kind == 'mp4' else None

        def _apply():
            if server is not self._jizura_server:
                return
            if song_id != self.job:
                # Even if the user switched to another song in VWA UI, persist the exported MP4 to its target song.
                if kind == 'mp4' and song_id and Path(song_id).is_dir() and receipt is not None:
                    try:
                        update_project(song_id, {'delivery': {
                            'last_mp4_path': receipt['output_path'],
                            'export_provenance': receipt,
                        }})
                        self.bridge.pushToast(tr('动态歌词 PV 已保存到原歌曲：{0}', saved_path.name), 'success')
                    except (OSError, ValueError):
                        pass
                return
            if kind == 'mp4':
                self._on_jizura_mp4_saved(saved_path, receipt)
            elif kind == 'project':
                self._on_jizura_project_saved(saved_path)
            elif kind == 'ae_json':
                self._on_jizura_ae_json_saved(saved_path)
            self.bridge.songs.refreshFiles()
            self.changed.emit()

        QTimer.singleShot(0, self, _apply)

    def _on_jizura_mp4_saved(self, saved_path, receipt):
        self._change(last_mp4_path=receipt['output_path'], export_provenance=receipt)
        self.flush()
        self.message = tr('动态歌词 PV 已导入成品：{0}', saved_path.name)
        self.bridge.pushToast(tr('动态歌词 PV 已就绪：{0}', saved_path.name), 'success')

    def _on_jizura_project_saved(self, saved_path):
        self.message = tr('动态文字 PV 工程已保存：{0}', saved_path.name)

    def _on_jizura_ae_json_saved(self, saved_path):
        self.message = tr('动态文字 PV 工程已保存：{0}', saved_path.name)

    def invalidate_jizura_status(self):
        self._jizura_ready_cache = None
        self._probe_handoff()
        self.changed.emit()

    @Slot(str)
    def installOptionalComponent(self, component_id):
        from vwa.delivery import pv_optional_components
        from vwa.delivery.handoff_jianying import jianying_adapter_status
        if self.worker.kind or component_id not in ('pv_jianying', 'pv_midivisualizer'):
            return
        label = (
            '安装剪映草稿导出组件' if component_id == 'pv_jianying'
            else '安装 MIDIVisualizer'
        )

        def work(stop, send):
            pv_optional_components.install_with_progress(
                component_id, progress=send, cancel=stop.is_set,
            )
            if component_id == 'pv_jianying':
                return {'adapter': jianying_adapter_status()}
            vis = detect_midivisualizer()
            return {'visualizer': bool(vis.get('available')), 'visualizer_path': str(vis.get('path') or '')}

        def finish(payload):
            if 'adapter' in payload:
                self._adapter = payload['adapter']
                if self._adapter.get('available'):
                    self._change(handoff_include_jianying=True)
            if 'visualizer' in payload:
                self._visualizer = bool(payload['visualizer'])
                self._visualizer_path = str(payload.get('visualizer_path') or '')
            self.bridge.refresh()
            self._probe_handoff()
            self.changed.emit()
            self.bridge.pushToast(tr('可选组件已安装并校验通过。'), 'success')

        self._start('pv-optional-install', label, work, finish,
                    '未能安装可选组件，请检查网络或在“模型与组件”中切换下载源后重试。')

    @Slot()
    @Slot(str)
    def openJizuraStudio(self, restore_mode=''):
        from vwa.app.i18n import current_language
        from vwa.delivery import jizura_studio, pv_lyrics
        if self.worker.kind:
            return
        view = self.view
        audio = view.get('mix_audio_path', '')
        lyrics_src = view.get('pv_lyrics_path', '')
        cover = view.get('pv_effective_still_image', '')
        use_cover = bool(view.get('pv_jizura_use_cover'))
        aspect = view.get('pv_aspect', '16:9')
        song_title = (view.get('title') or (Path(self.job).name if self.job else 'VWA-PV')).strip()
        out_dir = Path(self.job) / 'delivery' if self.job else DATA_ROOT / 'cache' / 'delivery-pv'
        proj_path = out_dir / 'pv.jizura.json'
        restore_mode = restore_mode or view['pv_jizura_restore_mode']
        lang = current_language()
        job_dir = self.job

        def work(stop, send):
            stat_info = jizura_studio.jizura_status()
            if not stat_info['ready']:
                stat_info = jizura_studio.install_jizura(
                    progress=lambda row: send(row),
                    cancel=stop.is_set,
                )
            if stop.is_set():
                raise InterruptedError
            lrc_text = ''
            cue_count = 0
            interlude_count = 0
            source = ''
            try:
                cues, source = pv_lyrics.extract_song_cues(job_dir, lyrics_src or None)
                cues = cues_for_rendered_mix(job_dir, audio, cues)
                if cues:
                    directed = view['pv_director_enabled']
                    translated = _translations(view, job_dir) if directed else []
                    notes = {i: t.text for i, c in enumerate(cues) for t in translated
                             if t.start <= c.start < t.end}
                    lrc_text, interlude_count = pv_lyrics.render_jizura_lrc(
                        cues, enable_director=directed, enable_flash=view['pv_flash_enabled'], translation_map=notes)
                    cue_count = len(cues)
            except (OSError, ValueError, RuntimeError) as exc:
                import logging
                logging.getLogger(__name__).debug('JIZURA auto lyric preload skipped: %s', exc)
            jizura_draft = dict(view, pv_auto_lyrics_path=source, pv_jizura_restore_mode=restore_mode,
                                jizura_version=stat_info.get('version'))
            inputs = _pv_inputs('jizura', jizura_draft)
            return {
                'status': stat_info,
                'inputs': inputs,
                'draft': jizura_draft,
                'session': {
                    'song_id': job_dir, 'job_dir': job_dir, 'restore_mode': restore_mode,
                    'mix_sha256': inputs['mix_sha256'], 'lyrics_sha256': inputs['lyrics_sha256'],
                    'choreography_sha256': inputs['choreography_sha256'],
                    'title': song_title,
                    'default_stem': song_title or 'VWA-PV',
                    'aspect': aspect,
                    'lang': lang,
                    'audio_path': audio if (audio and Path(audio).is_file()) else '',
                    'lrc_text': lrc_text,
                    'cue_count': cue_count,
                    'interlude_count': interlude_count,
                    'cover_path': cover if (cover and Path(cover).is_file()) else '',
                    'use_cover': use_cover,
                    'project_path': str(proj_path) if proj_path.is_file() else '',
                    'output_dir': str(out_dir),
                },
            }

        def finish(payload):
            was_ready = bool((self._jizura_ready_cache or {}).get('ready'))
            self._jizura_ready_cache = payload['status']
            if not was_ready and payload['status'].get('ready'):
                self.bridge.refresh()
            sess = payload['session']
            self._jizura_cues = sess['cue_count']
            self._jizura_inputs = payload['inputs']
            if not lyrics_src:
                self._change(pv_auto_lyrics_path=self._jizura_inputs['lyrics_path'])
            install_dir = Path(payload['status']['install_dir'])
            if self._jizura_server is None:
                self._jizura_server = jizura_studio.JizuraBridgeServer(
                    install_dir=install_dir,
                    session=sess,
                    on_saved=self._on_jizura_saved,
                )
                url = self._jizura_server.start()
            else:
                self._jizura_server.install_dir = install_dir
                self._jizura_server.update_session(sess)
                url = self._jizura_server.url(sess.get('lang'))
            sess_id = self._jizura_server.session['session_id']
            self._jizura_inputs_by_session[sess_id] = (payload['inputs'], payload.get('draft'))
            while len(self._jizura_inputs_by_session) > 16:
                del self._jizura_inputs_by_session[next(iter(self._jizura_inputs_by_session))]
            jizura_studio.launch_studio_window(url)
            if sess['cue_count']:
                self.message = tr('已打开动态文字 PV 工作台（已自动载入 {0} 句精准歌词轴），导出 MP4 将自动回流交付页。', str(sess['cue_count']))
            else:
                self.message = tr('已打开动态文字 PV 工作台，导出 MP4 将自动回流交付页。')

        self._start('jizura-studio', '准备动态文字 PV 工作台', work, finish,
                    '未能启动动态文字 PV 工作台，请检查网络连接或稍后重试。')

    @Slot(float, bool)
    def frame(self, seconds, save):
        from vwa.delivery.publication import extract_cover
        video = self._frame_source()
        if not video:
            return
        def work(stop, _send):
            folder = self._preview_directory()
            image = folder / (uuid4().hex + '.jpg')
            extract_cover(video, image, seconds, require_audio=False)
            if stop.is_set():
                image.unlink(missing_ok=True)
                raise InterruptedError
            if not save:
                return image
            output = Path(self.job) / 'delivery' / 'cover.png' if self.job else image.with_suffix('.png')
            output.parent.mkdir(parents=True, exist_ok=True)
            pending = output.with_name('.' + uuid4().hex + '.png')
            try:
                if not QImage(strip_extended_prefix(image)).save(strip_extended_prefix(pending)):
                    raise ValueError('无法保存封面。')
                with song_writes.writing(output):
                    replace_file(pending, output)
            finally:
                pending.unlink(missing_ok=True)
                image.unlink(missing_ok=True)
            return output
        def finish(path):
            self.cover_preview = QUrl.fromLocalFile(strip_extended_prefix(path)).toString()
            if save:
                self._change(cover_path=str(path))
        self._start('cover', '读取视频画面', work, finish,
                    '无法读取这一帧，请换一个时间位置再试。')

    @Slot()
    def copy(self):
        QGuiApplication.clipboard().setText(publication.publication_text(self.view))
        self.bridge.pushToast(tr('发布文案已复制。'), 'success')

    @Slot()
    def pack(self):
        draft, job = self.view, self.job
        if draft['pack_blocker']:
            self.message = draft['pack_blocker']
            self.changed.emit()
            return
        self.flush()
        def finish(path):
            self._change(last_pack_dir=str(path))
            self.flush()
            self.bridge.songs.refreshFiles()
            self.message = tr('发布资料包已生成，正在打开目录。')
            self._open(path)
        self._start('pack', '整理本地发布包', lambda stop, _send: publication.build_pack(job, draft, stop), finish,
                    '发布包未能生成，请检查标题、成品视频或封面后再试。')

    def _best_folder(self, target=''):
        pack_dir = self.draft.get('last_pack_dir', '')
        mp4 = self.draft.get('last_mp4_path', '')
        cover = self.draft.get('cover_path', '')
        if target == 'pack':
            return Path(pack_dir) if pack_dir and Path(pack_dir).is_dir() else None
        if target == 'mp4':
            return Path(mp4).parent if mp4 and Path(mp4).is_file() else None
        if target == 'cover':
            return Path(cover).parent if cover and Path(cover).is_file() else None
        for candidate in (
            Path(pack_dir) if pack_dir else None,
            Path(mp4).parent if mp4 and Path(mp4).is_file() else None,
            Path(cover).parent if cover and Path(cover).is_file() else None,
            Path(self.job) / 'delivery' if self.job and (Path(self.job) / 'delivery').is_dir() else None,
            Path(self.job) if self.job and Path(self.job).is_dir() else None,
        ):
            if candidate is not None and candidate.is_dir():
                return candidate
        return None

    def _open(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(path))):
            self.bridge.pushToast('系统无法打开这个文件，请在工程目录中查看。', 'warning')

    @Slot(str)
    def openFolder(self, target='assets'):
        folder = self._best_folder(target)
        if folder is not None:
            self._open(folder)
        else:
            self.bridge.pushToast('暂无可打开的资料目录，请先导出成品、获取封面或生成发布包。', 'warning')

    @Slot(bool)
    def openResult(self, folder):
        result = self.draft.get('last_mp4_path')
        if result and Path(result).is_file():
            self._open(Path(result).parent if folder else result)
        elif folder:
            self.openFolder('assets')
