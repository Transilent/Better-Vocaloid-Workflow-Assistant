"""Qt projection of the chorus project and its resident audio transport."""
from collections import OrderedDict
from dataclasses import replace
import logging
from math import isfinite, nextafter
from pathlib import Path

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot

from vwa.state.project_state import read_project, resolve_paths
from vwa.ui.quick_undo import QtUndoHistory
from vwa.mixdown.audio_device_recovery import DeviceReconnectGuard
from vwa.chorus.chorus_precision import mapped_time
from vwa.chorus.chorus_project import (PITCH_ENGINES, ROLES, VARIANTS,
                            ChorusProject, Edit, Recording, Score, number)
from vwa.chorus import chorus_review_service as _review_svc
from vwa.chorus.chorus_review_service import _check, _meter
from vwa.chorus import chorus_viewmodel as _vm
from vwa.app.common import ROOT as ROOT
from vwa.ui.quick_work import WorkerLane, prepared_import_identity

_LOG = logging.getLogger(__name__)


def _path(value):
    if isinstance(value, QUrl):
        if not value.isLocalFile():
            raise ValueError('请选择本机文件。')
        value = value.toLocalFile()
    if not value:
        raise ValueError('请选择文件或目录。')
    return Path(str(value)).expanduser().resolve()


from vwa.ui.quick_chorus_edits import QuickChorusEditsMixin
from vwa.ui.quick_chorus_playback import QuickChorusPlaybackMixin

