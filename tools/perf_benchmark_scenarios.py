"""Scenario matrix and interaction sequences for the VWA performance baseline."""

from __future__ import annotations

from dataclasses import dataclass
import math


ROUTES = ('processing', 'tuning', 'chorus', 'audio_mixdown', 'video_mixdown',
          'results', 'updates', 'project_convert', 'components')


@dataclass(frozen=True)
class Scenario:
    name: str
    tier: str
    prepare: object


def shell_signals(b):
    b.observe(b.bridge, ('navigationChanged', 'shellAppearanceChanged', 'shellDiagnosticsChanged',
                         'settingsTabChanged'))


def route_switch(b, warm=False, cycles=1):
    shell_signals(b)
    b.navigate('processing')
    if warm:
        for route in (*ROUTES[1:], ROUTES[0]):
            b.navigate(route)

    def run():
        for _ in range(cycles):
            for route in (*ROUTES[1:], ROUTES[0]):
                loader = b.obj('shellLoader_' + route)
                state = 'resident' if loader.property('visited') else 'unmounted'
                b.operation(b.navigate, route, label=f'{route}.{state}')
    return run

def chorus_panel(b):
    b.navigate('chorus')
    previous = b.bridge.loaded_panel('tuning')
    if previous is not None:
        b.wait_for(lambda: not previous._curve_worker.kind and not previous._curve_timer.isActive(),
                   'the previous Tuning curve preview to settle', timeout=60)
    return b.bridge.chorus


def open_chorus(b, chorus, path):
    chorus.openProject(b.url(path), True)
    b.wait_for(lambda: not chorus.worker.kind, 'Chorus project open', timeout=150)
    if len(chorus.project.tracks) != 4 or chorus.project.end != 72:
        raise RuntimeError(f'Chorus load failed: {chorus.view.get("notice")}')
    b.details.update(tracks=len(chorus.project.tracks), phrases=len(chorus.project.phrases))


def chorus_ready(b):
    chorus = chorus_panel(b)
    if not chorus.project.tracks:
        open_chorus(b, chorus, b.fixtures.chorus())
    if not chorus._suggestions:
        # Suggestions are transient in the workbench and are not serialized by ChorusProject.
        from vwa.chorus.chorus_notes import Suggestion
        chorus._suggestions = [Suggestion(track.id, 'timing', phrase.start + .10, phrase.end, .024,
                                          'Benchmark timing recommendation', review=True)
                               for track in chorus.project.tracks[1:]
                               for phrase in chorus.project.phrases[::3]]
        chorus.changed.emit()
        b.fixtures.summary['chorus']['timing_suggestions'] = len(chorus._suggestions)
    if not chorus._curves:
        import numpy as np
        from vwa.chorus.chorus_audio import recording_key
        step = .01
        time = np.arange(7200) * step
        seconds = time.astype(int)
        melody = np.array((57, 60, 62, 64, 62, 60, 55, 57))
        for index, track in enumerate(chorus.project.tracks):
            offset = .025 * index
            voiced = (time - seconds > offset + .02) & (time - seconds < .79 + offset)
            midi = melody[seconds % 8] + (0, 4, 7, -12)[index] + .15 * np.sin(time * 34)
            chorus._curves[recording_key(chorus.project, track)] = (np.where(voiced, midi, np.nan), step)
        b.fixtures.summary['chorus']['pitch_points_per_track'] = len(time)
    chorus.selectTrack('lead-take')
    chorus.viewport(13, 22)
    b.wait(125)
    b.observe(chorus, ('changed', 'tracksChanged', 'phrasesChanged', 'viewportChanged'))
    return chorus


def chorus_load(b):
    path = b.fixtures.chorus()
    chorus = chorus_panel(b)
    b.observe(chorus, ('changed', 'tracksChanged', 'phrasesChanged', 'viewportChanged', 'activityChanged'))
    return lambda: b.operation(open_chorus, b, chorus, path, label='load_project_and_features')


