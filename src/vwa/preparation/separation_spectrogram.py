"""Explicit stereo tensor contracts and bounded overlap-add."""
from pathlib import Path

import yaml


DEFAULT_CHUNK_SIZE = 882000
DEFAULT_NUM_OVERLAP = 4
DEFAULT_STFT_N_FFT = 2048
DEFAULT_STFT_HOP = 512
DEFAULT_STFT_WIN = 2048
DEFAULT_DIM_FREQS_IN = 1025


class _SafeTupleLoader(yaml.SafeLoader):
    """Safe YAML loader supporting only ``!!python/tuple`` used by BS-RoFormer configs."""


_SafeTupleLoader.add_constructor(
    'tag:yaml.org,2002:python/tuple',
    lambda loader, node: tuple(loader.construct_sequence(node)),
)


def load_roformer_audio_config(config_path: Path) -> dict[str, int]:
    """Read STFT and overlap settings using a restricted safe YAML loader."""
    raw = yaml.load(Path(config_path).read_text(encoding='utf-8'), Loader=_SafeTupleLoader) or {}
    if not isinstance(raw, dict):
        raise ValueError('BS-RoFormer 配置文件格式无效。')
    audio = raw.get('audio') or {}
    model = raw.get('model') or {}
    inference = raw.get('inference') or {}
    return {
        'chunk_size': int(audio.get('chunk_size', DEFAULT_CHUNK_SIZE)),
        'num_overlap': max(1, int(inference.get('num_overlap', DEFAULT_NUM_OVERLAP))),
        'stft_n_fft': int(model.get('stft_n_fft', DEFAULT_STFT_N_FFT)),
        'stft_hop_length': int(model.get('stft_hop_length', DEFAULT_STFT_HOP)),
        'stft_win_length': int(model.get('stft_win_length', DEFAULT_STFT_WIN)),
        'dim_freqs_in': int(model.get('dim_freqs_in', DEFAULT_DIM_FREQS_IN)),
    }


class RoformerSpectrogram:
    """Periodic-Hann centered STFT/iSTFT matching PyTorch BS-RoFormer settings."""

    def __init__(
        self,
        n_fft: int = DEFAULT_STFT_N_FFT,
        hop_length: int = DEFAULT_STFT_HOP,
        win_length: int = DEFAULT_STFT_WIN,
        dim_freqs_in: int = DEFAULT_DIM_FREQS_IN,
    ):
        import numpy as np

        self.n_fft = int(n_fft)
        self.hop_length = int(hop_length)
        self.win_length = int(win_length)
        self.dim_freqs_in = int(dim_freqs_in)
        self.window = (
            0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(self.win_length, dtype=np.float64) / self.win_length)
        ).astype(np.float32)

    def forward(self, stereo_wave):
        import numpy as np
        from scipy.fft import rfft

        pad = self.n_fft // 2
        padded = np.pad(stereo_wave, ((0, 0), (pad, pad)), mode='reflect')
        frames = np.lib.stride_tricks.sliding_window_view(padded, self.n_fft, axis=-1)[:, ::self.hop_length]
        spectra = rfft(frames * self.window, n=self.n_fft, axis=-1).transpose(0, 2, 1)[:, :self.dim_freqs_in, :]
        stacked = np.stack((spectra.real, spectra.imag), axis=1).reshape(1, 4, self.dim_freqs_in, spectra.shape[-1])
        return np.ascontiguousarray(stacked, dtype=np.float32)

    def inverse(self, spec_tensor, target_length: int):
        import numpy as np
        from scipy.fft import irfft

        _, channels, bins, count = spec_tensor.shape
        if channels != 4:
            raise ValueError('BS-RoFormer ONNX 模型必须输出 4 个实部/虚部频谱通道。')
        parts = spec_tensor.reshape(2, 2, bins, count)
        spectrum = parts[:, 0] + 1j * parts[:, 1]
        full_bins = self.n_fft // 2 + 1
        if bins < full_bins:
            spectrum = np.pad(spectrum, ((0, 0), (0, full_bins - bins), (0, 0)))
        frames = irfft(spectrum.transpose(0, 2, 1), n=self.n_fft, axis=-1) * self.window
        total = (count - 1) * self.hop_length + self.n_fft
        out = np.zeros((2, total), dtype=np.float32)
        weights = np.zeros(total, dtype=np.float32)
        window_sq = self.window ** 2
        for i in range(count):
            start = i * self.hop_length
            out[:, start:start + self.n_fft] += frames[:, i]
            weights[start:start + self.n_fft] += window_sq
        np.divide(out, weights, out=out, where=weights > 1e-8)
        pad = self.n_fft // 2
        trimmed = out[:, pad:pad + target_length]
        if trimmed.shape[1] < target_length:
            trimmed = np.pad(trimmed, ((0, 0), (0, target_length - trimmed.shape[1])))
        return trimmed


