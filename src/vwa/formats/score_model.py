"""Unified Pydantic v2 writable ScoreProject IR & FormatSpec catalog facade.

Pure, zero-upward-dependency intermediate representation shared by Preparation,
Tuning, and Format Conversion workflows, backed by the single ``FORMAT_SPECS`` catalog
from ``vwa.formats.conversion_registry``.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from vwa.app.runtime_deps import import_pydantic
from vwa.formats.conversion_registry import (
    EXTENSION_TO_FORMAT,
    FORMAT_SPECS,
    FormatSpec,
    SPECS_BY_ID,
)

DEFAULT_PPQ = 480


@lru_cache(maxsize=1)
def _build_score_models():
    pyd = import_pydantic()
    BaseModel = pyd.BaseModel
    ConfigDict = pyd.ConfigDict
    Field = pyd.Field

    class TempoEvent(BaseModel):
        model_config = ConfigDict(extra="allow")
        tick: int = Field(default=0, ge=0)
        bpm: float = Field(default=120.0, gt=0.0, le=999.0)

    class TimeSignatureEvent(BaseModel):
        model_config = ConfigDict(extra="allow")
        bar_index: int = Field(default=0, ge=0)
        numerator: int = Field(default=4, ge=1, le=64)
        denominator: int = Field(default=4, ge=1, le=64)

    class PitchPoint(BaseModel):
        model_config = ConfigDict(extra="allow")
        tick: int = Field(ge=0)
        value: float

    class ScoreNote(BaseModel):
        model_config = ConfigDict(extra="allow")
        start_tick: int = Field(ge=0)
        duration_tick: int = Field(gt=0)
        pitch: int = Field(ge=0, le=127)
        lyric: str = ""
        pronunciation: str = ""

        @property
        def end_tick(self) -> int:
            return self.start_tick + self.duration_tick

    class ScoreTrack(BaseModel):
        model_config = ConfigDict(extra="allow")
        id: str = "track-1"
        name: str = ""
        kind: str = "singing"  # 'singing' | 'instrumental'
        notes: list[ScoreNote] = Field(default_factory=list)
        pitch_curve: list[PitchPoint] = Field(default_factory=list)
        audio_path: str = ""
        offset_ticks: int = 0
        muted: bool = False
        solo: bool = False

    class ScoreProject(BaseModel):
        model_config = ConfigDict(extra="allow")
        schema_version: int = 1
        title: str = ""
        source_format: str = ""
        ppq: int = Field(default=DEFAULT_PPQ, gt=0)
        tempos: list[TempoEvent] = Field(default_factory=lambda: [TempoEvent(tick=0, bpm=120.0)])
        time_signatures: list[TimeSignatureEvent] = Field(
            default_factory=lambda: [TimeSignatureEvent(bar_index=0, numerator=4, denominator=4)]
        )
        tracks: list[ScoreTrack] = Field(default_factory=list)
        metadata: dict[str, Any] = Field(default_factory=dict)

        def total_notes(self) -> int:
            return sum(len(track.notes) for track in self.tracks)

    return {
        "TempoEvent": TempoEvent,
        "TimeSignatureEvent": TimeSignatureEvent,
        "PitchPoint": PitchPoint,
        "ScoreNote": ScoreNote,
        "ScoreTrack": ScoreTrack,
        "ScoreProject": ScoreProject,
    }


def score_project_from_dict(data: Mapping[str, Any]) -> Any:
    """Validate a raw mapping into a Pydantic v2 ``ScoreProject`` instance."""
    return _build_score_models()["ScoreProject"].model_validate(dict(data))


def score_project_from_json(text: str) -> Any:
    """Parse and validate a JSON string into a Pydantic v2 ``ScoreProject`` instance."""
    return _build_score_models()["ScoreProject"].model_validate_json(text)


def score_project_from_notes(
    notes: Sequence[Mapping[str, Any]],
    *,
    title: str = "",
    tempos: Sequence[Mapping[str, Any]] | None = None,
    track_name: str = "Vocal",
    source_format: str = "",
    ppq: int = DEFAULT_PPQ,
) -> Any:
    """Build a validated ``ScoreProject`` from flat note dicts (start/duration/pitch/lyric)."""
    normalized_notes = []
    for row in notes:
        start = int(row.get("start_tick", row.get("start", 0)))
        dur = int(row.get("duration_tick", row.get("duration", row.get("length", 1))))
        pitch = int(row.get("pitch", row.get("key", row.get("key_number", 60))))
        normalized_notes.append({
            "start_tick": max(0, start),
            "duration_tick": max(1, dur),
            "pitch": max(0, min(127, pitch)),
            "lyric": str(row.get("lyric", "")),
            "pronunciation": str(row.get("pronunciation", "")),
        })
    tempo_rows = [
        {"tick": max(0, int(t.get("tick", t.get("position", 0)))), "bpm": float(t.get("bpm", 120.0))}
        for t in (tempos or ({"tick": 0, "bpm": 120.0},))
    ]
    return score_project_from_dict({
        "title": title,
        "source_format": source_format,
        "ppq": ppq,
        "tempos": tempo_rows,
        "tracks": [{
            "id": "vocal-1",
            "name": track_name,
            "kind": "singing",
            "notes": normalized_notes,
        }],
    })


def score_project_from_ir(ir_project: Any) -> Any:
    """Convert a read-only ``score_ir.ScoreProject`` into a writable Pydantic v2 ``ScoreProject``."""
    tempos = [
        {"tick": max(0, int(pos)), "bpm": float(bpm)}
        for pos, bpm in (getattr(ir_project, "tempo_map", ()) or ())
    ] or [{"tick": 0, "bpm": 120.0}]
    tracks = []
    for trk in getattr(ir_project, "tracks", ()) or ():
        notes = []
        for n in getattr(trk, "notes", ()) or ():
            if n.pitch is None:
                continue
            start = max(0, int(n.start_tick))
            dur = max(1, int(n.end_tick) - start)
            notes.append({
                "start_tick": start,
                "duration_tick": dur,
                "pitch": max(0, min(127, int(round(float(n.pitch))))),
                "lyric": str(n.lyric or ""),
                "pronunciation": " ".join(str(p) for p in (n.phonemes or ())),
            })
        pitch_curve = [
            {"tick": max(0, int(t)), "value": float(v)}
            for t, v in (getattr(trk, "pitch_points", ()) or ())
        ]
        tracks.append({
            "id": str(getattr(trk, "id", "track-1")),
            "name": str(getattr(trk, "name", "") or ""),
            "kind": "instrumental" if getattr(trk, "role", "") == "instrumental" else "singing",
            "notes": notes,
            "pitch_curve": pitch_curve,
        })
    source_path = getattr(ir_project, "source_path", None)
    return score_project_from_dict({
        "title": source_path.stem if source_path is not None else "",
        "source_format": str(getattr(ir_project, "format_id", "") or ""),
        "tempos": tempos,
        "tracks": tracks,
    })


def score_project_schema() -> dict[str, Any]:
    """Export JSON Schema for ``ScoreProject`` from Pydantic v2."""
    return _build_score_models()["ScoreProject"].model_json_schema()


def spec_for_format_id(fmt_id: str) -> FormatSpec | None:
    return SPECS_BY_ID.get(str(fmt_id or "").strip().lower())


def spec_for_path(path: str | Path) -> FormatSpec | None:
    fmt_id = EXTENSION_TO_FORMAT.get(Path(path).suffix.casefold())
    return SPECS_BY_ID.get(fmt_id) if fmt_id else None


__all__ = [
    "DEFAULT_PPQ",
    "FORMAT_SPECS",
    "FormatSpec",
    "score_project_from_dict",
    "score_project_from_ir",
    "score_project_from_json",
    "score_project_from_notes",
    "score_project_schema",
    "spec_for_format_id",
    "spec_for_path",
]
