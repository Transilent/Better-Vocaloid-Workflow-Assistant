"""WASAPI hot-swap auto-reconnect state guard and output device resolution.

Pure-Python domain module (zero Qt imports). Detects transient WASAPI endpoint
disconnects/stops and permits a single bounded automatic reconnect so plugging
or unplugging headphones resumes playback seamlessly without infinite loops.
"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable

from vwa.app import vwa_config
from vwa.app.vwa_paths import DATA_ROOT, resolve_component_path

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
    """Bounded 1-shot automatic reconnect controller with cooldown protection."""

    def __init__(
        self,
        *,
        max_attempts: int = 1,
        cooldown_seconds: float = 2.0,
        backoff_ms: int = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.backoff_ms = max(0, int(backoff_ms))
        self._clock = clock
        self._attempts = 0
        self._last_attempt_at = -1e9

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


def open_wasapi_output(
    dll_path: str | Path,
    sample_rate: int,
    channels: int = 2,
    capacity_frames: int = 16384,
    period_frames: int = 512,
    *,
    root: Path = DATA_ROOT,
    output_cls: Any = None,
):
    """Open shared WASAPI output with fallback to system default and a larger period."""
    from vwa.mixdown.mixdown_native_output import NativeOutput, NativeOutputError

    cls = NativeOutput if output_cls is None else output_cls
    try:
        device_index = resolve_device_index(dll_path=dll_path, root=root)
    except Exception:
        device_index = -1

    safe_period = min(max(int(period_frames), 2048), max(int(period_frames), int(capacity_frames) // 4))
    attempts: list[tuple[int, int]] = [(device_index, int(period_frames))]
    if device_index >= 0:
        attempts.append((-1, int(period_frames)))
    if safe_period > int(period_frames):
        attempts.append((-1, safe_period))

    first_error: Exception | None = None
    for idx, period in attempts:
        kwargs: dict[str, Any] = {}
        if idx >= 0:
            kwargs['device_index'] = idx
        try:
            return cls(
                dll_path,
                sample_rate=sample_rate,
                channels=channels,
                capacity_frames=capacity_frames,
                period_frames=period,
                mode='wasapi',
                **kwargs,
            )
        except NativeOutputError as exc:
            if first_error is None:
                first_error = exc
            continue
    assert first_error is not None
    raise first_error


def make_wasapi_output(
    dll_path: str | Path,
    sample_rate: int,
    channels: int = 2,
    buffer_frames: int = 16384,
    period_frames: int = 512,
    *,
    root: Path = DATA_ROOT,
):
    """Create a NativeOutput bound to the user's configured WASAPI device (or system default)."""
    return open_wasapi_output(
        dll_path,
        sample_rate=sample_rate,
        channels=channels,
        capacity_frames=buffer_frames,
        period_frames=period_frames,
        root=root,
    )
