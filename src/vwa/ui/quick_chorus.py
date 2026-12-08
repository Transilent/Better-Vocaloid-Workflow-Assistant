"""Qt projection of the chorus project and its resident audio transport."""
from collections import OrderedDict
from dataclasses import replace
import logging
from math import nextafter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import os
import threading

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.state.project_state import read_project, resolve_paths, song_directory
from vwa.state.undo_stack import UndoStack
from vwa.mixdown.audio_device_recovery import DeviceReconnectGuard, make_wasapi_output
from vwa.chorus.chorus_model_worker import safe_rmtree
from vwa.chorus.chorus_precision import mapped_time, phrase_for
from vwa.chorus.chorus_project import (ALIGNMENT_ENGINES, LYRIC_LANGUAGES, PITCH_ENGINES, ROLES, SYLLABLE_GAIN, VARIANTS,
                            ChorusProject, Edit, Lyric, Recording, Score, number)
from vwa.chorus import chorus_review_service as _review_svc
from vwa.chorus.chorus_review_service import _analysis_sources, _check, _meter
from vwa.chorus.chorus_speech import alignment_ready
from vwa.chorus import chorus_viewmodel as _vm
from vwa.app.common import DATA_ROOT, ROOT
from vwa.formats.project_convert_compat import strip_extended_prefix
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, WorkerLane, prepared_import_identity, wait_for_lanes

_LOG = logging.getLogger(__name__)


def _path(value):
    if isinstance(value, QUrl):
        if not value.isLocalFile():
            raise ValueError('请选择本机文件。')
        value = value.toLocalFile()
    if not value:
        raise ValueError('请选择文件或目录。')
    return Path(str(value)).expanduser().resolve()