def chorus_viewport(b):
    chorus = chorus_ready(b)
    timeline = b.obj('chorusTimeline')
    # The timeline uses the same Python entry points for wheel pan and zoom.
    def run():
        b.paced(60, lambda index, _: chorus.panViewport(.16 if index % 20 < 10 else -.16),
                label='pan_viewport')
        b.paced(40, lambda index, _: chorus.zoomViewportAt(.98 if index % 20 < 10 else 1 / .98, 23),
                label='zoom_around_anchor')
        b.details['timeline_visible'] = timeline.isVisible()
    return run


def chorus_pitch(b):
    chorus = chorus_ready(b)
    page = b.obj('chorusPage')
    page.setLayer(0)
    chorus.viewport(10, 4)
    chorus.setPitchTool('draw')
    chorus.setPitchSnap(False)
    lane = b.obj('chorusPitchLane')
    mouse = b.obj('chorusPitchDrawArea')
    lane.rebuild()
    b.wait(100)
    b.wait_for(lambda: mouse.isVisible() and mouse.isEnabled() and mouse.width() > 150
               and mouse.height() > 30 and lane.property('drawing'), 'visible Chorus draw area with a voiced contour')
    before = chorus.project.edits
    first = b.point(mouse, mouse.width() * .18, mouse.height() * .55)
    def target(index, total):
        fraction = (index + 1) / total
        return first + b.QPoint(round(mouse.width() * .64 * fraction),
                                round(10 * math.sin(fraction * 8)))
    def run():
        mouse_drag(b, first, target, 60, modifiers=b.Qt.KeyboardModifier.NoModifier,
                   gesture=lambda: bool(as_variant(lane.property('stroke'))))
        if before == chorus.project.edits:
            raise RuntimeError(f'Chorus pitch draw did not commit: {chorus.view.get("notice")}')
        b.details['pitch_contour'] = 'deterministic reference contour with voiced/unvoiced spans'
    return run


def chorus_controls(b):
    chorus = chorus_ready(b)
    track = 'upper-harmony'
    def run():
        for index in range(b.step_count(24)):
            b.operation(chorus.mute, track, label='track_mute')
            b.operation(chorus.solo, track, label='track_solo')
            b.operation(chorus.offsetTrack, track, .005 * (1 + index % 7), label='offset_track')
            b.operation(chorus.undo, label='undo')
            b.operation(chorus.redo, label='redo')
            b.wait(15)
    return run


def mix_panel(b):
    b.navigate('audio_mixdown')
    return b.bridge.mixdown


def open_mix(b, mix, files):
    b.obj('mixdownPage').setTab(3)
    while len(mix.trackIds) < 4:
        if not mix.addTrack():
            raise RuntimeError('Cannot add a Mixdown track')
    for identity, path in zip(mix.trackIds, files):
        mix.chooseSource(identity, b.url(path))
    b.wait_for(lambda: mix.alignment.get('status') in ('ready', 'partial', 'error'),
               'four Mixdown waveforms', timeout=45)
    if len(mix.alignment.get('durations', {})) != 4:
        raise RuntimeError(f'Mixdown waveform load failed: {mix.alignment}')
    b.details.update(track_ids=list(mix.trackIds), durations=mix.alignment['durations'])


def mix_observe(b, mix):
    b.observe(mix, ('viewChanged', 'tracksChanged', 'bandsChanged', 'eqCurveChanged', 'metersChanged',
                    'spectrumChanged', 'alignmentChanged', 'positionChanged'))


def mix_load(b):
    audio = b.fixtures.mixdown()
    mix = mix_panel(b)
    mix_observe(b, mix)
    return lambda: b.operation(open_mix, b, mix, audio, label='open_four_stems_and_waveforms')


def mix_ready(b):
    mix = mix_panel(b)
    if len(mix.alignment.get('durations', {})) != 4:
        open_mix(b, mix, b.fixtures.mixdown())
    mix_observe(b, mix)
    return mix