class DualitySpectrogram:
    """Periodic-Hann centered STFT/iSTFT for single-pass 3-stem Mel-Band RoFormer Duality+KARA2."""

    def __init__(self, n_fft: int = 2048, hop_length: int = 441, frames: int = 1100):
        import numpy as np

        self.n_fft = int(n_fft)
        self.hop_length = int(hop_length)
        self.frames = int(frames)
        self.bins = self.n_fft // 2 + 1
        self.chunk_samples = (self.frames - 1) * self.hop_length
        self.window = np.hanning(self.n_fft + 1)[:-1].astype(np.float32)

    def pack(self, stereo_wave):
        import numpy as np
        from scipy.fft import rfft

        pad = self.n_fft // 2
        padded = np.pad(stereo_wave, ((0, 0), (pad, pad)), mode='reflect')
        frames = np.lib.stride_tricks.sliding_window_view(padded, self.n_fft, axis=-1)[:, ::self.hop_length]
        spec = rfft(frames * self.window, n=self.n_fft, axis=-1)[:, :self.frames, :]
        spec_c = spec.transpose(0, 2, 1)  # [2, 1025, T]
        packed = spec_c.transpose(1, 0, 2).reshape(self.bins * 2, self.frames)
        arr = np.stack((packed.real, packed.imag), axis=-1)[None, ...].astype(np.float32)
        return np.ascontiguousarray(arr), packed

    def unpack(self, packed_complex, target_length: int):
        import numpy as np
        from scipy.fft import irfft

        spec_c = packed_complex.reshape(self.bins, 2, self.frames).transpose(1, 0, 2)
        frames = irfft(spec_c.transpose(0, 2, 1), n=self.n_fft, axis=-1) * self.window
        total = (self.frames - 1) * self.hop_length + self.n_fft
        out = np.zeros((2, total), dtype=np.float32)
        wsum = np.zeros(total, dtype=np.float32)
        w2 = self.window * self.window
        for i in range(self.frames):
            s = i * self.hop_length
            out[:, s:s + self.n_fft] += frames[:, i]
            wsum[s:s + self.n_fft] += w2
        np.divide(out, wsum, out=out, where=wsum > 1e-8)
        pad = self.n_fft // 2
        trimmed = out[:, pad:pad + target_length]
        if trimmed.shape[1] < target_length:
            trimmed = np.pad(trimmed, ((0, 0), (0, target_length - trimmed.shape[1])))
        return trimmed


def _overlap_window(chunk_size: int, fade_size: int):
    import numpy as np

    window = np.ones(chunk_size, dtype=np.float32)
    if fade_size > 0 and fade_size * 2 <= chunk_size:
        fade = np.linspace(0.0, 1.0, fade_size, dtype=np.float32)
        window[:fade_size] = fade
        window[-fade_size:] = fade[::-1]
    return window


