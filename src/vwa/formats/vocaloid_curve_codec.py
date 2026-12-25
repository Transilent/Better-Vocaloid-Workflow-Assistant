"""Part-local VOCALOID controller splices with held exit guards."""
import math
import numpy as np

from .curve_codec import BoundCurveCodec, Boundary, receipt, targets
from .vocaloid_pitch import step_values
from .vpr_adapter import PIT, PBS, DYN, CONTROLLERS, CONTROLLER_NAMES
from . import vprx_adapter


def _stream(group, name):
    matches = [row for row in (group.get("controllers") or ()) if row.get("name", row.get("id")) in CONTROLLER_NAMES[name]]
    if len(matches) > 1:
        raise Boundary("AMBIGUOUS_TARGET")
    row = matches[0] if matches else None
    events = row["events"] if row else []
    default, lo, hi = CONTROLLERS[name]
    if not isinstance(events, list) or len(events) > 250000:
        raise Boundary("UNREPRESENTABLE_CURVE")
    if any(type(e["value"]) is not int or not lo <= e["value"] <= hi for e in events) or any(
            x["pos"] >= y["pos"] for x, y in zip(events, events[1:])):
        raise Boundary("UNREPRESENTABLE_CURVE")

    def held(grid):
        return step_values(grid, events, default)

    def install(a, b, points):
        if not points and not any(a <= e["pos"] < b for e in events):
            return
        existing = {e["pos"]: e for e in events}
        out = {x: e for x, e in existing.items() if not a <= x < b}
        previous = None
        for x, y in points:
            if not lo <= y <= hi:
                raise Boundary("UNREPRESENTABLE_CURVE")
            if y != previous:
                out[x] = dict(existing.get(x, {}), pos=x, value=y)
                previous = y
        out.setdefault(b, dict(pos=b, value=int(held([b])[0])))
        if row is None:
            if group.get("controllers") is None:
                group["controllers"] = []
            controls = group["controllers"]
            column = next((v.index(c.get("name", c.get("id"))) for c in controls
                           for v in CONTROLLER_NAMES.values() if c.get("name", c.get("id")) in v), 0)
            controls.append(dict(name=CONTROLLER_NAMES[name][column], events=[out[x] for x in sorted(out)]))
        else:
            row["events"] = [out[x] for x in sorted(out)]

    return [e["pos"] for e in events], held, install


class VocaloidCurveCodec(BoundCurveCodec):
    verification_level = "exact"

    def __init__(self, host="vpr"):
        self.host = host
        self.names = vprx_adapter.CONTROLLER_NAMES if host == "vprx" else CONTROLLER_NAMES

    def patch(self, group, channel, op, p, samples, a, b, **context):
        cents = channel in ("pitchDelta", "pitch") or p.get("unit") == "cents"
        name = next((k for k, names in self.names.items() if channel in names), None)
        if name is None:
            name = {"pitchDelta": PIT, "pitch": PIT, "loudness": DYN}.get(channel)
        if not name or cents and name != PIT:
            raise Boundary("UNREPRESENTABLE_CURVE")
        xs, held, install = _stream(group, name)
        if op == "decimate_curve":
            selected = [x for x in xs if a <= x < b]
            if len(selected) < 3:
                return receipt(channel, "step", len(xs), len(xs))
            a, b = selected[0], selected[-1] + 1
        default = CONTROLLERS[name][0]
        if cents:
            times, sensitivity, set_pbs = _stream(group, PBS)

            def pitch(grid):
                return [100 * int(s) * int(v) / (8192 if v < 0 else 8191)
                        for v, s in zip(held(grid), sensitivity(grid))]

            wanted = targets(op, p, samples, a, b, xs + times, pitch, 0)
        else:
            wanted = targets(op, p, samples, a, b, xs, held, default)
        if not cents and any(not CONTROLLERS[name][1] <= y <= CONTROLLERS[name][2] for _, y in wanted):
            raise Boundary("UNREPRESENTABLE_CURVE")
        before = len(xs)
        expanded = False
        if cents and wanted:
            if wanted[0][0] > a:
                wanted = [(a, pitch([a])[0]), *wanted]
            need = math.ceil(max(abs(y) for _, y in wanted) / 100)
            grid = sorted({a, *(x for x in times if a < x < b)})
            old = sensitivity(grid)
            expanded = need > min(old)
            if expanded:
                set_pbs(a, b, [(x, max(need, int(y))) for x, y in zip(grid, old)])
            _, current, _ = _stream(group, PBS)
            # A PBS change inside a held cents gesture needs its own PIT event.
            ticks, offsets = zip(*wanted)
            grid = sorted({*(x for x, _ in wanted), *(x for x in grid if x >= wanted[0][0])})
            values = np.asarray(offsets)[np.searchsorted(ticks, grid, "right") - 1]
            wanted = list(zip(grid, values))
            encoded = [(x, round(float(y) * (8192 if y < 0 else 8191) / (100 * int(s))))
                       for (x, y), s in zip(wanted, current(grid))]
        else:
            encoded = [(x, round(y)) for x, y in wanted]
        install(a, b, encoded)
        after, read, _ = _stream(group, name)
        # From b onward both streams must have the original held value and all later events.
        if read([b])[0] != held([b])[0] or cents and _stream(group, PBS)[1]([b])[0] != sensitivity([b])[0]:
            raise Boundary("UNREPRESENTABLE_CURVE")
        grid = [x for x, _ in wanted]
        actual = read(grid)
        if cents:
            actual = [100 * int(s) * int(v) / (8192 if v < 0 else 8191)
                      for v, s in zip(actual, _stream(group, PBS)[1](grid))]
        return receipt(channel, "step", before, len(after), [v - y for v, (_, y) in zip(actual, wanted)],
                       pbs_expanded=bool(expanded), exit_tick=b, untouched_max_drift=0)
