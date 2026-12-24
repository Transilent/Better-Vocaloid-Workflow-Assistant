"""Lossless projection of loaded documents. Musical positions are project-relative
except for SV pitch controls and USTX note pitch, which retain local offsets.
"""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
import xml.etree.ElementTree as ET

from .edit_ir import (
    QUARTER,
    CurveSegment,
    EditableCurve,
    EditableNote,
    EditablePlacement,
    EditableScore,
    EditableTrack,
    NativeBinding,
    NativeCoordinate,
    PayloadStore,
    PitchSegment,
    SplineAnchor,
    bytes_sha256,
    canonical_sha256,
    ticks_to_music_time,
)
from .vocaloid_pitch import pre_measure_ticks


def _id(row):
    if isinstance(row, dict):
        for k in ("uuid", "id"):
            if row.get(k) not in (None, ""):
                return str(row[k])
    return None


def stable_fingerprint(kind, payload):
    if kind == "note" and isinstance(payload, dict):
        payload = {k: v for k, v in payload.items() if k not in ("pitch", "tone", "number", "key")}
    return canonical_sha256((kind, payload))


class IdentityRegistry:
    def __init__(self, persisted_ids=None):
        self.persisted = persisted_ids or {}
        self.reserved = set(self.persisted.values())
        self.used = set()

    def resolve(self, kind, payload, path, fingerprint=None, scope=""):
        native = _id(payload)
        fp = fingerprint or (stable_fingerprint(kind, payload) if self.persisted else None)
        mapped = next(
            (
                self.persisted[k]
                for k in ((path, fp), fp, path, "/".join(map(str, path)))
                if k in self.persisted
            ),
            None,
        )
        base = (
            f"{scope}/{kind}:{native}" if native else mapped or f"{scope}/{kind}:{'/'.join(map(str, path))}"
        )
        key = base
        i = 1
        while key in self.used or (not native and not mapped and key in self.reserved):
            i += 1
            key = f"{base}#{i}"
        self.used.add(key)
        return key


@dataclass(frozen=True)
class RebindResult:
    status: str
    binding: NativeBinding | None = None


def rebind_binding(old_binding, candidates):
    old = old_binding
    matches = [
        b
        for b in candidates
        if b.host == old.host
        and b.native_kind == old.native_kind
        and (b.native_id == old.native_id if old.native_id else b.fingerprint == old.fingerprint)
    ]
    if len(matches) > 1:
        matches = [b for b in matches if b.placement_id == old.placement_id] or matches
    if len(matches) != 1:
        return RebindResult("ambiguous" if matches else "missing")
    b = matches[0]
    return RebindResult("matched" if b.native_path == old.native_path else "moved", b)


def ace_container(data, fmt):
    project = data.get("project", data)
    if fmt == "acep2" or data.get("container") in ("acep2", "acep2_cbor", "cbor"):
        return "acep2_cbor", False
    ver = project.get("version")
    return f"acep_v{ver}", (
        type(ver) is int
        and ver == 9
        and type(project.get("versionRevision", 0)) is int
        and project.get("versionRevision", 0) == 0
        and data.get("container", "acep-plain") in ("acep-json", "acep-plain")
    )


