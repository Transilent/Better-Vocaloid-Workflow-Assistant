"""OpenUtau note bends and independent part automation."""
from collections.abc import Mapping

from .curve_codec import BoundCurveCodec, Boundary, number, receipt, sparse_patch
from .ustx_adapter import CHANNELS, REFERENCE_CURVES, CURVE_NEUTRALS, editable_curve

LOCAL = ("note.pitch.data", "note.pitch", "note_pitch")
LANES = {k: v for k, v in (CHANNELS | REFERENCE_CURVES).items() if k in ("dyn", "pitd", "tenc", "brec", "voic")}


class UstxCurveCodec(BoundCurveCodec):
    host = "ustx"

    def patch_note(self, note, op, p):
        lane = note.setdefault("pitch", {})
        old = lane.get("data", [])
        if len(old) > 16384:
            raise Boundary("RESOURCE_LIMIT")
        rows = {r["x"]: r for r in old}
        patch = {}
        for point in p.get("anchors", p.get("samples", p.get("points", ()))):
            if isinstance(point, Mapping):
                x, y = point.get("x", point.get("time")), point.get("y", point.get("value"))
                shape = point.get("shape")
            else:
                x, y = point[:2]
                shape = point[2] if len(point) == 3 else None
            row = rows.get(number(x), {})
            shape = shape or row.get("shape", "io")
            if shape not in ("io", "i", "o", "l") or x in patch:
                raise Boundary("INVALID_GEOMETRY")
            patch[x] = dict(row, x=x, y=number(y), shape=shape)
        a = number(p.get("start", min(patch or rows, default=0)))
        b = number(p.get("end", max(patch or rows, default=0) + 1))
        if b <= a or any(not a <= x < b for x in patch) or len(rows) != len(old):
            raise Boundary("INVALID_GEOMETRY")
        if op == "clear_region":
            patch = {}
            if p.get("clear_mode", "reveal_underlay") != "reveal_underlay":
                patch[a] = dict(x=a, y=number(p.get("value", 0)), shape="l")
        elif not patch and op in ("nudge_region", "shape_phrase", "refit_sparse"):
            patch = {x: dict(r, y=r["y"] * number(p.get("scale", 1)) + number(p.get("delta", 0)))
                     for x, r in rows.items() if a <= x < b}
        elif not patch:
            raise Boundary("INVALID_GEOMETRY")
        result = {x: r for x, r in rows.items() if not a <= x < b}
        result.update(patch)
        lane["data"] = [result[x] for x in sorted(result)]
        return receipt("note.pitch.data", "note", len(old), len(result), time_unit="ms", value_unit="0.1 semitone")

    def patch(self, group, channel, op, p, samples, a, b, **context):
        key = next((k for k, v in LANES.items() if channel in (k, v[0])), None)
        if not key:
            raise Boundary("UNREPRESENTABLE_CURVE")
        work = context["work"]
        index, row = editable_curve(work.root, group, key)
        pairs = list(zip(row["xs"], row["ys"], strict=True))
        _, _, low, high = LANES[key]
        result, errors = sparse_patch(op, p, samples, a, b, pairs, "linear", CURVE_NEUTRALS.get(key, 0),
                                      (low, high), integer=True, guards=True)
        row.update(xs=[x for x, _ in result], ys=[y for _, y in result])
        if index is None and result:
            group.setdefault("curves", []).append(row)
        if result and key in REFERENCE_CURVES:
            work.declarations.add(key)
        return receipt(key, "linear", len(pairs), len(result), errors)