class WaveformAdapter:
    def __init__(self, spec):
        self.size = spec.chunk_size
        self.stems = spec.output_stems
        self.input_shape = (1, 2, self.size)
        self.output_shape = self._ordered(self.input_shape)

    def _ordered(self, shape):
        return shape if len(self.stems) == 1 else (1, len(self.stems), *shape[1:])

    def pack(self, wave):
        return wave[None], None

    def unpack(self, output, context):
        return dict(zip(self.stems, output.reshape(-1, 2, self.size), strict=True))


class SpectrumAdapter(WaveformAdapter):
    def __init__(self, spec):
        super().__init__(spec)
        self.transform = RoformerSpectrogram(spec.stft_n_fft, spec.stft_hop_length,
                                              spec.stft_win_length, spec.dim_freqs_in)
        self.frames = self.size // spec.stft_hop_length + 1
        self.bins = spec.dim_freqs_in
        self.input_shape = self.output_shape = (1, 4, self.bins, self.frames)

    def pack(self, wave):
        return self.transform.forward(wave), None

    def unpack(self, output, context):
        return {self.stems[0]: self.transform.inverse(output, self.size)}


class DualityAdapter(WaveformAdapter):
    def __init__(self, spec):
        super().__init__(spec)
        frames = self.size // spec.stft_hop_length + 1
        self.transform = DualitySpectrogram(spec.stft_n_fft, spec.stft_hop_length, frames)
        self.input_shape = (1, self.transform.bins * 2, frames, 2)
        self.output_shape = (2, *self.input_shape[1:])

    def pack(self, wave):
        return self.transform.pack(wave)

    def unpack(self, output, context):
        masks = output[..., 0] + 1j * output[..., 1]
        vocals = context * masks[0]
        return dict(vocals=self.transform.unpack(vocals, self.size),
                    backing=self.transform.unpack(vocals * masks[1], self.size))


class MaskAdapter(SpectrumAdapter):
    def __init__(self, spec):
        super().__init__(spec)
        self.layout = spec.mask_layout
        self.zero_dc = spec.zero_dc
        if self.layout == 'frames_major':
            self.input_shape = (1, self.frames, 4 * self.bins)
            self.output_shape = (1, len(self.stems), 2 * self.bins, self.frames, 2)
        else:
            if self.layout == 'ch_f_t_ri':
                self.input_shape = (1, 2, self.bins, self.frames, 2)
            elif self.layout != '4ch_ri':
                raise ValueError('Unsupported mask layout')
            self.output_shape = self._ordered(self.input_shape)

    def pack(self, wave):
        import numpy as np

        parts = self.transform.forward(wave).reshape(2, 2, self.bins, self.frames)
        context = parts[:, 0] + 1j * parts[:, 1]
        if self.layout == 'frames_major':
            parts = parts.transpose(3, 2, 0, 1)
        elif self.layout == 'ch_f_t_ri':
            parts = parts.transpose(0, 2, 3, 1)
        return np.ascontiguousarray(parts.reshape(self.input_shape)), context

    def unpack(self, output, context):
        import numpy as np

        if self.layout == 'frames_major':
            parts = output.reshape(-1, self.bins, 2, self.frames, 2).transpose(0, 2, 4, 1, 3)
        elif self.layout == 'ch_f_t_ri':
            parts = output.reshape(-1, 2, self.bins, self.frames, 2).transpose(0, 1, 4, 2, 3)
        else:
            parts = output.reshape(-1, 2, 2, self.bins, self.frames)
        result = {}
        for name, mask in zip(self.stems, parts, strict=True):
            spectrum = context * (mask[:, 0] + 1j * mask[:, 1])
            if self.zero_dc:
                spectrum[:, 0] = 0
            stacked = np.stack((spectrum.real, spectrum.imag), axis=1)
            result[name] = self.transform.inverse(stacked.reshape(1, 4, self.bins, self.frames), self.size)
        return result


