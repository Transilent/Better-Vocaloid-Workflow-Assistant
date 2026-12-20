"""Offline take retrieval and sample-aligned, non-destructive crossfades."""
from dataclasses import replace
from io import BytesIO

import numpy as np
import soundfile as sf
import soxr

from vwa.app.vwa_io import atomic_write_bytes
from vwa.chorus.chorus_cache import _cache_root
from vwa.chorus.chorus_project import Edit
from vwa.chorus.chorus_restoration import plateaus


class SilentCandidate(ValueError):
    """A valid recording that is silent at this proposed placement."""


def signature(audio, rate):
    """10 ms grid of log band envelopes and spectral motion, independent of recording gain."""
    from scipy.ndimage import gaussian_filter1d
    x = audio.mean(axis=1, dtype=np.float64)
    if rate != 12000:
        x = soxr.resample(x, rate, 12000)
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(x, 240), 480)[::120]
    bands = np.array([3, 6, 9, 13, 18, 25, 35, 50, 73, 108, 161, 235])
    feature = []
    window = np.hanning(480)
    for start in range(0, len(frames), 2048):
        spec = abs(np.fft.rfft(frames[start:start + 2048] * window, axis=1)) ** 2
        feature.append(np.add.reduceat(spec, bands, axis=1)[:, :-1])
    energy = np.vstack(feature)
    env = np.log(energy + max(1.e-10, np.percentile(energy, 98) * .00035))
    env = gaussian_filter1d(env, 2., axis=0)
    shape = env - env.mean(axis=1, keepdims=True)
    return np.column_stack((env * .52, shape, (env - gaussian_filter1d(env, 9., axis=0)) * .84)).astype('f')


def fingerprint_take(take, check):
    root = _cache_root()
    path = root / 'takes' / (take.sha + '-bands1.npy') if root else None
    take.check_source()
    if path and path.is_file():
        try:
            data = np.load(path, allow_pickle=False)
            if data.ndim == 2 and data.shape[1] == 33 and np.isfinite(data).all():
                return data
        except (OSError, ValueError, EOFError):
            path.unlink(missing_ok=True)
    check()
    audio, rate = sf.read(take.path, dtype='float32', always_2d=True)
    take.check_source()
    data = signature(audio, rate)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = BytesIO()
        np.save(stream, data, allow_pickle=False)
        atomic_write_bytes(path, stream.getvalue())
    return data


def _similarity(query, library):
    """Pearson correlation with per-band DC removal over sliding windows."""
    from scipy.signal import oaconvolve
    n = len(query)
    q = query.astype(float) - query.mean(axis=0, dtype=float)
    x = library.astype(float)
    dots = oaconvolve(x, q[::-1], mode='valid', axes=0).sum(axis=1)
    def moving(v):
        total = np.vstack([np.zeros((1, v.shape[1])), np.cumsum(v, axis=0)])
        return total[n:] - total[:-n]
    energy = np.maximum(0, (moving(x * x) - moving(x) ** 2 / n).sum(axis=1))
    return dots / np.sqrt(np.maximum(1e-10, energy * np.sum(q * q)))


def rank_takes(reference, rate, takes, check, limit=5, *, context=None):
    """Return acoustic matches only. The caller decides whether to apply any of them."""
    query = signature(reference, rate)
    empty = np.max(abs(reference), initial=0.) < 1e-6
    if len(query) < 16 or (empty and (context is None or np.max(abs(context), initial=0.) < 1e-6)):
        raise ValueError('请选择至少 150 毫秒的有效人声。')
    extended = signature(context, rate) if context is not None and len(context) > len(reference) + rate * .5 else None
    rows = []
    for take in takes:
        check()
        lib = fingerprint_take(take, check)
        if len(lib) < len(query) or take.duration < len(reference) / rate:
            continue
        if empty and (extended is None or len(lib) < len(extended)):
            continue
        score = _similarity(query, lib)
        j = int(np.argmax(score))
        context_score = None
        if extended is not None and len(lib) >= len(extended):
            longer = _similarity(extended, lib)
            if empty:
                score = longer
                j = int(np.argmax(score))
                context_score = float(longer[j])
            else:
                combined = .45 * score[:len(longer)] + .55 * longer
                best = int(np.argmax(combined))
                if combined[best] >= .64 * score[j]:
                    j = best
                    context_score = float(longer[j])
        src = min(j / 100., take.duration - len(reference) / rate)
        rows.append(dict(take=take.id, name=take.name, source_start=src,
                         similarity=round(float(score[j]), 5), context_similarity=context_score))
    def priority(row):
        if extended is None:
            return row['similarity']
        if row['context_similarity'] is None:
            return .64 * row['similarity']
        return .45 * row['similarity'] + .55 * row['context_similarity']
    return sorted(rows, key=priority, reverse=True)[:limit]