class QuickChorus(QObject):
    changed = Signal()
    tracksChanged = Signal()
    phrasesChanged = Signal()
    positionChanged = Signal()
    activityChanged = Signal()
    viewportChanged = Signal()
    viewportSettled = Signal()
    soloChanged = Signal()
    splitAvailabilityChanged = Signal()
    mixdownHandoffReady = Signal('QVariantMap')

    def __init__(self, parent):
        super().__init__(parent)
        self._audio_focus = getattr(parent, 'audio_focus', None)
        self._piano_tone = getattr(parent, 'piano_tone', None)
        if self._piano_tone is None:
            from vwa.ui.quick_piano_tone import PianoTonePreview
            self._piano_tone = PianoTonePreview()
        if self._audio_focus is not None:
            self._audio_focus.register('chorus', self._stop_for_audio_focus)
        journal = getattr(parent, 'journal', None)
        self.worker = WorkerLane(self, 'vwa-chorus', needs_scipy=True, journal=journal)
        self.monitor_worker = WorkerLane(self, 'vwa-chorus-monitor', needs_scipy=True, journal=journal)
        self.worker.activityChanged.connect(self.activityChanged)
        self.worker.changed.connect(self.changed)
        self.monitor_worker.activityChanged.connect(self.activityChanged)
        self.monitor_worker.changed.connect(self.changed)
        self.project = ChorusProject.fresh()
        self._saved = self.project
        self._path = None
        self._features, self._curves, self._notes_cache = {}, {}, {}
        self._pitch_observations = {}
        self._match_cache, self._rec_cache, self._lyric_inputs = {}, {}, {}
        self._speech = OrderedDict()
        self._suggestions, self._syllables, self._syllable_route, self._gain_audition = (), (), '', ''
        self._resolved, self._issue = set(), -1
        self._history = UndoStack()
        self._selected, self._view_first, self._view_span, self._selection = '', 0., 1., (0., 0.)
        self._published_viewport = (self._view_first, self._view_span)
        self._viewport_publish = QTimer(self, singleShot=True)
        self._viewport_publish.timeout.connect(self._flush_viewport)
        self._viewport_settle = QTimer(self, singleShot=True, interval=90)
        self._viewport_settle.timeout.connect(self.viewportSettled)
        self.changed.connect(self._publish_viewport)
        self.changed.connect(self._publish_split_availability)
        self.positionChanged.connect(self._publish_split_availability)
        self._can_split = False
        self._edit_publish = QTimer(self, singleShot=True, interval=32)
        self._edit_publish.timeout.connect(self._publish_edits)
        self._pending_tracks = False
        self._mode, self._inspector_open, self._inspector_section = 'all', True, 'batch'
        self._batch_strength, self._timing_ref_mode = {'timing': 100., 'pitch': 88.}, ''
        self._studio_amounts = {'smooth': 50., 'gainTarget': -18., 'gainSmooth': 45., 'volume': 85.}
        self._pitch_draw, self._pitch_tool, self._pitch_snap = False, 'note', True
        self._show_score_background, self._midi_audition = True, False
        self._selected_notes, self._prep_scores = (), ()
        self._variant, self._active_variant, self._solo = 'original', '', ''
        self._intent = self._loop = self._follow_hold = False
        self._follow_playhead = True
        self._last_nav_action = 'selection'
        self._position = 0.
        self._session = self._session_geometry = self._current_key = self._requested = self._seek_serial = None
        self._cache = OrderedDict()
        self._notice, self._error, self._export, self._scratch = '', False, None, None
        self._reconnect_guard = DeviceReconnectGuard()
        self._closing_sessions = []
        self._closed = False
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._clock)
        from vwa.ui.quick_list_model import VwaListModel
        self._tracks_model = VwaListModel(lambda row: row.get('id', ''), self)
        self.tracksChanged.connect(self._sync_tracks_model)

    def _sync_tracks_model(self):
        self._tracks_model.sync_rows(self.tracks)

    @Property(QObject, constant=True)
    def tracksModel(self):
        return self._tracks_model

    @Property(bool, notify=changed)
    def dirty(self):
        return self.project != self._saved

    @property
    def source_paths(self):
        project = self.project
        return tuple(track.path for track in project.tracks) + ((project.score.path,) if project.score else ())

    @Property(float, notify=positionChanged)
    def position(self):
        return self._position

    @Property(bool, notify=splitAvailabilityChanged)
    def canSplitAtPlayhead(self):
        return self._can_split_at_playhead(self.project.track(self._selected))

    def _publish_split_availability(self):
        available = self.canSplitAtPlayhead
        if available != self._can_split:
            self._can_split = available
            self.splitAvailabilityChanged.emit()

    @Property('QVariantMap', notify=activityChanged)
    def activity(self):
        return self.worker.activity or self.monitor_worker.activity

    @Property('QVariantMap', notify=changed)
    def view(self):
        return _review_svc.build_view(
            project=self.project,
            selected_id=self._selected,
            selection=self._selection,
            suggestions=self._suggestions,
            resolved=self._resolved,
            issue_index=self._issue,
            timing_pose_fn=self._timing_pose,
            track_row_fn=self._track_row,
            lyric_row_fn=self._lyric_row,
            effective_timing_ref_mode=self._effective_timing_ref_mode(),
            gain_view_fn=self._gain_view,
            can_split_fn=self._can_split_at_playhead,
            score_recommendations_fn=self._score_recommendations,
            path_str=str(self._path or ''),
            dirty=self.dirty,
            batch_strength=self._batch_strength,
            view_first=self._view_first,
            view_span=self._view_span,
            mode=self._mode,
            inspector_open=self._inspector_open,
            inspector_section=self._inspector_section,
            pitch_draw=self._pitch_draw,
            pitch_tool=self._pitch_tool,
            pitch_snap=self._pitch_snap,
            show_score_background=self._show_score_background,
            midi_audition=self._midi_audition,
            selected_notes=self._selected_notes,
            variant=self._variant,
            active_variant=self._active_variant,
            solo=self._solo,
            playing=self._intent,
            loop=self._loop,
            follow_playhead=self._follow_playhead,
            loading=bool(self.monitor_worker.kind),
            busy=bool(self.worker.kind),
            notice=self._notice,
            error=self._error,
            has_undo=self._history.can_undo,
            has_redo=self._history.can_redo,
            export_str=str(self._export or ''),
            prep_scores=self._prep_scores,
            focus_revision=getattr(self, '_focus_revision', 0),
        )

    @Property('QVariantMap', notify=changed)
    def studio(self):
        track = self.project.track(self._selected)
        score = self.project.score
        tempo = getattr(score, 'bpm', None)
        return {**self._studio_amounts, **self._batch_strength,
                'tempo': float(tempo) if isinstance(tempo, (float, int)) else 120.,
                'timingChoice': self._timing_ref_mode,
                'timingReferenceName': ref.name if track and (ref := self.project.reference(track)) else '',
                'enabledVocals': sum(t.role == 'vocal' and not t.muted for t in self.project.tracks),
                'gainRows': [{'start': edit.start, 'end': edit.end, 'gain': edit.value,
                              'points': [list(point) for point in edit.points]}
                             for edit in self.project.edits_for(track.id, 'gain')] if track else []}

    @Slot(str, float)
    def setStudioAmount(self, key, value):
        if key in self._batch_strength:
            self.setBatchStrength(key, value)
            return
        bounds = {'smooth': (0., 100.), 'gainTarget': (-30., -12.),
                  'gainSmooth': (10., 120.), 'volume': (0., 100.)}
        if key not in bounds:
            return
        low, high = bounds[key]
        value = max(low, min(high, number(value)))
        if self._studio_amounts[key] != value:
            self._studio_amounts[key] = value
            if key == 'volume' and self._session:
                self._session.set_volume(value)
            self.changed.emit()

    @Slot()
    def openHardwareSettings(self):
        self.parent().openSettingsTab('hardware')

    @Slot(int)
    def focusStudioIssue(self, index):
        mode = self._mode
        self.focusIssue(index)
        if self._mode != mode:
            self._mode = mode
            self.changed.emit()

    @Slot(str, str)
    def setStudioPart(self, identity, value):
        track = self.project.track(identity)
        if not track or value not in ('lead', 'harmony', 'backing'):
            return
        if value == 'backing':
            self.trackRole(identity, 'backing')
            return
        if track.role == 'backing':
            self.trackRole(identity, 'vocal')
        self.trackPart(identity, '主唱' if value == 'lead' else '和声')
        if value == 'lead':
            self.setGuide(identity)

    @staticmethod
    def _collect_prepared_assets(groups):
        prep_assets = [row for group in groups if group['stage'] == 'preparation' for row in group['files']]
        score_assets = [row for group in groups if group['stage'] in ('preparation', 'tuning') for row in group['files']]
        source = {Path(row['path']).stem.casefold(): Path(row['path']) for row in prep_assets
                  if Path(row['path']).suffix.casefold() in ('.wav', '.flac')}
        vocals = (source.get('lead') or source.get('vocals'), source.get('backing'))
        entries = [(path, 'vocal') for path in vocals if path and path.is_file()]
        if 'instrumental' in source and source['instrumental'].is_file():
            entries.append((source['instrumental'], 'backing'))
        from vwa.chorus.chorus_project import SCORE_SUFFIXES

        scores = [Path(row['path']) for row in score_assets
                  if Path(row['path']).suffix.casefold() in SCORE_SUFFIXES and Path(row['path']).is_file()]
        score_path = next((path for path in scores if path.name.casefold() == 'voices.mid'),
                          scores[0] if scores else None)
        return entries, score_path

    def openPreparedJob(self, job):
        """Load stems and reference score from a prepared song directory in one atomic pass."""
        if self.worker.kind:
            return
        if self.dirty:
            self._say('请先保存当前修音修改，再打开新素材。', error=True)
            return
        from vwa.ui.quick_song_workspace import _song_files
        try:
            job_path = Path(job).resolve()
            project_doc = resolve_paths(job_path, read_project(job_path))
            groups = _song_files(job_path, project_doc)
        except (OSError, ValueError):
            groups = self.parent().songs.files
        entries, score_path = self._collect_prepared_assets(groups)
        if not entries and not score_path:
            self._say('当前歌曲没有可带入的分轨或参考谱。')
            return

        def work(stop, send):
            from vwa.chorus.chorus_analysis import feature_track
            check = lambda: _check(stop)
            tracks, features = [], {}
            for index, (path, role) in enumerate(entries):
                _meter(send, 'analyze', index, len(entries), f'读取音频 · {path.name}')
                track = Recording.read(path, role)
                features[track.sha] = feature_track(track, check)
                tracks.append(track)
            score = Score.read(score_path) if score_path else None
            return tracks, features, score

        def done(result):
            tracks, features, score = result
            fresh = ChorusProject.fresh().add(tracks) if tracks else ChorusProject.fresh()
            if score:
                fresh, _alignment = self._auto_bind_score(fresh, score)
            self._replace(fresh, features, None)
            self._say('已带入当前歌曲的分轨与可用参考谱。')

        self._start('import', '正在带入当前歌曲的素材', work, done)

    def _prepared_import(self):
        songs = self.parent().songs
        current, groups = songs.current, songs.files
        entries, score_path = self._collect_prepared_assets(groups)
        known = {Path(t.path) for t in self.project.tracks}
        entries = [(path, role) for path, role in entries if path not in known]
        if self.project.score:
            score_path = None
        files = [(str(path), 'instrumental' if role == 'backing' else 'vocal', 'preparation')
                 for path, role in entries]
        if score_path:
            stage = next((group['stage'] for group in groups if group['stage'] in ('preparation', 'tuning')
                          and any(Path(row['path']) == score_path for row in group['files'])), 'preparation')
            files.append((str(score_path), 'score', stage))
        return (current.get('id', ''), tuple(files)), current.get('title', ''), entries, score_path

    @Slot(result='QVariantMap')
    def previewPreparedSong(self):
        if self.worker.kind:
            return {}
        signature, title, _entries, _score = self._prepared_import()
        job, files = signature
        self._prepared_import_preview = prepared_import_identity(signature)
        if not self._prepared_import_preview:
            self._say('当前歌曲没有新的分轨或参考谱可带入。')
            return {}
        return {'title': title, 'job': job, 'files': [
            {'name': Path(path).name, 'path': path, 'role': role, 'stage': stage}
            for path, role, stage in files]}

    @Slot()
    def discardPreparedSongPreview(self):
        self._prepared_import_preview = None

    @Slot()
    def importPreparedSong(self):
        expected = getattr(self, '_prepared_import_preview', None)
        self._prepared_import_preview = None
        if not expected or self.worker.kind:
            return
        signature, _title, entries, score_path = self._prepared_import()
        if prepared_import_identity(signature) != expected:
            self._say('来源工程或文件清单已变化，请重新查看。', error=True)
            return
        initial = self.project

        def work(stop, send):
            from vwa.chorus.chorus_analysis import feature_track
            check = lambda: _check(stop)
            tracks, features = [], {}
            for index, (path, role) in enumerate(entries):
                _meter(send, 'analyze', index, len(entries), f'读取音频 · {path.name}')
                track = Recording.read(path, role)
                features[track.sha] = feature_track(track, check)
                tracks.append(track)
            score = Score.read(score_path) if score_path and not initial.score else None
            return tracks, features, score

        def done(result):
            if self.project != initial:
                self._say('音轨有新改动，请重新带入当前歌曲的分轨。')
                return
            tracks, features, score = result
            self._features.update(features)
            updated = initial.add(tracks) if tracks else initial
            if score:
                updated, _alignment = self._auto_bind_score(updated, score)
            self._commit(updated)
            self._say('已带入当前歌曲的分轨与可用参考谱。')

        self._start('import', '正在带入当前歌曲的素材', work, done)

    @Slot('QVariantList', str)
    def processStudio(self, requested, scope):
        kinds = set(requested).intersection(('timing', 'pitch', 'gain'))
        if not kinds or scope not in ('all', 'track') or self.worker.kind:
            return
        if kinds == {'gain'}:
            project = self.project
            targets = [track for track in project.tracks if track.role == 'vocal'
                       and (scope == 'all' or track.id == self._selected)]
            target, smooth = (self._studio_amounts[key] for key in ('gainTarget', 'gainSmooth'))

            def work(stop, send):
                from vwa.chorus.chorus_audio import level_project
                return level_project(project, targets, target, smooth, lambda: _check(stop),
                                     lambda i, label: _meter(send, 'analyze', i, len(targets), label))

            def done(updated):
                if self.project == project:
                    self._commit(updated, keep_suggestions=True, variant='processed')
                    self._say('已均衡所选人声的力度。' if updated != project else '没有需要调整力度的唱段。')

            if targets:
                self._start('level', '正在均衡人声力度', work, done)
            return
        analysis = kinds - {'gain'}
        mode = 'both' if len(analysis) == 2 else next(iter(analysis))
        self.analyze(mode, scope, True, True, False, self._batch_strength['timing'],
                     False, self._batch_strength['pitch'], '',
                     studio=(self._studio_amounts['smooth'], 'gain' in kinds,
                             self._studio_amounts['gainTarget'], self._studio_amounts['gainSmooth']))

    @Slot('QVariantList')
    def drawGain(self, stroke):
        if not (track := self._selected_vocal()) or self.worker.kind:
            return
        points = {}
        for point in stroke:
            time, db = number(point['time']), number(point['db'])
            points[max(self.project.start, min(self.project.end, time))] = max(-30., min(18., db))
        knots = tuple(sorted(points.items()))
        if len(knots) < 2 or knots[-1][0] - knots[0][0] < .025:
            return
        first, last = knots[0][0], knots[-1][0]
        edit = Edit(track.id, 'gain', first, last, 0., knots, manual=True)
        self._commit(self.project.replace_region(track.id, 'gain', first, last, (edit,)),
                     keep_suggestions=True, variant='processed')

    @Slot()
    def clearStudioGain(self):
        if not (track := self._selected_vocal()) or self.worker.kind:
            return
        from vwa.chorus.chorus_gain import clear_syllables, take_spans
        first, last = self._selection
        if first < last:
            updated = self.project.replace_region(track.id, 'gain', first, last, ())
            self._commit(clear_syllables(updated, track.id, take_spans(updated, track, (first, last))),
                         keep_suggestions=True)

    @Slot(float, float, float, float, float, float, float)
    def editStudioNote(self, take_start, take_end, start, end, cents, first_ms, last_ms):
        if not (track := self._selected_vocal()) or self.worker.kind:
            return
        try:
            first = max(self.project.start, start + first_ms / 1000.)
            last = min(self.project.end, end + last_ms / 1000.)
            if last - first < .025:
                raise ValueError('请留出至少 25 毫秒的音符长度。')
            updated = self.project
            if cents:
                from vwa.chorus.chorus_notes import shift_vocal_notes
                updated = shift_vocal_notes(updated, track.id, [(take_start, take_end)], cents)
            if first_ms or last_ms:
                points = ((first, mapped_time(updated, track, start)), (last, mapped_time(updated, track, end)))
                timing = Edit(track.id, 'timing', first, last, start - first, points, manual=True)
                updated = updated.replace_region(track.id, 'timing', first, last, (timing,))
            self._commit(updated, keep_suggestions=True, variant='processed')
        except (OSError, ValueError, TypeError):
            self._say('未能调整这个音符，请缩小移动范围。', error=True)

    @Slot(QUrl, bool)
    def exportStudioStems(self, folder, all_tracks):
        if not all_tracks and not self._selected_vocal():
            self._say('请先选择一条人声轨。', error=True)
            return
        self.exportStems(folder, True, variant='processed' if self.project.edits else 'original',
                         vocal_ids=None if all_tracks else (self._selected,))

    @Slot()
    def sendStudioMix(self):
        active = tuple(track.id for track in self.project.tracks if track.role == 'vocal' and not track.muted)
        if active:
            self.sendToMixdown(True, 'processed' if self.project.edits else 'original', False, False, vocal_ids=active)

    def _effective_timing_ref_mode(self):
        return _vm.resolve_timing_ref_mode(self._timing_ref_mode, has_score=bool(self.project.score and self.project.score.lanes))

    @staticmethod
    def _lyric_row(line):
        return _vm.build_lyric_row(line)

    def _track_row(self, track):
        feature = self._features.get(track.sha)
        return {**_vm.build_track_row(self.project, track, feature),
                'audioKey': track.sha if feature is not None else ''}

    @Property('QVariantList', notify=tracksChanged)
    def tracks(self):
        return [self._track_row(track) for track in self.project.tracks]

    @Property('QVariantList', notify=phrasesChanged)
    def phrases(self):
        return _vm.build_phrase_rows(self.project)

    def _say(self, text, *, error=False):
        self._notice, self._error = str(text or ''), error
        self.changed.emit()

    def _queue_edit(self, *, tracks=False):
        if tracks:
            self._sync_tracks_model()
            self._pending_tracks = True
        if not self._edit_publish.isActive():
            self._edit_publish.start()

    def _publish_edits(self):
        if self._pending_tracks:
            self._pending_tracks = False
            self.tracksChanged.emit()
        self.changed.emit()

    def _bounds(self, first, last):
        low, high = self.project.start, self.project.end
        return max(low, min(high, min(first, last))), max(low, min(high, max(first, last)))

    def _require_track(self, identity):
        track = self.project.track(identity)
        if track is None:
            raise ValueError('请选择一条音轨。')
        return track

    def _selected_vocal(self):
        track = self.project.track(self._selected)
        if track is None or track.role != 'vocal' or self._selection[0] >= self._selection[1]:
            return None
        return track

    def _timing_pose(self, track, time):
        current = next((row for row in self.project.edits_for(track.id, 'timing')
                        if row.start <= time < row.end), None)
        candidate = next((row for row in self._suggestions if row.track == track.id
                          and row.kind == 'timing' and row.start <= time < row.end), None)
        return current, candidate

    def _take_span(self, track, first, last):
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        use_timing = variant in ('timing', 'processed')
        a = mapped_time(self.project, track, first) if use_timing else first
        b = mapped_time(self.project, track, nextafter(last, first)) if use_timing else nextafter(last, first)
        if b < a:
            a, b = b, a
        return max(0., a - track.offset), min(track.duration, b - track.offset)

    @staticmethod
    def _tracks_signature(project):
        return (
            project.guide,
            tuple(
                (t.id, t.sha, t.name, t.role, t.part, t.offset, t.duration, t.muted,
                 t.score_lane, t.score_octave, t.timing_ref,
                 project.edits_for(t.id, 'timing'),
                 project.edits_for(t.id, 'take'),
                 sum(e.track == t.id for e in project.edits))
                for t in project.tracks
            ),
        )

    def _commit(self, next_project, *, keep_suggestions=False, variant=None, interactive=False):
        if next_project == self.project:
            if variant in VARIANTS and (variant != self._variant or self._gain_audition):
                self.setVariant(variant)
            return
        if variant in VARIANTS:
            self._variant, self._gain_audition = variant, ''
        self._history.record(self._revision())
        self._restore(next_project, keep_suggestions, interactive=interactive)

    def _revision(self):
        return (self.project, self._suggestions, frozenset(self._resolved), self._issue)

    def _load_revision(self, revision):
        project, self._suggestions, resolved, self._issue = revision
        self._resolved = set(resolved)
        self._selected_notes = ()
        self._restore(project, keep_suggestions=True, interactive=True)

    def _restore(self, project, keep_suggestions=False, *, interactive=False):
        previous, self.project = self.project, project
        self._reset_gain()
        if not keep_suggestions:
            self._suggestions, self._resolved, self._issue = (), set(), -1
        if not project.track(self._selected):
            self._selected = next((track.id for track in project.tracks if track.role == 'vocal'),
                                  project.tracks[0].id if project.tracks else '')
            self._selected_notes = ()
        if self._solo and not project.track(self._solo):
            self._solo = ''
            self.soloChanged.emit()
        if (previous.start, previous.end) != (project.start, project.end):
            if self._mode == 'all':
                self._view_first, self._view_span = project.start, max(.01, project.end - project.start)
            self._selection = self._bounds(*self._selection)
            if self._selection[0] == self._selection[1]:
                self._selection = (project.start, project.end)
            self._set_position(min(project.end, max(project.start, self._position)))
        tracks_changed = self._tracks_signature(previous) != self._tracks_signature(project)
        if interactive:
            self._publish_viewport()
            self._queue_edit(tracks=tracks_changed)
        else:
            # The choices must be current before bindings select their current index.
            if tracks_changed:
                self.tracksChanged.emit()
            self.changed.emit()
        if previous.phrases != project.phrases:
            self.phrasesChanged.emit()
        if self._session or self._intent:
            self._request_audio()

    def _replace(self, project, features, path):
        self._edit_publish.stop()
        self._pending_tracks = False
        self._stop_session()
        if self.monitor_worker.kind:
            self.monitor_worker.cancel()
        self._requested = None
        self._cache.clear()
        self._curves.clear()
        self._notes_cache.clear()
        self._pitch_observations.clear()
        self._match_cache.clear()
        self._rec_cache.clear()
        self._speech.clear()
        self._lyric_inputs.clear()
        self._features = features
        self._path = path
        self._saved = project
        self._history.clear()
        self._mode, self._variant = 'all', 'original'
        if self._solo:
            self._solo = ''
            self.soloChanged.emit()
        self._inspector_section, self._pitch_draw = 'batch', False
        self._timing_ref_mode = ''
        self._pitch_tool, self._selected_notes = 'note', ()
        self._midi_audition = False
        self._follow_hold = False
        self._last_nav_action = 'selection'
        self._selection = (project.start, project.end)
        self._view_first, self._view_span = project.start, max(.01, project.end - project.start)
        self._export = None
        self._set_position(project.start)
        self._restore(project)
        self.tracksChanged.emit()

    def _start(self, kind, label, work, done, *, on_error=None):
        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return False
        self._notice, self._error = '', False

        def finish(value, error):
            if isinstance(error, InterruptedError):
                self._say('已取消。')
                if on_error is not None:
                    on_error(error)
            elif error is not None:
                self._say(error, error=True)
                if on_error is not None:
                    on_error(error)
            else:
                done(value)

        return self.worker.start('chorus-' + kind, work, finish, label=label, route='chorus')

    @Slot(bool)
    def newProject(self, replace_dirty=False):
        if self.worker.kind or self.dirty and not replace_dirty:
            return
        self._replace(ChorusProject.fresh(), {}, None)
        self._say('新建修音工程')

    def load_song_project(self, document):
        path = document.get('source_path', '')
        if path and Path(path).is_file() and Path(path).suffix.casefold() == '.vwachorus':
            self._open_project(path)
        elif document.get('editor'):
            def work(stop, send):
                from vwa.chorus.chorus_analysis import feature_track
                check = lambda: _check(stop)
                project = ChorusProject.from_document(document['editor'], check,
                                                       lambda name: send(f'正在读取 {name}…'))
                return project, {track.sha: feature_track(track, check) for track in project.tracks}

            def finish(result):
                project, features = result
                self._replace(project, features, None)

            self._start('open', '正在打开修音工程', work, finish)
        else:
            self.newProject()

    def _open_project(self, source, *, replace_dirty=False, target_path=None, mark_dirty=False,
                      label='正在打开修音工程', notice='已打开修音工程', on_finished=None):
        if self.dirty and not replace_dirty:
            return
        try:
            path = _path(source)
            resolved_target = _path(target_path) if str(target_path or '').strip() else (None if mark_dirty else path)
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            if on_finished is not None:
                on_finished(False, str(error))
            return

        def work(stop, send):
            from vwa.chorus.chorus_analysis import feature_track
            check = lambda: _check(stop)
            progress = lambda name: send(f'核对素材 · {name}')
            from vwa.app.common import output_directory
            song = song_directory(path, output_directory())
            saved = resolve_paths(song, read_project(song)['chorus']) if not mark_dirty else {}
            if saved.get('source_path') == str(path) and saved.get('editor'):
                job = ChorusProject.from_document(saved['editor'], check, progress)
            else:
                job = ChorusProject.open(path, check, progress)
            features = {}
            for index, track in enumerate(job.tracks):
                _meter(send, 'analyze', index, len(job.tracks), f'读取波形 · {track.name}')
                features[track.sha] = feature_track(track, check)
            check()
            return job, features

        def done(result):
            job, features = result
            self._replace(job, features, resolved_target)
            if mark_dirty:
                self._saved = ChorusProject.fresh()
                self.changed.emit()
            self._say(notice)
            if on_finished is not None:
                on_finished(True, '')

        on_err = (lambda err: on_finished(False, str(err))) if on_finished is not None else None
        if not self._start('open', label, work, done, on_error=on_err) and on_finished is not None:
            on_finished(False, '请等待当前合唱操作完成。')

    @Slot(QUrl, bool)
    def openProject(self, url, replace_dirty=False):
        self._open_project(url, replace_dirty=replace_dirty)

    def openRecoveredDraft(self, draft_path, source_path='', on_finished=None):
        self._open_project(draft_path, replace_dirty=True, target_path=source_path, mark_dirty=True,
                           label='正在恢复修音草稿', notice='已恢复上次未保存的修音草稿', on_finished=on_finished)

    @Slot(QUrl)
    def saveProject(self, url=QUrl()):
        try:
            path = _path(url) if not url.isEmpty() else self._path
            if path is None:
                raise ValueError('请选择保存位置。')
            if path == self._path or path.name.endswith('.vwachorus'):
                target = path
            else:
                target = path.with_name(path.name + '.vwachorus')
            self.project.save(target)
            self._path, self._saved = target, self.project
            songs = getattr(self.parent(), 'songs', None)
            if songs is not None and hasattr(songs, 'record_stage_output'):
                doc = self.project.to_document()
                songs.record_stage_output(
                    'chorus',
                    {'source_path': str(target), 'tracks': doc['tracks'],
                     'midi_ref_path': self.project.score.path if self.project.score else '',
                     'editor': doc},
                    source=target,
                )
            self._say('已保存修音工程')
        except (OSError, ValueError) as error:
            self._say(error, error=True)

    @Slot(result=bool)
    def saveProjectAuto(self):
        """Save unsaved chorus changes without popping a file dialog."""
        if not self.dirty or not self.project.tracks:
            return True
        try:
            target = self._path
            songs = getattr(self.parent(), 'songs', None)
            if target is None:
                existing = (songs.existing_song_for(self.project.tracks[0].path)
                            if songs is not None and hasattr(songs, 'existing_song_for') else None)
                if existing is not None:
                    target = existing / 'chorus.vwachorus'
                else:
                    from vwa.state import draft_recovery
                    draft_recovery.write_chorus_draft(self.project, source_path=str(self.project.tracks[0].path))
                    self._saved = self.project
                    self.changed.emit()
                    self._say('已自动保存修音草稿')
                    return True
            self.project.save(target)
            self._path, self._saved = target, self.project
            if songs is not None and hasattr(songs, 'record_stage_output'):
                doc = self.project.to_document()
                songs.record_stage_output(
                    'chorus',
                    {'source_path': str(target), 'tracks': doc['tracks'],
                     'midi_ref_path': self.project.score.path if self.project.score else '',
                     'editor': doc},
                    source=target,
                )
            self.changed.emit()
            self._say('已自动保存修音工程')
            return True
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return False

    @Slot(str)
    def nameProject(self, name):
        self._commit(replace(self.project, title=name.strip() or '未命名修音'), keep_suggestions=True)

    @Slot(str, 'QVariantList')
    def importAudio(self, role, urls):
        self._import_audio(role, urls)

    @Slot(QUrl)
    def importPhraseReference(self, url):
        if not self._selected_vocal() or self._selection[1] <= self._selection[0]:
            self._say('请选择要核对的人声唱段。', error=True)
            return
        self._import_audio('guide', (url,), self._selection)

    def _import_audio(self, role, urls, reference_span=None):
        from vwa.chorus.chorus_precision import update_phrase

        initial = self.project

        def bind_reference(project, track):
            try:
                updated = update_phrase(project, reference_span, reference=track.id)
            except ValueError as error:
                self._say(error, error=True)
                return
            self._commit(updated)
            self._say('已设为本唱段参照')

        try:
            paths = tuple(dict.fromkeys(_path(value) for value in urls))
            if reference_span:
                loaded = next((track for track in initial.tracks if track.role == 'guide'
                               and Path(track.path) == paths[0]), None)
                if loaded:
                    loaded.check_source()
                    bind_reference(initial, loaded)
                    return
            known = {Path(track.path) for track in self.project.tracks if track.role == role}
            paths = tuple(path for path in paths if path not in known)
            if not paths:
                self._say('所选音频已在此类音轨中。')
                return
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return

        def work(stop, send):
            from vwa.chorus.chorus_analysis import feature_track

            check = lambda: _check(stop)
            tracks, features = [], {}
            for index, path in enumerate(paths):
                check()
                _meter(send, 'analyze', index, len(paths), f'读取波形 · {path.name}')
                track = Recording.read(path, role)
                if reference_span:
                    track = replace(track, muted=True, phrase_reference_only=True)
                features[track.sha] = feature_track(track, check)
                tracks.append(track)
            check()
            return tracks, features

        def done(result):
            tracks, features = result
            self._features.update(features)
            if reference_span:
                if self.project != initial:
                    self._say('工程已变化，请重新导入此唱段的参照。')
                    return
                bind_reference(initial.add(tracks), tracks[0])
                return
            project = self.project.add(tracks)
            if role == 'guide':
                project = replace(project, guide=tracks[0].id)
            if role == 'vocal' and project.score and len(project.score.lanes) == 1:
                only_lane = project.score.lanes[0].id
                for t in tracks:
                    project = project.update_track(t.id, score_lane=only_lane)
            self._commit(project)
            wet_names = [t.name for t in tracks if t.role == 'vocal' and features.get(t.sha) and features[t.sha].wet_warning]
            if wet_names:
                self._say(f'已导入 {len(tracks)} 路音频（检测到 {", ".join(wet_names[:2])} 含明显立体声混响，建议优先用无混响纯干声修音）')
            else:
                self._say(f'已导入 {len(tracks)} 路音频')

        self._start('import', '正在导入录音', work, done)

    def _auto_bind_score(self, project, score):
        """Auto-bind vocal tracks to a newly loaded score and align offset/octave when curves exist."""
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_score_match import estimate_score_alignment, recommend_score_lanes

        updated = replace(project, score=score, tracks=tuple(
            replace(track, score_lane='', score_octave=0) for track in project.tracks))
        curves = {t.id: self._curves[k] for t in updated.tracks
                  if t.role == 'vocal' and (k := recording_key(updated, t)) in self._curves}
        if len(score.lanes) == 1:
            only_lane = score.lanes[0].id
            for track in updated.tracks:
                if track.role == 'vocal':
                    updated = updated.update_track(track.id, score_lane=only_lane)
        elif score.lanes:
            recs = recommend_score_lanes(updated, curves)
            for track in updated.tracks:
                if track.role == 'vocal' and recs.get(track.id):
                    top = recs[track.id][0]
                    updated = updated.update_track(
                        track.id, score_lane=top['laneId'],
                        score_octave=int(top.get('recommendedOctave', 0)))
        aligned_note = ''
        if curves:
            aligned = estimate_score_alignment(updated, curves)
            if aligned['tracks'] and aligned['coverage'] >= .28 and aligned['median_err'] <= 2.4:
                updated = replace(updated, score=replace(updated.score, offset=aligned['offset']))
                for tid, info in aligned['tracks'].items():
                    updated = updated.update_track(tid, score_lane=info['laneId'], score_octave=info['octave'])
                aligned_note = f'，已自动对齐偏移 {aligned["offset"]:+.2f}s'
        return updated, aligned_note

    @Slot(QUrl)
    def importScore(self, url):
        try:
            path = _path(url)
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return

        def work(stop, _send):
            score = Score.read(path)
            _check(stop)
            return score

        def done(score):
            project, aligned_note = self._auto_bind_score(self.project, score)
            self._commit(project)
            bound_count = sum(1 for t in project.tracks if t.role == 'vocal' and t.score_lane)
            if bound_count:
                self._say(f'已载入 {len(score.lanes)} 条谱轨并自动关联 {bound_count} 轨人声{aligned_note}。')
            else:
                self._say(f'已载入 {len(score.lanes)} 条谱轨，导入人声后即可显示背景 MIDI 参照。')

        self._start('score', '正在读取谱轨和速度', work, done)

    @Slot(float)
    def offsetScore(self, span):
        if self.project.score:
            self._commit(replace(self.project, score=replace(self.project.score, offset=number(span))))

    @Slot(bool)
    def setShowScoreBackground(self, enabled):
        flag = bool(enabled)
        if self._show_score_background != flag:
            self._show_score_background = flag
            self.changed.emit()

    @Slot(bool)
    def setMidiAudition(self, enabled):
        flag = bool(enabled)
        if self._midi_audition != flag:
            self._midi_audition = flag
            self.changed.emit()
            if self._session or self._intent:
                self._request_audio()

    @Slot(str, int)
    def setTrackScoreOctave(self, identity, semitones):
        val = int(semitones)
        if val not in (-24, -12, 0, 12, 24):
            val = max(-24, min(24, round(val / 12) * 12))
        track = self.project.track(identity)
        if track and track.score_octave != val:
            self._commit(self.project.update_track(identity, score_octave=val))
            self._say(f'已将 {track.name} 的谱轨参照调整为 {val:+d} 半音' if val else f'已恢复 {track.name} 的原八度谱轨参照')

    @Slot(str)
    def selectTrack(self, identity):
        if self.project.track(identity):
            self._select(identity, self._selection)
            self._issue = -1
            self.changed.emit()

    @Slot(str, str)
    def trackPart(self, identity, name):
        if self.project.track(identity):
            self._commit(self.project.update_track(identity, part=name.strip()), keep_suggestions=True)

    @Slot(str, str)
    def trackName(self, identity, name):
        if self.project.track(identity) and name.strip():
            self._commit(self.project.update_track(identity, name=name.strip()), keep_suggestions=True)

    @Slot(str, float)
    def offsetTrack(self, identity, seconds):
        if self.project.track(identity):
            self._commit(self.project.update_track(identity, offset=number(seconds)), interactive=True)

    @Slot(str, str)
    def trackRole(self, identity, role):
        track = self.project.track(identity)
        if track and role in ROLES and track.role != role:
            if any(row.source == identity for row in self.project.edits):
                self._say('这条备选录音正在使用，请先还原相应唱段。', error=True)
                return
            project = self.project.update_track(identity, role=role)
            if role != 'vocal':
                project = replace(project, edits=tuple(row for row in project.edits if row.track != identity))
            if role in ('take', 'backing') and project.guide == identity:
                updated = replace(project, guide='', tracks=())
                project = replace(updated.add(project.tracks), rate=project.rate)
            self._commit(project)

    @Slot(str, str)
    def bindScore(self, identity, lane):
        score = self.project.score
        if self.project.track(identity) and (not lane or score and any(item.id == lane for item in score.lanes)):
            self._commit(self.project.update_track(identity, score_lane=lane))

    @Slot(str)
    def setGuide(self, identity):
        track = self.project.track(identity)
        if track and track.role in ('vocal', 'guide'):
            self._commit(replace(self.project, guide=identity))

    @Slot(str, str)
    def bindTime(self, identity, reference):
        if self.project.track(identity) and (not reference or self.project.track(reference)) and identity != reference:
            self._commit(self.project.update_track(identity, timing_ref=reference))

    @Slot(str)
    def removeTrack(self, identity):
        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return
        if self.project.track(identity):
            self._commit(self.project.remove(identity))

    @Slot(str)
    def mute(self, identity):
        track = self.project.track(identity)
        if track:
            self._commit(self.project.update_track(identity, muted=not track.muted),
                         keep_suggestions=True, interactive=True)

    @Property(str, notify=soloChanged)
    def soloTrack(self):
        return self._solo

    @Slot(str)
    def solo(self, identity):
        if self.project.track(identity):
            was_auditioning = bool(self._gain_audition)
            self._gain_audition = ''
            self._solo = '' if self._solo == identity else identity
            self.soloChanged.emit()
            if was_auditioning:
                self._queue_edit()
            if self._session or self._intent:
                self._request_audio()

    @Slot()
    def undo(self):
        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return
        if self._history.undo(self._revision(), self._load_revision):
            self._notice, self._error = '已撤销', False

    @Slot()
    def redo(self):
        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return
        if self._history.redo(self._revision(), self._load_revision):
            self._notice, self._error = '已重做', False

    @Slot(str)
    def setMode(self, mode):
        if mode not in ('all', 'phrase', 'pitch'):
            return
        self._mode = mode
        if mode == 'all':
            self._view_first, self._view_span = self.project.start, max(.01, self.project.end - self.project.start)
        else:
            left, right = self._selection
            whole_wide = self._selection == (self.project.start, self.project.end) and right - left > 18.
            follow_pos = (
                whole_wide
                or self._intent
                or (self._last_nav_action == 'playhead' and not (left - .30 <= self._position <= right + .30))
            )
            if follow_pos:
                match = next((phrase for phrase in self.project.phrases
                              if phrase.start <= self._position < phrase.end), None)
                if match is not None:
                    left, right = match.start, match.end
                    if whole_wide or mode == 'phrase':
                        self._select(self._selected, (left, right))
                else:
                    left, right = self._bounds(self._position - 1.5, self._position + 5.5)
                    if whole_wide:
                        self._select(self._selected, (left, right))
            self._set_viewport(left - .30, max(.6, right - left + .60))
        self.changed.emit()

    def _set_viewport(self, first, span):
        total = max(.01, self.project.end - self.project.start)
        self._view_span = max(min(.35, total), min(span, total))
        self._view_first = max(self.project.start, min(first, self.project.start + total - self._view_span))

    def _follow_position(self, position, *, lead_ratio=.15, edge_ratio=.90):
        if not self._follow_playhead or self._follow_hold:
            return False
        total = max(.01, self.project.end - self.project.start)
        if self._view_span >= total - .01:
            return False
        left = self._view_first
        right = left + self._view_span
        if position < left or position > left + self._view_span * edge_ratio or position > right:
            previous = self._view_first
            self._set_viewport(position - self._view_span * lead_ratio, self._view_span)
            return abs(self._view_first - previous) > 1e-6
        return False

    viewFirst = Property(float, lambda self: self._view_first, notify=viewportChanged)
    viewSpan = Property(float, lambda self: self._view_span, notify=viewportChanged)

    def _publish_viewport(self):
        if ((self._view_first, self._view_span) != self._published_viewport
                and not self._viewport_publish.isActive()):
            self._viewport_publish.start()

    def _flush_viewport(self):
        viewport = (self._view_first, self._view_span)
        if viewport != self._published_viewport:
            self._published_viewport = viewport
            self.viewportChanged.emit()
            self._viewport_settle.start()

    @Slot(float, float)
    def viewport(self, first, span):
        self._set_viewport(number(first), number(span))
        self._publish_viewport()

    @Slot(float, float)
    def zoomViewportAt(self, factor, anchor_time):
        total, old_span = max(.01, self.project.end - self.project.start), max(.01, self._view_span)
        anchor = max(self.project.start, min(self.project.end, number(anchor_time)))
        new_span = max(min(.35, total), min(total, old_span * max(.1, min(10., number(factor)))))
        self.viewport(anchor - max(0., min(1., (anchor - self._view_first) / old_span)) * new_span, new_span)

    @Slot(float)
    def panViewport(self, delta_seconds):
        self.viewport(self._view_first + number(delta_seconds), self._view_span)

    @Slot(bool)
    def setFollowPlayhead(self, enabled):
        flag = bool(enabled)
        if self._follow_playhead != flag:
            self._follow_playhead = flag
            if flag:
                self._follow_position(self._position, lead_ratio=.25, edge_ratio=1.0)
            self.changed.emit()

    @Slot(bool)
    def setFollowHold(self, held):
        self._follow_hold = bool(held)

    @Slot(str)
    def inspectorSection(self, section):
        if section in ('phrase', 'gain', 'batch', 'track') and section != self._inspector_section:
            self._inspector_section = section
            if section != 'gain':
                self.stopGainAudition()
            self.changed.emit()

    @Slot()
    def toggleInspector(self):
        self._inspector_open = not self._inspector_open
        if not self._inspector_open:
            self.stopGainAudition()
        self.changed.emit()

    @Slot(bool)
    def pitchDraw(self, enabled):
        self.setPitchTool('draw' if enabled else 'note')

    @Slot(str)
    def setPitchTool(self, tool):
        if tool not in ('note', 'split', 'draw'):
            return
        draw = tool == 'draw'
        if self._pitch_tool != tool or self._pitch_draw != draw:
            self._pitch_tool = tool
            self._pitch_draw = draw
            self.changed.emit()

    @Slot(bool)
    def setPitchSnap(self, enabled):
        flag = bool(enabled)
        if self._pitch_snap != flag:
            self._pitch_snap = flag
            self.changed.emit()

    @Slot(str)
    def setPitchEngine(self, engine):
        if engine in PITCH_ENGINES and not self.worker.kind and engine != self.project.pitch_engine:
            self._commit(replace(self.project, pitch_engine=engine), keep_suggestions=True)
            self._say('已切换修音引擎')

    @Slot()
    def refreshPreparationScores(self):
        def work(stop, _send):
            from vwa.chorus.chorus_score_match import preparation_score_candidates

            return preparation_score_candidates(check=stop.is_set)

        def done(rows):
            self._prep_scores = tuple(rows)
            self.changed.emit()
            if rows:
                self._say(f'找到 {len(rows)} 份准备任务谱轨')
            else:
                self._say('未找到已核验的准备任务 MIDI 或工程')

        self._start('prep-scores', '正在读取准备任务谱轨', work, done)

    @Slot(str, str, str)
    def importPreparationScore(self, path_text, source_kind='preparation_draft', label=''):
        try:
            path = _path(path_text)
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return

        candidate = next((row for row in self._prep_scores if Path(row['path']) == path), None)

        def work(stop, _send):
            if candidate is not None:
                from vwa.app.vwa_io import cached_file_hash
                from vwa.state import task_contract

                artifact_id = candidate['artifactId']
                rows = task_contract.inspect(candidate['jobId'], verify=False, check=stop.is_set,
                                             artifact_ids=(artifact_id,))
                current = next((row for row in rows if row['id'] == artifact_id), {})
                if (current.get('state') != 'unchecked' or Path(current.get('path', '')) != path
                        or cached_file_hash(path, check=stop.is_set) != current.get('sha256')):
                    raise ValueError('准备任务谱轨已更改，请刷新列表后重试。')
            score = Score.read(path, source_kind=source_kind or 'preparation_draft', source_label=label or path.name)
            _check(stop)
            return score

        def done(score):
            project, aligned_note = self._auto_bind_score(self.project, score)
            self._commit(project)
            if score.confirmed:
                self._say(f'已载入 {len(score.lanes)} 条谱轨并自动关联人声{aligned_note}。')
            else:
                self._say(f'已载入准备提取草稿（{len(score.lanes)} 条谱轨）{aligned_note}，请先核对起点和声部再确认。')

        self._start('score', '正在读取准备任务谱轨', work, done)

    @Slot(bool)
    def confirmScore(self, confirmed):
        score = self.project.score
        if score is None or score.confirmed == bool(confirmed):
            return
        self._commit(replace(self.project, score=replace(score, confirmed=bool(confirmed))))
        self._say('已确认乐谱起点与声部，可参与批量修音' if confirmed else '已恢复为草稿乐谱')

    @Slot()
    def applyRecommendedScoreLanes(self):
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_score_match import recommend_score_lanes

        score = self.project.score
        if not score or not score.lanes:
            return
        curves = {t.id: self._curves[k] for t in self.project.tracks
                  if (k := recording_key(self.project, t)) in self._curves}
        recs = recommend_score_lanes(self.project, curves)
        project = self.project
        bound = 0
        for track in project.tracks:
            if track.role != 'vocal':
                continue
            rows = recs.get(track.id)
            if rows and (not track.score_lane or track.score_octave != int(rows[0].get('recommendedOctave', 0))):
                project = project.update_track(
                    track.id,
                    score_lane=track.score_lane or rows[0]['laneId'],
                    score_octave=int(rows[0].get('recommendedOctave', 0)),
                )
                bound += 1
        if bound:
            self._commit(project)
            self._say(f'已为 {bound} 条人声推荐绑定谱轨与八度')
        else:
            self._say('当前没有待绑定的空闲人声轨')

    @Slot()
    def inspectPitch(self):
        from vwa.chorus.chorus_audio import recording_key

        project = self.project
        track = project.track(self._selected)
        if self.worker.kind or track is None or track.role != 'vocal':
            return
        key = recording_key(project, track)
        if key in self._curves:
            return
        cache = self._cache_dir()

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import estimate_many

            check = lambda: _check(stop)
            with _analysis_sources(project, (track,), cache, self._features.copy(), check, send) as (audio, _, added):
                curves = estimate_many((audio[track.id],), cache, check, lambda i, label:
                                       _meter(send, 'analyze', i, 1, label))
            check()
            return curves[track.id], added

        def done(result):
            curve, added = result
            self._features.update(added)
            self._curves[key] = curve
            self._say('已显示实测音高。')

        self._start('inspect-pitch', '正在分析实测音高', work, done)

    @Slot()
    def autoAlignScore(self):
        """Auto-estimate global MIDI time offset and per-track octave shift from vocal pitch curves."""
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_score_match import estimate_score_alignment

        project = self.project
        if not project.score or not project.score.lanes:
            self._say('请先导入 MIDI 或调音工程作为谱轨参照。', error=True)
            return
        vocals = tuple(t for t in project.tracks if t.role == 'vocal')
        if not vocals:
            self._say('请先导入至少一条人声音轨。', error=True)
            return
        known = {t.id: self._curves[k] for t in vocals if (k := recording_key(project, t)) in self._curves}
        cache = self._cache_dir()

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import estimate_many

            check = lambda: _check(stop)
            with _analysis_sources(project, vocals, cache, self._features.copy(), check, send) as (audio, _, added):
                missing = tuple(audio[t.id] for t in vocals if t.id not in known)
                if missing:
                    known.update(estimate_many(missing, cache, check, lambda i, label:
                                               _meter(send, 'analyze', i, len(missing), label)))
            check()
            return estimate_score_alignment(project, known), known, added

        def done(result):
            aligned, found, added = result
            self._features.update(added)
            self._curves.update({recording_key(project, t): found[t.id] for t in vocals if t.id in found})
            if self.project != project:
                self._say('工程已变化，请重新对齐乐谱。')
                return
            if not aligned['tracks'] or aligned['coverage'] < .15:
                self._say('未检测到足够的旋律重合，请手动调整乐谱偏移或确认 MIDI 对应同一首歌。', error=True)
                return
            updated = replace(project, score=replace(project.score, offset=aligned['offset']))
            for tid, info in aligned['tracks'].items():
                updated = updated.update_track(tid, score_lane=info['laneId'], score_octave=info['octave'])
            self._commit(updated)
            oct_summary = ', '.join(
                f'{updated.track(tid).name}({info["octave"]:+d}st)'
                for tid, info in aligned['tracks'].items() if updated.track(tid)
            )
            self._say(f'已自动对齐 MIDI 偏移 {aligned["offset"]:+.2f}s（中位误差 {aligned["median_err"]:.2f} 半音 · {oct_summary}）')

        self._start('align-score', '正在自动对齐 MIDI 起点与八度', work, done)

    @Slot()
    @Slot(str)
    @Slot(str, str)
    def autoTuneToScore(self, scope='track', kind='pitch'):
        """One-click MIDI-guided auto pitch and/or timing alignment (auto-extracts F0 & aligns MIDI if needed)."""
        from vwa.chorus.chorus_audio import recording_key

        if kind not in ('pitch', 'timing', 'both'):
            kind = 'pitch'
        project = self.project
        if not project.score or not project.score.lanes:
            self._say('请先导入 MIDI 或调音工程作为修音参照。', error=True)
            return
        selected = project.track(self._selected)
        targets = tuple(
            t for t in project.tracks if t.role == 'vocal' and (
                scope == 'all' or (selected is not None and t.id == selected.id))
        )
        if not targets:
            self._say('请先选择一条人声音轨。', error=True)
            return
        all_vocals = tuple(t for t in project.tracks if t.role == 'vocal')
        known = {t.id: self._curves[k] for t in all_vocals if (k := recording_key(project, t)) in self._curves}
        timing_strength = max(0., min(1., self._batch_strength['timing'] / 100.))
        pitch_strength = max(0., min(1., self._batch_strength['pitch'] / 100.))
        selection = (project.start, project.end)
        cache = self._cache_dir()

        def work(stop, send):
            return _review_svc.run_auto_tune_work(
                project=project, all_vocals=all_vocals, targets=targets, kind=kind,
                selection=selection, timing_strength=timing_strength, pitch_strength=pitch_strength,
                known=known, cached_features=self._features.copy(), cache=cache, stop=stop, send=send,
            )

        def done(result):
            working, suggestions, found, added, aligned_info = result
            self._features.update(added)
            self._curves.update({recording_key(project, t): found[t.id] for t in all_vocals if t.id in found})
            if self.project != project:
                self._say('工程已变化，请重新执行对照 MIDI 修音。')
                return
            next_project, resolved, changed, msg = _review_svc.apply_auto_tune_result(
                working, suggestions, aligned_info, kind=kind,
            )
            self._commit(next_project, keep_suggestions=True, variant='processed' if changed else None)
            self._suggestions, self._resolved, self._issue = suggestions, resolved, -1
            self._say(msg)

        label = '正在对照 MIDI 对齐节奏并修音' if kind == 'both' else ('正在对照 MIDI 对齐节奏' if kind == 'timing' else '正在对照 MIDI 自动修音')
        self._start('midi-autotune', label, work, done)

    def _cached_vocal_notes(self, track):
        if not track:
            return ()
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_notes import segment_vocal_notes

        rec_key = recording_key(self.project, track)
        source = self._curves.get(rec_key)
        if source is None:
            return ()
        note_edits = self.project.note_edits_for(track.id)
        feature = self._features.get(rec_key)
        cache_key = (rec_key, id(source[0]), id(feature), note_edits)
        cached = self._notes_cache.get(cache_key)
        if cached is not None:
            return cached
        notes = segment_vocal_notes(*source, note_edits=note_edits, energy=feature.energy if feature is not None else None)
        if len(self._notes_cache) > 32:
            self._notes_cache.clear()
        self._notes_cache[cache_key] = notes
        return notes

    @Slot(str, float, float, result='QVariantMap')
    def pitchNoteObservations(self, identity, start, end):
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_notes import describe_note_pitch

        track = self.project.track(identity)
        if track is None:
            return {}
        rec_key = recording_key(self.project, track)
        source = self._curves.get(rec_key)
        if source is None:
            return {}
        key = (rec_key, id(source[0]), start, end)
        if key not in self._pitch_observations:
            note = next((n for n in self._cached_vocal_notes(track)
                         if abs(n.start - start) < .0001 and abs(n.end - end) < .0001), None)
            if note is None:
                return {}
            if len(self._pitch_observations) >= 96:
                self._pitch_observations.clear()
            self._pitch_observations[key] = describe_note_pitch(*source, note)
        return self._pitch_observations[key]

    def _score_recommendations(self, track):
        if not track or track.role != 'vocal' or not self.project.score:
            return []
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_score_match import recommend_score_lanes

        rec_key = recording_key(self.project, track)
        score = self.project.score
        has_curve = rec_key in self._curves
        cache_key = (track.id, track.part, track.name, track.offset, rec_key, score.sha, score.offset, has_curve)
        cached = self._rec_cache.get(cache_key)
        if cached is not None:
            return cached
        curves = {track.id: self._curves[rec_key]} if has_curve else {}
        result = recommend_score_lanes(self.project, curves).get(track.id, [])
        if len(self._rec_cache) > 32:
            self._rec_cache.clear()
        self._rec_cache[cache_key] = result
        return result

    def _take_time_at(self, track, display_time, use_timing):
        source = mapped_time(self.project, track, display_time) if use_timing else display_time
        return source - track.offset

    def _display_time_for(self, track, take_time, timing_edits):
        return _review_svc.display_time_for(track, take_time, timing_edits)

    def _can_split_at_playhead(self, track):
        if not track or track.role != 'vocal':
            return False
        from vwa.chorus.chorus_notes import MIN_SPLIT_MARGIN

        notes = self._cached_vocal_notes(track)
        if not notes:
            return False
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        take_pos = self._take_time_at(track, self._position, variant in ('timing', 'processed'))
        return any(n.start + MIN_SPLIT_MARGIN <= take_pos <= n.end - MIN_SPLIT_MARGIN for n in notes)

    @Slot(float, float)
    def selectRange(self, first, last):
        self._select(self._selected, self._bounds(number(first), number(last)))
        self._last_nav_action = 'selection'
        self._issue = -1
        self.changed.emit()

    @Slot(float, float)
    def focusPhrase(self, first, last):
        self.selectRange(first, last)
        self.setMode('phrase')
        self.seek(first)

    @Slot(int)
    def focusIssue(self, index):
        if not 0 <= index < len(self._suggestions):
            return
        row = self._suggestions[index]
        start, end, span, selected_notes, target_pos = _review_svc.compute_issue_focus(
            self.project, row, cached_vocal_notes_fn=self._cached_vocal_notes,
        )
        self._select(row.track, self._bounds(start, end))
        solo_changed = bool(self._solo and self._solo != row.track)
        if solo_changed:
            self._solo = row.track
        self._issue = index
        # Always open the Piano Roll so the user can directly inspect & edit notes/timing against MIDI.
        self._mode = 'pitch'
        self._set_viewport(start - span * .25, span)
        if selected_notes is not None:
            self._selected_notes = selected_notes
        self._last_nav_action = 'issue'
        self._set_position(target_pos)
        if self._session and self._session_geometry == self._geometry():
            self._seek_serial = self._session.seek(self._frame(target_pos))
        self._focus_revision = getattr(self, '_focus_revision', 0) + 1
        self.changed.emit()
        if solo_changed and (self._session or self._intent):
            self._request_audio()

    @Slot(str)
    def setTimingRefMode(self, mode):
        if mode in ('', 'midi', 'lead', 'ensemble') and not self.worker.kind:
            if mode == 'midi' and not (self.project.score and self.project.score.lanes):
                self._say('请先导入 MIDI 或调音工程，再选择“对照 MIDI 谱轨对齐”。', error=True)
                return
            if self._timing_ref_mode != mode:
                self._timing_ref_mode = mode
                self.changed.emit()

    @Slot(str, str, str, bool)
    def setLyrics(self, scope, text, language, confirmed):
        from vwa.chorus.chorus_precision import update_phrase

        identity = self._selected if scope == 'track' else ''
        if scope == 'track' and not self.project.track(identity):
            return
        try:
            project = update_phrase(self.project, self._selection,
                                    line=Lyric(identity, text.strip(), language, bool(confirmed)))
            self._lyric_inputs.pop((identity, self._selection), None)
            self._commit(project)
            self._say('已存入工程' if text.strip() else '已清除该轨歌词')
        except ValueError as error:
            self._say(error, error=True)

    @Slot(str, result=bool)
    def alignmentReady(self, engine):
        return alignment_ready(engine)

    @Slot(str)
    def setAlignmentEngine(self, engine):
        if engine in ALIGNMENT_ENGINES and not self.worker.kind and engine != self.project.alignment_engine:
            self._commit(replace(self.project, alignment_engine=engine))

    @Slot(str)
    def setEnsembleLanguage(self, language):
        if language in ('', *LYRIC_LANGUAGES) and not self.worker.kind and language != self.project.ensemble_language:
            self._commit(replace(self.project, ensemble_language=language))

    @Slot(str, float)
    def setBatchStrength(self, kind, value):
        if kind in self._batch_strength and not self.worker.kind:
            value = max(0., min(100., number(value)))
            if value != self._batch_strength[kind]:
                self._batch_strength[kind] = value
                self.changed.emit()

    @Slot(str, str, str)
    def lyricInput(self, scope, text, language):
        identity = self._selected if scope == 'track' else ''
        self._lyric_inputs[identity, self._selection] = {'text': text, 'language': language}

    @Slot(str, result='QVariantMap')
    def pendingLyricInput(self, scope):
        identity = self._selected if scope == 'track' else ''
        return self._lyric_inputs.get((identity, self._selection), {})

    @Slot(str)
    def phraseReference(self, identity):
        from vwa.chorus.chorus_precision import update_phrase

        track = self.project.track(identity)
        if identity and (track is None or track.role == 'backing' or identity == self._selected):
            return
        try:
            self._commit(update_phrase(self.project, self._selection, reference=identity))
            self._say('已更新此唱段的时间参照')
        except ValueError as error:
            self._say(error, error=True)

    @Slot(str, bool)
    def recognizeLyrics(self, language, whole):
        from vwa.chorus.chorus_speech import SpeechClip, speech_batch
        from vwa.chorus.chorus_precision import merge_speech_drafts

        project = self.project
        track = project.track(self._selected)
        selection = (project.start, project.end) if whole else self._selection
        if not track or track.role == 'backing' or language not in LYRIC_LANGUAGES or selection[1] <= selection[0]:
            self._say('请选择有人声的音轨和唱段。', error=True)
            return
        cache = self._cache_dir()
        cached = self._features.copy()

        def work(stop, send):
            from vwa.chorus.chorus_analysis import phrase_regions
            from vwa.chorus.chorus_project import Phrase

            check = lambda: _check(stop)
            with _analysis_sources(project, (track,), cache, cached, check, send) as (audio, metrics, added):
                anchor = phrase_for(project, selection)
                phrases = (phrase_regions(project, track, metrics[track.id], selection) if whole
                           else (anchor or Phrase(*selection),))
                phrases = tuple(phrase for phrase in phrases
                                if not ((line := phrase.lyric(track.id)) and line.confirmed))
                clips = [SpeechClip(audio[track.id], phrase.start, phrase.end, language) for phrase in phrases]
                found = speech_batch(clips, 'asr', cache, check,
                                     lambda i, label: _meter(send, 'analyze', i, len(clips), label))
            return phrases, found, added

        def done(result):
            phrases, found, added = result
            self._features.update(added)
            if self.project != project:
                self._say('工程已变化，请在当前版本重新识别。')
                return
            try:
                updated, count = merge_speech_drafts(project, track.id, language, phrases, found)
            except ValueError as error:
                self._say(error, error=True)
                return
            self._commit(updated)
            if not phrases:
                self._say('范围内的歌词已核对。')
            elif count:
                self._say(f'写入 {count} 段歌词草稿。请核对后确认。')
            else:
                detail = next((row.get('detail') for row in found if row.get('detail')), '没有识别到可用歌词。')
                self._say(detail)

        self._start('lyrics', '正在识别所选轨歌词', work, done)

    @Slot(str, result='QVariantList')
    def peaks(self, identity):
        track = self.project.track(identity)
        feature = self._features.get(track.sha) if track else None
        return feature.peaks if feature else []

    @Slot(str, result='QVariantMap')
    def curve(self, identity):
        return self.curveWindow(identity, self._view_first, self._view_span)

    @Slot(str, float, float, result='QVariantMap')
    def curveWindow(self, identity, first, span):
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        return _review_svc.build_curve_payload(
            project=self.project,
            identity=identity,
            view_first=first,
            view_span=span,
            curves_map=self._curves,
            variant=variant,
            suggestions=self._suggestions,
            resolved=self._resolved,
            selected_notes=self._selected_notes,
            cached_vocal_notes_fn=self._cached_vocal_notes,
            match_cache=self._match_cache,
        )

    @Slot(str, str, bool, bool, bool, float)
    @Slot(str, str, bool, bool, bool, float, bool, float)
    @Slot(str, str, bool, bool, bool, float, bool, float, str)
    def analyze(self, kind, scope, full, commit, include_review, strength, ensemble=False, pitch_strength=None, timing_ref='', *, studio=None):
        from vwa.chorus.chorus_audio import recording_key

        if kind not in ('timing', 'pitch', 'both'):
            return
        project = self.project
        selected = project.track(self._selected)
        targets = tuple(track for track in project.tracks if track.role == 'vocal' and (
            scope == 'all' or selected is not None and (
                track.id == selected.id or scope == 'part' and selected.part and track.part == selected.part)))
        selection = (project.start, project.end) if full else self._selection
        if not targets or selection[1] - selection[0] < .03:
            self._say('请选择有人声的处理范围。', error=True)
            return
        has_score = bool(project.score and project.score.lanes)
        if timing_ref in ('midi', 'lead', 'ensemble'):
            ref_mode = timing_ref
        else:
            ref_mode = 'ensemble' if ensemble else self._effective_timing_ref_mode()
        if ref_mode == 'midi' and not has_score:
            ref_mode = 'lead'
        use_midi_timing = (ref_mode == 'midi' and kind != 'pitch' and has_score)
        language = (
            (project.ensemble_language or 'ja')
            if (ref_mode == 'ensemble' and full and scope == 'all' and kind != 'pitch')
            else ''
        )
        cached = self._features.copy()
        voice_tracks = tuple(track for track in project.tracks if track.role in ('vocal', 'guide', 'take'))
        all_vocals = tuple(track for track in project.tracks if track.role == 'vocal')
        curves = {track.id: self._curves[key] for track in voice_tracks
                  if (key := recording_key(project, track)) in self._curves}
        speech = dict(self._speech)
        strength = max(0., min(1., number(strength) / 100.))
        pitch_strength = strength if pitch_strength is None else max(0., min(1., number(pitch_strength) / 100.))
        cache = self._cache_dir()

        def work(stop, send):
            result = _review_svc.run_analysis_work(
                project=project, voice_tracks=voice_tracks, all_vocals=all_vocals, targets=targets,
                selection=selection, kind=kind, strength=strength, pitch_strength=pitch_strength,
                has_score=has_score, use_midi_timing=use_midi_timing, language=language,
                cached_features=cached, curves=curves, speech=speech, cache=cache, stop=stop, send=send,
                pitch_smooth=studio[0] / 100. if studio else .5,
            )
            working, phrases, suggestions, found, measured, added, failure = result
            prepared = _review_svc.apply_analysis_result(
                working, phrases, suggestions, failure,
                full=full, language=language, commit=commit, include_review=include_review,
            )
            if studio and studio[1]:
                from vwa.chorus.chorus_audio import level_project
                current, resolved, applied, msg = prepared
                leveled = level_project(current, targets, studio[2], studio[3],
                                        lambda: _check(stop), lambda i, label: _meter(send, 'analyze', i, len(targets), label))
                prepared = leveled, resolved, applied or leveled != current, msg
            return suggestions, found, measured, added, failure, prepared

        def done(result):
            suggestions, found, measured, added, failure, prepared = result
            self._features.update(added)
            self._curves.update({recording_key(project, track): found[track.id]
                                 for track in voice_tracks if track.id in found})
            self._remember_speech(measured)
            if self.project != project:
                self._say('工程已变化，请按当前版本重新生成建议。')
                return
            next_project, resolved, applied, msg = prepared
            self._commit(next_project, keep_suggestions=True, variant='processed' if applied else None)
            self._suggestions, self._resolved, self._issue = suggestions, resolved, -1
            self._say(msg, error=bool(failure))

        self._start('analysis', '正在比较音轨', work, done)

    def _remember_speech(self, measured):
        for key, row in measured.items():
            if row.get('phones') or row.get('text'):
                self._speech[key] = row
                self._speech.move_to_end(key)
        while len(self._speech) > 6000:
            self._speech.popitem(last=False)

    def _apply(self, include_review, indices=None):
        from vwa.chorus.chorus_analysis import apply_suggestions

        individual = indices is not None
        indices = range(len(self._suggestions)) if indices is None else indices
        picked = [(i, self._suggestions[i]) for i in indices if i not in self._resolved
                  and self._suggestions[i].can_apply and (include_review or not self._suggestions[i].review)]
        if not picked:
            return 0
        project = self.project
        count = 0
        for _, row in picked:
            updated = apply_suggestions(project, (row,), manual=individual)
            count += updated != project
            project = updated
        self._commit(project, keep_suggestions=True, variant='processed' if count else None)
        self._resolved.update(i for i, _ in picked)
        return count

    @Slot(bool)
    def applySuggestions(self, include_review):
        self._say(f'已应用 {self._apply(include_review)} 项处理')

    @Slot()
    def acceptIssue(self):
        if 0 <= self._issue < len(self._suggestions):
            self.acceptIssueAt(self._issue)

    @Slot(int)
    def acceptIssueAt(self, index):
        if not 0 <= index < len(self._suggestions) or index in self._resolved:
            return
        row = self._suggestions[index]
        if row.category == 'transpose' and row.target_octave is not None:
            self._apply_transpose_issue(index)
            return
        count = self._apply(True, (index,))
        if count:
            self._issue = -1
            self._say('已接受本处建议')
        else:
            self._say('该待核对项没有可直接应用的数值，请在编辑区手动微调。')

    def _apply_transpose_issue(self, index):
        from vwa.chorus.chorus_analysis import transpose_track_to_score
        from vwa.chorus.chorus_audio import recording_key

        row = self._suggestions[index]
        track = self.project.track(row.track)
        if track is None or row.target_octave is None:
            return
        rec_key = recording_key(self.project, track)
        curve = self._curves.get(rec_key)
        pitch_strength = max(0., min(1., self._batch_strength['pitch'] / 100.))
        shift_hint = float(row.value or 0.) / 100.
        if curve is not None:
            updated, applied_n = transpose_track_to_score(
                self.project, track, curve,
                target_octave=int(row.target_octave),
                shift_hint=shift_hint,
                pitch_strength=pitch_strength,
            )
        else:
            updated = self.project.update_track(track.id, score_octave=int(row.target_octave))
            applied_n = 0
        self._commit(updated, keep_suggestions=True, variant='processed')
        self._resolved.add(index)
        self._issue = -1
        oct_txt = f'{row.target_octave:+d} 半音' if row.target_octave else '原八度 (0)'
        if applied_n:
            self._say(f'已将 {track.name} 切换至 {oct_txt} 并对照 MIDI 完成整轨移调修音（{applied_n} 个音符）')
        else:
            self._say(f'已将 {track.name} 切换至 {oct_txt}，可重新执行对照 MIDI 修音')

    @Slot()
    def acceptPhraseTiming(self):
        track = self._selected_vocal()
        if track:
            current, candidate = self._timing_pose(track, sum(self._selection) / 2.)
            if candidate and not (current and current.manual):
                self._say(f'已应用 {self._apply(True, (self._suggestions.index(candidate),))} 项对齐')

    @Slot()
    def keepIssue(self):
        if 0 <= self._issue < len(self._suggestions):
            self.keepIssueAt(self._issue)

    @Slot(int)
    def keepIssueAt(self, index):
        if not 0 <= index < len(self._suggestions) or index in self._resolved:
            return
        row = self._suggestions[index]
        track = self.project.track(row.track)
        if track is None:
            return
        if row.category == 'transpose':
            self._resolved.add(index)
            if self._issue == index:
                self._issue = -1
            self._say(f'已保留 {track.name} 原八度，不再提示整体移调')
            return
        bias = track.offset if row.kind == 'pitch' else 0.
        first, last = row.start - bias, row.end - bias
        self._commit(self.project.replace_region(track.id, row.kind, first, last,
                                                 (Edit(track.id, row.kind, first, last, 0., manual=True),)),
                     keep_suggestions=True, interactive=True)
        self._resolved.add(index)
        if self._issue == index:
            self._issue = -1
        self._notice, self._error = '当前位置已保留原样', False
        self._queue_edit()

    @Slot(str, float)
    def editSelection(self, kind, value):
        if kind not in ('timing', 'pitch', 'gain'):
            return
        track = self.project.track(self._selected)
        first, last = self._selection
        if track is None or track.role != 'vocal' or first >= last:
            self._say('请先在人声音轨上选中一个范围。', error=True)
            return
        if kind == 'pitch':
            first, last = self._take_span(track, first, last)
            value = max(-1200., min(1200., number(value)))
        elif kind == 'timing':
            value = max(-3., min(3., number(value) / 1000.))
        else:
            value = max(-30., min(18., number(value)))
        if first >= last:
            self._say('选择的区间与音轨没有交集。', error=True)
            return
        edits = (Edit(track.id, kind, first, last, value, manual=True),)
        self._notice, self._error = '已更新所选范围', False
        self._commit(self.project.replace_region(track.id, kind, first, last, edits),
                     keep_suggestions=True, variant='processed', interactive=True)
        self._queue_edit()

    @Slot(str)
    def clearSelectionEdits(self, kind):
        track = self._selected_vocal()
        if not track or kind not in ('timing', 'pitch'):
            return
        first, last = self._take_span(track, *self._selection) if kind == 'pitch' else self._selection
        if last > first:
            project = self.project.replace_region(track.id, kind, first, last, ())
            self._commit(project)
            self._say('已清除选区的编辑，可以重新分析。')

    def _select(self, identity, selection):
        if (identity, selection) == (self._selected, self._selection):
            return
        if identity != self._selected:
            self._selected_notes = ()
        self._selected, self._selection = identity, selection
        audition = self._gain_audition
        self._reset_gain()
        if audition and (self._session or self._intent):
            self._request_audio()

    def _reset_gain(self):
        self._syllables, self._syllable_route, self._gain_audition = (), '', ''

    def _gain_view(self, track, phrase):
        view = {'ready': False, 'applied': 0, 'rows': [], 'route': self._syllable_route,
                'audition': self._gain_audition}
        if not track or track.role != 'vocal' or self._selection[0] >= self._selection[1]:
            return view
        lyric = phrase.resolved_lyric(track.id) if phrase else None
        view['ready'] = bool(lyric and lyric.confirmed and lyric.text.strip())
        saved = self.project.edits_for(track.id, SYLLABLE_GAIN)
        if not self._syllables and not saved:
            return view
        from vwa.chorus.chorus_gain import gain_time, take_spans

        spans = take_spans(self.project, track, self._selection)
        view['applied'] = sum(any(a < edit.end and b > edit.start for a, b in spans) for edit in saved)
        view['rows'] = [
            {'label': row.label, 'time': gain_time(self.project, track, self._selection, row.first),
             'level': row.measured_db, 'limit': row.limit, 'db': row.db}
            for row in self._syllables]
        return view

    @Slot()
    def analyzeGain(self):
        from vwa.chorus.chorus_gain import suggest_syllables, take_spans, vowel_phone
        from vwa.chorus.chorus_precision import phoneme_cache
        from vwa.chorus.chorus_speech import SpeechClip

        project, selection = self.project, self._selection
        track, phrase = self._selected_vocal(), phrase_for(project, selection)
        lyric = phrase.resolved_lyric(track.id) if track and phrase else None
        if not lyric or not lyric.confirmed or not lyric.text.strip():
            self._say('请先核对并确认这句歌词。', error=True)
            return
        spans = take_spans(project, track, selection)
        if not spans:
            self._say('选区没有可分析的人声。')
            return
        cache = self._cache_dir()
        previous = project.edits_for(track.id, SYLLABLE_GAIN)
        known = OrderedDict(self._speech)

        def work(stop, send):
            check = lambda: _check(stop)
            progress = lambda i, n, label: _meter(send, 'analyze', i, n, label)
            with _analysis_sources(project, (track,), cache, None, check, send) as (audio, _, _):
                source = audio[track.id]
                clip = SpeechClip(source, source.offset + spans[0][0] - .09,
                                  source.offset + spans[-1][1] + .10, lyric.language, lyric.text)

                evidence, failure = phoneme_cache([(clip,)], known, cache, check, progress,
                                                  project.alignment_engine)
                result = evidence.get((clip.key,), {}).get(clip.key, {})
                if not any(vowel_phone(label, lyric.language) for label, _, _ in result.get('phones', ())):
                    detail = failure or result.get('detail')
                    raise RuntimeError(detail or '没有可用的音节边界。请核对选区和歌词读音。')
                check()
                progress(0, 1, '正在测量音节力度')
                rows = suggest_syllables(clip, spans, result['phones'])
                check()
            return rows, result['route']

        def done(value):
            rows, route = value
            if (project, track.id, selection) != (self.project, self._selected, self._selection):
                self._say('选区或录音已变化，请重新分析。')
                return
            self._remember_speech(known)
            self.stopGainAudition()
            self._syllable_route = route
            self._syllables = tuple(self._keep_syllable_level(row, previous) for row in rows)
            self._say('可逐个试听和调整音节。' if rows else '这句没有足够清楚的有声音节。')

        self._start('syllable-gain', '正在分析音节力度', work, done)

    @staticmethod
    def _keep_syllable_level(row, previous):
        center = (row.first + row.last) * .5
        saved = next((edit for edit in previous if edit.basis == row.label and edit.start < center < edit.end), None)
        return replace(row, db=min(row.limit, saved.value)) if saved else row

    @Slot(int, float)
    def setSyllableGain(self, index, value):
        if not 0 <= index < len(self._syllables):
            return
        row = self._syllables[index]
        value = max(0., min(row.limit, number(value)))
        if value == row.db:
            return
        self._syllables = (*self._syllables[:index], replace(row, db=value), *self._syllables[index + 1:])
        self.changed.emit()
        if self._gain_audition == 'suggested' and (self._session or self._intent):
            self._request_audio()

    @Slot(str)
    def auditionGain(self, choice):
        if choice not in ('current', 'suggested') or not self._syllables:
            return
        self._variant, self._gain_audition = 'processed', choice
        first, last = self._selection
        if not self._intent or not first <= self._position < last:
            self.seek(first)
        self._claim_audio()

    @Slot()
    def stopGainAudition(self):
        if not self._gain_audition:
            return
        self._gain_audition = ''
        if self._session or self._intent:
            self._request_audio()
        self.changed.emit()

    @Slot()
    def applySyllableGain(self):
        from vwa.chorus.chorus_gain import apply_syllables

        if not self._syllables or self.worker.kind:
            return
        rows, route = self._syllables, self._syllable_route
        self._commit(apply_syllables(self.project, self._selected, rows), keep_suggestions=True, variant='processed')
        self._syllables, self._syllable_route = rows, route
        self._say('音节力度已写入工程。')

    @Slot()
    def clearSyllableGain(self):
        from vwa.chorus.chorus_gain import clear_syllables, take_spans

        track = self._selected_vocal()
        if not track or self.worker.kind:
            return
        self._commit(clear_syllables(self.project, track.id, take_spans(self.project, track, self._selection)),
                     keep_suggestions=True)
        self._say('已清除所选音节的力度补偿。')

    @Slot(float)
    def addTimeAnchor(self, time):
        track = self._selected_vocal()
        if track is None:
            self._say('请先在人声音轨上选中一个范围。', error=True)
            return
        first, last = self._selection
        current, _ = self._timing_pose(track, (first + last) / 2.)
        if current:
            first, last = current.start, current.end
        mapping = current.source_time if current else lambda value: value
        points = current.points if current and current.points else ((first, mapping(first)), (last, mapping(last)))
        if time <= first + .015 or time >= last - .015 or any(abs(time - x) < .015 for x, _ in points):
            self._say('把播放头移到唱段内部、两个锚点之间再添加。')
            return
        updated = tuple(sorted((*points, (time, mapping(time)))))
        edit = Edit(track.id, 'timing', first, last, time - mapping(time), updated, manual=True)
        self._commit(self.project.replace_region(track.id, 'timing', first, last, (edit,)),
                     keep_suggestions=True)
        self._say('已添加时间锚点，可在下方波形中拖动。')

    @Slot(float)
    def slideSelection(self, milliseconds):
        track = self._selected_vocal()
        if not track:
            return
        delta = max(-3., min(3., number(milliseconds) / 1000.))
        first, last = self._selection
        current, _ = self._timing_pose(track, sum(self._selection) / 2.)
        if not current or not current.points or first < current.start or last > current.end:
            self.editSelection('timing', 1000. * (delta + (current.value if current else 0.)))
            return
        clipped = current.clip(first, last)
        edit = replace(clipped, points=tuple((x, y - delta) for x, y in clipped.points),
                       value=clipped.value + delta, manual=True)
        self._commit(self.project.replace_region(track.id, 'timing', first, last, (edit,)), keep_suggestions=True, variant='processed')
        self._say('已移动并锁定所选范围')

    @Slot()
    def markNoteTiming(self):
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_precision import mark_note_edges

        track = self._selected_vocal()
        if not track:
            return
        project, position, selection = self.project, self._position, self._selection
        current, _ = self._timing_pose(track, position)
        if current is None:
            first, last = selection
            for edit in project.edits_for(track.id, 'timing'):
                if edit.end <= position:
                    first = max(first, edit.end)
                elif edit.start > position:
                    last = min(last, edit.start)
            selection = first, last
        key = recording_key(project, track)

        def apply(curve):
            if self.project != project or self._selected != track.id:
                self._say('工程已变化，请按当前版本重新生成建议。')
                return
            try:
                marked = mark_note_edges(track, curve, position, selection, current)
                self._commit(project.replace_region(track.id, 'timing', marked.start, marked.end, (marked,)))
                self._say('已标记音符首尾。拖动锚点可以改变音符时长。')
            except ValueError as error:
                self._say(error, error=True)

        if key in self._curves:
            apply(self._curves[key])
            return

        cache = self._cache_dir()

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import estimate_many

            check = lambda: _check(stop)
            with _analysis_sources(project, (track,), cache, self._features.copy(), check, send) as (audio, _, _):
                return estimate_many((audio[track.id],), cache, check,
                                     lambda i, label: _meter(send, 'analyze', i, 1, label))[track.id]

        def done(curve):
            self._curves[key] = curve
            apply(curve)

        self._start('note-timing', '正在提取音符首尾', work, done)

    @Slot(float, float)
    def moveTimeAnchor(self, origin, destination):
        from vwa.chorus.chorus_precision import move_anchor

        track = self._selected_vocal()
        if track is None:
            return
        try:
            current, candidate = self._timing_pose(track, origin)
            if not current or not current.manual:
                if candidate and candidate.points:
                    current = Edit(track.id, 'timing', candidate.start, candidate.end, candidate.value, candidate.points)
                elif candidate and candidate.anchors and (current is None or not current.points):
                    shift = candidate.value or 0.
                    knots = ((candidate.start, candidate.start - shift),
                             *((x, y) for _, x, y in candidate.anchors if candidate.start < x < candidate.end),
                             (candidate.end, candidate.end - shift))
                    current = Edit(track.id, 'timing', candidate.start, candidate.end, 0., knots)
            if not current or len(current.points) < 3:
                return
            edit = replace(move_anchor(track.id, (current.start, current.end), current.points, origin, destination),
                           basis=current.basis)
            self._commit(self.project.replace_region(track.id, 'timing', edit.start, edit.end, (edit,)), keep_suggestions=True, variant='processed')
            self._say('已锁定这一段时间锚点。')
        except ValueError as error:
            self._say(error, error=True)

    @staticmethod
    def _parse_note_spans(spans):
        parsed = []
        for item in spans or ():
            a, b = (number(item['takeStart']), number(item['takeEnd'])) if isinstance(item, dict) else (number(item[0]), number(item[1]))
            if b > a:
                parsed.append((a, b))
        return tuple(sorted(set(parsed)))

    @Slot(int, bool)
    def playPianoNote(self, midi, soft=False):
        if soft and self._playing:
            return
        self._piano_tone.play(midi, soft=bool(soft))

    @Slot()
    def stopPianoNote(self):
        self._piano_tone.stop()

    @Slot('QVariantList')
    def selectPitchNotes(self, spans):
        parsed = self._parse_note_spans(spans)
        if parsed != self._selected_notes:
            self._selected_notes = parsed
            self.changed.emit()

    @Slot('QVariantList', float)
    def shiftPitchNotes(self, spans, delta_cents):
        from vwa.chorus.chorus_notes import shift_vocal_notes

        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        parsed = self._parse_note_spans(spans) or self._selected_notes
        if not parsed:
            return
        try:
            updated = shift_vocal_notes(self.project, track.id, parsed, number(delta_cents))
        except ValueError as error:
            self._say(error, error=True)
            return
        if updated != self.project:
            self._selected_notes = parsed
            self._commit(updated, keep_suggestions=True,
                         variant=None if self._variant in ('pitch', 'processed') else 'processed')
            self._say(f'已调整 {len(parsed)} 个音符音高')

    @Slot(float, float, float)
    def splitPitchNote(self, take_start, take_end, split_display_time):
        from vwa.chorus.chorus_notes import split_vocal_note

        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        split_take = self._take_time_at(track, number(split_display_time), variant in ('timing', 'processed'))
        try:
            updated = split_vocal_note(self.project, track.id, number(take_start), number(take_end), split_take)
        except ValueError as error:
            self._say(error, error=True)
            return
        self._selected_notes = ((split_take, number(take_end)),)
        self._commit(updated, keep_suggestions=True)
        self._say('已拆分音符，拆分前后声音保持一致')

    @Slot()
    def splitSelectedNoteAtPlayhead(self):
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_notes import MIN_SPLIT_MARGIN

        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        source = self._curves.get(recording_key(self.project, track))
        if source is None:
            self._say('先提取本轨音高再拆分音符。', error=True)
            return
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        take_pos = self._take_time_at(track, self._position, variant in ('timing', 'processed'))
        notes = self._cached_vocal_notes(track)
        hit = next((n for n in notes if n.start + MIN_SPLIT_MARGIN <= take_pos <= n.end - MIN_SPLIT_MARGIN), None)
        if hit is None:
            self._say('请将播放头移到音符内部再拆分。', error=True)
            return
        self.splitPitchNote(hit.start, hit.end, self._position)

    @Slot('QVariantList')
    def mergePitchNotes(self, spans=None):
        from vwa.chorus.chorus_notes import merge_vocal_notes

        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        parsed = self._parse_note_spans(spans) if spans else self._selected_notes
        if len(parsed) < 2:
            self._say('请选中至少两个相邻音符再合并。', error=True)
            return
        try:
            updated = merge_vocal_notes(
                self.project, track.id, parsed, all_notes=self._cached_vocal_notes(track) or None)
        except ValueError as error:
            self._say(error, error=True)
            return
        self._selected_notes = ((parsed[0][0], parsed[-1][1]),)
        self._commit(updated, keep_suggestions=True)
        self._say(f'已合并 {len(parsed)} 个音符')

    @Slot('QVariantList', bool)
    def resetPitchNotes(self, spans=None, lock_original=False):
        from vwa.chorus.chorus_notes import reset_vocal_notes

        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        parsed = self._parse_note_spans(spans) if spans else self._selected_notes
        if not parsed:
            return
        updated = reset_vocal_notes(self.project, track.id, parsed, lock_original=bool(lock_original))
        if updated != self.project:
            self._commit(updated, keep_suggestions=True)
            self._say('已保留所选音符原音' if lock_original else '已还原所选音符')

    @Slot('QVariantList')
    def snapPitchNotesToSemitone(self, spans=None):
        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        parsed = self._parse_note_spans(spans) if spans else self._selected_notes
        if not parsed:
            return
        notes = self._cached_vocal_notes(track)
        if not notes:
            return
        project, snapped = _review_svc.snap_notes_to_semitone(self.project, track, parsed, notes)
        if snapped and project != self.project:
            self._selected_notes = parsed
            self._commit(project, keep_suggestions=True,
                         variant=None if self._variant in ('pitch', 'processed') else 'processed')
            self._say(f'已将 {snapped} 个音符对齐到最近半音')

    @Slot('QVariantList')
    def snapPitchNotesToScore(self, spans=None):
        """Snap selected vocal notes directly to their matched octave-adjusted MIDI pitch."""
        track = self.project.track(self._selected)
        score = self.project.score
        if not track or track.role != 'vocal' or not score or not track.score_lane:
            self._say('请先为本轨绑定 MIDI 谱轨。', error=True)
            return
        lane = next((item for item in score.lanes if item.id == track.score_lane), None)
        if lane is None:
            return
        parsed = self._parse_note_spans(spans) if spans else self._selected_notes
        if not parsed:
            return
        notes = self._cached_vocal_notes(track)
        if not notes:
            return
        project, snapped = _review_svc.snap_notes_to_score(self.project, track, lane, parsed, notes)
        if snapped and project != self.project:
            self._selected_notes = parsed
            self._commit(project, keep_suggestions=True,
                         variant=None if self._variant in ('pitch', 'processed') else 'processed')
            self._say(f'已将 {snapped} 个音符对齐到 MIDI 目标音高')
        else:
            self._say('所选音符已在 MIDI 目标音高上，或附近无匹配谱音。')

    @Slot()
    def focusNextReviewNote(self):
        """Jump to the next unresolved review issue (across suggestions or flagged pitch notes, N shortcut)."""
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        target = _review_svc.find_next_review_target(
            project=self.project,
            selected_id=self._selected,
            suggestions=self._suggestions,
            resolved=self._resolved,
            current_issue=self._issue,
            position=self._position,
            variant=variant,
            cached_vocal_notes_fn=self._cached_vocal_notes,
        )
        kind = target['kind']
        if kind == 'issue':
            self.focusIssue(target['issue_id'])
            self._say(target['message'])
        elif kind == 'note':
            note = target['note']
            self._selected_notes = ((note.start, note.end),)
            span = max(3.0, min(self._view_span, 8.0))
            self._set_viewport(target['disp_a'] - span * .25, span)
            self.seek(max(self.project.start, target['disp_a'] - .15))
            self.changed.emit()
            self._say(target['message'])
        elif kind == 'message':
            self._say(target['message'])

    @Slot()
    def loopSelectedNotes(self):
        track = self.project.track(self._selected)
        if not track or not self._selected_notes:
            return
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        timing_edits = self.project.edits_for(track.id, 'timing') if variant in ('timing', 'processed') else ()
        starts = [self._display_time_for(track, a, timing_edits) for a, _ in self._selected_notes]
        ends = [self._display_time_for(track, b, timing_edits) for _, b in self._selected_notes]
        first, last = self._bounds(min(starts) - .15, max(ends) + .22)
        if last <= first:
            return
        self._select(self._selected, (first, last))
        solo_changed = bool(self._solo and self._solo != track.id)
        if solo_changed:
            self._solo = track.id
        self._loop = True
        self.seek(first)
        if not self._intent or solo_changed:
            self._claim_audio()
        else:
            self.changed.emit()

    @Slot(float)
    def stepPosition(self, delta_seconds):
        if self.project.frames <= 0:
            return
        self.seek(self._position + number(delta_seconds))

    @Slot('QVariantList')
    def drawPitch(self, stroke):
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_precision import pitch_from_stroke

        track = self.project.track(self._selected)
        if not track or track.role != 'vocal':
            return
        curve = self._curves.get(recording_key(self.project, track))
        if curve is None:
            self._say('先提取本轨音高，再画曲线。', error=True)
            return
        points = sorted({number(point['time']): number(point['note']) for point in stroke}.items())
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        edits = pitch_from_stroke(self.project, track, curve, points, variant in ('timing', 'processed'))
        if edits:
            self._commit_pitch(track, edits, '已保存手绘音高')
        else:
            self._say('这一笔没有覆盖可修音的人声。')

    def _commit_pitch(self, track, edits, label):
        project = self.project
        for edit in edits:
            project = project.replace_region(track.id, 'pitch', edit.start, edit.end, (edit,))
        self._notice, self._error = label, False
        self._commit(project, keep_suggestions=True, variant='processed', interactive=True)
        self._queue_edit()

    @Slot(str, float)
    def followReference(self, mode, strength):
        from vwa.chorus.chorus_audio import recording_key
        from vwa.chorus.chorus_precision import reference_pitch

        project = self.project
        track = self._selected_vocal()
        reference = project.reference(track, phrase_for(project, self._selection))
        if mode not in ('contour', 'absolute') or not track or not reference or reference.id == track.id:
            self._say('选中人声唱段，并指定一条不同的时间参照。', error=True)
            return
        tracks = track, reference
        known = {row.id: self._curves[key] for row in tracks if (key := recording_key(project, row)) in self._curves}
        span, cache = self._selection, self._cache_dir()
        strength = max(0., min(1., number(strength) / 100.))

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import estimate_many

            check = lambda: _check(stop)
            with _analysis_sources(project, tracks, cache, None, check, send) as (audio, _, _):
                missing = tuple(audio[row.id] for row in tracks if row.id not in known)
                if missing:
                    known.update(estimate_many(missing, cache, check, lambda i, label:
                                               _meter(send, 'analyze', i, len(missing), label)))
            check()
            return reference_pitch(project, track, reference, span, known, mode, strength)

        def done(edits):
            self._curves.update({recording_key(project, row): known[row.id] for row in tracks})
            if self.project != project:
                self._say('工程已变化，请按当前版本重新生成。')
            elif edits:
                self._commit_pitch(track, edits, '已应用参照走势' if mode == 'contour' else '已跟随参照音高')
            else:
                self._say('本轨与参照在选段中没有重叠的有效音高。')

        self._start('reference-pitch', '正在比较两轨音高', work, done)

    @Slot(str)
    def chooseTake(self, identity):
        from vwa.chorus.chorus_gain import clear_syllables

        track = self._selected_vocal()
        take = self.project.track(identity)
        if track is None or (identity and (take is None or take.role != 'take')):
            return
        a, b = self._take_span(track, *self._selection)
        first, last = a + track.offset, b + track.offset
        if first >= last or (take and (first < take.offset - .002 or
                                       last > take.offset + take.duration + .002)):
            self._say('备选录音没有覆盖此选段。可先调整备选轨起点或缩小选区。', error=True)
            return
        edits = (Edit(track.id, 'take', first, last, 0., source=identity, manual=True),) if identity else ()
        project = self.project.replace_region(track.id, 'take', first, last, edits)
        if project != self.project:
            self._commit(clear_syllables(project, track.id, ((a, b),)))
        self._say('已切换此段录音' if take else '已还原此段录音')

    @Slot(QUrl, bool)
    @Slot(QUrl, bool, bool)
    @Slot(QUrl, bool, bool, str)
    @Slot(QUrl, bool, bool, str, bool)
    @Slot(QUrl, bool, bool, str, bool, bool)
    def exportStems(self, folder, whole, include_mix=False, variant='', send_to_mixdown=False, balance_vocals=False, *, vocal_ids=None):
        try:
            path = _path(folder)
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return
        project = self.project
        variant = variant or ('processed' if project.edits else self._variant)
        if variant not in VARIANTS:
            self._say('请选择有效的导出版本。', error=True)
            return
        selection = (project.start, project.end) if whole else self._selection
        cache = self._cache_dir()

        def work(stop, send):
            from vwa.chorus.chorus_audio import export_delivery, prepare_mixdown_handoff

            check = lambda: _check(stop)
            destination, receipt = export_delivery(
                project, path, variant, selection, cache, check,
                lambda i, n, name: _meter(send, 'export', i, n, f'渲染分轨 · {name}'),
                include_mix=include_mix, balance_vocals=bool(balance_vocals), vocal_ids=vocal_ids)
            handoff = None
            if send_to_mixdown:
                handoff = prepare_mixdown_handoff(project, destination, receipt, selection, check,
                                                  merged_vocals=bool(include_mix))
            return destination, receipt, handoff

        def done(result):
            self._export, receipt, handoff = result
            exported_paths = [
                str(Path(row['path']).resolve()) for row in (receipt.get('tracks') or ())
                if isinstance(row, dict) and row.get('path') and Path(row['path']).is_file()
            ]
            if isinstance(receipt.get('vocal_mix'), dict) and receipt['vocal_mix'].get('path'):
                mix_path = str(Path(receipt['vocal_mix']['path']).resolve())
                if Path(mix_path).is_file() and mix_path not in exported_paths:
                    exported_paths.append(mix_path)
            songs = getattr(self.parent(), 'songs', None)
            if exported_paths and songs is not None and hasattr(songs, 'record_stage_output'):
                anchor = self._path or (self.project.tracks[0].path if self.project.tracks else exported_paths[0])
                songs.record_stage_output('chorus', {'last_export_paths': exported_paths}, source=anchor)
            suffix = '，含人声合轨' if 'vocal_mix' in receipt else ''
            bal_txt = '（已自动平衡响度）' if receipt.get('balance_vocals') else ''
            self._say(f"已导出 {len(receipt['tracks'])} 路同起点 WAV{suffix}{bal_txt}")
            if handoff is not None:
                if self._intent:
                    self._intent = False
                    if self._session:
                        self._session.pause()
                    self.changed.emit()
                self.mixdownHandoffReady.emit(handoff)

        self._start('export', '正在导出分轨', work, done)

    @Slot(bool, str, bool)
    @Slot(bool, str, bool, bool)
    def sendToMixdown(self, whole=True, variant='', merged_vocals=False, balance_vocals=True, *, vocal_ids=None):
        project = self.project
        if not any(track.role == 'vocal' for track in project.tracks):
            self._say('请先导入至少一条待处理人声轨。', error=True)
            return
        variant = variant or ('processed' if project.edits else self._variant)
        if variant not in VARIANTS:
            self._say('请选择有效的渲染版本。', error=True)
            return
        selection = (project.start, project.end) if whole else self._selection
        handoff_root = DATA_ROOT / 'cache' / 'chorus-mixdown'
        cache = self._cache_dir()

        def work(stop, send):
            from vwa.chorus.chorus_audio import export_mixdown_handoff

            return export_mixdown_handoff(
                project, handoff_root, variant, selection, cache, lambda: _check(stop),
                lambda i, n, name: _meter(send, 'export', i, n, f'准备送入混音 · {name}'),
                merged_vocals=bool(merged_vocals), balance_vocals=bool(balance_vocals), vocal_ids=vocal_ids)

        def done(payload):
            if self._intent:
                self._intent = False
                if self._session:
                    self._session.pause()
                self.changed.emit()
            self._export = Path(payload['folder'])
            self._say(f"已送入 {len(payload['vocals'])} 路人声到混音")
            self.mixdownHandoffReady.emit(payload)

        self._start('mixdown-handoff', '正在准备送入混音', work, done)

    @Slot()
    def openExport(self):
        if self._export:
            QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(self._export))))

    @Slot()
    def cancel(self):
        self.worker.cancel()
        if self.monitor_worker.kind:
            self._requested = None
            self._intent = False
            self.monitor_worker.cancel()
            self.changed.emit()

    def _cache_dir(self):
        if self._scratch is None:
            directory = DATA_ROOT / 'work'
            directory.mkdir(parents=True, exist_ok=True)
            self._scratch = TemporaryDirectory(dir=directory, prefix='chorus-', ignore_cleanup_errors=True)
        return Path(self._scratch.name)

    @Slot(str)
    def setVariant(self, variant):
        if variant in VARIANTS:
            self._variant, self._gain_audition = variant, ''
            self.changed.emit()
            if self._session or self._intent:
                self._request_audio()

    @Slot(bool)
    def setLoop(self, enabled):
        self._loop = bool(enabled)
        self.changed.emit()

    def _stop_for_audio_focus(self):
        self._requested = None
        self.monitor_worker.cancel()
        self.leave()

    def _claim_audio(self):
        def start():
            self._intent = True
            if self._session and not self._timer.isActive():
                self._timer.start()
            self._request_audio()
            self.changed.emit()

        if self._audio_focus is None:
            start()
        else:
            self._audio_focus.claim('chorus', start)

    @Slot()
    def leave(self):
        """Pause chorus playback and release WASAPI device when navigating away so audio pages never collide."""
        if self._closed:
            return
        if self._audio_focus is not None:
            self._audio_focus.cancel_request('chorus')
        saved_pos = self._position
        had_session = self._session is not None or self._intent
        self._stop_session()
        self._position = saved_pos
        if had_session:
            self.changed.emit()

    @Slot()
    def togglePlay(self):
        if self._intent:
            self._intent = False
            if self._session:
                self._session.pause()
            self.changed.emit()
            return
        if self.project.frames <= 0:
            return
        first, last = self._selection
        if self._loop and first < last and not (first - .25 <= self._position < last):
            self.seek(first)
        elif self._position >= self.project.end - 1 / self.project.rate:
            self.seek(self.project.start)
        self._last_nav_action = 'playhead'
        self._follow_position(self._position, lead_ratio=.18, edge_ratio=.92)
        self._claim_audio()

    def _set_position(self, position):
        if position != self._position:
            self._position = position
            self.positionChanged.emit()

    @Slot(float)
    def seek(self, seconds):
        target = max(self.project.start, min(number(seconds), self.project.end))
        self._last_nav_action = 'playhead'
        self._set_position(target)
        if self._follow_position(target, lead_ratio=.25, edge_ratio=1.0):
            self._publish_viewport()
        if self._session and self._session_geometry == self._geometry():
            self._seek_serial = self._session.seek(self._frame(target))

    def _frame(self, value):
        return max(0, min(self.project.frames, round(value * self.project.rate) - self.project.first_frame))

    def _geometry(self):
        project = self.project
        return project.first_frame, project.frames, project.rate

    def _request_audio(self):
        from vwa.chorus.chorus_audio import monitor_sources, render_key

        if self._closed or not self.project.frames:
            self._requested = None
            self._stop_session()
            return
        project, variant, solo = self.project, self._variant, self._solo
        if self._gain_audition:
            solo = self._selected
            if self._gain_audition == 'suggested':
                from vwa.chorus.chorus_gain import apply_syllables

                project = apply_syllables(project, solo, self._syllables)
        midi_guide_track = None
        midi_guide_key = None
        if self._midi_audition and project.score and project.score.lanes:
            midi_guide_track = project.track(self._selected)
            if midi_guide_track is None or not midi_guide_track.score_lane:
                midi_guide_track = next((t for t in project.tracks if t.role == 'vocal' and t.score_lane), None)
            midi_guide_key = (
                'midi-guide', project.score.sha, project.score.offset,
                midi_guide_track.score_lane if midi_guide_track else project.score.lanes[0].id,
                midi_guide_track.score_octave if midi_guide_track else 0,
            )
        key = (render_key(project, variant, solo), midi_guide_key)
        self._requested = key
        if key in self._cache:
            try:
                for track in monitor_sources(project, solo):
                    track.check_source()
                self._cache.move_to_end(key)
                self._load_buffer(project, variant, key, self._cache[key])
            except (OSError, ValueError, RuntimeError) as error:
                self._audio_error(error)
            return
        if self._gain_audition and self._intent and self._session:
            # Hold the playhead during a cold A/B switch. The older buffer
            # could otherwise reach the phrase end before the new one arrives.
            self._session.pause()
        if self.monitor_worker.kind:
            # Cancel obsolete render immediately so the latest edit/A-B switch does not wait 5-15 s.
            self.monitor_worker.cancel()
            return

        def work(stop, send):
            import numpy as np
            from vwa.chorus.chorus_audio import MonitorBuffer, render_monitor, render_score_guide

            mix = render_monitor(project, variant, solo, DATA_ROOT / 'work', lambda: _check(stop),
                                 lambda i, n, name: _meter(send, 'render', i, n, f'准备试听 · {name}'))
            if midi_guide_key is not None:
                guide_pcm = render_score_guide(project, midi_guide_track)
                combined = mix.astype(np.float32, copy=True) + guide_pcm
                peak = float(np.max(np.abs(combined), initial=0.))
                if peak > .98:
                    combined *= .98 / peak
                combined.setflags(write=False)
                mix = combined
            return MonitorBuffer(mix)

        def finish(buffer, error):
            if self._closed:
                return
            if self._requested != key:
                if self._requested is not None:
                    self._request_audio()
                return
            if isinstance(error, InterruptedError):
                if self._intent and self._requested == key:
                    self._request_audio()
                else:
                    self._intent = False
                    self._say('已取消。')
                return
            if error is not None:
                self._audio_error(error)
                return
            self._cache[key] = buffer
            while len(self._cache) > 1 and (len(self._cache) > 4 or
                                            sum(item.audio.nbytes for item in self._cache.values()) > 190 * 1024**2):
                self._cache.popitem(last=False)
            try:
                self._load_buffer(project, variant, key, buffer)
            except (OSError, RuntimeError, ValueError) as error:
                self._audio_error(error)

        self.monitor_worker.start('chorus-monitor', work, finish, label='正在准备试听音频', route='chorus')

    def _load_buffer(self, project, variant, key, buffer):
        from vwa.chorus.chorus_audio import AuditionPCM
        from vwa.mixdown.mixdown_realtime_core import native_output_path
        from vwa.mixdown.mixdown_realtime_session import RealtimeAuditionSession

        if self._session and self._session_geometry != self._geometry():
            intent = self._intent
            self._stop_session()
            self._intent = intent
        if self._audio_focus is not None and not self._audio_focus.owns('chorus'):
            return
        if not self._session and self._intent:
            dll = native_output_path()
            if not dll:
                raise RuntimeError('缺少原生音频输出组件。')
            snapshot = AuditionPCM(project.rate, buffer.audio, self._frame(self._position))
            self._session = RealtimeAuditionSession(
                snapshot, lambda: make_wasapi_output(dll, project.rate),
                silent=os.environ.get('VWA_REALTIME_SILENT_PROBE') == '1').start()
            self._session.set_volume(self._studio_amounts['volume'])
            self._session_geometry = self._geometry()
            self._timer.start()
        elif self._session and key != self._current_key:
            self._session.set_parameters({'pcm': buffer})
        if self._session and self._intent:
            self._session.play()
        self._active_variant, self._current_key = variant, key
        if self._error:
            self._notice, self._error = '', False
        self.changed.emit()

    def _audio_error(self, error):
        if self._session is None or self._active_variant == self._variant:
            self._stop_session()
        else:
            self._variant = self._active_variant
        self._say(error, error=True)

    def _clock(self):
        session = self._session
        if session is None:
            return
        snapshot = session.snapshot()
        if snapshot.get('error'):
            err = snapshot['error']
            if self._intent and self._reconnect_guard.should_attempt(err):
                self._reconnect_guard.mark_attempt()
                self._stop_session()
                self._intent = True
                self._say('音频设备变化，正在自动重连…')
                QTimer.singleShot(self._reconnect_guard.backoff_ms, self._request_audio)
                return
            self._stop_session()
            self._say(err, error=True)
            return
        if self._session_geometry != self._geometry():
            return
        native = snapshot.get('native')
        if not native:
            return
        if self._seek_serial is not None:
            seek = snapshot.get('last_seek') or {}
            if seek.get('seek_id') != self._seek_serial or seek.get('phase') == 'prepared':
                return
            self._seek_serial = None
        origin, frames, rate = self._session_geometry
        frame = min(frames, int(native.get('media_frame', 0)))
        self._set_position((origin + frame) / rate)
        if self._intent and self._follow_position(self._position, lead_ratio=.15, edge_ratio=.90):
            self._publish_viewport()
        if self._gain_audition and self._current_key != self._requested:
            return
        first, last = self._selection
        if self._intent and first < last and self._position >= last and (self._loop or self._gain_audition):
            if self._loop:
                self.seek(first)
            else:
                self.togglePlay()
        elif self._intent and snapshot['state'] == 'ended':
            self._intent = False
            self.changed.emit()

    @property
    def has_stragglers(self):
        if any(thread.is_alive() for thread in self._closing_sessions):
            return True
        return any(lane.has_straggler for lane in (self.worker, self.monitor_worker))

    def _stop_session(self, *, timeout=None):
        self._timer.stop()
        session, self._session = self._session, None
        self._intent = False
        self._seek_serial = None
        self._session_geometry = self._current_key = None
        self._active_variant = ''
        self._closing_sessions = [thread for thread in self._closing_sessions if thread.is_alive()]
        if session is not None:
            def close_old():
                try:
                    if timeout is not None:
                        session.close(timeout=max(0.0, float(timeout)))
                    else:
                        session.close()
                except TypeError:
                    session.close()
                except Exception as exc:
                    _LOG.debug('Chorus audio close ignored: %s', exc)

            thread = threading.Thread(target=close_old, name='vwa-chorus-session-close', daemon=True)
            self._closing_sessions.append(thread)
            thread.start()
        if timeout is not None and self._closing_sessions:
            deadline = monotonic() + max(0.0, float(timeout))
            for thread in list(self._closing_sessions):
                if thread.is_alive():
                    thread.join(timeout=max(0.0, deadline - monotonic()))
            self._closing_sessions = [thread for thread in self._closing_sessions if thread.is_alive()]

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        if self._closed:
            return
        self._closed = True
        deadline = monotonic() + max(0.0, float(timeout))
        self._edit_publish.stop()
        self._viewport_publish.stop()
        self._viewport_settle.stop()
        lanes = (self.worker, self.monitor_worker)
        for lane in lanes:
            if not lane.is_closed:
                lane.begin_close()
        wait_for_lanes(lanes, max(0.0, deadline - monotonic()))
        self._stop_session(timeout=max(0.0, deadline - monotonic()))
        if self._scratch and not self._closing_sessions:
            safe_rmtree(self._scratch.name)