SPECTROGRAM_ADAPTERS = {
    'waveform_stereo': WaveformAdapter,
    'stft_4ch_ri': SpectrumAdapter,
    'duality_mask_2stem': DualityAdapter,
    'stft_complex_mask': MaskAdapter,
}


class RollingOverlapAdd:
    """Read frames × stereo, infer channels × samples and emit frames × stereo."""

    def __init__(self, chunk_size, num_overlap=2):
        if not 1 <= num_overlap <= chunk_size:
            raise ValueError('Invalid overlap')
        self.chunk_size = chunk_size
        self.step = chunk_size // num_overlap
        self.border = chunk_size - self.step
        self.peak_buffer_frames = 0

    def starts(self, frames):
        # Every step is <= chunk_size, so the last start always covers the end.
        return range(0, frames + 2 * self.border, self.step)

    def _segments(self, source):
        """Read each real frame once. Retain the tail for right reflection."""
        import numpy as np

        n, size, border = len(source), self.chunk_size, self.border
        if not n:
            raise ValueError('Empty input')
        offset = 0
        data = np.empty((0, 2), np.float32)
        for start in self.starts(n):
            left = start - border
            end = min(n, max(left + size, border + 1 if n > border else 0))
            if end > offset:
                block = (source.read(end - offset, dtype='float32', always_2d=True)
                         if hasattr(source, 'read') else np.asarray(source[offset:end], dtype=np.float32))
                if block.shape != (end - offset, 2) or not np.isfinite(block).all():
                    raise ValueError('Expected finite stereo samples')
                keep_from = max(0, len(data) + len(block) - size)
                data = np.concatenate((data[keep_from:], block))
                offset = end
            length = min(size, n + border - left)
            if left >= 0 and left + length <= n:
                segment = data[-length:]
            elif n > border:
                indices = np.arange(left, left + length)
                indices = np.minimum(abs(indices), 2 * n - 2 - indices)
                segment = data[indices + len(data) - offset]
            else:
                indices = np.arange(left, left + length)
                segment = np.zeros((length, 2), np.float32)
                valid = (indices >= 0) & (indices < n)
                segment[valid] = data[indices[valid]]
            if length < size:
                mode = 'reflect' if length > size - length else 'constant'
                segment = np.pad(segment, ((0, size - length), (0, 0)), mode=mode)
            yield start, segment.T, length

    def run(self, source, infer):
        import numpy as np

        size, step = self.chunk_size, self.step
        fade = size // 10
        window = _overlap_window(size, fade)
        weights = np.zeros(size, np.float32)
        buffers = {}
        for start, segment, length in self._segments(source):
            win = window.copy()
            if start == 0:
                win[:fade] = 1
            if start + size >= len(source) + 2 * self.border:
                win[-fade:] = 1
            outputs = infer(segment)
            if not buffers:
                buffers = {key: np.zeros((2, size), np.float32) for key in outputs}
            if not buffers or buffers.keys() != outputs.keys():
                raise ValueError('Inconsistent output stems')
            self.peak_buffer_frames = max(self.peak_buffer_frames, weights.size)
            weights[:length] += win[:length]
            for key, block in outputs.items():
                if block.shape != (2, size) or not np.isfinite(block).all():
                    raise ValueError('Invalid separated audio')
                buffers[key][:, :length] += block[:, :length] * win[:length]
            # No subsequent chunk can contribute before start + step.
            lo = max(0, self.border - start)
            hi = min(step, self.border + len(source) - start)
            if hi > lo:
                count = weights[lo:hi]
                emitted = {}
                for key, buffer in buffers.items():
                    block = buffer[:, lo:hi].T.copy()
                    np.divide(block, count[:, None], out=block, where=count[:, None] > 1e-8)
                    emitted[key] = block
                yield start + lo - self.border, emitted
            for buf in (weights, *buffers.values()):
                buf[..., :size - step] = buf[..., step:]
                buf[..., size - step:] = 0