def mix_faders(b):
    mix = mix_ready(b)
    track = mix.trackIds[1]
    def run():
        b.paced(60, lambda index, total: mix.setTrack(track, 'gain', -15 + index * 15 / total),
                label='fader')
        b.paced(60, lambda index, total: mix.setTrack(track, 'pan', -.7 + 1.4 * index / total),
                label='pan')
    return run


def mix_eq(b):
    mix = mix_ready(b)
    track = mix.trackIds[1]
    page = b.obj('mixdownPage')
    page.select(track)
    page.setTab(0)
    b.wait(60)
    def run():
        b.paced(60, lambda index, total: mix.moveStudioBand(track, 1,
                                                           260 * 6 ** (index / total),
                                                           6 * math.sin(index / 8)),
                label='move_eq_band')
    return run


def mix_waveform(b):
    mix = mix_ready(b)
    page = b.obj('mixdownPage')
    page.setTab(3)
    alignment = b.obj('mixdownAlignment')
    alignment.setProperty('zoom', 4.0)
    def run():
        mix.togglePlay()
        try:
            b.wait_for(lambda: mix.view.get('playing'), f'Mixdown realtime playback ({mix.view.get("message")})',
                       timeout=25)
            b.wait_for(lambda: bool(mix.meters.get('source')), 'first live Mixdown meter reading', timeout=20)
            def inspect(index, _):
                alignment.setProperty('pan', (index + 1) * 97.0)
            b.paced(120, inspect, label='waveform_window_during_playback')
            if alignment.property('start') <= 0 or not as_variant(alignment.property('windows')):
                raise RuntimeError('Mixdown alignment viewport did not produce waveform windows')
            if not any('metersChanged' in key for key in b.signal_events):
                raise RuntimeError('Mixdown playback did not publish meters')
            b.details['playback'] = 'resident, silent output with real DSP/metering'
        finally:
            if mix.view.get('playing') or mix.view.get('loading'):
                mix.togglePlay()
    return run


def output_and_convert(b):
    path = b.fixtures.tuning()
    audio = b.fixtures.audio('delivery-mix', 3, 44100, 2, 0)
    b.navigate('video_mixdown')
    delivery = b.bridge.delivery
    b.observe(delivery, ('changed',))
    converter = b.bridge.converter
    b.observe(converter, ('changed',))
    def inspect():
        converter.loadSource(str(path))
        b.wait_for(lambda: not converter.worker.kind, 'Convert source inspection')
        if not converter.view['hasSource']:
            raise RuntimeError('Conversion source inspection failed')
    def run():
        b.operation(delivery.pick, 'mix_audio_path', b.url(audio), label='delivery_select_audio')
        for index in range(b.step_count(16)):
            def edit():
                delivery.edit('offset_ms', 115 - 10 * index)
                delivery.edit('title', f'Benchmark delivery {index}')
                delivery.edit('description', 'Synthetic mix, credits and delivery metadata')
            b.operation(edit, label='delivery_offset_and_metadata')
            b.wait(15)
        b.operation(b.navigate, 'project_convert', label='convert_mount')
        b.operation(inspect, label='convert_inspect')
        for index in range(b.step_count(16)):
            fmt = ('ustx', 'mid', 'svp', 'musicxml')[index % 4]
            b.operation(converter.setTargetFormat, fmt, label='convert_format')
            b.wait(15)
    return run


