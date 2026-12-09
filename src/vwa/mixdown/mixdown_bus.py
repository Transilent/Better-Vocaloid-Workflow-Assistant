"""Vocal and backing nodes, source state, and per-block mix diagnostics."""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, replace
import hashlib
import json
import logging

_LOG = logging.getLogger(__name__)
import math
import os
from pathlib import Path
import threading
from typing import Any, Mapping
import uuid

from vwa.app.vwa_io import atomic_json
from vwa.mixdown import mixdown_nodes as nodes, mixdown_request as request_contract
from vwa.mixdown.mixdown_ffmpeg import MixdownError, _ffmpeg_executable
from vwa.mixdown.mixdown_native_core import resolve_mixdown_backend
from vwa.mixdown.mixdown_runtime import load_pedalboard
from vwa.mixdown import mixdown_sources as audition


OUTPUT_STAGE = "pre_limiter"
OUTPUT_SCHEMA = "vwa.audio_mixdown.pre-limiter-session/v1"
TELEMETRY_SCHEMA = "vwa.audio_mixdown.realtime-telemetry/v1"
TELEMETRY_BLOCK_SCHEMA = "vwa.audio_mixdown.realtime-telemetry-block/v1"
TELEMETRY_SOURCE = "realtime_dsp"
TELEMETRY_HISTORY_BLOCKS = 256
TELEMETRY_SPECTRUM_INTERVAL_MS = audition.AUDITION_SPECTRUM_INTERVAL_MS
REALTIME_DEFAULT_WARMUP_MAX_SECONDS = 0.5
SLOT_WARMUP_SECONDS = .18
DEESSER_WARMUP_SECONDS = .45
REVERB_WARMUP_SECONDS = 1.5
MAX_PREPARED_DRIFT_SECONDS = .05
SLOT_FADE_SECONDS = .005
TRACK_SLOTS = ("deesser", "eq", "gate", "compressor", "track_room")
BUS_REVERB = (-1, "bus_reverb")
_SlotKey = tuple[int, str]
_SlotSignatures = dict[_SlotKey, tuple | None]


@dataclass
class _EffectSlot:
    plugin: Any = None
    warnings: tuple[str, ...] = ()
    first: bool = True


@dataclass
class _SlotTransition:
    previous: _EffectSlot
    amount: float
    prior_fade: _SlotTransition | None = None
    frames_done: int = 0


@dataclass(frozen=True)
class _PreparedParameters:
    owner: object
    settings: request_contract._Settings
    options: Any
    reduction_track: int | None
    base_structure: _SlotSignatures
    structure: _SlotSignatures
    slots: dict[_SlotKey, _EffectSlot]
    position: int
    warmup_frames: int
    source_end: int
    duration: int
    reverb_edc: dict[str, Any] | None


@dataclass(frozen=True)
class _PreparedSeek:
    owner: object
    frame: int
    preroll_frames: int | None
    settings: request_contract._Settings
    options: Any
    structure: _SlotSignatures
    duration: int
    slots: dict[_SlotKey, _EffectSlot]
    last_warmup: dict[str, Any]


def _reduction_track(request, settings):
    index = request.get("monitor_reduction_vocal")
    if index is None:
        return None
    if (type(index) is not int or not 0 <= index < len(settings.vocals)
            or settings.vocals[index].deess_strength <= 0.0):
        raise ValueError("只听削减需要一条已启用柔化齿音的歌声轨。")
    return index

MIN_STATEFUL_BLOCK_FRAMES = 4
MONO_UPNMIX_DBFS = -3.010299956639812
MONO_UPNMIX_GAIN = 10.0 ** (MONO_UPNMIX_DBFS / 20.0)
MONO_ROUTING_NOTE = (
    "Mono sources are decoded once into equal stereo channels. FFmpeg's "
    "energy-preserving mono-to-stereo upmix applies -3.0103 dB per channel; "
    "the stereo playback bus therefore preserves the mono source's total "
    "energy before pan, width, and effects."
)


def _peak_dbfs(block: Any, numpy: Any) -> float:
    samples = numpy.asarray(block)
    peak = float(numpy.max(numpy.abs(samples), initial=0.0)) if samples.size else 0.0
    return (max(nodes.SILENCE_DBFS, 20.0 * math.log10(peak))
            if peak > 0.0 else nodes.SILENCE_DBFS)


def _rms_dbfs(block: Any, numpy: Any) -> float:
    samples = numpy.asarray(block)
    if not samples.size:
        return nodes.SILENCE_DBFS
    square = numpy.square(samples, dtype=numpy.float64)
    power = float(numpy.mean(square, dtype=numpy.float64))
    rms = math.sqrt(max(0.0, power))
    return (max(nodes.SILENCE_DBFS, 20.0 * math.log10(rms))
            if rms > 0.0 else nodes.SILENCE_DBFS)


def _meter(block: Any, numpy: Any) -> dict[str, float]:
    return {
        "peak_dbfs": round(_peak_dbfs(block, numpy), 4),
        "rms_dbfs": round(_rms_dbfs(block, numpy), 4),
    }


def _gr_metrics(before: Any, after: Any, numpy: Any) -> dict[str, float]:
    input_rms = _rms_dbfs(before, numpy)
    output_rms = _rms_dbfs(after, numpy)
    input_peak = _peak_dbfs(before, numpy)
    output_peak = _peak_dbfs(after, numpy)
    return {
        "gr_db": round(max(0.0, input_rms - output_rms), 4),
        "gr_peak_db": round(max(0.0, input_peak - output_peak), 4),
        "input_rms_dbfs": round(input_rms, 4),
        "output_rms_dbfs": round(output_rms, 4),
    }


def _power_from_dbfs(value: float) -> float:
    return 10.0 ** (float(value) / 10.0)


def _merge_meter(values: list[tuple[dict[str, float], int]]) -> dict[str, float]:
    total = sum(max(0, int(frames)) for _, frames in values)
    if total <= 0:
        return {"peak_dbfs": nodes.SILENCE_DBFS, "rms_dbfs": nodes.SILENCE_DBFS}
    peak = max(float(value.get("peak_dbfs", nodes.SILENCE_DBFS)) for value, _ in values)
    power = sum(_power_from_dbfs(value.get("rms_dbfs", nodes.SILENCE_DBFS))
                * max(0, int(frames)) for value, frames in values) / total
    rms = 10.0 * math.log10(max(power, 10.0 ** (nodes.SILENCE_DBFS / 10.0)))
    return {"peak_dbfs": round(peak, 4), "rms_dbfs": round(rms, 4)}


def _reverb_levels(send_meter, wet_meter, dry_meter):
    wet_rms, dry_rms = wet_meter["rms_dbfs"], dry_meter["rms_dbfs"]
    wet_power = _power_from_dbfs(wet_rms) if wet_rms > nodes.SILENCE_DBFS else 0.0
    dry_power = _power_from_dbfs(dry_rms) if dry_rms > nodes.SILENCE_DBFS else 0.0
    return {
        "send_meter": send_meter, "wet_meter": wet_meter, "dry_meter": dry_meter,
        "send_peak_dbfs": send_meter["peak_dbfs"],
        "send_rms_dbfs": send_meter["rms_dbfs"],
        "wet_peak_dbfs": wet_meter["peak_dbfs"], "wet_rms_dbfs": wet_rms,
        "dry_rms_dbfs": dry_rms,
        "measured_wet_fraction": round(wet_power / (wet_power + dry_power), 6)
        if wet_power + dry_power else None,
        "wet_to_dry_db": round(wet_rms - dry_rms, 4) if wet_power and dry_power else None,
        "level_ratio_method": "reverb_return_energy_fraction",
        "method": "aligned_processed_wet_return",
        "source": "actual_reverb_send_dsp_output_and_dry_input",
    }


def _merge_gr(values: list[tuple[dict[str, Any], int]]) -> dict[str, Any]:
    total = sum(max(0, int(frames)) for _, frames in values)
    if total <= 0:
        return {"gr_db": 0.0, "gr_peak_db": 0.0}
    input_power = sum(_power_from_dbfs(value.get("input_rms_dbfs", nodes.SILENCE_DBFS))
                      * max(0, int(frames)) for value, frames in values) / total
    output_power = sum(_power_from_dbfs(value.get("output_rms_dbfs", nodes.SILENCE_DBFS))
                       * max(0, int(frames)) for value, frames in values) / total
    gr = 10.0 * math.log10(max(input_power, 1.0e-30) / max(output_power, 1.0e-30))
    result = dict(values[-1][0])
    result["gr_db"] = round(max(0.0, gr), 4)
    result["gr_peak_db"] = round(max(
        float(value.get("gr_peak_db", 0.0)) for value, _ in values
    ), 4)
    result["input_rms_dbfs"] = round(
        10.0 * math.log10(max(input_power, 1.0e-30)), 4
    )
    result["output_rms_dbfs"] = round(
        10.0 * math.log10(max(output_power, 1.0e-30)), 4
    )
    return result


