"""Atomically evaluate note and curve operations on a private score snapshot."""

from dataclasses import asdict
from collections.abc import Mapping
from vwa.formats.edit_ir import canonical_sha256, SplineAnchor
from vwa.formats.host_capabilities import inspect_project_capabilities
from vwa.formats.svp_curve_codec import evaluate_anchors
from .curve_edit_engine import CurveEditEngine
from .edit_plan import EditPreview, EditReceipt, number
from .edit_policy import HardBoundaryError as Boundary
from .note_edit_engine import NoteEditEngine

CURVES = {"set_anchors", "draw_gesture", "nudge_region", "shape_phrase", "clear_region", "refit_sparse"}


def _curve(work, op, p):
    if work.fmt != "svp":
        raise Boundary("UNREPRESENTABLE_CURVE")
    binding = work.score.curves.get(p.get("curve_id"))
    pid = p.get("placement_id", binding.placement_id if binding else None)
    note_id = work.created.get(p.get("note_id"), p.get("note_id"))
    if note_id:
        pid = work.notes[note_id][0]
    group = work.placement(pid)
    channel = p.get("channel", binding.parameter if binding else "pitchDelta")
    if "curve_id" in p and (not binding or binding.placement_id != pid or binding.parameter != channel):
        raise Boundary("AMBIGUOUS_TARGET")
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
    points = p.get("anchors", p.get("samples", p.get("points", ())))
    samples = [
        (work.tick(x), number(y)) for x, y in ((v["time"], v["value"]) if isinstance(v, Mapping) else v for v in points)
    ]
    if len(samples) > 16384:
        raise Boundary("RESOURCE_LIMIT")
    if note_id:
        note = work.notes[note_id][1]
        work.check(pid, note, ["pitch" if channel == "pitchDelta" else channel])
        a, b = work.span(note)
        work.changed.add(note_id)
    elif samples:
        a, b = min(x for x, y in samples), max(x for x, y in samples) + 1
    else:
        a = b = 0
    if "start" in p:
        a = work.tick(p["start"])
    if "end" in p:
        b = work.tick(p["end"])
    work.bounds(pid, a, b)
    for n in group.get("notes", ()):
        left, right = work.span(n)
        if a < right and b > left:
            work.check(pid, n, ["pitch" if channel == "pitchDelta" else channel])
    if op == "clear_region":
        samples = [(x, lane.get("default", 0)) for x in (a, b - 1)]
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
        sha = canonical_sha256(data)
        fmt = fmt.lower().lstrip(".")
        work = output = digest = None
        receipts = []
        conflicts = ()
        try:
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
            xml = fmt == "vsqx" and "xml" in data
            if xml:
                from vwa.formats.vsqx_adapter import Layout, merge_sequence, verify_sequence

                from vwa.formats.edit_bindings import extract_editable_score
                from vwa.formats.edit_ir import QUARTER

                layout = Layout(data)
                original = dict(layout.sequence, resolution=QUARTER // layout.step)
                score = extract_editable_score(data, fmt)
                persisted = {
                    binding.native_path[1:]: key
                    for key, binding in score.bindings.items()
                    if binding.native_kind in ("note", "placement", "track")
                }
            work = NoteEditEngine(original if xml else data, fmt, plan, caps or actual, persisted_ids=persisted)
            for operation in plan.operations:
                if operation.op in CURVES:
                    receipts.append(_curve(work, operation.op, operation.payload))
                else:
                    work.run(operation.op, operation.payload)
            work.verify()
            result = work.materialize() if xml or publish or work.inserted else None
            if xml:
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
                result = merge_sequence(data, original, edited, note_origins=origins)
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