def _xml(raw):
    root = raw if isinstance(raw, ET.Element) else ET.fromstring(raw)

    def tag(e):
        return e.tag.split("}")[-1]

    def get(e, *names, default=0):
        return next((c.text for c in e if tag(c) in names), default)

    def pos(e):
        return int(get(e, "t", "posTick"))

    def dur(e):
        return int(get(e, "dur", "durTick"))

    master = next((c for c in root if tag(c) == "masterTrack"), ())
    ppq = int(get(master, "resolution", default=480))
    meters = [
        (int(get(c, "m", "posMes")), int(get(c, "nu", "nume")), int(get(c, "de", "denomi")))
        for c in master
        if tag(c) == "timeSig"
    ]
    origin = pre_measure_ticks(meters, ppq, int(get(master, "preMeasure")))
    tracks = []
    for track in root:
        if tag(track) != "vsTrack":
            continue
        parts = []
        tracks.append(dict(name=get(track, "name", "trackName", default=""), parts=parts, _xml=track))
        for part in track:
            if tag(part) not in ("vsPart", "musicalPart"):
                continue
            controls = defaultdict(list)
            notes = []
            singer_ticks = []
            has_sctrl = False
            for row in part:
                if tag(row) == "note":
                    phoneme_node = next((c for c in row if tag(c) in ("phnms", "p")), None)
                    lock = phoneme_node.get("lock", "") if phoneme_node is not None else ""
                    notes.append(
                        dict(
                            pos=pos(row),
                            duration=dur(row),
                            number=int(get(row, "noteNum", "n")),
                            lyric=get(row, "lyric", "y", default=""),
                            isProtected=lock not in ("", "0"),
                            _xml=row,
                        )
                    )
                elif tag(row) == "singer":
                    singer_ticks.append(pos(row))
                elif tag(row) == "sCtrl":
                    has_sctrl = True
                elif tag(row) in ("cc", "mCtrl"):
                    for field in row:
                        if tag(field) in ("v", "attr"):
                            controls[field.get("id")].append(
                                dict(pos=pos(row), value=int(field.text), _xml=row)
                            )
            singer_changes = bool(singer_ticks and sorted(singer_ticks) != [0])
            parts.append(
                dict(
                    pos=pos(part) - origin,
                    duration=dur(part),
                    notes=notes,
                    controllers=[dict(name=k, events=v) for k, v in controls.items()],
                    timingProtected=singer_changes or has_sctrl,
                    _xml=part,
                )
            )
    return dict(tracks=tracks, resolution=ppq, variant="vsqx" + tag(root)[-1])


def _pairs(points):
    if not points:
        return
    if isinstance(points[0], (tuple, list, dict)):
        for p in points:
            if isinstance(p, dict):
                yield p.get("x", p.get("pos")), p.get("y", p.get("value"))
            elif isinstance(p, (tuple, list)) and len(p) >= 2:
                yield p[0], p[1]
            else:
                yield None, None
    else:
        it = iter(points)
        yield from zip(it, it)


def _rows(items):
    return ((i, r) for i, r in enumerate(items or ()) if isinstance(r, dict))


def _num(v):
    return isinstance(v, (int, float)) and isfinite(v)


def _anchors(key, pairs, ppq, scale=1, offset=0):
    result = []
    for i, (x, y) in enumerate(pairs):
        if _num(x) and isinstance(y, (float, int)):
            t = offset + ticks_to_music_time(x, ppq)
            result.append(
                SplineAnchor(f"{key}@{i}", t, y * scale, native_coord=NativeCoordinate(t, x, ppq, y))
            )
    return tuple(sorted(result, key=lambda a: a.time))


def _ust_time(root, ppq):
    tempos = {0: root.get("bpm", 120)}
    tempos.update((t["position"], t["bpm"]) for _, t in _rows(root.get("tempos")))
    ticks = sorted(tempos)
    rates = [60000 / ppq / tempos[t] for t in ticks]
    ms = [0.0]
    for i, t in enumerate(ticks[1:]):
        ms.append(ms[-1] + (t - ticks[i]) * rates[i])

    def relative(start, x):
        i = max(0, bisect_right(ticks, start) - 1)
        at = ms[i] + (start - ticks[i]) * rates[i] + x
        j = max(0, bisect_right(ms, at) - 1)
        return ticks[j] - start + (at - ms[j]) / rates[j]

    return relative


