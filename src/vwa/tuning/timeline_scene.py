"""Qt-free piano-roll projection, picking and snapping in one coordinate system."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import math


TRACK_COLORS = ('#4e9af1', '#e0715b', '#51ad72', '#b179d6', '#d2a347', '#42aeb3')
SCENE_KEYS = ('geometry', 'marks', 'selections', 'notes', 'lanes', 'laneFooter',
              'regions', 'pitchLabel', 'font')


def _round(value):
    return math.floor(value + .5)


class TimelineScene:
    """Reuse ProjectNotes' interval index and cache only viewport-sized geometry.

    Viewport fields use the QML names (plotLeft, visibleStart, pitchOffset, etc.).
    Interaction fields contain IDs and project-coordinate preview notes, never
    pixel rectangles. A new ProjectNotes revision needs a new projector.
    """

    def __init__(self, project):
        self.project = project
        self._visible = {}
        self._boundaries = {}
        self._layout_key = None
        self._boxes = []
        self._layout_notes = []
        self._vertical_full = []
        self._right_clipped = []
        self._style_key = None
        self._note_styles = {}

    def visible_notes(self, track_ids, viewport):
        first = viewport['visibleStart']
        last = first + viewport['visibleSpan']
        result = []
        for track in track_ids:
            if track not in self._boundaries:
                rows = self.project.visible([track], -math.inf, math.inf, limit=None) if self.project else []
                self._boundaries[track] = tuple(n['start'] for n in rows), tuple(sorted(n['end'] for n in rows))
            starts, ends = self._boundaries[track]
            # Membership changes only when a viewport boundary crosses an edge.
            # Actual interval queries remain owned by ProjectNotes.
            key = bisect_left(starts, last), bisect_right(ends, first)
            cached = self._visible.get(track)
            if cached is None or key != cached[0]:
                cached = key, (self.project.visible([track], first, last, limit=None) if self.project else [])
                self._visible[track] = cached
            if len(track_ids) == 1:
                return cached[1]
            result.extend(cached[1])
        return result

    @staticmethod
    def x_for_time(seconds, viewport):
        return (viewport['plotLeft'] + (seconds - viewport['visibleStart'])
                * (viewport['plotRight'] - viewport['plotLeft']) / viewport['visibleSpan'])

    @staticmethod
    def y_for_pitch(pitch, viewport):
        return viewport['plotTop'] + (127 - pitch - viewport['pitchOffset']) * viewport['pitchRowHeight']

    def layout_notes(self, viewport, preview=()):
        key = tuple(viewport.get(k) for k in ('activeTrack', 'visibleStart', 'visibleSpan', 'plotLeft',
                    'plotRight', 'plotTop', 'plotBottom', 'pitchRowHeight', 'pitchOffset', 'scale'))
        preview_key = tuple((n['id'], n['start'], n['end'], n['pitch']) for n in preview)
        key += (preview_key,)
        if key == self._layout_key:
            return self._boxes
        left, right = viewport['plotLeft'], viewport['plotRight']
        top, bottom = viewport['plotTop'], viewport['plotBottom']
        row_height, offset = viewport['pitchRowHeight'], viewport['pitchOffset']
        time_scale = (right - left) / viewport['visibleSpan']
        first = viewport['visibleStart']
        scale = viewport.get('scale', 1)
        rows = min(128, (bottom - top) / row_height)
        low, high = max(0, math.floor(128 - offset - rows)), min(127, math.ceil(127 - offset))
        notes = self.visible_notes([viewport.get('activeTrack', '')], viewport)
        # A horizontal pan preserves subrows while the visible interval set and
        # right-edge clipping classes stay unchanged. Reproject those rectangles
        # without reallocating clusters. Published scene rows own their numbers.
        if (not preview and self._layout_key and key[0] == self._layout_key[0]
                and key[2:] == self._layout_key[2:] and notes == self._layout_notes):
            for box, vertical_full, clipped in zip(self._boxes, self._vertical_full, self._right_clipped):
                note = box['note']
                raw_left = left + (note['start'] - first) * time_scale
                raw_right = left + (note['end'] - first) * time_scale
                minimum_end = raw_left + 2
                end_x = minimum_end if minimum_end > raw_right else raw_right
                if (end_x > right) != clipped:
                    break
                x0 = raw_left if raw_left > left else left
                box['x'], box['width'] = x0, (end_x if end_x < right else right) - x0
                box['full'] = vertical_full and raw_left >= left - .5 and raw_right <= right + .5
            else:
                self._layout_key = key
                return self._boxes
        if preview and self.project:
            changes = {n['id']: n for n in preview}
            notes = [{**n, **changes[n['id']]} if n['id'] in changes else n for n in notes]
            existing = {n['id'] for n in notes}
            notes.extend({**self.project.notes[n['id']], **n} for n in preview
                         if n['id'] not in existing and n['id'] in self.project.notes)
            notes.sort(key=lambda n: (n['start'], n['end'], n['id']))
        pitches = {}
        for note in notes:
            if low <= note['pitch'] <= high:
                pitches.setdefault(note['pitch'], []).append(note)
        boxes, vertical_full, right_clipped = [], [], []
        max_slots = max(1, math.floor((row_height - 4) / 5))
        inset = max(2, _round(2 * scale))

        def append_cluster(cluster, slots, row_top):
            step = (row_height - 2 * inset) / max(1, slots)
            for note, x0, x1, slot, full, clipped in cluster:
                y0 = row_top + inset + slot * step
                y1 = y0 + step - (1 if slots > 1 else 0)
                y, end_y = max(top, y0), min(bottom, y1)
                if end_y > y:
                    boxes.append({'note': note, 'x': x0, 'y': y, 'width': x1 - x0,
                                  'height': end_y - y, 'full': full and y == y0 and end_y == y1})
                    vertical_full.append(y == y0 and end_y == y1)
                    right_clipped.append(clipped)

        for pitch in sorted(pitches):
            row_top = top + (127 - pitch - offset) * row_height
            if row_top + row_height <= top or row_top >= bottom:
                continue
            cluster, ends, cluster_end = [], [], -math.inf
            for note in sorted(pitches[pitch], key=lambda n: (n['start'], n['end'], n['id'])):
                raw_left = left + (note['start'] - first) * time_scale
                raw_right = left + (note['end'] - first) * time_scale
                x0, x1 = max(left, raw_left), min(right, max(raw_left + 2, raw_right))
                if x1 <= x0:
                    continue
                if x0 >= cluster_end and cluster:
                    append_cluster(cluster, len(ends), row_top)
                    cluster, ends, cluster_end = [], [], -math.inf
                slot = -1
                for i, end in enumerate(ends):
                    if end <= x0:
                        slot = i
                        break
                if slot < 0:
                    slot = len(ends) if len(ends) < max_slots else ends.index(min(ends))
                if slot == len(ends):
                    ends.append(x1)
                else:
                    ends[slot] = max(ends[slot], x1)
                cluster_end = max(cluster_end, x1)
                cluster.append((note, x0, x1, slot, raw_left >= left - .5 and raw_right <= right + .5,
                                max(raw_left + 2, raw_right) > right))
            append_cluster(cluster, len(ends), row_top)
        self._layout_key, self._boxes = key, boxes
        self._layout_notes = notes
        self._vertical_full, self._right_clipped = vertical_full, right_clipped
        return boxes

    def hit_test(self, x, y, viewport, *, regions=(), preview=()):
        for box in reversed(self.layout_notes(viewport, preview)):
            if box['x'] <= x < box['x'] + box['width'] and box['y'] <= y < box['y'] + box['height']:
                note, edge = box['note'], ''
                scale = viewport.get('scale', 1)
                if not note.get('timingReason') and box['width'] >= 8 * scale:
                    grip = min(box['width'] / 3, 10 * scale)
                    if note['end'] <= viewport['visibleStart'] + viewport['visibleSpan'] and x >= box['x'] + box['width'] - grip:
                        edge = 'resize'
                    elif note['start'] >= viewport['visibleStart'] and x <= box['x'] + grip:
                        edge = 'resize_left'
                kind = {'resize': 'note_right', 'resize_left': 'note_left'}.get(edge, 'note_body')
                return {**box, 'kind': kind, 'noteId': note['id'], 'edge': edge}
        tracks = viewport.get('laneTrackIds', []) if viewport.get('multi') else [viewport.get('activeTrack', '')]
        height = viewport.get('regionRowHeight', 19)
        for region in reversed(regions):
            if region['trackId'] not in tracks:
                continue
            row = tracks.index(region['trackId'])
            y0 = viewport.get('rulerHeight', 25) + row * height + 1
            x0 = max(viewport['plotLeft'], self.x_for_time(region['start'], viewport))
            x1 = min(viewport['plotRight'], self.x_for_time(region['end'], viewport))
            if x0 <= x < x1 and y0 <= y < y0 + viewport.get('regionBandHeight', height - 2):
                return {'kind': 'region', 'regionId': region['id'], 'region': region, 'edge': ''}
        return {'kind': 'empty', 'edge': ''}

    def notes_in_marquee(self, x0, y0, x1, y1, viewport, *, preview=()):
        left, right = sorted((x0, x1))
        top, bottom = sorted((y0, y1))
        if left == right or top == bottom:
            return []
        return [b['note']['id'] for b in self.layout_notes(viewport, preview)
                if b['x'] < right and b['x'] + b['width'] > left
                and b['y'] < bottom and b['y'] + b['height'] > top]

    def lane_note_at(self, x, track, viewport):
        if not viewport['plotLeft'] <= x <= viewport['plotRight']:
            return None
        at = (viewport['visibleStart'] + (x - viewport['plotLeft'])
              * viewport['visibleSpan'] / (viewport['plotRight'] - viewport['plotLeft']))
        return min((n for n in self.visible_notes([track], viewport)
                    if n['start'] <= at + .000001 and n['end'] >= at - .000001),
                   key=lambda n: n['end'] - n['start'], default=None)

    def pitch_note_at(self, x, y, viewport, max_cents=200):
        exact = self.hit_test(x, y, viewport)
        if 'note' in exact:
            return exact['note']
        at = (viewport['visibleStart'] + (x - viewport['plotLeft'])
              * viewport['visibleSpan'] / (viewport['plotRight'] - viewport['plotLeft']))
        nearest, distance = None, (max_cents / 100 + .65) * viewport['pitchRowHeight']
        for note in self.visible_notes([viewport.get('activeTrack', '')], viewport):
            gap = abs(y - self.y_for_pitch(note['pitch'], viewport) - viewport['pitchRowHeight'] / 2)
            if note['start'] <= at < note['end'] and gap < distance:
                nearest, distance = note, gap
        return nearest

    def snap_time(self, seconds, viewport, *, track_ids=(), enabled=True, ignore=None, grid=None):
        if not enabled or not math.isfinite(seconds):
            return seconds
        # Note edits with a musical grid keep the existing beat-first policy.
        if ignore and grid:
            return grid(seconds)
        nearest, distance = seconds, math.inf
        ignored = (ignore['start'], ignore['end']) if ignore else ()
        for note in self.visible_notes(track_ids, viewport):
            if self.project.tracks[note['trackId']].get('editable') is False:
                continue
            for edge in (note['start'], note['end']):
                gap = abs(edge - seconds)
                if edge not in ignored and (gap < distance or gap == distance and edge < nearest):
                    nearest, distance = edge, gap
        pixels = (viewport['plotRight'] - viewport['plotLeft']) / viewport['visibleSpan']
        return nearest if distance * pixels <= 9 * viewport.get('scale', 1) else grid(seconds) if grid else seconds

    def build_score_scene(self, viewport, interaction=None, *, regions=()):
        state = interaction or {}
        left, right = viewport['plotLeft'], viewport['plotRight']
        top, bottom = viewport['plotTop'], viewport['plotBottom']
        scale = viewport.get('scale', 1)
        active = viewport.get('activeTrack', '')
        multi = viewport.get('multi', False)
        selected = set(state.get('selectedNoteIds', ()))
        preview = state.get('previewNotes', ())
        tracks = self.project.tracks if self.project else {}
        order = {key: i for i, key in enumerate(tracks)}
        spans = {}
        for region in regions:
            spans.setdefault(region['trackId'], []).append(region)
        for values in spans.values():
            values.sort(key=lambda r: r['start'])
        span_ends = {key: [r['end'] for r in values] for key, values in spans.items()}

        inks = {track: (viewport.get('accent', '#4e9af1') if index == 0 else TRACK_COLORS[index % len(TRACK_COLORS)])
                for track, index in order.items()}

        def style(note):
            values = spans.get(note['trackId'], ())
            index = bisect_right(span_ends.get(note['trackId'], ()), note['start'] + .000001)
            return (values[index] if not note.get('readOnlyReason') and index < len(values)
                    and values[index]['start'] < note['end'] - .000001 else None)

        boxes, flags = [], []
        markers = state.get('reviewMarkers') or {}
        marker_notes = markers.get('notes', {})
        review_active = state.get('reviewActiveId', '')
        hovered_id = state.get('hoveredNoteId')
        focused_id = state.get('focusedNoteId') if not selected and state.get('activeFocus') else None
        note_tool = bool(state.get('noteTool'))
        visible_end = viewport['visibleStart'] + viewport['visibleSpan']
        faded_tracks = {key for key, track in tracks.items() if track.get('editable') is False}
        style_key = (tuple((r['id'], r['trackId'], r['start'], r['end'], r.get('color')) for r in regions),
                     tuple(inks.items()), multi, frozenset(selected), hovered_id, focused_id, note_tool)
        if style_key != self._style_key:
            self._style_key, self._note_styles = style_key, {}
        note_styles = self._note_styles
        for box in self.layout_notes(viewport, preview):
            note = box['note']
            identity = note['id']
            marker = marker_notes.get(identity) if marker_notes else None
            if marker:
                flags.append([box['x'], box['y'], box['width'], box['height'],
                              marker.get('severity') == 'high', marker['id'] == review_active])
            appearance = note_styles.get(identity)
            if appearance is None or preview:
                region, ink = style(note) if spans else None, inks[note['trackId']]
                appearance = [region.get('color') or ink if region else ink, ink if multi and region else None,
                              note['lyric'].strip(), bool(note.get('readOnlyReason')) or note['trackId'] in faded_tracks,
                              identity in selected or identity == focused_id, identity == hovered_id,
                              note_tool and not note.get('timingReason')]
                if not preview:
                    note_styles[identity] = appearance
            row = [box['x'], box['y'], box['width'], box['height'], *appearance]
            if not box['full']:
                row[6] = ''
            row[10] = row[10] and note['end'] <= visible_end and box['width'] >= 9 * scale
            boxes.append(row)
        selections = []
        for first, last, drag in ((state.get('selectionStart', math.nan), state.get('selectionEnd', math.nan), False),
                                  (min(state.get('pressTime', math.nan), state.get('dragTime', math.nan)),
                                   max(state.get('pressTime', math.nan), state.get('dragTime', math.nan)), True)):
            if last > first and (drag or not selected):
                selections.append([max(left, self.x_for_time(first, viewport)), min(right, self.x_for_time(last, viewport)), drag])
        gaps = []
        for gap in markers.get('gaps', ()):
            if gap['trackId'] != active:
                continue
            x0, x1 = max(left, self.x_for_time(gap['start'], viewport)), min(right, self.x_for_time(gap['end'], viewport))
            y = self.y_for_pitch(gap['pitch'], viewport) + 2 * scale
            height = max(1, viewport['pitchRowHeight'] - 4 * scale)
            if x1 > x0 and y + height > top and y < bottom:
                gaps.append([x0, y, x1 - x0, height, gap['lyric'], gap['id'] == review_active])
        lanes = []
        if multi:
            for track in viewport.get('laneTrackIds', ()):
                ink, lane_notes, lane_spans = inks.get(track, viewport.get('accent', '#4e9af1')), [], []
                for note in self.visible_notes([track], viewport):
                    x = self.x_for_time(note['start'], viewport)
                    x0, x1 = max(left, x), min(right, max(x + 2 * scale, self.x_for_time(note['end'], viewport)))
                    if x1 <= x0:
                        continue
                    region = style(note)
                    lane_notes.append([x0, x1 - x0, note['pitch'], region.get('color') or ink if region else ink,
                                       note['lyric'].strip(), note['id'] == state.get('hoveredLaneNoteId')])
                for region in spans.get(track, ()):
                    x0 = max(left, self.x_for_time(region['start'], viewport))
                    x1 = min(right, self.x_for_time(region['end'], viewport))
                    if x1 > x0:
                        lane_spans.append([x0, x1 - x0, region.get('color') or ink])
                lanes.append([tracks.get(track, {}).get('name') or track, track == active, ink, lane_notes, lane_spans])
        return {'geometry': [left, right, top, bottom, viewport['pitchRowHeight'], viewport['pitchOffset'],
                             viewport.get('rulerHeight', 25), scale],
                'marks': _time_marks(viewport), 'selections': selections, 'notes': boxes, 'lanes': lanes,
                'laneFooter': state.get('laneFooter') if multi else None,
                'regions': [0 if multi else viewport.get('regionRowCount', 1), viewport.get('regionRowHeight', 19),
                            state.get('regionLabel', ''), '' if spans.get(active) else state.get('emptyRegionLabel', '')],
                'pitchLabel': state.get('pitchLabel', ''), 'font': viewport.get('font', ''),
                'activePitch': state.get('activePitch', -1), 'reviewFlags': flags, 'reviewGaps': gaps}


def _time_marks(viewport):
    first, span = viewport['visibleStart'], viewport['visibleSpan']
    left, right = viewport['plotLeft'], viewport['plotRight']
    marks = viewport.get('beatMarks') or ()
    if marks:
        values = ((m[0], m[1], str(m[2]) + ('  ' + str(m[3]) if len(m) > 3 and m[3] else '') if m[1] == 2 else '')
                  for m in marks if first - .001 <= m[0] <= first + span + .001)
    else:
        desired = max(.001, span) * 82 / max(1, right - left)
        unit = 10 ** math.floor(math.log10(desired))
        ratio = desired / unit
        major = (1 if ratio <= 1 else 2 if ratio <= 2 else 5 if ratio <= 5 else 10) * unit
        minor = major / 4
        decimals = max(0, min(3, -math.floor(math.log10(major))))
        stride = 4 if minor / max(.001, span) * (right - left) < 2 else 1
        values = ((i * minor, 2 if i % 4 == 0 else 1 if i % 2 == 0 else 0,
                   f'{i * minor:.{decimals}f}s' if i % 4 == 0 else '')
                  for i in range(math.ceil(math.ceil(first / minor) / stride) * stride,
                                 math.floor((first + span) / minor) + 1, stride))
    result = []
    for seconds, level, label in values:
        x = _round(TimelineScene.x_for_time(seconds, viewport))
        if left <= x < right:
            result.append([x, level, label])
    return result


def build_score_scene(project, viewport, interaction=None, *, regions=()):
    return TimelineScene(project).build_score_scene(viewport, interaction, regions=regions)


def hit_test(project, x, y, viewport, *, regions=(), preview=()):
    return TimelineScene(project).hit_test(x, y, viewport, regions=regions, preview=preview)


def notes_in_marquee(project, x0, y0, x1, y1, viewport, *, preview=()):
    return TimelineScene(project).notes_in_marquee(x0, y0, x1, y1, viewport, preview=preview)


def snap_time(project, seconds, viewport, **kwargs):
    return TimelineScene(project).snap_time(seconds, viewport, **kwargs)