def library_and_settings(b):
    b.fixtures.history()
    b.navigate('results')
    bridge = b.bridge
    b.wait_for(lambda: bridge.taskModel.rowCount() == 200, 'Results index with 200 jobs', timeout=120)
    count = bridge.taskModel.rowCount()
    if count != 200:
        raise RuntimeError(f'Results model expected 200 jobs, found {count}')
    b.observe(bridge, ('taskChanged', 'queryChanged', 'selectionChanged', 'settingsTabChanged',
                       'shellAppearanceChanged'))
    listing = b.obj('taskList')
    def run():
        for index in range(b.step_count(24)):
            query = ('', 'Night', 'Day', 'Benchmark')[index % 4]
            b.operation(bridge.setTaskQuery, query, label='results_200_jobs_filter')
            listing.setProperty('contentY', min(index * 99, max(0, listing.property('contentHeight')
                                                                - listing.height())))
            b.operation(b.wheel, b.point(listing), -120, label='results_200_jobs_scroll')
            b.wait(20)
        b.operation(b.navigate, 'components', label='components_mount')
        b.wait_for(lambda: bool(bridge.state.rows), 'Components catalog')
        for index in range(b.step_count(12)):
            query = ('', 'pitch', 'vocal', 'python')[index % 4]
            b.operation(bridge.setQuery, query, label='components_filter')
            b.operation(bridge.selectComponent, bridge.state.rows[index % len(bridge.state.rows)]['id'],
                        label='components_select')
            b.wait(15)
        for index in range(b.step_count(12)):
            tab = ('general', 'hardware', 'storage', 'about')[index % 4]
            b.operation(bridge.openSettingsTab, tab, label='settings_tab_switch')
            b.operation(bridge.support.setSetting, 'reduce_motion', index % 2 == 0, label='settings_toggle')
            b.wait(15)
        b.details['history_rows'] = count
    return run


def endurance_tuning(b):
    tuning = tuning_ready(b, wide=False)
    note, _, _ = note_point(b, tuning)
    identity, start = note['id'], note['start']
    def run():
        for index in range(b.step_count(50)):
            points = [[start + .1 + step * .015, round(39 * math.sin(step / 5 + index), 2)]
                      for step in range(40)]
            accepted = b.operation(tuning.editPitchStroke, identity, 'draw', points,
                                   label='brush_commit', profile=True)
            if not accepted:
                raise RuntimeError(f'Endurance edit {index} failed: {tuning.message}')
            b.wait(20)
        b.operation(tuning._flush_draft, label='flush_draft', profile=True)
    return run


def appearance(b, key, values):
    b.navigate('processing')
    shell_signals(b)
    support = b.bridge.support
    b.observe(support, ('settingsChanged',))
    def run():
        for index in range(b.step_count(12)):
            b.operation(support.setSetting, key, values[index % len(values)], label=key)
            b.wait(25)
    return run


def chrome(b):
    b.navigate('processing')
    shell_signals(b)
    def run():
        for _ in range(2 if b.quick else 4):
            for name in ('toggleSidebar', 'toggleFocusMode', 'toggleArtifacts'):
                toggle = getattr(b.window, name)
                b.operation(toggle, label=name)
                b.wait(40)
                b.operation(toggle, label=name)
                b.wait(40)
    return run


def overlays(b):
    b.navigate('processing')
    shell_signals(b)
    spotlight = b.obj('shellSpotlight')
    search = b.obj('shellSpotlightSearch')
    support = b.bridge.support
    def run():
        for _ in range(2 if b.quick else 5):
            b.operation(spotlight.open, label='spotlight_open')
            b.wait_for(lambda: spotlight.property('visible'), 'spotlight')
            for value in ('v', 'vw', 'vwa', 'mix', ''):
                b.operation(search.setProperty, 'text', value, label='spotlight_search')
                b.wait(15)
            b.operation(spotlight.close, label='spotlight_close')
            b.operation(b.window.showShortcutSheet, True, label='shortcut_sheet')
            b.wait(60)
            b.operation(b.window.showShortcutSheet, True, label='shortcut_sheet_close')
            b.operation(support.showDiagnostics, label='diagnostics')
            b.wait(50)
            b.operation(support.closeDiagnostics, label='diagnostics_close')
    return run


