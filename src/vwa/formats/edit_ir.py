"""Read-only musical coordinates and native payload handles."""

from __future__ import annotations
from array import array
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import json
from types import MappingProxyType
from typing import Any, Literal
import xml.etree.ElementTree as ET

QUARTER = 705_600_000
Interpolation = Literal["linear", "cosine", "cubic", "pchip", "step"]
CurveBasis = Literal["absolute_pitch", "relative_pitch", "physical", "normalized", "native"]
CurveOwner = Literal["note", "syllable", "phrase", "placement", "track", "absolute"]
PitchSegmentKind = Literal["point", "curve", "deviation", "note_pitch", "sampled", "controller"]
OwnershipOrigin = Literal["explicit", "native", "inferred"]


def _scale(value, numerator, denominator):
    if min(numerator, denominator) <= 0:
        raise ValueError("Expected a positive time resolution")
    if numerator == denominator:
        return round(value)
    if isinstance(value, int) and numerator % denominator == 0:
        return value * (numerator // denominator)
    return round(Fraction(value) * numerator / denominator)


def ticks_to_music_time(tick, ppq):
    return _scale(tick, QUARTER, ppq)


def music_time_to_ticks(music_time, ppq):
    return _scale(music_time, ppq, QUARTER)


def semitones_to_cents(value):
    return value * 100


def cents_to_semitones(value):
    return value / 100


def _freeze(value):
    if isinstance(value, Mapping):
        return freeze_mapping(value)
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    return value


def freeze_mapping(value):
    return MappingProxyType({k: _freeze(v) for k, v in value.items()})


def bytes_sha256(data):
    return hashlib.sha256(data).hexdigest()


def _encode(value):
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, ET.Element):
        return ET.tostring(value, encoding="unicode")
    if isinstance(value, bytes):
        return {"$bytes": value.hex()}
    raise TypeError(type(value).__name__)


def canonical_sha256(value):
    return bytes_sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_encode).encode()
    )


@dataclass(frozen=True, slots=True)
class NativeCoordinate:
    music_time: int
    native_tick: int | float | None = None
    ppq: int | None = None
    raw_value: int | float | None = None


@dataclass(frozen=True, slots=True)
class NativeBinding:
    host: str
    source_sha256: str
    track_id: str
    placement_id: str
    group_id: str | None
    reference_id: str | None
    native_id: str | None
    native_path: tuple[str | int, ...]
    native_kind: str
    fingerprint: str


@dataclass(frozen=True, slots=True)
class SplineAnchor:
    anchor_id: str
    time: int
    value: float
    interpolation: Interpolation | None = None
    tangent_in: float | None = None
    tangent_out: float | None = None
    pinned: bool = False
    role: str = "normal"
    native_coord: NativeCoordinate | None = None


class _Snapshot:
    __slots__ = ()

    def __post_init__(self):
        object.__setattr__(self, "metadata", freeze_mapping(self.metadata))


@dataclass(frozen=True, slots=True)
class _IndexedSegment(_Snapshot):
    # Compact, read-only buffers let NumPy reduce dense lanes without a
    # Python loop over every point on every zoom or scroll.
    _buffers: tuple[bytes, bytes] | None = field(init=False, repr=False, compare=False, default=None)

    def __post_init__(self):
        _Snapshot.__post_init__(self)
        if len(self.anchors) >= 4096:
            x = array("q", (a.time for a in self.anchors))
            y = array("d", (a.value for a in self.anchors))
            object.__setattr__(self, "_buffers", (x.tobytes(), y.tobytes()))


