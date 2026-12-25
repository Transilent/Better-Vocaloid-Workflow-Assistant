"""Conservative relative timbre cues, not a voicebank's inverse synthesis model."""
import math
from vwa.analysis.transcription_quality import load_job_phonemes as load_job_phonemes
from vwa.analysis.transcription_quality import phoneme_purification
from vwa.tuning.tuning_expression_helpers import TIMBRE_CONTROL_NAMES, control_limits, neutral_values

ALGORITHM_VERSION = 10
FEATURE_EXTRACTION_VERSION = 1  # Bump when acoustic feature extraction behavior changes.
_FRAME_PERIOD_MS = 10.
_SPECTRAL_CUE_SCHEMA = 2
PARAMETERS = TIMBRE_CONTROL_NAMES
_AVAILABLE_CONTROLS = (*PARAMETERS, 'mouthOpening')
NEUTRAL = neutral_values(_AVAILABLE_CONTROLS)
_CONTROL_LIMITS = control_limits(_AVAILABLE_CONTROLS)
CHANNEL_MODES = ('standard', 'sv-extra', 'sv-isolated')


def settings(options):
    chosen = []
    for name in PARAMETERS:
        value = options.get('reference_' + name, False)
        if type(value) is not bool:
            raise ValueError('参考音色参数的开关需要为布尔值。')
        if value:
            chosen.append(name)
    return tuple(chosen)


def select_channels(block, mode='standard'):
    """SV extra channels are interleaved: main-L, asp-L, main-R, asp-R."""
    if mode=='standard':
        if block.shape[1] not in (1,2):raise ValueError('普通人声需要单／双声道；请明确选择 SV 气声输出方式。')
        return block
    if mode not in ('sv-extra','sv-isolated') or block.shape[1] not in (2,4):
        raise ValueError('追加／隔离气声模式需要 2 或 4 声道的 SV 分轨文件。')
    main=block[:,::2]
    return main if mode=='sv-extra' else main+block[:,1::2]


def _score_pitch(times, notes):
    import numpy as np
    from vwa.analysis.vocal_analyzer import expression_note_spans

    expected = np.full(len(times), np.nan)
    owner = np.full(len(times), -1, dtype=int)
    spans = list(expression_note_spans([(a, b) for a, b, _ in notes]))
    for index, before, _, _, after in spans:
        left, right = np.searchsorted(times, [before, after])
        expected[left:right] = notes[index][2]
        owner[left:right] = index
    for index, _, start, end, _ in spans:
        left, right = np.searchsorted(times, [start, end])
        expected[left:right] = notes[index][2]
        owner[left:right] = index
    return expected, owner


def _pitch_gate(f0, expected, owner):
    import numpy as np

    midi = 69 + 12 * np.log2(np.maximum(f0, 1e-9) / 440)
    valid = (f0 >= 65) & (f0 <= 1400) & (abs(midi - expected) <= 5.)
    # Split on discontinuities within a written note, then reject short islands.
    # Written note changes can contain a genuine instantaneous register jump.
    step = np.diff(midi)
    connected = valid[1:] & valid[:-1] & (owner[1:] == owner[:-1])
    consistent = connected[1:] & connected[:-1] & (abs(np.diff(step)) <= .85)
    moving = np.r_[False, consistent] | np.r_[consistent, False] if len(step) else connected
    jumps = connected & (abs(step) > 1.6) & ~moving
    breaks = np.flatnonzero(np.r_[True, (valid[1:] != valid[:-1]) | jumps, True])
    for left, right in zip(breaks[:-1], breaks[1:]):
        if right - left < 3:
            valid[left:right] = False
    return midi, valid


