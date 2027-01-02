"""WASAPI hot-swap auto-reconnect state guard and output device resolution.

Pure-Python domain module (zero Qt imports). Detects transient WASAPI endpoint
disconnects/stops and permits a single bounded automatic reconnect so plugging
or unplugging headphones resumes playback seamlessly without infinite loops.
"""
from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Any, Callable

from vwa.app import vwa_config
from vwa.app.vwa_paths import DATA_ROOT, resolve_component_path

_LOG = logging.getLogger(__name__)

_AUDIO_BUFFER_PROFILES: dict[str, tuple[int, int, int]] = {
    'low': (256, 256, 8192),
    'balanced': (512, 512, 16384),
    'safe': (1024, 1024, 32768),
}

_RECOVERABLE_KEYWORDS = (
    'disconnected',
    'stopped unexpectedly',
    'stopped responding',
    'device stopped',
    'device_stop',
    'wasapi playback device',
    'endpoint',
    'audclnt_e_device_invalidated',
    'audclnt_e_device_in_use',
    'audclnt_e_endpoint_create_failed',
    'ma_device_init',
    'ma_device_start',
    'interrupted',
)


def is_recoverable_device_error(message: Any) -> bool:
    text = str(message or '').strip().lower()
    if not text:
        return False
    return any(keyword in text for keyword in _RECOVERABLE_KEYWORDS)


class DeviceReconnectGuard:
    """Bounded automatic reconnect controller with exponential backoff and cooldown protection."""

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        cooldown_seconds: float = 1.5,
        backoff_ms: int = 300,
        max_backoff_ms: int = 3000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._base_backoff_ms = max(0, int(backoff_ms))
        self._max_backoff_ms = max(self._base_backoff_ms, int(max_backoff_ms))
        self._clock = clock
        self._attempts = 0
        self._last_attempt_at = -1e9

    @property
    def backoff_ms(self) -> int:
        if self._attempts <= 1:
            return self._base_backoff_ms
        return min(self._max_backoff_ms, self._base_backoff_ms * (2 ** (self._attempts - 1)))

    def should_attempt(self, message: Any) -> bool:
        if not is_recoverable_device_error(message):
            return False
        now = self._clock()
        if now - self._last_attempt_at > max(self.cooldown_seconds * 4.0, 10.0):
            self._attempts = 0
        if self._attempts >= self.max_attempts:
            return False
        if now - self._last_attempt_at < self.cooldown_seconds:
            return False
        return True

    def mark_attempt(self) -> int:
        self._attempts += 1
        self._last_attempt_at = self._clock()
        return self._attempts

    def reset(self) -> None:
        self._attempts = 0


def list_wasapi_devices(dll_path: str | Path | None = None, *, root: Path = DATA_ROOT) -> list[dict[str, Any]]:
    """Return available WASAPI playback endpoints, always starting with default option."""
    if dll_path:
        target = Path(dll_path)
    else:
        direct = Path(root).resolve() / 'components' / 'native-audio' / 'vwa_native_output.dll'
        target = direct if direct.is_file() else resolve_component_path('components/native-audio/vwa_native_output.dll')
    devices: list[dict[str, Any]] = []
    if target.is_file():
        try:
            from vwa.mixdown.mixdown_native_output import list_output_devices
            devices = list_output_devices(target)
        except (OSError, RuntimeError, ValueError):
            devices = []
    return devices


def resolve_device_index(
    preferred_name: str | None = None,
    *,
    devices: list[dict[str, Any]] | None = None,
    dll_path: str | Path | None = None,
    root: Path = DATA_ROOT,
) -> int:
    """Resolve configured audio_output_device name to a WASAPI index (-1 = system default)."""
    if preferred_name is None:
        cfg, _ = vwa_config.load_validated_config(root=root, persist_migration=False)
        preferred_name = str(cfg.get('audio_output_device') or '').strip()
    name = str(preferred_name or '').strip()
    if not name or name.lower() in ('default', 'auto', 'system'):
        return -1
    rows = list_wasapi_devices(dll_path, root=root) if devices is None else devices
    folded = name.casefold()
    for row in rows:
        if str(row.get('name') or '').strip().casefold() == folded:
            try:
                return int(row['index'])
            except (KeyError, TypeError, ValueError):
                return -1
    return -1


def resolve_audio_output_profile(root: Path = DATA_ROOT) -> dict[str, Any]:
    """Resolve configured audio buffer profile and WASAPI share mode."""
    try:
        cfg, _ = vwa_config.load_validated_config(root=root, persist_migration=False)
    except Exception:
        cfg = {}
    name = str(cfg.get('audio_buffer_profile') or 'balanced').strip().lower()
    period_frames, block_frames, capacity_frames = _AUDIO_BUFFER_PROFILES.get(
        name, _AUDIO_BUFFER_PROFILES['balanced']
    )
    share_mode = 'exclusive' if cfg.get('audio_exclusive_mode') is True else 'shared'
    return {
        'period_frames': int(period_frames),
        'block_frames': int(block_frames),
        'capacity_frames': int(capacity_frames),
        'share_mode': share_mode,
    }