def preparation(b, variant):
    b.navigate('processing')
    bridge = b.bridge
    sources = bridge.preparationSources
    b.observe(bridge, ('draftChanged', 'preparationPresetsChanged'))
    if variant == 'fields':
        def run():
            for index in range(b.step_count(24)):
                fields = (('language', 'ja' if index % 2 else 'zh'),
                          ('bpm', str(120 + index % 12)), ('lyrics', f'Benchmark phrase {index}'))
                def edit():
                    for key, value in fields:
                        bridge.setPreparationField(key, value)
                b.operation(edit, label='three_fields')
                b.wait(15)
        return run
    if variant == 'presets':
        bridge.setPreparationField('language', 'zh')
        bridge.savePreparationPreset('Benchmark Chinese')
        bridge.setPreparationField('language', 'ja')
        bridge.savePreparationPreset('Benchmark Japanese')
        keys = [row['key'] for row in bridge.preparationPresets
                if row['name'] in ('Benchmark Chinese', 'Benchmark Japanese')]
        if len(keys) != 2:
            raise ValueError(f'Expected two saved presets, found {bridge.preparationPresets!r}')
        def run():
            for index in range(b.step_count(16)):
                b.operation(bridge.applyPreparationPreset, keys[index % 2], label='apply_preset')
                b.wait(20)
        return run
    if variant == 'recommendation':
        b.observe(sources, ('recommendationChanged',))
        dialog = b.obj('preparationRecommendationDialog')
        def ready(language):
            recommendation = sources.recommendation
            return not recommendation.get('busy') and len(recommendation.get('cards', [])) == 3 and (
                language is None or recommendation.get('language') == language)
        def open_dialog():
            dialog.open()
            b.wait_for(lambda: ready(None), 'three recommendation cards')
        def run():
            b.operation(open_dialog, label='open_three_cards')
            for index in range(b.step_count(12)):
                language = 'zh' if index % 2 == 0 else 'ja'
                def switch():
                    bridge.setPreparationField('language', language)
                    b.wait_for(lambda: ready(language), f'{language} recommendation cards')
                b.operation(switch, label='switch_singing_language')
            dialog.close()
        return run
    def lyrics():
        for index in range(b.step_count(24)):
            text = ('la na mi ah / a measured synthetic lyric line\n' * 100) + f'Closing line {index}'
            b.operation(bridge.setPreparationField, 'lyrics', text, label='commit_lyrics')
            b.wait(15)
    return lyrics


def tuning_panel(b):
    b.navigate('tuning')
    b.bridge.setTuningTab(0)
    return b.bridge.tuning


def open_tuning(b, tuning, path):
    tuning.chooseProject(b.url(path))
    b.wait_for(lambda: not tuning.worker.kind, 'Tuning project load')
    if tuning.state != 'ready':
        raise RuntimeError(f'Tuning project load state {tuning.state}: {tuning.message}')
    b.wait_for(lambda: len(tuning.project.pitch_strokes) >= 80, 'heavy Tuning draft')


def tuning_load(b):
    path = b.fixtures.tuning()
    tuning = tuning_panel(b)
    b.observe(tuning, ('changed', 'notesChanged', 'tracksChanged', 'regionsChanged', 'studioCurvesChanged'))
    return lambda: b.operation(open_tuning, b, tuning, path, label='load_svp_and_draft', profile=True)


def tuning_ready(b, *, multi=False, wide=True):
    path = b.fixtures.tuning()
    tuning = tuning_panel(b)
    if tuning.project is None:
        open_tuning(b, tuning, path)
    tuning.setMode('multi' if multi else 'single')
    tuning.focusTrack(tuning.project.editable[0])
    tuning.setParameterOpen(True)
    tuning.setSnapEnabled(False)
    tuning.setViewport(32.0 if wide else 0.0, 32.0 if wide else 3.5)
    b.wait(175)
    b.observe(tuning, ('changed', 'notesChanged', 'regionsChanged', 'studioCurvesChanged', 'viewportChanged'))
    return tuning


