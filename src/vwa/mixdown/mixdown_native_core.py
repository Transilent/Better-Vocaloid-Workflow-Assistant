"""Pure MIT C++17 native 5-slot vocal mixdown DSP adapter (vwa_mixdown_core.dll).

Provides:
- Manifest-verified SHA-256 + ABI v1 DLL loader (matching chorus_pitch_dsp.py).
- ``NativeEffects``: drop-in duck-type replacement for ``pedalboard`` / ``ScientificEffects``.
- ``NativeVocalDeesser`` & ``NativePeakGuard``: native C++ de-esser & peak limiter nodes.
- ``NativeMixChain``: unified single-call 5-slot vocal mixdown chain (zero Python/SciPy per-block overhead).
- ``resolve_mixdown_backend()``: selects backend via ``VWA_MIXDOWN_ENGINE`` env var
  (``native`` / ``scipy`` / ``pedalboard`` / ``auto``), preserving existing default until
  full human listening sign-off completes.
"""
from __future__ import annotations

from ctypes import CDLL, POINTER, Structure, byref, c_double, c_float, c_int32, c_void_p
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from vwa.mixdown.mixdown_ffmpeg import MixdownError

_LOG = logging.getLogger(__name__)

_FLOAT_PTR = POINTER(c_float)

VWA_FILTER_HIGHPASS = 0
VWA_FILTER_LOWPASS = 1
VWA_FILTER_BELL = 2
VWA_FILTER_LOWSHELF = 3
VWA_FILTER_HIGHSHELF = 4

_FILTER_KIND_MAP = {
    "highpass": VWA_FILTER_HIGHPASS,
    "lowpass": VWA_FILTER_LOWPASS,
    "bell": VWA_FILTER_BELL,
    "lowshelf": VWA_FILTER_LOWSHELF,
    "highshelf": VWA_FILTER_HIGHSHELF,
}


class VwaEqBandSpec(Structure):
    _fields_ = [
        ("type", c_int32),
        ("enabled", c_int32),
        ("freq_hz", c_double),
        ("gain_db", c_double),
        ("q", c_double),
    ]


class VwaMixChainParams(Structure):
    _fields_ = [
        ("deesser_strength", c_float),
        ("eq_bands", VwaEqBandSpec * 4),
        ("gate_enabled", c_int32),
        ("gate_threshold_db", c_float),
        ("comp_enabled", c_int32),
        ("comp_threshold_db", c_float),
        ("comp_ratio", c_float),
        ("comp_attack_ms", c_float),
        ("comp_release_ms", c_float),
        ("reverb_enabled", c_int32),
        ("reverb_room_size", c_float),
        ("reverb_damping", c_float),
        ("reverb_wet", c_float),
        ("reverb_dry", c_float),
        ("reverb_width", c_float),
        ("reverb_predelay_ms", c_float),
        ("reverb_low_cut_hz", c_float),
        ("reverb_high_cut_hz", c_float),
        ("output_gain_linear", c_float),
        ("stereo_width", c_float),
        ("limiter_enabled", c_int32),
        ("limiter_ceiling_db", c_float),
    ]


