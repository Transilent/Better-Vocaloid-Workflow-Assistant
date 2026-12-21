"""Blockwise, decoder-independent PCM measurements for song comparisons."""
import math

from vwa.mixdown.mixdown_metering import StreamingMeter

BANDS = ('low_20_250hz_db', 'mid_250_3000hz_db', 'presence_3000_8000hz_db', 'air_8000_16000hz_db')


def _db(power):
    return 10 * math.log10(max(float(power), 1e-16))


def _power(path):
    import soundfile as sf

    with sf.SoundFile(path) as audio:
        return sum(float((block ** 2).sum()) for block in audio.blocks(65536)) / max(1, len(audio) * audio.channels)


def analyze_audio_metrics(wav_path, *, instrumental_path=None, vocal_paths=None):
    import numpy as np
    import soundfile as sf

    with sf.SoundFile(wav_path) as audio:
        rate, channels, frames = audio.samplerate, audio.channels, len(audio)
        if not frames or channels > 2:
            raise ValueError('请选择有声音数据的单声道或立体声文件。')
        meter = StreamingMeter(rate, channels=channels, measure_peak=False)
        size = 8192
        spectrum = np.zeros(size // 2 + 1)
        energy = np.zeros((channels, channels))
        peak = 0.
        for block in audio.blocks(size, always_2d=True):
            if not np.isfinite(block).all():
                raise ValueError('音频包含无效采样。')
            meter.observe(block)
            energy += block.T @ block
            peak = max(peak, float(np.abs(block).max()))
            window = np.hanning(len(block)) if len(block) > 2 else np.ones(len(block))
            spectrum += (abs(np.fft.rfft(block * window[:, None], n=size, axis=0)) ** 2).sum(axis=1)
    spectrum[1:-1] *= 2
    total = max(float(spectrum.sum()), 1e-16)
    bins = np.fft.rfftfreq(size, 1 / rate).searchsorted([20, 250, 3000, 8000, 16000])
    bands = {key: _db(spectrum[i:j].sum() / total) for key, i, j in zip(BANDS, bins, bins[1:])}
    left, right, cross = map(float, (energy[0, 0], energy[-1, -1], energy[0, -1]))
    mid, side = left + right + 2 * cross, max(0., left + right - 2 * cross)
    width = math.sqrt(side / max(mid, 1e-16))
    peak_db = _db(peak ** 2)
    report = meter.report()
    result = dict(bands, sample_rate=rate, channels=channels, duration_s=frames / rate,
                  integrated_lufs=report['integrated_lufs'], loudness_status=report['status'],
                  peak_dbfs=peak_db, clipping_risk=peak_db >= -.3,
                  crest_factor_db=peak_db - _db(energy.trace() / (frames * channels)),
                  stereo_width_ratio=width, side_mid_db=_db(width ** 2),
                  phase_correlation=cross / max(math.sqrt(left * right), 1e-16))
    if instrumental_path and vocal_paths:
        result['vocal_to_instrumental_db'] = _db(sum(map(_power, vocal_paths))) - _db(_power(instrumental_path))
    return result


def diff_audio_metrics(before_path, after_path, *, instrumental_path=None, vocal_paths=None):
    before, after = (analyze_audio_metrics(path, instrumental_path=instrumental_path, vocal_paths=vocal_paths)
                     for path in (before_path, after_path))
    delta = {key: after[key] - before[key] if None not in (after[key], before[key]) else None
             for key in ('integrated_lufs', 'peak_dbfs', *BANDS, 'stereo_width_ratio', 'side_mid_db',
                         'phase_correlation', 'crest_factor_db')}
    change = delta['integrated_lufs']
    level = f'响度 {change:+.1f} LUFS' if change is not None else '响度不足以比较'
    risk = '有削波风险' if after['clipping_risk'] else '无削波风险'
    summary = f"{level}，齿音/临场区(3–8kHz) {delta[BANDS[2]]:+.1f} dB，{risk}"
    return dict(before=before, after=after, delta=delta, summary_zh=summary)