class _LiveSpectrumAnalyzer:
    """Overlap 100 ms Hann windows to report the actual EQ taps at 30 Hz."""

    def __init__(self, sample_rate: int, channels: int, numpy: Any) -> None:
        self.numpy = numpy
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.interval_seconds = TELEMETRY_SPECTRUM_INTERVAL_MS / 1000.0
        self.hop_frames = max(1, int(round(self.sample_rate * self.interval_seconds)))
        wanted_window = max(1, round(self.sample_rate * audition.AUDITION_SPECTRUM_WINDOW_MS / 1000.0))
        requested_fft = 1 << max(0, wanted_window - 1).bit_length()
        self.fft_size = max(
            audition.AUDITION_SPECTRUM_MIN_FFT_SIZE,
            min(audition.AUDITION_SPECTRUM_MAX_FFT_SIZE, requested_fft),
        )
        self.window_samples = min(wanted_window, self.fft_size)
        self.hop_frames = min(self.hop_frames, self.window_samples)
        self.window = numpy.hanning(self.window_samples).astype(numpy.float64)
        self._window_gain = float(numpy.sum(self.window))
        frequencies = numpy.fft.rfftfreq(
            self.fft_size, d=1.0 / float(self.sample_rate)
        )
        maximum = min(audition.AUDITION_SPECTRUM_MAX_HZ, float(frequencies[-1]) * 0.98)
        minimum = min(audition.AUDITION_SPECTRUM_MIN_HZ, maximum)
        available = numpy.flatnonzero(
            (frequencies >= minimum) & (frequencies <= maximum)
        ).astype(numpy.int64)
        if not len(available):
            available = numpy.flatnonzero(frequencies > 0.0).astype(numpy.int64)
        if not len(available):
            available = numpy.asarray([0], dtype=numpy.int64)
        if len(available) > audition.AUDITION_SPECTRUM_MAX_BINS:
            low = float(frequencies[int(available[0])])
            high = float(frequencies[int(available[-1])])
            targets = numpy.geomspace(
                low, high, num=audition.AUDITION_SPECTRUM_MAX_BINS
            )
            centers = numpy.searchsorted(frequencies, targets, side="left")
            centers = numpy.clip(centers, int(available[0]), int(available[-1]))
            selected = numpy.unique(centers.astype(numpy.int64))
        else:
            selected = available
        self.available_indices = available
        self.selected_indices = selected.astype(numpy.int64)
        self.frequencies_hz = frequencies[self.selected_indices]
        available_frequencies = frequencies[available]
        if len(self.frequencies_hz) > 1:
            band_edges = numpy.sqrt(
                self.frequencies_hz[:-1] * self.frequencies_hz[1:]
            )
            band_ids = numpy.searchsorted(
                band_edges, available_frequencies, side="left"
            )
            band_ids = numpy.clip(
                band_ids, 0, len(self.frequencies_hz) - 1
            ).astype(numpy.int64)
        else:
            band_ids = numpy.zeros(len(available), dtype=numpy.int64)
        counts = numpy.bincount(
            band_ids, minlength=len(self.frequencies_hz)
        ).astype(numpy.int64)
        self.band_offsets = numpy.concatenate((
            numpy.asarray([0], dtype=numpy.int64), numpy.cumsum(counts),
        ))
        self._frequency_labels = numpy.round(self.frequencies_hz, audition.AUDITION_SPECTRUM_FREQUENCY_DECIMALS).tolist()
        self._before = numpy.empty((self.window_samples, self.channels), dtype=numpy.float32)
        self._after = numpy.empty_like(self._before)
        self._filled = 0
        self._window_start = None
        self.last: dict[str, Any] | None = None

    def reset(self) -> None:
        self._filled = 0
        self._window_start = None
        self.last = None

    def _analyze(self, start: int) -> dict[str, Any]:
        numpy = self.numpy
        gain = self._window_gain
        if gain <= 0.0:
            return {}
        selected = []
        for source in (self._before, self._after):
            windowed = source * self.window[:, None]
            spectrum = numpy.fft.rfft(windowed, n=self.fft_size, axis=0)
            magnitudes = numpy.abs(spectrum) * (2.0 / gain)
            amplitudes = numpy.sqrt(numpy.mean(numpy.square(magnitudes), axis=1))
            available = amplitudes[self.available_indices]
            reduced = numpy.maximum.reduceat(available, self.band_offsets[:-1])
            floor = 10.0 ** (nodes.SILENCE_DBFS / 20.0)
            values = 20.0 * numpy.log10(numpy.maximum(reduced, floor))
            selected.append(numpy.maximum(float(nodes.SILENCE_DBFS), values))
        before, after = [numpy.round(values, audition.AUDITION_SPECTRUM_DB_DECIMALS).tolist()
                         for values in selected]
        return {
            "schema": "vwa.audio_mixdown.realtime-eq-spectrum/v1",
            "source": "dsp_fft_pre_post_eq",
            "method": "hann_rfft_power_band_max",
            "frequency_hz": list(self._frequency_labels),
            "before_dbfs": before,
            "after_dbfs": after,
            "bins": len(before),
            "window_start_frame": int(start),
            "window_end_frame": int(start + self._filled),
            "interval_ms": float(TELEMETRY_SPECTRUM_INTERVAL_MS),
            "fft_size": int(self.fft_size),
            "sample_rate": int(self.sample_rate),
            "before_stage": "vocal_bus_after_gain_pan_pre_eq",
            "after_stage": "vocal_bus_after_eq_before_compressor",
        }

    def feed(self, frame_start: int, before: Any, after: Any) -> None:
        numpy = self.numpy
        before_values = numpy.asarray(before)
        after_values = numpy.asarray(after)
        if before_values.shape != after_values.shape or before_values.ndim != 2:
            raise ValueError("EQ telemetry taps must have matching 2-D shapes")
        if self._window_start is not None and int(frame_start) != self._window_start + self._filled:
            self.reset()  # Never bridge missing input or a seek with a made-up window.
        offset = 0
        while offset < len(before_values):
            if self._window_start is None:
                self._window_start = int(frame_start) + offset
            take = min(len(before_values) - offset, self.window_samples - self._filled)
            self._before[self._filled:self._filled + take] = before_values[offset:offset + take]
            self._after[self._filled:self._filled + take] = after_values[offset:offset + take]
            self._filled += take
            offset += take
            if self._filled == self.window_samples:
                self.last = self._analyze(int(self._window_start))
                keep = self.window_samples - self.hop_frames
                self._before[:keep] = self._before[self.hop_frames:]
                self._after[:keep] = self._after[self.hop_frames:]
                self._filled = keep
                self._window_start += self.hop_frames

    def payload(self) -> dict[str, Any]:
        if self.last is not None:
            return dict(self.last)
        return {
            "schema": "vwa.audio_mixdown.realtime-eq-spectrum/v1",
            "source": "dsp_fft_pre_post_eq",
            "method": "hann_rfft_power_band_max",
            "frequency_hz": list(self._frequency_labels),
            "before_dbfs": [],
            "after_dbfs": [],
            "bins": int(len(self.frequencies_hz)),
            "window_start_frame": None,
            "window_end_frame": None,
            "interval_ms": float(TELEMETRY_SPECTRUM_INTERVAL_MS),
            "fft_size": int(self.fft_size),
            "sample_rate": int(self.sample_rate),
            "before_stage": "vocal_bus_after_gain_pan_pre_eq",
            "after_stage": "vocal_bus_after_eq_before_compressor",
        }


