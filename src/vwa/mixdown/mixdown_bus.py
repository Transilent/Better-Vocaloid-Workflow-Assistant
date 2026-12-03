"""Vocal and backing nodes, source state, and per-block mix diagnostics."""
from __future__ import annotations

from collections import deque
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

from vwa.mixdown import mixdown_nodes as nodes, mixdown_request as request_contract
from vwa.mixdown.mixdown_ffmpeg import MixdownError, _ffmpeg_executable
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


@dataclass(frozen=True)
class _PreparedParameters:
    owner: object
    settings: Any
    options: Any
    reduction_track: int | None = None
    effects: Any = None
    effects_structure: Any = None
    reverb_edc: Any = None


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


@dataclass(frozen=True)
class _BuiltEffects:
    structure: Any
    eq_chain: Any
    compressor: Any
    reverb: Any
    reverb_stage: Any
    deessers: tuple
    track_rooms: tuple
    gates: tuple
    warnings: list[str]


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

    pedalboard = load_pedalboard() or nodes.ScientificEffects()
    kernel = lambda: _track_room_plugin(pedalboard, sample_rate, room, decay, low, high)
    measured = _measure_reverb_edc_chunked(
        pedalboard, SimpleNamespace(reverb_profile=room), sample_rate, cache_root, numpy, delay,
        kernel=kernel, extra_signature={'scope': 'track', 'decay': decay, 'low': low, 'high': high,
                                        'backend': 'scipy' if isinstance(pedalboard, nodes.ScientificEffects)
                                        else 'pedalboard'},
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
    temp_path = None
    try:
        analysis_dir.mkdir(parents=True, exist_ok=True)
        temp_path = analysis_dir / ("edc-%s.tmp" % uuid.uuid4().hex)
        temp_path.write_text(
            json.dumps(measured, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temp_path, cache_path)
    except OSError:
        if temp_path is not None:
            try:
                temp_path.unlink()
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
        if pedalboard is None:
            pedalboard = load_pedalboard()
        if pedalboard is None:
            pedalboard = nodes.ScientificEffects()

        self._numpy = numpy
        self._soundfile = soundfile
        self._pedalboard = pedalboard
        self.effects_backend = "scipy" if isinstance(pedalboard, nodes.ScientificEffects) else "pedalboard"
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
        self.duration_frames = self._duration(settings)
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
        self._first = True
        self._effects_signature = self._effect_structure(options, settings)
        self._eq_chain = ()
        self._compressor = ()
        self._reverb = None
        self._reverb_stage = None
        self._warnings: list[str] = []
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
            self._handles = [
                soundfile.SoundFile(str(path), "r")
                for path in (*prepared.vocal_paths, prepared.backing_path) if path is not None
            ]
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

    def _duration(self, settings: request_contract._Settings) -> int:
        end = self._source_end(settings)
        # Muting the return must not shrink the transport or reset the room.
        track_delays = [track.fx[9] for track in (*settings.vocals, settings.backing)
                        if track.path is not None and track.fx and track.fx[7] > 0. and not track.bypass and not settings.bypass_processing]
        if settings.reverb_enabled:
            track_delays.append(self._options.reverb_predelay_ms)
        if track_delays:
            end += nodes._reverb_tail_budget_frames(max(track_delays), self.sample_rate)
        return int(end)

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
                          settings: request_contract._Settings) -> tuple[Any, ...]:
        eq_identity = (
            tuple(options.eq_bands)
            if options.eq_bands is not None else None
        )
        track_effects = tuple((track.bypass, track.eq_bands, track.compression_strength, track.deess_strength, track.fx)
                              for track in (*settings.vocals, settings.backing))
        return (settings.bypass_processing, track_effects,
            eq_identity,
            float(settings.eq_low_cut_hz),
            float(settings.eq_presence_db),
            float(settings.compression_strength),
            settings.reverb_enabled,
            str(settings.reverb_profile),
            int(nodes._predelay_frames(
                options.reverb_predelay_ms, self.sample_rate)),
            tuple(track.offset_seconds if track.deess_strength > 0.0 and audible else None
                  for track, audible in zip(settings.vocals, request_contract._audibility(settings)[0])),
        )

    def _reverb_signature(self, reverb: Any, settings: Any, options: Any) -> tuple:
        return (
            bool(reverb is not None),
            str(settings.reverb_profile),
            float(options.reverb_predelay_ms),
            int(self.sample_rate),
        )

    def _prepare_reverb_edc(self, built: _BuiltEffects, settings: Any,
                            options: Any) -> dict[str, Any]:
        signature = self._reverb_signature(built.reverb, settings, options)
        if built.reverb is None:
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
            measured = _measure_reverb_edc_chunked(
                self._pedalboard, settings, self.sample_rate,
                self._cache_root, self._numpy, options.reverb_predelay_ms,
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
            measured = _measure_reverb_edc_chunked(
                self._pedalboard, self._request_settings, self.sample_rate,
                self._cache_root, self._numpy,
                self._options.reverb_predelay_ms,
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

    def _build_effects(self, settings, options) -> _BuiltEffects:
        warnings: list[str] = []
        try:
            eq_chain, compressor, deessers, track_rooms, gates = [], [], [], [], []
            for track in (*settings.vocals, settings.backing):
                bypass = settings.bypass_processing or track.bypass
                track_settings = replace(settings,
                    eq_bands=settings.eq_bands if track.eq_bands is None else track.eq_bands,
                    compression_strength=(settings.compression_strength if track.compression_strength is None
                                          else track.compression_strength))
                eq_chain.append(None if bypass else audition._make_eq_chain(
                    self._pedalboard, track_settings, audition._v3_options(None, track_settings),
                    self.sample_rate, warnings))
                fx = None if bypass else track.fx
                if fx is None:
                    compressor.append(None if bypass else audition._make_compressor(self._pedalboard, track_settings, warnings))
                    track_rooms.append(None)
                    gates.append(None)
                else:
                    active, threshold, ratio, attack, release, gate, room, wet, decay, delay, low, high = fx
                    compressor.append(self._pedalboard.Compressor(
                        threshold_db=threshold, ratio=ratio, attack_ms=attack, release_ms=release,
                    ) if active else None)
                    gates.append((10. ** (gate / 20.), nodes._Envelope(self.sample_rate, .012)) if gate > -80. else None)
                    if wet > 0.:
                        plugin = _track_room_plugin(self._pedalboard, self.sample_rate, room, decay, low, high)
                        track_rooms.append(_ExactDelayedProcessor(
                            plugin, nodes._predelay_frames(delay, self.sample_rate), self.channels, self._numpy,
                        ))
                    else:
                        track_rooms.append(None)
                deessers.append(nodes.VocalDeesser(self.sample_rate, self.channels, self._pedalboard)
                                 if not bypass and track.deess_strength > 0. else None)
            reverb = None if settings.bypass_processing else nodes._make_reverb(self._pedalboard, settings)
        except Exception as error:
            raise MixdownError(
                "无法创建 PRE-LIMITER 人声处理链。"
            ) from error
        reverb_stage = None
        if reverb is not None:
            delay_frames = nodes._predelay_frames(
                options.reverb_predelay_ms, self.sample_rate,
            )
            reverb_stage = _ExactDelayedProcessor(
                reverb, delay_frames, self.channels, self._numpy,
            )
        return _BuiltEffects(
            structure=self._effect_structure(options, settings),
            eq_chain=eq_chain,
            compressor=compressor,
            reverb=reverb,
            reverb_stage=reverb_stage,
            deessers=deessers,
            track_rooms=track_rooms,
            gates=gates,
            warnings=warnings,
        )

    def _rebuild_effects(self, built: _BuiltEffects | None = None, *,
                         measure_ir: bool = False,
                         reverb_edc: dict[str, Any] | None = None) -> None:
        if built is None:
            built = self._build_effects(self._request_settings, self._options)
        elif built.structure != self._effect_structure(
                self._options, self._request_settings):
            raise ValueError("候选 DSP 效果计划与当前参数不一致。")
        self._eq_chain = built.eq_chain
        self._compressor = built.compressor
        self._reverb = built.reverb
        self._reverb_stage = built.reverb_stage
        self._deessers = built.deessers
        self._track_rooms, self._track_gates = built.track_rooms, built.gates
        self._warnings = list(built.warnings)
        self._first = True
        self.effect_rebuild_count += 1
        if not self._measure_reverb:
            return
        if self._spectrum is None:
            self._spectrum = _LiveSpectrumAnalyzer(
                self.sample_rate, self.channels, self._numpy
            )
        signature = (
            bool(built.reverb is not None),
            str(self._request_settings.reverb_profile),
            float(self._options.reverb_predelay_ms),
            int(self.sample_rate),
        )
        if measure_ir:
            self._measure_reverb_kernel_now()
        elif signature == self._reverb_kernel_signature:
            pass
        elif reverb_edc is not None:
            result = dict(reverb_edc)
            result["effects_rebuild_count"] = int(self.effect_rebuild_count)
            with self._reverb_ir_lock:
                self._reverb_kernel_signature = signature
                self._reverb_kernel_cache[signature] = dict(result)
                self._reverb_kernel_edc = result
        elif signature != self._reverb_kernel_signature:
            with self._reverb_ir_lock:
                cached = self._reverb_kernel_cache.get(signature)
                if cached is not None:
                    result = dict(cached)
                    result["effects_rebuild_count"] = int(self.effect_rebuild_count)
                    self._reverb_kernel_signature = signature
                    self._reverb_kernel_edc = result
                else:
                    raise RuntimeError(
                        "结构参数缺少 control 线程生成的真实 IR 测量计划。"
                    )

    def _process_block(self, start: int, frames: int, *,
                       allow_terminal_padding: bool,
                       capture_telemetry: bool = True) -> Any:
        numpy = self._numpy
        settings = self._request_settings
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
                "deess_gr_db": 0.0 if self._deessers[index] is not None else None,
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
                zip(self._handles, lengths, audibility, tracks)):
            if not audible:
                continue
            is_vocal = index < len(settings.vocals)
            meter = (track_telemetry[index] if is_vocal else backing_telemetry) if capture_telemetry else None
            offset = round(track.offset_seconds * self.sample_rate)
            source_start = start - offset
            destination_start = max(0, -source_start)
            source_index = max(0, source_start)
            count = min(frames - destination_start, source_frames - source_index)
            deesser, eq, compressor = self._deessers[index], self._eq_chain[index], self._compressor[index]
            room, gate = self._track_rooms[index], self._track_gates[index]
            if count <= 0 and not any((deesser, eq, compressor, room, gate)):
                continue
            track_block = numpy.zeros((frames, channels), dtype=numpy.float32)
            if count > 0:
                track_block[destination_start:destination_start + count] = audition._read_frames(
                    handle, source_index, count, channels, numpy,
                )
            gain = numpy.float32(10. ** (track.gain_db / 20.))
            pan = numpy.asarray(audition._pan_gains(track.pan), dtype=numpy.float32)
            if deesser is not None:
                original = track_block
                track_block, reduction_db = deesser.process(track_block, track.deess_strength)
                if meter is not None:
                    meter["deess_gr_db"] = round(reduction_db, 3)
                if self._reduction_track == index:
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
            if eq is not None:
                track_block = _process_exact(eq, track_block, self.sample_rate, self._first, numpy,
                                             allow_terminal_padding=allow_terminal_padding)
            if capture_telemetry:
                if is_vocal:
                    after_eq += track_block
                else:
                    backing_after_eq += track_block
            if gate is not None:
                threshold, envelope = gate
                target = numpy.max(numpy.abs(track_block), axis=1) >= threshold
                track_block *= envelope.follow(target.astype(numpy.float64)).astype(numpy.float32)[:, None]
            if compressor is not None:
                dry = track_block
                track_block = _process_exact(compressor, dry, self.sample_rate, self._first, numpy,
                                             allow_terminal_padding=allow_terminal_padding)
                if meter is not None:
                    meter["gr_db"] = _gr_metrics(dry, track_block, numpy)["gr_db"]
            if room is not None:
                wet = numpy.float32(track.fx[7])
                reflected = room.process(track_block, self.sample_rate, self._first, numpy,
                                         allow_terminal_padding=allow_terminal_padding)
                track_block = track_block * (1. - wet) + reflected * wet
            elif (not track.bypass and not settings.bypass_processing and track.reverb_send > 0.
                  and (not track.fx or track.fx[7] < 0.)):
                send_block += track_block * numpy.float32(track.reverb_send)
            if is_vocal:
                vocal_block += track_block
            else:
                backing_block += track_block

        vocal = vocal_block
        compressor_metrics = None
        if capture_telemetry:
            reductions = [row["gr_db"] for row in track_telemetry]
            compressor_metrics = {
                "enabled": any(plugin is not None for plugin in self._compressor),
                "gr_db": min(reductions, default=0.),
                "gr_peak_db": min(reductions, default=0.),
                "input_rms_dbfs": round(_rms_dbfs(after_eq, numpy), 4),
                "output_rms_dbfs": round(_rms_dbfs(vocal, numpy), 4),
                "scope": "individual_vocal_tracks",
                "method": "aligned_rms_db_difference",
            }
        dry_before_reverb = vocal if capture_telemetry else None
        wet = None
        if self._reverb_stage is not None:
            wet = self._reverb_stage.process(
                send_block, self.sample_rate, self._first, numpy,
                allow_terminal_padding=allow_terminal_padding,
            )
            wet = wet * numpy.float32(settings.reverb_mix)
            vocal = vocal + wet
        self._first = False
        if capture_telemetry:
            if self._spectrum is None:
                self._spectrum = _LiveSpectrumAnalyzer(
                    self.sample_rate, self.channels, numpy
                )
            spec_before, spec_after = before_eq, after_eq
            if not numpy.any(spec_before) and numpy.any(backing_before_eq):
                spec_before, spec_after = backing_before_eq, backing_after_eq
            self._spectrum.feed(start, spec_before, spec_after)

        mixed = numpy.add(vocal, backing_block, dtype=numpy.float32)
        if not settings.bypass_processing:
            mixed = nodes._apply_width(mixed, float(settings.width), numpy)
        if self._reduction_track is not None:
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
            "spectrum": self._spectrum.payload(),
            "reverb": {
                "enabled": self._reverb_stage is not None,
                "mix": float(settings.reverb_mix),
                "live": _reverb_levels(send_meter, wet_meter, dry_meter),
                "kernel_edc": self.reverb_measurement(),
            },
        })
        return mixed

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

    def _default_preroll_frames(self, target: int) -> int:
        has_reverb_send = any(
            audible and track.reverb_send > 0.0
            for track, audible in zip(
                self._request_settings.vocals,
                request_contract._audibility(self._request_settings)[0],
            )
        )
        seconds = min(
            REALTIME_DEFAULT_WARMUP_MAX_SECONDS,
            audition._audition_preroll_seconds(
                self._request_settings, self.sample_rate, has_reverb_send,
            ),
        )
        if any(self._track_rooms):
            seconds = max(seconds, 1.5)
        if any(deesser is not None for deesser in self._deessers):
            seconds = max(seconds, .45)
        return min(target, max(0, int(math.ceil(seconds * self.sample_rate))))

    def _warm_to(self, target: int, requested_preroll: int | None,
                 reason: str) -> None:
        if requested_preroll is None:
            warmup_frames = self._default_preroll_frames(target)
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
        if (0 < warmup_frames < MIN_STATEFUL_BLOCK_FRAMES
                and target < self.duration_frames):
            # A non-terminal history shorter than four frames cannot identify
            # two channels safely.  Start with a fresh graph instead of feeding
            # hidden padding into FX state.
            warmup_frames = 0
            bounded = True
            skipped_short = True
            strategy = "skipped_history_below_safe_stateful_quantum"
        warmup_start = max(0, target - warmup_frames)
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
        """Reset effects, seek sources, and synchronously warm bounded history."""
        if isinstance(frame, bool) or not isinstance(frame, int):
            raise TypeError("frame 必须是整数。")
        if frame < 0:
            raise ValueError("frame 不能为负数。")
        with self._lock:
            self._ensure_open()
            self._telemetry_records.clear()
            if self._spectrum is not None:
                self._spectrum.reset()
            self._rebuild_effects()
            self._warm_to(frame, preroll_frames, "seek")

    def set_parameters(self, request: Mapping[str, Any]) -> None:
        """Apply validated parameters without rendering an intermediate file.

        Gain, pan, reverb send, mute/solo and width change only future block
        scalars.  A structural EQ/compressor/reverb/pre-delay change rebuilds
        that graph and warms bounded source history at the current position.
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
        with self._lock:
            rebuild = structure != self._effects_signature
        built = self._build_effects(settings, options) if rebuild else None
        reverb_edc = (
            self._prepare_reverb_edc(built, settings, options)
            if built is not None and self._measure_reverb else None
        )
        return _PreparedParameters(
            owner, settings, options, reduction_track=reduction_track, effects=built,
            effects_structure=structure, reverb_edc=reverb_edc,
        )

    def apply_parameters(self, prepared: _PreparedParameters) -> None:
        """Apply an already validated, session-owned plan at a block boundary."""
        with self._lock:
            self._ensure_open()
            if not isinstance(prepared, _PreparedParameters) or prepared.owner is not self._parameter_owner:
                raise ValueError('参数计划不属于当前 PRE-LIMITER 会话。')
            settings, options = prepared.settings, prepared.options
            previous_position = int(self.position_frame)
            self._request_settings = settings
            self._options = options
            self._reduction_track = prepared.reduction_track
            self.source_end_frame = self._source_end(settings)
            self.duration_frames = self._duration(settings)
            structure = self._effect_structure(options, settings)
            if structure != self._effects_signature:
                built = prepared.effects
                reverb_edc = prepared.reverb_edc
                if built is None or built.structure != structure:
                    # Recover safely from rapid control-thread toggles (S0 -> S1 -> S0)
                    # where prepare_parameters saw the previous signature before DSP applied S1.
                    built = self._build_effects(settings, options)
                    reverb_edc = (
                        self._prepare_reverb_edc(built, settings, options)
                        if self._measure_reverb else None
                    )
                self._effects_signature = structure
                self._telemetry_records.clear()
                # The window is a measurement of consecutive rendered audio.
                # Keep it across an edit: rebuilding every 65 ms must not
                # starve the 100 ms analysis window. Seeks still reset it.
                self._rebuild_effects(built, reverb_edc=reverb_edc)
                self._warm_to(
                    previous_position, None,
                    "structural_parameter_change",
                )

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
                "telemetry_schema": TELEMETRY_SCHEMA,
                "telemetry_history_blocks": TELEMETRY_HISTORY_BLOCKS,
                "telemetry_spectrum_interval_ms": TELEMETRY_SPECTRUM_INTERVAL_MS,
                "reverb_kernel_edc": self.reverb_measurement(),
                "last_warmup": dict(self.last_warmup),
                "warnings": list(self._warnings),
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
            self._eq_chain = None
            self._compressor = None
            self._reverb = None
            self._reverb_stage = None
            self._telemetry_records.clear()
            self._spectrum = None
            self._closed = True
