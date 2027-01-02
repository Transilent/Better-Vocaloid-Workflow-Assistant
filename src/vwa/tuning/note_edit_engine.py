"""Native transaction workspace. Bind identities once, before structural edits."""

from copy import deepcopy
from dataclasses import replace
from uuid import uuid5, NAMESPACE_URL
from vwa.formats.edit_ir import QUARTER, music_time_to_ticks, ticks_to_music_time
from vwa.formats.edit_bindings import extract_editable_score
from vwa.formats.svp_adapter import visible_local_range
from vwa.formats.svp_curve_codec import transform_pitch_controls
from .curve_follow import Interval, follow_native_group
from .edit_policy import HardBoundaryError as Boundary, explicit_lock_violated
from .edit_plan import number, validate_note_patch
from .note_field_specs import SPECS, apply_note_patch, classify_lyric_token, take_ids
from .tuning_clock import TempoMap


NOTE_OPERATIONS = frozenset({
    "add", "update", "delete", "split", "merge", "duplicate", "transpose", "quantize",
    "fill_lyrics", "assign_takes", "set_lock", "detach_group",
})


def follow_owned(group, fmt, mappings, policy):
    if not any(
        m.deleted or m.pitch_delta or m.time_shift or m.new_start != m.old_start or m.new_end != m.old_end
        for m in mappings
    ):
        return
    if policy.curve_follow == "fixed":
        return
    if fmt != "ufdata" and all(
        not m.deleted and not m.time_shift and m.old_start == m.new_start and m.old_end == m.new_end for m in mappings
    ):
        # A pitch-only change has no effect on relative bends or dynamics.
        if fmt == "svp" and group.get("pitchControls"):
            group["pitchControls"] = transform_pitch_controls(group["pitchControls"], mappings)
        return
    if policy.curve_follow == "follow" or fmt == "ufdata":
        follow_native_group(group, fmt, mappings)
        return
    if fmt in ("svp", "acep"):
        params = group.get("parameters", {})
        owned = {k: v for k, v in params.items() if k in ("pitchDelta", "vibratoEnv")}
        if fmt == "svp" and any(c.get("mode", "linear") not in ("linear", "cosine", "cubic") for c in owned.values()):
            raise Boundary("UNREPRESENTABLE_CURVE")
        view = {**group, "parameters": owned}
        follow_native_group(view, fmt, mappings)
        params.update(owned)
        if "pitchControls" in view:
            group["pitchControls"] = view["pitchControls"]
    elif fmt == "ustx":
        follow_native_group({"curves": [c for c in group.get("curves", ()) if c.get("abbr") == "pitd"]}, fmt, mappings)
    else:
        from vwa.formats.vpr_adapter import PIT, PBS

        follow_native_group(
            {"controllers": [c for c in group.get("controllers", ()) if c.get("name") in (PIT, PBS)]}, fmt, mappings
        )


