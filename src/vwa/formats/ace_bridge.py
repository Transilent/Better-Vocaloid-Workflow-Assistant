"""Local ACE Studio bridge. No shell, registry changes or implicit project saves.

Pitch simplification and batching adapted from reqiqiu111/ace-studio-ufdata-pitch-importer
(MIT, Copyright (c) 2026 Contributors, see THIRD_PARTY_NOTICES.md).
"""
from __future__ import annotations

from bisect import bisect_right
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from time import monotonic
from typing import Any

from vwa.app.i18n import tr
from vwa.app.vwa_io import resilient_tempdir
from vwa.formats.acep_adapter import UFDATA, _uf_curve

_LOG = logging.getLogger(__name__)


def find_cli():
    name = 'acestudio-cli.exe'
    override = os.getenv('ACE_STUDIO_CLI', '').strip().strip('"')
    if override:
        candidates = [Path(override)]
    else:
        candidates = [
            Path(os.getenv(key) or default) / 'ACE Studio' / name
            for key, default in (
                ('ProgramFiles', r'C:\Program Files'),
                ('ProgramFiles(x86)', r'C:\Program Files (x86)'),
                ('LOCALAPPDATA', ''),
            )
            if os.getenv(key) or default
        ]
        candidates.extend([
            Path(r'D:\Program Files\ACE Studio') / name,
            Path(r'D:\Program Files (x86)\ACE Studio') / name,
        ])
        for cmd in (name, 'acestudio-cli'):
            found = shutil.which(cmd)
            if found:
                candidates.append(Path(found))
    for path in candidates:
        if path.is_absolute() and path.name.casefold() == name and path.is_file():
            return path.resolve()
    raise FileNotFoundError(tr('未找到 acestudio-cli.exe。请安装支持桥接的 ACE Studio，或设置 ACE_STUDIO_CLI 后重启 VWA。'))


def _response(text):
    # Some CLI builds print a human-readable banner first.
    text = text.lstrip('\ufeff')
    offset = 0
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith('{'):
            try:
                obj = json.loads(text[offset:].lstrip('\ufeff'))
            except ValueError:
                offset += len(line)
                continue
            if isinstance(obj, dict) and obj and not obj.get('error') and not any(
                    obj.get(k) is False for k in ('ok', 'success')):
                return obj
            break
        offset += len(line)
    raise RuntimeError(tr('ACE Studio 返回失败或无法确认执行结果。'))


