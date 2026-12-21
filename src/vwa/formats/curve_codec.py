"""Read-only codec contracts and consistency checks for borrowed documents."""

from dataclasses import dataclass
import math
from typing import Any, Literal, Mapping, Protocol, Sequence

from .edit_ir import EditableScore, EditableCurve, PitchSegment, canonical_sha256, freeze_mapping

CodecVerificationLevel = Literal["exact", "estimated", "host_verified"]


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    severity: Literal["error", "warning"]
    message: str
    target_id: str | None = None


@dataclass(frozen=True, slots=True)
class RoundTripReport:
    ok: bool
    host: str
    host_variant: str
    source_sha256: str
    note_count: int
    curve_count: int
    pitch_segment_count: int
    preserved_payload_count: int
    issues: tuple[ValidationIssue, ...]
    metrics: Mapping[str, Any]


class NativeCurveCodec(Protocol):
    host: str
    verification_level: CodecVerificationLevel

    def decode_curves(self, source: Any) -> tuple[EditableCurve, ...]: ...
    def decode_pitch_segments(self, source: Any) -> tuple[PitchSegment, ...]: ...
    def evaluate_native(self, segment: PitchSegment, times: Sequence[int]) -> Sequence[float]: ...
    def validate_round_trip(self, score: EditableScore) -> RoundTripReport: ...


class CurveCodecRegistry:
    def __init__(self):
        self._codecs = {}

    def register(self, codec: NativeCurveCodec):
        self._codecs[codec.host] = codec

    def get(self, host: str) -> NativeCurveCodec:
        return self._codecs[host]

    def list(self) -> tuple[str, ...]:
        return tuple(sorted(self._codecs))


def validate_noop_roundtrip(score: EditableScore, *, original_data: Any = None) -> RoundTripReport:
    issues = []
    seen = set()
    anchors = {}
    vuv = set()
    expected = set()

    def error(code, key):
        issues.append(ValidationIssue(code, "error", code.replace("_", " "), key))

    def ref(key, handle):
        if handle not in score.payloads:
            error("unresolved_payload", key)
        return score.payloads.get(handle)

    def check(key, obj, *values):
        if key in seen:
            error("duplicate_id", key)
        seen.add(key)
        if any(not math.isfinite(v) for v in values if v is not None):
            error("non_finite", key)
        for k, v in obj.metadata.items():
            if k.endswith("_payload_ref"):
                ref(key, v)
        if hasattr(obj, "native_payload_ref"):
            return ref(key, obj.native_payload_ref)

    def segment(s, basis, *values):
        key = s.segment_id
        raw = check(key, s, *values)
        local_ids = set()
        for a in s.anchors:
            if a.anchor_id in local_ids:
                error("duplicate_id", a.anchor_id)
            local_ids.add(a.anchor_id)
            # Curve and pitch projections may share the very same anchor.
            if anchors.get(a.anchor_id) is a:
                continue
            if a.anchor_id in seen:
                error("duplicate_id", a.anchor_id)
            anchors[a.anchor_id] = a
            seen.add(a.anchor_id)
            if any(
                not math.isfinite(v) for v in (a.time, a.value, a.tangent_in, a.tangent_out) if v is not None
            ):
                error("non_finite", a.anchor_id)
        if score.host == "svp" and s.binding and s.binding.native_kind == "curve":
            if (
                not isinstance(raw, dict)
                or raw.get("type") != "curve"
                or getattr(s, "kind", None) != "curve"
                or s.origin_time != raw.get("pos", 0)
                or s.origin_pitch_cents != raw.get("pitch", 0) * 100
                or (raw.get("id") is not None and str(raw["id"]) != s.binding.native_id)
                or canonical_sha256(("curve", raw)) != s.binding.fingerprint
            ):
                error("sv2_curve_changed", key)
        if score.host.startswith("acep"):
            if s.metadata.get("parameter") == "pointsVUV":
                vuv.add(id(raw))
            if isinstance(raw, dict) and s.metadata.get("parameter") == "pitchDelta":
                required = {"anchor": "absolute_pitch", "data": "relative_pitch"}.get(raw.get("type"))
                if required and required != basis:
                    error("acep_pitch_basis", key)
                if "pointsVUV" in raw:
                    expected.add(id(raw["pointsVUV"]))

    source = ref(None, score.metadata.get("source_payload_ref"))
    digest = score.metadata.get("canonical_sha256", score.source_sha256)
    if canonical_sha256(source) != digest or (
        original_data is not None
        and original_data is not source
        and canonical_sha256(original_data) != digest
    ):
        error("source_changed", None)
    for t in score.tracks:
        check(t.track_id, t)
        for p in t.placements:
            check(p.placement_id, p, p.time_offset, p.pitch_offset, p.visible_start, p.visible_end)
            group = score.payloads.get(p.metadata.get("group_payload_ref"))
            if score.host == "svp" and isinstance(group, dict):
                originals = [
                    row
                    for row in group.get("pitchControls") or ()
                    if isinstance(row, dict) and row.get("type") == "curve"
                ]
                projected = [
                    score.payloads.get(s.native_payload_ref) for s in p.pitch_segments if s.kind == "curve"
                ]
                if list(map(id, originals)) != list(map(id, projected)):
                    error("sv2_curve_missing", p.placement_id)
            if score.host.startswith("acep") and isinstance(group, dict):
                params = group.get("parameters") or {}
                if "pointsVUV" in params:
                    expected.add(id(params["pointsVUV"]))
            for n in p.notes:
                check(n.note_id, n, n.start, n.end, n.pitch_cents)
            for c in p.curves:
                check(c.curve_id, c, c.default)
                for s in c.segments:
                    segment(s, c.basis, s.start, s.end)
            for s in p.pitch_segments:
                segment(s, s.basis, s.origin_time, s.origin_pitch_cents)
    if expected - vuv:
        error("missing_pointsVUV", None)
    return RoundTripReport(
        not issues,
        score.host,
        score.host_variant,
        score.source_sha256,
        len(score.notes),
        len(score.curves),
        len(score.pitch_segments),
        len(score.payloads),
        tuple(issues),
        freeze_mapping({"anchor_count": len(anchors)}),
    )