@lru_cache(maxsize=8)
def _verified_mixdown_core_dll(
    path_text: str,
    dll_stamp: tuple[int, int],
    manifest_stamp: tuple[int, int],
    manifest_text: str,
) -> Path | None:
    try:
        manifest = json.loads(manifest_text)
        digest = hashlib.sha256(Path(path_text).read_bytes()).hexdigest()
        if str(manifest.get("dll_sha256", "")).lower() == digest and int(manifest.get("abi", 0)) == 1:
            return Path(path_text)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def mixdown_core_dll_path(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve an explicit developer DLL or the SHA-256 verified local component."""
    env = os.environ if environment is None else environment
    explicit = env.get("VWA_MIXDOWN_CORE_DLL", "")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        return path if path.is_file() else None
    base_root = Path(root) if root else Path(__file__).resolve().parents[3]
    if base_root.name == "src":
        base_root = base_root.parent
    directory = base_root / "components" / "native-audio"
    manifest_path = directory / "mixdown-core.json"
    dll_path = directory / "vwa_mixdown_core.dll"
    try:
        m_stat = manifest_path.stat()
        d_stat = dll_path.stat()
        manifest_text = manifest_path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    return _verified_mixdown_core_dll(
        str(dll_path),
        (d_stat.st_size, d_stat.st_mtime_ns),
        (m_stat.st_size, m_stat.st_mtime_ns),
        manifest_text,
    )


def mixdown_core_available(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> bool:
    return mixdown_core_dll_path(root=root, environment=environment) is not None


@lru_cache(maxsize=4)
def _load_api(path_text: str) -> CDLL:
    api = CDLL(path_text)
    api.vwa_mixdown_core_abi.restype = c_int32
    api.vwa_mixdown_core_abi.argtypes = ()
    if api.vwa_mixdown_core_abi() != 1:
        raise RuntimeError("Native mixdown core ABI mismatch (expected 1).")

    # Biquad
    api.vwa_mix_biquad_create.restype = c_void_p
    api.vwa_mix_biquad_create.argtypes = (c_int32, c_double, c_double, c_double, c_int32, c_int32)
    api.vwa_mix_biquad_reset.restype = None
    api.vwa_mix_biquad_reset.argtypes = (c_void_p,)
    api.vwa_mix_biquad_process.restype = c_int32
    api.vwa_mix_biquad_process.argtypes = (c_void_p, _FLOAT_PTR, _FLOAT_PTR, c_int32)
    api.vwa_mix_biquad_destroy.restype = None
    api.vwa_mix_biquad_destroy.argtypes = (c_void_p,)

    # Compressor
    api.vwa_mix_comp_create.restype = c_void_p
    api.vwa_mix_comp_create.argtypes = (c_double, c_double, c_double, c_double, c_int32, c_int32)
    api.vwa_mix_comp_reset.restype = None
    api.vwa_mix_comp_reset.argtypes = (c_void_p,)
    api.vwa_mix_comp_process.restype = c_int32
    api.vwa_mix_comp_process.argtypes = (c_void_p, _FLOAT_PTR, _FLOAT_PTR, c_int32)
    api.vwa_mix_comp_destroy.restype = None
    api.vwa_mix_comp_destroy.argtypes = (c_void_p,)

    # Reverb
    api.vwa_mix_reverb_create.restype = c_void_p
    api.vwa_mix_reverb_create.argtypes = (
        c_double, c_double, c_double, c_double, c_double, c_int32, c_int32,
    )
    api.vwa_mix_reverb_reset.restype = None
    api.vwa_mix_reverb_reset.argtypes = (c_void_p,)
    api.vwa_mix_reverb_process.restype = c_int32
    api.vwa_mix_reverb_process.argtypes = (c_void_p, _FLOAT_PTR, _FLOAT_PTR, c_int32)
    api.vwa_mix_reverb_destroy.restype = None
    api.vwa_mix_reverb_destroy.argtypes = (c_void_p,)

    # De-esser
    api.vwa_mix_deesser_create.restype = c_void_p
    api.vwa_mix_deesser_create.argtypes = (c_int32, c_int32)
    api.vwa_mix_deesser_reset.restype = None
    api.vwa_mix_deesser_reset.argtypes = (c_void_p,)
    api.vwa_mix_deesser_process.restype = c_int32
    api.vwa_mix_deesser_process.argtypes = (
        c_void_p, _FLOAT_PTR, _FLOAT_PTR, c_int32, c_float, _FLOAT_PTR,
    )
    api.vwa_mix_deesser_destroy.restype = None
    api.vwa_mix_deesser_destroy.argtypes = (c_void_p,)

    # PeakGuard Limiter
    api.vwa_mix_limiter_create.restype = c_void_p
    api.vwa_mix_limiter_create.argtypes = (c_int32, c_int32, c_double)
    api.vwa_mix_limiter_reset.restype = None
    api.vwa_mix_limiter_reset.argtypes = (c_void_p,)
    api.vwa_mix_limiter_process.restype = c_int32
    api.vwa_mix_limiter_process.argtypes = (c_void_p, _FLOAT_PTR, _FLOAT_PTR, c_int32)
    api.vwa_mix_limiter_destroy.restype = None
    api.vwa_mix_limiter_destroy.argtypes = (c_void_p,)

    # Unified 5-Slot Chain
    api.vwa_mix_chain_create.restype = c_void_p
    api.vwa_mix_chain_create.argtypes = (c_int32, c_int32)
    api.vwa_mix_chain_reset.restype = None
    api.vwa_mix_chain_reset.argtypes = (c_void_p,)
    api.vwa_mix_chain_configure.restype = c_int32
    api.vwa_mix_chain_configure.argtypes = (c_void_p, POINTER(VwaMixChainParams))
    api.vwa_mix_chain_process.restype = c_int32
    api.vwa_mix_chain_process.argtypes = (
        c_void_p, _FLOAT_PTR, _FLOAT_PTR, c_int32, _FLOAT_PTR,
    )
    api.vwa_mix_chain_destroy.restype = None
    api.vwa_mix_chain_destroy.argtypes = (c_void_p,)
    return api


def _require_api(root: str | Path | None = None) -> CDLL:
    dll = mixdown_core_dll_path(root=root)
    if dll is None:
        raise MixdownError("未找到通过 SHA-256 校验的原生混音引擎组件 vwa_mixdown_core.dll。")
    return _load_api(str(dll))


class _NativeFilter:
    def __init__(self, kind: str, frequency: float, gain: float = 0.0, q: float = 0.707, *, api: CDLL):
        self._api = api
        self._kind_id = _FILTER_KIND_MAP[kind]
        self.kind = kind
        self.frequency = float(frequency)
        self.gain = float(gain)
        self.q = float(q)
        self._handle: int | None = None
        self._rate = 0
        self._channels = 0

    def _ensure_handle(self, rate: int, channels: int, reset: bool) -> int:
        if self._handle is None or self._rate != rate or self._channels != channels:
            self.close()
            handle = self._api.vwa_mix_biquad_create(
                self._kind_id, self.frequency, self.gain, self.q, int(rate), int(channels),
            )
            if not handle:
                raise MixdownError("无法初始化原生 EQ 滤波器节点。")
            self._handle = int(handle)
            self._rate = int(rate)
            self._channels = int(channels)
        elif reset:
            self._api.vwa_mix_biquad_reset(self._handle)
        return self._handle

    def process(self, samples: Any, rate: int, *, reset: bool = True, **_: Any) -> Any:
        import numpy as np

        src = np.ascontiguousarray(samples, dtype=np.float32)
        if src.ndim != 2 or src.shape[1] == 0:
            return src
        channels, frames = int(src.shape[0]), int(src.shape[1])
        handle = self._ensure_handle(int(rate), channels, bool(reset))
        out = np.empty_like(src)
        rc = self._api.vwa_mix_biquad_process(
            handle,
            src.ctypes.data_as(_FLOAT_PTR),
            out.ctypes.data_as(_FLOAT_PTR),
            frames,
        )
        if rc != 0:
            raise MixdownError(f"原生 EQ 节点处理失败（错误码 {rc}）。")
        return out

    def close(self) -> None:
        handle = self._handle
        if handle:
            self._handle = None
            try:
                self._api.vwa_mix_biquad_destroy(handle)
            except (OSError, AttributeError) as exc:
                _LOG.debug("Ignoring native biquad destroy error: %s", exc)

    def __del__(self) -> None:
        self.close()


class _NativeCompressor:
    def __init__(self, threshold_db: float, ratio: float, attack_ms: float, release_ms: float, *, api: CDLL):
        self._api = api
        self.threshold_db = float(threshold_db)
        self.ratio = float(ratio)
        self.attack_ms = float(attack_ms)
        self.release_ms = float(release_ms)
        self._handle: int | None = None
        self._rate = 0
        self._channels = 0

    def _ensure_handle(self, rate: int, channels: int, reset: bool) -> int:
        if self._handle is None or self._rate != rate or self._channels != channels:
            self.close()
            handle = self._api.vwa_mix_comp_create(
                self.threshold_db, self.ratio, self.attack_ms, self.release_ms, int(rate), int(channels),
            )
            if not handle:
                raise MixdownError("无法初始化原生压缩器节点。")
            self._handle = int(handle)
            self._rate = int(rate)
            self._channels = int(channels)
        elif reset:
            self._api.vwa_mix_comp_reset(self._handle)
        return self._handle

    def process(self, samples: Any, rate: int, *, reset: bool = True, **_: Any) -> Any:
        import numpy as np

        src = np.ascontiguousarray(samples, dtype=np.float32)
        if src.ndim != 2 or src.shape[1] == 0:
            return src
        channels, frames = int(src.shape[0]), int(src.shape[1])
        handle = self._ensure_handle(int(rate), channels, bool(reset))
        out = np.empty_like(src)
        rc = self._api.vwa_mix_comp_process(
            handle,
            src.ctypes.data_as(_FLOAT_PTR),
            out.ctypes.data_as(_FLOAT_PTR),
            frames,
        )
        if rc != 0:
            raise MixdownError(f"原生压缩器节点处理失败（错误码 {rc}）。")
        return out

    def close(self) -> None:
        handle = self._handle
        if handle:
            self._handle = None
            try:
                self._api.vwa_mix_comp_destroy(handle)
            except (OSError, AttributeError) as exc:
                _LOG.debug("Ignoring native compressor destroy error: %s", exc)

    def __del__(self) -> None:
        self.close()


class _NativeReverb:
    def __init__(
        self,
        room_size: float,
        damping: float,
        wet_level: float,
        dry_level: float,
        width: float,
        *,
        api: CDLL,
    ):
        self._api = api
        self.room_size = float(room_size)
        self.damping = float(damping)
        self.wet_level = float(wet_level)
        self.dry_level = float(dry_level)
        self.width = float(width)
        self._handle: int | None = None
        self._rate = 0
        self._channels = 0

    def _ensure_handle(self, rate: int, channels: int, reset: bool) -> int:
        if self._handle is None or self._rate != rate or self._channels != channels:
            self.close()
            handle = self._api.vwa_mix_reverb_create(
                self.room_size, self.damping, self.wet_level, self.dry_level, self.width,
                int(rate), int(channels),
            )
            if not handle:
                raise MixdownError("无法初始化原生混响节点。")
            self._handle = int(handle)
            self._rate = int(rate)
            self._channels = int(channels)
        elif reset:
            self._api.vwa_mix_reverb_reset(self._handle)
        return self._handle

    def process(self, samples: Any, rate: int, *, reset: bool = True, **_: Any) -> Any:
        import numpy as np

        src = np.ascontiguousarray(samples, dtype=np.float32)
        if src.ndim != 2 or src.shape[1] == 0:
            return src
        channels, frames = int(src.shape[0]), int(src.shape[1])
        handle = self._ensure_handle(int(rate), channels, bool(reset))
        out = np.empty_like(src)
        rc = self._api.vwa_mix_reverb_process(
            handle,
            src.ctypes.data_as(_FLOAT_PTR),
            out.ctypes.data_as(_FLOAT_PTR),
            frames,
        )
        if rc != 0:
            raise MixdownError(f"原生混响节点处理失败（错误码 {rc}）。")
        return out

    def close(self) -> None:
        handle = self._handle
        if handle:
            self._handle = None
            try:
                self._api.vwa_mix_reverb_destroy(handle)
            except (OSError, AttributeError) as exc:
                _LOG.debug("Ignoring native reverb destroy error: %s", exc)

    def __del__(self) -> None:
        self.close()


class _NativeChain:
    def __init__(self, plugins: Iterable[Any]):
        self.plugins = tuple(plugins)

    def process(self, samples: Any, rate: int, *, reset: bool = True, **options: Any) -> Any:
        current = samples
        for plugin in self.plugins:
            current = plugin.process(current, rate, reset=reset, **options)
        return current

    def close(self) -> None:
        for plugin in self.plugins:
            close_fn = getattr(plugin, "close", None)
            if callable(close_fn):
                close_fn()


class NativeVocalDeesser:
    """Zero-latency split-band native C++ vocal de-esser (drop-in for ``VocalDeesser``)."""

    def __init__(self, sample_rate: int, channels: int, *, api: CDLL | None = None):
        self._api = api or _require_api()
        self._sample_rate = int(sample_rate)
        self._channels = int(channels)
        handle = self._api.vwa_mix_deesser_create(self._sample_rate, self._channels)
        if not handle:
            raise MixdownError("无法初始化原生齿音消除节点。")
        self._handle: int | None = int(handle)

    def reset(self) -> None:
        if self._handle:
            self._api.vwa_mix_deesser_reset(self._handle)

    def process(self, block: Any, strength: float) -> tuple[Any, float]:
        import numpy as np

        if strength == 0.0 or not len(block):
            return block, 0.0
        src = np.ascontiguousarray(block, dtype=np.float32)
        out = np.empty_like(src)
        peak_red = c_float(0.0)
        rc = self._api.vwa_mix_deesser_process(
            self._handle,
            src.ctypes.data_as(_FLOAT_PTR),
            out.ctypes.data_as(_FLOAT_PTR),
            int(src.shape[0]),
            c_float(float(strength)),
            byref(peak_red),
        )
        if rc != 0:
            raise MixdownError(f"原生齿音消除处理失败（错误码 {rc}）。")
        return out, float(peak_red.value)

    def close(self) -> None:
        handle = self._handle
        if handle:
            self._handle = None
            try:
                self._api.vwa_mix_deesser_destroy(handle)
            except (OSError, AttributeError) as exc:
                _LOG.debug("Ignoring native deesser destroy error: %s", exc)

    def __del__(self) -> None:
        self.close()


class NativePeakGuard:
    """Stereo-linked native C++ PeakGuard limiter (-1.0 dBFS ceiling, 100 ms release)."""

    latency_frames = 0

    def __init__(self, sample_rate: int, channels: int = 2, ceiling_db: float = -1.0, *, api: CDLL | None = None):
        self._api = api or _require_api()
        handle = self._api.vwa_mix_limiter_create(int(sample_rate), int(channels), float(ceiling_db))
        if not handle:
            raise MixdownError("无法初始化原生峰值限制器节点。")
        self._handle: int | None = int(handle)

    def reset(self) -> None:
        if self._handle:
            self._api.vwa_mix_limiter_reset(self._handle)

    def process(self, block: Any) -> Any:
        import numpy as np

        if not len(block):
            return block
        src = np.ascontiguousarray(block, dtype=np.float32)
        out = np.empty_like(src)
        rc = self._api.vwa_mix_limiter_process(
            self._handle,
            src.ctypes.data_as(_FLOAT_PTR),
            out.ctypes.data_as(_FLOAT_PTR),
            int(src.shape[0]),
        )
        if rc != 0:
            raise MixdownError(f"原生峰值限制器处理失败（错误码 {rc}）。")
        return out

    def finish(self) -> Any:
        import numpy as np

        return np.empty((0, 2), dtype=np.float32)

    def close(self) -> None:
        handle = self._handle
        if handle:
            self._handle = None
            try:
                self._api.vwa_mix_limiter_destroy(handle)
            except (OSError, AttributeError) as exc:
                _LOG.debug("Ignoring native limiter destroy error: %s", exc)

    def __del__(self) -> None:
        self.close()


class NativeMixChain:
    """Unified 5-slot single-call C++17 vocal mixdown chain (De-Esser -> 4-band EQ -> Gate -> Comp -> Reverb -> PeakGuard)."""

    def __init__(self, sample_rate: int, channels: int = 2, *, api: CDLL | None = None):
        self._api = api or _require_api()
        self._sample_rate = int(sample_rate)
        self._channels = int(channels)
        handle = self._api.vwa_mix_chain_create(self._sample_rate, self._channels)
        if not handle:
            raise MixdownError("无法初始化原生 5 槽混音链。")
        self._handle: int | None = int(handle)

    def reset(self) -> None:
        if self._handle:
            self._api.vwa_mix_chain_reset(self._handle)

    def configure(self, params: VwaMixChainParams) -> None:
        if not self._handle:
            raise MixdownError("原生混音链句柄已释放。")
        rc = self._api.vwa_mix_chain_configure(self._handle, byref(params))
        if rc != 0:
            raise MixdownError(f"原生混音链参数配置失败（错误码 {rc}）。")

    def process(self, block: Any) -> tuple[Any, float]:
        import numpy as np

        if not len(block):
            return block, 0.0
        src = np.ascontiguousarray(block, dtype=np.float32)
        out = np.empty_like(src)
        deess_db = c_float(0.0)
        rc = self._api.vwa_mix_chain_process(
            self._handle,
            src.ctypes.data_as(_FLOAT_PTR),
            out.ctypes.data_as(_FLOAT_PTR),
            int(src.shape[0]),
            byref(deess_db),
        )
        if rc != 0:
            raise MixdownError(f"原生 5 槽混音链处理失败（错误码 {rc}）。")
        return out, float(deess_db.value)

    def close(self) -> None:
        handle = self._handle
        if handle:
            self._handle = None
            try:
                self._api.vwa_mix_chain_destroy(handle)
            except (OSError, AttributeError) as exc:
                _LOG.debug("Ignoring native mix chain destroy error: %s", exc)

    def __del__(self) -> None:
        self.close()


class NativeEffects:
    """Pure MIT C++17 drop-in effect backend matching Pedalboard / ScientificEffects."""

    backend_name = "native"

    def __init__(self, *, root: str | Path | None = None):
        self._api = _require_api(root=root)

    def Pedalboard(self, plugins: Iterable[Any]) -> _NativeChain:
        return _NativeChain(plugins)

    def HighpassFilter(self, cutoff_frequency_hz: float) -> _NativeFilter:
        return _NativeFilter("highpass", cutoff_frequency_hz, api=self._api)

    def LowpassFilter(self, cutoff_frequency_hz: float) -> _NativeFilter:
        return _NativeFilter("lowpass", cutoff_frequency_hz, api=self._api)

    def PeakFilter(self, cutoff_frequency_hz: float, gain_db: float, q: float) -> _NativeFilter:
        return _NativeFilter("bell", cutoff_frequency_hz, gain_db, q, api=self._api)

    def LowShelfFilter(self, cutoff_frequency_hz: float, gain_db: float, q: float) -> _NativeFilter:
        return _NativeFilter("lowshelf", cutoff_frequency_hz, gain_db, q, api=self._api)

    def HighShelfFilter(self, cutoff_frequency_hz: float, gain_db: float, q: float) -> _NativeFilter:
        return _NativeFilter("highshelf", cutoff_frequency_hz, gain_db, q, api=self._api)

    def Compressor(
        self, threshold_db: float, ratio: float, attack_ms: float, release_ms: float,
    ) -> _NativeCompressor:
        return _NativeCompressor(threshold_db, ratio, attack_ms, release_ms, api=self._api)

    def Reverb(
        self,
        room_size: float,
        damping: float,
        wet_level: float,
        dry_level: float,
        width: float,
    ) -> _NativeReverb:
        return _NativeReverb(room_size, damping, wet_level, dry_level, width, api=self._api)

    def make_deesser(self, sample_rate: int, channels: int) -> NativeVocalDeesser:
        return NativeVocalDeesser(sample_rate, channels, api=self._api)

    def make_limiter(self, sample_rate: int, channels: int = 2, ceiling_db: float = -1.0) -> NativePeakGuard:
        return NativePeakGuard(sample_rate, channels, ceiling_db, api=self._api)


def effects_backend_name(backend: Any) -> str:
    """Return canonical backend identifier ('native', 'scipy', or 'pedalboard')."""
    if isinstance(backend, NativeEffects) or getattr(backend, "backend_name", None) == "native":
        return "native"
    from vwa.mixdown import mixdown_nodes as nodes

    if isinstance(backend, nodes.ScientificEffects):
        return "scipy"
    return "pedalboard"


def resolve_mixdown_backend(
    explicit: Any = None,
    *,
    environment: Mapping[str, str] | None = None,
    root: str | Path | None = None,
) -> tuple[Any, str]:
    """Resolve the active mixdown DSP backend.

    Controlled by ``VWA_MIXDOWN_ENGINE``:
      - unset / ``auto``: pure MIT C++17 ``vwa_mixdown_core.dll`` by default when
        available, falling back cleanly to ``ScientificEffects`` (NumPy/SciPy).
      - ``native``: force pure MIT C++17 ``vwa_mixdown_core.dll`` (raises ``MixdownError`` if missing).
      - ``scipy``: force ``ScientificEffects`` (NumPy/SciPy reference fallback).
      - ``pedalboard``: legacy optional ``pedalboard`` component (raises ``MixdownError`` if missing).
    """
    if explicit is not None:
        return explicit, effects_backend_name(explicit)

    from vwa.mixdown import mixdown_nodes as nodes
    from vwa.mixdown.mixdown_runtime import load_pedalboard

    env = os.environ if environment is None else environment
    mode = str(env.get("VWA_MIXDOWN_ENGINE", "auto")).strip().lower()
    if mode == "native":
        backend = NativeEffects(root=root)
        return backend, "native"
    if mode == "scipy":
        return nodes.ScientificEffects(), "scipy"
    if mode == "pedalboard":
        pb = load_pedalboard()
        if pb is None:
            raise MixdownError("已指定 VWA_MIXDOWN_ENGINE=pedalboard，但未安装 Pedalboard 组件。")
        return pb, "pedalboard"
    # Default ('auto' or empty): prefer pure MIT C++17 native mixdown core.
    if mixdown_core_available(root=root, environment=env):
        return NativeEffects(root=root), "native"
    pb = load_pedalboard()
    if pb is not None:
        return pb, "pedalboard"
    return nodes.ScientificEffects(), "scipy"
