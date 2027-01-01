"""Generate a self-contained ES3 script alongside its readable composition data."""
from dataclasses import asdict
import json
from pathlib import Path

from vwa.delivery.pv_clip_slicer import clip_tracks
from vwa.app.vwa_io import canonical_json
from vwa.delivery.choreography import note_onsets


def build_ae_composition(stage_dir, clip, *, width, height, fps, translations=(), alpha=None, overlays=None,
                         clip_events=None, clip_sources=None):
    stage = Path(stage_dir)
    folder = stage / 'after-effects'
    folder.mkdir()
    rate = clip.clock.sample_rate

    def timed(item):
        return dict(start=item.start / rate, end=item.end / rate, text=item.text)

    lyrics = []
    for line in clip.lyrics:
        row = timed(line)
        matches = [cue for cue in translations if cue.start < row['end'] and cue.end > row['start']]
        match = max(matches, key=lambda cue: min(cue.end, row['end']) - max(cue.start, row['start']), default=None)
        lyrics.append(dict(row, translation=match.text if match else line.translation or '',
                           tokens=[timed(token) for token in line.tokens]))
    note_tracks = {}
    for track, frame, note, label, size in note_onsets(clip, fps):
        events = note_tracks.setdefault(track, [])
        events.append(dict(frame=frame, pitch=note.pitch, velocity_known=note.velocity is not None,
                           velocity=note.velocity if note.velocity is not None else -1,
                           duration=(note.end - note.start) / rate, flip=len(events) % 2 == 0,
                           label=label, chord_size=size))
    layers = [dict(path='../' + item['path'], role=item.get('role', 'lyrics_overlay'),
                   alpha_mode=item.get('alpha_mode', 'straight'), sequence=item.get('preset') == 'png_sequence')
              for item in (overlays if overlays is not None else ([alpha] if alpha else []))]
    data = dict(schema='vwa.ae_composition/v1', width=width, height=height, fps_num=fps, fps_den=1,
                duration_seconds=clip.clock.duration_frames / rate, sample_rate=rate,
                note_tracks=[dict(track_index=i, events=events) for i, events in note_tracks.items()],
                master='../audio/Master.wav',
                stems=[dict(path='../' + item.relative_to(stage).as_posix(), muted=True)
                       for item in sorted((stage / 'audio').glob('*.wav')) if item.name != 'Master.wav'],
                cover='../artwork/Cover.png' if 'cover' in clip.assets else None,
                overlay=layers[0]['path'] if layers else None, overlays=layers, lyrics=lyrics,
                sections=[dict(start=s.start / rate, end=s.end / rate, label=s.label) for s in clip.sections],
                beats=[dict(time=b.frame / rate, strength=b.strength) for b in clip.beats],
                font_name='MicrosoftYaHei', warnings=clip.warnings)
    data['clip_sources'] = [dict(asdict(s), path='../' + s.path) for s in clip_sources or ()]
    data['clip_tracks'] = [dict(track_index=i, events=[asdict(e) for e in rows])
                           for i, rows in clip_tracks(clip_events)]
    (folder / 'Composition.json').write_text(canonical_json(data, pretty=True), encoding='utf-8')
    literal = json.dumps(data, ensure_ascii=True, allow_nan=False, indent=2)
    (folder / 'BuildComposition.jsx').write_text(_SCRIPT.replace('__DATA__', literal), encoding='utf-8-sig')