@dataclass(frozen=True, slots=True)
class CurveSegment(_IndexedSegment):
    segment_id: str
    start: int
    end: int
    mode: Interpolation
    anchors: tuple[SplineAnchor, ...]
    binding: NativeBinding | None = None
    discontinuity_before: bool = False
    discontinuity_after: bool = False
    native_payload_ref: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EditableCurve(_Snapshot):
    curve_id: str
    placement_id: str
    parameter: str
    unit: str
    basis: CurveBasis
    default: float
    owner: CurveOwner
    owner_ids: tuple[str, ...]
    segments: tuple[CurveSegment, ...]
    source_layer: str
    ownership_origin: OwnershipOrigin = "inferred"
    locked: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)
    _ends: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self):
        _Snapshot.__post_init__(self)
        segments = tuple(sorted(self.segments, key=lambda s: s.start))
        object.__setattr__(self, "segments", segments)
        ends = []
        for s in segments:
            ends.append(max(ends[-1], s.end) if ends else s.end)
        object.__setattr__(self, "_ends", tuple(ends))


@dataclass(frozen=True, slots=True)
class PitchSegment(_IndexedSegment):
    segment_id: str
    kind: PitchSegmentKind
    basis: CurveBasis
    origin_time: int
    origin_pitch_cents: float
    anchors: tuple[SplineAnchor, ...]
    interpolation: Interpolation
    binding: NativeBinding | None
    owner_ids: tuple[str, ...]
    native_payload_ref: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EditableNote(_Snapshot):
    note_id: str
    placement_id: str
    start: int
    end: int
    pitch_cents: float
    lyric: str
    binding: NativeBinding
    native_payload_ref: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EditablePlacement(_Snapshot):
    placement_id: str
    track_id: str
    group_id: str | None
    reference_id: str | None
    time_offset: int
    pitch_offset: float
    shared_reference_count: int
    visible_start: int
    visible_end: int | None
    notes: tuple[EditableNote, ...]
    curves: tuple[EditableCurve, ...]
    pitch_segments: tuple[PitchSegment, ...]
    binding: NativeBinding
    native_payload_ref: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EditableTrack(_Snapshot):
    track_id: str
    name: str
    placements: tuple[EditablePlacement, ...]
    binding: NativeBinding
    native_payload_ref: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


class PayloadStore(dict):
    """Borrow native objects. Callers must treat their contents as read-only."""

    def add(self, value):
        ref = f"payload:{id(value)}"
        self[ref] = value
        return ref

    def resolve(self, ref):
        return self[ref]


@dataclass(frozen=True, slots=True)
class EditableScore(_Snapshot):
    host: str
    host_variant: str
    source_sha256: str
    tracks: tuple[EditableTrack, ...]
    payloads: PayloadStore
    metadata: Mapping[str, Any] = field(default_factory=dict)
    notes: Mapping[str, EditableNote] = field(init=False, repr=False)
    placements: Mapping[str, EditablePlacement] = field(init=False, repr=False)
    curves: Mapping[str, EditableCurve] = field(init=False, repr=False)
    pitch_segments: Mapping[str, PitchSegment] = field(init=False, repr=False)
    bindings: Mapping[str, NativeBinding] = field(init=False, repr=False)

    def __post_init__(self):
        _Snapshot.__post_init__(self)
        bindings = {t.track_id: t.binding for t in self.tracks}
        placements = {p.placement_id: p for t in self.tracks for p in t.placements}
        notes = {n.note_id: n for p in placements.values() for n in p.notes}
        curves = {c.curve_id: c for p in placements.values() for c in p.curves}
        pitch_segments = {s.segment_id: s for p in placements.values() for s in p.pitch_segments}
        for group in (placements, notes, pitch_segments):
            bindings.update((k, v.binding) for k, v in group.items() if v.binding)
        for c in curves.values():
            for s in c.segments:
                if s.binding:
                    bindings[c.curve_id] = bindings[s.segment_id] = s.binding
        for name, index in (
            ("placements", placements),
            ("notes", notes),
            ("curves", curves),
            ("pitch_segments", pitch_segments),
            ("bindings", bindings),
        ):
            object.__setattr__(self, name, MappingProxyType(index))
