"""QuickChorus score alignment, lyrics recognition, analysis/issues, gain/timing anchors, and pitch note editing."""

from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import QUrl, Slot
from vwa.chorus.chorus_precision import mapped_time, phrase_for
from vwa.chorus.chorus_project import (LYRIC_LANGUAGES, SYLLABLE_GAIN, Edit, Lyric, Score, number)
from vwa.chorus import chorus_review_service as _review_svc
from vwa.chorus.chorus_review_service import _analysis_sources, _check, _meter
def _path(value):
    if isinstance(value, QUrl):
        if not value.isLocalFile():
            raise ValueError('请选择本机文件。')
        value = value.toLocalFile()
    if not value:
        raise ValueError('请选择文件或目录。')
    return Path(str(value)).expanduser().resolve()


class QuickChorusEditsMixin:
    """Vertical controller slice extracted from quick_chorus.py."""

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
            # Wave U2 (CM-1): never reject verified or externally tweaked preparation scores; check file exists and read.
            if not path.is_file():
                raise FileNotFoundError(f'找不到准备任务谱轨：{path.name}')
            source_job = str(candidate.get('jobId', '')) if isinstance(candidate, dict) else ''
            score = Score.read(path, source_kind=source_kind or 'preparation_draft',
                               source_job=source_job, source_label=label or path.name)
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
            if not self._tracks_compatible(project, tuple(t.id for t in vocals), require_score=True):
                self._say('工程已变化，请重新对齐乐谱。')
                return
            if not aligned['tracks'] or aligned['coverage'] < .15:
                self._say('未检测到足够的旋律重合，请手动调整乐谱偏移或确认 MIDI 对应同一首歌。', error=True)
                return
            base = self.project
            updated = replace(base, score=replace(base.score, offset=aligned['offset']))
            for tid, info in aligned['tracks'].items():
                if updated.track(tid) is not None:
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
        lane_mode = 'all_lanes' if self._all_lanes_match else 'track'

        def work(stop, send):
            return _review_svc.run_auto_tune_work(
                project=project, all_vocals=all_vocals, targets=targets, kind=kind,
                selection=selection, timing_strength=timing_strength, pitch_strength=pitch_strength,
                known=known, cached_features=self._features.copy(), cache=cache, stop=stop, send=send,
                lane_mode=lane_mode,
            )

        def done(result):
            working, suggestions, found, added, aligned_info = result
            self._features.update(added)
            self._curves.update({recording_key(project, t): found[t.id] for t in all_vocals if t.id in found})
            if not self._tracks_compatible(project, tuple(t.id for t in targets), require_score=True):
                self._say('工程已变化，请重新执行对照 MIDI 修音。')
                return
            base = working if self.project == project else self.project
            if base is not working and aligned_info and base.score is not None and working.score is not None:
                base = replace(base, score=replace(base.score, offset=working.score.offset))
                for t in working.tracks:
                    if base.track(t.id) is not None and t.id in {row.id for row in targets}:
                        base = base.update_track(t.id, score_lane=t.score_lane, score_octave=t.score_octave)
            next_project, resolved, changed, msg = _review_svc.apply_auto_tune_result(
                base, suggestions, aligned_info, kind=kind,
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
            self._commit(project)
            self._say('已存入工程' if text.strip() else '已清除该轨歌词')
        except ValueError as error:
            self._say(error, error=True)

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
            if not self._tracks_compatible(project, (track.id,)):
                self._say('工程已变化，请在当前版本重新识别。')
                return
            try:
                updated, count = merge_speech_drafts(self.project, track.id, language, phrases, found)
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
        lane_mode = 'all_lanes' if self._all_lanes_match else 'track'

        def work(stop, send):
            result = _review_svc.run_analysis_work(
                project=project, voice_tracks=voice_tracks, all_vocals=all_vocals, targets=targets,
                selection=selection, kind=kind, strength=strength, pitch_strength=pitch_strength,
                has_score=has_score, use_midi_timing=use_midi_timing, language=language,
                cached_features=cached, curves=curves, speech=speech, cache=cache, stop=stop, send=send,
                pitch_smooth=studio[0] / 100. if studio else .5,
                lane_mode=lane_mode,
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
            return suggestions, found, measured, added, failure, prepared, phrases

        def done(result):
            suggestions, found, measured, added, failure, prepared, phrases = result
            self._features.update(added)
            self._curves.update({recording_key(project, track): found[track.id]
                                 for track in voice_tracks if track.id in found})
            self._remember_speech(measured)
            if self.project == project:
                next_project, resolved, applied, msg = prepared
            elif self._tracks_compatible(project, tuple(t.id for t in targets), require_score=has_score):
                next_project, resolved, applied, msg = _review_svc.apply_analysis_result(
                    self.project, phrases, suggestions, failure,
                    full=full, language=language, commit=commit, include_review=include_review,
                )
                if studio and studio[1]:
                    # Preserve gain edits computed on the target tracks if studio gain was requested.
                    leveled_project = prepared[0]
                    for t in targets:
                        new_gains = leveled_project.edits_for(t.id, 'gain')
                        if new_gains != project.edits_for(t.id, 'gain'):
                            next_project = replace(
                                next_project,
                                edits=tuple(sorted(
                                    (*(e for e in next_project.edits if not (e.track == t.id and e.kind == 'gain')),
                                     *new_gains),
                                    key=lambda e: (e.track, e.kind, e.start),
                                )),
                            )
                            applied = True
            else:
                self._say('工程已变化，请按当前版本重新生成建议。')
                return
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
        return replace(row, db=max(-12., min(row.limit, saved.value))) if saved else row

    @Slot(int, float)
    def setSyllableGain(self, index, value):
        if not 0 <= index < len(self._syllables):
            return
        row = self._syllables[index]
        value = max(-12., min(row.limit, number(value)))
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
        if soft and self._intent:
            return
        self._piano_tone.play(midi, soft=bool(soft))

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
            if not self._tracks_compatible(project, (track.id, reference.id)):
                self._say('工程已变化，请按当前版本重新生成。')
            elif edits:
                live_track = self.project.track(track.id) or track
                self._commit_pitch(live_track, edits, '已应用参照走势' if mode == 'contour' else '已跟随参照音高')
            else:
                self._say('本轨与参照在选段中没有重叠的有效音高。')

        self._start('reference-pitch', '正在比较两轨音高', work, done)

    @Slot()
    def findTakes(self):
        from vwa.chorus.chorus_precision_ops import audition_takes

        track, project, span, variant = self._selected_vocal(), self.project, self._selection, self._variant
        if track is None:
            return
        takes = [t for t in project.tracks if t.role == 'take']
        source = self._take_span(track, *span)
        args = dict(start=source[0] + track.offset, end=source[1] + track.offset, source_clock=True)
        phrase = phrase_for(project, span)
        if phrase is None:
            phrase = next(
                (p for p in project.phrases if p.start <= span[0] + .02 and p.end >= span[1] - .02),
                None,
            )
        lyric = phrase.resolved_lyric(track.id) if phrase else None
        if lyric and lyric.confirmed and lyric.text.strip():
            args['lyrics'] = lyric.text.strip()
            if lyric.language in ('zh', 'yue', 'en', 'ja'):
                args['language'] = lyric.language

        def work(stop, send):
            return audition_takes(project, track, takes, args, lambda: _check(stop))

        def done(plans):
            if (project, track.id, span, variant) == (self.project, self._selected, self._selection, self._variant):
                self._take_plans = (project, track.id, span, variant, plans)
                self._say('请选择候选录音。' if plans else '没有覆盖选区的候选录音。')
                self.changed.emit()

        self._start('find-takes', '正在匹配备选录音', work, done)

    @Slot(int)
    def applyTakePlan(self, index):
        from vwa.chorus.chorus_comp import apply_take
        plans = self._take_plans
        if (not self.worker.kind and plans
                and plans[:4] == (self.project, self._selected, self._selection, self._variant)
                and 0 <= index < len(plans[4])):
            self._commit(apply_take(self.project, self._selected_vocal(), plans[4][index][1]))
            self._say('已切换此段录音')

    @Slot(str)
    def repairSelection(self, kind):
        track = self._selected_vocal()
        if track is None or self.worker.kind or kind not in ('declip', 'depop', 'declick', 'clear'):
            return
        left, right = self._take_span(track, *self._selection)
        a, b = left + track.offset, right + track.offset
        if b <= a:
            return
        edits = () if kind == 'clear' else (Edit(track.id, 'repair', a, b,
                .94 if kind == 'depop' else 1., manual=True, basis=kind),)
        self._commit(self.project.replace_region(track.id, 'repair', a, b, edits), keep_suggestions=True)
        self._say('已移除选区修复' if kind == 'clear' else '已应用选区录音修复')

    @Slot(bool)
    def setAllLanesMatch(self, enabled):
        flag = bool(enabled)
        if self._all_lanes_match != flag:
            self._all_lanes_match = flag
            self.changed.emit()

    @Slot(str, result=bool)
    @Slot(str, int, result=bool)
    def bindSelectionScoreLane(self, lane_id, octave=0):
        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return False
        track = self._selected_vocal()
        if track is None:
            self._say('请先在人声音轨上选中一个范围。', error=True)
            return False
        score = self.project.score
        if not score or not score.lanes:
            self._say('请先导入参考谱，再绑定选区谱轨。', error=True)
            return False
        lane_text = str(lane_id or '').strip()
        if lane_text and not any(item.id == lane_text for item in score.lanes):
            self._say('找不到指定的参考谱轨。', error=True)
            return False
        oct_val = int(octave)
        if oct_val not in (-24, -12, 0, 12, 24):
            oct_val = max(-24, min(24, round(oct_val / 12) * 12))
        first, last = self._selection
        try:
            updated = self.project.set_lane_binding(track.id, first, last, lane_text, oct_val)
        except ValueError as error:
            self._say(error, error=True)
            return False
        self._commit(updated, keep_suggestions=True)
        if lane_text:
            lane_name = next((item.name for item in score.lanes if item.id == lane_text), lane_text)
            self._say(f'已为选区绑定参考谱轨：{lane_name}（可撤销）')
        else:
            self._say('已清除选区的局部谱轨绑定')
        return True

    @Slot(result=bool)
    @Slot(str, result=bool)
    def generateHarmonyRegion(self, mode='lower_3rd'):
        from vwa.chorus.chorus_analysis import harmony_region_to_score
        from vwa.chorus.chorus_audio import recording_key

        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return False
        allowed_modes = ('lower_3rd', 'upper_3rd', 'closest_harmony', 'lower_6th', 'lower_5th', 'lower_4th', 'unison')
        mode_key = str(mode or 'lower_3rd')
        if mode_key not in allowed_modes:
            self._say(f'不支持的和声模式：{mode_key}', error=True)
            return False
        project = self.project
        track = self._selected_vocal()
        if track is None:
            self._say('请先在人声音轨上选中一个范围。', error=True)
            return False
        score = project.score
        if not score or not score.lanes:
            self._say('请先导入参考谱，再生成选区和声。', error=True)
            return False
        first, last = self._selection
        rec_key = recording_key(project, track)
        pitch_strength = max(0., min(1., self._batch_strength['pitch'] / 100.))
        drift_strength = min(1., 1.1 * (self._studio_amounts['smooth'] / 100.))

        def apply_curve(curve):
            if not self._tracks_compatible(project, (track.id,), require_score=True) or self._selected != track.id:
                self._say('工程已变化，请重新生成选区和声。')
                return False
            live_project = self.project
            live_track = live_project.track(track.id) or track
            mid_t = 0.5 * (first + last)
            b_lane, b_oct = live_project.score_binding_for(live_track.id, mid_t)
            try:
                updated, info = harmony_region_to_score(
                    live_project, live_track, curve, first, last,
                    mode=mode_key, lane_id=b_lane, target_octave=b_oct,
                    pitch_strength=pitch_strength, drift_strength=drift_strength,
                )
            except ValueError as error:
                self._say(error, error=True)
                return False
            applied = int(info.get('applied', 0))
            if not applied:
                self._say('选区内没有可匹配参考谱的人声音符，未能生成和声。')
                return False
            in_key_pct = round(float(info.get('in_key_pct', 0.0)))
            warn_cnt = int(info.get('shift_warnings_count', 0))
            self._commit(updated, keep_suggestions=True, variant='processed')
            msg = f'已生成和声（{applied} 处音符 · 调内率 {in_key_pct}%），可撤销。'
            if warn_cnt > 0:
                msg += f' 另有 {warn_cnt} 处变调幅度较大，建议试听核对。'
            self._say(msg)
            return True

        if rec_key in self._curves:
            return apply_curve(self._curves[rec_key])

        cache = self._cache_dir()

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import estimate_many

            check = lambda: _check(stop)
            with _analysis_sources(project, (track,), cache, self._features.copy(), check, send) as (audio, _, added):
                curve = estimate_many(
                    (audio[track.id],), cache, check,
                    lambda i, label: _meter(send, 'analyze', i, 1, label),
                )[track.id]
            check()
            return curve, added

        def done(result):
            curve, added = result
            self._features.update(added)
            self._curves[rec_key] = curve
            apply_curve(curve)

        return bool(self._start('harmony-region', '正在生成选区和声', work, done))

    @Slot()
    def scanTrackDamage(self):
        project = self.project
        track = project.track(self._selected)
        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return
        if track is None or track.role != 'vocal':
            self._say('请先选择一条人声音轨再扫描损伤。', error=True)
            return

        def work(stop, send):
            from vwa.chorus.chorus_audio import _comped_audio
            from vwa.chorus.chorus_restoration import scan_damage

            check = lambda: _check(stop)
            _meter(send, 'analyze', 0, 1, f'扫描干声损伤 · {track.name}')
            data = _comped_audio(project, track, project.rate, check)
            check()
            raw = scan_damage(data, project.rate, track.offset, 30)
            check()
            return _review_svc.format_damage_hits(raw, track_id=track.id)

        def done(hits):
            if not self._tracks_compatible(project, (track.id,)):
                self._say('工程已变化，请重新扫描损伤。')
                return
            self._damage_hits = tuple(hits)
            if hits:
                self._say(f'扫描完成：检测到 {len(hits)} 处疑似损伤（爆音/喷麦/咔嗒），可逐项定位或一键修复。')
            else:
                self._say('扫描完成：未检测到明显的爆音、喷麦或咔嗒脉冲。')

        self._start('scan-damage', '正在扫描干声损伤', work, done)

    def _select_damage_hit(self, hit):
        track = self.project.track(hit.get('trackId') or self._selected)
        if track is None or track.role != 'vocal':
            return None
        variant = self._active_variant if self._intent and self._active_variant else self._variant
        timing_edits = self.project.edits_for(track.id, 'timing') if variant in ('timing', 'processed') else ()
        if timing_edits:
            disp_a = self._display_time_for(track, hit['start'] - track.offset, timing_edits)
            disp_b = self._display_time_for(track, hit['end'] - track.offset, timing_edits)
            if disp_b < disp_a:
                disp_a, disp_b = disp_b, disp_a
        else:
            disp_a, disp_b = hit['start'], hit['end']
        a, b = self._bounds(disp_a, disp_b)
        if b <= a:
            return None
        self._select(track.id, (a, b))
        center = 0.5 * (a + b)
        span = max(.8, min(4.0, (b - a) + 1.6))
        self._set_viewport(center - span * .5, span)
        target_pos = max(self.project.start, min(self.project.end, a - .15))
        self._last_nav_action = 'selection'
        self._set_position(target_pos)
        if self._session and self._session_geometry == self._geometry():
            self._seek_serial = self._session.seek(self._frame(target_pos))
        return track

    @Slot(int)
    def focusDamageHit(self, index):
        if not 0 <= index < len(self._damage_hits):
            return
        hit = self._damage_hits[index]
        if self._select_damage_hit(hit) is not None:
            self.changed.emit()

    @Slot(int)
    def applyDamageHit(self, index):
        if self.worker.kind or not 0 <= index < len(self._damage_hits):
            return
        hit = self._damage_hits[index]
        if self._select_damage_hit(hit) is not None:
            self.repairSelection(hit['kind'])

    @Slot()
    def scanUnisonIssues(self):
        from vwa.chorus.chorus_audio import recording_key

        if self.worker.kind:
            self._say('请等待当前合唱操作完成，或先取消。')
            return
        project = self.project
        vocals = tuple(t for t in project.tracks if t.role == 'vocal' and not t.muted)
        if len(vocals) < 2:
            vocals = tuple(t for t in project.tracks if t.role == 'vocal')
        if len(vocals) < 2:
            self._say('至少需要 2 条人声轨才能进行齐唱音差体检。', error=True)
            return
        known = {t.id: self._curves[k] for t in vocals if (k := recording_key(project, t)) in self._curves}

        def finish_scan(curves_map):
            if not self._tracks_compatible(project, tuple(t.id for t in vocals)):
                self._say('工程已变化，请重新执行齐唱音差体检。')
                return
            live_vocals = tuple(self.project.track(t.id) or t for t in vocals)
            issues = _review_svc.detect_unison_spread(self.project, live_vocals, curves_map)
            self._unison_issues = issues
            if issues:
                self._say(f'齐唱体检发现 {len(issues)} 处音差偏大（> 60¢），点击可定位核对。')
            else:
                self._say('齐唱体检通过，未发现明显齐唱音差（> 60¢）。')

        if len(known) == len(vocals):
            finish_scan(known)
            return

        cache = self._cache_dir()

        def work(stop, send):
            from vwa.analysis.vocal_analyzer import estimate_many

            check = lambda: _check(stop)
            with _analysis_sources(project, vocals, cache, self._features.copy(), check, send) as (audio, _, added):
                missing = tuple(audio[t.id] for t in vocals if t.id not in known)
                if missing:
                    known.update(estimate_many(
                        missing, cache, check,
                        lambda i, label: _meter(send, 'analyze', i, len(missing), label),
                    ))
            check()
            return known, added

        def done(result):
            found, added = result
            self._features.update(added)
            self._curves.update({recording_key(project, t): found[t.id] for t in vocals if t.id in found})
            finish_scan(found)

        self._start('scan-unison', '正在检查齐唱音差', work, done)

    @Slot(int)
    def focusUnisonIssue(self, index):
        if not 0 <= index < len(self._unison_issues):
            return
        row = self._unison_issues[index]
        target_id = row['trackA'] if self.project.track(row['trackA']) else self._selected
        a, b = self._bounds(row['start'], row['end'])
        if b <= a:
            return
        self._select(target_id, (a, b))
        self._mode = 'pitch'
        center = 0.5 * (a + b)
        span = max(2.5, min(8.0, (b - a) + 2.0))
        self._set_viewport(center - span * .5, span)
        target_pos = max(self.project.start, min(self.project.end, a - .12))
        self._last_nav_action = 'selection'
        self._set_position(target_pos)
        if self._session and self._session_geometry == self._geometry():
            self._seek_serial = self._session.seek(self._frame(target_pos))
        self._focus_revision = getattr(self, '_focus_revision', 0) + 1
        self.changed.emit()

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
