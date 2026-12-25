"""The style board used by the active tuning workspace."""

from copy import deepcopy
import math
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.app.i18n import tr
from vwa.app.vwa_paths import strip_extended_prefix
from vwa.tuning.preset_documents import read_regular_bytes
from vwa.tuning.style_patch import (
    MEASUREMENT_COUNTS, MEASUREMENT_CURVES, REFERENCE_MEASUREMENT, read_style_sources, reference_measurement,
)
from vwa.tuning.tuning_timeline import stop_check
from vwa.ui.quick_work import SHUTDOWN_TIMEOUT, WorkerLane


class QuickStyleBoard(QObject):
    boardChanged = Signal()
    boardLibraryChanged = Signal()
    styleSaved = Signal(str)

    def __init__(self, tuning):
        super().__init__(tuning)
        from vwa.tuning.style_authoring import structure_templates

        self.tuning, self.library = tuning, tuning._library
        self.worker = WorkerLane(self, 'vwa-style-board', needs_scipy=True, journal=getattr(tuning.worker, '_journal', None))
        if hasattr(tuning.parent(), '_observe_lane'):
            tuning.parent()._observe_lane(self.worker)
        self._factory_templates = {row['id']: row for row in structure_templates()}
        self._board_name = self._board_tags = self._board_notice = ''
        self._board_sources, self._board_rows = [], []
        self._board_overrides = {}
        self._board_document, self._board_original_sources = None, []
        self._audition_dir = None
        self.tuning.changed.connect(self.boardChanged)
        self.worker.changed.connect(self.boardChanged)

    def cancel(self):
        self.worker.cancel()

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        self.worker.close(timeout=max(0.0, float(timeout)))
        if self._audition_dir:
            self._audition_dir.cleanup()
            self._audition_dir = None


    @staticmethod
    def _features_map(draft):
        pitch = draft['pitch']
        return {
            'onset': pitch['onset']['cents'], 'connection': pitch['connection']['cents_per_semitone'],
            'vibrato': pitch['vibrato']['depth'], 'release': pitch['release']['cents'],
            'loudness': draft['controls']['loudness']['note']['release'],
            **{channel: draft['controls'][channel]['note']['sustain']
               for channel in ('tension', 'breathiness', 'voicing')},
            'onsetMs': round(pitch['onset']['seconds'] * 1000),
            'connectionMs': round(pitch['connection']['seconds'] * 1000),
            'vibratoMs': round(pitch['vibrato']['delay'] * 1000),
            'vibratoRate': pitch['vibrato']['rate'],
            'releaseMs': round(pitch['release']['seconds'] * 1000),
        }

    @Property('QVariantMap', notify=boardChanged)
    def board(self):
        from vwa.tuning.style_authoring import TIMBRE_CHANNELS, structure_preview

        baseline_draft = self._board_mix(include_overrides=False)
        draft = self._board_mix(include_overrides=True)
        picked = self.tuning.project
        first, last = self.tuning._start, self.tuning._end
        return {
            'name': self._board_name, 'tags': self._board_tags, 'notice': self._board_notice,
            'sources': [{
                'id': row['id'], 'title': row['title'], 'weight': row['weight'],
                'summary': row.get('summary', ''), 'hasSignal': bool(row.get('has_signal', True)),
                'warning': row.get('vocal_unverified', False),
                'reference': {**source, 'audio': QUrl.fromLocalFile(strip_extended_prefix(source['audio'])).toString()}
                if (source := row['prepared'] or row['recording']) else {},
            } for row in self._board_sources],
            'hasSources': bool(self._board_sources),
            'baseline': self._features_map(baseline_draft),
            'features': self._features_map(draft),
            'learnedCurves': self._mix_learned_curves(),
            'timbrePreview': {channel: structure_preview(draft, channel)['note'] for channel in TIMBRE_CHANNELS},
            'canApply': bool(picked and self.tuning._targets and not self.tuning._editing_blocked and not self.tuning._legacy),
            'targetTitle': Path(self.tuning._display_source).name if picked else '',
            'targetTracks': len(self.tuning._targets) if picked else 0,
            'targetRange': f'{first:.2f}–{last:.2f} s' if picked and last > first else '',
            'hasProject': bool(picked), 'busy': bool(self.worker.kind),
        }

    @Property('QVariantList', notify=boardLibraryChanged)
    def boardLibrary(self):
        return self._board_rows

    @Property('QVariantList', constant=True)
    def boardTemplates(self):
        return list(self._factory_templates.values())

    @Slot()
    def refreshBoardLibrary(self, snapshot=None):
        if snapshot is None:
            self.tuning.refresh_presets()
            return
        self.tuning._set_catalog(snapshot)

    def update_library_rows(self, snapshot):
        try:
            latest = {}
            for row in snapshot['entries']:
                if row['type'] != 'style_recipe' or row['id'].startswith('builtin.'):
                    continue
                previous = latest.get(row['id'])
                if previous and self._board_version(previous['version']) >= self._board_version(row['version']):
                    continue
                latest[row['id']] = row
            self._board_rows = list(latest.values())
        except (OSError, ValueError, TypeError):
            self._board_notice = tr('未能读取唱腔风格库，请检查文件后再试。')
            self.boardChanged.emit()
        self.boardLibraryChanged.emit()

    @Slot()
    def newBoardStyle(self):
        if self.worker.kind:
            return
        self._board_name = self._board_tags = self._board_notice = ''
        self._board_sources, self._board_overrides = [], {}
        self._board_document, self._board_original_sources = None, []
        self.boardChanged.emit()

    @Slot(str, str)
    def editBoardText(self, field, value):
        if field == 'name':
            self._board_name = value
        elif field == 'tags':
            self._board_tags = value
        self.boardChanged.emit()

    @staticmethod
    def _board_controls(draft):
        from vwa.tuning.style_authoring import TIMBRE_BOUNDS

        pitch = draft['pitch']
        return {
            'onset': (pitch['onset'], 'cents', -240., 240., 1.),
            'connection': (pitch['connection'], 'cents_per_semitone', 0., 25., 1.),
            'vibrato': (pitch['vibrato'], 'depth', 0., 60., 1.),
            'release': (pitch['release'], 'cents', -240., 240., 1.),
            'loudness': (draft['controls']['loudness']['note'], 'release', -12., 12., 1.),
            **{name: (draft['controls'][name]['note'], 'sustain', *bounds, 1.)
               for name, bounds in TIMBRE_BOUNDS.items()},
            'onsetMs': (pitch['onset'], 'seconds', 25., 300., .001),
            'connectionMs': (pitch['connection'], 'seconds', 25., 240., .001),
            'vibratoMs': (pitch['vibrato'], 'delay', 100., 800., .001),
            'vibratoRate': (pitch['vibrato'], 'rate', 4., 8., 1.),
            'releaseMs': (pitch['release'], 'seconds', 25., 400., .001),
        }

    def _board_mix(self, *, include_overrides=True):
        from vwa.tuning.style_authoring import structure_draft

        sources = [row for row in self._board_sources
                   if row['weight'] > 0 and (row['has_signal'] or not row['counts'] or row['kind'] == 'library')]
        base = structure_draft()
        if sources:
            lead = max(sources, key=lambda row: row['weight'])['shape']

            def mix(current, inputs):
                result = {}
                total = sum(weight for weight, _ in inputs)
                fallback = max(inputs, key=lambda row: row[0])[1]
                for key, value in current.items():
                    if isinstance(value, dict):
                        result[key] = mix(value, [(weight, row[key]) for weight, row in inputs])
                    elif type(value) in (int, float):
                        result[key] = sum(weight * row[key] for weight, row in inputs) / total
                    else:
                        result[key] = fallback[key]
                return result

            shapes = [(row['weight'], row['shape']) for row in sources]
            pitch = [(row['weight'], row['shape']['pitch']) for row in sources
                     if not row['counts'] or row['counts']['pitch_notes'] or row['kind'] == 'library']
            dynamics = [(row['weight'], row['shape']['controls']['loudness']) for row in sources
                        if not row['counts'] or row['counts']['loudness_notes'] or row['kind'] == 'library']
            if pitch:
                base['pitch'] = mix(base['pitch'], pitch)
            for channel, defaults in base['controls'].items():
                inputs = dynamics if channel == 'loudness' else [
                    (row['weight'], controls) for row in sources
                    for controls in (row['shape']['controls'][channel],)
                    if row['curves'].get(channel) or any((*controls['note'].values(), *controls['phrase'].values()))
                ]
                if inputs:
                    base['controls'][channel] = mix(defaults, inputs)
            base['timing'] = mix(base['timing'], [(w, row['timing']) for w, row in shapes])
            base['strength'], base['color'] = lead['strength'], lead['color']
        if include_overrides:
            controls = self._board_controls(base)
            for field, value in self._board_overrides.items():
                row, key, _low, _high, scale = controls[field]
                row[key] = value * scale
        return base

    @Slot(str, float)
    def setBoardFeature(self, field, value):
        row = self._board_controls(self._board_mix()).get(field)
        if row and math.isfinite(value) and row[2] <= value <= row[3]:
            self._board_overrides[field] = value
            self.boardChanged.emit()

    def _mix_learned_curves(self):
        """Blend homologous phases independently for each observed channel."""
        mixed = {}
        for channel, count, _ in MEASUREMENT_CURVES:
            inputs = [(row['weight'], row['curves'][channel]) for row in self._board_sources
                      if row['weight'] > 0 and len(row['curves'].get(channel, ())) == count]
            total = sum(weight for weight, _ in inputs)
            digits = 2 if channel == 'pitch' else 3 if channel == 'loudness' else 4
            mixed[channel] = [
                [inputs[0][1][index][0], round(sum(weight * points[index][1] for weight, points in inputs) / total, digits)]
                for index in range(count)
            ] if inputs else []
        return mixed

    @staticmethod
    def _summarize_draft(draft, curves):
        f = QuickStyleBoard._features_map(draft)
        parts = []
        if abs(f['onset']) >= 2:
            parts.append(f"起音 {int(round(f['onset'])):+d}¢")
        if abs(f['connection']) >= 1:
            parts.append(f"衔接 {int(round(f['connection']))}¢")
        if abs(f['vibrato']) >= 2:
            parts.append(f"颤音 {int(round(f['vibrato']))}¢")
        if abs(f['release']) >= 2:
            parts.append(f"收腔 {int(round(f['release'])):+d}¢")
        has_pc = bool(curves.get('pitch'))
        has_lc = bool(curves.get('loudness'))
        if has_lc:
            parts.append('响度曲线')
        if has_pc and not any(k in ' '.join(parts) for k in ('起音', '衔接', '颤音', '收腔')):
            parts.append('音高走势')
        for channel, label in (('tension', tr('张力')), ('breathiness', tr('气声')), ('voicing', tr('发声强度'))):
            if curves.get(channel) or f[channel]:
                parts.append(label)
        if parts:
            return True, tr('已学得：') + ' · '.join(parts)
        return False, tr('未检测到调音曲线（建议配对参考干声或改用已调音工程）')

    def _add_board_source(self, title, kind, draft, *, curves=None, counts=None, vocal_unverified=False,
                          covered_range=None, anchors=0, manual_alignment=False, notify=True, prepared=None,
                          recording=None):
        from uuid import uuid4

        curves = curves or {}
        has_signal, summary = self._summarize_draft(draft, curves)
        if covered_range:
            summary = tr('素材取样 {0:.2f}–{1:.2f} 秒', *covered_range) + ' · ' + summary
        if anchors >= 2:
            summary = tr('局部对齐 {0} 个锚点', anchors) + ' · ' + summary
        if manual_alignment:
            summary = tr('手动对齐') + ' · ' + summary
        if counts:
            summary += ' · ' + tr('音高观察 {0}/{2}，力度观察 {1}/{2}').format(
                counts['pitch_notes'], counts['loudness_notes'], counts['notes'])
        source = {
            'id': uuid4().hex, 'title': title, 'kind': kind, 'weight': 1.,
            'shape': draft, 'curves': curves, 'summary': summary, 'has_signal': has_signal,
            'counts': counts or {}, 'vocal_unverified': vocal_unverified,
            'prepared': prepared or {}, 'recording': recording or {},
        }
        self._board_sources.append(source)
        # Reset stale manual overrides whenever a new reference is added so the learned baseline takes effect immediately.
        self._board_overrides = {}
        self._board_notice = ''
        if notify:
            self.boardChanged.emit()
        return source

    @Slot(str, float)
    def weightBoardSource(self, identity, weight):
        if math.isfinite(weight) and 0 <= weight <= 1:
            for row in self._board_sources:
                if row['id'] == identity:
                    row['weight'] = weight
                    self.boardChanged.emit()
                    return

    @Slot(str)
    def removeBoardSource(self, identity):
        self._board_sources = [row for row in self._board_sources if row['id'] != identity]
        if len(self._board_sources) == 1:
            self._board_sources[0]['weight'] = 1.
        self.boardChanged.emit()

    @Slot(str)
    def addBoardTemplate(self, key):
        from vwa.tuning.style_authoring import structure_draft

        if row := self._factory_templates.get(key):
            self._add_board_source(tr(row['label']), 'built_in', structure_draft(key))

    def _board_command(self, kind, notice, failure, work, finish):
        if self.worker.kind:
            return False
        self._board_notice = tr(notice)

        def done(value, error):
            self._board_notice = ''
            if error is None:
                try:
                    finish(value)
                except (OSError, TypeError, ValueError, KeyError) as exc:
                    self._board_notice = str(exc) if isinstance(exc, ValueError) and str(exc).strip() else tr(failure)
            else:
                detail = str(error).strip()
                self._board_notice = tr(detail) if isinstance(error, ValueError) and detail else tr(failure)
            self.boardChanged.emit()

        started = self.worker.start('style-board-' + kind, work, done, label=notice, route='tuning')
        self.boardChanged.emit()
        return started

    @staticmethod
    def _local_path(value):
        if isinstance(value, QUrl):
            return Path(value.toLocalFile()) if value.isLocalFile() else None
        text = str(value or '').strip()
        if not text:
            return None
        if text.lower().startswith('file:'):
            url = QUrl(text)
            return Path(url.toLocalFile()) if url.isLocalFile() else None
        return Path(text)

    @staticmethod
    def _auto_reference_span(snapshot, track_index=None):
        """Choose a dense, valid phrase window when a full song exceeds 120s or 128 notes."""
        from vwa.tuning.style_authoring import (
            MAX_REFERENCE_NOTES, MAX_REFERENCE_SECONDS, MIN_DYNAMICS_SECONDS, _notes, _score,
        )
        _snap, _score_data, layout, _tracks, index = _score(snapshot.path, track_index, snapshot=snapshot)
        rows = _notes(layout, index)
        singing = [note for note, is_singing in rows if is_singing and note.duration >= MIN_DYNAMICS_SECONDS]
        if not singing:
            return None
        first_start, last_end = singing[0].start, max(note.end for note in singing)
        if len(singing) <= MAX_REFERENCE_NOTES and (last_end - first_start) <= MAX_REFERENCE_SECONDS:
            return None
        max_notes = min(MAX_REFERENCE_NOTES - 8, 96)
        max_seconds = MAX_REFERENCE_SECONDS - 10.0
        best_count = 0
        best_span = None
        right = 0
        for left, start_note in enumerate(singing):
            while right < len(singing) and (right - left) < max_notes:
                if singing[right].end - start_note.start > max_seconds:
                    break
                right += 1
            count = right - left
            if count > best_count:
                best_count = count
                best_span = (start_note.start, singing[right - 1].end)
                if count >= max_notes:
                    break
        return best_span

    def _extract_single_source(self, path, audio, sha, track, span, options, stop, send, *,
                               audio_zero=None, feature_cache=None, voice='lead'):
        from dataclasses import replace
        from vwa.tuning import tuning_workflow
        from vwa.tuning.style_authoring import (
            adopt_reference_part, adopt_reference_position, analyze_dry_vocal, analyze_reference, structure_draft,
        )

        cancel = lambda: stop_check(stop)
        if path is None:
            if audio is None:
                raise ValueError('请提供参考工程或参考干声音频。')
            measured = analyze_dry_vocal(audio, span=span, cancel=cancel, progress=send)
        else:
            snapshot = tuning_workflow.read_source(path)
            if sha and sha != snapshot.sha256:
                raise ValueError('原工程已改变。')
            if options:
                output, _ = tuning_workflow.apply_snapshot(snapshot, options, cancel=cancel, progress=send)
                snapshot = replace(snapshot, data=output)
            effective_span = span if span is not None else self._auto_reference_span(snapshot, track)
            if audio is not None and Path(audio).suffix.casefold() != '.wav':
                import tempfile
                from vwa.tuning.style_authoring import _ensure_dry_wav
                with tempfile.TemporaryDirectory(prefix='vwa-pair-dry-', ignore_cleanup_errors=True) as tmp:
                    wav_audio, _ = _ensure_dry_wav(audio, tmp)
                    measured = analyze_reference(
                        path, track, effective_span, audio=wav_audio, audio_zero=audio_zero,
                        pitch=True, timbre=True, snapshot=snapshot, cancel=cancel, progress=send,
                    )
            else:
                measured = analyze_reference(
                    path, track, effective_span, audio=audio, audio_zero=audio_zero,
                    pitch=True, timbre=bool(audio), feature_cache=feature_cache, voice=voice,
                    snapshot=snapshot, cancel=cancel, progress=send,
                )
        draft = structure_draft()
        for key, matches in (('loudness', 'points'), ('pitch', 'gestures')):
            if measured[matches]:
                adopt_reference_part(draft, measured, key)
        if measured.get('connection'):
            draft['pitch']['connection'].update(measured['connection'])
        if measured.get('vibrato'):
            draft['pitch']['vibrato'].update(measured['vibrato'])
        for row in measured['positions']:
            kind = row['id']
            if kind in ('repeated', 'rising', 'falling', 'sustain') and row.get('adoptable'):
                adopt_reference_position(draft, measured, kind)
        if measured.get('timbre'):
            try:
                adopt_reference_part(draft, measured, 'timbre')
            except ValueError:
                # Weak observations remain available as evidence alongside neutral controls.
                pass
        curves = {
            'pitch': measured.get('pitch_curve') or [],
            'loudness': measured.get('points') or [],
            **{key: value['points'] for key, value in measured.get('timbre', {}).items()},
        }
        report = measured['report']
        alignment = report.get('alignment') or {}
        recording = None
        if audio:
            offset = alignment.get('coarse_audio_zero_project_seconds', 0.)
            audio_span = [max(0., time - offset) for time in report['range_seconds']]
            recording = {'audio': str(audio), 'project': str(path) if path else '', 'sha': sha,
                         'track': report['track_index'], 'audioZero': offset, 'span': audio_span,
                         'autoSpan': audio_span}
        return {'draft': draft, 'curves': curves, 'counts': {key: report[key] for key in MEASUREMENT_COUNTS},
                'vocal_unverified': report.get('vocal_unverified', False),
                'covered_range': report['range_seconds'] if path is None else None,
                'anchors': len(alignment.get('anchors', [])),
                'manual_alignment': alignment.get('mode') == 'manual_audio_zero', 'recording': recording}

    def add_prepared_source(self, job, profile, tags):
        from vwa.tuning.style_authoring import structure_draft
        from vwa.ui.quick_results import prepared_style_measurement

        document = profile['recipe']
        if any(row['prepared'].get('recipeId') == document['id'] for row in self._board_sources):
            return
        job = Path(job)
        prepared = {'recipeId': document['id'], 'project': str(job / profile['project_path']),
                    'audio': str(job / profile['audio_path']), 'cache': str(job / 'temp/reference-features'),
                    'span': profile['span'], 'autoSpan': profile['span'], 'track': profile['track_index'],
                    'voice': profile['voice']}
        evidence = prepared_style_measurement(profile)
        if not self._board_name:
            self._board_name, self._board_tags = document['metadata']['name'], tags
        self._add_board_source(document['metadata']['name'], 'recording', structure_draft(document=document),
                               curves=evidence['curves'], counts=evidence['counts'],
                               covered_range=prepared['span'], prepared=prepared)

    @Slot(str, float, float)
    def refinePreparedSource(self, identity, start, end):
        source = next((row for row in self._board_sources if row['id'] == identity
                       and (row['prepared'] or row['recording'])), None)
        if source is None or start < 0 or not .24 <= end - start <= 120:
            return
        prepared = bool(source['prepared'])
        selected = {**(source['prepared'] or source['recording']), 'span': [start, end]}
        project = Path(selected['project']) if selected['project'] else None
        offset = selected.get('audioZero', 0.)

        def work(stop, send):
            return self._extract_single_source(
                project, Path(selected['audio']), selected.get('sha'), selected['track'], (start + offset, end + offset),
                None, stop, send, audio_zero=offset, feature_cache=selected.get('cache'), voice=selected.get('voice', 'lead'),
            )

        def finish(extracted):
            if source not in self._board_sources:
                return
            index = self._board_sources.index(source)
            overrides = self._board_overrides
            updated = self._add_board_source(source['title'], 'recording', **{
                **extracted, 'covered_range': selected['span'], 'recording': None if prepared else selected,
            }, prepared=selected if prepared else None, notify=False)
            updated.update(id=identity, weight=source['weight'])
            self._board_sources[index] = self._board_sources.pop()
            self._board_overrides = overrides

        self._board_command('source', '正在对齐素材和演唱音符…',
                            '未能提取唱腔。请确认干声和工程是同一段演唱，或换一个唱段。', work, finish)

    @Slot(QUrl, float, float)
    def auditionReferenceSpan(self, audio, start, end):
        from vwa.tuning.style_authoring import _ensure_dry_wav, dry_reference_span

        path = self._local_path(audio)
        if path is None or self.worker.kind:
            return

        def work(stop, _send):
            span = dry_reference_span((start, end))
            if self._audition_dir is None:
                cache = self.tuning.root / 'cache'
                cache.mkdir(exist_ok=True, parents=True)
                self._audition_dir = TemporaryDirectory(prefix='style-audition-', dir=cache, ignore_cleanup_errors=True)
            folder = mkdtemp(dir=self._audition_dir.name)
            clip, _ = _ensure_dry_wav(path, folder, span, lambda: stop_check(stop))
            return clip

        def finish(clip):
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(strip_extended_prefix(str(clip)))):
                self._board_notice = tr('无法打开干声试听片段。')

        self._board_command('audition', '正在准备干声试听…', '无法打开干声试听片段。', work, finish)

    @Slot(QUrl, QUrl)
    def addBoardReference(self, project, audio):
        path = self._local_path(project)
        wav = self._local_path(audio)
        if path is None and wav is None:
            return
        title = wav.stem if wav else path.stem
        self._measure_board_source(path, wav, title, None, None, None)

    @Slot(result=bool)
    def addStudioReference(self):
        seed = self.tuning.style_reference_seed()
        audio = self.tuning.studioReference
        if not seed or not audio:
            return False
        path, sha, track, _span = seed
        return self._measure_board_source(Path(path), Path(audio), Path(audio).stem, sha, track, None)

    @Slot('QVariantList')
    def addBoardReferences(self, items):
        """Batch-import reference score+audio pairs, score-only projects, or standalone dry vocal audios."""
        if self.worker.kind or not isinstance(items, (list, tuple)) or not items:
            return
        resolved = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            project_path = self._local_path(entry.get('project'))
            audio_path = self._local_path(entry.get('audio'))
            if project_path is None and audio_path is None:
                continue
            title = audio_path.stem if audio_path else project_path.stem
            span = entry.get('audioRange') if project_path is None else None
            audio_zero = entry.get('audioZero') if project_path is not None and audio_path is not None else None
            resolved.append((project_path, audio_path, title, span, audio_zero))
        if not resolved:
            self._board_notice = tr('请先选择至少一个有效的参考工程或干声音频文件。')
            self.boardChanged.emit()
            return

        def work(stop, send):
            added = []
            errors = []
            total = len(resolved)
            for idx, (project_path, audio_path, title, span, audio_zero) in enumerate(resolved, 1):
                stop_check(stop)
                send({'message': tr('正在提取第 {0}/{1} 份参考：').format(idx, total) + title, 'done': idx - 1, 'total': total})
                try:
                    extracted = self._extract_single_source(project_path, audio_path, None, None, span, None, stop,
                                                            send, audio_zero=audio_zero)
                    added.append((title, 'recording' if audio_path else 'project', extracted))
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    errors.append(f'{title}: {tr(str(exc))}')
            if not added:
                raise ValueError(errors[0] if errors else '未能从所选参考中提取唱腔特征。')
            return added, errors, total

        def finish(result):
            added, errors, total = result
            for title, kind, extracted in added:
                self._add_board_source(title, kind, notify=False, **extracted)
            if errors:
                self._board_notice = tr('已导入 {0}/{1} 份参考；跳过 {2} 份（{3}）。').format(
                    len(added), total, len(errors), errors[0][:80])
            self.boardChanged.emit()

        self._board_command('source', '正在批量提取参考唱腔特征…',
                            '未能提取唱腔。请确认参考工程包含演唱音符，干声与工程为同一段演唱。',
                            work, finish)

    def learn_phrases(self, spans, name):
        seed = self.tuning.style_reference_seed()
        if not seed:
            self._board_notice = tr('请先打开虚拟歌手工程。')
            self.boardChanged.emit()
            return
        path, sha, track, _ = seed
        audio_ref = self.tuning.studioReference
        audio_path = Path(audio_ref) if audio_ref and Path(audio_ref).is_file() else None
        try:
            options = None if audio_path else self.tuning._studio_options()
        except (ValueError, OSError):
            options = None
        self._board_name = str(name or '')
        self.boardChanged.emit()
        job = self.tuning.job

        def work(stop, send):
            from vwa.tuning.style_authoring import phrase_recording
            with phrase_recording(path, track, audio_path, spans, job, lambda: stop_check(stop)) as window:
                return extract(stop, send, *window)

        def extract(stop, send, recording, offset, crop_start):
            total = len(spans)
            extracted = []
            for idx, span in enumerate(spans, 1):
                if total > 1:
                    send(f"{tr('正在批量蒸馏唱腔…')} ({idx}/{total})")
                try:
                    source = self._extract_single_source(Path(path), recording, sha, track, span, options,
                                                         stop, send, audio_zero=offset)
                    if source.get('recording') and offset is not None:
                        info = source['recording']
                        info.update(audio=str(audio_path), audioZero=offset-crop_start)
                        for key in ('span', 'autoSpan'):
                            info[key] = [t + crop_start for t in info[key]]
                        source['manual_alignment'] = False
                    extracted.append(source)
                except ValueError:
                    if options is not None:
                        extracted.append(
                            self._extract_single_source(Path(path), audio_path, sha, track, span, None, stop, send))
                    else:
                        raise
            return extracted

        def finish(sources):
            self.newBoardStyle()
            self.editBoardText('name', name)
            kind = 'recording' if audio_path else 'project'
            for i, source in enumerate(sources):
                self._add_board_source(f'{name} · {i+1}', kind, **source)

        self._board_command('source', '正在对齐素材和演唱音符…',
                            '未能提取唱腔。请确认干声和工程是同一段演唱，或换一个唱段。', work, finish)

    @Slot()
    def distillSelection(self):
        if self.tuning._phrases.current:
            self.tuning._phrases.distill()
        else:
            self.addBoardSelection()

    @Slot(str, str, QUrl)
    def exportBoardJson(self, identity, version, url):
        if not url.isLocalFile():
            return
        from vwa.app.vwa_io import atomic_json

        def work(stop, send):
            document = self.library.get_snapshot(identity, version)['document']
            atomic_json(url.toLocalFile(), document)

        self._board_command('style-json', '导出风格卡 JSON', '未能导出风格，请选择可写入的目录和新文件名。',
                            work, lambda _: None)

    @Slot()
    def addBoardSelection(self):
        seed = self.tuning.style_reference_seed()
        if not seed:
            return
        path, sha, track, span = seed
        if span[1] <= span[0]:
            span = self.tuning._left, self.tuning._left + self.tuning._span
        try:
            options = self.tuning._studio_options()
        except (ValueError, OSError):
            options = None
        self._measure_board_source(Path(path), None, Path(path).stem + ' · ' + tr('当前唱段'), sha, track, span, options)

    def _measure_board_source(self, path, audio, title, sha, track, span, options=None):
        def work(stop, send):
            return self._extract_single_source(path, audio, sha, track, span, options, stop, send)

        return self._board_command(
            'source', '正在对齐素材和演唱音符…',
            '未能提取唱腔。请确认干声和工程是同一段演唱，或换一个唱段。',
            work,
            lambda extracted: self._add_board_source(title, 'recording' if audio else 'project', **extracted),
        )


    @Slot(bool)
    def saveBoardStyle(self, apply):
        from vwa.tuning.style_authoring import make_structure_recipe

        names = self._board_name.strip()[:80]
        if not names or self.worker.kind or (apply and (not self.tuning._can_edit_regions() or not self.tuning._targets)):
            return
        target = (self.tuning._display_source, self.tuning.project.sha256) if apply else None
        draft = self._board_mix()
        original = self._board_document
        keep_original = original and not self._board_overrides and any(
            row['kind'] == 'library' for row in self._board_sources
        ) and all(row['kind'] == 'library' and row['weight'] == 1 for row in self._board_sources)
        sources = [*(row for row in self._board_original_sources
                     if not isinstance(row, dict) or row.get('kind') != REFERENCE_MEASUREMENT), *(
            {'kind': row['kind'], 'name': row['title'][:120], 'weight': row['weight']}
            for row in self._board_sources if row['kind'] != 'library'
        )]
        curves = self._mix_learned_curves()
        if any(curves.values()):
            measured = [row for row in self._board_sources if row['weight'] > 0 and any(row['curves'].values())]
            sources.append({'kind': REFERENCE_MEASUREMENT, 'curves': curves,
                            'counts': {key: sum(row['counts'].get(key, 0) for row in measured)
                                       for key in MEASUREMENT_COUNTS},
                            'vocal_unverified': any(row['vocal_unverified'] for row in measured)})
        tags = list(dict.fromkeys(value.strip()[:40] for value in self._board_tags.replace('，', ',').split(',')
                                  if value.strip()))[:16]

        def work(stop, _send):
            stop_check(stop)
            if keep_original:
                document = deepcopy(original)
                document['metadata']['name'] = names
            else:
                document = make_structure_recipe(names, draft, identifier=original['id'] if original else None)
            snapshot = self.library.snapshot()
            if original:
                versions = [self._board_version(row['version']) for row in snapshot['entries']
                            if row['id'] == original['id']]
                major, minor, patch = max(versions, default=self._board_version(original['version']))
                document['version'] = f'{major}.{minor}.{patch + 1}'
            document['metadata']['tags'] = tags
            self.library.put_document(document, expected_revision=snapshot['revision'], style_sources=sources)
            return document, self.library.snapshot()

        def finish(result):
            document, snapshot = result
            self._board_document = document
            self._board_notice = tr('已保存唱腔风格。')
            self.refreshBoardLibrary(snapshot)
            self.styleSaved.emit(f"{document['id']}@{document['version']}")
            if (target and self.tuning._can_edit_regions()
                    and target == (self.tuning._display_source, self.tuning.project.sha256)):
                self.applyBoardStyle(document['id'], document['version'])

        self._board_command('style-save', '正在保存唱腔风格…',
                            '未能保存风格。请填写名称并调整至少一项唱腔特征，再试一次。', work, finish)

    @staticmethod
    def _board_version(version):
        return tuple(map(int, version.split('-', 1)[0].split('+', 1)[0].split('.')))

    @Slot(str, str)
    def applyBoardStyle(self, identity, version):
        if self.tuning.applyStudioStyle(identity + '@' + version):
            self.tuning.parent().setTuningTab(0)

    @Slot(str, str)
    def editBoardStyle(self, identity, version):
        if self.worker.kind:
            return
        from vwa.tuning.style_authoring import adopt_reference_part, structure_draft

        try:
            snapshot = self.library.get_snapshot(identity, version)
            document = snapshot['document']
            payload = document['payload']
            if 'timing' in payload:
                draft = structure_draft(document=document)
            else:
                draft = structure_draft()
                for row in payload.get('controls', []):
                    if row['channel'] == 'loudness':
                        adopt_reference_part(draft, {'points': row['points'], 'report': {'typical_note_seconds': 1}}, 'loudness')
                if gestures := payload.get('pitch', {}).get('gestures'):
                    adopt_reference_part(draft, {'gestures': gestures, 'report': {'typical_note_seconds': 1}}, 'pitch')
            self.newBoardStyle()
            self._board_document = document
            self._board_original_sources = read_style_sources(snapshot['raw'])
            self._board_name = document['metadata']['name']
            self._board_tags = ', '.join(document['metadata'].get('tags', []))
            curves, counts, unverified = reference_measurement(self._board_original_sources)
            self._add_board_source(self._board_name, 'library', draft, curves=curves,
                                   counts=counts, vocal_unverified=unverified)
        except (KeyError, OSError, ValueError, TypeError):
            self._board_notice = tr('未能打开这个唱腔风格。请重新选择文件。')
            self.boardChanged.emit()

    @Slot(QUrl)
    def importBoardStyle(self, url):
        if not url.isLocalFile():
            return
        from vwa.tuning.preset_documents import decode_document, document_digest

        def work(stop, _send):
            path = Path(url.toLocalFile())
            raw = read_regular_bytes(path)
            if decode_document(raw, allow_builtin=True)['type'] != 'style_recipe':
                raise ValueError('请选择唱腔风格。')
            stop_check(stop)
            self.library.import_file(path, expected_revision=self.library.snapshot()['revision'],
                                     expected_sha256=document_digest(raw))

        self._board_command('style-import', '正在导入唱腔风格…',
                            '未能导入风格。请重新选择可用的 .vwastyle 文件。', work,
                            lambda _value: self.refreshBoardLibrary())

    @Slot(str, str, str)
    def manageBoardStyle(self, action, identity, version):
        if action not in ('copy', 'delete') or self.worker.kind:
            return

        def work(stop, _send):
            revision = self.library.snapshot()['revision']
            stop_check(stop)
            if action == 'copy':
                name = self.library.get_document(identity, version)['metadata']['name'][:68]
                self.library.copy(identity, version, name=name + ' · ' + tr('副本'), expected_revision=revision)
            else:
                self.library.delete(identity, version, expected_revision=revision)

        self._board_command('style-library', '正在更新唱腔风格库…',
                            '未能更新风格库，请刷新后重试。', work, lambda _value: self.refreshBoardLibrary())

    @Slot(str, str, QUrl)
    def exportBoardStyle(self, identity, version, url):
        if not url.isLocalFile():
            return
        self._board_command('style-share', '正在导出 .vwastyle…',
                            '未能导出风格，请选择可写入的目录和新文件名。',
                            lambda _stop, _send: self.library.export_file(identity, version, url.toLocalFile()),
                            lambda _value: None)
