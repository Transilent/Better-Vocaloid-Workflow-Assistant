"""Atomically evaluate note and curve operations on a private score snapshot."""
from __future__ import annotations

from dataclasses import asdict
from collections.abc import Mapping
from typing import Any
from vwa.formats.edit_ir import canonical_sha256, SplineAnchor
from vwa.formats.host_capabilities import inspect_project_capabilities
from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY, evaluate_anchors
from vwa.formats.acep_adapter import require_safe_container
from vwa.formats.ustx_curve_codec import LOCAL
from .curve_edit_engine import CurveEditEngine
from .curve_fit import decimate_pairs, editable_tolerance
from .edit_plan import EditPreview, EditReceipt, number
from .edit_policy import HardBoundaryError as Boundary
from .note_edit_engine import NoteEditEngine

CURVES = {"set_anchors", "draw_gesture", "nudge_region", "shape_phrase", "clear_region", "refit_sparse", "decimate_curve"}


def _curve(work: Any, op: str, p: Mapping[str, Any]) -> dict[str, Any]:
    if work.fmt not in DEFAULT_REGISTRY.list():
        raise Boundary("UNREPRESENTABLE_CURVE")
    binding = work.score.curves.get(p.get("curve_id"))
    pid = p.get("placement_id", binding.placement_id if binding else None)
    note_id = work.created.get(p.get("note_id"), p.get("note_id"))
    if note_id:
        if pid is not None and pid != work.notes[note_id][0]:
            raise Boundary("AMBIGUOUS_TARGET")
        pid = work.notes[note_id][0]
    channel = p.get("channel", binding.parameter if binding else "pitchDelta")
    curve_field = "pitch" if channel in ("pitchDelta", "pitd", "PIT", "P", "pitchBend") else channel
    group = work.placement(pid, fields=[curve_field])
    if binding and p.get("value_basis", binding.basis) != binding.basis:
        raise Boundary("UNREPRESENTABLE_CURVE")
    if "curve_id" in p and (not binding or binding.placement_id != pid or binding.parameter != channel):
        raise Boundary("AMBIGUOUS_TARGET")
    codec: Any = DEFAULT_REGISTRY.get(work.fmt)
    if op == "clear_region" and p.get("clear_mode", "reveal_underlay") not in (
        "reveal_underlay", "value", "explicit_value", "set_value", "zero", "reset"
    ):
        raise Boundary("INVALID_GEOMETRY")
    if work.fmt == "ustx" and (channel in LOCAL or p.get("layer") == "note"):
        if op == "decimate_curve":
            raise Boundary("UNREPRESENTABLE_CURVE")
        if not note_id or channel not in (*LOCAL, "pitchDelta", "pitd"):
            raise Boundary("AMBIGUOUS_TARGET")
        note = work.notes[note_id][1]
        work.check(pid, note, ["pitch"])
        work.changed.add(note_id)
        return codec.patch_note(note, op, p)
    points = p.get("anchors", p.get("samples", p.get("points", ())))
    samples = [
        (work.tick(x), number(y)) for x, y in ((v["time"], v["value"]) if isinstance(v, Mapping) else v for v in points)
    ]
    if len(samples) > 16384:
        raise Boundary("RESOURCE_LIMIT")
    if note_id:
        note = work.notes[note_id][1]
        work.check(pid, note, ["pitch" if channel in ("pitchDelta", "pitd", "PIT", "P", "pitchBend") else channel])
        a, b = work.span(note)
        work.changed.add(note_id)
    elif op == "decimate_curve":
        a, b = work.visible_bounds(pid)
    elif samples:
        a, b = min(x for x, y in samples), max(x for x, y in samples) + 1
    else:
        a = b = 0
    if "start" in p:
        a = work.tick(p["start"])
    if "end" in p:
        b = work.tick(p["end"])
    work.bounds(pid, a, b)
    spans = []
    for n in group.get("notes", ()):
        left, right = work.span(n)
        if a < right and b > left:
            spans.append((left, right))
            work.check(pid, n, ["pitch" if channel in ("pitchDelta", "pitd", "PIT", "P", "pitchBend") else channel])
    if any(not a <= x < b for x, _ in samples) or any(x >= y for (x, _), (y, _) in zip(samples, samples[1:])):
        raise Boundary("INVALID_GEOMETRY")
    if op == "decimate_curve":
        if samples or channel == "systemPitchDelta":
            raise Boundary("UNREPRESENTABLE_CURVE")
        tolerance = number(p.get("tolerance", editable_tolerance(channel, work.fmt)), 0)
        limit = p.get("max_points_per_note")
        if limit is not None and (type(limit) is not int or limit < 2):
            raise Boundary("INVALID_GEOMETRY")
        p = {**p, "fit_options": dict(channel=channel, tolerance=tolerance, note_spans=spans,
                                      max_points_per_note=limit, enforce_budget="tolerance" not in p or limit is not None)}
    if codec.host != "svp":
        return codec.patch(group, channel, op, p, samples, a, b, binding=binding, work=work)
    lane = group.setdefault("parameters", {}).setdefault(channel, dict(mode=p.get("mode", "linear"), points=[]))
    raw = lane["points"]
    if lane.get("locked") and work.policy.respect_explicit_locks:
        raise Boundary("EXPLICIT_LOCK")
    if len(raw) > 2000000:
        raise Boundary("RESOURCE_LIMIT")
    if len(raw) % 2 or any(number(a) >= number(b) for a, b in zip(raw[::2], raw[2::2])):
        raise Boundary("UNREPRESENTABLE_CURVE")
    for value in raw:
        number(value)
    if op == "decimate_curve":
        pairs = list(zip(raw[::2], raw[1::2]))
        kept, metrics = decimate_pairs(pairs, a, b, lane.get("mode", "linear"), p["fit_options"])
        lane["points"] = [v for pair in kept for v in pair]
        return dict(metrics, status="applied", channel=channel, points_before=len(pairs), points_after=len(kept))
    if op == "clear_region" and p.get("clear_mode", "reveal_underlay") == "reveal_underlay":
        kept = [(x, y) for x, y in zip(raw[::2], raw[1::2]) if not a <= x < b]
        lane["points"] = [v for pair in kept for v in pair]
        return dict(status="applied", channel=channel, points_before=len(raw)//2, points_after=len(kept))
    if op == "clear_region":
        samples = [(x, number(p.get("value", lane.get("default", 0)))) for x in sorted({a, b - 1})]
    if op in ("refit_sparse", "nudge_region", "shape_phrase") and not samples:
        anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(zip(raw[::2], raw[1::2]))]
        xs = sorted({a, b - 1, *[x for x in raw[::2] if a <= x < b]})
        values = evaluate_anchors(anchors, xs, mode=lane.get("mode", "linear"), default=lane.get("default", 0))
        samples = [(x, float(y) * number(p.get("scale", 1)) + number(p.get("delta", 0))) for x, y in zip(xs, values)]
    if op == "set_anchors" and p.get("splice") is True and channel == "pitchDelta":
        return CurveEditEngine.splice(lane, a, b, samples)
    if not samples or any(not a <= x < b for x, y in samples):
        raise Boundary("INVALID_GEOMETRY")
    receipt = CurveEditEngine.patch_region(
        lane, a, b, channel=channel, samples=samples, anchors=samples if op == "set_anchors" else (), pinned=True
    )
    if receipt.status != "applied":
        raise Boundary("UNREPRESENTABLE_CURVE", receipt.reason)
    return asdict(receipt)