class NoteEditEngine:
    def __init__(self, data, fmt, plan, capabilities, *, persisted_ids=None):
        self.plan, self.policy, self.fmt, self.caps = plan, plan.policy, fmt, capabilities
        self.data = data
        self.copies = {}
        self.declarations = set()
        self.detached = []
        self.score = score = extract_editable_score(self.data, fmt, persisted_ids=persisted_ids)
        self.ppq = score.metadata["ppq"]
        self.groups = {pid: score.payloads[p.metadata["group_payload_ref"]] for pid, p in score.placements.items()}
        self.refs = {pid: score.payloads[p.native_payload_ref] for pid, p in score.placements.items()}
        self.notes = {nid: (n.placement_id, score.payloads[n.native_payload_ref]) for nid, n in score.notes.items()}
        self.origins = {id(n): i for g in self.groups.values() for i, n in enumerate(g.get("notes", ()))}
        self.on, self.dur, self.pitch, self.lyric = [
            SPECS[fmt, k].native_path[0] for k in ("onset", "duration", "pitch", "lyric")
        ]
        self.created = {}
        self.inserted = set()
        self.changed = set()
        self.touched = set()
        self.impacts = {}
        self.rows = []
        self.warnings = []
        self.serial = 0
        root = self.data.get("project", self.data)
        self.root = root
        tempo = root.get("time", {}).get("tempo") or root.get("tempos") or [{"position": 0, "bpm": 120}]
        if fmt in ("vpr", "vprx"):
            events = root.get("masterTrack", {}).get("tempo", {}).get("events", [])
            if events:
                tempo = [dict(position=t["pos"], bpm=t["value"] / 100) for t in events]
        self.clock = TempoMap(
            [
                dict(
                    position=t["position"]
                    if fmt == "vsqx"
                    else ticks_to_music_time(t.get("position", t.get("pos", 0)), self.ppq),
                    bpm=t["bpm"],
                )
                for t in tempo
            ]
        )
        self.original_ids = {g.get("uuid") for g in root.get("library", ())}
        if len(self.original_ids - {None}) != sum("uuid" in g for g in root.get("library", ())):
            raise Boundary("AMBIGUOUS_TARGET", "Duplicate library UUID.")
        for group in self.groups.values():
            for n in group.get("notes", ()):
                if key := n.get("uuid", n.get("id")):
                    self.original_ids.add(key)

    def materialize(self):
        # Only modified groups are copied during preview. Publish a fully
        # independent tree, including the untouched parts, on successful apply.
        result = deepcopy(self.data, self.copies.copy())
        if self.declarations:
            from vwa.formats.ustx_adapter import declare_reference_curve
            for key in sorted(self.declarations):
                declare_reference_curve(result, key)
        if self.detached:
            result.get("project", result)["library"].extend(self.detached)
        return result

    def uid(self):
        while True:
            self.serial += 1
            key = str(uuid5(NAMESPACE_URL, f"{self.score.source_sha256}:{self.serial}"))
            if key not in self.original_ids:
                self.original_ids.add(key)
                return key

    def tick(self, value, origin=0):
        number(value)
        if self.plan.timebase == "seconds":
            base = self.clock.to_seconds(ticks_to_music_time(origin, self.ppq))
            return music_time_to_ticks(self.clock.to_position(base + value), self.ppq) - origin
        if type(value) is not int:
            raise Boundary("INVALID_GEOMETRY")
        resolution = self.plan.ppq or (QUARTER if self.plan.timebase == "music" else self.ppq)
        return music_time_to_ticks(ticks_to_music_time(value, resolution), self.ppq)

    def timed_patch(self, pid, values, start=None):
        patch = dict(validate_note_patch(values))
        offset = self.score.placements[pid].time_offset
        for key in ("onset", "duration"):
            alias = key + "_s"
            if alias in patch or (key in patch and self.plan.timebase == "seconds"):
                seconds = patch.pop(alias if alias in patch else key)
                if key == "onset":
                    pos = self.clock.to_position(seconds) - offset
                    patch[key] = music_time_to_ticks(pos, self.ppq)
                else:
                    origin = patch.get("onset", start)
                    if origin is None:
                        raise Boundary("INVALID_GEOMETRY", "Missing onset.")
                    pos = offset + ticks_to_music_time(origin, self.ppq)
                    end = self.clock.to_position(self.clock.to_seconds(pos) + seconds)
                    patch[key] = music_time_to_ticks(end - pos, self.ppq)
            elif key in patch:
                patch[key] = self.tick(patch[key])
        return patch

    def register(self, temp, key):
        if temp is not None:
            name = "$" + temp.lstrip("$")
            if name == "$" or name in self.created:
                raise Boundary("AMBIGUOUS_TARGET", name)
            self.created[name] = key
        return key

    def visible_bounds(self, pid):
        p = self.score.placements[pid]
        lo, hi = visible_local_range(p) if self.fmt == "svp" else (0, 2**52 - 1)
        if self.fmt != "svp":
            lo = max(0, music_time_to_ticks(p.visible_start - p.time_offset, self.ppq))
        if self.fmt != "svp" and p.visible_end is not None:
            hi = music_time_to_ticks(p.visible_end - p.time_offset, self.ppq)
        return lo, hi

    def bounds(self, pid, a, b):
        lo, hi = self.visible_bounds(pid)
        if not lo <= a < b <= hi or b - a < self.caps.min_native_tick:
            raise Boundary("INVALID_GEOMETRY", "Outside the visible placement.", pid)

    def span(self, n):
        return n[self.on], n[self.on] + n[self.dur]

    def placement(self, pid, detach=False, temp=None, *, fields=(), structural=False):
        if pid not in self.groups:
            raise Boundary("AMBIGUOUS_TARGET", target_id=pid)
        g = self.groups[pid]
        refs = [i for i, v in self.groups.items() if v is g]
        if self.policy.respect_explicit_locks and any(
            explicit_lock_violated(
                obj, fields, structural=structural, legacy_protection=self.policy.legacy_protection
            )
            for obj in (g, self.refs[pid])
        ):
            raise Boundary("EXPLICIT_LOCK", target_id=pid)
        if g.get("pitchControls") and len(g["pitchControls"]) > 250000:
            raise Boundary("RESOURCE_LIMIT")
        if pid in self.touched and not detach:
            return g
        if len(refs) > 1:
            self.impacts[pid] = len(refs)
            if detach or self.policy.shared_scope in ("detach", "instance"):
                if self.fmt != "svp" or "groupID" not in self.refs[pid]:
                    raise Boundary("UNKNOWN_NATIVE_CONFLICT")
                memo = {}
                g = deepcopy(g, memo)
                g["uuid"] = self.register(temp, self.uid())
                self.detached.append(g)
                ref = self.refs[pid]
                self.refs[pid] = self.copies[id(ref)] = dict(ref, groupID=g["uuid"])
                self.groups[pid] = g
                for key, (owner, n) in self.notes.items():
                    if owner == pid:
                        copied = memo[id(n)]
                        self.notes[key] = (pid, copied)
                        if id(n) in self.origins:
                            self.origins[id(copied)] = self.origins[id(n)]
            elif self.policy.shared_scope == "linked":
                if self.policy.respect_explicit_locks and any(
                    explicit_lock_violated(
                        self.refs[i], fields, structural=structural, legacy_protection=self.policy.legacy_protection
                    )
                    for i in refs
                ):
                    raise Boundary("EXPLICIT_LOCK", target_id=pid)
                self.touched.update(refs)
            else:
                raise Boundary("SHARED_SCOPE_REQUIRED", target_id=pid, shared_reference_count=len(refs))
        elif detach:
            raise Boundary("AMBIGUOUS_TARGET", "Expected a shared reference.", pid)
        if not any(g is item for item in self.detached):
            memo = {}
            clone = deepcopy(g, memo)
            self.copies[id(g)] = clone
            for owner in refs:
                self.groups[owner] = clone
            for key, (owner, n) in self.notes.items():
                if owner in refs:
                    copied = memo[id(n)]
                    self.notes[key] = (owner, copied)
                    self.origins[id(copied)] = self.origins[id(n)]
            g = clone
        self.touched.add(pid)
        return g

    def check(self, pid, n, fields=(), *, structural=False):
        self.bounds(pid, *self.span(n))
        if self.policy.respect_explicit_locks and explicit_lock_violated(
            n, fields, structural=structural, legacy_protection=self.policy.legacy_protection
        ):
            raise Boundary("EXPLICIT_LOCK", target_id=pid)
        if self.policy.legacy_protection and (
            n.get("phonemes") or self.groups[pid].get("pitchControls") or self.groups[pid].get("parameters")
        ):
            raise Boundary("EXPLICIT_LOCK")

    def patch(self, pid, n, patch, policy):
        a, b = self.span(n)
        offset = self.score.placements[pid].time_offset
        duration = 1000 * (
            self.clock.to_seconds(offset + ticks_to_music_time(b, self.ppq))
            - self.clock.to_seconds(offset + ticks_to_music_time(a, self.ppq))
        )
        caps = replace(
            self.caps,
            available_takes=take_ids(self.refs[pid]) or take_ids(self.groups[pid]) or self.caps.available_takes,
        )
        self.rows.extend(
            apply_note_patch(
                n, self.fmt, caps.host_variant, patch, policy=policy, capabilities=caps, duration_ms=duration
            )
        )

    def insert(self, pid, n, temp):
        self.bounds(pid, *self.span(n))
        key = self.register(temp, self.uid())
        for name in ("uuid", "id"):
            if name in n:
                n[name] = key
        self.groups[pid].setdefault("notes", []).append(n)
        self.notes[key] = (pid, n)
        self.inserted.add(key)
        self.changed.add(key)

    def remove(self, g, n):
        g["notes"].remove(n)
        for key, (_, obj) in tuple(self.notes.items()):
            if obj is n:
                self.changed.add(key)
                del self.notes[key]

    def run_across_placements(self, op, p, keys):
        # Preserve caller order for lyrics and alternating takes before
        # partitioning into independent native coordinate systems.
        if op == "fill_lyrics" and p.get("skip_melisma"):
            keys = [k for k in keys if self.notes[k][1].get(self.lyric) not in ("-", "+")]
        payload = dict(p)
        vector = {"fill_lyrics": "tokens", "assign_takes": "take_ids", "duplicate": "temp_ids"}.get(op)
        if vector and vector in p:
            values = p[vector]
            if op == "assign_takes" and p.get("strategy", "alternate") == "alternate" and values:
                values = [values[i % len(values)] for i in range(len(keys))]
                payload["strategy"] = "explicit"
            if len(values) != len(keys):
                raise Boundary("AMBIGUOUS_TARGET")
        owners = {}
        for i, key in enumerate(keys):
            owners.setdefault(self.notes[key][0], []).append(i)
        for indices in owners.values():
            payload["note_ids"] = [keys[i] for i in indices]
            if vector and vector in p:
                payload[vector] = [values[i] for i in indices]
            self.run(op, payload)

    def run(self, op, p):
        policy = replace(self.policy, phoneme_policy=p.get("phoneme_policy", self.policy.phoneme_policy))
        if op not in NOTE_OPERATIONS:
            raise Boundary("UNKNOWN_NATIVE_CONFLICT", op)
        if op == "detach_group":
            self.placement(p["placement_id"], True, p.get("temp_group_id"))
            return
        if op == "add":
            pid = p["placement_id"]
            self.placement(pid, structural=True)
            after = p.get("after_note_id")
            if after:
                owner, prev = self.notes[self.created.get(after, after)]
                if owner != pid:
                    raise Boundary("AMBIGUOUS_TARGET")
            start = self.span(prev)[1] if after else None
            patch = self.timed_patch(pid, p["note"], start)
            start = patch.pop("onset", start)
            if start is None:
                raise Boundary("INVALID_GEOMETRY", "Missing onset.")
            dur = patch.pop("duration", None)
            pitch = patch.pop("pitch", None)
            if dur is None or pitch is None:
                raise Boundary("INVALID_GEOMETRY", "Missing duration or pitch.")
            lyric = patch.pop("lyric", "la")
            if self.fmt == "svp":
                from vwa.formats.svp_adapter import score_note
            elif self.fmt == "ustx":
                from vwa.formats.ustx_adapter import score_note
            elif self.fmt == "acep":
                from vwa.formats.acep_adapter import score_note
            else:
                from vwa.formats.vpr_adapter import score_note, score_language, score_phoneme

                lang = score_language(self.groups[pid], {})
                if lang is None and self.groups[pid].get("notes"):
                    lang = score_language(self.groups[pid], self.groups[pid]["notes"][0])
                if patch.get("pronunciation"):
                    phones = patch["pronunciation"]
                elif lyric == "-":
                    phones = "-"
                else:
                    phones = score_phoneme(lang, lyric)
                if not phones:
                    raise Boundary("PHONEME_REBIND_REQUIRED")
                n = score_note(start, dur, pitch, lyric, lang, phones)
            if self.fmt in ("svp", "ustx", "acep"):
                n = score_note(start, dur, pitch, lyric)
            self.patch(pid, n, patch, policy)
            self.insert(pid, n, p.get("temp_id"))
            return
        keys = [self.created.get(k, k) for k in p.get("note_ids", (p.get("note_id"),))]
        if len(keys) > 4096:
            raise Boundary("RESOURCE_LIMIT")
        if op in ("update", "split") and len(keys) != 1:
            raise Boundary("AMBIGUOUS_TARGET")
        if not keys or len(keys) != len(set(keys)) or any(k not in self.notes for k in keys):
            raise Boundary("AMBIGUOUS_TARGET")
        pid = self.notes[keys[0]][0]
        if any(self.notes[k][0] != pid for k in keys):
            if op == "merge" or len({id(self.notes[k][1]) for k in keys}) != len(keys):
                raise Boundary("AMBIGUOUS_TARGET", "Select distinct native notes.")
            self.run_across_placements(op, p, keys)
            return
        if op == "update":
            p = dict(p, patch=self.timed_patch(pid, p["patch"], self.span(self.notes[keys[0]][1])[0]))
        fields = {
            "transpose": ["pitch"],
            "quantize": ["onset", "duration"],
            "fill_lyrics": ["lyric"],
            "assign_takes": ["expression"],
        }.get(op, p.get("patch", {}))
        structural = op in ("delete", "split", "merge", "duplicate")
        g = self.placement(pid, fields=fields, structural=structural)
        notes = [self.notes[k][1] for k in keys]
        if len({id(n) for n in notes}) != len(notes):
            raise Boundary("AMBIGUOUS_TARGET")
        self.changed.update(keys)
        for n in notes:
            if op != "set_lock":
                self.check(pid, n, fields, structural=structural)
            else:
                self.bounds(pid, *self.span(n))
        if op == "set_lock":
            if type(p["locked"]) is not bool:
                raise Boundary("INVALID_GEOMETRY")
            for n in notes:
                requested = p.get("fields", ())
                if not isinstance(requested, (list, tuple)) or any(not isinstance(k, str) or not k for k in requested):
                    raise Boundary("INVALID_GEOMETRY", "Expected lock field names.")
                fields = set(requested)
                if fields and "*" not in fields:
                    locks = set(n.get("lockedFields", ()))
                    locks = locks | fields if p["locked"] else locks - fields
                    if locks:
                        n["lockedFields"] = sorted(locks)
                    else:
                        n.pop("lockedFields", None)
                else:
                    if p["locked"]:
                        n["locked"] = True
                    else:
                        n.pop("locked", None)
                    if not p["locked"]:
                        n.pop("lockedFields", None)
            return
        if op in ("fill_lyrics", "assign_takes"):
            lyrics = op == "fill_lyrics"
            if lyrics and p.get("skip_melisma"):
                notes = [n for n in notes if n.get(self.lyric) not in ("-", "+")]
            values = p["tokens" if lyrics else "take_ids"]
            strategy = "explicit" if lyrics else p.get("strategy", "alternate")
            if (
                not values
                or strategy not in ("alternate", "explicit")
                or strategy == "explicit"
                and len(values) != len(notes)
            ):
                raise Boundary("AMBIGUOUS_TARGET")
            for i, n in enumerate(notes):
                value = values[i % len(values)]
                patch = (
                    {"lyric": value, "lyric_kind": classify_lyric_token(value, literal=p.get("literal", False))}
                    if lyrics
                    else {"expression": {"take_id": value}}
                )
                if lyrics and "language" in p:
                    if "language" in n and isinstance(p["language"], str):
                        n["language"] = p["language"]
                    else:
                        self.rows.append(dict(key="language", status="unsupported"))
                self.patch(pid, n, patch, policy)
                if lyrics:
                    self.rows[-1]["value"] = patch["lyric_kind"]
            return
        first = notes[0]
        a, b = self.span(first)
        if op == "split":
            cut = self.tick(p["at"])
            self.bounds(pid, a, cut)
            self.bounds(pid, cut, b)
            right = deepcopy(first)
            right[self.on], right[self.dur] = cut, b - cut
            first[self.dur] = cut - a
            if policy.phoneme_policy == "replace":
                raise Boundary("PHONEME_REBIND_REQUIRED")
            self.patch(pid, right, {"lyric": p.get("right_lyric", "-")}, policy)
            self.insert(pid, right, p.get("right_temp_id"))
            return
        if op == "duplicate":
            target = p.get("target_placement_id", pid)
            dest = self.placement(target, structural=True)
            temps = p.get("temp_ids", [None] * len(notes))
            if len(temps) != len(notes):
                raise Boundary("AMBIGUOUS_TARGET")
            source = deepcopy(g)
            for n, temp in zip(notes, temps):
                a, b = self.span(n)
                delta = self.tick(p["offset"], a)
                clone = deepcopy(n)
                clone[self.on] += delta
                self.insert(target, clone, temp)
                self.copy_pitch(source, dest, a, b, delta)
            return
        if op == "delete":
            self.delete(pid, g, notes, p.get("syllable_policy", "preserve"))
            return
        if op == "merge":
            self.merge(pid, g, notes, p, policy)
            return
        moves = []
        for n in notes:
            a, b = self.span(n)
            pitch = n[self.pitch]
            if op == "update":
                patch = dict(p["patch"])
                if "phoneme_policy" in patch:
                    policy = replace(policy, phoneme_policy=patch.pop("phoneme_policy"))
            elif op == "transpose":
                patch = {"pitch": pitch + number(p["semitones"], -127, 127)}
            else:
                grid = number(self.tick(p["grid"]), 1)
                strength = number(p.get("strength", 1), 0, 1)
                swing = number(p.get("swing", 0), -1, 1)

                def snap(x):
                    index = round(x / grid)
                    return round(x + strength * ((index + (index % 2) * swing) * grid - x))

                target = p.get("target", "onset")
                if target not in ("onset", "duration", "end", "both"):
                    raise Boundary("INVALID_GEOMETRY")
                start = a if target in ("duration", "end") else snap(a)
                patch = {
                    "onset": start,
                    "duration": b - a
                    if target == "onset"
                    else snap(b - a)
                    if target == "duration"
                    else snap(b) - start,
                }
            self.patch(pid, n, patch, policy)
            left, right = self.span(n)
            self.bounds(pid, left, right)
            moves.append(
                Interval(a, b, left, right, n[self.pitch] - pitch if p.get("follow_absolute_pitch", True) else 0)
            )
        follow_owned(g, self.fmt, moves, policy)

    def copy_pitch(self, source, dest, a, b, delta):
        if self.policy.curve_follow == "fixed":
            return
        if self.fmt == "svp":
            for channel in ("pitchDelta", "vibratoEnv"):
                lane = source.get("parameters", {}).get(channel)
                if not lane:
                    continue
                target = dest.setdefault("parameters", {}).setdefault(channel, {**lane, "points": []})
                raw = target["points"]
                pairs = dict(zip(raw[::2], raw[1::2]))
                raw = lane["points"]
                pairs.update({x + delta: y for x, y in zip(raw[::2], raw[1::2]) if a <= x < b})
                target["points"] = [v for pair in sorted(pairs.items()) for v in pair]
            for c in source.get("pitchControls", ()):
                if a <= c.get("pos", -1) < b:
                    for clone in transform_pitch_controls([c], [Interval(a, b, a + delta, b + delta)]):
                        clone["id"] = self.uid()
                        dest.setdefault("pitchControls", []).append(clone)
        elif self.fmt == "acep":
            for lane in source.get("parameters", {}).get("pitchDelta", ()):
                new = deepcopy(lane)
                if lane.get("type") == "anchor":
                    raw = lane["points"]
                    new["points"] = [v for x, y in zip(raw[::2], raw[1::2]) if a <= x < b for v in (x + delta, y)]
                    if not new["points"]:
                        continue
                elif "offset" in lane and "values" in lane:
                    start = lane["offset"]
                    lo = max(0, a - start)
                    hi = min(len(lane["values"]), b - start)
                    if hi <= lo:
                        continue
                    new.update(offset=start + lo + delta, values=lane["values"][lo:hi])
                else:
                    raise Boundary("UNREPRESENTABLE_CURVE")
                for k in ("id", "uuid"):
                    if k in new:
                        new[k] = self.uid()
                dest.setdefault("parameters", {}).setdefault("pitchDelta", []).append(new)
        elif self.fmt in ("vpr", "vprx", "vsqx"):
            from vwa.formats.vpr_adapter import PIT, PBS

            for lane in source.get("controllers", ()):
                if lane.get("name") not in (PIT, PBS):
                    continue
                events = [dict(e, pos=e["pos"] + delta) for e in lane.get("events", ()) if a <= e["pos"] < b]
                if not events:
                    continue
                target = next((c for c in dest.get("controllers", ()) if c.get("name") == lane["name"]), None)
                if target is None:
                    target = dict(lane, events=[])
                    dest.setdefault("controllers", []).append(target)
                target["events"].extend(events)
                target["events"].sort(key=lambda e: e["pos"])
        elif self.fmt == "ustx":
            for lane in source.get("curves", ()):
                if lane.get("abbr") != "pitd":
                    continue
                target = next((c for c in dest.get("curves", ()) if c.get("abbr") == "pitd"), None)
                if target is None:
                    target = dict(abbr="pitd", xs=[], ys=[])
                    dest.setdefault("curves", []).append(target)
                pairs = dict(zip(target["xs"], target["ys"]))
                pairs.update({x + delta: y for x, y in zip(lane["xs"], lane["ys"]) if a <= x < b})
                target["xs"] = sorted(pairs)
                target["ys"] = [pairs[x] for x in target["xs"]]

    def delete(self, pid, g, notes, mode):
        if mode not in ("preserve", "reattach", "delete_chain"):
            raise Boundary("UNKNOWN_NATIVE_CONFLICT")
        selected = {id(n) for n in notes}
        chains = []
        for n in sorted(g["notes"], key=lambda n: n[self.on]):
            if not chains or n.get(self.lyric) not in ("-", "+") or self.span(chains[-1][-1])[1] != n[self.on]:
                chains.append([])
            chains[-1].append(n)
        for chain in chains:
            if not any(id(n) in selected for n in chain):
                continue
            if mode == "delete_chain":
                for n in chain:
                    self.check(pid, n, structural=True)
                    if id(n) not in selected:
                        notes.append(n)
            if mode == "reattach" and id(chain[0]) in selected:
                child = next((n for n in chain if id(n) not in selected), None)
                if child:
                    self.check(pid, child, ("lyric", "pronunciation", "phonemes"))
                    child[self.lyric] = chain[0][self.lyric]
                    for k in ("phonemes", "pron", "phoneme", "phoneme_overrides"):
                        if k in chain[0]:
                            child[k] = deepcopy(chain[0][k])
                    self.changed.update(key for key, (_, n) in self.notes.items() if child is n)
        follow_owned(g, self.fmt, [Interval(*self.span(n), *self.span(n), deleted=True) for n in notes], self.policy)
        for n in notes:
            self.remove(g, n)

    def merge(self, pid, g, notes, p, policy):
        notes.sort(key=lambda n: n[self.on])
        if len(notes) < 2 or any(self.span(x)[1] != y[self.on] for x, y in zip(notes, notes[1:])):
            raise Boundary("INVALID_GEOMETRY")
        mode = p.get("pitch_policy", "first")
        if mode not in ("first", "last", "preserve_absolute"):
            raise Boundary("INVALID_GEOMETRY")
        head = notes[0]
        pitch = notes[-1 if mode == "last" else 0][self.pitch]
        if mode == "preserve_absolute":
            from .curve_follow import follow_points

            if any(n[self.pitch] != pitch for n in notes):
                if self.fmt != "svp":
                    raise Boundary("UNREPRESENTABLE_CURVE")
                lane = g.setdefault("parameters", {}).setdefault("pitchDelta", dict(mode="linear", points=[]))
                raw = lane["points"]
                moves = [Interval(*self.span(n), *self.span(n), n[self.pitch] - pitch) for n in notes]
                pairs = follow_points(list(zip(raw[::2], raw[1::2])) or [(head[self.on], 0)], moves, absolute_scale=100)
                lane["points"] = [v for pair in pairs for v in pair]
        else:
            follow_owned(
                g, self.fmt, [Interval(*self.span(n), *self.span(n), pitch - n[self.pitch]) for n in notes], policy
            )
        for field in ("phonemes", "phoneme", "pron", "phoneme_overrides"):
            values = [n[field] for n in notes if n.get(field)]
            if values:
                if all(isinstance(v, list) for v in values):
                    head[field] = [x for v in values for x in v]
                else:
                    head[field] = " ".join(v for i, v in enumerate(values) if not i or v != values[i - 1])
        head[self.dur] = self.span(notes[-1])[1] - head[self.on]
        self.patch(pid, head, dict(pitch=pitch, lyric=p.get("lyric", head[self.lyric])), policy)
        for n in notes[1:]:
            self.remove(g, n)

    def resolve_created(self, result):
        # Path-derived IDs change when insertion or sorting moves a note.
        # Resolve the final host identities only after the last operation.
        rebound = extract_editable_score(result, self.fmt)
        indices = {(pid, id(n)): i for pid in self.touched for i, n in enumerate(self.groups[pid].get("notes", ()))}
        for key in self.inserted:
            if key not in self.notes:
                continue
            pid, n = self.notes[key]
            final = rebound.placements[pid].notes[indices[pid, id(n)]].note_id
            self.changed.discard(key)
            self.changed.add(final)
            for name, identity in self.created.items():
                if identity == key:
                    self.created[name] = final

    def verify(self):
        for pid in self.touched:
            group = self.groups[pid]
            notes = group.get("notes", [])
            notes.sort(key=lambda n: n[self.on])
            if self.fmt == "svp":
                controls = group.get("pitchControls", ())
                ids = [c["id"] for c in controls if "id" in c]
                if len(ids) != len(set(ids)):
                    raise Boundary("AMBIGUOUS_TARGET")
                for c in controls:
                    if c.get("type") in ("point", "curve"):
                        number(c["pitch"])
                        number(c["pos"])
                        if len(c.get("points", ())) % 2:
                            raise Boundary("UNREPRESENTABLE_CURVE")
                        for v in c.get("points", ()):
                            number(v)
                # Guards generated for an edit at the first or last visible
                # tick must never become new anchors in hidden material.
                lo, hi = visible_local_range(self.score.placements[pid])
                source = self.score.payloads[self.score.placements[pid].metadata["group_payload_ref"]]
                for channel, lane in group.get("parameters", {}).items():
                    if not isinstance(lane, dict) or "points" not in lane:
                        continue
                    original = source.get("parameters", {}).get(channel, {}).get("points", [])
                    raw = lane["points"]
                    if len(raw) > 2000000:
                        raise Boundary("RESOURCE_LIMIT")
                    if channel in ("pitchDelta", "vibratoEnv"):
                        for value in raw:
                            number(value)
                    if raw == original:
                        continue
                    if len(raw) % 2:
                        raise Boundary("UNREPRESENTABLE_CURVE")
                    if lo or hi < 2**52 - 1:
                        visible = [(x, y) for x, y in zip(raw[::2], raw[1::2]) if lo <= x < hi]
                        hidden = [(x, y) for x, y in zip(original[::2], original[1::2]) if x < lo or x >= hi]
                        lane["points"] = [v for pair in sorted(visible + hidden) for v in pair]
            source = self.score.payloads[self.score.placements[pid].metadata["group_payload_ref"]]
            orig_spans = {i: self.span(orig) for i, orig in enumerate(source.get("notes", ()))}
            active = []
            seen = set()
            for n in notes:
                a, b = self.span(n)
                validate_note_patch(dict(onset=a, duration=b - a, pitch=n[self.pitch]))
                curr_idx = self.origins.get(id(n))
                next_active = []
                for prev_n, prev_a, prev_b in active:
                    if prev_b <= a:
                        continue
                    next_active.append((prev_n, prev_a, prev_b))
                    curr_ov = min(prev_b, b) - max(prev_a, a)
                    prev_idx = self.origins.get(id(prev_n))
                    if prev_idx is not None and curr_idx is not None and prev_idx in orig_spans and curr_idx in orig_spans:
                        oa, ob = orig_spans[prev_idx]
                        ca, cb = orig_spans[curr_idx]
                        orig_ov = min(ob, cb) - max(oa, ca)
                        if orig_ov > 0 and curr_ov <= orig_ov:
                            continue
                    raise Boundary("HOST_OVERLAP", target_id=pid)
                next_active.append((n, a, b))
                active = next_active
                key = n.get("id", n.get("uuid"))
                if key is not None and key in seen:
                    raise Boundary("AMBIGUOUS_TARGET")
                seen.add(key)
