"""Native codec contracts and consistency checks for borrowed documents."""

from dataclasses import dataclass
import math
from typing import Any, Literal, Mapping, Protocol, Sequence

import numpy as np
from vwa.tuning.curve_evaluator import evaluate_anchors, evaluate_pitch_segment
from vwa.tuning.curve_fit import decimate_pairs, fit_editable_curve
from vwa.tuning.edit_plan import number
from vwa.tuning.edit_policy import HardBoundaryError as Boundary

from .edit_bindings import extract_editable_score
from .edit_ir import EditableScore, EditableCurve, PitchSegment, SplineAnchor, canonical_sha256, freeze_mapping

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


class BoundCurveCodec:
    verification_level = "estimated"
    validate_round_trip = staticmethod(validate_noop_roundtrip)

    def score(self, source):
        return source if isinstance(source, EditableScore) else extract_editable_score(source, self.host)

    def decode_curves(self, source):
        return tuple(self.score(source).curves.values())

    def decode_pitch_segments(self, source):
        return tuple(self.score(source).pitch_segments.values())

    def evaluate_native(self, segment, times):
        return evaluate_pitch_segment(segment, times)


def receipt(channel, mode, before, after, errors=(), **extra):
    residual = np.asarray(errors, float)
    return dict(status="applied", channel=channel, mode_before=mode, mode_after=mode,
                points_before=before, points_after=after,
                max_error=float(np.max(abs(residual))) if residual.size else 0.,
                rms_error=float(np.sqrt(np.mean(residual**2))) if residual.size else 0., **extra)


def targets(op, payload, samples, a, b, xs, evaluate, default):
    if op == "decimate_curve":
        grid = sorted({x for x in xs if a <= x < b})
        return decimate_pairs(list(zip(grid, evaluate(grid))), a, b, "step", payload["fit_options"])[0]
    if op == "clear_region":
        if payload.get("clear_mode", "reveal_underlay") == "reveal_underlay":
            return []
        return [(x, number(payload.get("value", default))) for x in sorted({a, b - 1})]
    if samples:
        return samples
    if op not in ("nudge_region", "shape_phrase", "refit_sparse"):
        raise Boundary("INVALID_GEOMETRY")
    grid = sorted({a, b - 1, *(x for x in xs if a <= x < b)})
    scale, delta = number(payload.get("scale", 1)), number(payload.get("delta", 0))
    return [(x, number(float(y) * scale + delta)) for x, y in zip(grid, evaluate(grid))]


def sparse_patch(op, payload, samples, a, b, pairs, mode, default, limits, *, integer=False, guards=False):
    if len(pairs) > 1000000:
        raise Boundary("RESOURCE_LIMIT")
    if any(x >= u for (x, _), (u, _) in zip(pairs, pairs[1:])):
        raise Boundary("UNREPRESENTABLE_CURVE")
    if op == "decimate_curve":
        result, _ = decimate_pairs(pairs, a, b, mode, payload["fit_options"])
        anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(result)]
        errors = evaluate_anchors(anchors, [x for x, _ in pairs], mode=mode) - [y for _, y in pairs]
        return result, errors
    anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(pairs)]

    def evaluate(grid):
        values = evaluate_anchors(anchors, grid, mode=mode, default=default,
                                  discontinuity_before=guards, discontinuity_after=guards)
        return np.rint(values) if integer else values

    wanted = targets(op, payload, samples, a, b, dict(pairs), evaluate, default)
    patch = [(x, round(y) if integer else y) for x, y in wanted if limits[0] <= y <= limits[1]]
    if len(patch) != len(wanted):
        raise Boundary("UNREPRESENTABLE_CURVE")
    if len(patch) > 2 and op != "set_anchors":
        fit = fit_editable_curve(*zip(*patch), mode=mode, tolerance=(0.49, 0.2) if integer else (.008, .003))
        patch = [(int(k.time), float(k.value) if not integer else int(k.value)) for k in fit.anchors]
    out = {x: y for x, y in pairs if not a <= x < b}
    if guards and patch:
        for x, y in zip((a - 1, b), evaluate([a - 1, b])):
            if pairs and pairs[0][0] <= x <= pairs[-1][0]:
                out.setdefault(x, int(y))
        if pairs and a > pairs[-1][0] + 1:
            out[pairs[-1][0] + 1] = out[a - 1] = default
        if pairs and b < pairs[0][0]:
            out[b] = out[pairs[0][0] - 1] = default
    out.update(patch)
    result = sorted(out.items())
    anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(result)]
    errors = evaluate([x for x, _ in wanted]) - [y for _, y in wanted]
    if len(patch) < len(wanted) and np.any(np.abs(errors) > (0.5 if integer else .008)):
        # Joining a sparse run to old Hermite neighbours can alter endpoint slopes.
        out.update((x, round(y) if integer else y) for x, y in wanted)
        return sorted(out.items()), [out[x] - y for x, y in wanted]
    return result, errors