def _dio_pitch(pw, x, f0, local, expected, rate):
    import numpy as np

    midi = 69 + 12 * np.log2(np.maximum(f0, 1e-9) / 440)
    difference = expected - midi
    near_octave = (f0 > 0) & (abs(abs(difference) - 12) < 1.4)
    for index in np.flatnonzero(near_octave):
        proposal = f0[index] * (2. if difference[index] > 0 else .5)
        center = round(local[index] * rate)
        block = x[max(0, center - rate // 40):center + rate // 40]

        def correlation(hz):
            lag = round(rate / hz)
            first, second = block[:-lag], block[lag:]
            norm = np.linalg.norm(first) * np.linalg.norm(second)
            return float(first @ second) / max(norm, 1e-20)

        # A score octave alone cannot justify folding a different singer.
        observed = correlation(proposal)
        if observed > .8 and (proposal > f0[index] or observed > correlation(f0[index]) + .1):
            f0[index] = proposal
    return pw.stonemask(x, np.ascontiguousarray(f0), local, rate)


def _rmvpe_hz(pitch):
    import numpy as np

    if pitch is None or not math.isclose(pitch.time_step_seconds, .01, abs_tol=1e-6):
        return None
    midi = np.asarray(pitch.midi_pitch, dtype=np.float64)
    voiced = np.asarray(pitch.voiced_mask, dtype=bool)
    if midi.ndim != 1 or midi.shape != voiced.shape:
        return None
    usable = voiced & np.isfinite(midi) & (midi > 0) & (midi < 128)
    return np.where(usable, 440 * np.exp2((np.where(usable, midi, 69) - 69) / 12), 0.) if usable.any() else None


def _formant_gain(windows, frequencies, f0, rate):
    """Estimate vocal-tract resonances with pre-emphasized, low-order LPC."""
    import numpy as np
    from scipy.linalg import solve_toeplitz

    # A 12 kHz envelope covers the useful formants with a compact LPC model.
    # Pair averaging supplies a short anti-alias filter for this estimate.
    reduced = (windows[:, ::2] + windows[:, 1::2]) * .5
    reduced[:, 1:] -= .96 * reduced[:, :-1]
    order = 12
    nfft = 2 * reduced.shape[1]
    spectrum = np.fft.rfft(reduced, n=nfft)
    correlations = np.fft.irfft(abs(spectrum) ** 2, n=nfft)[:, :order + 1]
    gain = np.zeros_like(frequencies)
    closure_correction = np.zeros(len(windows))
    for index in np.flatnonzero((f0 > 0) & (correlations[:, 0] > 1e-12)):
        lags = correlations[index]
        lags /= lags[0]
        lags[0] += .0003
        poles = np.roots(np.r_[1., solve_toeplitz(lags[:-1], -lags[1:], check_finite=False)])
        poles = poles[poles.imag > 0]
        centers = np.angle(poles) * rate / (4 * np.pi)
        bandwidths = -np.log(abs(poles)) * rate / (2 * np.pi)
        formants = ((centers > np.maximum(270., 1.25 * f0[index])) & (centers < 5000.)
                    & (bandwidths < 700.))
        radii = np.exp(-np.maximum(bandwidths[formants], 90.) * 2 * np.pi / rate)
        poles = radii * np.exp(1j * np.angle(poles[formants]))
        evaluation = np.exp(-4j * np.pi * frequencies[index, :, None] / rate)
        response = abs((1 - poles * evaluation) * (1 - poles.conj() * evaluation))
        resonance_db = -20 * np.log10(np.maximum(response, 1e-8))
        gain[index] = resonance_db.sum(axis=1)
        # A formant sampled by just H1 and H2 is poorly localized. Downweight
        # its correction to avoid explaining a real H2 change as pole motion.
        proximity = np.clip((centers[formants] / f0[index] - 2.) / .7, 0., 1.)
        closure_correction[index] = (resonance_db[0] - resonance_db[1]) @ (.5 + .5 * proximity)
    return gain, closure_correction


def _glottal_cues(x, local, f0, rate):
    """Measure inverse-filtered harmonic tilt, H1*-H2*, and cepstral prominence."""
    import numpy as np

    half = round(.025 * rate)
    centers = np.rint(local * rate).astype(int)
    windows = np.pad(x, half)[centers[:, None] + np.arange(2 * half)]
    frames = windows * np.hanning(2 * half)
    nfft = 1 << (2 * half - 1).bit_length()
    power = abs(np.fft.rfft(frames, n=nfft)) ** 2
    cepstrum = np.fft.irfft(10. * np.log10(np.maximum(power, 1e-12)), n=nfft)
    quefrency = np.arange(round(.0017 * rate), round(.017 * rate))
    centered = quefrency - quefrency.mean()
    background = cepstrum[:, quefrency]
    slope = background @ centered / (centered @ centered)
    residual = background - background.mean(axis=1, keepdims=True) - slope[:, None] * centered
    period = rate / np.maximum(f0, 1.)
    search = (f0[:, None] == 0) | (abs(quefrency - period[:, None]) <= .12 * period[:, None])
    cpp = np.max(np.where(search, residual, 0.), axis=1)
    harmonics = f0[:, None] * np.arange(1, 9)
    bins = np.rint(harmonics * nfft / rate).astype(int)
    neighborhood = np.clip(bins[:, :, None] + np.arange(-1, 2), 0, power.shape[1] - 1)
    peaks = np.max(power[np.arange(len(local))[:, None, None], neighborhood], axis=2)
    peak_floor = np.maximum(peaks.max(axis=1, keepdims=True) * 1e-5, 1e-12)
    raw_db = 10 * np.log10(np.maximum(peaks, peak_floor))
    formants, closure_correction = _formant_gain(frames, harmonics, f0, rate)
    compensated = raw_db - formants
    h1_h2 = np.clip(raw_db[:, 0] - raw_db[:, 1] - closure_correction, -30., 30.)
    # A two-band slope still works for spectra with only a few resolved harmonics.
    harmonic_power = 10 ** ((compensated - compensated.max(axis=1, keepdims=True)) / 10)
    tilt = 10 * np.log10(harmonic_power[:, 2:].mean(axis=1) / harmonic_power[:, :2].mean(axis=1))
    resolved = (peaks[:, 2:] > 4 * peak_floor) & (harmonics[:, 2:] < rate / 2)
    octave = np.log2(np.arange(3, 9))
    center = (resolved @ octave) / np.maximum(1, resolved.sum(axis=1))
    deviation = (octave - center[:, None]) * resolved
    regression = (deviation * compensated[:, 2:]).sum(axis=1) / np.maximum(1e-8, (deviation ** 2).sum(axis=1))
    tilt = np.where(resolved.sum(axis=1) >= 4, .7 * tilt + .3 * regression, tilt)
    # H2 must be resolved above the FFT floor before it can describe closure.
    h1_h2 = np.where(peaks[:, 1] > 4 * peak_floor[:, 0], h1_h2, 0.)
    return tilt, h1_h2, cpp, np.mean(windows ** 2, axis=1)


def _wet_breath_confidence(audio, local, level, rate):
    """Discount breath where the stereo filter removed diffuse energy."""
    import numpy as np

    centered = audio - audio.mean(axis=0)
    energy = np.r_[0., np.cumsum(np.mean(centered ** 2, axis=1))]
    centers = np.rint(local * rate).astype(int)
    half = round(.025 * rate)
    left = np.clip(centers - half, 0, len(audio))
    right = np.clip(centers + half, 0, len(audio))
    raw_db = 10 * np.log10(np.maximum((energy[right] - energy[left]) / (2 * half), 1e-24))
    return np.clip((level - raw_db + 12.) / 8., 0., 1.)


def feature_frames(path, notes, cancel=lambda: None, *, channel_mode='standard', rmvpe_pitch=None):
    """Analyze 8 s blocks at 24 kHz, with an optional full-length RMVPE PitchResult."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    from vwa.analysis.expression_component import load
    from vwa.analysis.vocal_analyzer import cached_rmvpe_pitch, expression_signal

    pw = load()
    notes = list(notes)
    if rmvpe_pitch is None and channel_mode == 'standard':
        rmvpe_pitch = cached_rmvpe_pitch(path, cancel)
    rmvpe = _rmvpe_hz(rmvpe_pitch)
    collected = []
    diagnostics = []
    wetness = []
    dereverb_applied = False
    with sf.SoundFile(str(path)) as audio:
        rate, length = audio.samplerate, audio.frames
        if rate < 8000 or not length:
            raise ValueError('参考人声音频需要至少 8 kHz 采样率和有效采样。')
        hop = _FRAME_PERIOD_MS / 1000
        for first in range(0, length, 8 * rate):
            cancel()
            left, right = max(0, first - rate // 5), min(length, first + 8 * rate + rate // 5)
            audio.seek(left)
            block = audio.read(right - left, dtype='float64', always_2d=True)
            if len(block) != right - left or not np.isfinite(block).all():
                raise ValueError('参考人声音频包含无效采样或文件不完整。')
            block = select_channels(block, channel_mode)
            wet_reference = None
            if channel_mode == 'standard':
                signal, side_mid_db, dereverb = expression_signal(block, rate)
                if dereverb:
                    wet_reference = block
                block = signal
                wetness.append(side_mid_db)
                dereverb_applied |= dereverb
            else:
                block -= block.mean(axis=0)
            # Strongest-channel analysis avoids destroying opposite-polarity stereo.
            x = block[:, int(np.argmax(np.mean(block * block, axis=0)))]
            divisor = math.gcd(rate, 24000)
            x = np.ascontiguousarray(resample_poly(x, 24000 // divisor, rate // divisor), dtype=np.float64)
            peak = float(np.max(abs(x), initial=0))
            if peak > 0:
                x /= peak  # Spectral ratios are independent of recording gain.
            if len(x) < 4800:
                x = np.pad(x, (0, 4800 - len(x)))
            if rmvpe is None:
                f0, local = pw.dio(x, 24000, f0_floor=65, f0_ceil=1400, frame_period=_FRAME_PERIOD_MS)
            else:
                local = np.arange(len(x) // round(24000 * hop) + 1) * hop
                index = np.rint((local + left / rate) / hop).astype(int)
                f0 = np.zeros(len(local))
                available = index < len(rmvpe)
                f0[available] = rmvpe[index[available]]
            absolute = np.round(np.rint((local + left / rate) / hop) * hop, 6)
            expected, owner = _score_pitch(absolute, notes)
            if rmvpe is None:
                f0 = _dio_pitch(pw, x, f0, local, expected, 24000)
            midi, valid = _pitch_gate(f0, expected, owner)
            f0[~valid] = 0
            sp = pw.cheaptrick(x, f0, local, 24000, f0_floor=65.)
            ap = pw.d4c(x, f0, local, 24000, fft_size=2 * (sp.shape[1] - 1))
            if not np.isfinite(sp).all() or not np.isfinite(ap).all():
                raise ValueError('WORLD 分析返回无效数值，请检查参考音频。')
            frequency = np.linspace(0, 12000, sp.shape[1])
            noise = sp * np.clip(ap, 0, 1) ** 2
            harmonic = np.maximum(0, sp - noise)
            high = (frequency >= 1500) & (frequency <= 8000)
            band = (frequency >= 100) & (frequency <= 8000)
            noisy_high = noise[:, high].sum(axis=1)
            band_energy = np.maximum(sp[:, band].sum(axis=1), 1e-20)
            aperiodic_ratio = 10 * np.log10(np.maximum(noisy_high, 1e-20) / band_energy)
            breath_ratio = 10 * np.log10(np.maximum(noisy_high, 1e-20) /
                                            np.maximum(sp[:, high].sum(axis=1), 1e-20))
            periodic = harmonic[:, band].sum(axis=1) / np.maximum(sp[:, band].sum(axis=1), 1e-20)
            slope, h1_h2, cpp, rms_squared = _glottal_cues(x, local, f0, 24000)
            tilt = .65 * slope - .35 * h1_h2
            level = 10 * np.log10(np.maximum(rms_squared * peak ** 2, 1e-24))
            # CPP only adds evidence once high-band noise is present above its floor.
            noise_gate = np.clip((aperiodic_ratio + 52.) / 14., 0, 1)
            noise_gate *= np.clip((level - max(-85., 20 * math.log10(max(peak, 1e-12)) - 52.)) / 12., 0, 1)
            if wet_reference is not None:
                confidence = _wet_breath_confidence(wet_reference, local, level, rate)
                noise_gate *= np.where(valid, .35 + .65 * confidence, confidence)
            cpp_drop = np.clip(3. - cpp, 0., 3.)
            breath = -60. + noise_gate * (60. + np.maximum(breath_ratio, -60.) + 2. * cpp_drop)
            keep = (absolute >= first / rate) & (absolute < min(length, first + 8 * rate) / rate)
            collected.append(np.column_stack([absolute, tilt, breath, periodic, level, midi, valid])[keep])
            diagnostics.append(np.column_stack([slope, h1_h2, cpp, aperiodic_ratio, noise_gate])[keep])
    result = np.concatenate(collected)
    # Quantize the time grid to avoid duplicate joins caused by float addition.
    result[:, 0] = np.round(result[:, 0], 6)
    valid = result[:, 6].astype(bool)
    cues = np.concatenate(diagnostics)[valid]
    fields = ('residual_slope_db', 'h1_star_h2_star_db', 'cpp_db', 'aperiodic_high_ratio_db', 'aperiodic_gate')
    return result, {'samplerate': rate, 'duration_seconds': length / rate, 'hop_seconds': _FRAME_PERIOD_MS / 1000,
                    'analyzer': 'WORLD 0.3.5', 'voicebank_calibrated': False,
                    'f0_source': 'rmvpe' if rmvpe is not None else 'world_dio',
                    'side_mid_db': max(wetness, default=-120.), 'dereverb_bypass_applied': dereverb_applied,
                    'acoustic_cues': {name: round(float(np.median(values)), 4) if len(values) else None
                                      for name, values in zip(fields, cues.T)}}


def _feature_code_signature(source=None):
    """Return an explicit extraction version token independent of control mapping and source layout."""
    del source
    from vwa.analysis.vocal_analyzer import FORMAT_VERSION as analyzer_format_version
    return f'feature-v{FEATURE_EXTRACTION_VERSION}-analyzer-v{analyzer_format_version}-period-{_FRAME_PERIOD_MS}'


def _spectral_cues(path, frames, cancel, channel_mode, *, falsetto, mouth):
    """Extend cached WORLD frames using their measured F0 and the same audio clock."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    from vwa.analysis.expression_component import load
    from vwa.analysis.vocal_analyzer import expression_signal
    from vwa.app.common import native_path

    pw = load() if mouth else None
    names = (['h1_h2', 'rolloff'] if falsetto else []) + (['f1_ratio'] if mouth else [])
    cues = {name: np.zeros(len(frames)) for name in names}
    times, midi, voiced = frames[:, 0], frames[:, 5], frames[:, 6].astype(bool)
    with sf.SoundFile(native_path(path)) as audio:
        rate = audio.samplerate
        divisor = math.gcd(rate, 24000)
        for first in range(0, audio.frames, 8 * rate):
            cancel()
            stop = min(audio.frames, first + 8 * rate)
            indices = np.flatnonzero(voiced & (times >= first / rate) & (times < stop / rate))
            if not len(indices):
                continue
            left, right = max(0, first - rate // 5), min(audio.frames, stop + rate // 5)
            audio.seek(left)
            block = select_channels(audio.read(right - left, dtype='float64', always_2d=True), channel_mode)
            if channel_mode == 'standard':
                block, _, _ = expression_signal(block, rate)
            else:
                block -= block.mean(axis=0)
            strongest = block[:, int(np.argmax(np.mean(block * block, axis=0)))]
            signal = np.ascontiguousarray(resample_poly(strongest, 24000 // divisor, rate // divisor))
            signal /= max(float(np.max(abs(signal))), 1e-12)
            local = times[indices] - left / rate
            f0 = 440. * np.exp2((midi[indices] - 69.) / 12.)
            if falsetto:
                rolloff, h1_h2, _, _ = _glottal_cues(signal, local, f0, 24000)
                cues['h1_h2'][indices] = h1_h2
                cues['rolloff'][indices] = rolloff
            if mouth:
                envelope = pw.cheaptrick(signal, f0, local, 24000, f0_floor=65.)
                frequency = np.linspace(0., 12000., envelope.shape[1])
                # Pure F1-band openness (250-950 Hz), isolated from F2 (1100-2500 Hz)
                # so open /a/ (high F1 ~700-900 Hz) stays strictly above closed /i/, /u/ (low F1 ~280-380 Hz).
                low_f1 = (frequency >= 250.) & (frequency <= 480.)
                high_f1 = (frequency >= 550.) & (frequency <= 950.)
                f1_band = (frequency >= 260.) & (frequency <= 950.)
                hi_lo_db = 10. * np.log10(
                    np.maximum(envelope[:, high_f1].mean(axis=1), 1e-20)
                    / np.maximum(envelope[:, low_f1].mean(axis=1), 1e-20)
                )
                band_db = 10. * np.log10(np.maximum(envelope[:, f1_band], 1e-20))
                floor_db = band_db.max(axis=1, keepdims=True) - 20.
                weights = np.maximum(0., band_db - floor_db)
                f1_centroid_hz = (weights * frequency[f1_band][None, :]).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-8)
                cues['f1_ratio'][indices] = .55 * hi_lo_db + .45 * ((f1_centroid_hz - 550.) / 25.)
    return {name: values.tolist() for name, values in cues.items()}


def _add_spectral_cues(path, frames, metadata, cancel, channel_mode, spectral, mouth):
    import numpy as np

    if metadata.get('analyzer') != 'WORLD 0.3.5' or not (spectral or mouth):
        return False
    saved = metadata.get('spectral_cues')
    saved = saved if isinstance(saved, dict) and saved.get('schema') == _SPECTRAL_CUE_SCHEMA else {}
    import numbers
    cues = {name: [float(value) for value in values] for name, values in saved.items()
            if isinstance(values, list) and len(values) == len(frames)
            and all(not isinstance(value, bool) and isinstance(value, numbers.Real) and np.isfinite(float(value))
                    for value in values)}
    need_falsetto = spectral and not {'h1_h2', 'rolloff'} <= cues.keys()
    need_mouth = mouth and 'f1_ratio' not in cues
    if need_falsetto or need_mouth:
        cues.update(_spectral_cues(path, frames, cancel, channel_mode, falsetto=need_falsetto, mouth=need_mouth))
        metadata['spectral_cues'] = {'schema': _SPECTRAL_CUE_SCHEMA, **cues}
        return True
    return False


def _write_feature_cache(cache, signature, frames, metadata, cancel):
    import json
    import os
    import tempfile
    from pathlib import Path
    import numpy as np
    from vwa.app.common import native_path

    Path(native_path(cache.parent)).mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=native_path(cache.parent), prefix='.timbre-',
                                         suffix='.pending', delete=False) as stream:
            pending = Path(stream.name)
            np.savez_compressed(stream, signature=signature, frames=frames,
                                metadata=json.dumps(metadata, ensure_ascii=False, allow_nan=False))
        cancel()
        from vwa.app.vwa_io import replace_file
        replace_file(pending, cache)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def cached_features(path, notes, cache=None, cancel=lambda: None, *, channel_mode='standard',
                    spectral=False, mouth=False, cached_only=False, pitch_override=None):
    """Keep one verified feature file per voice; strength/toggles do not affect it."""
    if channel_mode not in CHANNEL_MODES:
        raise ValueError('参考音频声道模式无效。')
    from vwa.analysis.vocal_analyzer import reference_directory, reference_item
    directory = reference_directory()
    if cache is None and directory is None:
        if cached_only:
            return None
        pitch_option = {'rmvpe_pitch': pitch_override} if pitch_override is not None else {}
        frames, metadata = feature_frames(path, notes, cancel, channel_mode=channel_mode, **pitch_option)
        _add_spectral_cues(path, frames, metadata, cancel, channel_mode, spectral, mouth)
        return frames, {**metadata, 'channel_mode': channel_mode}
    import hashlib
    import json
    from pathlib import Path
    import zipfile
    import numpy as np
    from vwa.app.common import file_hash, native_path
    from vwa.analysis.expression_component import LOADER_VERSION, SPEC
    from vwa.analysis.vocal_analyzer import cached_rmvpe_pitch
    cancel()
    notes = list(notes)
    source_hash = file_hash(path)
    identity = {'schema': 3, 'audio': source_hash, 'analyzer': SPEC['sha256'],
                'extractor': _feature_code_signature(), 'loader': LOADER_VERSION,
                'notes': [[float(a), float(b), float(p)] for a, b, p in notes]}
    pitch = pitch_override
    if pitch is None and channel_mode == 'standard':
        pitch = cached_rmvpe_pitch(path, cancel)
    hz = _rmvpe_hz(pitch)
    if hz is not None:
        identity['rmvpe'] = hashlib.sha256(hz.tobytes()).hexdigest()
    if channel_mode != 'standard':
        identity['channel_mode'] = channel_mode
    signature = hashlib.sha256(json.dumps(identity, sort_keys=True, allow_nan=False).encode()).hexdigest()
    key = (source_hash, 'timbre', signature)
    cache = Path(cache) if cache else None
    candidates = [cache] if cache else []
    if cache and cache.name in ('lead.timbre.npz', 'backing.timbre.npz', 'vocals.timbre.npz'):
        # Preparation's tuning pipeline keys its features by track index.
        candidates.extend(sorted(cache.parent.glob('track-*.timbre.npz')))
    if directory:
        cache = directory / (signature + '.timbre.npz')
        candidates.insert(0, cache)
    if directory is not None:
        hit = reference_item(*key)
        if hit is not None:
            frames, metadata = hit
            if _add_spectral_cues(path, frames, metadata, cancel, channel_mode, spectral, mouth):
                if cache:
                    _write_feature_cache(cache, signature, frames, metadata, cancel)
                reference_item(*key, hit)
            return frames, {**metadata, 'cache_hit': True}
    for candidate in candidates:
        cancel()
        try:
            with np.load(native_path(candidate), allow_pickle=False) as stored:
                matching = str(stored['signature']) == signature
                frames = stored['frames'] if matching else None
                metadata = json.loads(str(stored['metadata'])) if matching else {}
        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
            continue
        if (isinstance(metadata, dict) and metadata.get('channel_mode', 'standard') == channel_mode
                and frames is not None and frames.dtype.kind == 'f'
                and frames.ndim == 2 and frames.shape[1] == 7 and len(frames)
                and np.isfinite(frames).all() and np.all(np.diff(frames[:, 0]) > 0)):
            if _add_spectral_cues(path, frames, metadata, cancel, channel_mode, spectral, mouth):
                if source_hash != file_hash(path):
                    raise ValueError('分析期间参考音频发生变化，请重试。')
                _write_feature_cache(cache if directory else candidate, signature, frames, metadata, cancel)
            if directory is not None:
                reference_item(*key, (frames, metadata))
            return frames, {**metadata, 'channel_mode': channel_mode, 'cache_hit': True,
                            'cache_bytes': Path(native_path(candidate)).stat().st_size}
    if cached_only:
        return None
    pitch_option = {'rmvpe_pitch': pitch} if hz is not None else {}
    frames, metadata = feature_frames(path, notes, cancel, channel_mode=channel_mode, **pitch_option)
    _add_spectral_cues(path, frames, metadata, cancel, channel_mode, spectral, mouth)
    cancel()
    if source_hash != file_hash(path):
        raise ValueError('分析期间参考音频发生变化，请重试。')
    if metadata.get('f0_source') == 'rmvpe' and hz is None:
        # Pitch appeared during extraction. A later call can publish its own key.
        return frames, {**metadata, 'channel_mode': channel_mode, 'cache_hit': False, 'cache_bytes': 0}
    metadata = {**metadata, 'channel_mode': channel_mode}
    if cache:
        _write_feature_cache(cache, signature, frames, metadata, cancel)
    if directory is not None:
        reference_item(*key, (frames, metadata))
    return frames, {**metadata, 'cache_hit': False, 'cache_bytes': Path(native_path(cache)).stat().st_size if cache else 0}


def _smooth_runs(values, valid, fast_edges, hop, *, steady_sigma=None, fast_sigma=.012):
    import numpy as np
    from scipy.ndimage import gaussian_filter1d
    result = np.zeros(len(values))
    transitions = np.diff(np.r_[False, valid, False].astype(int))
    default_steady = (.036 if hop >= .019 else .028) if steady_sigma is None else float(steady_sigma)
    fast_width = float(fast_sigma)
    for left, right in zip(np.where(transitions == 1)[0], np.where(transitions == -1)[0]):
        block = values[left:right]
        slow = gaussian_filter1d(block, default_steady / hop, truncate=2., mode='nearest')
        fast = gaussian_filter1d(block, fast_width / hop, truncate=2., mode='nearest')
        weight = gaussian_filter1d(fast_edges[left:right].astype(float), fast_width / hop, mode='nearest')
        result[left:right] = slow + weight * (fast - slow)
    return result


def phonetic_context(notes, language):
    """Read syllable nuclei for analysis only; never rewrite project pronunciation.

    Reuse the exporter's dictionaries. Unknown lyrics stay unknown rather than
    becoming its fallback syllable. A hyphen is resolved against audio-time gaps
    by the mapper, and a multi-syllable '+' is deliberately left unknown.
    """
    if language not in ('mandarin', 'japanese'):
        return [None] * len(notes)
    from vwa.formats.project_io import library
    library()
    from libresvip.core.lyric_phoneme.chinese import get_pinyin_series
    from libresvip.core.lyric_phoneme.japanese import to_romaji
    from libresvip.plugins.svp.phoneme_utils import phoneme_dictionary, get_phoneme_categories
    lyrics = [note.get('lyrics', '') for note in notes]
    graphemes = (get_pinyin_series(lyrics, filter_non_chinese=False) if language == 'mandarin'
                 else [to_romaji(lyric) for lyric in lyrics])
    result = []
    for note, lyric, grapheme in zip(notes, lyrics, graphemes):
        # A per-note language override needs its own converter; don't guess it.
        override = note.get('languageOverride') or note.get('attributes', {}).get('languageOverride')
        if override and override != language:
            result.append(None)
            continue
        if lyric.strip() == '-':
            result.append('-')
            continue
        phones = (note.get('phonemes') or phoneme_dictionary[language].get(grapheme.strip(), '')).split()
        categories = get_phoneme_categories(phones, language)
        nuclei = [phone for phone, kind in zip(phones, categories) if kind in ('vowel', 'diphthong')]
        result.append(language + ':' + nuclei[0] if len(nuclei) == 1 else None)
    return result


def _vowel_bias(times, tilt, active, intervals, nuclei, bins, hop, *, max_shift=3., factor=.6):
    """Bounded nuisance correction from repeated vowels at comparable pitches.

    Each independent syllable contributes one median; long notes and melismas
    cannot dominate. Require both vowel groups in at least two phrases, avoiding
    a correction inferred from just one expressive phrase or one held vowel.
    This is a conservative heuristic, not a formant/source separation model.
    """
    import numpy as np
    bias = np.zeros(len(times))
    report = {'status': 'insufficient_context', 'cells': 0, 'syllables': 0,
              'corrected_seconds': 0., 'max_correction_db': 0.}
    if nuclei is None:
        report['status'] = 'no_lyric_context'
        return bias, report
    if len(nuclei) != len(intervals):
        raise ValueError('音色分析的歌词与音符数量不一致。')
    cells, regions, previous, end, phrase = {}, [], None, -1., -1
    for index, ((start, stop), nucleus) in enumerate(zip(intervals, nuclei)):
        continuation = nucleus == '-'
        if start - end > .18:
            phrase += 1
            previous = None
        if continuation:
            nucleus = previous
        left, right = np.searchsorted(times, [start, stop])
        if nucleus:
            regions.append((left, right, nucleus))
            # Analyze the voiced body, not the consonant transition. Even short
            # notes keep a useful interior; this margin doesn't shorten notes.
            margin = min(.06, (stop-start) * .2)
            first, last = np.searchsorted(times, [start+margin, stop-margin])
            body = active[first:last].copy()
            if body.sum() >= 3 and not continuation:
                pitch_bin = float(np.median(bins[first:last][body]))
                # A moving pitch crossing a neighborhood isn't a clean anchor.
                body &= bins[first:last] == pitch_bin
                if body.sum() >= round(.06 / hop):
                    cells.setdefault(pitch_bin, {}).setdefault(nucleus, []).append(
                        (index, phrase, float(np.median(tilt[first:last][body]))))
        previous, end = nucleus, max(end, stop)
    corrections = {}
    for pitch_bin, groups in cells.items():
        groups = {name: rows for name, rows in groups.items()
                  if len(rows) >= 3 and len({row[1] for row in rows}) >= 2}
        if len(groups) < 2:
            continue
        centers = {name: float(np.median([row[2] for row in rows])) for name, rows in groups.items()}
        center = float(np.median(list(centers.values())))
        for name, rows in groups.items():
            # Partial subtraction leaves room for real singing differences that
            # happen to correlate with vowels. Never flatten each note to zero.
            corrections[pitch_bin, name] = float(np.clip(centers[name]-center, -max_shift, max_shift)) * factor
            report['syllables'] += len(rows)
    for left, right, nucleus in regions:
        for (pitch_bin, name), correction in corrections.items():
            if name == nucleus:
                local = bias[left:right]
                local[bins[left:right] == pitch_bin] = correction
    report.update(status='applied' if corrections else 'insufficient_context', cells=len(corrections),
                  corrected_seconds=round(int((active & (abs(bias) > 1e-8)).sum()) * hop, 3),
                  max_correction_db=round(float(np.max(abs(bias), initial=0)), 4))
    return bias, report


def _gesture_support(meaningful, active, hop, boundary_evidence=None):
    """Require local evidence; an event elsewhere cannot validate a noise spike."""
    import numpy as np
    support = np.zeros(len(meaningful))
    runs = np.diff(np.r_[False, meaningful, False].astype(int))
    count = 0
    for left, right in zip(np.where(runs == 1)[0], np.where(runs == -1)[0]):
        boundary_gesture = boundary_evidence is not None and boundary_evidence[left:right].any()
        if right - left < round((.03 if boundary_gesture else .06) / hop):
            continue
        support[left:right] = 1.
        count += 1
        # At most 40 ms of decay, bounded by valid signal and phrase gaps.
        decay = round(.04 / hop)
        for step in range(1, decay + 1):
            weight = 1 - step / (decay + 1)
            for index, between in ((left-step, slice(left-step, left)),
                                   (right-1+step, slice(right, right+step))):
                if 0 <= index < len(support) and active[between].all():
                    support[index] = max(support[index], weight)
    return support, count


def _control_gaps(times, active, inside, audible, finite, reference_pitch, intervals, hop, consonants):
    """Find tiny detection gaps inside continuous score coverage, not score rests."""
    import numpy as np
    # Even a rest shorter than a frame must separate two score regions.
    regions = []
    for start, end in sorted(intervals):
        if regions and start <= regions[-1][1] + 1e-7:
            regions[-1][1] = max(end, regions[-1][1])
        else:
            regions.append([start, end])
    coverage = np.full(len(times), -1, dtype=int)
    for index, (start, end) in enumerate(regions):
        coverage[(times >= start) & (times < end)] = index
    gaps = []
    runs = np.diff(np.r_[False, ~active, False].astype(int))
    for left, right in zip(np.where(runs == 1)[0], np.where(runs == -1)[0]):
        phonetic_gap = consonants[left:right].all()
        limit = .08 if phonetic_gap else .04
        if (0 < left < right < len(times) and right-left <= round(limit / hop)
                and times[right]-times[left-1] <= limit + .000001 + hop
                and inside[left:right].all() and (phonetic_gap or audible[left:right].all()) and finite[left:right].all()
                and coverage[left-1] >= 0 and coverage[left-1] == coverage[right]
                and abs(reference_pitch[right]-reference_pitch[left-1]) <= 4):
            gaps.append((left, right))
    return gaps


def _hold_evidence(support, measured, candidate, active, floor, hop):
    """Retain measured weak dips between two locally validated gesture cores."""
    import numpy as np
    result = support.copy()
    core = support == 1
    runs = np.diff(np.r_[False, ~core, False].astype(int))
    count = frames = 0
    for left, right in zip(np.where(runs == 1)[0], np.where(runs == -1)[0]):
        if not (0 < left < right < len(core) and right-left <= round(.06 / hop) and active[left:right].all()):
            continue
        sign = np.sign(measured[left-1])
        if (sign and sign == np.sign(measured[right])
                and np.all(measured[left:right] * sign >= floor * .5)
                and np.all(candidate[left:right] * sign >= floor * .5)):
            result[left:right] = 1.
            count += 1
            frames += right-left
    return result, count, frames


def _bridge_control(delta, support, active, gaps):
    """Interpolate controls only between same-sign, independently supported ends."""
    import numpy as np
    result, valid = delta.copy(), active.copy()
    count = frames = 0
    for left, right in gaps:
        if support[left-1] < 1 or support[right] < 1 or delta[left-1] * delta[right] <= 0:
            continue
        result[left:right] = np.linspace(delta[left-1], delta[right], right-left+2)[1:-1]
        valid[left:right] = True
        count += 1
        frames += right-left
    return result, valid, count, frames


def detect_falsetto(frames, spectral_cues, *, phonemes=None):
    """Measure sustained upper-register evidence with independent glottal and periodicity cues."""
    import numpy as np
    from scipy.ndimage import gaussian_filter1d

    times, _, _, periodic, level, midi, voiced = np.asarray(frames).T
    hop = float(np.median(np.diff(times))) if len(times) > 1 else .01
    probability = np.zeros(len(times))
    report = {'status': 'unavailable', 'events': [], 'seconds': 0., 'points': []}
    if not spectral_cues or not {'h1_h2', 'rolloff'} <= spectral_cues.keys():
        return probability, report
    report['points'] = np.column_stack((times.round(6), probability)).tolist()
    h1_h2, rolloff = (np.asarray(spectral_cues[name], dtype=float) for name in ('h1_h2', 'rolloff'))
    consonants, _ = phoneme_purification(times, phonemes, hop)
    singing = voiced.astype(bool) & ~consonants & (periodic >= .55)
    if not singing.any():
        report['status'] = 'insufficient_voiced_signal'
        return probability, report
    gate = max(-75., float(np.percentile(level[singing], 90)) - 32.)
    singing &= level > gate
    if not singing.any():
        report['status'] = 'insufficient_voiced_signal'
        return probability, report
    zeros = np.zeros(len(times), dtype=bool)
    register = _smooth_runs(midi, singing, zeros, hop)
    register_floor = max(64., float(np.percentile(register[singing], 68)))
    chest = singing & (register < register_floor - .5)
    h1_floor = max(6., float(np.clip(np.median(h1_h2[chest]) + 3., 6., 10.))) if chest.any() else 6.
    rolloff_floor = min(-13., float(np.clip(np.median(rolloff[chest]) - 3., -19., -13.))) if chest.any() else -13.
    closure = np.clip((h1_h2 - h1_floor) / 9., 0., 1.)
    slope = np.clip((rolloff_floor - rolloff) / 10., 0., 1.)
    tone = np.clip((periodic - .55) / .25, 0., 1.)
    raw = np.sqrt(closure * slope) * tone
    eligible = singing & (register >= register_floor - 1e-6) & (raw >= .28)
    smooth = _smooth_runs(raw, eligible, zeros, hop)
    events = []
    runs = np.flatnonzero(np.diff(np.r_[False, eligible & (smooth >= .28), False])).reshape(-1, 2)
    for left, right in runs:
        duration = float(times[right - 1] - times[left] + hop)
        if duration < .12 - 1e-7:
            continue
        block = smooth[left:right]
        # Symmetric shoulders stay within the event and keep the support gate.
        faded = gaussian_filter1d(np.pad(block, 2), .012 / hop, mode='constant')[2:-2]
        probability[left:right] = faded
        events.append({'start': round(float(times[left]), 6),
                       'end': round(float(times[right - 1] + hop), 6),
                       'peak_probability': round(float(faded.max()), 4)})
    report.update(status='detected' if events else 'not_detected', events=events,
                  seconds=round(float(np.count_nonzero(probability)) * hop, 3),
                  points=np.column_stack((times.round(6), probability.round(4))).tolist())
    return probability, report


def map_features(frames, intervals, strength, chosen, *, nuclei=None, pitches=None, preserve_samples=False, editable_mouth=False,
                 phonemes=None, falsetto=None, f1_ratio=None):
    """Neutral gaps and small, bounded changes; unreliable regions stay neutral."""
    import numpy as np
    from vwa.analysis.vocal_analyzer import expression_boundaries
    from vwa.tuning.tuning_pitch_math import simplify
    chosen = tuple(chosen)
    if falsetto is not None:
        falsetto = np.asarray(falsetto, dtype=float)
    times, tilt, breath, periodic, level, pitch, voiced = np.asarray(frames).T
    hop = float(np.median(np.diff(times))) if len(times) > 1 else .01
    consonants, purification = phoneme_purification(times, phonemes, hop)
    inside = np.zeros(len(times), dtype=bool)
    short = np.zeros(len(times), dtype=bool)
    edges = np.zeros(len(times), dtype=bool)
    for start, end in intervals:
        part = (times >= start) & (times < end)
        inside |= part
        edges |= part & ((times < start + .04) | (times >= end - .05))
        if end - start <= .35:
            short |= part
    finite = np.isfinite(frames).all(axis=1)
    base = voiced.astype(bool) & finite & inside & ~consonants
    gate = max(-85., float(np.percentile(level[base], 90)) - 35) if base.any() else -85.
    _, boundary_weight, boundaries = expression_boundaries(times, np.where(consonants, -np.inf, level), intervals, gate, hop)
    extension = (boundary_weight > 0) & ~inside
    active = voiced.astype(bool) & finite & (boundary_weight > 0) & (level > gate) & (periodic > .4) & ~consonants
    transitions = np.diff(np.r_[False, active, False].astype(int))
    for left, right in zip(np.where(transitions == 1)[0], np.where(transitions == -1)[0]):
        if right - left < round(.06 / hop):
            active[left:right] = False
    reliable = int(active.sum())
    reports = {}
    if np.count_nonzero(active & inside) < round(.24 / hop):
        return {name: {'status': 'skipped', 'reason': 'insufficient_voiced_signal', 'points': [],
                       'phoneme_purification': purification, 'falsetto_synergy_applied': False} for name in chosen}
    base = active & inside
    # Use global centering as fallback for sparse pitch neighborhoods.
    centered_tilt = tilt - np.median(tilt[base])
    # A vocal's measured f0 can cross a neighborhood boundary on every vibrato
    # cycle. Use the written note as context; it does not change its reference
    # spectral baseline just because the singer bends the pitch within a note.
    reference_pitch = pitch.copy()
    if pitches is not None:
        if len(pitches) != len(intervals) or any(
                type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 127
                for value in pitches):
            raise ValueError('音色分析的音高与音符数量或范围不一致。')
        score, _ = _score_pitch(times, [(a, b, p) for (a, b), p in zip(intervals, pitches)])
        reference_pitch = np.where(np.isfinite(score), score, pitch)
    bins = np.floor((np.rint(reference_pitch) + 2) / 4)
    for value in np.unique(bins[active]):
        mask = active & (bins == value)
        reference = mask & base
        if reference.sum() >= round(.5 / hop):
            centered_tilt[mask] = tilt[mask] - np.median(tilt[reference])
    bias, context_report = _vowel_bias(times, tilt, base, intervals, nuclei, bins, hop)
    centered_tilt -= bias
    noise_excess = breath - np.median(breath[base])
    lost_periodicity = np.maximum(0, np.median(periodic[base]) - periodic)
    candidates = {
        'tension': np.clip(centered_tilt / 12, -.35, .35),
        'breathiness': np.clip(noise_excess / 24, -.30, .30),
        'voicing': -np.clip(lost_periodicity * .5, 0, .18),
    }
    mouth_context_report = None
    if f1_ratio is not None and 'mouthOpening' in chosen:
        ratio = np.asarray(f1_ratio, dtype=float)
        # Use score-anchored 4-semitone bins (same as tension) so vibrato never
        # jumps bins mid-note, and subtract intrinsic per-vowel bias so SV2's
        # native phoneme mouth opening is complemented rather than fought.
        opening = ratio - np.median(ratio[base])
        for value in np.unique(bins[active]):
            neighborhood = active & (bins == value)
            reference = neighborhood & base
            if np.count_nonzero(reference) * hop >= .30:
                opening[neighborhood] = ratio[neighborhood] - np.median(ratio[reference])
        mouth_bias, mouth_context_report = _vowel_bias(
            times, ratio, base, intervals, nuclei, bins, hop, max_shift=8., factor=.85)
        opening = opening - mouth_bias
        # Smooth high-F0 cosine damping: above ~380 Hz (F#4) F0 enters the F1 band
        # and sparse harmonics can no longer resolve F1 reliably.
        ref_hz = 440. * np.exp2((np.clip(reference_pitch, 20., 108.) - 69.) / 12.)
        hi_phase = np.clip((ref_hz - 380.) / (660. - 380.), 0., 1.)
        hi_taper = .22 + .78 * .5 * (1. + np.cos(np.pi * hi_phase))
        opening = opening * hi_taper
        candidates['mouthOpening'] = np.clip(opening / 30., -.24, .24)
    gaps = _control_gaps(times, active, inside, level > gate, finite, reference_pitch, intervals, hop, consonants)
    profiles = {}
    for name in chosen:
        if name not in candidates:
            reports[name] = {'status': 'skipped', 'reason': 'spectral_envelope_unavailable', 'points': [],
                             'phoneme_purification': purification, 'falsetto_synergy_applied': False}
            continue
        supported = active
        if name == 'breathiness':
            # An audible aspiration without an F0 can still carry a positive breath cue.
            supported = active | (extension & finite & (pitch < 0) & (noise_excess > 1.) & ~consonants)
        if name == 'mouthOpening':
            measured = _smooth_runs(candidates[name], supported, short | edges | extension, hop,
                                    steady_sigma=.090, fast_sigma=.045)
        else:
            measured = _smooth_runs(candidates[name], supported, short | edges | extension, hop)
        # Eligibility is measured before strength/coupling. A user's softer
        # setting must not make a real gesture disappear at a fixed 2.5% gate.
        floor = .012 if name == 'voicing' else .025
        meaningful = supported & (abs(candidates[name]) >= floor) & (abs(measured) >= floor * .7)
        boundary_evidence = extension & (pitch < 0) if name == 'breathiness' else None
        support, gesture_count = _gesture_support(meaningful, supported, hop, boundary_evidence)
        support, held_count, held_frames = _hold_evidence(support, measured, candidates[name], supported, floor, hop)
        delta, control_active, gap_count, gap_frames = _bridge_control(measured * support, support, supported, gaps)
        report = {'status': 'skipped', 'reason': 'constant_or_unreliable', 'points': [],
                  'reliable_seconds': round(reliable * hop, 3), 'gate_db': round(gate, 3),
                  'evidence_seconds': round(int(meaningful.sum()) * hop, 3), 'evidence_floor': floor,
                  'short_note_seconds': round(int((short & active).sum()) * hop, 3),
                  'boundary_extension_seconds': round(int((extension & supported).sum()) * hop, 3),
                  'gesture_count': gesture_count,
                  'gesture_seconds': round(int((support > 0).sum()) * hop, 3),
                  'bridged_gaps': gap_count, 'bridged_seconds': round(int(gap_frames) * hop, 3),
                  'held_evidence_gaps': held_count, 'held_evidence_seconds': round(int(held_frames) * hop, 3),
                  'pitch_context': 'score' if pitches is not None else 'measured_f0',
                  'overlap_reduction_max': 0., 'phoneme_purification': purification,
                  'falsetto_synergy_applied': False}
        if name == 'tension':
            report['vowel_conditioning'] = context_report
        elif name == 'mouthOpening' and mouth_context_report is not None:
            report['vowel_conditioning'] = mouth_context_report
        synergy = name in ('tension', 'breathiness') and falsetto is not None and np.any(
            (inside & active) & (falsetto > 0.))
        if not gesture_count:
            report['reason'] = 'insufficient_sustained_variation'
            reports[name] = report
            if synergy:
                profiles[name] = delta, report
            continue
        # Fade only the control contribution at evidence boundaries, not the note/audio.
        transitions = np.diff(np.r_[False, control_active, False].astype(int))
        for left, right in zip(np.where(transitions == 1)[0], np.where(transitions == -1)[0]):
            taper = np.minimum(1., np.minimum(np.arange(1, right-left+1), np.arange(right-left, 0, -1)) * hop / .06)
            delta[left:right] *= taper
        delta *= boundary_weight
        # Build eligible profiles before coupling. A rejected Breathiness event
        # must not weaken Voicing; the selected controls' order is irrelevant.
        peak = float(np.max(abs(delta))) * strength
        if peak < (.003 if name == 'voicing' else .008) and not synergy:
            report['reason'] = 'below_output_resolution'
            reports[name] = report
            continue
        profiles[name] = delta, report
    for name in chosen:
        if name not in profiles:
            continue
        delta, report = profiles[name]
        neutral = NEUTRAL[name]
        if name == 'voicing' and 'breathiness' in profiles:
            breath_delta = profiles['breathiness'][0]
            # Couple only supported, positive Breathiness where Voicing also
            # changes. Tapered shoulders and interpolated gaps keep their scale.
            overlap = np.clip(breath_delta / .18, 0, 1) * np.clip(-delta / .08, 0, 1)
            report['overlap_reduction_max'] = round(float(overlap.max()) * .35, 4)
            delta = delta * (1 - .35 * overlap)
        values = neutral + delta * strength
        limits = _CONTROL_LIMITS[name][:2]
        values = np.clip(values, *limits)
        amount = {'tension': -.08, 'breathiness': .06}.get(name, 0.)
        synergy_applied = False
        if amount and falsetto is not None:
            combined = np.clip(values + amount * np.clip(falsetto, 0., 1.) * (inside & active) * strength, *limits)
            synergy_applied = bool(np.any(abs(combined - values) >= .00005))
            values = combined
        peak = float(np.max(abs(values - neutral)))
        if peak < (.003 if name == 'voicing' else .008):
            report['reason'] = 'below_output_resolution'
            reports[name] = report
            continue
        raw = list(zip(times.tolist(), values.tolist()))
        raw.extend((time, neutral) for time in boundaries if not np.interp(time, times, inside))
        raw.append((max(float(times[-1]) + hop, max(b for a, b in intervals)), neutral))
        samples = sorted({round(time, 6): value for time, value in raw}.items())
        if name == 'mouthOpening' and not editable_mouth:
            # SV2 mouthOpening uses smooth cubic splines; sparse knots prevent
            # intra-note chewing artifacts and match native hand-drawn curves.
            points = simplify(samples, tolerance=max(.006, min(.016, peak * .10)))
        else:
            points = samples if preserve_samples else simplify(samples, tolerance=max(.001, min(.008, peak * .1)))
        report.update(status='applied', reason=None, points=[[round(t, 6), round(v, 4)] for t, v in points],
                      value_min=round(float(values.min()), 4), value_max=round(float(values.max()), 4),
                      neutral=neutral, point_count=len(points),
                      samples_preserved=False if name == 'mouthOpening' and not editable_mouth else preserve_samples,
                      falsetto_synergy_applied=synergy_applied)
        reports[name] = report
    return reports


def _rebound_features(path, notes, prior_notes, measure, cache, cancel, *, channel_mode, mouth):
    """Reuse verified score-gated measurements when they cover the new score."""
    from itertools import groupby
    from pathlib import Path
    import numpy as np

    options = {'channel_mode': channel_mode, 'spectral': True, 'mouth': mouth}
    for score in (notes, prior_notes):
        if not score:
            continue
        candidate = cached_features(path, score, cache, cancel, cached_only=True, **options)
        if candidate is None:
            continue
        frames, _ = candidate
        times = frames[:, 0]
        expected, _ = _score_pitch(times, notes)
        indices = np.rint(times / measure.time_step_seconds).astype(int)
        available = (indices >= 0) & (indices < len(measure.midi_pitch))
        indices = np.clip(indices, 0, len(measure.midi_pitch) - 1)
        needed = (available & measure.voiced_mask[indices] & np.isfinite(expected)
                  & (abs(measure.midi_pitch[indices] - expected) <= 5))
        if not np.any(needed & (frames[:, 6] == 0)):
            return candidate
    # Legacy WORLD files omit reliable voiced spectral samples outside the old
    # score. Extract that coverage using measured centers so later edits share it.
    voiced = np.where(measure.voiced_mask, np.rint(measure.midi_pitch), -1)
    measured_notes = []
    for key, run in groupby(enumerate(voiced), key=lambda pair: pair[1]):
        if key < 0:
            continue
        start, _ = next(run)
        end = start + sum(1 for _ in run) + 1
        measured_notes.append((start * measure.time_step_seconds, end * measure.time_step_seconds, float(key)))
    shared_cache = None
    if cache is not None:
        cache = Path(cache)
        shared_cache = cache.with_name(cache.stem.removesuffix('.timbre') + '-reference.timbre.npz')
    return cached_features(path, measured_notes, shared_cache, cancel, pitch_override=measure, **options)


def analyze(path, notes, strength, chosen, cancel=lambda: None, *, cache=None, nuclei=None, preserve_samples=False, editable_mouth=False,
            channel_mode='standard', phonemes=None, falsetto_synergy=True, falsetto_only=False, pitch_binding=None):
    notes, chosen = list(notes), tuple(chosen)
    if any(name not in _AVAILABLE_CONTROLS for name in chosen) or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise ValueError('参考音色参数无效。')
    if channel_mode not in CHANNEL_MODES:
        raise ValueError('参考音频声道模式无效。')
    report = {'algorithm_version': ALGORITHM_VERSION, 'strength': strength, 'parameters': {},
              'channel_mode': channel_mode, 'falsetto_synergy_applied': False,
              'falsetto': {'status': 'not_analyzed', 'events': [], 'seconds': 0., 'points': []},
              'phoneme_purification': {'applied': False, 'unvoiced_seconds': 0., 'consonant_count': 0}}
    if not notes or strength == 0 or (not chosen and not falsetto_only):
        report['parameters'] = {name: {'status': 'skipped', 'reason': 'no_notes_or_zero_strength', 'points': []} for name in chosen}
        return report
    if pitch_binding:
        measure, prior_notes = pitch_binding
        frames, metadata = _rebound_features(path, notes, prior_notes, measure, cache, cancel,
                                              channel_mode=channel_mode, mouth='mouthOpening' in chosen)
    else:
        frames, metadata = cached_features(path, notes, cache, cancel, channel_mode=channel_mode,
                                           spectral=True, mouth='mouthOpening' in chosen)
    cancel()
    cues = metadata.pop('spectral_cues', {})
    report.update(metadata)
    falsetto, report['falsetto'] = detect_falsetto(frames, cues, phonemes=phonemes)
    report['parameters'] = map_features(frames, [(a, b) for a, b, _ in notes], strength, chosen,
                                        nuclei=nuclei, pitches=[pitch for _, _, pitch in notes],
                                        preserve_samples=preserve_samples, editable_mouth=editable_mouth, phonemes=phonemes,
                                        falsetto=falsetto if falsetto_synergy else None, f1_ratio=cues.get('f1_ratio'))
    if chosen:
        report['phoneme_purification'] = report['parameters'][chosen[0]]['phoneme_purification']
    report['falsetto_synergy_applied'] = any(row['falsetto_synergy_applied'] for row in report['parameters'].values())
    return report