def _client(cancelled):
    exe = find_cli()

    def call(*args, probe=False):
        if cancelled():
            raise InterruptedError(tr('已取消发送。'))
        deadline = monotonic() + (120 if args and args[0] in ('import', 'app') else 45)
        with subprocess.Popen([str(exe), *args] + ([] if probe else ['--json']), cwd=exe.parent, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
            while True:
                try:
                    output, stderr = proc.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled() or monotonic() >= deadline:
                        # Only stop this CLI request. Never terminate the editor.
                        try:
                            proc.kill()
                        except OSError:
                            pass
                        try:
                            proc.wait(timeout=5)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                        if cancelled():
                            raise InterruptedError(tr('已取消发送。'))
                        raise TimeoutError(tr('ACE Studio 命令超时。'))
            if proc.returncode:
                raise RuntimeError(tr('ACE Studio 命令失败：{0}（退出码 {1}）', ' '.join(args[:2]), proc.returncode))
        if probe:
            return (output + stderr).decode('utf-8', errors='replace')
        return _response(output.decode('utf-8-sig', errors='replace'))
    def capabilities(pitch):
        operations = [('import', 'file', ('--track-index', '--with-tempo', '--with-time-signatures', '--pos')),
                      ('track', 'create', ('--type', '--name')),
                      ('clip', 'list', ('--track-index',)),
                      ('clip', 'note-content', ('--clip-uuid',))]
        if pitch:
            operations.append(('vocalpitch', 'write', ('--clip-uuid', '--points')))
        for group, action, flags in operations:
            help_text = call(group, action, '--help', probe=True)
            if not all(flag in help_text for flag in flags):
                raise RuntimeError(tr('ACE Studio 命令不兼容，未写入工程：{0}', group + ' ' + action))
    call.capabilities = capabilities
    call.exe = exe
    return call


def launch(cancelled):
    call = _client(cancelled)
    if call('app', 'status').get('state') != 'bridge-ready':
        state = call('app', 'launch', '--wait', '--timeout-seconds', '90')
        if state.get('state') != 'bridge-ready':
            raise RuntimeError(tr('请先在 ACE Studio 打开目标工程。'))


def _simplify_run_dp(run: list[tuple[int, float]], tolerance: float = 0.02, *, cancelled) -> list[tuple[int, float]]:
    """Iterative Douglas-Peucker simplification preserving exact endpoints within `tolerance` semitones."""
    n = len(run)
    if n <= 2 or tolerance <= 0.0:
        return [(t, round(v, 3)) for t, v in run]
    keep = [False] * n
    keep[0] = True
    keep[-1] = True
    # Bound worst-case work for sawtooth-shaped input. Shared endpoints
    # keep the same error tolerance on either side of a block boundary.
    stack = [(i, min(i + 1024, n - 1)) for i in range(0, n - 1, 1024)]
    for start, end in stack:
        keep[start] = keep[end] = True
    while stack:
        if cancelled():
            raise InterruptedError(tr('已取消发送。'))
        lo, hi = stack.pop()
        if hi <= lo + 1:
            continue
        x0, y0 = run[lo]
        x1, y1 = run[hi]
        dx = float(x1 - x0)
        dy = y1 - y0
        max_err = -1.0
        split_idx = -1
        for i in range(lo + 1, hi):
            xi, yi = run[i]
            if dx > 0.0:
                interp = y0 + dy * ((xi - x0) / dx)
            else:
                interp = y0
            err = abs(yi - interp)
            if err > max_err:
                max_err = err
                split_idx = i
        if max_err > tolerance and split_idx != -1:
            keep[split_idx] = True
            stack.append((lo, split_idx))
            stack.append((split_idx, hi))
    return [(run[i][0], round(run[i][1], 3)) for i in range(n) if keep[i]]


def _chunk_ace_points(points: list[list[Any]], *, max_points: int = 500) -> list[list[list[Any]]]:
    """Split ACE Studio vocalpitch points into bridge-safe chunks (<= max_points per RPC call)."""
    if not points:
        return []
    # Split into runs ending at [tick, None]
    segments: list[list[list[Any]]] = []
    cur: list[list[Any]] = []
    for pt in points:
        cur.append(pt)
        if pt[1] is None:
            segments.append(cur)
            cur = []
    if cur:
        segments.append(cur)

    chunks: list[list[list[Any]]] = []
    batch: list[list[Any]] = []
    for seg in segments:
        if len(seg) > max_points:
            if batch:
                chunks.append(batch)
                batch = []
            # Split long continuous segment with 1-point overlap; keep trailing gap marker on last slice
            has_gap = (seg[-1][1] is None)
            core = seg[:-1] if has_gap else seg
            step = max(2, max_points - 2)
            pos = 0
            while pos < len(core):
                end = min(len(core), pos + step)
                sub = list(core[pos:end])
                if end == len(core) and has_gap:
                    sub.append(seg[-1])
                chunks.append(sub)
                if end == len(core):
                    break
                pos = end - 1
            continue
        if batch and len(batch) + len(seg) > max_points:
            chunks.append(batch)
            batch = []
        batch.extend(seg)
    if batch:
        chunks.append(batch)
    return chunks



def _sanitized_uf_curve(track):
    """Validate UFData curve while clamping out-of-range numeric pitch values."""
    pitch = _uf_curve(track)
    if pitch is not None:
        return pitch
    raw = track.get('pitch')
    if not isinstance(raw, dict):
        return None
    ts, vs, absolute = raw.get('ticks'), raw.get('values'), raw.get('isAbsolute')
    if not isinstance(ts, list) or not isinstance(vs, list) or len(ts) != len(vs) or type(absolute) is not bool:
        return None
    clamped = []
    for val in vs:
        if val is None and absolute:
            clamped.append(None)
        elif type(val) in (int, float) and math.isfinite(val):
            clamped.append(max(-128.0, min(128.0, float(val))))
        else:
            clamped.append(None if absolute else 0.0)
    return _uf_curve({'pitch': {'ticks': ts, 'values': clamped, 'isAbsolute': absolute}})


def pitch_points(track, shift, duration, cancelled=lambda: False):
    """Keep UFData step holds, including the last held tick before a null.
    Resolve relative values at every note boundary, not just parameter changes.
    """
    pitch = _sanitized_uf_curve(track)
    if pitch is None:
        raise ValueError(tr('音高曲线无效，请检查 UFData。'))
    notes = sorted(track['notes'], key=lambda n: n['tickOn'])
    starts = [n['tickOn'] for n in notes]
    ticks = pitch['ticks']
    absolute = pitch['isAbsolute']
    result, run = [], []

    def finish(end):
        if run:
            result.extend([x, y] for x, y in _simplify_run_dp(run, cancelled=cancelled))
            if end < duration:
                result.append([end, None])
            run.clear()

    for i, (t, value) in enumerate(zip(ticks, pitch['values'])):
        if i % 1024 == 0 and cancelled():
            raise InterruptedError(tr('已取消发送。'))
        end = ticks[i+1] if i + 1 < len(ticks) else duration - shift
        a, b = max(t, -shift), min(end, duration - shift)
        if value is None or (absolute and round(value, 3) == 0):
            finish(max(0, min(duration, t + shift)))
            continue
        if b <= a:
            continue
        # Split sparse relative data at key changes before mapping to absolute.
        cuts = [] if absolute else starts[bisect_right(starts, a):bisect_right(starts, b - 1)]
        for left, right in zip([a, *cuts], [*cuts, b]):
            if right <= left:
                continue
            key = notes[max(0, bisect_right(starts, left) - 1)]['key']
            semi = value if absolute else key + value
            if not math.isfinite(semi):
                finish(max(0, min(duration, left + shift)))
                continue
            if semi <= 0.0 or semi > 127.0:
                semi = max(0.001, min(127.0, semi))
            run.append((left + shift, semi))
            # Dense measured samples are interpolated in ACE. Explicitly
            # hold sparse values and sustain through the last tick before a gap.
            next_value = pitch['values'][i + 1] if i + 1 < len(ticks) else None
            gap = next_value is None or (absolute and round(next_value, 3) == 0)
            if right > left + 1 and (gap or right != end or right - left > 12 or not absolute):
                run.append((right + shift - 1, semi))
    finish(duration)
    return result


def _ready(call):
    state = call('app', 'status')
    if state.get('state') != 'bridge-ready':
        raise RuntimeError(tr('请先在 ACE Studio 打开目标工程。'))
    # Exclude mutable projectName (ACE Studio appends '*' on unsaved edits) from identity checks.
    return tuple(state.get(k) for k in ('pid', 'projectUuid', 'projectPath'))


def _trim_note_overlaps(notes):
    """Auto-trim overlapping notes in-place so monophonic ACE import succeeds cleanly."""
    ordered = sorted(notes, key=lambda n: (n['tickOn'], n['tickOff']))
    cleaned = []
    for note in ordered:
        if cleaned and cleaned[-1]['tickOff'] > note['tickOn']:
            if note['tickOn'] > cleaned[-1]['tickOn']:
                cleaned[-1]['tickOff'] = note['tickOn']
            else:
                continue
        if note['tickOff'] > note['tickOn']:
            cleaned.append(note)
    return cleaned


def prepare(source, selected, keep_pitch, lyric_mode, cancelled, progress, *, call=None):
    """Freeze the exact selected notes and curves before asking for confirmation."""
    from vwa.formats.project_convert_service import convert_project_file

    call = call or _client(cancelled)
    status = call('app', 'status')
    if status.get('state') != 'bridge-ready':
        raise RuntimeError(tr('请先在 ACE Studio 打开目标工程。'))
    identity = tuple(status.get(k) for k in ('pid', 'projectUuid', 'projectPath'))
    project_name = status.get('projectName') or ''
    source = Path(source)
    chosen = sorted(set(selected))
    if not chosen:
        raise ValueError(tr('请先选择人声轨。'))
    progress(tr('正在准备 ACE Studio 导入数据…'))
    with resilient_tempdir(prefix='vwa-ace-preview-') as folder:
        direct = source.suffix.lower() == '.ufdata'
        if not direct:
            result = convert_project_file(source, 'ufdata', folder, {
                'include_instrumental': False, 'selected_tracks': chosen,
                'pitch_mode': 'keep' if keep_pitch else 'strip', 'lyric_mode': lyric_mode,
                'split_tracks': False,
            }, cancel=cancelled)
            source = Path(result['outputs'][0]['path'])
        doc = UFDATA.read(source.read_bytes())
        UFDATA.Layout(doc)
    project = doc['project']
    tracks = project['tracks']
    if direct:
        tracks = [tracks[i] for i in chosen if 0 <= i < len(tracks)]
    if (doc.get('formatVersion') != 1 or len(tracks) != len(chosen)
            or not all(t.get('notes') for t in tracks)):
        raise ValueError(tr('所选轨道为空或 UFData 版本不兼容。'))
    voiced = 0
    for track in tracks:
        if not keep_pitch:
            track['pitch'] = None
        curve = _sanitized_uf_curve(track)
        if curve is None:
            raise ValueError(tr('音高曲线无效，请检查 UFData。'))
        notes = _trim_note_overlaps(track['notes'])
        if not notes:
            raise ValueError(tr('所选轨道没有有效音符。'))
        track['notes'] = notes
        if _has_pitch(track):
            # Validate relative ranges and sparse holds before any host mutation.
            upper = max(notes[-1]['tickOff'], curve['ticks'][-1] + 1)
            if not pitch_points(track, 0, upper, cancelled):
                raise ValueError(tr('音高曲线无效，请检查 UFData。'))
            voiced += 1
    if hasattr(call, 'capabilities'):
        call.capabilities(bool(voiced))
    project['tracks'] = tracks
    return {'doc': doc, 'identity': identity, 'projectName': project_name, 'voiced': voiced, 'exe': getattr(call, 'exe', None)}


def _has_pitch(track):
    curve = track.get('pitch') or {}
    return any(v is not None and (round(v, 3) != 0 or not curve['isAbsolute']) for v in curve.get('values', []))


def _clip_list(call, index):
    clips = call('clip', 'list', '--track-index', str(index)).get('clips')
    if not isinstance(clips, list):
        raise RuntimeError(tr('无法核实新建的 ACE 人声轨。'))
    return clips


def _geometry(call, clip, track):
    uid = clip.get('clipUuid') or clip.get('uuid')
    if not isinstance(uid, str) or not uid or clip.get('clipType') != 'sing':
        raise RuntimeError(tr('无法核实新建的 ACE 人声轨。'))
    actual = call('clip', 'note-content', '--clip-uuid', uid).get('notes')
    expected = sorted((n['tickOn'], n['key'], n['tickOff'] - n['tickOn']) for n in track['notes'])
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise RuntimeError(tr('ACE 片段的音符数量、位置或音高与源工程不符。'))
    try:
        rows = sorted(
            (round(n['pos']), n['pitch'], n.get('dur', n.get('duration')))
            for n in actual
            if isinstance(n, dict) and isinstance(n.get('pos'), (int, float)) and isinstance(n.get('pitch'), (int, float))
        )
    except (TypeError, ValueError) as exc:
        raise RuntimeError(tr('ACE 片段的音符数量、位置或音高与源工程不符。')) from exc
    if len(rows) != len(expected):
        raise RuntimeError(tr('ACE 片段的音符数量、位置或音高与源工程不符。'))
    shift = rows[0][0] - expected[0][0]
    tick_drift = 0
    for (pos, key, dur), (start, pitch, length) in zip(rows, expected):
        pos_diff = abs(pos - (start + shift))
        dur_diff = abs(round(dur) - length) if dur is not None else 0
        if pos_diff > 2 or key != pitch or dur_diff > 2:
            raise RuntimeError(tr('ACE 片段的音符数量、位置或音高与源工程不符。'))
        tick_drift = max(tick_drift, pos_diff, dur_diff)
    if tick_drift:
        _LOG.warning('ACE clip %s note geometry drifted by %d ticks (within ±2 tick tolerance).', uid, tick_drift)
    geometry = clip.get('geometry') or {}
    duration = geometry.get('clipDur') or geometry.get('dur') or clip.get('clipDur') or clip.get('dur')
    if not duration and 'clipEnd' in clip and 'clipBegin' in clip:
        duration = clip['clipEnd'] - clip['clipBegin']
    if not duration or duration <= 0 or geometry.get('clipPos', 0) != 0:
        raise RuntimeError(tr('无法核实 ACE 片段的起点和长度。'))
    return uid, shift, round(duration)


def send(plan, *, tempo=False, meter=False, position='', cancelled, progress, call=None):
    """Write only to a new empty Sing track, never to an inferred adjacent track."""
    call = call or _client(cancelled)
    if plan.get('exe') != getattr(call, 'exe', None):
        raise RuntimeError(tr('ACE 工程已切换，请重新确认。'))
    doc = plan['doc']
    tracks = doc['project']['tracks']
    position = position.strip()
    if position and not re.fullmatch(r'[1-9][0-9]{0,5}\.[1-9][0-9]?\.[0-9]{1,5}', position):
        raise ValueError(tr('位置请使用小节.拍.刻度，例如 4.1.0。'))
    touched = False
    completed, batches, points = [], 0, 0
    try:
        with resilient_tempdir(prefix='vwa-ace-send-') as folder:
            for i, track in enumerate(tracks):
                if cancelled():
                    raise InterruptedError(tr('已取消发送。'))
                if _ready(call) != plan['identity']:
                    raise RuntimeError(tr('ACE 工程已切换，请重新确认。'))
                progress(tr('正在导入人声轨 {0}/{1}', i + 1, len(tracks)))
                # Only exchange notes/timing through the host importer. Pitch
                # is authored once, through vocalpitch, after identity checks.
                single = {**doc, 'project': {**doc['project'], 'tracks': [{**track, 'pitch': None}]}}
                path = folder / f'voice-{i}.ufdata'
                path.write_text(json.dumps(single, ensure_ascii=False, allow_nan=False), encoding='utf-8')
                name = str(track.get('name') or f'VWA {i+1}').strip() or f'VWA {i+1}'
                if name.startswith('-'):
                    name = f'VWA {name}'
                touched = True
                created = call('track', 'create', '--type', 'sing', '--name', name)
                idx = created.get('trackIndex')
                if type(idx) is not int or idx < 0 or _clip_list(call, idx):
                    raise RuntimeError(tr('无法核实新建的 ACE 人声轨。'))
                args = ['import', 'file', '--path', str(path), '--track-index', str(idx),
                        '--with-tempo', str(bool(tempo and not i)).lower(),
                        '--with-time-signatures', str(bool(meter and not i)).lower()]
                if position or len(tracks) > 1:
                    # Multiple independent imports must not follow a moving playhead.
                    args.extend(['--pos', position or '1.1.0'])
                if _ready(call) != plan['identity']:
                    raise RuntimeError(tr('ACE 工程已切换，请重新确认。'))
                imported = call(*args)
                clips = _clip_list(call, idx)
                if len(clips) != 1:
                    raise RuntimeError(tr('无法核实新建的 ACE 人声轨。'))
                clip = clips[0]
                reported = imported.get('clips') or ([imported] if imported.get('clipUuid') else [])
                uid = clip.get('clipUuid') or clip.get('uuid')
                if reported:
                    if len(reported) != 1 or (reported[0].get('clipUuid') or reported[0].get('uuid')) != uid:
                        raise RuntimeError(tr('无法核实新建的 ACE 人声轨。'))
                    clip = {**reported[0], **clip}
                if uid in completed or _ready(call) != plan['identity']:
                    raise RuntimeError(tr('ACE 工程已切换，请重新确认。'))
                uid, shift, duration = _geometry(call, clip, track)
                anchors = pitch_points(track, shift, duration, cancelled)
                if not anchors and _has_pitch(track):
                    raise RuntimeError(tr('音高线与目标片段没有交集。'))
                chunks = _chunk_ace_points(anchors)
                for j, chunk in enumerate(chunks):
                    if cancelled():
                        raise InterruptedError(tr('已取消发送。'))
                    progress(tr('人声轨 {0}/{1} · 音高批次 {2}/{3}', i+1, len(tracks), j+1, len(chunks)))
                    payload = folder / f'points-{i}-{j}.json'
                    payload.write_text(json.dumps(chunk, allow_nan=False, separators=(',', ':')), encoding='utf-8')
                    reply = call('vocalpitch', 'write', '--clip-uuid', uid, '--points', '@' + str(payload))
                    written = reply.get('pointsWritten')
                    if (reply.get('ok') is False or reply.get('success') is False or reply.get('error')
                            or (written is None and reply.get('ok') is not True and reply.get('success') is not True
                                and reply.get('clipUuid') != uid)):
                        raise RuntimeError(tr('ACE Studio 返回失败或无法确认执行结果。'))
                    counts = (len(chunk), sum(y is not None for _, y in chunk))
                    if (reply.get('clipUuid', uid) != uid or
                            (written is not None and (type(written) is not int or written not in counts))):
                        raise RuntimeError(tr('ACE Studio 返回失败或无法确认执行结果。'))
                    batches += 1
                points += sum(v is not None for _, v in anchors)
                completed.append(uid)
        return {'clips': completed, 'batches': batches, 'points': points}
    except Exception as exc:
        if not touched:
            raise
        msg = tr('已完成 {0}/{1} 轨，已提交 {2} 批音高。ACE 中可能有部分结果，请检查并按需撤销后再试。', len(completed), len(tracks), batches)
        kind = InterruptedError if isinstance(exc, InterruptedError) else RuntimeError
        raise kind(f'{exc}\n{msg}') from exc
