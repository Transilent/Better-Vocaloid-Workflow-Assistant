"""Keep the optional LibreSVIP converter and its settings in a child process."""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

from vwa.formats.lyrics_io import Cue, TimedWord, is_display_lyric, score_cues, validate

_TICK_FACTOR = 1470000


def extract_extended_score_cues_isolated(path: Path, format_id: str) -> list[Cue]:
    from vwa.app.vwa_io import resilient_tempdir
    from vwa.app.vwa_paths import ROOT
    from vwa.app.worker_runner import run_worker_process
    from vwa.formats.conversion_registry import export_runtime

    runtime = export_runtime(ROOT)
    if not runtime:
        raise FileNotFoundError('LibreSVIP export runtime unavailable')
    src = Path(__file__).resolve().parents[2]
    module = 'vwa.delivery.choreography_worker'
    command = [sys.executable, '-B', '-m', module]
    # Windows embedded Python with python312._pth ignores PYTHONPATH.
    if sys.flags.isolated or sys.flags.ignore_environment:
        command = [sys.executable, '-B', '-c',
                   'import runpy,sys;sys.path.insert(0,sys.argv.pop(1));'
                   'runpy.run_module(sys.argv.pop(1),run_name="__main__")', str(src), module]
    with resilient_tempdir(prefix='vwa-score-cues-') as tmp:
        response = tmp / 'cues.json'
        result = run_worker_process(
            [*command, str(Path(path).resolve()), format_id, str(response)], cwd=src,
            extra_env={'PYTHONPATH': os.pathsep.join((str(src), str(runtime))),
                       'VWA_EXPORT_RUNTIME': str(runtime), 'APPDATA': str(tmp), 'LOCALAPPDATA': str(tmp)},
            timeout=90)
        if result.returncode or not response.is_file():
            raise ValueError('Score conversion failed: ' + result.stderr.strip()[-500:])
        rows = json.loads(response.read_bytes())
        return validate([Cue(row['start'], row['end'], row['text'],
                             tuple(TimedWord(**word) for word in row['words'])) for row in rows])


def _cues_from_libresvip(path: Path, format_id: str) -> list[Cue]:
    """Fallback timed lyric extractor for all extended LibreSVIP formats (.ust/.svip/.svip3/.ccs/.ds/.dspx/.musicxml/.mxl)."""
    from vwa.app.vwa_io import resilient_tempdir
    from vwa.formats.project_convert_worker import (
        _build_input_options,
        _get_converter,
        _load_ccs,
        _load_svip3,
        _load_with_converter,
    )
    from vwa.formats.project_io import library
    from vwa.tuning.tuning_clock import TempoMap

    library()
    if format_id == 'svip3':
        project = _load_svip3(path)[0]
    elif format_id == 'ccs':
        project = _load_ccs(path, _build_input_options('ccs', path))[0]
    elif format_id == 'musicxml' and path.suffix.lower() == '.mxl':
        from vwa.formats.musicxml_io import read_score_document

        doc = read_score_document(path)
        with resilient_tempdir(prefix='vwa-pv-mxl-') as tmp:
            xml_path = tmp / f'{path.stem}.musicxml'
            xml_path.write_bytes(doc.score)
            project = _load_with_converter(_get_converter('musicxml')(), xml_path, 'musicxml')
    else:
        project = _load_with_converter(_get_converter(format_id)(), path, format_id)
    tempos = [
        {'position': int(round(t.position * _TICK_FACTOR)), 'bpm': float(t.bpm)}
        for t in (getattr(project, 'song_tempo_list', None) or ())
        if float(getattr(t, 'bpm', 0) or 0) > 0
    ]
    if not tempos or min(t['position'] for t in tempos) > 0:
        tempos.insert(0, {'position': 0, 'bpm': 120.0})
    clock = TempoMap(tempos)
    best_notes = []
    for track in getattr(project, 'track_list', None) or ():
        note_list = getattr(track, 'note_list', None) or ()
        singing = [n for n in note_list if is_display_lyric(str(getattr(n, 'lyric', '') or ''))]
        if len(singing) > len(best_notes):
            best_notes = list(note_list)
    if not best_notes:
        raise ValueError('工程音轨中没有可显示的歌词音符。')
    return score_cues(
        ((int(round(n.start_pos * _TICK_FACTOR)), int(round((n.start_pos + n.length) * _TICK_FACTOR)),
          str(getattr(n, 'lyric', '') or '')) for n in best_notes),
        clock.to_seconds,
    )


if __name__ == '__main__':
    source, fmt, target = sys.argv[1:]
    cues = _cues_from_libresvip(Path(source), fmt)
    Path(target).write_text(json.dumps([asdict(cue) for cue in cues], allow_nan=False), encoding='utf-8')