class _Reader:
    def __init__(self, host, sha, ppq, persisted, root):
        self.host, self.sha, self.ppq = host, sha, ppq
        self.ids = IdentityRegistry(persisted)
        self.store = PayloadStore()
        if host == "ustx":
            self.relative = _ust_time(root, ppq)

    def time(self, x):
        return ticks_to_music_time(x, self.ppq)

    def bind(self, kind, row, path):
        return NativeBinding(
            self.host,
            self.sha,
            self.track,
            self.pid,
            self.group,
            self.ref,
            _id(row),
            path,
            kind,
            stable_fingerprint(kind, row),
        )

    def placement(self, group, path, ref, rpath, count):
        sv = self.host == "svp"
        self.pid = self.ids.resolve("placement", ref, rpath, scope=self.track)
        self.group = (_id(group) or ref.get("groupID") or "/".join(map(str, path))) if sv else None
        self.ref = (_id(ref) or self.pid) if sv else None
        start = ref.get("blickOffset", ref.get("timeOffset", ref.get("pos", ref.get("position", 0))))
        self.offset = self.time(start)
        transpose = ref.get("pitchOffset", 0)
        voice = ref.get("voice") or {}
        trim = ref.get("trim") if isinstance(ref.get("trim"), dict) else {}
        lower = ref.get("blickAbsoluteBegin", voice.get("blickAbsoluteBegin", trim.get("start", 0)))
        upper = ref.get("blickAbsoluteEnd", voice.get("blickAbsoluteEnd", trim.get("end", -1)))
        if not sv:
            lower = self.offset + self.time(group.get("clipPos", 0))
            length = group.get("clipDur", group.get("dur", group.get("duration", group.get("playTime"))))
            upper = lower + self.time(length) if length else -1
        self.end = upper if upper != -1 else None
        meta = {
            k: v
            for src in (group, ref)
            for k, v in src.items()
            if k in ("takes", "pitchTakes", "timbreTakes", "voice", "trim")
        }
        meta["group_payload_ref"] = self.store.add(group.get("_xml", group))
        self.curves = []
        self.pitch = []
        notes = []
        for i, n in _rows(group.get("notes")):
            np = path + ("notes", i)
            b = self.bind("note", n, np)
            nid = self.ids.resolve("note", n, np, b.fingerprint, self.pid)
            t = n.get("onset", n.get("pos", n.get("position", n.get("tickOn", 0))))
            dur = n.get("duration", n.get("dur", n.get("tickOff", t) - t))
            tone = n.get("tone", n.get("number", n.get("pitch", n.get("key", 0))))
            if not _num(tone):
                tone = 0
            info = {
                k: v
                for k, v in n.items()
                if k
                in ("brLen", "consonant", "consonants", "pronunciation", "phonemes", "pron", "consonantLen")
            }
            note = EditableNote(
                nid,
                self.pid,
                self.time(start + t),
                self.time(start + t + dur),
                (tone + transpose) * 100,
                n.get("lyric", n.get("lyrics", "")),
                b,
                self.store.add(n.get("_xml", n)),
                info,
            )
            notes.append(note)
            if self.host == "ustx" and n.get("pitch"):
                self.note_pitch(note, n["pitch"], np + ("pitch",), start + t)
            if n.get("directPitches"):
                self.lane(
                    "directPitches",
                    n["directPitches"],
                    np + ("directPitches",),
                    _pairs(n["directPitches"]),
                    "step",
                    "native",
                    "sampled",
                    offset=note.start,
                    owner=nid,
                )
        if sv:
            self.svp(group, path)
        elif self.host.startswith("acep"):
            self.ace(group, path)
        else:
            self.controllers(group, path)
        return EditablePlacement(
            self.pid,
            self.track,
            self.group,
            self.ref,
            self.offset,
            transpose,
            count,
            lower,
            self.end,
            tuple(notes),
            tuple(self.curves),
            tuple(self.pitch),
            self.bind("placement", ref, rpath),
            self.store.add(ref.get("_xml", ref)),
            meta,
        )

    def lane(
        self,
        name,
        row,
        path,
        pairs,
        mode,
        basis="native",
        kind=None,
        *,
        scale=1,
        default=0,
        offset=None,
        owner=None,
        meta=None,
    ):
        b = self.bind(name, row, path)
        key = self.ids.resolve(name, row, path, b.fingerprint, self.pid)
        anchors = _anchors(key, pairs, self.ppq, scale, self.offset if offset is None else offset)
        ref = self.store.add(row)
        ids = (owner or self.pid,)
        start = anchors[0].time if anchors else self.offset
        end = anchors[-1].time + 1 if anchors else start
        if mode == "step":
            end = self.end if self.end is not None else 2**63 - 1
        info = dict(meta or {}, parameter=name, default=default, end=end)
        seg = CurveSegment(key, start, end, mode, anchors, b, True, mode != "step", ref, info)
        self.curves.append(
            EditableCurve(
                key + "/curve",
                self.pid,
                name,
                "cents" if basis.endswith("_pitch") else "native",
                basis,
                default,
                "note" if owner else "track" if self.host == "ustx" else "placement",
                (self.track,) if self.host == "ustx" and not owner else ids,
                (seg,),
                "system" if name == "systemPitchDelta" else "native",
                "native",
                metadata=info,
            )
        )
        if kind:
            self.pitch.append(
                PitchSegment(key + "/pitch", kind, basis, 0, 0, anchors, mode, b, ids, ref, info)
            )

    def svp(self, group, path):
        params = group.get("parameters") or {}
        for name, row in params.items():
            self.automation(name, row, path + ("parameters", name))
        if "systemPitchDelta" in group:
            self.automation("systemPitchDelta", group["systemPitchDelta"], path + ("systemPitchDelta",))
        for i, row in _rows(group.get("pitchControls")):
            kind = row.get("type")
            if kind not in ("point", "curve"):
                continue
            p = path + ("pitchControls", i)
            key = self.ids.resolve(kind, row, p, scope=self.pid)
            anchors = _anchors(key, _pairs(row.get("points")), QUARTER, 100)
            self.pitch.append(
                PitchSegment(
                    key,
                    kind,
                    "absolute_pitch",
                    row.get("pos", 0),
                    100 * row.get("pitch", 0),
                    anchors,
                    "linear",
                    self.bind(kind, row, p),
                    (self.pid,),
                    self.store.add(row),
                )
            )

    def automation(self, name, row, path):
        param = row if isinstance(row, dict) else {"points": row}
        mode = param.get("mode", "linear")
        pitch = name in ("pitchDelta", "systemPitchDelta")
        self.lane(
            name,
            row,
            path,
            _pairs(param.get("points")),
            mode if mode in ("cosine", "linear", "cubic") else "linear",
            "relative_pitch" if pitch else "physical",
            "deviation" if pitch else None,
            default=float(name in ("voicing", "vibratoEnv")),
            meta={"native_mode": mode},
        )

    def ace(self, group, path):
        params = group.get("parameters") or {}
        for name, rows in params.items():
            p = path + ("parameters", name)
            if name == "pointsVUV":
                self.lane(name, rows, p, _pairs(rows), "step")
                continue
            if not isinstance(rows, list) or (rows and not isinstance(rows[0], dict)):
                rows = [rows]
                indexed = False
            else:
                indexed = True
            for i, raw in enumerate(rows):
                row = raw if isinstance(raw, dict) else {"points": raw}
                rp = p + (i,) if indexed else p
                typ = row.get(
                    "type", "anchor" if row.get("points") else "data" if "values" in row else "opaque"
                )
                pitch = name == "pitchDelta"
                absolute = pitch and typ in ("anchor", "curve", "sparse")
                basis = (
                    "absolute_pitch"
                    if absolute
                    else "relative_pitch"
                    if pitch and typ == "data"
                    else "native"
                )
                pairs = (
                    enumerate(row.get("values") or (), row.get("offset", 0))
                    if typ == "data"
                    else _pairs(row.get("points"))
                )
                runs = [[]]
                for x, y in pairs:
                    if not _num(x) or not isinstance(y, (float, int)) or (absolute and y <= 0):
                        if runs[-1]:
                            runs.append([])
                    else:
                        runs[-1].append((x, y))
                vuv = row.get("pointsVUV", params.get("pointsVUV"))
                if "pointsVUV" in row:
                    self.lane("pointsVUV", vuv, rp + ("pointsVUV",), _pairs(vuv), "step")
                for run in runs:
                    if run or len(runs) == 1:
                        self.lane(
                            name,
                            raw,
                            rp,
                            run,
                            "pchip" if absolute else "linear",
                            basis,
                            ("curve" if absolute else "sampled") if pitch else None,
                            scale=100 if absolute else 1,
                            meta=dict(
                                native_type=typ,
                                vuv=tuple(
                                    (self.offset + self.time(x), v)
                                    for x, v in _pairs(vuv)
                                    if _num(x) and _num(v)
                                ),
                            ),
                        )

    def note_pitch(self, note, row, path, start):
        key = note.note_id + "/pitch"
        pts = row.get("data") or []
        points = [
            (p["x"], p["y"], p.get("shape", "io"))
            if isinstance(p, dict)
            else (*p[:2], p[2] if len(p) > 2 else "io")
            for p in pts
        ]
        anchors = []
        for i, (x, y, shape) in enumerate(points):
            t = self.time(self.relative(start, x))
            anchors.append(
                SplineAnchor(
                    f"{key}@{i}",
                    t,
                    y * 10,
                    "linear" if shape == "l" else "cosine",
                    role=shape,
                    native_coord=NativeCoordinate(t, x, None, y),
                )
            )
        self.pitch.append(
            PitchSegment(
                key,
                "note_pitch",
                "absolute_pitch",
                note.start,
                note.pitch_cents,
                tuple(sorted(anchors, key=lambda a: a.time)),
                "cosine",
                self.bind("note_pitch", row, path),
                (note.note_id,),
                self.store.add(row),
                dict(snap_first=row.get("snap_first"), shapes=tuple(p[2] for p in points)),
            )
        )

    def controllers(self, group, path):
        for i, row in _rows(group.get("curves")):
            name = row.get("abbr", "")
            pitch = name == "pitd"
            self.lane(
                name,
                row,
                path + ("curves", i),
                zip(row.get("xs", ()), row.get("ys", ())),
                "linear",
                "relative_pitch" if pitch else "native",
                "deviation" if pitch else None,
            )
        for i, row in _rows(group.get("controllers")):
            name = row.get("name", row.get("id", ""))
            default = (
                2 if name in ("PBS", "S", "pitchBendSens") else 64 if name in ("DYN", "D", "dynamics") else 0
            )
            self.lane(
                name,
                row,
                path + ("controllers", i),
                _pairs(row.get("events")),
                "step",
                "native",
                "controller",
                default=default,
            )
        if group.get("directPitches"):
            raw = group["directPitches"]
            self.lane(
                "directPitches", raw, path + ("directPitches",), _pairs(raw), "step", "native", "sampled"
            )


