"""Write the audio-only subset of a REAPER project.

See https://fileformats.org/audio/music-project/rpp/items/ and WDL/lineparse.h.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any
from uuid import uuid4

from vwa.app.vwa_io import atomic_write_bytes
from vwa.app.vwa_paths import strip_extended_prefix


def _quote(value):
    text = str(value).replace('\r', ' ').replace('\n', ' ').replace('\0', '')
    for quote in ('"', "'", '`'):
        if quote not in text:
            return quote + text + quote
    return '`' + text.replace('`', "'") + '`'


def _rows(parameters):
    yield from parameters.get('vocals', ())
    backing = parameters.get('instrumental')
    if isinstance(backing, Mapping) and backing.get('path'):
        yield dict({'id': 'instrumental'}, **backing)
    elif parameters.get('instrumental_path'):
        row = {k.removeprefix('instrumental_'): v for k, v in parameters.items() if k.startswith('instrumental_')}
        yield dict(row, id='instrumental', gain_db=row.get('gain_db', row.get('db', 0)))


_REAPER_SOURCE_BY_SUFFIX = {
    '.wav': 'WAVE',
    '.wave': 'WAVE',
    '.rf64': 'WAVE',
    '.aif': 'WAVE',
    '.aiff': 'WAVE',
    '.flac': 'FLAC',
    '.mp3': 'MP3',
    '.ogg': 'OGG',
    '.m4a': 'VIDEO',
    '.aac': 'VIDEO',
}


def _reaper_source_and_duration(path: Path, key: str) -> tuple[str, float]:
    """Resolve REAPER <SOURCE ...> tag and duration in seconds for WAV and non-WAV tracks."""
    import soundfile as sf

    suffix = path.suffix.casefold()
    source_type = _REAPER_SOURCE_BY_SUFFIX.get(suffix)
    try:
        info = sf.info(str(path))
        if info.frames > 0 and info.samplerate > 0:
            if source_type is None:
                fmt = str(info.format or '').upper()
                if fmt in ('WAV', 'WAVEX', 'RF64', 'AIFF'):
                    source_type = 'WAVE'
                elif fmt == 'FLAC':
                    source_type = 'FLAC'
                elif fmt == 'OGG':
                    source_type = 'OGG'
                elif fmt == 'MP3':
                    source_type = 'MP3'
            if source_type is not None:
                return source_type, float(info.frames) / float(info.samplerate)
    except (OSError, RuntimeError, ValueError):
        pass
    from vwa.analysis.audio_primitives import probe_media_json

    probed = probe_media_json(path)
    if probed is not None and probed.has_audio and probed.duration and probed.duration > 0:
        return source_type or 'WAVE', float(probed.duration)
    raise ValueError(f'Unable to probe audio duration for {key}')


def export_reaper_project(parameters: Mapping[str, Any], output_rpp: str | Path, *,
                          stem_mode: str = 'dry_relative', bpm: float | None = None,
                          sample_rate: int = 44100, wet_stems: Mapping[str, Path] | None = None,
                          overwrite: bool = True) -> dict[str, Any]:
    """Export dry sources or rendered stems keyed by track ID. Wet timing is baked."""
    target = Path(output_rpp).absolute()
    tempo = float(parameters.get('bpm', 120) if bpm is None else bpm)
    if target.suffix.lower() != '.rpp' or stem_mode not in ('dry_relative', 'copy_dry_stems', 'wet_stems'):
        raise ValueError('Invalid REAPER project extension or stem mode')
    if not math.isfinite(tempo) or tempo <= 0 or type(sample_rate) is not int or sample_rate <= 0:
        raise ValueError('Invalid project tempo or sample rate')
    lines = ['<REAPER_PROJECT 0.1 "7.0" 0', f'  TEMPO {tempo} 4 4', f'  SAMPLERATE {sample_rate} 1 0']
    copies = []
    count = relative = 0
    directory = target.with_name(target.stem + '_stems')
    for number, row in enumerate(_rows(parameters), 1):
        key = row.get('id', f'vocal-{number}')
        wet = stem_mode == 'wet_stems'
        source = (wet_stems or {}).get(key) if wet else row.get('path')
        if not source:
            raise ValueError(f'Missing audio for {key}')
        path = Path(source).resolve(strict=True)
        source_type, duration = _reaper_source_and_duration(path, key)
        offset = 0. if wet else (float(row['offset_ms']) / 1000 if 'offset_ms' in row
                                else float(row.get('offset_seconds', row.get('offset', 0))))
        gain = float(row.get('gain_db', row.get('gain', 0)))
        pan = float(row.get('pan', 0))
        if not math.isfinite(offset) or not -1 <= pan <= 1 or not -1000 <= gain <= 1000:
            raise ValueError(f'Invalid mixer values for {key}')
        position, slip = max(0., offset), max(0., -offset)
        length = duration - slip
        if length <= 0:
            raise ValueError(f'Offset trims the entire stem for {key}')
        name = row.get('name') or row.get('label') or path.stem
        if stem_mode == 'copy_dry_stems':
            destination = directory / f'{number:02d}_{path.name}'
            copies.append((path, destination))
            path = destination
        try:
            filename = os.path.relpath(strip_extended_prefix(str(path)), strip_extended_prefix(str(target.parent))).replace('\\', '/')
            relative += 1
        except ValueError:
            # Windows cannot express a relative path across volumes.
            filename = strip_extended_prefix(str(path))
        mute = int(bool(row.get('muted', row.get('mute'))))
        solo = int(bool(row.get('solo')))
        guid = '{' + str(uuid4()).upper() + '}'
        lines.extend([
            f'  <TRACK {guid}', f'    NAME {_quote(name)}',
            f'    VOLPAN {10 ** (gain / 20):.15g} {pan} -1 -1 1', f'    MUTESOLO {mute} {solo} 0',
            '    <ITEM', f'      POSITION {position}', f'      LENGTH {length}', f'      SOFFS {slip}',
            f'      <SOURCE {source_type}', f'        FILE {_quote(filename)}', '      >', '    >', '  >',
        ])
        count += 1
    if not count:
        raise ValueError('No audio tracks to export')
    if copies:
        directory.parent.mkdir(parents=True, exist_ok=True)
        if directory.exists() and not overwrite:
            raise FileExistsError(directory)
        with tempfile.TemporaryDirectory(dir=directory.parent, ignore_cleanup_errors=True) as staging:
            stems = Path(staging) / 'stems'
            stems.mkdir()
            for source, destination in copies:
                shutil.copyfile(source, stems / destination.name)
            if directory.exists():
                backup = directory.with_name(f'.{directory.name}.{uuid4().hex[:8]}.old')
                directory.rename(backup)
                try:
                    stems.rename(directory)
                except OSError:
                    try:
                        backup.rename(directory)
                    except OSError:
                        pass
                    raise
                shutil.rmtree(backup, ignore_errors=True)
            else:
                stems.rename(directory)
    atomic_write_bytes(target, ('\n'.join([*lines, '>', ''])).encode('utf-8'))
    return {'path': str(target), 'track_count': count, 'relative_paths': relative == count,
            'relative_count': relative, 'stem_mode': stem_mode}