class QuickChorus(QuickChorusEditsMixin, QuickChorusPlaybackMixin, QObject):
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
        self._match_cache, self._rec_cache = {}, {}
        self._speech = OrderedDict()
        self._suggestions, self._syllables, self._syllable_route, self._gain_audition = (), (), '', ''
        self._resolved, self._issue = set(), -1
        self._history = QtUndoHistory(64, parent=self)
        self._selected, self._view_first, self._view_span, self._selection = '', 0., 1., (0., 0.)
        self._take_plans = None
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
        self._mode = 'all'
        self._batch_strength, self._timing_ref_mode = {'timing': 100., 'pitch': 88.}, ''
        self._studio_amounts = {'smooth': 50., 'gainTarget': -18., 'gainSmooth': 45., 'volume': 85.}
        self._pitch_tool, self._pitch_snap = 'note', True
        self._show_score_background, self._midi_audition = True, False
        self._all_lanes_match = False
        self._damage_hits, self._unison_issues = (), ()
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
        view = _review_svc.build_view(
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
            all_lanes_match=self._all_lanes_match,
            damage_hits=self._damage_hits,
            unison_issues=self._unison_issues,
        )
        plans = self._take_plans
        if plans and plans[:4] == (self.project, self._selected, self._selection, self._variant):
            view['takePlans'] = [row for row, _ in plans[4]]
        return view

    @Property('QVariantMap', notify=changed)
    def studio(self):
        track = self.project.track(self._selected)
        score = self.project.score
        tempo = getattr(score, 'bpm', None)
        valid_tempo = (
            isinstance(tempo, (float, int))
            and not isinstance(tempo, bool)
            and isfinite(tempo)
            and tempo > 0.
        )
        return {**self._studio_amounts, **self._batch_strength,
                'tempo': float(tempo) if valid_tempo else 120.,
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
        from vwa.formats.score_contract import SCORE_SUFFIXES

        scores = [Path(row['path']) for row in score_assets
                  if Path(row['path']).suffix.casefold() in SCORE_SUFFIXES and Path(row['path']).is_file()]
        score_path = next((path for path in scores if path.name.casefold() == 'voices.mid'),
                          scores[0] if scores else None)
        return entries, score_path

    def openPreparedJob(self, job):
        """Load stems and reference score from a prepared song directory in one atomic pass."""
        if self.worker.kind:
            return
        if self.dirty and self.project.tracks:
            try:
                from vwa.state import draft_recovery
                src = str(self._path or self.project.tracks[0].path)
                draft_recovery.write_chorus_draft(self.project, source_path=src)
            except OSError:
                pass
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
                target_ids = tuple(t.id for t in targets)
                if self.project == project:
                    self._commit(updated, keep_suggestions=True, variant='processed')
                    self._say('已均衡所选人声的力度。' if updated != project else '没有需要调整力度的唱段。')
                elif self._tracks_compatible(project, target_ids):
                    merged = self.project
                    for tid in target_ids:
                        new_gains = updated.edits_for(tid, 'gain')
                        if new_gains != project.edits_for(tid, 'gain'):
                            merged = replace(
                                merged,
                                edits=tuple(sorted(
                                    (*(e for e in merged.edits if not (e.track == tid and e.kind == 'gain')),
                                     *new_gains),
                                    key=lambda e: (e.track, e.kind, e.start),
                                )),
                            )
                    self._commit(merged, keep_suggestions=True, variant='processed')
                    self._say('已均衡所选人声的力度。' if merged != self.project else '没有需要调整力度的唱段。')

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
    @Slot(QUrl, bool, bool, bool, bool)
    def exportStudioStems(self, folder, all_tracks, whole=True, include_mix=False, balance_vocals=False):
        track = self.project.track(self._selected)
        if not all_tracks and (track is None or track.role != 'vocal'):
            self._say('请先选择一条人声轨。', error=True)
            return
        if not whole and self._selection[0] >= self._selection[1]:
            self._say('请先在波形上拖选要导出的唱段范围。', error=True)
            return
        self.exportStems(folder, bool(whole), include_mix=bool(include_mix),
                         variant='processed' if self.project.edits else 'original',
                         balance_vocals=bool(balance_vocals),
                         vocal_ids=None if all_tracks else (self._selected,))

    @Slot()
    @Slot(bool)
    def sendStudioMix(self, balance_vocals=True):
        active = tuple(track.id for track in self.project.tracks if track.role == 'vocal' and not track.muted)
        if active:
            self.sendToMixdown(True, 'processed' if self.project.edits else 'original', False,
                               bool(balance_vocals), vocal_ids=active)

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
        self._take_plans = None
        self._cache.clear()
        self._curves.clear()
        self._notes_cache.clear()
        self._pitch_observations.clear()
        self._match_cache.clear()
        self._rec_cache.clear()
        self._speech.clear()
        self._features = features
        self._path = path
        self._saved = project
        self._history.clear()
        self._mode, self._variant = 'all', 'original'
        if self._solo:
            self._solo = ''
            self.soloChanged.emit()
        self._timing_ref_mode = ''
        self._pitch_tool, self._selected_notes = 'note', ()
        self._midi_audition = False
        self._all_lanes_match = False
        self._damage_hits, self._unison_issues = (), ()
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
                if isinstance(error, FileNotFoundError) and any(
                    tok in str(error) for tok in ('音高分析模型', 'RMVPE', 'rmvpe')
                ):
                    self._say('缺少音高分析模型（RMVPE），请前往「模型与组件」一键安装后再试。', error=True)
                else:
                    self._say(error, error=True)
                if on_error is not None:
                    on_error(error)
            else:
                done(value)

        return self.worker.start('chorus-' + kind, work, finish, label=label, route='chorus')

    def _invalidate_track_caches(self, track_ids, *, score_changed=False):
        """Drop cached renders/curves only for externally modified tracks."""
        changed_ids = set(track_ids or ())
        if changed_ids:
            for key in list(self._cache):
                self._cache.pop(key, None)
            for key in list(self._curves):
                self._curves.pop(key, None)
            self._notes_cache.clear()
            self._pitch_observations.clear()
            self._rec_cache.clear()
        elif score_changed:
            self._rec_cache.clear()
            self._match_cache.clear()

    def _refresh_changed_sources(self, *, announce=True):
        """Detect externally edited track/score files, refresh metadata and invalidate only affected caches."""
        try:
            updated, changed_ids, changed_labels = self.project.refresh_external_sources()
        except (OSError, ValueError):
            return False
        if not changed_ids and not changed_labels:
            return False
        self._invalidate_track_caches(changed_ids, score_changed=('乐谱' in changed_labels))
        if changed_ids:
            from vwa.chorus.chorus_analysis import feature_track
            for tid in changed_ids:
                track = updated.track(tid)
                if track is not None:
                    try:
                        self._features[track.sha] = feature_track(track, lambda: None)
                    except (OSError, ValueError):
                        pass
        self._restore(updated, keep_suggestions=True)
        if announce:
            self._say('已自动更新外部修改的音频/乐谱')
        return True

    def _tracks_compatible(self, snapshot_project, track_ids, *, require_score=False):
        """Return True if target tracks (and optionally score) still match a background job's snapshot."""
        from vwa.chorus.chorus_audio import recording_key

        if self.project == snapshot_project:
            return True
        if self.project.id != snapshot_project.id:
            return False
        if require_score:
            old_s, new_s = snapshot_project.score, self.project.score
            if (old_s is None) != (new_s is None):
                return False
            if old_s is not None and (old_s.sha != new_s.sha or old_s.offset != new_s.offset):
                return False
        for tid in track_ids:
            old_t = snapshot_project.track(tid)
            new_t = self.project.track(tid)
            if old_t is None or new_t is None:
                return False
            if (old_t.sha != new_t.sha or old_t.offset != new_t.offset
                    or old_t.role != new_t.role
                    or old_t.score_lane != new_t.score_lane
                    or old_t.score_octave != new_t.score_octave
                    or old_t.timing_ref != new_t.timing_ref):
                return False
            if recording_key(snapshot_project, old_t) != recording_key(self.project, new_t):
                return False
        return True

    @Slot(bool)
    def newProject(self, replace_dirty=False):
        if self.worker.kind:
            return
        if self.dirty and not replace_dirty:
            if self.project.tracks:
                try:
                    from vwa.state import draft_recovery
                    src = str(self._path or self.project.tracks[0].path)
                    draft_recovery.write_chorus_draft(self.project, source_path=src)
                except OSError:
                    pass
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
            notices = []
            # Wave U2 (CM-1): always trust the explicit .vwachorus file on disk over stale project.json.
            job = ChorusProject.open(path, check, progress, notices=notices)
            features = {}
            for index, track in enumerate(job.tracks):
                _meter(send, 'analyze', index, len(job.tracks), f'读取波形 · {track.name}')
                features[track.sha] = feature_track(track, check)
            check()
            return job, features, notices

        def done(result):
            job, features, notices = result
            self._replace(job, features, resolved_target)
            if mark_dirty:
                self._saved = ChorusProject.fresh()
                self.changed.emit()
            if notices:
                self._say('已自动更新外部修改的音频/乐谱')
            else:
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

    @Slot()
    @Slot(QUrl)
    def saveProject(self, url=None):
        try:
            path = _path(url) if url is not None and not url.isEmpty() else self._path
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
                    self._refresh_changed_sources(announce=False)
                    loaded = self.project.track(loaded.id) or loaded
                    bind_reference(self.project, loaded)
                    return
            existing_by_path = {Path(track.path): track for track in self.project.tracks if track.role == role}
            refresh_targets = tuple(existing_by_path[p] for p in paths if p in existing_by_path)
            new_paths = tuple(p for p in paths if p not in existing_by_path)
            if not new_paths and not refresh_targets:
                return
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return

        def work(stop, send):
            from vwa.chorus.chorus_analysis import feature_track

            check = lambda: _check(stop)
            tracks, refreshed, features = [], [], {}
            total = len(refresh_targets) + len(new_paths)
            for index, existing in enumerate(refresh_targets):
                check()
                _meter(send, 'analyze', index, total, f'重新读取 · {existing.name}')
                fresh = Recording.read(existing.path, role, identity=existing.id)
                updated_track = replace(
                    existing,
                    path=fresh.path, sha=fresh.sha, stamp=fresh.stamp,
                    rate=fresh.rate, frames=fresh.frames, channels=fresh.channels,
                )
                features[updated_track.sha] = feature_track(updated_track, check)
                refreshed.append(updated_track)
            for offset_idx, path in enumerate(new_paths):
                check()
                _meter(send, 'analyze', len(refresh_targets) + offset_idx, total, f'读取波形 · {path.name}')
                track = Recording.read(path, role)
                if reference_span:
                    track = replace(track, muted=True, phrase_reference_only=True)
                features[track.sha] = feature_track(track, check)
                tracks.append(track)
            check()
            return tracks, refreshed, features

        def done(result):
            tracks, refreshed, features = result
            self._features.update(features)
            if reference_span:
                if self.project != initial:
                    self._say('工程已变化，请重新导入此唱段的参照。')
                    return
                bind_reference(initial.add(tracks), tracks[0])
                return
            project = self.project
            if refreshed:
                by_id = {t.id: t for t in refreshed}
                new_tracks = tuple(by_id.get(t.id, t) for t in project.tracks)
                edits, note_edits = ChorusProject._clamp_edits_to_tracks(
                    new_tracks, project.edits, project.note_edits)
                project = replace(project, tracks=new_tracks, edits=edits, note_edits=note_edits)
                self._invalidate_track_caches(by_id.keys())
            if tracks:
                project = project.add(tracks)
                if role == 'guide':
                    project = replace(project, guide=tracks[0].id)
                if role == 'vocal' and project.score and len(project.score.lanes) == 1:
                    only_lane = project.score.lanes[0].id
                    for t in tracks:
                        project = project.update_track(t.id, score_lane=only_lane)
            self._commit(project)
            wet_names = [t.name for t in (*refreshed, *tracks)
                         if t.role == 'vocal' and features.get(t.sha) and features[t.sha].wet_warning]
            if refreshed and not tracks:
                self._say('已自动更新外部修改的音频/乐谱')
            elif wet_names:
                self._say(f'已导入 {len(tracks)} 路音频（检测到 {", ".join(wet_names[:2])} 含明显立体声混响，建议优先用无混响纯干声修音）')
            else:
                self._say(f'已导入 {len(tracks)} 路音频')

        self._start('import', '正在导入录音', work, done)

    @Slot(str, QUrl)
    def relinkTrack(self, identity, url):
        """Relink an existing track to a new or updated audio file in place, preserving edits."""
        track = self.project.track(identity)
        if track is None:
            return
        try:
            path = _path(url)
        except (OSError, ValueError) as error:
            self._say(error, error=True)
            return

        def work(stop, send):
            from vwa.chorus.chorus_analysis import feature_track

            check = lambda: _check(stop)
            _meter(send, 'analyze', 0, 1, f'重新读取 · {path.name}')
            fresh = Recording.read(path, track.role, identity=track.id)
            updated_track = replace(
                track,
                path=fresh.path, sha=fresh.sha, stamp=fresh.stamp,
                rate=fresh.rate, frames=fresh.frames, channels=fresh.channels,
            )
            feat = feature_track(updated_track, check)
            return updated_track, feat

        def done(result):
            updated_track, feat = result
            if self.project.track(identity) is None:
                return
            self._features[updated_track.sha] = feat
            new_tracks = tuple(updated_track if t.id == identity else t for t in self.project.tracks)
            edits, note_edits = ChorusProject._clamp_edits_to_tracks(
                new_tracks, self.project.edits, self.project.note_edits)
            updated = replace(self.project, tracks=new_tracks, edits=edits, note_edits=note_edits)
            self._invalidate_track_caches((identity,))
            self._commit(updated)
            self._say('已自动更新外部修改的音频/乐谱')

        self._start('relink', '正在重新载入音频', work, done)

    @Slot(str)
    def reloadTrack(self, identity):
        """Reload an existing track from its current path on disk."""
        track = self.project.track(identity)
        if track is not None:
            self.relinkTrack(identity, QUrl.fromLocalFile(track.path))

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
            # Wave U2 (CM-6): preserve track edits when toggling role; non-vocal renders ignore them.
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
    def setPitchTool(self, tool):
        if tool not in ('note', 'split', 'draw'):
            return
        if self._pitch_tool != tool:
            self._pitch_tool = tool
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


    @property
    def has_stragglers(self):
        if any(thread.is_alive() for thread in self._closing_sessions):
            return True
        return any(lane.has_straggler for lane in (self.worker, self.monitor_worker))
