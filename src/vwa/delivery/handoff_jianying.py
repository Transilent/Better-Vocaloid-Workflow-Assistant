"""Experimental one-way export. Only a fresh temporary draft folder is exposed to the adapter."""
from importlib import import_module, metadata
import json
from pathlib import Path, PureWindowsPath
import re
import sys

from vwa.app.common import COMPONENTS_ROOT
from vwa.delivery.pv_clip_slicer import clip_tracks
from vwa.app.vwa_io import canonical_json, resilient_tempdir


def _adapter():
    root = COMPONENTS_ROOT / 'dependencies/optional/pv_jianying'
    for base in (root / 'current', root):
        for folder in (base, base / 'Lib/site-packages', base / 'site-packages'):
            if (folder / 'pyJianYingDraft/__init__.py').is_file() and str(folder) not in sys.path:
                sys.path.append(str(folder))
    return import_module('pyJianYingDraft')


def jianying_adapter_status() -> dict:
    try:
        module = _adapter()
        version = getattr(module, '__version__', '')
        if not version:
            try:
                version = metadata.version('pyJianYingDraft')
            except metadata.PackageNotFoundError:
                version = 'unknown'
        if not hasattr(module, 'DraftFolder'):
            raise ImportError
    except Exception:
        return dict(available=False, experimental=True, version='', reason='pv_jianying is missing or unavailable.')
    return dict(available=True, experimental=True, version=str(version), reason='')


def _portable(value, paths):
    if isinstance(value, dict):
        return {key: _portable(item, paths) for key, item in value.items()}
    if isinstance(value, list):
        return [_portable(item, paths) for item in value]
    if isinstance(value, str) and PureWindowsPath(value).root:
        try:
            return paths.get(Path(value).resolve(), value)
        except OSError:
            return value
    return value


def build_jianying_draft(stage_dir, *, master_audio, srt_path, cover_path, duration_seconds,
                         title, warnings, width=1920, height=1080, fps=30,
                         clip_events=None, clip_sources=None) -> dict | None:
    status = jianying_adapter_status()
    if not status['available']:
        warnings.append(status['reason'])
        return None
    stage = Path(stage_dir).resolve()
    target = stage / 'jianying'
    try:
        if target.exists():
            raise FileExistsError
        paths = {}
        media = [stage / s.path for s in clip_sources or ()]
        for source in (master_audio, cover_path, srt_path, *media):
            if source:
                actual = Path(source).resolve(strict=True)
                paths[actual] = '../../' + actual.relative_to(stage).as_posix()
        jy = _adapter()
        name = 'VWA-' + re.sub(r'[^\w-]', '_', title)[:60]
        with resilient_tempdir(stage.parent, prefix='.draft-', stale_seconds=0) as tmp:
            fresh = tmp / 'drafts'
            fresh.mkdir()
            script = jy.DraftFolder(str(fresh)).create_draft(name, width, height, allow_replace=False)
            span = jy.Timerange(0, round(duration_seconds * 1_000_000))

            def add(kind, segment):
                if hasattr(script, 'append_track'):
                    script.append_track(jy.TrackSpec(kind))
                else:
                    script.add_track(kind)
                script.add_segment(segment)

            add(jy.TrackType.audio, jy.AudioSegment(str(master_audio), span))
            if cover_path:
                add(jy.TrackType.video, jy.VideoSegment(str(cover_path), span))
            for index, rows in clip_tracks(clip_events):
                track = f'Clips {index + 1}'
                if hasattr(script, 'append_track'):
                    script.append_track(jy.TrackSpec(jy.TrackType.video, track))
                else:
                    script.add_track(jy.TrackType.video, track)
                for event in rows:
                    start = round(event.start_frame * 1_000_000 / fps)
                    length = round(event.end_frame * 1_000_000 / fps) - start
                    trim = round(event.source_start_seconds * 1_000_000)
                    duration = clip_sources[event.source_index].duration_seconds
                    if duration is not None:
                        length = min(length, round(duration * 1_000_000) - trim)
                    settings = {}
                    if hasattr(jy, 'ClipSettings'):
                        settings['clip_settings'] = jy.ClipSettings(flip_horizontal=event.flip_x)
                    segment = jy.VideoSegment(str(media[event.source_index]), jy.Timerange(start, length),
                                              source_timerange=jy.Timerange(trim, length), volume=0, **settings)
                    script.add_segment(segment, track)
            if srt_path:
                script.import_srt(str(srt_path), track_name='Lyrics')
            script.save()
            for path in (fresh / name).glob('*.json'):
                data = _portable(json.loads(path.read_bytes()), paths)
                path.write_text(canonical_json(data, pretty=True), encoding='utf-8')
            content = json.loads((fresh / name / 'draft_content.json').read_bytes())
            kinds = {track['type'] for track in content['tracks'] if track.get('segments')}
            if 'audio' not in kinds or (srt_path and 'text' not in kinds) or ((cover_path or clip_events) and 'video' not in kinds):
                raise ValueError('Incomplete draft')
            fresh.rename(target)
    except Exception as exc:
        detail = re.sub(
            r'(?i)(?:[a-z]:[\\/][^\s,;\"\')]+|/(?:Users|home|private|var|tmp|etc|opt|mnt|Volumes)/[^\s,;\"\')]+)',
            '<path>', str(exc),
        ).strip()[:160]
        summary = f'{type(exc).__name__}: {detail}' if detail else type(exc).__name__
        warnings.append(f'Experimental Jianying draft skipped ({summary}). Import the staged media and SRT manually.')
        return None
    return dict(status, path='jianying/' + name, caveat='Experimental one-way draft. Relink media if required.')