def merge_telemetry_blocks(blocks: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Merge contiguous DSP block taps without inventing sparse values."""
    if not blocks:
        return None
    start = min(int(block["frame_start"]) for block in blocks)
    end = max(int(block["frame_end"]) for block in blocks)
    frame_count = max(0, end - start)
    track_values: dict[tuple[str, int], list[tuple[Mapping[str, Any], int]]] = {}
    bus_values: list[tuple[Mapping[str, Any], int]] = []
    compressor_values: list[tuple[Mapping[str, Any], int]] = []
    send_values: list[tuple[Mapping[str, Any], int]] = []
    wet_values: list[tuple[Mapping[str, Any], int]] = []
    dry_values: list[tuple[Mapping[str, Any], int]] = []
    for block in blocks:
        count = max(0, int(block["frame_end"]) - int(block["frame_start"]))
        for row in block.get("tracks", ()):
            key = (str(row["role"]), int(row["index"]))
            track_values.setdefault(key, []).append((row, count))
        bus = block.get("bus", {}).get("pre_limiter")
        if isinstance(bus, Mapping):
            bus_values.append((bus, count))
        compressor = block.get("dynamics", {}).get("compressor")
        if isinstance(compressor, Mapping):
            compressor_values.append((compressor, count))
        reverb = block.get("reverb", {}).get("live")
        if isinstance(reverb, Mapping):
            send = reverb.get("send_meter")
            wet = reverb.get("wet_meter")
            dry = reverb.get("dry_meter")
            if isinstance(send, Mapping):
                send_values.append((send, count))
            if isinstance(wet, Mapping):
                wet_values.append((wet, count))
            if isinstance(dry, Mapping):
                dry_values.append((dry, count))
    tracks = []
    for (role, index), values in sorted(
            track_values.items(), key=lambda item: (item[0][0] != "vocal", item[0][1])):
        first = dict(values[-1][0])
        meter = _merge_meter([(value, frames) for value, frames in values])
        first.update(meter)
        for name in ("left_dbfs", "right_dbfs"):
            if any(name in value for value, _ in values):
                first[name] = max(value.get(name, nodes.SILENCE_DBFS) for value, _ in values)
        first["audible"] = any(bool(value.get("audible", False)) for value, _ in values)
        first["gr_db"] = round(max(float(value.get("gr_db", 0.0)) for value, _ in values), 4)
        if first.get("deess_gr_db") is not None:
            first["deess_gr_db"] = max(value.get("deess_gr_db") or 0.0 for value, _ in values)
        tracks.append(first)
    spectrum = None
    for block in reversed(blocks):
        candidate = block.get("spectrum")
        if isinstance(candidate, Mapping) and candidate.get("window_end_frame") is not None:
            spectrum = dict(candidate)
            break
    if spectrum is None:
        candidate = next((block.get("spectrum") for block in reversed(blocks)
                          if isinstance(block.get("spectrum"), Mapping)), None)
        spectrum = dict(candidate or {})
    reverb_blocks = [block.get("reverb", {}) for block in blocks
                     if isinstance(block.get("reverb"), Mapping)]
    reverb = dict(reverb_blocks[-1]) if reverb_blocks else {"enabled": False}
    send_meter = _merge_meter(send_values)
    wet_meter = _merge_meter(wet_values)
    dry_meter = _merge_meter(dry_values)
    reverb["live"] = _reverb_levels(send_meter, wet_meter, dry_meter)
    compressor = _merge_gr([(value, frames) for value, frames in compressor_values])
    compressor.setdefault("enabled", bool(compressor_values and compressor_values[-1][0].get("enabled")))
    compressor["scope"] = "shared_vocal_bus"
    compressor["method"] = "aligned_rms_db_difference"
    return {
        "schema": TELEMETRY_BLOCK_SCHEMA,
        "source": TELEMETRY_SOURCE,
        "frame_start": int(start),
        "frame_end": int(end),
        "frame_count": int(frame_count),
        "sample_rate": int(blocks[0]["sample_rate"]),
        "channels": int(blocks[0]["channels"]),
        "tracks": tracks,
        "bus": {"pre_limiter": _merge_meter(bus_values)},
        "dynamics": {"compressor": compressor},
        "spectrum": spectrum,
        "reverb": reverb,
    }


def _process_exact(plugin: Any, block: Any, sample_rate: int, first: bool,
                   numpy: Any, *, allow_terminal_padding: bool = False) -> Any:
    """Process a continuous block without advancing hidden zero padding.

    Pedalboard 0.9.26 uses its smaller array dimension for channel inference.
    Shapes ``(2, 1)`` and ``(2, 2)`` are therefore ambiguous.  Continuous
    stateful blocks use an explicit minimum of four frames, where the channel
    dimension is unambiguously smaller.  A final 1–3 frame block that reaches
    ``duration_frames`` may use the shared padding helper because no later
    processor state exists.  Any hidden padding in a continuous block is
    rejected instead of silently advancing FX history.
    """
    frames = len(block)
    if frames < MIN_STATEFUL_BLOCK_FRAMES:
        if not allow_terminal_padding:
            raise ValueError(
                "连续 PRE-LIMITER 块必须至少 "
                + str(MIN_STATEFUL_BLOCK_FRAMES) + " 帧。"
            )
        return nodes._pedalboard_process(
            plugin, block, sample_rate, first, numpy,
        )
    if frames >= 32:
        return nodes._pedalboard_process(
            plugin, block, sample_rate, first, numpy,
        )
    channels = block.shape[1]
    source = numpy.ascontiguousarray(block.T, dtype=numpy.float32)
    output = plugin.process(
        source,
        sample_rate,
        buffer_size=nodes.PEDALBOARD_BUFFER_SIZE,
        reset=first,
    )
    output = numpy.asarray(output, dtype=numpy.float32)
    if output.ndim != 2 or output.shape[0] != channels or output.shape[1] < frames:
        raise MixdownError("Pedalboard 返回的音频形状异常，已停止输出。")
    output = output[:, :frames].T
    if not numpy.isfinite(output).all():
        raise ValueError("人声处理产生了 NaN 或无穷大采样，已停止输出。")
    return numpy.ascontiguousarray(output, dtype=numpy.float32)


class _ExactDelayedProcessor(audition._DelayedProcessor):
    """Reuse audition delay state while avoiding sub-32-frame padding."""

    def process(self, block: Any, sample_rate: int, first: bool,
                numpy: Any, *, allow_terminal_padding: bool = False) -> Any:
        if self.delay_frames <= 0:
            return _process_exact(
                self.plugin, block, sample_rate, first, numpy,
                allow_terminal_padding=allow_terminal_padding,
            )
        combined = numpy.concatenate((self.carry, block), axis=0)
        current = combined[:len(block)]
        self.carry = numpy.ascontiguousarray(
            combined[len(block):], dtype=numpy.float32,
        )
        return _process_exact(
            self.plugin, current, sample_rate, first, numpy,
            allow_terminal_padding=allow_terminal_padding,
        )


def _track_room_plugin(pedalboard, sample_rate, room, decay, low, high):
    size, damping = {'small': (.26, .64), 'wide': (.82, .42), 'plate': (.58, .25)}[room]
    return pedalboard.Pedalboard([
        pedalboard.HighpassFilter(cutoff_frequency_hz=low),
        pedalboard.LowpassFilter(cutoff_frequency_hz=min(high, sample_rate * .46)),
        pedalboard.Reverb(room_size=min(.99, size * (.60 + .7 * decay)),
                          damping=damping, wet_level=1., dry_level=0., width=.9),
    ])


def measure_track_reverb(room, decay, delay, low, high, sample_rate, cache_root):
    """Measure an independent copy of the selected track's actual effects."""
    from types import SimpleNamespace
    import numpy

    pedalboard, backend_name = resolve_mixdown_backend()
    kernel = lambda: _track_room_plugin(pedalboard, sample_rate, room, decay, low, high)
    measured = _measure_reverb_edc_chunked(
        pedalboard, SimpleNamespace(reverb_profile=room), sample_rate, cache_root, numpy, delay,
        kernel=kernel, extra_signature={'scope': 'track', 'decay': decay, 'low': low, 'high': high,
                                        'backend': backend_name},
    )
    return {**measured, 'available': True}


def _measure_reverb_edc_chunked(pedalboard: Any, settings: Any,
                               sample_rate: int, cache_root: Path,
                               numpy: Any, predelay_ms: float, *, kernel=None,
                               extra_signature=None) -> dict[str, Any]:
    """Measure the configured kernel using bounded 4096-frame native calls.

    This belongs to the isolated DSP worker's control path, never the GUI or
    device callback. Reuse the shared cache identity and preserve filter state
    between chunks.
    """
    signature = audition._edc_signature(
        settings.reverb_profile, predelay_ms, sample_rate
    )
    if extra_signature:
        signature.update(extra_signature)
    key = audition._edc_key(signature)
    digest = hashlib.sha256(
        json.dumps(signature, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:20]
    analysis_dir = Path(cache_root) / "analysis"
    cache_path = analysis_dir / ("reverb-edc-%s.json" % digest)
    try:
        cached = audition._valid_edc(
            json.loads(cache_path.read_text(encoding="utf-8")), signature, key,
        )
    except (OSError, ValueError):
        cached = None
    if cached is not None:
        cached["cache_hit"] = True
        return cached
    if kernel is None:
        room_size, damping = {"small": (.25, .65), "natural": (.58, .52), "wide": (.82, .42)}[settings.reverb_profile]
        reverb = pedalboard.Reverb(room_size=room_size, damping=damping,
                                  wet_level=1., dry_level=0., width=.9)
    else:
        reverb = kernel()
    predelay_frames = nodes._predelay_frames(predelay_ms, sample_rate)
    frames = max(
        64, predelay_frames + int(round(
            audition.AUDITION_EDC_TAIL_SECONDS * sample_rate
        )),
    )
    impulse = numpy.zeros((frames, 2), dtype=numpy.float32)
    impulse[min(predelay_frames, frames - 1), :] = numpy.float32(1.0)
    parts = []
    for start in range(0, frames, 4096):
        count = min(4096, frames - start)
        parts.append(_process_exact(
            reverb, impulse[start:start + count], sample_rate,
            start == 0, numpy,
        ))
    wet = numpy.concatenate(parts, axis=0)
    energy = numpy.mean(numpy.square(wet.astype(numpy.float64)), axis=1)
    reverse = numpy.cumsum(energy[::-1])[::-1]
    reference = float(reverse[0]) if len(reverse) else 0.0
    if reference <= 0.0:
        raise MixdownError("混响脉冲测试没有测得可分析的尾音。")
    curve = 10.0 * numpy.log10(numpy.maximum(reverse / reference, 1e-12))
    curve = numpy.clip(
        curve, audition.AUDITION_EDC_MIN_DB, 0.0
    )
    curve[0] = min(0.0, float(curve[0]))
    points = max(2, int(round(
        audition.AUDITION_EDC_TAIL_SECONDS * audition.AUDITION_EDC_HZ
    )) + 1)
    indices = numpy.rint(numpy.linspace(0, frames - 1, points)).astype(numpy.int64)
    measured = {
        "schema": audition.REVERB_EDC_SCHEMA,
        "measured": True,
        "profile": settings.reverb_profile,
        "predelay_ms": float(predelay_ms),
        "sample_rate": int(sample_rate),
        "key": key,
        "signature": signature,
        "curve_range_db": [audition.AUDITION_EDC_MIN_DB, 0.0],
        "time_seconds": [
            round(float(index) / float(sample_rate), 6) for index in indices
        ],
        "edc_db": [round(float(item), 4) for item in curve[indices]],
        "cache_hit": False,
    }
    try:
        atomic_json(cache_path, measured)
    except OSError:
        pass
    return measured


class VocalBus:
    """Stateful track processing behind the final mix graph.

    The public block contract is intentionally small:

    ``render(frames)`` returns exactly ``(frames, 2)`` float32 samples and
    advances ``position_frame`` by the same count.  Samples after the complete
    source/reverb budget are exact zeros.  ``seek`` performs source seeking and
    optional graph warm-up synchronously; callers must invoke it on a control
    path rather than from a device callback.  ``set_parameters`` accepts the
    existing mixdown request shape while keeping the source set and rate fixed.

    ``channels`` is always two because it is the stereo device bus.  Mono
    sources are decoded once to equal channels by the FFmpeg conversion inside
    :func:`mixdown_sources._prepare_sources`; its energy-preserving
    mono-to-stereo upmix is -3.0103 dB per channel.  Pan and width therefore
    operate on an already stable stereo layout and never trigger re-decoding.
    """

    OUTPUT_STAGE = OUTPUT_STAGE

    def __init__(self, request: Mapping[str, Any], cache_dir: str | Path,
                 numpy: Any = None, soundfile: Any = None,
                 pedalboard: Any = None, ffmpeg: str | Path | None = None, *,
                 cancel=None, measure_reverb=True):
        self._lock = threading.RLock()
        self._parameter_owner = object()
        if numpy is None:
            try:
                import numpy as numpy_module
            except ImportError as error:
                raise MixdownError(
                    "实时 PRE-LIMITER 渲染缺少 NumPy。"
                ) from error
            numpy = numpy_module
        if soundfile is None:
            try:
                import soundfile as soundfile_module
            except ImportError as error:
                raise MixdownError(
                    "实时 PRE-LIMITER 渲染缺少 SoundFile。"
                ) from error
            soundfile = soundfile_module
        pedalboard, backend_name = resolve_mixdown_backend(pedalboard)

        self._numpy = numpy
        self._soundfile = soundfile
        self._pedalboard = pedalboard
        self.effects_backend = backend_name
        settings = request_contract._settings(request)
        options = audition._v3_options(request, settings)
        self._reduction_track = _reduction_track(request, settings)
        self._measure_reverb = bool(measure_reverb)
        if ffmpeg is None:
            ffmpeg = _ffmpeg_executable()
        else:
            ffmpeg = Path(ffmpeg).expanduser().resolve()
            if not ffmpeg.is_file():
                raise MixdownError(
                    "指定的 FFmpeg 不存在或不是文件：" + str(ffmpeg)
                )
        cache_root = Path(cache_dir).expanduser().resolve()
        self._cache_root = cache_root
        # Device playback always receives a stereo bus.  Forcing this only in
        # the cache preparation settings makes mono sources explicit,
        # energy-preserving stereo without changing caller routing parameters.
        preparation_settings = replace(
            settings, width=0.0, uses_v3=True,
        )
        prepared = audition._prepare_sources(
            preparation_settings, cache_root, ffmpeg, soundfile, cancel,
        )

        decoder_identity = audition._decoder_identity(ffmpeg)
        source_rows = audition._source_rows(settings)
        post_token = audition._cache_token(
            source_rows, 2, decoder_identity,
        )
        if post_token != prepared.token:
            raise MixdownError(
                "源文件在解码准备期间发生变化；未建立实时会话。"
            )
        self._request_settings = settings
        self._options = options
        self._prepared = prepared
        self._ffmpeg = ffmpeg
        self.source_token = str(prepared.token)
        self.sample_rate = int(prepared.sample_rate)
        self.channels = 2
        self.source_end_frame = self._source_end(settings)
        self.duration_frames = self._duration(settings, options, self.source_end_frame)
        self.position_frame = 0
        self._source_paths = self._source_identity(settings)
        self._source_fingerprints = tuple(
            (
                int(row["device"]), int(row["inode"]),
                int(row["bytes"]), int(row["mtime_ns"]),
            )
            for row in source_rows
        )
        self._handles: list[Any] = []
        self._closed = False
        self._effects_signature: _SlotSignatures = {}
        self._slots: dict[_SlotKey, _EffectSlot] = {}
        self._slot_transitions: dict[_SlotKey, _SlotTransition] = {}
        fade_frames = max(2, round(SLOT_FADE_SECONDS * self.sample_rate))
        self._slot_fade = (.5 - .5 * numpy.cos(numpy.linspace(
            0., math.pi, fade_frames,
        ))).astype(numpy.float32)[:, None]
        self._reverb = None
        self._reverb_stage = None
        self._telemetry_records: deque[dict[str, Any]] = deque(
            maxlen=TELEMETRY_HISTORY_BLOCKS
        )
        self._spectrum = None
        self._reverb_kernel_edc: dict[str, Any] = {
            "available": False, "measured": False,
            "reason": "reverb_is_disabled",
        }
        self._reverb_ir_lock = threading.Lock()
        self._reverb_kernel_signature = None
        self._reverb_kernel_cache: dict[Any, dict[str, Any]] = {}
        self.effect_rebuild_count = 0
        self.slot_rebuild_count = 0
        self.last_warmup: dict[str, Any] = {
            "reason": "initial",
            "requested_frame": 0,
            "warmup_start_frame": 0,
            "warmup_frames": 0,
            "bounded": False,
            "strategy": "fresh_graph_at_source_start",
            "skipped_below_safe_quantum": False,
        }
        try:
            for path in (*prepared.vocal_paths, prepared.backing_path):
                if path is not None:
                    self._handles.append(soundfile.SoundFile(str(path), "r"))
            self._rebuild_effects(measure_ir=True)
        except BaseException:
            self._close_handles()
            raise

    @property
    def output_stage(self) -> str:
        return OUTPUT_STAGE

    def _source_end(self, settings: request_contract._Settings) -> int:
        offsets = [
            int(round(track.offset_seconds * self.sample_rate))
            for track in settings.vocals
        ]
        ends = [
            max(0, frames + offset)
            for frames, offset in zip(
                self._prepared.vocal_frames, offsets,
            )
        ]
        backing_end = (self._prepared.backing_frames + round(settings.backing.offset_seconds * self.sample_rate)
                       if settings.instrumental_path is not None else 0)
        return max(0, backing_end, *ends)

    def _duration(self, settings: request_contract._Settings, options: Any,
                  source_end: int) -> int:
        # Muting the return must not shrink the transport or reset the room.
        track_delays = [
            track.fx.reverb_delay_ms for track in (*settings.vocals, settings.backing)
            if track.path is not None and track.fx and track.fx.reverb_wet > 0.
            and not track.bypass and not settings.bypass_processing
        ]
        if settings.reverb_enabled:
            track_delays.append(options.reverb_predelay_ms)
        return source_end + (
            nodes._reverb_tail_budget_frames(max(track_delays), self.sample_rate)
            if track_delays else 0
        )

    @staticmethod
    def _source_identity(settings: request_contract._Settings) -> tuple[str, ...]:
        return tuple(
            request_contract._normal_path(path)
            for path in (
                *(track.path for track in settings.vocals),
                settings.instrumental_path,
            ) if path is not None
        )

    def _effect_structure(self, options: Any,
                          settings: request_contract._Settings) -> _SlotSignatures:
        structure: _SlotSignatures = {}
        for index, track in enumerate((*settings.vocals, settings.backing)):
            eq = compressor = gate = room = deesser = None
            if track.path is not None and not (settings.bypass_processing or track.bypass):
                bands = settings.eq_bands if track.eq_bands is None else track.eq_bands
                if bands is not None:
                    if any(band.enabled for band in bands):
                        eq = ("bands", bands)
                elif settings.eq_low_cut_hz or settings.eq_presence_db:
                    eq = ("legacy", settings.eq_low_cut_hz, settings.eq_presence_db)
                fx = track.fx
                if fx is None:
                    strength = (settings.compression_strength if track.compression_strength is None
                                else track.compression_strength)
                    if strength > 0.:
                        compressor = ("legacy", strength)
                else:
                    if fx.compression:
                        compressor = ("track", fx.threshold_db, fx.ratio, fx.attack_ms, fx.release_ms)
                    if fx.gate_db > -80.:
                        gate = (fx.gate_db,)
                    if fx.reverb_wet > 0.:
                        room = (fx.room, fx.reverb_decay, fx.reverb_delay_ms,
                                fx.reverb_low_cut_hz, fx.reverb_high_cut_hz)
                if track.deess_strength > 0.:
                    deesser = (track.deess_strength, track.offset_seconds)
            for name, signature in zip(TRACK_SLOTS, (deesser, eq, gate, compressor, room)):
                structure[index, name] = signature
        structure[BUS_REVERB] = (
            (settings.reverb_profile, nodes._predelay_frames(options.reverb_predelay_ms, self.sample_rate))
            if settings.reverb_enabled and not settings.bypass_processing else None
        )
        return structure

    def _reverb_signature(self, reverb: Any, settings: Any, options: Any) -> tuple:
        return (
            bool(reverb is not None),
            str(settings.reverb_profile),
            float(options.reverb_predelay_ms),
            int(self.sample_rate),
        )

    def _prepare_reverb_edc(self, reverb: Any, settings: Any,
                            options: Any) -> dict[str, Any]:
        signature = self._reverb_signature(reverb, settings, options)
        if reverb is None:
            return {
                "available": False,
                "measured": False,
                "measuring": False,
                "reason": "reverb_is_disabled",
                "method": "actual_pedalboard_reverb_impulse_response",
                "excitation": "unit_impulse",
                "measurement_scope": "configured_dsp_kernel_not_source_material",
            }
        with self._reverb_ir_lock:
            cached = self._reverb_kernel_cache.get(signature)
            if cached is not None:
                return dict(cached)
        try:
            extra_sig = {"backend": self.effects_backend} if self.effects_backend == "native" else None
            measured = _measure_reverb_edc_chunked(
                self._pedalboard, settings, self.sample_rate,
                self._cache_root, self._numpy, options.reverb_predelay_ms,
                extra_signature=extra_sig,
            )
            result = dict(measured)
            result.update({
                "available": True,
                "measured": True,
                "measuring": False,
                "method": "actual_pedalboard_reverb_impulse_response",
                "excitation": "unit_impulse",
                "measurement_scope": "configured_dsp_kernel_not_source_material",
            })
        except Exception as error:
            result = {
                "available": False,
                "measured": False,
                "measuring": False,
                "reason": "%s: %s" % (type(error).__name__, error),
                "method": "actual_pedalboard_reverb_impulse_response",
                "excitation": "unit_impulse",
                "measurement_scope": "configured_dsp_kernel_not_source_material",
            }
        with self._reverb_ir_lock:
            self._reverb_kernel_cache[signature] = dict(result)
        return result

    def _measure_reverb_kernel_now(self) -> None:
        reverb = self._reverb
        signature = self._reverb_signature(
            reverb, self._request_settings, self._options
        )
        if reverb is None:
            with self._reverb_ir_lock:
                self._reverb_kernel_signature = signature
                self._reverb_kernel_edc = {
                    "available": False,
                    "measured": False,
                    "measuring": False,
                    "reason": "reverb_is_disabled",
                    "effects_rebuild_count": int(self.effect_rebuild_count),
                }
            return
        if signature == self._reverb_kernel_signature:
            return
        try:
            extra_sig = {"backend": self.effects_backend} if self.effects_backend == "native" else None
            measured = _measure_reverb_edc_chunked(
                self._pedalboard, self._request_settings, self.sample_rate,
                self._cache_root, self._numpy,
                self._options.reverb_predelay_ms,
                extra_signature=extra_sig,
            )
            result = dict(measured)
            result.update({
                "available": True,
                "measured": True,
                "measuring": False,
                "method": "actual_pedalboard_reverb_impulse_response",
                "excitation": "unit_impulse",
                "measurement_scope": "configured_dsp_kernel_not_source_material",
                "effects_rebuild_count": int(self.effect_rebuild_count),
            })
        except Exception as error:
            result = {
                "available": False,
                "measured": False,
                "measuring": False,
                "reason": "%s: %s" % (type(error).__name__, error),
                "method": "actual_pedalboard_reverb_impulse_response",
                "excitation": "unit_impulse",
                "measurement_scope": "configured_dsp_kernel_not_source_material",
                "effects_rebuild_count": int(self.effect_rebuild_count),
            }
        with self._reverb_ir_lock:
            self._reverb_kernel_signature = signature
            self._reverb_kernel_cache[signature] = dict(result)
            self._reverb_kernel_edc = result

    def _build_slots(self, keys, structure, settings) -> dict[_SlotKey, _EffectSlot]:
        slots = {}
        tracks = (*settings.vocals, settings.backing)
        try:
            for key in keys:
                index, name = key
                signature = structure[key]
                plugin = None
                warnings: list[str] = []
                if signature is None:
                    slots[key] = _EffectSlot()
                    continue
                if name == "bus_reverb":
                    plugin = _ExactDelayedProcessor(
                        nodes._make_reverb(self._pedalboard, settings),
                        signature[1], self.channels, self._numpy,
                    )
                elif name == "eq":
                    track = tracks[index]
                    track_settings = replace(
                        settings, eq_bands=settings.eq_bands if track.eq_bands is None else track.eq_bands,
                    )
                    plugin = audition._make_eq_chain(
                        self._pedalboard, track_settings, audition._v3_options(None, track_settings),
                        self.sample_rate, warnings,
                    )
                elif name == "compressor":
                    fx = tracks[index].fx
                    if fx is None:
                        plugin = audition._make_compressor(
                            self._pedalboard, replace(settings, compression_strength=signature[1]), warnings,
                        )
                    else:
                        plugin = self._pedalboard.Compressor(
                            threshold_db=fx.threshold_db, ratio=fx.ratio,
                            attack_ms=fx.attack_ms, release_ms=fx.release_ms,
                        )
                elif name == "gate":
                    threshold = 10. ** (tracks[index].fx.gate_db / 20.)
                    plugin = (threshold, nodes._Envelope(self.sample_rate, .012))
                elif name == "track_room":
                    fx = tracks[index].fx
                    plugin = _ExactDelayedProcessor(
                        _track_room_plugin(self._pedalboard, self.sample_rate, fx.room, fx.reverb_decay,
                                           fx.reverb_low_cut_hz, fx.reverb_high_cut_hz),
                        nodes._predelay_frames(fx.reverb_delay_ms, self.sample_rate),
                        self.channels, self._numpy,
                    )
                elif name == "deesser":
                    make_deesser = getattr(self._pedalboard, "make_deesser", None)
                    if callable(make_deesser):
                        plugin = make_deesser(self.sample_rate, self.channels)
                    else:
                        plugin = nodes.VocalDeesser(self.sample_rate, self.channels, self._pedalboard)
                slots[key] = _EffectSlot(plugin, tuple(warnings))
        except Exception as error:
            raise MixdownError("无法创建 PRE-LIMITER 人声处理链。") from error
        return slots

    def _rebuild_effects(self, *, measure_ir: bool = False) -> None:
        structure = self._effect_structure(self._options, self._request_settings)
        self._slots = self._build_slots(structure, structure, self._request_settings)
        self._effects_signature = structure
        self._slot_transitions.clear()
        self._update_bus_reverb()
        self.effect_rebuild_count += 1
        self.slot_rebuild_count += sum(slot.plugin is not None for slot in self._slots.values())
        if measure_ir and self._measure_reverb:
            self._spectrum = _LiveSpectrumAnalyzer(self.sample_rate, self.channels, self._numpy)
            self._measure_reverb_kernel_now()

    def _update_bus_reverb(self) -> None:
        self._reverb_stage = self._slots[BUS_REVERB].plugin
        self._reverb = self._reverb_stage.plugin if self._reverb_stage is not None else None

    def _install_reverb_edc(self, result) -> None:
        signature = self._reverb_signature(self._reverb, self._request_settings, self._options)
        with self._reverb_ir_lock:
            if signature == self._reverb_kernel_signature:
                return
            cached = result if result is not None else self._reverb_kernel_cache.get(signature)
            self._reverb_kernel_edc = dict(cached) if cached is not None else {
                "available": False, "measured": False, "measuring": False,
                "reason": "reverb_measurement_unavailable" if self._reverb is not None else "reverb_is_disabled",
            }
            self._reverb_kernel_edc["effects_rebuild_count"] = self.effect_rebuild_count
            self._reverb_kernel_signature = signature

    @staticmethod
    def _slot_amount(name, track, settings):
        if name == "track_room":
            return track.fx.reverb_wet if track.fx is not None else 0.
        if name == "deesser":
            return track.deess_strength
        return settings.reverb_mix if name == "bus_reverb" else 0.

    def _run_slot(self, name, slot, block, amount, terminal):
        plugin = slot.plugin
        numpy = self._numpy
        first = slot.first
        slot.first = False
        if plugin is None:
            return numpy.zeros_like(block) if name == "bus_reverb" else block, 0.
        if name == "deesser":
            return plugin.process(block, amount)
        if name == "gate":
            threshold, envelope = plugin
            target = numpy.max(numpy.abs(block), axis=1) >= threshold
            gain = envelope.follow(target.astype(numpy.float64)).astype(numpy.float32)
            return block * gain[:, None], 0.
        if name in ("track_room", "bus_reverb"):
            wet = plugin.process(block, self.sample_rate, first, numpy, allow_terminal_padding=terminal)
            amount = numpy.float32(amount)
            return (block * (1. - amount) + wet * amount if name == "track_room" else wet * amount), 0.
        return _process_exact(plugin, block, self.sample_rate, first, numpy, allow_terminal_padding=terminal), 0.

    def _process_slot_from(self, slots, slot_transitions, key, block, amount, terminal):
        name = key[1]
        result, reduction = self._run_slot(name, slots[key], block, amount, terminal)
        transition = slot_transitions.get(key)
        if transition is not None:
            result = self._blend_slot(name, transition, block, result, terminal)
            if transition.frames_done >= len(self._slot_fade):
                del slot_transitions[key]
        return result, reduction

    def _process_slot(self, key, block, amount, terminal):
        return self._process_slot_from(self._slots, self._slot_transitions, key, block, amount, terminal)

    def _blend_slot(self, name, transition, block, result, terminal):
        start = transition.frames_done
        count = min(len(block), len(self._slot_fade) - start)
        # A short prefix can be ambiguous to Pedalboard. Feed the previous
        # processor the full safe block and blend only its audible prefix.
        previous, _ = self._run_slot(name, transition.previous, block, transition.amount, terminal)
        if transition.prior_fade is not None:
            previous = self._blend_slot(name, transition.prior_fade, block, previous, terminal)
            if transition.prior_fade.frames_done >= len(self._slot_fade):
                transition.prior_fade = None
        fade = self._slot_fade[start:start + count]
        result = result.copy()
        result[:count] = previous[:count] * (1. - fade) + result[:count] * fade
        transition.frames_done += count
        return result

    def _read_track_block(self, handle, track, start, frames):
        offset = round(track.offset_seconds * self.sample_rate)
        source_start = start - offset
        destination_start = max(0, -source_start)
        source_index = max(0, source_start)
        count = min(frames - destination_start, handle.frames - source_index)
        block = self._numpy.zeros((frames, self.channels), dtype=self._numpy.float32)
        if count > 0:
            block[destination_start:destination_start + count] = audition._read_frames(
                handle, source_index, count, self.channels, self._numpy,
            )
        return block

    @staticmethod
    def _uses_bus_send(track, settings):
        return (not track.bypass and not settings.bypass_processing and track.reverb_send > 0.
                and (track.fx is None or track.fx.reverb_wet < 0.))

    def _warm_slots(self, slots, settings, target, duration, *, fallback=False):
        active = {key for key, slot in slots.items() if slot.plugin is not None}
        if not active:
            return 0
        seconds = SLOT_WARMUP_SECONDS
        if not fallback:
            if any(name in ("bus_reverb", "track_room") for _, name in active):
                seconds = REVERB_WARMUP_SECONDS
            elif any(name == "deesser" for _, name in active):
                seconds = DEESSER_WARMUP_SECONDS
        end = min(target, duration)
        start = max(0, end - round(seconds * self.sample_rate))
        if end - start < MIN_STATEFUL_BLOCK_FRAMES:
            return 0

        tracks = (*settings.vocals, settings.backing)
        vocals_audible, backing_audible = request_contract._audibility(settings)
        audible = (*vocals_audible, backing_audible)
        bus = slots.get(BUS_REVERB)
        warm_bus = BUS_REVERB in active
        numpy = self._numpy
        changed_tracks = {index for index, _ in active if index >= 0}
        paths = (*self._prepared.vocal_paths, self._prepared.backing_path)
        with ExitStack() as stack:
            handles = {
                index: stack.enter_context(self._soundfile.SoundFile(str(path), "r"))
                for index, (path, track) in enumerate(zip(paths, tracks))
                if path is not None and (index in changed_tracks or
                     (warm_bus and audible[index] and self._uses_bus_send(track, settings)))
            }
            position = start
            while position < end:
                frames = min(nodes.CHUNK_FRAMES, end - position)
                tail = end - position - frames
                if 0 < tail < MIN_STATEFUL_BLOCK_FRAMES:
                    frames -= MIN_STATEFUL_BLOCK_FRAMES - tail
                send = numpy.zeros((frames, self.channels), dtype=numpy.float32) if warm_bus else None
                for index, handle in handles.items():
                    track = tracks[index]
                    block = self._read_track_block(handle, track, position, frames)
                    # Replay only candidate processors. Active upstream state
                    # belongs to the render thread and remains on its timeline.
                    for name in TRACK_SLOTS:
                        if name == "eq":
                            block *= numpy.float32(10. ** (track.gain_db / 20.))
                            block *= numpy.asarray(audition._pan_gains(track.pan), dtype=numpy.float32)
                        key = (index, name)
                        if key in active:
                            amount = self._slot_amount(name, track, settings)
                            block, _ = self._run_slot(name, slots[key], block, amount, False)
                    if warm_bus and audible[index] and self._uses_bus_send(track, settings):
                        send += block * numpy.float32(track.reverb_send)
                if warm_bus:
                    self._run_slot("bus_reverb", bus, send, settings.reverb_mix, False)
                position += frames
        return end - start

    def _process_block_with_state(
        self,
        start: int,
        frames: int,
        *,
        settings: request_contract._Settings,
        handles: Any,
        slots: dict[_SlotKey, _EffectSlot],
        slot_transitions: dict[_SlotKey, _SlotTransition],
        reverb_stage: Any,
        reduction_track: int | None,
        allow_terminal_padding: bool,
        capture_telemetry: bool = True,
        spectrum: Any = None,
    ) -> Any:
        numpy = self._numpy
        channels = self.channels
        vocal_audible, backing_audible = request_contract._audibility(settings)
        tracks = (*settings.vocals, settings.backing)
        lengths = (*self._prepared.vocal_frames, self._prepared.backing_frames)
        audibility = (*vocal_audible, backing_audible)

        vocal_block = numpy.zeros((frames, channels), dtype=numpy.float32)
        send_block = numpy.zeros((frames, channels), dtype=numpy.float32)
        backing_block = numpy.zeros((frames, channels), dtype=numpy.float32)
        reduction_audio = None
        before_eq = numpy.zeros_like(vocal_block) if capture_telemetry else None
        after_eq = numpy.zeros_like(vocal_block) if capture_telemetry else None
        backing_before_eq = numpy.zeros_like(backing_block) if capture_telemetry else None
        backing_after_eq = numpy.zeros_like(backing_block) if capture_telemetry else None
        track_telemetry = ([
            {
                "role": "vocal",
                "index": index,
                "peak_dbfs": nodes.SILENCE_DBFS,
                "rms_dbfs": nodes.SILENCE_DBFS,
                "gr_db": 0.0,
                "deess_gr_db": 0.0 if slots[index, "deesser"].plugin is not None else None,
                "audible": bool(audible),
                "frames": int(frames),
                "stage": "post_track_gain_pan_pre_vocal_fx",
            }
            for index, audible in enumerate(vocal_audible)
        ] if capture_telemetry else None)
        backing_telemetry = ({
            "role": "backing",
            "index": 0,
            "peak_dbfs": nodes.SILENCE_DBFS,
            "rms_dbfs": nodes.SILENCE_DBFS,
            "gr_db": 0.0,
            "audible": bool(backing_audible),
            "frames": int(frames),
            "stage": "post_track_gain_pan_pre_mix_bus",
        } if capture_telemetry else None)

        for index, (handle, source_frames, audible, track) in enumerate(
                zip(handles, lengths, audibility, tracks)):
            if not audible:
                for name in TRACK_SLOTS:
                    slot_transitions.pop((index, name), None)
                continue
            is_vocal = index < len(settings.vocals)
            meter = (track_telemetry[index] if is_vocal else backing_telemetry) if capture_telemetry else None
            offset = round(track.offset_seconds * self.sample_rate)
            source_start = start - offset
            destination_start = max(0, -source_start)
            source_index = max(0, source_start)
            count = min(frames - destination_start, source_frames - source_index)
            active = {name for name in TRACK_SLOTS if (
                slots[index, name].plugin is not None or (index, name) in slot_transitions
            )}
            if count <= 0 and not active:
                continue
            track_block = numpy.zeros((frames, channels), dtype=numpy.float32)
            if count > 0:
                track_block[destination_start:destination_start + count] = audition._read_frames(
                    handle, source_index, count, channels, numpy,
                )
            gain = numpy.float32(10. ** (track.gain_db / 20.))
            pan = numpy.asarray(audition._pan_gains(track.pan), dtype=numpy.float32)
            if "deesser" in active:
                original = track_block
                track_block, reduction_db = self._process_slot_from(
                    slots, slot_transitions,
                    (index, "deesser"), track_block, track.deess_strength, allow_terminal_padding,
                )
                if meter is not None:
                    meter["deess_gr_db"] = round(reduction_db, 3)
                if reduction_track == index:
                    reduction_audio = (original - track_block) * gain * pan
            track_block *= gain
            track_block *= pan
            if meter is not None:
                meter.update(_meter(track_block, numpy))
                meter["left_dbfs"] = _peak_dbfs(track_block[:, 0], numpy)
                meter["right_dbfs"] = _peak_dbfs(track_block[:, 1], numpy)
                if is_vocal:
                    before_eq += track_block
                else:
                    backing_before_eq += track_block
            if "eq" in active:
                track_block, _ = self._process_slot_from(
                    slots, slot_transitions, (index, "eq"), track_block, 0., allow_terminal_padding,
                )
            if capture_telemetry:
                if is_vocal:
                    after_eq += track_block
                else:
                    backing_after_eq += track_block
            if "gate" in active:
                track_block, _ = self._process_slot_from(
                    slots, slot_transitions, (index, "gate"), track_block, 0., allow_terminal_padding,
                )
            if "compressor" in active:
                dry = track_block
                track_block, _ = self._process_slot_from(
                    slots, slot_transitions, (index, "compressor"), dry, 0., allow_terminal_padding,
                )
                if meter is not None:
                    meter["gr_db"] = _gr_metrics(dry, track_block, numpy)["gr_db"]
            if self._uses_bus_send(track, settings):
                send_block += track_block * numpy.float32(track.reverb_send)
            if "track_room" in active:
                track_block, _ = self._process_slot_from(
                    slots, slot_transitions,
                    (index, "track_room"), track_block, self._slot_amount("track_room", track, settings),
                    allow_terminal_padding,
                )
            if is_vocal:
                vocal_block += track_block
            else:
                backing_block += track_block

        vocal = vocal_block
        compressor_metrics = None
        if capture_telemetry:
            reductions = [row["gr_db"] for row in track_telemetry]
            compressor_metrics = {
                "enabled": any(slots[index, "compressor"].plugin is not None for index in range(len(tracks))),
                "gr_db": min(reductions, default=0.),
                "gr_peak_db": min(reductions, default=0.),
                "input_rms_dbfs": round(_rms_dbfs(after_eq, numpy), 4),
                "output_rms_dbfs": round(_rms_dbfs(vocal, numpy), 4),
                "scope": "individual_vocal_tracks",
                "method": "aligned_rms_db_difference",
            }
        dry_before_reverb = vocal if capture_telemetry else None
        wet = None
        if reverb_stage is not None or BUS_REVERB in slot_transitions:
            wet, _ = self._process_slot_from(
                slots, slot_transitions, BUS_REVERB, send_block, settings.reverb_mix, allow_terminal_padding,
            )
            vocal = vocal + wet
        if capture_telemetry:
            if spectrum is None:
                spectrum = _LiveSpectrumAnalyzer(
                    self.sample_rate, self.channels, numpy
                )
                if spectrum is not self._spectrum:
                    self._spectrum = spectrum
            spec_before, spec_after = before_eq, after_eq
            if not numpy.any(spec_before) and numpy.any(backing_before_eq):
                spec_before, spec_after = backing_before_eq, backing_after_eq
            spectrum.feed(start, spec_before, spec_after)

        mixed = numpy.add(vocal, backing_block, dtype=numpy.float32)
        if not settings.bypass_processing:
            mixed = nodes._apply_width(mixed, float(settings.width), numpy)
        if reduction_track is not None:
            mixed = reduction_audio if reduction_audio is not None else numpy.zeros_like(mixed)
        if not numpy.isfinite(mixed).all():
            raise ValueError("PRE-LIMITER 混音产生了 NaN 或无穷大采样。")
        mixed = numpy.ascontiguousarray(mixed, dtype=numpy.float32)
        if not capture_telemetry:
            return mixed
        silent = {"peak_dbfs": nodes.SILENCE_DBFS, "rms_dbfs": nodes.SILENCE_DBFS}
        send_meter = _meter(send_block, numpy) if wet is not None else silent
        wet_meter = _meter(wet, numpy) if wet is not None else silent
        dry_meter = _meter(dry_before_reverb, numpy)
        self._telemetry_records.append({
            "schema": TELEMETRY_BLOCK_SCHEMA,
            "source": TELEMETRY_SOURCE,
            "frame_start": int(start),
            "frame_end": int(start + frames),
            "frame_count": int(frames),
            "sample_rate": int(self.sample_rate),
            "channels": int(self.channels),
            "tracks": [*track_telemetry, backing_telemetry],
            "bus": {"pre_limiter": _meter(mixed, numpy)},
            "dynamics": {"compressor": compressor_metrics},
            "spectrum": spectrum.payload(),
            "reverb": {
                "enabled": reverb_stage is not None,
                "mix": float(settings.reverb_mix),
                "live": _reverb_levels(send_meter, wet_meter, dry_meter),
                "kernel_edc": self.reverb_measurement(),
            },
        })
        return mixed

    def _process_block(self, start: int, frames: int, *,
                       allow_terminal_padding: bool,
                       capture_telemetry: bool = True) -> Any:
        return self._process_block_with_state(
            start,
            frames,
            settings=self._request_settings,
            handles=self._handles,
            slots=self._slots,
            slot_transitions=self._slot_transitions,
            reverb_stage=self._reverb_stage,
            reduction_track=self._reduction_track,
            allow_terminal_padding=allow_terminal_padding,
            capture_telemetry=capture_telemetry,
            spectrum=self._spectrum,
        )

    def _render_locked(self, frames: int, *,
                       capture_telemetry: bool = True) -> Any:
        output = self._numpy.zeros(
            (frames, self.channels), dtype=self._numpy.float32,
        )
        start = int(self.position_frame)
        process_frames = min(frames, max(0, self.duration_frames - start))
        if process_frames > 0:
            terminal = start + process_frames >= self.duration_frames
            output[:process_frames] = self._process_block(
                start, process_frames,
                allow_terminal_padding=terminal,
                capture_telemetry=capture_telemetry,
            )
        self.position_frame = start + frames
        return self._numpy.ascontiguousarray(output, dtype=self._numpy.float32)

    def _render_validated(self, frames: int, capture_telemetry: bool) -> Any:
        if isinstance(frames, bool) or not isinstance(frames, int):
            raise TypeError("frames 必须是整数。")
        if frames < 1:
            raise ValueError("frames 必须至少为 1。")
        with self._lock:
            self._ensure_open()
            start = int(self.position_frame)
            remaining = max(0, int(self.duration_frames) - start)
            if (0 < frames < MIN_STATEFUL_BLOCK_FRAMES
                    and frames < remaining):
                raise ValueError(
                    "连续状态渲染块必须至少 "
                    + str(MIN_STATEFUL_BLOCK_FRAMES)
                    + " 帧；1–3 帧只允许用于触及 duration_frames 的终块。"
                )
            return self._render_locked(
                frames, capture_telemetry=capture_telemetry
            )

    def render(self, frames: int) -> Any:
        """Render exactly ``frames`` contiguous stereo float32 samples.

        Continuous stateful blocks require at least four frames so Pedalboard
        cannot misinfer ``(2, 1)`` or ``(2, 2)`` as mono.  A 1–3 frame final
        remainder is accepted only when the block reaches ``duration_frames``;
        later calls return zeros and advance no processor state.  The samples
        remain pre-limiter and can exceed the final export ceiling; the pump
        owns safe-ceiling rejection.
        """
        return self._render_validated(frames, True)

    def render_without_telemetry(self, frames: int) -> Any:
        """Advance DSP state for seek/warmup without publishing display taps."""
        return self._render_validated(frames, False)

    def reverb_measurement(self) -> dict[str, Any]:
        with self._reverb_ir_lock:
            return dict(self._reverb_kernel_edc)

    def telemetry_for_range(self, frame_start: int, frame_end: int) -> dict[str, Any] | None:
        """Return actual DSP taps fully covering a produced media-frame range."""
        start, end = int(frame_start), int(frame_end)
        if end <= start:
            return None
        with self._lock:
            self._ensure_open()
            records = []
            for record in reversed(self._telemetry_records):
                record_start = int(record["frame_start"])
                record_end = int(record["frame_end"])
                if record_end <= start:
                    break
                if record_start < end:
                    records.append(record)
            if not records:
                return None
            records.reverse()
            return merge_telemetry_blocks(records)

    def _default_preroll_frames_for(self, target: int, settings: request_contract._Settings,
                                    slots: dict[_SlotKey, _EffectSlot]) -> int:
        has_reverb_send = any(
            audible and track.reverb_send > 0.0
            for track, audible in zip(
                settings.vocals,
                request_contract._audibility(settings)[0],
            )
        )
        seconds = min(
            REALTIME_DEFAULT_WARMUP_MAX_SECONDS,
            audition._audition_preroll_seconds(
                settings, self.sample_rate, has_reverb_send,
            ),
        )
        for (_, name), slot in slots.items():
            if slot.plugin is not None:
                if name in ("track_room", "bus_reverb"):
                    return min(target, round(REVERB_WARMUP_SECONDS * self.sample_rate))
                if name == "deesser":
                    seconds = max(seconds, DEESSER_WARMUP_SECONDS)
        return min(target, max(0, int(math.ceil(seconds * self.sample_rate))))

    def _default_preroll_frames(self, target: int) -> int:
        return self._default_preroll_frames_for(target, self._request_settings, self._slots)

    def _compute_warmup_window(
        self,
        target: int,
        duration: int,
        requested_preroll: int | None,
        settings: request_contract._Settings,
        slots: dict[_SlotKey, _EffectSlot],
    ) -> tuple[int, int, bool, str, bool]:
        if requested_preroll is None:
            warmup_frames = self._default_preroll_frames_for(target, settings, slots)
            bounded = warmup_frames < target
            strategy = "bounded_eq_compressor_predelay_reverb_history"
        else:
            if isinstance(requested_preroll, bool) or not isinstance(requested_preroll, int):
                raise TypeError("preroll_frames 必须是整数或 None。")
            if requested_preroll < 0:
                raise ValueError("preroll_frames 不能为负数。")
            warmup_frames = min(target, requested_preroll)
            bounded = warmup_frames < target
            strategy = "explicit_preroll"
        skipped_short = False
        if 0 < warmup_frames < MIN_STATEFUL_BLOCK_FRAMES and target < duration:
            warmup_frames = 0
            bounded = True
            skipped_short = True
            strategy = "skipped_history_below_safe_stateful_quantum"
        warmup_start = max(0, target - warmup_frames)
        return warmup_start, warmup_frames, bounded, strategy, skipped_short

    def prepare_seek(self, frame: int, preroll_frames: int | None = None) -> _PreparedSeek:
        """Build fresh effect slots and run bounded warmup completely outside ``self._lock``."""
        if isinstance(frame, bool) or not isinstance(frame, int):
            raise TypeError("frame 必须是整数。")
        if frame < 0:
            raise ValueError("frame 不能为负数。")
        if preroll_frames is not None:
            if isinstance(preroll_frames, bool) or not isinstance(preroll_frames, int):
                raise TypeError("preroll_frames 必须是整数或 None。")
            if preroll_frames < 0:
                raise ValueError("preroll_frames 不能为负数。")
        with self._lock:
            self._ensure_open()
            owner = self._parameter_owner
            settings = self._request_settings
            options = self._options
            reduction_track = self._reduction_track
            duration = self.duration_frames
            structure = self._effect_structure(options, settings)

        slots = self._build_slots(structure, structure, settings)
        warmup_start, warmup_frames, bounded, strategy, skipped_short = self._compute_warmup_window(
            frame, duration, preroll_frames, settings, slots,
        )
        remaining = frame - warmup_start
        if remaining > 0:
            empty_transitions: dict[_SlotKey, _SlotTransition] = {}
            reverb_stage = slots[BUS_REVERB].plugin
            paths = (*self._prepared.vocal_paths, self._prepared.backing_path)
            position = warmup_start
            with ExitStack() as stack:
                handles = [
                    stack.enter_context(self._soundfile.SoundFile(str(path), "r"))
                    for path in paths
                    if path is not None
                ]
                while remaining > 0:
                    count = min(nodes.CHUNK_FRAMES, remaining)
                    tail = remaining - count
                    if 0 < tail < MIN_STATEFUL_BLOCK_FRAMES:
                        count -= MIN_STATEFUL_BLOCK_FRAMES - tail
                    process_frames = min(count, max(0, duration - position))
                    if process_frames > 0:
                        terminal = position + process_frames >= duration
                        self._process_block_with_state(
                            position,
                            process_frames,
                            settings=settings,
                            handles=handles,
                            slots=slots,
                            slot_transitions=empty_transitions,
                            reverb_stage=reverb_stage,
                            reduction_track=reduction_track,
                            allow_terminal_padding=terminal,
                            capture_telemetry=False,
                        )
                    position += count
                    remaining -= count
        last_warmup = {
            "reason": "seek",
            "requested_frame": int(frame),
            "warmup_start_frame": int(warmup_start),
            "warmup_frames": int(warmup_frames),
            "bounded": bool(bounded),
            "strategy": strategy,
            "skipped_below_safe_quantum": bool(skipped_short),
        }
        return _PreparedSeek(
            owner=owner,
            frame=frame,
            preroll_frames=preroll_frames,
            settings=settings,
            options=options,
            structure=structure,
            duration=duration,
            slots=slots,
            last_warmup=last_warmup,
        )

    def apply_seek(self, prepared: _PreparedSeek) -> None:
        """Install a locklessly warmed seek state inside a sub-millisecond lock swap."""
        for attempt in range(3):
            with self._lock:
                self._ensure_open()
                if not isinstance(prepared, _PreparedSeek) or prepared.owner is not self._parameter_owner:
                    raise ValueError("定位计划不属于当前 PRE-LIMITER 会话。")
                current_sig = self._effect_structure(self._options, self._request_settings)
                if (prepared.structure == current_sig
                        and prepared.options == self._options
                        and prepared.settings == self._request_settings
                        and prepared.duration == self.duration_frames) or attempt == 2:
                    self._slots = prepared.slots
                    self._effects_signature = prepared.structure
                    self._slot_transitions.clear()
                    self._update_bus_reverb()
                    self.effect_rebuild_count += 1
                    self.slot_rebuild_count += sum(slot.plugin is not None for slot in self._slots.values())
                    self._telemetry_records.clear()
                    if self._spectrum is not None:
                        self._spectrum.reset()
                    self.position_frame = prepared.frame
                    self.last_warmup = dict(prepared.last_warmup)
                    return
            prepared = self.prepare_seek(prepared.frame, prepared.preroll_frames)

    def _warm_to(self, target: int, requested_preroll: int | None,
                 reason: str) -> None:
        warmup_start, warmup_frames, bounded, strategy, skipped_short = self._compute_warmup_window(
            target, self.duration_frames, requested_preroll, self._request_settings, self._slots,
        )
        self.position_frame = warmup_start
        remaining = target - warmup_start
        while remaining > 0:
            count = min(nodes.CHUNK_FRAMES, remaining)
            tail = remaining - count
            if 0 < tail < MIN_STATEFUL_BLOCK_FRAMES:
                count -= MIN_STATEFUL_BLOCK_FRAMES - tail
            self._render_locked(count, capture_telemetry=False)
            remaining -= count
        self.position_frame = target
        self.last_warmup = {
            "reason": reason,
            "requested_frame": int(target),
            "warmup_start_frame": int(warmup_start),
            "warmup_frames": int(warmup_frames),
            "bounded": bool(bounded),
            "strategy": strategy,
            "skipped_below_safe_quantum": bool(skipped_short),
        }

    def seek(self, frame: int, preroll_frames: int | None = None) -> None:
        """Reset effects, seek sources, and synchronously warm bounded history outside self._lock."""
        self.apply_seek(self.prepare_seek(frame, preroll_frames))

    def set_parameters(self, request: Mapping[str, Any]) -> None:
        """Apply validated parameters without rendering an intermediate file.

        Gain, pan, reverb send, mute/solo and width change only future block
        scalars. Structural edits warm and crossfade the affected slots.
        The source paths, order, content fingerprint, sample rate, and stereo
        channel layout are immutable for the lifetime of the session.
        """
        self.apply_parameters(self.prepare_parameters(request))

    def prepare_parameters(self, request: Mapping[str, Any]) -> _PreparedParameters:
        """Validate on a control thread while the DSP worker keeps supplying audio.

        Source cache identity is immutable. The same canonical request parser
        and source/decoder fingerprint checks are used by the synchronous API;
        no path normalization, stat or decoder query is repeated at apply time.
        """
        with self._lock:
            self._ensure_open()
            source_paths, token = self._source_paths, self.source_token
            channels, ffmpeg = self.channels, self._ffmpeg
            owner = self._parameter_owner
        settings = request_contract._settings(request)
        options = audition._v3_options(request, settings)
        reduction_track = _reduction_track(request, settings)
        identity = self._source_identity(settings)
        if identity != source_paths:
            raise ValueError(
                "VocalBus 的源路径或轨道顺序不可在会话中改变。"
            )
        rows = audition._source_rows(settings)
        source_token = audition._cache_token(
            rows, channels, audition._decoder_identity(ffmpeg))
        if source_token != token:
            raise ValueError(
                "VocalBus 只接受同一源文件状态、顺序、"
                "解码器、采样率与双声道布局。"
            )
        structure = self._effect_structure(options, settings)
        source_end = self._source_end(settings)
        duration = self._duration(settings, options, source_end)
        with self._lock:
            self._ensure_open()
            base = self._effects_signature
        keys = [key for key in structure if structure[key] != base[key]]
        slots = self._build_slots(keys, structure, settings)
        reverb_edc = None
        if BUS_REVERB in slots and self._measure_reverb:
            reverb_edc = self._prepare_reverb_edc(slots[BUS_REVERB].plugin, settings, options)
        with self._lock:
            self._ensure_open()
            position = self.position_frame
        warmup_frames = self._warm_slots(slots, settings, position, duration)
        return _PreparedParameters(
            owner, settings, options, reduction_track, base, structure, slots,
            position, warmup_frames, source_end, duration, reverb_edc,
        )

    def _reprepare_fallback(
        self,
        prepared: _PreparedParameters,
        base_signature: _SlotSignatures,
        position: int,
    ) -> tuple[_SlotSignatures, dict[_SlotKey, _EffectSlot], int, dict[str, Any] | None]:
        keys = [key for key in prepared.structure
                if prepared.structure[key] != base_signature[key]]
        slots = self._build_slots(keys, prepared.structure, prepared.settings)
        reverb_edc = prepared.reverb_edc
        if BUS_REVERB in slots and reverb_edc is None and self._measure_reverb:
            reverb_edc = self._prepare_reverb_edc(slots[BUS_REVERB].plugin, prepared.settings, prepared.options)
        warmup_frames = self._warm_slots(
            slots, prepared.settings, position, prepared.duration, fallback=True,
        )
        return base_signature, slots, warmup_frames, reverb_edc

    def apply_parameters(self, prepared: _PreparedParameters) -> None:
        """Apply an already validated, session-owned plan at a block boundary."""
        drift_limit = round(MAX_PREPARED_DRIFT_SECONDS * self.sample_rate)
        candidate: tuple[_SlotSignatures, dict[_SlotKey, _EffectSlot], int, dict[str, Any] | None, int] | None = None
        fallback_used = False
        need_base: _SlotSignatures | None = None
        need_position = 0
        for attempt in range(3):
            with self._lock:
                self._ensure_open()
                if not isinstance(prepared, _PreparedParameters) or prepared.owner is not self._parameter_owner:
                    raise ValueError('参数计划不属于当前 PRE-LIMITER 会话。')
                position = self.position_frame
                if candidate is None:
                    slots = prepared.slots
                    warmup_frames = prepared.warmup_frames
                    reverb_edc = prepared.reverb_edc
                    stale_graph = prepared.base_structure is not self._effects_signature
                    drifted = abs(position - prepared.position) > drift_limit
                    needs_rebuild = stale_graph or (bool(slots) and drifted)
                else:
                    cand_base, slots, warmup_frames, reverb_edc, cand_position = candidate
                    stale_graph = cand_base is not self._effects_signature
                    drifted = abs(position - cand_position) > drift_limit
                    needs_rebuild = stale_graph or (bool(slots) and drifted)
                if needs_rebuild and attempt < 2:
                    fallback_used = True
                    need_base = self._effects_signature
                    need_position = position
                else:
                    previous = self._request_settings
                    self._request_settings = prepared.settings
                    self._options = prepared.options
                    self._reduction_track = prepared.reduction_track
                    self.source_end_frame = prepared.source_end
                    self.duration_frames = prepared.duration
                    if not slots:
                        return

                    for key, slot in slots.items():
                        index, name = key
                        if position > 0:
                            current_fade = self._slot_transitions.get(key)
                            if current_fade is None or current_fade.frames_done:
                                track = previous.vocals[index] if 0 <= index < len(previous.vocals) else previous.backing
                                self._slot_transitions[key] = _SlotTransition(
                                    self._slots[key], self._slot_amount(name, track, previous), current_fade,
                                )
                        self._slots[key] = slot
                    self._effects_signature = prepared.structure
                    self.effect_rebuild_count += 1
                    self.slot_rebuild_count += len(slots)
                    if BUS_REVERB in slots:
                        self._update_bus_reverb()
                        if self._measure_reverb:
                            self._install_reverb_edc(reverb_edc)
                    # Keep the analyzer window across edits so fast drags can still
                    # complete a spectrum measurement.
                    self._telemetry_records.clear()
                    warmup_end = min(position if (fallback_used or stale_graph or drifted) else prepared.position, prepared.duration)
                    clamped_warmup = min(warmup_frames, warmup_end)
                    self.last_warmup = {
                        "reason": "structural_parameter_change",
                        "requested_frame": int(position),
                        "warmup_start_frame": int(warmup_end - clamped_warmup),
                        "warmup_frames": int(clamped_warmup),
                        "bounded": bool(clamped_warmup < warmup_end),
                        "strategy": "fallback_slot_history" if (fallback_used or stale_graph or drifted) else "prepared_slot_history",
                        "skipped_below_safe_quantum": bool(0 < warmup_end < MIN_STATEFUL_BLOCK_FRAMES),
                    }
                    return
            assert need_base is not None
            re_base, re_slots, re_warmup, re_edc = self._reprepare_fallback(prepared, need_base, need_position)
            candidate = (re_base, re_slots, re_warmup, re_edc, need_position)

    def snapshot(self) -> dict[str, Any]:
        """Return control-path state for orchestration and diagnostics."""
        with self._lock:
            self._ensure_open()
            return {
                "schema": OUTPUT_SCHEMA,
                "stage": OUTPUT_STAGE,
                "sample_rate": int(self.sample_rate),
                "channels": int(self.channels),
                "mono_upmix_dbfs": MONO_UPNMIX_DBFS,
                "mono_upmix_gain": MONO_UPNMIX_GAIN,
                "mono_routing": MONO_ROUTING_NOTE,
                "source_duration_frames": int(self.source_end_frame),
                "duration_frames": int(self.duration_frames),
                "tail_frames": int(
                    self.duration_frames - self.source_end_frame
                ),
                "tail_policy": (
                    "source_end_plus_quantized_predelay_and_reverb_budget"
                    if self.duration_frames > self.source_end_frame
                    else "source_end_without_reverb_tail"
                ),
                "position_frame": int(self.position_frame),
                "min_continuous_block_frames": MIN_STATEFUL_BLOCK_FRAMES,
                "terminal_short_policy": (
                    "accept_1_to_3_frames_only_when_reaching_duration"
                ),
                "effect_rebuild_count": int(self.effect_rebuild_count),
                "slot_rebuild_count": int(self.slot_rebuild_count),
                "telemetry_schema": TELEMETRY_SCHEMA,
                "telemetry_history_blocks": TELEMETRY_HISTORY_BLOCKS,
                "telemetry_spectrum_interval_ms": TELEMETRY_SPECTRUM_INTERVAL_MS,
                "reverb_kernel_edc": self.reverb_measurement(),
                "last_warmup": dict(self.last_warmup),
                "warnings": list(dict.fromkeys(
                    warning for slot in self._slots.values() for warning in slot.warnings
                )),
                "cache_hit": bool(self._prepared.cache_hit),
                "cache_source": str(self._prepared.cache_source),
                "source_token": self.source_token,
                "ffmpeg_path": request_contract._normal_path(self._ffmpeg),
                "source_fingerprints": [
                    {
                        "device": int(value[0]),
                        "inode": int(value[1]),
                        "bytes": int(value[2]),
                        "mtime_ns": int(value[3]),
                    }
                    for value in self._source_fingerprints
                ],
            }

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("VocalBus 已关闭。")

    def _close_handles(self) -> None:
        for handle in self._handles:
            try:
                handle.close()
            except Exception as exc:
                _LOG.debug("close realtime audio handle ignored: %s", exc)
        self._handles = []

    def close(self) -> None:
        """Release decoded handles; safe to call repeatedly."""
        with self._lock:
            if self._closed:
                return
            self._close_handles()
            self._slots.clear()
            self._slot_transitions.clear()
            self._reverb = None
            self._reverb_stage = None
            self._telemetry_records.clear()
            self._spectrum = None
            self._closed = True