def _budget(value):
    if isinstance(value, Mapping):
        return sum(_budget(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return sum(_budget(v) for v in value)
    if isinstance(value, float):
        number(value)
    return len(value) if isinstance(value, str) else 1


class ScoreEditEngine:
    @classmethod
    def validate(cls, data, fmt, plan, *, capabilities=None):
        return cls.preview(data, fmt, plan, capabilities=capabilities)

    @classmethod
    def preview(cls, data, fmt, plan, *, capabilities=None):
        return cls._execute(data, fmt, plan, capabilities, False).preview

    @classmethod
    def apply(cls, data, fmt, plan, *, capabilities=None):
        return cls._execute(data, fmt, plan, capabilities, not plan.dry_run)

    @staticmethod
    def _execute(data, fmt, plan, caps, publish):
        sha = ""
        fmt = fmt.lower().lstrip(".")
        work = output = digest = None
        receipts = []
        conflicts = ()
        try:
            if fmt in ("acep", "acep2"):
                require_safe_container(data, fmt)
            sha = canonical_sha256(data)
            if plan.expected_source_sha256 is not None and plan.expected_source_sha256 != sha:
                raise Boundary("STALE_REVISION")
            if len(plan.operations) > 4096 or sum(_budget(o.payload) for o in plan.operations) > 640 * 1024:
                raise Boundary("RESOURCE_LIMIT")
            if (
                plan.timebase not in ("music", "native_ticks", "seconds")
                or plan.ppq is not None
                and (type(plan.ppq) is not int or plan.ppq <= 0)
            ):
                raise Boundary("INVALID_GEOMETRY")
            actual = inspect_project_capabilities(data, fmt)
            if actual.writable_container is False or caps and caps.writable_container is False:
                raise Boundary("UNSAFE_CONTAINER_WRITE")
            persisted = None
            original: dict[str, Any] = {}
            xml_curves: Mapping[str, Any] = {}
            xml = fmt == "vsqx" and "xml" in data
            if xml:
                from vwa.formats.vsqx_adapter import Layout, merge_sequence, verify_sequence

                from vwa.formats.edit_bindings import extract_editable_score
                from vwa.formats.edit_ir import QUARTER

                layout = Layout(data)
                original = {**layout.sequence, "resolution": QUARTER // layout.step}
                score = extract_editable_score(data, fmt)
                xml_curves = score.curves
                persisted = {
                    binding.native_path[1:]: key
                    for key, binding in score.bindings.items()
                    if binding.native_kind in ("note", "placement", "track")
                }
            work = NoteEditEngine(original if xml else data, fmt, plan, caps or actual, persisted_ids=persisted)
            for operation in plan.operations:
                if operation.op in CURVES:
                    payload = operation.payload
                    if xml and "curve_id" in payload:
                        curve = xml_curves[payload["curve_id"]]
                        if payload.get("placement_id", curve.placement_id) != curve.placement_id:
                            raise Boundary("AMBIGUOUS_TARGET")
                        payload = dict(payload, placement_id=curve.placement_id, channel=curve.parameter)
                        del payload["curve_id"]
                    row = _curve(work, operation.op, payload)
                    capability = dict(key=row["channel"], status=row["status"])
                    work.rows.append(capability)
                    receipts.append(dict({"max_error": 0., "rms_error": 0., **row},
                                         op=operation.op, capability_rows=[capability]))
                else:
                    work.run(operation.op, operation.payload)
            work.verify()
            result: Any = work.materialize() if xml or publish or work.inserted else None
            if xml and result is not None:
                origins = {
                    (i, j): [
                        work.origins.get(id(n)) for n in work.copies[id(original["tracks"][i]["parts"][j])]["notes"]
                    ]
                    for i, t in enumerate(result["tracks"])
                    for j, part in enumerate(t["parts"])
                    if id(original["tracks"][i]["parts"][j]) in work.copies
                }
                edited = result
                edited.pop("resolution")
                original.pop("resolution")
                result = merge_sequence(data, original, edited, remove_missing_controls=True, note_origins=origins)
                verify_sequence(result, edited)
            if work.inserted:
                work.resolve_created(result)
            if canonical_sha256(data) != sha:
                raise Boundary("SOURCE_CHANGED")
            if publish:
                digest, output = canonical_sha256(result), result
        except Boundary as exc:
            conflicts = (exc.conflict,)
        except (KeyError, TypeError, ValueError, IndexError, ArithmeticError, AttributeError) as exc:
            conflicts = (
                Boundary(
                    "AMBIGUOUS_TARGET" if isinstance(exc, KeyError) else "UNKNOWN_NATIVE_CONFLICT", str(exc)
                ).conflict,
            )
        preview = EditPreview(
            not conflicts,
            sha,
            tuple(sorted(work.changed)) if work else (),
            work.created if work else {},
            tuple(sorted(work.touched)) if work else (),
            work.impacts if work else {},
            tuple(work.rows) if work else (),
            conflicts,
            tuple(work.warnings) if work else (),
            dict(operations=len(plan.operations), curves=len(receipts)),
        )
        return EditReceipt(preview.ok, preview, output, digest, tuple(receipts) if preview.ok else ())
