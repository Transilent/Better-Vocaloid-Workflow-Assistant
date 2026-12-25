"""ACE Studio JSON v9. Absolute pitch anchors and relative samples never share a lane."""
import numpy as np

from .acep_adapter import PITCH_CHANNEL, MAX_EDIT_SEMITONES
from .curve_codec import BoundCurveCodec, Boundary, SplineAnchor, evaluate_anchors, receipt, sparse_patch, targets
from .edit_bindings import _pairs


class AcepCurveCodec(BoundCurveCodec):
    host = "acep"

    def patch(self, group, channel, op, p, samples, a, b, *, binding=None, **context):
        if channel in ("pointsVUV", "brLen") or not channel:
            raise Boundary("UNREPRESENTABLE_CURVE")
        rows = group.setdefault("parameters", {}).setdefault(channel, [])
        pitch = channel == PITCH_CHANNEL
        basis = p.get("value_basis", binding.basis if binding else None)
        if binding and basis != binding.basis:
            raise Boundary("UNREPRESENTABLE_CURVE")
        if pitch and basis not in ("absolute_pitch", "relative_pitch", None):
            raise Boundary("UNREPRESENTABLE_CURVE")
        kind = {"absolute_pitch": "anchor", "relative_pitch": "data"}.get(basis, p.get("native_type"))
        candidates = [(i, r) for i, r in enumerate(rows)
                      if r.get("type") in ("anchor", "data") and (kind is None or r["type"] == kind)]
        if binding:
            index = binding.segments[0].binding.native_path[-1]
            candidates = [(i, r) for i, r in candidates if i == index]
            if not candidates:
                raise Boundary("UNREPRESENTABLE_CURVE")
        if len(candidates) > 1:
            overlapping = []
            for i, candidate in candidates:
                if candidate["type"] == "data":
                    first = candidate.get("offset", 0)
                    last = first + len(candidate.get("values", [])) - 1
                else:
                    ticks = [x for x, _ in _pairs(candidate.get("points")) if x is not None]
                    if not ticks:
                        continue
                    first, last = min(ticks), max(ticks)
                if first < b and last >= a:
                    overlapping.append((i, candidate))
            if len(overlapping) != 1:
                raise Boundary("AMBIGUOUS_TARGET")
            candidates = overlapping
        row = candidates[0][1] if candidates else dict(type=kind or "anchor")
        if p.get("native_type", row["type"]) != row["type"]:
            raise Boundary("UNREPRESENTABLE_CURVE")
        if row["type"] not in ("data", "anchor") or (pitch and not candidates and not basis and not kind):
            raise Boundary("UNREPRESENTABLE_CURVE", "Choose absolute_pitch or relative_pitch.")
        if row["type"] == "data":
            if op == "decimate_curve":
                raise Boundary("UNREPRESENTABLE_CURVE", "Sampled data has no editable anchors.")
            result = self.patch_data(row, channel, op, p, samples, a, b)
        else:
            raw = row.get("points") or []
            if raw and not isinstance(raw[0], (dict, list)) and len(raw) % 2:
                raise Boundary("UNREPRESENTABLE_CURVE")
            pairs = list(_pairs(raw))
            # Sentinel pairs separate voiced runs. Patch only one run and retain every separator.
            cuts = [i for i, (x, y) in enumerate(pairs) if x is None or y is None or pitch and y <= 0]
            left, right = 0, len(pairs)
            if cuts:
                runs = [(i + 1, j) for i, j in zip([-1, *cuts], [*cuts, len(pairs)])
                        if i + 1 < j and pairs[i + 1][0] < b and pairs[j - 1][0] >= a]
                if len(runs) != 1 or row.get("values"):
                    raise Boundary("UNREPRESENTABLE_CURVE")
                left, right = runs[0]
            limits = (0.000001, 127) if pitch else (-1e6, 1e6)
            points, errors = sparse_patch(op, p, samples, a, b, pairs[left:right], "pchip", 0, limits)
            points = pairs[:left] + points + pairs[right:]
            if raw and isinstance(raw[0], list):
                extras = {r[0]: r[2:] for r in raw}
                row["points"] = [[x, y, *extras.get(x, ())] for x, y in points]
            elif raw and isinstance(raw[0], dict):
                original = {x: r for (x, _), r in zip(pairs, raw)}
                k, v = ("x", "y") if "x" in raw[0] else ("pos", "value")
                row["points"] = [{**original.get(x, {}), k: x, v: y} for x, y in points]
            else:
                row["points"] = [v for pair in points for v in pair]
            if row.get("values"):
                anchors = [SplineAnchor(str(i), x, y) for i, (x, y) in enumerate(points)]
                xs = np.arange(len(row["values"])) + row.get("offset", 0)
                mask = (xs >= a) & (xs < b)
                cached = iter(evaluate_anchors(anchors, xs[mask], mode="pchip").tolist())
                row["values"] = [next(cached) if changed else old for changed, old in zip(mask, row["values"])] if anchors else []
            result = receipt(channel, "pchip", len(pairs), len(points), errors)
        if not candidates and result["points_after"]:
            rows.append(row)
        result["value_basis"] = ("absolute_pitch" if row["type"] == "anchor" else "relative_pitch") if pitch else "native"
        return result

    @staticmethod
    def patch_data(row, channel, op, p, samples, a, b):
        old = row.get("values", [])
        start = row.get("offset", a)
        lo, hi = min(a, start), max(b, start + len(old))
        if hi - lo > 1000000:
            raise Boundary("RESOURCE_LIMIT")
        values = [None] * (hi - lo)
        values[start-lo:start-lo+len(old)] = old
        wanted = targets(op, p, samples, a, b, range(a, b), lambda grid: [values[x-lo] or 0 for x in grid], 0)
        if channel == PITCH_CHANNEL and any(abs(y) > MAX_EDIT_SEMITONES for _, y in wanted):
            raise Boundary("UNREPRESENTABLE_CURVE")
        if op in ("refit_sparse", "shape_phrase", "nudge_region") and not samples:
            wanted = [(x, y) for x, y in wanted if values[x-lo] is not None]
            for x, y in wanted:
                values[x-lo] = y
            row.update(offset=lo, values=values)
            return receipt(channel, "sampled", len(old), len(values))
        values[a-lo:b-lo] = [None] * (b-a)
        if wanted:
            x, y = zip(*wanted)
            values[x[0]-lo:x[-1]-lo+1] = np.interp(np.arange(x[0], x[-1]+1), x, y).tolist()
        row.update(offset=lo, values=values)
        return receipt(channel, "sampled", len(old), sum(y is not None for y in values))
