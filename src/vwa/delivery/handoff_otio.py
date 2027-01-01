"""Portable OTIO JSON with optional native validation and FCP 7 conversion."""
from pathlib import Path

from vwa.delivery.pv_clip_slicer import clip_tracks
from vwa.app.vwa_io import canonical_json
from vwa.delivery.choreography import note_onsets


def build_otio_timeline(stage_dir, clip, *, fps, alpha=None, overlays=None, clip_events=None, clip_sources=None):
    stage = Path(stage_dir)
    folder = stage / 'timeline'
    folder.mkdir()
    rate = clip.clock.sample_rate

    def time(frame):
        return dict(OTIO_SCHEMA='RationalTime.1', rate=fps, value=frame * fps / rate)

    def span(start, end):
        return dict(OTIO_SCHEMA='TimeRange.1', start_time=time(start), duration=time(end - start))

    def marker(name, color, start, end):
        return dict(OTIO_SCHEMA='Marker.2', name=name, color=color, comment='', metadata={},
                    marked_range=span(start, end))

    markers = [marker(s.label, 'GREEN', s.start, s.end) for s in clip.sections]
    markers.extend(marker(l.text, 'BLUE', l.start, l.end) for l in clip.lyrics)
    markers.extend(marker('Beat', 'RED', b.frame, b.frame) for b in clip.beats)
    for track, frame, note, label, size in note_onsets(clip, fps):
        item = marker(f'T{track + 1} {label}', 'PURPLE', note.start, note.end)
        velocity = note.velocity if note.velocity is not None else 'unknown'
        item['comment'] = f'pitch={note.pitch} track={track + 1} velocity={velocity}'
        item['metadata'] = dict(frame=frame, chord_size=size)
        markers.append(item)
    tracks = []
    duration = span(0, clip.clock.duration_frames)
    layers = {f'V{i}': item for i, item in enumerate(
        overlays if overlays is not None else ([alpha] if alpha else []), 2)}
    for name, path in [('V1', 'artwork/Cover.png'), *((key, item['path']) for key, item in layers.items()),
                       ('A1', 'audio/Master.wav'), ('A2', 'audio/Vocals.wav'),
                       ('A3', 'audio/Instrumental.wav'), ('A4', 'audio/Backing.wav')]:
        if not path or not (stage / path).is_file():
            continue
        muted = name in ('A2', 'A3', 'A4')
        metadata = dict(muted=muted)
        if name in layers:
            layer = layers[name]
            metadata.update(role=layer.get('role', 'lyrics_overlay'), alpha_mode=layer.get('alpha_mode', 'straight'))
            if layer.get('preset') == 'png_sequence':
                metadata.update(sequence=Path(path).name.replace('000000.png', '%06d.png'),
                                frame_count=layer['frame_count'])
        ref = dict(OTIO_SCHEMA='ExternalReference.1', target_url='../' + path, available_range=duration,
                   name=Path(path).name, metadata=metadata)
        item = dict(OTIO_SCHEMA='Clip.2', name=Path(path).stem, source_range=duration, metadata=metadata,
                    effects=[], markers=[], enabled=True, active_media_reference_key='DEFAULT_MEDIA',
                    media_references={'DEFAULT_MEDIA': ref})
        tracks.append(dict(OTIO_SCHEMA='Track.1', kind='Video' if name.startswith('V') else 'Audio',
                           name=name, children=[item], effects=[], markers=[], metadata=metadata, enabled=not muted))
    def frames(first, length):
        return dict(OTIO_SCHEMA='TimeRange.1',
                    start_time=dict(OTIO_SCHEMA='RationalTime.1', rate=fps, value=first),
                    duration=dict(OTIO_SCHEMA='RationalTime.1', rate=fps, value=length))

    total = (clip.clock.duration_frames * fps + rate - 1) // rate
    for track, rows in clip_tracks(clip_events):
        children = []
        cursor = 0
        for event in rows:
            if event.start_frame > cursor:
                children.append(dict(OTIO_SCHEMA='Gap.1', source_range=frames(0, event.start_frame - cursor)))
            source = clip_sources[event.source_index]
            meta = dict(role='clip_slice', flip_x=event.flip_x, hold_tail=event.hold_tail,
                        pitch=event.pitch, label=event.label)
            ref = dict(OTIO_SCHEMA='ExternalReference.1', target_url='../' + source.path,
                       name=Path(source.path).name, metadata={})
            if source.duration_seconds is not None:
                ref['available_range'] = frames(0, source.duration_seconds * fps)
            trim = frames(event.source_start_seconds * fps, event.end_frame - event.start_frame)
            children.append(dict(OTIO_SCHEMA='Clip.2', name=event.label or ref['name'], metadata=meta,
                                 source_range=trim, effects=[], markers=[], enabled=True,
                                 active_media_reference_key='DEFAULT_MEDIA', media_references={'DEFAULT_MEDIA': ref}))
            cursor = event.end_frame
        if cursor < total:
            children.append(dict(OTIO_SCHEMA='Gap.1', source_range=frames(0, total - cursor)))
        tracks.append(dict(OTIO_SCHEMA='Track.1', kind='Video', name=f'Clips {track + 1}', children=children,
                           metadata=dict(role='clip_slice', track_index=track), effects=[], markers=[], enabled=True))
    stack = dict(OTIO_SCHEMA='Stack.1', name='tracks', children=tracks, markers=markers, effects=[], metadata={})
    payload = canonical_json(dict(OTIO_SCHEMA='Timeline.1', name='Song', metadata={}, global_start_time=time(0),
                                  tracks=stack), pretty=True)
    (folder / 'Song.otio').write_text(payload, encoding='utf-8')
    try:
        import opentimelineio as otio
    except (ImportError, OSError):
        return
    timeline = otio.adapters.read_from_string(payload, adapter_name='otio_json')
    if 'fcp_xml' in otio.adapters.available_adapter_names():
        try:
            xml = otio.adapters.write_to_string(timeline, adapter_name='fcp_xml')
        except Exception:
            clip.warnings.append('Optional FCP 7 XML conversion failed.')
        else:
            (folder / 'Song-fcp7.xml').write_text(xml, encoding='utf-8')