_SCRIPT = r"""(function () {
    var VWA_COMPOSITION = __DATA__;
    var d = VWA_COMPOSITION, base = File($.fileName).parent;
    var fps = d.fps_num / d.fps_den, issues = d.warnings.slice(0);
    var comp, audio, artwork, lyrics, i, j, line, layer, fontOK = true;

    function asset(path, folder, muted, overlay) {
        if (!path) return;
        try {
            var file = File(base.fsName + "/" + path);
            if (!file.exists) { issues.push("Missing: " + path); return; }
            var options = new ImportOptions(file);
            if (overlay && /\.png$/i.test(path)) options.sequence = true;
            var item = app.project.importFile(options);
            item.parentFolder = folder;
            if (overlay) {
                item.mainSource.alphaMode = AlphaMode.STRAIGHT;
                if (options.sequence) item.mainSource.conformFrameRate = fps;
            }
            var l = comp.layers.add(item);
            l.startTime = 0;
            if (muted) l.audioEnabled = false;
            if (overlay && folder === lyrics) l.enabled = false;
            if (folder === artwork) {
                var scale = 100 * Math.min(d.width / item.width, d.height / item.height);
                l.property("ADBE Transform Group").property("ADBE Scale").setValue([scale, scale]);
                l.outPoint = d.duration_seconds;
            }
        } catch (e) { issues.push("Import failed: " + path + " " + e.toString()); }
    }

    function mark(prop, time, text) {
        var k = prop.numKeys ? prop.nearestKeyIndex(time) : 0;
        if (k && Math.abs(prop.keyTime(k) - time) < 0.000001)
            text = prop.keyValue(k).comment + " / " + text;
        prop.setValueAtTime(time, new MarkerValue(text));
    }

    function addClips() {
        var folder = app.project.items.addFolder("Clips"), sources = [];
        var k, t, path, item, events, e, layer, scale, start, end, source_in;
        for (k = 0; k < d.clip_sources.length; k++) {
            path = d.clip_sources[k].path;
            try {
                item = app.project.importFile(new ImportOptions(File(base.fsName + "/" + path)));
                item.parentFolder = folder;
                sources[k] = item;
            } catch (err) { issues.push("Import failed: " + path); }
        }
        for (t = 0; t < d.clip_tracks.length; t++) {
            events = d.clip_tracks[t].events;
            for (k = 0; k < events.length; k++) {
                e = events[k];
                item = sources[e.source_index];
                if (!item) continue;
                start = e.start_frame / fps;
                end = e.end_frame / fps;
                source_in = e.source_start_seconds;
                layer = comp.layers.add(item);
                if (layer.hasAudio) layer.audioEnabled = false;
                layer.startTime = start - source_in;
                layer.inPoint = start;
                layer.outPoint = end;
                scale = 100 * Math.min(d.width / item.width, d.height / item.height);
                layer.property("ADBE Transform Group").property("ADBE Scale").setValue(
                    e.flip_x ? [-scale, scale] : [scale, scale]);
                if (e.hold_tail) mark(layer.property("ADBE Marker"), start, "Hold last frame");
            }
        }
    }

    function addNoteController(track) {
        var events = track.events, times = [], values = [[], [], [], []];
        var names = ["Pitch", "Velocity", "Flip", "Duration"], k, s, e, effect, slider;
        if (!events.length) return;
        var ctrl = comp.layers.addNull(d.duration_seconds);
        ctrl.name = "VWA Notes Track " + (track.track_index + 1);
        ctrl.guideLayer = true;
        ctrl.startTime = 0;
        var markers = ctrl.property("ADBE Marker");
        for (k = 0; k < events.length; k++) {
            e = events[k];
            times.push(e.frame / fps);
            values[0].push(e.pitch);
            values[1].push(e.velocity);
            values[2].push(e.flip ? 1 : -1);
            values[3].push(e.duration);
            markers.setValueAtTime(times[k], new MarkerValue(e.label));
        }
        // Adding another effect invalidates existing indexed property references.
        for (s = 0; s < names.length; s++) {
            effect = ctrl.property("ADBE Effect Parade").addProperty("ADBE Slider Control");
            effect.name = names[s];
            slider = effect.property("ADBE Slider Control-0001");
            slider.setValuesAtTimes(times, values[s]);
            for (k = 1; k <= slider.numKeys; k++)
                slider.setInterpolationTypeAtKey(k, KeyframeInterpolationType.HOLD, KeyframeInterpolationType.HOLD);
        }
    }

    function addText(row, translated) {
        var l = comp.layers.addText(translated ? row.translation : row.text);
        l.name = (translated ? "Translation " : "Lyric ") + (i + 1);
        l.inPoint = row.start;
        l.outPoint = row.end;
        var prop = l.property("ADBE Text Properties").property("ADBE Text Document");
        var doc = prop.value;
        doc.justification = ParagraphJustification.CENTER_JUSTIFY;
        doc.fontSize = translated ? 38 : 58;
        doc.applyFill = true;
        doc.fillColor = [1, 1, 1];
        if (fontOK) {
            try { doc.font = d.font_name; } catch (e) { fontOK = false; }
        }
        prop.setValue(doc);
        l.property("ADBE Transform Group").property("ADBE Position").setValue(
            [d.width / 2, d.height * (translated ? 0.92 : 0.84)]);
        return l;
    }

    app.beginUndoGroup("VWA 导入合成");
    try {
        if (!app.project) app.newProject();
        audio = app.project.items.addFolder("Audio");
        artwork = app.project.items.addFolder("Artwork");
        lyrics = app.project.items.addFolder("Lyrics");
        comp = app.project.items.addComp("Song", d.width, d.height, 1, d.duration_seconds, fps);
        asset(d.master, audio, false, false);
        for (i = 0; i < d.stems.length; i++) asset(d.stems[i].path, audio, true, false);
        asset(d.cover, artwork, false, false);
        if (d.clip_sources.length) addClips();
        if (d.overlays) {
            for (i = 0; i < d.overlays.length; i++) {
                var overlay = d.overlays[i];
                asset(overlay.path, overlay.role === "sprite_overlay" ? artwork : lyrics, false, true);
            }
        } else asset(d.overlay, lyrics, false, true);
        for (i = 0; i < d.note_tracks.length; i++) addNoteController(d.note_tracks[i]);
        if (app.fonts && app.fonts.getFontsByPostScriptName) {
            var fonts = app.fonts.getFontsByPostScriptName(d.font_name);
            fontOK = fonts.length > 0 && !fonts[0].isSubstitute;
        }
        for (i = 0; i < d.sections.length; i++)
            mark(comp.markerProperty, d.sections[i].start, d.sections[i].label);
        for (i = 0; i < d.lyrics.length; i++) {
            line = d.lyrics[i];
            layer = addText(line, false);
            mark(comp.markerProperty, line.start, line.text);
            for (j = 0; j < line.tokens.length; j++)
                mark(layer.property("ADBE Marker"), line.tokens[j].start, line.tokens[j].text);
            if (line.translation) addText(line, true);
        }
        if (!fontOK && d.lyrics.length) issues.push("Missing font: " + d.font_name);
        comp.openInViewer();
    } finally { app.endUndoGroup(); }
    if (issues.length) alert(issues.join("\n"));
}());
"""