def mouse_drag(b, first, target, count, *, button=None, modifiers=None, profile=False, gesture=None):
    qt = b.Qt
    button = qt.MouseButton.LeftButton if button is None else button
    if modifiers is None:
        modifiers = (qt.KeyboardModifier.AltModifier if button == qt.MouseButton.LeftButton
                     else qt.KeyboardModifier.NoModifier)
    b.QTest.mouseMove(b.window, first, 0)
    b.operation(lambda: b.QTest.mousePress(b.window, button, modifiers, first, 0), label='press', profile=profile)
    try:
        if gesture is not None and not gesture():
            raise RuntimeError('The press did not start the expected QML gesture')
        b.paced(count, lambda index, total: b.QTest.mouseMove(b.window, target(index, total), 0),
                profile=profile, label='pointer_move')
    finally:
        b.operation(lambda: b.QTest.mouseRelease(b.window, button, modifiers, target(count - 1, count), 0),
                    label='release_commit', profile=profile)


def tuning_viewport(b, variant):
    multi = variant == 'multitrack_pan'
    tuning = tuning_ready(b, multi=multi)
    roll = b.obj('tuningTimelineCanvas')
    mouse = b.obj('tuningScoreMouse')
    point = b.point(mouse, mouse.width() * .8, mouse.height() * .7)
    if multi:
        # In multi-track mode the lane delegates occupy the roll above scoreMouse.
        point = b.point(roll, roll.width() * .8, roll.height() * .78)
    def run():
        if variant in ('pan', 'multitrack_pan'):
            initial = tuning.viewportStart
            def target(index, total):
                return point + b.QPoint(-round((index + 1) * 360 / total), 0)
            mouse_drag(b, point, target, 60, button=b.Qt.MouseButton.MiddleButton, profile=True)
            if tuning.viewportStart <= initial:
                raise RuntimeError('The pan did not change the viewport')
            b.details.update(viewport_start_before=initial, viewport_start_after=tuning.viewportStart)
        else:
            prop = 'visibleSpan' if variant == 'zoom' else 'pitchOffset'
            initial = roll.property(prop)
            modifier = b.Qt.KeyboardModifier.ControlModifier if variant == 'zoom' else None
            def turn(index, _):
                b.wheel(point, 120 if (index // 4) % 2 == 0 else -120, modifier)
                changes.append(roll.property(prop))
            changes = [initial]
            b.paced(40, turn, profile=True, label='wheel')
            if len(set(changes)) <= 1:
                raise RuntimeError(f'The wheel did not change {prop}')
            b.details.update(property=prop, minimum=min(changes), maximum=max(changes))
    return run


def as_variant(value):
    return value.toVariant() if hasattr(value, 'toVariant') else value


def note_point(b, tuning, *, authored=False, geometry=False):
    roll = b.obj('tuningTimelineCanvas')
    pitch_offset = roll.property('pitchOffset')
    top, row_height = roll.property('plotTop'), roll.property('pitchRowHeight')
    left, width = roll.property('plotLeft'), roll.property('plotWidth')
    start, span = tuning.viewportStart, tuning.viewportSpan
    candidates = [row for row in tuning.notes if start <= row['start'] and row['end'] < start + span]
    if authored:
        ids = {stroke['note_id'] for stroke in tuning.project.pitch_strokes}
        candidates = [row for row in candidates if row['id'] in ids]
    # Choose a horizontally complete note on-screen and avoid clipping the first row.
    for row in candidates:
        y = top + (127 - row['pitch'] - pitch_offset + .5) * row_height
        if geometry and (row.get('pitchReason') or not top + 2 * row_height < y < roll.height() - 2 * row_height):
            continue
        if top + 5 < y < roll.height() - 24:
            x = left + (row['start'] + .12 - start) * width / span
            drag_pixels = (row['end'] - row['start'] - .24) * width / span
            return row, b.point(roll, x, y), drag_pixels
    raise RuntimeError(f'No usable visible note (offset={pitch_offset}, notes={len(candidates)})')


def tuning_drag(b, variant):
    tuning = tuning_ready(b, wide=False)
    roll = b.obj('tuningTimelineCanvas')
    erase, parameter, note_drag = (variant == name for name in ('erase', 'parameter', 'note'))
    if erase:
        tuning.setPitchTool('erase')
    elif note_drag:
        tuning.setNoteTool(True)
    else:
        tuning.setPitchTool('draw')
    if note_drag:
        tuning.setViewport(8, 3.5)
        first_note = next(row for row in tuning.notes if math.isclose(row['start'], 8)
                          and not row.get('pitchReason'))
        roll.revealPitch(first_note['pitch'], first_note['trackId'], first_note['id'])
    b.wait(85)
    note, first, dx = note_point(b, tuning, authored=erase, geometry=note_drag)
    issue_before = tuple(tuning.project.pitch_strokes)
    note_before = tuple(tuning.project.note_edits)
    if parameter:
        graph = b.obj('tuningParameterGraph')
        first = b.QPoint(first.x(), b.point(graph).y())
    if note_drag:
        first += b.QPoint(round(dx * .28), 0)
    count = 40 if erase else 20 if note_drag else 60
    def target(index, total):
        fraction = (index + 1) / total
        if note_drag:
            return first + b.QPoint(0, round(2 * roll.property('pitchRowHeight') * fraction))
        return first + b.QPoint(round(dx * fraction), round(12 * math.sin(fraction * 8)))
    def run():
        kind = 'noteGesture' if note_drag else 'pitchGesture'
        def check():
            if parameter:
                return bool(as_variant(b.obj('tuningParameterLane').property('gesture')))
            gesture = as_variant(roll.property(kind))
            return bool(gesture and (not note_drag or gesture.get('action') == 'move'))
        mouse_drag(b, first, target, count, profile=True, gesture=check)
        if (note_drag and tuning.project.note_edits == note_before
                or not note_drag and tuning.project.pitch_strokes == issue_before):
            raise RuntimeError(f'{variant} release left the project unchanged: {tuning.message}')
        b.details.update(note_id=note['id'], gesture=kind, manual_strokes=len(tuning.project.pitch_strokes))
        b.cleanups.append(tuning.undoRegions)
    return run


def tuning_commit(b, erase=False):
    tuning = tuning_ready(b, wide=False)
    tuning.setPitchTool('erase' if erase else 'draw')
    note, _, _ = note_point(b, tuning, authored=erase)
    def run():
        for index in range(b.step_count(18)):
            first = note['start'] + .12
            if not erase and index:
                tuning.undoRegions()
            old = tuning.project.pitch_strokes
            points = [[first + step * .009, (25 + index % 6) * math.sin(step / 9)] for step in range(61)]
            accepted = b.operation(tuning.editPitchStroke, note['id'], 'erase' if erase else 'draw', points,
                                   label='eraser_commit' if erase else 'brush_commit', profile=True)
            if not accepted or old == tuning.project.pitch_strokes:
                raise RuntimeError(f'Tuning commit failed: {tuning.message}')
            if erase:
                tuning.undoRegions()
            b.wait(25)
    return run


def tuning_style(b):
    tuning = tuning_ready(b)
    note = next(row for row in tuning.notes if row['trackId'] == tuning.project.editable[0])
    t = note['start']
    if not tuning.editPitchStroke(note['id'], 'draw', [[t + .1, 43], [t + .5, 31]]):
        raise RuntimeError(f'Could not seed Tuning undo: {tuning.message}')
    def run():
        for _ in range(b.step_count(20)):
            b.operation(tuning.undoRegions, label='undo', profile=True)
            b.operation(tuning.redoRegions, label='redo', profile=True)
            b.wait(15)
        b.paced(40, lambda index, _: tuning.setStyleStrength(.4 + (index % 21) * .025),
                profile=True, label='style_strength')
        def open_library():
            b.bridge.setTuningTab(1)
            b.wait_for(lambda: b.obj('tuningInlineDistillCard').isVisible(), 'inline style library')
        b.operation(open_library, label='style_library')
        b.bridge.setTuningTab(0)
    return run

SCENARIOS = (
    Scenario('shell_route_cold_switch', 'T2', route_switch),
    Scenario('shell_route_warm_switch', 'T2', lambda b: route_switch(b, warm=True)),
    Scenario('shell_theme_toggle', 'T2', lambda b: appearance(b, 'theme', ('light', 'dark'))),
    Scenario('shell_material_switch', 'T2', lambda b: appearance(b, 'material', ('solid', 'glass', 'auto'))),
    Scenario('shell_chrome_toggles', 'T2', chrome),
    Scenario('shell_overlays_spotlight', 'T2', overlays),
    Scenario('prep_field_edits_burst', 'T2', lambda b: preparation(b, 'fields')),
    Scenario('prep_preset_switch', 'T2', lambda b: preparation(b, 'presets')),
    Scenario('prep_rec_dialog_live_lang', 'T2', lambda b: preparation(b, 'recommendation')),
    Scenario('prep_lyrics_edit', 'T2', lambda b: preparation(b, 'lyrics')),
    Scenario('tuning_load_heavy_project', 'T2', tuning_load),
    Scenario('tuning_t1_piano_pan', 'T1', lambda b: tuning_viewport(b, 'pan')),
    Scenario('tuning_t1_piano_zoom', 'T1', lambda b: tuning_viewport(b, 'zoom')),
    Scenario('tuning_t1_pitch_scroll', 'T1', lambda b: tuning_viewport(b, 'scroll')),
    Scenario('tuning_t1_multitrack_pan', 'T1', lambda b: tuning_viewport(b, 'multitrack_pan')),
    Scenario('tuning_t1_timeline_brush_drag', 'T1', lambda b: tuning_drag(b, 'brush')),
    Scenario('tuning_t1_param_lane_brush_drag', 'T1', lambda b: tuning_drag(b, 'parameter')),
    Scenario('tuning_t1_eraser_drag', 'T1', lambda b: tuning_drag(b, 'erase')),
    Scenario('tuning_t2_brush_commit', 'T2', tuning_commit),
    Scenario('tuning_t2_eraser_commit', 'T2', lambda b: tuning_commit(b, erase=True)),
    Scenario('tuning_t2_note_drag_and_commit', 'T2', lambda b: tuning_drag(b, 'note')),
    Scenario('tuning_t2_undo_redo_and_style', 'T2', tuning_style),
    Scenario('chorus_load_heavy_project', 'T2', chorus_load),
    Scenario('chorus_t1_timeline_pan_zoom', 'T1', chorus_viewport),
    Scenario('chorus_t1_pitch_edit_drag', 'T1', chorus_pitch),
    Scenario('chorus_t2_track_controls_undo', 'T2', chorus_controls),
    Scenario('mixdown_load_heavy_session', 'T2', mix_load),
    Scenario('mixdown_t1_fader_pan_scrub', 'T1', mix_faders),
    Scenario('mixdown_t1_eq_band_drag', 'T1', mix_eq),
    Scenario('mixdown_t1_waveform_and_meters', 'T1', mix_waveform),
    Scenario('delivery_offset_and_metadata__convert_format_and_inspect', 'T2', output_and_convert),
    Scenario('results_200_jobs_filter_scroll__components_filter_and_select__settings_tab_switch_and_toggles',
             'T2', library_and_settings),
    Scenario('endurance_route_cycle_3x', 'T3', lambda b: route_switch(b, cycles=1 if b.quick else 3)),
    Scenario('endurance_tuning_50_edits', 'T3', endurance_tuning),
)
