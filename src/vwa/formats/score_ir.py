"""Canonical timing and track view over an untouched native score document."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
import math
from pathlib import Path
from typing import Any

from vwa.tuning.tuning_clock import ProjectClock
from vwa.tuning.tuning_native import NativeProject


@dataclass(frozen=True)
class ScoreNote:
    id: str
    start_tick: int
    end_tick: int
    start_sec: float
    end_sec: float
    pitch: int | float | None
    lyric: str | None
    phonemes: tuple[str, ...]
    flags: frozenset[str]


Curve = tuple[tuple[int, int | float], ...]


@dataclass(frozen=True)
class ScoreTrack:
    id: str
    name: str | None
    role: str
    notes: tuple[ScoreNote, ...]
    pitch_points: Curve = ()
    dynamics_points: Curve = ()
    tension_points: Curve = ()
    breathiness_points: Curve = ()
    metadata: dict[str, Any] = field(default_factory=dict)


def score_note(track, placement, note, clock):
    raw = note.data
    lyric = raw.get('source_lyric', raw.get('lyrics'))
    phonemes = raw.get('phonemes', raw.get('phonetic', ()))
    if isinstance(phonemes, str):
        phonemes = phonemes.split()
    if not isinstance(phonemes, (list, tuple)):
        phonemes = ()
    start, end = clock.to_seconds(note.start), clock.to_seconds(note.end)
    flags = set()
    if protection := getattr(placement, 'protection', None):
        flags.update(('read_only', protection[0]))
    if note_prot := getattr(placement, 'note_protections', {}).get(note.index):
        flags.update(('read_only', note_prot[0]))
    if track.issues:
        flags.add('read_only')
    return ScoreNote(
        f'{track.index}:{placement.key}:{note.index}', note.start, note.end, start, end,
        note.pitch, lyric if isinstance(lyric, str) else None,
        tuple(item for item in phonemes if isinstance(item, str)), frozenset(flags),
    )


@dataclass(frozen=True)
class ScoreProject:
    """Common score coordinates. Writes still target structured native fields."""
    source_path: Path | None
    format_id: str
    _score: dict = field(repr=False)
    _layout: Any = field(repr=False)
    _adapter: Any = field(repr=False)

    @classmethod
    def from_native(cls, data, format_id, adapter, *, source_path=None):
        layout = adapter.Layout(data)
        score = getattr(layout, 'score', data)
        layout.clock = ProjectClock(
            score['time'], step=getattr(layout, 'step', 1),
            native_origin=getattr(layout, 'native_origin', 0),
            measure_prefix=getattr(layout, 'measure_prefix', 0),
        )
        layout.native = NativeProject(data, format_id, layout)
        return cls(Path(source_path) if source_path is not None else None, format_id, score, layout, adapter)

    def to_editable_score(self, *, source_bytes=None, persisted_ids=None):
        from vwa.formats.edit_bindings import extract_editable_score
        return extract_editable_score(self._layout.native.source, self.format_id,
                                      source_bytes=source_bytes, persisted_ids=persisted_ids,
                                      sv2_native=getattr(self._layout, 'sv2', None))

    @property
    def geometry(self):
        return self._score, self._layout

    @property
    def tempo_map(self):
        clock = self._layout.clock
        return tuple(zip(clock.positions, clock.bpms))

    @property
    def time_signatures(self):
        return self._layout.clock.meters

    @cached_property
    def tracks(self):
        native = self._layout.native
        build_curves = getattr(self._adapter, 'curve_points', None)
        tracks = []
        for track, metadata in zip(self._layout.tracks, self._score['tracks']):
            metadata = metadata if isinstance(metadata, dict) else {}
            notes = []
            curves = {}
            for part in track.placements:
                for note in part.notes:
                    item = score_note(track, part, note, self._layout.clock)
                    if math.isfinite(item.start_sec) and math.isfinite(item.end_sec) and item.start_sec < item.end_sec:
                        notes.append(item)
                if build_curves:
                    for name, points in build_curves(native.source, native.parts[track.index, part.key]).items():
                        curves.setdefault(name, []).extend(points)
            role = ('instrumental' if track.instrumental is True
                    else 'vocal' if track.instrumental is False else 'unknown')
            tracks.append(ScoreTrack(
                str(track.index), metadata.get('name'), role, tuple(notes),
                tuple(curves.get('pitchDelta', ())), tuple(curves.get('loudness', ())),
                tuple(curves.get('tension', ())), tuple(curves.get('breathiness', ())),
                {'index': track.index, 'issues': dict(track.issues), 'writable': track.writable},
            ))
        return tuple(tracks)

    def to_pydantic_model(self):
        """Project this read-only score IR into a writable Pydantic v2 ScoreProject."""
        from vwa.formats.score_model import score_project_from_ir

        return score_project_from_ir(self)