def _edge(x, y, rate, search, scale, skip):
    """Search inward only. Prefer shared low energy, then matched periodic phase."""
    if skip:
        return 0, 0, 0.
    best = None
    for ms in (12, 24, 42, 68, 96):
        n = min(round(ms * rate / 1000), len(x) // 3)
        for i in range(0, min(search + 1, len(x) // 3 - n + 1), max(1, round(.002 * rate))):
            a, b = x[i:i + n], y[i:i + n]
            ea, eb = np.mean(a * a), np.mean(b * b)
            corr = np.mean(a * b) / np.sqrt(max(1.e-18, ea * eb))
            loud = np.sqrt((ea + eb) * .5) / scale
            unequal = abs(ea - eb) / max(1e-12, ea + eb)
            risk = loud * (1. - .77 * corr + .42 * unequal)
            cost = risk + .20 * i / max(1, search) + .085 * abs(np.log(ms / 42))
            if best is None or cost < best[0]:
                best = (cost, i, n, float(risk))
    return best[1:]


def plan_take(track, take, dry, alt, rate, start, end, source_start, *, search_ms=70,
              gain_db=None, refine=True):
    """All time arguments in seconds. Source start corresponds to the requested left edge."""
    from scipy.signal import correlate
    if track.role != 'vocal' or take.role != 'take' or track.id == take.id:
        raise ValueError('请选择人声轨和不同的备选录音。')
    origin = round(track.offset * rate)
    a, b = round(start * rate) - origin, round(end * rate) - origin
    k = round(source_start * rate)
    n = b - a
    if a < 0 or b > len(dry) or n < .035 * rate or k < 0 or k + n > len(alt) + 1:
        raise ValueError('备选录音没有覆盖选区，或选区短于 35 毫秒。')
    k = min(k, len(alt) - n)
    if k < 0:
        raise ValueError('备选录音过短。')
    x = dry[a:b].mean(axis=1, dtype=float)
    margin = round(.009 * rate) if refine else 0
    left, right = max(0, k - margin), min(len(alt), k + n + margin)
    raw = alt[left:right].mean(axis=1, dtype=float)
    if margin:
        # Identical performances can be aligned to a single sample. For other takes,
        # seek phase agreement only near the two transitions, not over the whole note.
        edge = np.minimum(np.arange(n), np.arange(n)[::-1])
        w = .05 + np.exp(-edge / (.036 * rate))
        num = correlate(raw, x * w, mode='valid', method='fft')
        den = correlate(raw * raw, w, mode='valid', method='fft')
        score = num / np.sqrt(np.maximum(den * np.dot(x * w, x), 1.e-18))
        delta = np.arange(len(score)) + left - k
        k += int(delta[np.argmax(score - .055 * (delta / margin) ** 2)])
    y = raw[k - left:k - left + n]
    def active(z):
        hop = round(.012 * rate)
        p = np.mean(z[:len(z) // hop * hop].reshape(-1, hop) ** 2, axis=1)
        return max(1e-7, np.sqrt(np.percentile(p, 80)))
    scale, alt_level = active(x), active(y)
    if alt_level < 1e-6:
        raise SilentCandidate('候选区间没有有效录音。')
    empty_reference = scale < 1.e-6
    if gain_db is None:
        # A hole in the lead or an unusually weak rejected syllable should
        # not set the level of a newly restored word.
        if n < 1.5 * rate:
            margin = round(1.5 * rate)
            around = dry[max(0, a - margin):min(len(dry), b + margin)].mean(axis=1, dtype=float)
            reference = active(around)
            if scale < .46 * reference:
                scale = reference * .72
        gain_db = float(np.clip(20 * np.log10(scale / alt_level), -12., 12.)) if scale > 1e-6 else 0.
        gain_db = min(gain_db, max(-12., float(20 * np.log10(.96 / max(1.e-7, abs(y).max())))))
    search = round(np.clip(search_ms, 0., 400.) * rate / 1000)
    z = y * 10 ** (gain_db / 20.)
    l, fi, r1 = _edge(x, z, rate, search, scale, a == 0)
    r, fo, r2 = _edge(x[::-1], z[::-1], rate, search, scale, b == len(dry))
    edit = Edit(track.id, 'take', (origin + a + l) / rate, (origin + b - r) / rate, gain_db,
                source=take.id, manual=True, basis='comp', source_start=(k + l) / rate,
                fade_in=fi / rate, fade_out=fo / rate)
    # Mark near-silent or incomplete alternatives relative to adjacent lead level.
    hop = round(.01 * rate)
    level = np.mean(z[:n // hop * hop].reshape(-1, hop) ** 2, axis=1)
    coverage = float(np.mean(level > (.095 * scale) ** 2))
    damage = np.flatnonzero(plateaus(y))
    groups = np.split(damage, np.where(np.diff(damage) > .035 * rate)[0] + 1)
    damaged = [[round(start + int(part[0]) / rate, 6), round(start + (int(part[-1]) + 1) / rate, 6)]
               for part in groups if len(part)]
    return edit, dict(start=edit.start, end=edit.end, source_start=edit.source_start, gain_db=gain_db,
                      coverage=round(coverage, 3), empty_reference=bool(empty_reference),
                      fade_ms=[round(1000 * fi / rate, 2), round(1000 * fo / rate, 2)],
                      edge_risk=[round(r1, 3), round(r2, 3)], clipped_samples=len(damage), clipped_windows=damaged[:8])


def apply_take(project, track, edit, *, clear_pitch=True):
    from vwa.chorus.chorus_gain import clear_syllables
    a, b = edit.start, edit.end
    changed = project.replace_region(track.id, 'take', a, b, (edit,))
    changed = changed.replace_region(track.id, 'repair', a, b, ())
    span = (a - track.offset, b - track.offset)
    if clear_pitch:
        changed = changed.replace_region(track.id, 'pitch', *span, ())
        changed = replace(changed, note_edits=tuple(e for e in changed.note_edits if
                          e.track != track.id or e.end <= span[0] or e.start >= span[1]))
    return clear_syllables(changed, track.id, (span,))


def blend_take(dst, src, rate, edit, *, join=False):
    """Equal gain for correlated audio, bounded power compensation otherwise."""
    new = np.broadcast_to(src, dst.shape) * np.float32(10. ** (edit.value / 20.))
    edges = ((False, 0.),) if join else ((False, edit.fade_in), (True, edit.fade_out))
    for reverse, seconds in edges:
        count = len(dst) if join else min(round(seconds * rate), len(dst) // 2)
        if count <= 0:
            continue
        step = -1 if reverse else 1
        a, b = dst[::step][:count], new[::step][:count]
        rho = np.sum(a * b, dtype=float) / max(1e-14, np.linalg.norm(a) * np.linalg.norm(b))
        w = np.sin(np.linspace(0., np.pi / 2, count))[:, None] ** 2
        norm = np.sqrt(np.maximum(.46, 1. - 2. * (1. - np.clip(rho, -.2, 1.)) * w * (1. - w)))
        b[:] = (a * (1. - w) + b * w) / norm
    dst[:] = new