def extract_editable_score(data, fmt, *, source_bytes=None, persisted_ids=None, sv2_native=None):
    host = fmt.lower().lstrip(".")
    sha = canonical_sha256(data)
    meta = {"canonical_sha256": sha}
    if source_bytes is not None:
        sha = bytes_sha256(source_bytes)
    root = data if isinstance(data, dict) else {}
    prefix = ()
    if host.startswith("vsqx") and ("xml" in root or not isinstance(data, dict)):
        root = _xml(root.get("xml", data))
        prefix = ("xml",)
    elif isinstance(root.get("project"), dict):
        root = root["project"]
        prefix = ("project",)
    variant = root.get("variant", host)
    if host.startswith("acep"):
        variant, writable = ace_container(data, host)
        meta.update(acep_container=variant, writable_container=writable)
    ppq = QUARTER if host == "svp" else root.get("resolution", root.get("ppq", 480))
    reader = _Reader(host, sha, ppq, persisted_ids, root)
    meta.update(ppq=ppq, source_payload_ref=reader.store.add(data))
    tracks = list(_rows(root.get("tracks")))
    library = {
        g.get("uuid", g.get("id")): (g, ("library", i)) for i, g in _rows(root.get("library")) if _id(g)
    }
    parts = defaultdict(list)
    if host == "svp":
        version = root.get("version", 0)
        variant = (
            "sv2" if sv2_native or (_num(version) and version >= 182) or "pitchControls" in root else "sv1"
        )
        for i, t in tracks:
            tp = ("tracks", i)
            main = t.get("mainRef") or {}
            if main.get("groupID") in library and not (t.get("mainGroup") or {}).get("notes"):
                parts[i].append((*library[main["groupID"]], main, tp + ("mainRef",)))
            elif t.get("mainGroup") is not None:
                parts[i].append((t["mainGroup"], tp + ("mainGroup",), main, tp + ("mainRef",)))
            for j, r in _rows(t.get("groups")):
                path = tp + ("groups", j)
                parts[i].append((*library.get(r.get("groupID"), (r, path)), r, path))
    elif host == "ustx":
        for j, p in _rows(root.get("voice_parts")):
            path = ("voice_parts", j)
            parts[p.get("track_no", 0)].append((p, path, p, path))
        if not tracks:
            tracks = [(i, {}) for i in parts]
    for i, t in tracks:
        tp = prefix + ("tracks", i)
        if host != "svp":
            for k in ("patterns", "parts", "clips"):
                for j, p in _rows(t.get(k)):
                    path = tp + (k, j)
                    parts[i].append((p, path, p, path))
            if not parts[i] or t.get("curves"):
                parts[i].append((t, tp, t, tp))
    counts = Counter(id(g) for rows in parts.values() for g, *_ in rows)
    result = []
    for i, t in tracks:
        path = prefix + ("tracks", i)
        reader.track = reader.ids.resolve("track", t, path)
        reader.pid = ""
        reader.group = reader.ref = None
        binding = reader.bind("track", t, path)
        placements = []
        for g, gp, r, rp in parts[i]:
            if host == "svp" and "pitchControls" in g:
                variant = "sv2"
            placements.append(reader.placement(g, gp, r, rp, counts[id(g)]))
        result.append(
            EditableTrack(
                reader.track,
                t.get("name", ""),
                tuple(placements),
                binding,
                reader.store.add(t.get("_xml", t)),
            )
        )
    return EditableScore(host, variant, sha, tuple(result), reader.store, meta)