def open_wasapi_output(
    dll_path: str | Path,
    sample_rate: int,
    channels: int = 2,
    capacity_frames: int | None = None,
    period_frames: int | None = None,
    *,
    share_mode: str | None = None,
    root: Path = DATA_ROOT,
    output_cls: Any = None,
):
    """Open WASAPI output with graceful exclusive->shared, default-device, and period fallbacks."""
    from vwa.mixdown.mixdown_native_output import NativeOutput, NativeOutputError

    cls = NativeOutput if output_cls is None else output_cls
    profile = resolve_audio_output_profile(root=root)
    resolved_capacity = int(profile['capacity_frames'] if capacity_frames is None else capacity_frames)
    resolved_period = int(profile['period_frames'] if period_frames is None else period_frames)
    resolved_share = str(profile['share_mode'] if share_mode is None else share_mode).strip().lower()
    if resolved_share not in ('shared', 'exclusive'):
        resolved_share = 'shared'

    try:
        device_index = resolve_device_index(dll_path=dll_path, root=root)
    except Exception:
        device_index = -1

    safe_period = min(max(resolved_period, 2048), max(resolved_period, resolved_capacity // 4))
    attempts: list[tuple[int, int, str]] = []

    def _add_attempt(idx: int, period: int, mode: str) -> None:
        item = (idx, period, mode)
        if period > 0 and period <= resolved_capacity and item not in attempts:
            attempts.append(item)

    if resolved_share == 'exclusive':
        _add_attempt(device_index, resolved_period, 'exclusive')
        _add_attempt(device_index, resolved_period, 'shared')
    else:
        _add_attempt(device_index, resolved_period, 'shared')
    if device_index >= 0:
        _add_attempt(-1, resolved_period, 'shared')
    if safe_period > resolved_period:
        _add_attempt(-1, safe_period, 'shared')
    # If larger user buffer profiles (e.g. safe=1024/2048) fail on a strict WASAPI driver,
    # also fall back through the standard 512-frame balanced period and 256-frame period.
    _add_attempt(-1, 512, 'shared')
    _add_attempt(-1, 256, 'shared')

    first_error: Exception | None = None
    for idx, period, mode in attempts:
        kwargs: dict[str, Any] = {'share_mode': mode}
        if idx >= 0:
            kwargs['device_index'] = idx
        try:
            opened = cls(
                dll_path,
                sample_rate=sample_rate,
                channels=channels,
                capacity_frames=resolved_capacity,
                period_frames=period,
                mode='wasapi',
                **kwargs,
            )
            if resolved_share == 'exclusive' and mode == 'shared':
                _LOG.warning(
                    'WASAPI exclusive mode failed (%s); fell back to shared mode (device=%s, period=%s)',
                    first_error,
                    idx,
                    period,
                )
            return opened
        except NativeOutputError as exc:
            if first_error is None:
                first_error = exc
            continue
    assert first_error is not None
    raise first_error


def classify_wasapi_error_hint(error: Any) -> str:
    """Return a concise, privacy-safe user hint for a WASAPI NativeOutputError."""
    text = str(error or '').casefold()
    if any(token in text for token in ('in use', 'busy', 'device_in_use', '(-302)', '(-11)')):
        return '输出设备可能正被 OpenUtau 或其他独占音频软件占用，请关闭后重试。'
    if any(token in text for token in ('no_device', 'not found', 'unavailable', '(-301)', '(-10)')):
        return '未检测到可用的系统默认播放设备，请在 Windows 声音设置或硬件设置中重新选择输出设备。'
    if any(token in text for token in ('format', 'sample', 'period', '(-304)', '(-303)', 'invalid')):
        return '当前缓冲档位或采样率与声卡不兼容，请将缓冲档位切回“标准均衡”或切换输出设备后重试。'
    return '请检查输出设备是否可用、关闭独占音频软件，或将缓冲档位切回“标准均衡”。'


def make_wasapi_output(
    dll_path: str | Path,
    sample_rate: int,
    channels: int = 2,
    buffer_frames: int | None = None,
    period_frames: int | None = None,
    *,
    share_mode: str | None = None,
    root: Path = DATA_ROOT,
):
    """Create a NativeOutput bound to the user's configured WASAPI device and buffer profile."""
    return open_wasapi_output(
        dll_path,
        sample_rate=sample_rate,
        channels=channels,
        capacity_frames=buffer_frames,
        period_frames=period_frames,
        share_mode=share_mode,
        root=root,
    )
