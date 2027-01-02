"""Decoded source cache and shared DSP construction for continuous mixing."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import json
import math
from pathlib import Path
import threading
from typing import Any, Callable, Mapping
import uuid

import re
from vwa.app.vwa_io import atomic_json
from vwa.mixdown.mixdown_ffmpeg import MixdownError, _check_cancel, _ffmpeg_executable, _run_ffmpeg
from vwa.mixdown import mixdown_request as request_contract
from vwa.mixdown import mixdown_nodes as nodes


AUDITION_CACHE_SCHEMA = "vwa.audio_mixdown.audition-cache/v3"
REVERB_EDC_SCHEMA = "vwa.audio_mixdown.reverb-edc/v1"
AUDITION_PREROLL_SECONDS = 0.35
# Bound only pathological low-frequency/high-Q EQ history.
AUDITION_EQ_PREROLL_MAX_SECONDS = 8.0
AUDITION_EDC_TAIL_SECONDS = 2.0
AUDITION_EDC_HZ = 120.0
AUDITION_EDC_MIN_DB = -60.0
AUDITION_SPECTRUM_INTERVAL_MS = 1000.0 / 30.0
AUDITION_SPECTRUM_WINDOW_MS = 100.0
AUDITION_SPECTRUM_MAX_BINS = 128
AUDITION_SPECTRUM_MIN_HZ = 20.0
AUDITION_SPECTRUM_MAX_HZ = 20000.0
AUDITION_SPECTRUM_MIN_FFT_SIZE = 256
AUDITION_SPECTRUM_MAX_FFT_SIZE = 16384
AUDITION_SPECTRUM_DB_DECIMALS = 3
AUDITION_SPECTRUM_FREQUENCY_DECIMALS = 4
AUDITION_MEMORY_CACHE_GENERATIONS = 2


@dataclass(frozen=True)
class _PreparedSources:
    token: str
    sample_rate: int
    channels: int
    generation: Path
    vocal_paths: tuple[Path, ...]
    vocal_frames: tuple[int, ...]
    backing_path: Path | None
    backing_frames: int
    cache_hit: bool
    cache_source: str


@dataclass(frozen=True)
class _V3Options:
    uses_v3: bool
    eq_bands: tuple[dict[str, Any], ...] | None
    reverb_sends: tuple[float, ...]
    reverb_predelay_ms: float
    width: float
    backend_fields: dict[str, bool]
    shimmed_fields: tuple[str, ...]
    status: str


_MEMORY_LOCK = threading.Lock()
_PREPARED_MEMORY: OrderedDict[tuple[str, str], _PreparedSources] = OrderedDict()
_SOURCE_INFO_MEMORY: OrderedDict[str, tuple[int, tuple[int, ...]]] = OrderedDict()


def _append_warning(warnings: list[str], message: str) -> None:
    if message and message not in warnings:
        warnings.append(message)


def _source_rows(settings: request_contract._Settings) -> list[dict[str, Any]]:
    sources = [
        ("vocal", index, track.path)
        for index, track in enumerate(settings.vocals)
    ]
    if settings.instrumental_path is not None:
        sources.append(("backing", 0, settings.instrumental_path))
    rows = []
    for role, index, path in sources:
        fingerprint = _source_fingerprint(path)
        rows.append({
            "role": role,
            "index": index,
            "path": request_contract._normal_path(path),
            "device": int(fingerprint[0]),
            "inode": int(fingerprint[1]),
            "bytes": int(fingerprint[2]),
            "mtime_ns": int(fingerprint[3]),
        })
    return rows


def _decoder_identity(ffmpeg: Path) -> dict[str, Any]:
    """Invalidate decoded audio if the selected FFmpeg executable changes."""
    fingerprint = _source_fingerprint(ffmpeg)
    return {"path": request_contract._normal_path(ffmpeg), "device": int(fingerprint[0]),
            "inode": int(fingerprint[1]), "bytes": int(fingerprint[2]),
            "mtime_ns": int(fingerprint[3])}


def _cache_token(rows: list[dict[str, Any]], channels: int | None = None,
                 decoder: dict[str, Any] | None = None) -> str:
    encoded = json.dumps(
        {"schema": AUDITION_CACHE_SCHEMA, "sources": rows, "channels": channels,
         "decoder": decoder},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _safe_cached_name(value: Any) -> bool:
    name = str(value)
    return bool(name) and Path(name).name == name and name not in (".", "..")


def _memory_key(cache_root: Path, token: str) -> tuple[str, str]:
    return (request_contract._normal_path(cache_root), token)


def _memory_get(cache_root: Path, token: str) -> _PreparedSources | None:
    key = _memory_key(cache_root, token)
    with _MEMORY_LOCK:
        cached = _PREPARED_MEMORY.get(key)
        if cached is not None:
            paths = (*cached.vocal_paths, cached.backing_path)
            if all(path.is_file() for path in paths if path is not None):
                _PREPARED_MEMORY.move_to_end(key)
                return replace(cached, cache_hit=True, cache_source="memory")
            _PREPARED_MEMORY.pop(key, None)
    return None


def _memory_put(cache_root: Path, prepared: _PreparedSources) -> None:
    key = _memory_key(cache_root, prepared.token)
    with _MEMORY_LOCK:
        _PREPARED_MEMORY[key] = replace(
            prepared, cache_hit=True, cache_source="disk"
        )
        _PREPARED_MEMORY.move_to_end(key)
        while len(_PREPARED_MEMORY) > AUDITION_MEMORY_CACHE_GENERATIONS:
            _PREPARED_MEMORY.popitem(last=False)


def _valid_cached_sources(cache_root: Path, rows: list[dict[str, Any]],
                          token: str, soundfile: Any, channels: int,
                          decoder: dict[str, Any]) -> _PreparedSources | None:
    generation = cache_root / token[:16]
    manifest_path = generation / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if manifest.get("schema") != AUDITION_CACHE_SCHEMA:
        return None
    if manifest.get("sources") != rows:
        return None
    if manifest.get('channels') != channels:
        return None
    if manifest.get('decoder') != decoder:
        return None
    try:
        sample_rate = int(manifest["sample_rate"])
        vocal_names = list(manifest["vocals"])
        backing_name = manifest["backing"]
        has_backing = rows[-1]["role"] == "backing"
        if (not vocal_names or len(vocal_names) != len(rows) - has_backing
                or not all(_safe_cached_name(name) for name in vocal_names)
                or (not _safe_cached_name(backing_name) if has_backing else backing_name is not None)):
            return None
        vocal_paths = tuple(generation / str(name) for name in vocal_names)
        backing_path = generation / backing_name if has_backing else None
        vocal_frames = []
        for path in vocal_paths:
            info = soundfile.info(str(path))
            if int(info.samplerate) != sample_rate or int(info.channels) != channels:
                return None
            vocal_frames.append(int(info.frames))
        backing_frames = 0
        if backing_path is not None:
            backing_info = soundfile.info(str(backing_path))
            if int(backing_info.samplerate) != sample_rate or int(backing_info.channels) != channels:
                return None
            backing_frames = int(backing_info.frames)
        if tuple(vocal_frames) != tuple(int(value) for value in manifest["vocal_frames"]):
            return None
        if backing_frames != int(manifest["backing_frames"]):
            return None
        return _PreparedSources(
            token=token,
            sample_rate=sample_rate,
            channels=channels,
            generation=generation,
            vocal_paths=vocal_paths,
            vocal_frames=tuple(vocal_frames),
            backing_path=backing_path,
            backing_frames=backing_frames,
            cache_hit=True,
            cache_source="disk",
        )
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return None


def _prepare_sources(settings: request_contract._Settings, cache_root: Path,
                     ffmpeg: Path, soundfile: Any,
                     cancel: Callable[[], Any] | None,
                     rows: list[dict[str, Any]] | None = None) -> _PreparedSources:
    rows = list(rows) if rows is not None else _source_rows(settings)
    decoder = _decoder_identity(ffmpeg)
    info_token = _cache_token(rows, decoder=decoder)
    with _MEMORY_LOCK:
        source_info = _SOURCE_INFO_MEMORY.get(info_token)
    if source_info is None:
        cache_root.mkdir(parents=True, exist_ok=True)
        infos = []
        for index, path in enumerate(path for path in (*(track.path for track in settings.vocals),
                                                     settings.instrumental_path) if path is not None):
            log = cache_root / ('probe-' + uuid.uuid4().hex + '.log')
            try:
                infos.append(_probe_audio(path, ffmpeg, log, cancel))
            finally:
                try: log.unlink()
                except OSError: pass
        source_info = (int(infos[-1].sample_rate), tuple(int(info.channels) for info in infos))
        with _MEMORY_LOCK:
            _SOURCE_INFO_MEMORY[info_token] = source_info
            _SOURCE_INFO_MEMORY.move_to_end(info_token)
            while len(_SOURCE_INFO_MEMORY) > 16:
                _SOURCE_INFO_MEMORY.popitem(last=False)
    sample_rate, source_channels = source_info
    channels = 2
    token = _cache_token(rows, channels, decoder)
    cached = _memory_get(cache_root, token)
    if cached is not None:
        _check_cancel(cancel)
        return cached

    cache_root.mkdir(parents=True, exist_ok=True)
    cached = _valid_cached_sources(cache_root, rows, token, soundfile, channels, decoder)
    if cached is not None:
        _check_cancel(cancel)
        _memory_put(cache_root, cached)
        return cached

    generation = cache_root / token[:16]
    generation.mkdir(parents=True, exist_ok=True)
    stage = generation / ("s-" + uuid.uuid4().hex[:8])
    stage.mkdir(parents=True, exist_ok=False)
    try:
        decode_tasks = [
            (index, track.path, stage / ("v%d.wav" % (index + 1)),
             stage / ("decode-vocal-%d.log" % (index + 1)))
            for index, track in enumerate(settings.vocals)
        ]
        backing_stage = None
        if settings.instrumental_path is not None:
            backing_stage = stage / "b.wav"
            decode_tasks.append((-1, settings.instrumental_path, backing_stage, stage / "decode-backing.log"))

        vocal_paths = [stage / ("v%d.wav" % (index + 1)) for index in range(len(settings.vocals))]
        vocal_frames = [0] * len(settings.vocals)
        backing_frames = 0

        def _decode_one(task):
            idx, src_path, dst_path, log_path = task
            info = _decode_to_float_wav(
                src_path, dst_path, sample_rate, channels, ffmpeg, log_path, cancel,
            )
            return idx, int(info.frames)

        # Wave U2 (CM-6): parallelize per-track FFmpeg decode across a bounded pool.
        if len(decode_tasks) > 1:
            import concurrent.futures
            import os

            workers = min(4, len(decode_tasks), max(2, os.cpu_count() or 2))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_decode_one, task) for task in decode_tasks]
                for future in concurrent.futures.as_completed(futures):
                    idx, frames_count = future.result()
                    if idx < 0:
                        backing_frames = frames_count
                    else:
                        vocal_frames[idx] = frames_count
        else:
            for task in decode_tasks:
                idx, frames_count = _decode_one(task)
                if idx < 0:
                    backing_frames = frames_count
                else:
                    vocal_frames[idx] = frames_count
        _check_cancel(cancel)

        final_vocals = tuple(
            generation / ("v%d.wav" % (index + 1))
            for index in range(len(vocal_paths))
        )
        from vwa.app.vwa_io import replace_file
        final_backing = generation / "b.wav" if backing_stage is not None else None
        for source, destination in zip(vocal_paths, final_vocals, strict=True):
            replace_file(source, destination)
        if final_backing is not None:
            replace_file(backing_stage, final_backing)
        manifest = {
            "schema": AUDITION_CACHE_SCHEMA,
            "sources": rows,
            "decoder": decoder,
            "sample_rate": sample_rate,
            "channels": channels,
            "vocals": [path.name for path in final_vocals],
            "vocal_frames": vocal_frames,
            "backing": final_backing.name if final_backing is not None else None,
            "backing_frames": backing_frames,
        }
        atomic_json(generation / "manifest.json", manifest)
        prepared = _PreparedSources(
            token=token,
            sample_rate=sample_rate,
            channels=channels,
            generation=generation,
            vocal_paths=final_vocals,
            vocal_frames=tuple(vocal_frames),
            backing_path=final_backing,
            backing_frames=backing_frames,
            cache_hit=False,
            cache_source="none",
        )
        _memory_put(cache_root, prepared)
        return prepared
    finally:
        try:
            for child in stage.iterdir():
                child.unlink()
            stage.rmdir()
        except OSError:
            pass

def _v3_options(request, settings):
    bands = tuple({"type": band.kind, "freq_hz": band.freq_hz, "gain_db": band.gain_db,
                   "q": band.q, "enabled": band.enabled} for band in settings.eq_bands) if settings.eq_bands is not None else None
    return _V3Options(True, bands, tuple(track.reverb_send for track in settings.vocals),
                      settings.reverb_predelay_ms, settings.width,
                      dict.fromkeys(("eq_bands", "reverb_predelay_ms", "width", "vocal_reverb_send"), True),
                      (), "native")


def _make_eq_chain(pedalboard: Any, settings: request_contract._Settings,
                   options: _V3Options, sample_rate: int,
                   warnings: list[str]) -> Any | None:
    nyquist = sample_rate / 2.0
    plugins = []
    if options.eq_bands is not None:
        for index, band in enumerate(options.eq_bands):
            if not band["enabled"]:
                continue
            frequency = float(band["freq_hz"])
            max_frequency = min(20000.0, sample_rate * 0.45)
            if frequency > max_frequency:
                clamped = max(10.0, max_frequency)
                _append_warning(
                    warnings,
                    "eq_bands[%d] 的 %.1f Hz 超过当前采样率可用范围，试听与导出均限制到 %.1f Hz。"
                    % (index, frequency, clamped),
                )
                frequency = clamped
            band_type = str(band["type"])
            try:
                if band_type == "highpass":
                    if not hasattr(pedalboard, "HighpassFilter"):
                        raise AttributeError("HighpassFilter")
                    plugins.append(pedalboard.HighpassFilter(
                        cutoff_frequency_hz=frequency,
                    ))
                    if abs(float(band['q']) - .707) > 1e-6 or abs(float(band['gain_db'])) > 1e-12:
                        _append_warning(
                            warnings,
                            "Pedalboard 0.9.26 的 HighpassFilter 不支持自定义 Q 或增益，试听使用固定参数。",
                        )
                elif band_type == "bell":
                    plugins.append(pedalboard.PeakFilter(
                        cutoff_frequency_hz=frequency,
                        gain_db=float(band["gain_db"]),
                        q=float(band["q"]),
                    ))
                elif band_type == "lowshelf":
                    if hasattr(pedalboard, "LowShelfFilter"):
                        plugins.append(pedalboard.LowShelfFilter(
                            cutoff_frequency_hz=frequency,
                            gain_db=float(band["gain_db"]),
                            q=float(band["q"]),
                        ))
                    else:
                        plugins.append(pedalboard.PeakFilter(
                            cutoff_frequency_hz=frequency,
                            gain_db=float(band["gain_db"]),
                            q=float(band["q"]),
                        ))
                        _append_warning(
                            warnings,
                            "Pedalboard 缺少 LowShelfFilter，实时试听以 PeakFilter 近似。",
                        )
                elif band_type == "highshelf":
                    if hasattr(pedalboard, "HighShelfFilter"):
                        plugins.append(pedalboard.HighShelfFilter(
                            cutoff_frequency_hz=frequency,
                            gain_db=float(band["gain_db"]),
                            q=float(band["q"]),
                        ))
                    else:
                        plugins.append(pedalboard.PeakFilter(
                            cutoff_frequency_hz=frequency,
                            gain_db=float(band["gain_db"]),
                            q=float(band["q"]),
                        ))
                        _append_warning(
                            warnings,
                            "Pedalboard 缺少 HighShelfFilter，实时试听以 PeakFilter 近似。",
                        )
            except (AttributeError, TypeError, ValueError) as error:
                raise MixdownError(
                    "eq_bands[%d] 的 %s 无法用于试听（%s）。"
                    % (index, band_type, str(error) or type(error).__name__)
                ) from error
    else:
        if settings.eq_low_cut_hz:
            if settings.eq_low_cut_hz >= nyquist * 0.95:
                raise ValueError("高通频率必须低于输出采样率的奈奎斯特频率。")
            plugins.append(pedalboard.HighpassFilter(
                cutoff_frequency_hz=float(settings.eq_low_cut_hz)
            ))
        if settings.eq_presence_db:
            center = min(3200.0, nyquist * 0.65)
            plugins.append(pedalboard.PeakFilter(
                cutoff_frequency_hz=center,
                gain_db=float(settings.eq_presence_db),
                q=0.75,
            ))
    if not plugins:
        return None
    try:
        return pedalboard.Pedalboard(plugins)
    except Exception as error:
        raise MixdownError("无法创建实时试听 EQ 链。") from error


def _make_compressor(pedalboard: Any, settings: request_contract._Settings,
                     warnings: list[str]) -> Any | None:
    if settings.compression_strength <= 0.0:
        return None
    strength = settings.compression_strength
    try:
        return pedalboard.Compressor(
            threshold_db=-8.0 - 12.0 * strength,
            ratio=1.0 + 2.0 * strength,
            attack_ms=25.0 - 10.0 * strength,
            release_ms=120.0 + 80.0 * strength,
        )
    except Exception as error:
        raise MixdownError(
            "当前 Pedalboard 无法创建试听压缩器（%s）。"
            % (str(error) or type(error).__name__)
        ) from error


class _DelayedProcessor:
    """A stateful pre-delay in front of one Pedalboard processor."""

    def __init__(self, plugin: Any, delay_frames: int, channels: int, numpy: Any):
        self.plugin = plugin
        self.delay_frames = max(0, int(delay_frames))
        self.channels = int(channels)
        self.numpy = numpy
        self.carry = numpy.zeros((self.delay_frames, channels), dtype=numpy.float32)

    def process(self, block: Any, sample_rate: int, first: bool, numpy: Any) -> Any:
        if self.delay_frames <= 0:
            return nodes._pedalboard_process(
                self.plugin, block, sample_rate, first, numpy
            )
        combined = numpy.concatenate((self.carry, block), axis=0)
        current = combined[:len(block)]
        self.carry = numpy.ascontiguousarray(combined[len(block):], dtype=numpy.float32)
        return nodes._pedalboard_process(
            self.plugin, current, sample_rate, first, numpy
        )

def _eq_history_seconds(settings: request_contract._Settings, sample_rate: int) -> float:
    """Estimate the slowest supported IIR resonance down to the tail floor."""
    max_frequency = min(20000.0, sample_rate * 0.45)
    filters: list[tuple[float, float]] = []
    if settings.eq_bands is None:
        if settings.eq_low_cut_hz:
            filters.append((settings.eq_low_cut_hz, 0.707))
        if settings.eq_presence_db:
            filters.append((min(3200.0, sample_rate * 0.325), 0.75))
    else:
        for band in settings.eq_bands:
            if not band.enabled:
                continue
            if band.kind == "highpass":
                q = 0.707
            else:
                if abs(band.gain_db) <= 1e-12:
                    continue
                q = band.q
            filters.append((band.freq_hz, q))
    if not filters:
        return 0.0
    slowest_tau = max(
        max(0.0, float(q)) / (math.pi * max(10.0, min(float(frequency), max_frequency)))
        for frequency, q in filters
    )
    amplitude_floor = 10.0 ** (nodes.TAIL_FLOOR_DBFS / 20.0)
    settling = slowest_tau * -math.log(amplitude_floor)
    return min(AUDITION_EQ_PREROLL_MAX_SECONDS, max(0.0, settling))


def _audition_preroll_seconds(settings: request_contract._Settings, sample_rate: int,
                              has_reverb_send: bool) -> float:
    required = max(AUDITION_PREROLL_SECONDS, _eq_history_seconds(settings, sample_rate))
    if settings.reverb_enabled and has_reverb_send:
        predelay_seconds = (nodes._predelay_frames(
            settings.reverb_predelay_ms, sample_rate
        ) / float(sample_rate))
        required = max(
            required,
            nodes.MAX_REVERB_TAIL_SECONDS + predelay_seconds + AUDITION_PREROLL_SECONDS,
        )
    return required


def _pan_gains(value: float) -> tuple[float, float]:
    if value < 0.0:
        return 1.0, 1.0 + value
    if value > 0.0:
        return 1.0 - value, 1.0
    return 1.0, 1.0


def _edc_signature(profile: str, predelay_ms: float, sample_rate: int) -> dict[str, Any]:
    return {
        "schema": REVERB_EDC_SCHEMA,
        "profile": profile,
        "predelay_ms": round(float(predelay_ms), 4),
        "sample_rate": int(sample_rate),
        "reverb_width": 0.9,
        "tail_seconds": AUDITION_EDC_TAIL_SECONDS,
        "points_hz": AUDITION_EDC_HZ,
    }


def _edc_key(signature: Mapping[str, Any]) -> str:
    encoded = json.dumps(signature, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:16]
    return "%s|%0.3fms|%dHz|%s" % (
        signature["profile"],
        float(signature["predelay_ms"]),
        int(signature["sample_rate"]),
        digest,
    )


def _valid_edc(value: Any, signature: Mapping[str, Any],
               key: str) -> dict[str, Any] | None:
    if not isinstance(value, dict) or value.get("schema") != REVERB_EDC_SCHEMA:
        return None
    if value.get("signature") != dict(signature) or value.get("key") != key:
        return None
    times = value.get("time_seconds")
    curve = value.get("edc_db")
    if not isinstance(times, list) or not isinstance(curve, list) or len(times) != len(curve):
        return None
    if len(times) < 2:
        return None
    try:
        numbers_time = [float(item) for item in times]
        numbers_curve = [float(item) for item in curve]
    except (TypeError, ValueError):
        return None
    if (not all(math.isfinite(item) for item in (*numbers_time, *numbers_curve))
            or any(b < a for a, b in zip(numbers_time, numbers_time[1:]))
            or any(item > 0.001 or item < AUDITION_EDC_MIN_DB - 0.001
                   for item in numbers_curve)):
        return None
    return dict(value)


__all__ = []  # Internal source preparation and DSP helpers only; no render service.


MAX_SOURCE_SECONDS = 6 * 60 * 60.0


@dataclass(frozen=True)
class _AudioInfo:
    path: Path
    sample_rate: int
    channels: int
    frames: int

    @property
    def duration(self) -> float:
        return self.frames / float(self.sample_rate)


def _valid_audio_info(info: _AudioInfo) -> _AudioInfo:
    if info.sample_rate < 8000 or info.sample_rate > 384000:
        raise ValueError(f"音频采样率 {info.sample_rate} Hz 不受支持（允许 8000–384000 Hz）。")
    # Wave U2 (CM-5): allow >=1ch audio (FFmpeg downmixes >2ch to stereo automatically).
    if info.channels < 1:
        raise ValueError(f"音频声道数无效：{info.channels}。")
    if info.frames <= 0:
        raise ValueError("音频没有可解码的采样。")
    if info.duration > MAX_SOURCE_SECONDS:
        raise ValueError("音频超过 6 小时资源限制，已安全拒绝。")
    return info


def _probe_with_ffmpeg(path: Path, ffmpeg: Path, log_path: Path,
                       cancel: Callable[[], Any] | None) -> _AudioInfo:
    from vwa.analysis.audio_primitives import probe_media_json

    probed = probe_media_json(path, ffmpeg=ffmpeg, timeout=30.0)
    if probed is not None and probed.has_audio and probed.sample_rate and probed.channels:
        frames = round(probed.duration * probed.sample_rate) if probed.duration is not None else 0
        return _valid_audio_info(_AudioInfo(path, probed.sample_rate, probed.channels, frames))
    _, text = _run_ffmpeg(
        [str(ffmpeg), "-nostdin", "-hide_banner", "-i", str(path)],
        log_path,
        cancel,
        f"无法读取音频信息：{path.name}。",
        timeout=30.0,
        allow_failure=True,
    )
    audio_lines = [line for line in text.splitlines() if "Audio:" in line]
    if not audio_lines:
        raise ValueError(f"文件中没有可用音频流：{path.name}。")
    audio_line = audio_lines[0]
    rate_match = re.search(r"(\d+)\s*Hz", audio_line, re.IGNORECASE)
    if not rate_match:
        raise ValueError(f"无法确认音频采样率：{path.name}。")
    sample_rate = int(rate_match.group(1))
    if re.search(r"\bmono\b", audio_line, re.IGNORECASE):
        channels = 1
    elif re.search(r"\bstereo\b", audio_line, re.IGNORECASE):
        channels = 2
    elif re.search(r"\bquad\b", audio_line, re.IGNORECASE):
        channels = 4
    elif re.search(r"\b5\.1\b", audio_line, re.IGNORECASE):
        channels = 6
    elif re.search(r"\b7\.1\b", audio_line, re.IGNORECASE):
        channels = 8
    else:
        channel_match = re.search(r"(\d+)\s+channels", audio_line, re.IGNORECASE)
        if not channel_match:
            raise ValueError(f"无法确认音频声道数：{path.name}。")
        channels = int(channel_match.group(1))

    duration = None
    match = re.search(
        r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text, re.IGNORECASE
    )
    if match:
        duration = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
    frames = round(duration * sample_rate) if duration is not None else 0
    return _valid_audio_info(_AudioInfo(path, sample_rate, channels, frames))


def _probe_audio(path: Path, ffmpeg: Path | None, log_path: Path,
                 cancel: Callable[[], Any] | None) -> _AudioInfo:
    _check_cancel(cancel)
    try:
        import soundfile as sf
        info = sf.info(str(path))
        return _valid_audio_info(_AudioInfo(
            path=path,
            sample_rate=int(info.samplerate),
            channels=int(info.channels),
            frames=int(info.frames),
        ))
    except (ImportError, RuntimeError, OSError, ValueError):
        # Some containers are decoded by FFmpeg but not by libsndfile.  The
        # fallback still obtains the values needed to plan the render.  UI
        # metadata probes may omit FFmpeg until the fast path actually fails.
        return _probe_with_ffmpeg(
            path, ffmpeg or _ffmpeg_executable(), log_path, cancel)


def _decode_to_float_wav(source: Path, target: Path, sample_rate: int, channels: int,
                         ffmpeg: Path, log_path: Path,
                         cancel: Callable[[], Any] | None) -> _AudioInfo:
    _check_cancel(cancel)
    _run_ffmpeg(
        [
            str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-ar", str(sample_rate), "-ac", str(channels), "-c:a", "pcm_f32le",
            "-rf64", "auto", str(target),
        ],
        log_path,
        cancel,
        f"解码失败：{source.name}。",
    )
    try:
        import soundfile as sf
        info = sf.info(str(target))
    except Exception as error:
        raise MixdownError(f"无法读取 FFmpeg 解码结果：{source.name}。") from error
    if int(info.samplerate) != sample_rate or int(info.channels) != channels:
        raise MixdownError("解码结果与目标采样率或声道数不一致，已停止混音。")
    return _valid_audio_info(_AudioInfo(target, sample_rate, channels, int(info.frames)))


def _read_frames(handle: Any, start: int, count: int, channels: int, numpy: Any) -> Any:
    if count <= 0:
        return numpy.empty((0, channels), dtype=numpy.float32)
    handle.seek(start)
    data = handle.read(count, dtype="float32", always_2d=True)
    array = numpy.asarray(data, dtype=numpy.float32)
    if array.ndim != 2 or array.shape != (count, channels):
        raise MixdownError("解码音频帧数不足，文件可能不完整。")
    if not numpy.isfinite(array).all():
        raise ValueError("音频包含 NaN 或无穷大采样，已停止输出。")
    return numpy.ascontiguousarray(array)


def _source_fingerprint(path: Path) -> tuple[int, int, int, int]:
    try:
        stat = path.stat()
    except OSError as error:
        raise MixdownError(f"无法读取源音频状态：{path.name}。") from error
    return (
        int(getattr(stat, "st_dev", 0)),
        int(getattr(stat, "st_ino", 0)),
        int(stat.st_size),
        int(stat.st_mtime_ns),
    )
