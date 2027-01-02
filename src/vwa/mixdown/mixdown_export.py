"""Frozen, Qt-free execution plan for the simple mixdown export transaction."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
import logging
import os

_LOG = logging.getLogger(__name__)
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from vwa.mixdown.mixdown_ffmpeg import MixdownCancelled, MixdownError
from vwa.mixdown.mixdown_request import export_guard_warnings
from vwa.mixdown.mixdown_runtime import (
    application_root,
    check_cancel,
    child_python,
    normal_path_key,
    same_path,
    worker_environment,
)


@dataclass(frozen=True)
class SourceSnapshot:
    path: Path
    size: int
    mtime_ns: int

    def unchanged(self) -> bool:
        try:
            info = self.path.stat()
        except OSError:
            return False
        return (self.path.is_file()
                and int(info.st_size) == self.size
                and int(info.st_mtime_ns) == self.mtime_ns)

    def receipt_entry(self) -> dict[str, Any]:
        return {'path': str(self.path), 'bytes': self.size,
                'mtime_ns': self.mtime_ns}


@dataclass(frozen=True)
class ExportPlan:
    """One frozen render request and its source snapshots."""

    destination: Path
    temporary: Path
    sources: tuple[SourceSnapshot, ...]
    source_job: str | None
    _request_json: str = field(repr=False)
    _parameters_json: str = field(repr=False)
    overwrite: bool = True

    @property
    def export_guard_warnings(self):
        return export_guard_warnings(self.parameters)

    @property
    def request(self) -> dict[str, Any]:
        """Return a fresh request; mutating it cannot alter the plan."""
        return json.loads(self._request_json)

    @property
    def parameters(self) -> dict[str, Any]:
        """Return fresh receipt parameters; mutating it cannot alter the plan."""
        return json.loads(self._parameters_json)

    @property
    def source_paths(self) -> tuple[Path, ...]:
        return tuple(source.path for source in self.sources)

    def signatures_unchanged(self) -> bool:
        return all(source.unchanged() for source in self.sources)

    def receipt_context(self) -> dict[str, Any]:
        parameters = self.parameters
        vocal_count = len(parameters.get('vocals') or [])
        vocal_entries = [source.receipt_entry()
                         for source in self.sources[:vocal_count]]
        backing = self.sources[vocal_count].receipt_entry() if len(self.sources) > vocal_count else None
        return {
            'parameters': parameters,
            'source_job': self.source_job,
            'inputs': {
                'vocals': vocal_entries,
                'instrumental_path': backing,
            },
        }


def _resolved_source(value: Any, label: str) -> Path:
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise ValueError(label + '路径为空。')
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ValueError(label + '文件不存在或不可读取。')
    return path


def plan_export(parameters: Mapping[str, Any], *,
                source_job: Any = None, overwrite: bool = True) -> ExportPlan:
    """Freeze the final request before a worker is launched.

    The worker receives a separate copy whose output is a hidden staging WAV.
    The final request is retained only for the registration receipt.
    """
    if not isinstance(parameters, Mapping):
        raise TypeError('混音导出参数必须是字典。')
    final_request = copy.deepcopy(dict(parameters))
    raw_vocals = final_request.get('vocals')
    if not isinstance(raw_vocals, list) or not raw_vocals:
        raise ValueError('请至少选择一路歌声干声。')
    vocal_paths = []
    normalized_vocals = []
    for index, raw in enumerate(raw_vocals, 1):
        if not isinstance(raw, Mapping):
            raise ValueError('第 {0} 路歌声参数无效。'.format(index))
        item = copy.deepcopy(dict(raw))
        path = _resolved_source(item.get('path'), '第 {0} 路歌声'.format(index))
        item['path'] = str(path)
        vocal_paths.append(path)
        normalized_vocals.append(item)
    raw_instrumental = final_request.get('instrumental_path')
    instrumental = _resolved_source(raw_instrumental, '伴奏') if raw_instrumental not in (None, '') else None
    final_request['vocals'] = normalized_vocals
    final_request['instrumental_path'] = str(instrumental) if instrumental is not None else None

    raw_output = final_request.get('output_path')
    if not isinstance(raw_output, (str, os.PathLike)) or not str(raw_output).strip():
        raise ValueError('请指定新的导出 WAV 文件名。')
    destination = Path(raw_output).expanduser().resolve()
    if destination.suffix.lower() != '.wav':
        raise ValueError('导出文件必须使用 .wav 扩展名。')
    allow_overwrite = bool(overwrite)
    if not allow_overwrite and os.path.lexists(destination):
        raise FileExistsError('导出目标已存在；请换一个文件名，现有文件不会被覆盖。')
    sources = (*vocal_paths, *((instrumental,) if instrumental is not None else ()))
    # Bucket C safety invariant: output must NEVER overwrite an active input source file.
    if any(same_path(destination, path) for path in sources):
        raise ValueError('导出文件不能与任一源文件相同。')
    final_request['output_path'] = str(destination)

    while True:
        temporary = destination.with_name(
            '.' + destination.stem + '.' + uuid.uuid4().hex + '.part.wav')
        if (not os.path.lexists(temporary)
                and not any(same_path(temporary, path)
                            for path in (*sources, destination))):
            break

    render_request = copy.deepcopy(final_request)
    render_request['output_path'] = str(temporary.resolve())
    snapshots = []
    for path in sources:
        info = path.stat()
        snapshots.append(SourceSnapshot(path=path, size=int(info.st_size),
                                        mtime_ns=int(info.st_mtime_ns)))
    return ExportPlan(
        destination=destination,
        temporary=temporary.resolve(),
        sources=tuple(snapshots),
        source_job=str(source_job) if source_job else None,
        _request_json=json.dumps(render_request, ensure_ascii=False,
                                 separators=(',', ':'), sort_keys=True),
        _parameters_json=json.dumps(final_request, ensure_ascii=False,
                                    separators=(',', ':'), sort_keys=True),
        overwrite=allow_overwrite,
    )


_RENDER_WORKER = """
import json
import os
from pathlib import Path
import sys

for extra in reversed(os.environ.get('VWA_MIXDOWN_EXTRA_PATHS', '').split(os.pathsep)):
    if extra:
        sys.path.insert(0, extra)

request_path = Path(sys.argv[1])
cancel_path = Path(sys.argv[2])
request = json.loads(request_path.read_text(encoding='utf-8'))
mode = sys.argv[3]

def cancel():
    return cancel_path.exists()

def emit(event):
    value = dict(event)
    value.setdefault('event', 'progress')
    print(json.dumps(value, ensure_ascii=False), flush=True)

try:
    if mode == 'compare':
        from vwa.mixdown.mixdown_loudness import compare_range
        result = compare_range(**request, cancel=cancel, work_dir=request_path.parent)
    elif mode == 'waveform':
        from vwa.mixdown.mixdown_waveform import measure_tracks
        result = measure_tracks(request['rows'], work_dir=request_path.parent, cancel=cancel)
    else:
        from vwa.mixdown.mixdown_export import render_wav as render
        result = render(request, cancel=cancel, progress=emit)
    if not isinstance(result, dict):
        raise TypeError('mixdown worker did not return a dictionary')
    print(json.dumps({'event': 'done', 'fraction': 1.0, 'report': result},
                     ensure_ascii=False), flush=True)
except Exception as error:
    print(type(error).__name__ + ': ' + str(error), file=sys.stderr, flush=True)
    raise SystemExit(1)
"""


def render_once(request: Mapping[str, Any],
                check: Callable[[], Any] | None,
                progress: Callable[[dict[str, Any]], Any] | None = None) -> dict[str, Any]:
    """Run the shared renderer and forward progress outside the native UI."""
    check_cancel(check)
    return _run_worker(request, check, progress, mode='export')


def compare_once(before, after, bounds, cache_dir, check):
    start_ms, end_ms = bounds
    return _run_worker({
        'before': before, 'after': after, 'start_ms': start_ms, 'end_ms': end_ms,
        'cache_dir': str(cache_dir),
    }, check, mode='compare')


def waveforms_once(rows, check):
    from vwa.mixdown.mixdown_waveform import Waveform
    result = _run_worker({'rows': rows}, check, mode='waveform')
    return ({key: Waveform.unpack(payload) for key, payload in result['waves'].items()},
            result['errors'])


def _run_worker(request, check, progress=None, *, mode):
    check_cancel(check)
    root = Path(tempfile.mkdtemp(prefix='vwa-audio-' + mode + '-'))
    request_path = root / 'request.json'
    cancel_path = root / 'cancel.flag'
    stderr_path = root / 'stderr.txt'
    process = None
    reader = None
    output_lines = queue.Queue()
    try:
        request_path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if mode in ('compare', 'waveform'):
            flags |= getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)
        with stderr_path.open('wb') as stderr:
            process = subprocess.Popen(
                [str(child_python()), '-B', '-u', '-c', _RENDER_WORKER,
                 str(request_path), str(cancel_path), mode],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
                env=worker_environment(),
                cwd=str(application_root() or Path(__file__).resolve().parents[3]),
                creationflags=flags,
                text=True, encoding='utf-8', errors='replace', bufsize=1)
            from vwa.app.process_control import assign_process_job
            assign_process_job(process)

            def read_output():
                try:
                    for line in process.stdout:
                        output_lines.put(line)
                finally:
                    try:
                        process.stdout.close()
                    except Exception as exc:
                        _LOG.debug("close mixdown worker stdout ignored: %s", exc)

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            final_report = None
            while True:
                if check and check():
                    cancel_path.touch()
                    grace = time.monotonic() + 2.0
                    while process.poll() is None and time.monotonic() < grace:
                        time.sleep(0.05)
                    if process.poll() is None:
                        try:
                            from vwa.app.process_control import terminate_tree
                            terminate_tree(process)
                        except Exception:
                            process.kill()
                    raise MixdownCancelled('混音操作已取消。')
                try:
                    line = output_lines.get(timeout=0.05)
                except queue.Empty:
                    line = None
                if line:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        event = None
                    if isinstance(event, dict):
                        if event.get('event') == 'progress':
                            if progress is not None:
                                try:
                                    progress(event)
                                except Exception as exc:
                                    _LOG.debug("mixdown export progress callback ignored: %s", exc)
                        elif event.get('event') == 'done':
                            payload = event.get('report')
                            if isinstance(payload, dict):
                                final_report = payload
                        elif 'event' not in event:
                            final_report = event
                if (process.poll() is not None and reader is not None
                        and not reader.is_alive() and output_lines.empty()):
                    break
        stderr_text = stderr_path.read_text(encoding='utf-8', errors='replace').strip()
        if check and check():
            raise MixdownCancelled('混音操作已取消。')
        if process.returncode:
            detail = stderr_text.splitlines()[-1] if stderr_text else '混音渲染子进程失败。'
            raise RuntimeError(detail)
        if final_report is None:
            raise ValueError('混音后端没有返回可读结果。')
        return dict(final_report)
    finally:
        if process is not None and process.poll() is None:
            try:
                from vwa.app.process_control import terminate_tree
                terminate_tree(process)
            except Exception:
                try:
                    process.kill()
                except OSError:
                    pass
        if reader is not None:
            reader.join(timeout=1.0)
        import shutil
        shutil.rmtree(root, ignore_errors=True)


def validate_render_source_hashes(report: Mapping[str, Any],
                                  sources: tuple[Path, ...] | list[Path]) -> dict[str, str]:
    """Require the backend to identify every input it actually consumed."""
    hashes = report.get('source_sha256')
    if not isinstance(hashes, dict):
        raise ValueError('混音后端没有返回源音频 SHA-256 指纹。')
    normalized = {normal_path_key(path): str(value)
                  for path, value in hashes.items()}
    for source in sources:
        value = normalized.get(normal_path_key(source))
        if not isinstance(value, str) or len(value) != 64:
            raise ValueError('混音后端没有返回完整源音频指纹：' + Path(source).name)
        try:
            int(value, 16)
        except ValueError:
            raise ValueError('混音后端返回的源音频指纹无效：' + Path(source).name) from None
    return normalized


def validate_render(report: dict[str, Any],
                    output: str | os.PathLike[str]) -> dict[str, Any]:
    output = Path(output).resolve()
    if not output.is_file() or output.stat().st_size <= 0:
        raise ValueError('混音后端没有生成有效的 WAV 文件。')
    returned = report.get('output_path')
    if returned and Path(returned).resolve() != output:
        raise ValueError('混音后端返回了预期之外的文件路径。')
    report['output_path'] = str(output)
    return report


def publish_without_overwrite(temporary: str | os.PathLike[str],
                              destination: str | os.PathLike[str]) -> None:
    """Reuse the renderer's atomic new-file publication transaction."""
    _install_new_file(Path(temporary), Path(destination))


def execute(plan: ExportPlan, check: Callable[[], Any] | None = None,
            progress: Callable[[dict[str, Any]], Any] | None = None) -> dict[str, Any]:
    """Execute one frozen export plan, cleaning staging on every exit path."""
    from vwa.app.vwa_io import replace_file

    if not isinstance(plan, ExportPlan):
        raise TypeError('execute 需要 ExportPlan。')
    check_cancel(check)
    plan.destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = render_once(copy.deepcopy(plan.request), check, progress=progress)
        check_cancel(check)
        validate_render(report, plan.temporary)
        validate_render_source_hashes(report, plan.source_paths)
        check_cancel(check)
        # Bucket C guard: never overwrite any active input source file.
        if any(same_path(plan.destination, path) for path in plan.source_paths):
            raise ValueError('导出文件不能与任一源文件相同。')
        unchanged = plan.signatures_unchanged()
        if not unchanged:
            # Wave U2 (CM-4): once decode & render succeeded, do not throw away the WAV on mtime touch.
            _LOG.warning('Source file metadata changed during mixdown export; publishing rendered WAV with warning.')
            warnings_list = list(report.get('warnings') or [])
            msg = '导出期间检测到源音频时间戳或属性变动，已按解码快照完成成品发布。'
            if msg not in warnings_list:
                warnings_list.append(msg)
            report['warnings'] = warnings_list
        if plan.overwrite:
            replace_file(plan.temporary, plan.destination)
        else:
            if os.path.lexists(plan.destination):
                raise FileExistsError('导出目标在渲染期间出现；没有覆盖该文件。')
            publish_without_overwrite(plan.temporary, plan.destination)
        report.update(output_path=str(plan.destination),
                      source_files_unchanged=unchanged)
        return report
    finally:
        try:
            plan.temporary.unlink()
        except OSError:
            pass


__all__ = [
    'ExportPlan',
    'SourceSnapshot',
    'compare_once',
    'execute',
    'plan_export',
    'publish_without_overwrite',
    'render_once',
    'validate_render',
    'validate_render_source_hashes',
]


def _install_new_file(staged: Path, destination: Path) -> None:
    """Atomically publish a completed file without replacing an existing path."""

    if os.path.lexists(destination):
        raise FileExistsError(f"输出文件已经存在，为避免覆盖已拒绝：{destination}")
    try:
        os.link(staged, destination)
    except FileExistsError:
        raise FileExistsError(f"输出文件已经被其他任务创建，已保留原文件：{destination}") from None
    except OSError as error:
        # Windows rename is an atomic MoveFileEx call without
        # MOVEFILE_REPLACE_EXISTING, so it also refuses a destination that
        # appeared after the initial check.  It supports filesystems that do
        # not implement hard links (for example some removable media).
        if os.name == "nt":
            try:
                os.rename(staged, destination)
                return
            except FileExistsError:
                raise FileExistsError(
                    f"输出文件已经被其他任务创建，已保留原文件：{destination}"
                ) from None
            except OSError as rename_error:
                raise MixdownError(
                    f"无法以原子方式发布输出文件：{destination}"
                ) from rename_error
        raise MixdownError(
            f"无法以原子方式发布输出文件，目标所在文件系统不支持安全的新文件提交：{destination}"
        ) from error
    try:
        staged.unlink()
    except OSError:
        # The destination is already a complete hard link; cleanup of the
        # temporary name must not turn a successful render into a failure.
        pass


def _guard_true_peak(path, measured, cancel, *, ceiling_dbtp=None, is_float=False):
    """Measure across block edges and trim the entire stereo master by one gain."""
    import math
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    from vwa.mixdown.mixdown_nodes import PEAK_CEILING

    ceiling = float(10.0 ** (float(ceiling_dbtp) / 20.0)) if ceiling_dbtp is not None else PEAK_CEILING
    peak = 10 ** (measured / 20) if (measured is not None and math.isfinite(measured)) else 0.
    # Overlap exceeds the 10 input frames on either side of SciPy's default FIR.
    with sf.SoundFile(str(path), mode='r+') as stream:
        for start in range(0, len(stream), 65536):
            check_cancel(cancel)
            first = max(0, start-16)
            stream.seek(first)
            block = stream.read(start-first+65536+16, always_2d=True)
            left = (start-first)*4
            oversampled = resample_poly(block, 4, 1, axis=0)[left:left+65536*4]
            block_peak = float(np.max(np.abs(oversampled))) if oversampled.size else 0.0
            if math.isfinite(block_peak):
                peak = max(peak, block_peak)
        if not math.isfinite(peak) or peak <= ceiling:
            return 1.
        # Leave room for integer PCM quantization after the linked gain change.
        margin = 0.0 if is_float else .0002
        gain = max(1e-6, ceiling - margin) / peak
        for start in range(0, len(stream), 65536):
            check_cancel(cancel)
            stream.seek(start)
            block = stream.read(65536, always_2d=True)
            stream.seek(start)
            stream.write(block * gain)
        return gain


def render_wav(request, cancel=None, progress=None, *, ffmpeg=None, overwrite=None):
    """Stream the device graph to a PCM/Float WAV and meter the published samples."""
    import math
    import numpy as np
    import soundfile as sf

    from vwa.app.vwa_io import replace_file, resilient_tempdir
    from vwa.mixdown.graph_engine import MixGraph
    from vwa.mixdown.mixdown_ffmpeg import _ffmpeg_executable
    from vwa.mixdown.mixdown_metering import measure_file
    from vwa.mixdown.mixdown_request import _settings
    from vwa.mixdown.mixdown_runtime import file_sha256
    from vwa.mixdown.mixdown_sources import _source_fingerprint

    check_cancel(cancel)
    allow_overwrite = bool(request.get('overwrite', True)) if overwrite is None else bool(overwrite)
    settings = _settings(request, validate_output=True, overwrite=allow_overwrite)
    destination = settings.output_path
    paths = tuple(dict.fromkeys(path for path in (*(track.path for track in settings.vocals),
                                                  settings.instrumental_path) if path is not None))
    source_stamps = {source: _source_fingerprint(source) for source in paths}
    hashes = {str(path): file_sha256(path, cancel) for path in paths}
    destination.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = Path(ffmpeg) if ffmpeg is not None else _ffmpeg_executable()

    def emit(phase, fraction, message):
        if progress is not None:
            progress({'phase': phase, 'fraction': fraction, 'message': message})

    emit('prepare', 0.0, '正在读取音轨')
    render_warnings: list[str] = []
    with resilient_tempdir(destination.parent, 'mix-') as work:
        staged = work / 'output.wav'
        graph = MixGraph(
            request, work / 'audio', ffmpeg=ffmpeg, cancel=cancel, measure_reverb=False,
            export_limiter_enabled=settings.export_limiter_enabled,
            export_limiter_ceiling_dbtp=settings.export_limiter_ceiling_dbtp,
        )
        try:
            rate, channels = graph.sample_rate, graph.channels
            begin = min(graph.duration_frames, round((settings.preview_start_seconds or 0.) * rate))
            end = graph.duration_frames
            if settings.preview_duration_seconds is not None:
                end = min(end, begin + round(settings.preview_duration_seconds * rate))
            if end <= begin:
                raise ValueError('所选导出范围没有音频。')
            if begin:
                graph.seek(begin)
            peak = 0.
            subtype = 'FLOAT' if settings.bit_depth == 32 else f'PCM_{settings.bit_depth}'
            with sf.SoundFile(str(staged), mode='w', samplerate=rate, channels=channels,
                              subtype=subtype, format='WAV') as stream:
                frames = 0
                while begin + frames < end:
                    check_cancel(cancel)
                    pcm = graph.render_block(min(8192, end - begin - frames), capture_telemetry=False)
                    stream.write(pcm)
                    peak = max(peak, float(np.max(np.abs(pcm), initial=0.)))
                    frames += len(pcm)
                    emit('render', .95 * frames / (end - begin), '正在写入混音 WAV')
            loudness = graph.loudness()
        finally:
            graph.close()
        try:
            peak_time = loudness.get('true_peak_time_ms')
            loudness = measure_file(staged, ffmpeg, work / 'loudness.log', rate, frames, cancel)
            loudness['true_peak_time_ms'] = peak_time
        except (MixdownError, OSError, ValueError) as error:
            _LOG.debug('FFmpeg loudness unavailable, using streaming measurement: %s', error)
        if settings.export_limiter_enabled:
            gain = _guard_true_peak(
                staged, loudness.get('true_peak_dbtp'), cancel,
                ceiling_dbtp=settings.export_limiter_ceiling_dbtp,
                is_float=(settings.bit_depth == 32),
            )
            if gain < 1.:
                peak *= gain
                for key in ('integrated_lufs', 'true_peak_dbtp'):
                    if loudness.get(key) is not None:
                        loudness[key] += 20 * math.log10(gain)
                try:
                    loudness.update(measure_file(staged, ffmpeg, work / 'master.log', rate, frames, cancel))
                except (MixdownError, OSError, ValueError) as error:
                    _LOG.debug('Using gain-adjusted streaming measurement: %s', error)
        check_cancel(cancel)
        if any(_source_fingerprint(source) != stamp for source, stamp in source_stamps.items()):
            _LOG.warning('Source file metadata changed during render_wav; publishing WAV with warning.')
            render_warnings.append('导出期间检测到源音频时间戳变动，已按解码快照发布成品 WAV。')
        output_sha256 = file_sha256(staged, cancel)
        output_bytes = staged.stat().st_size
        if allow_overwrite:
            replace_file(staged, destination)
        else:
            _install_new_file(staged, destination)
    emit('done', 1., '混音 WAV 已保存')
    return {'schema': 'vwa.audio_mixdown.render/v4', 'output_path': str(destination),
            'sample_rate': rate, 'channels': channels, 'frames': frames, 'bit_depth': settings.bit_depth,
            'effects_backend': graph.effects_backend,
            'duration_seconds': frames / rate, 'peak_dbfs': 20. * math.log10(peak) if peak else -144.,
            'quality': loudness, 'integrated_lufs': loudness['integrated_lufs'],
            'true_peak_dbtp': loudness['true_peak_dbtp'], 'output_bytes': output_bytes,
            'timeline': {'schema': 'vwa.mix_timeline/v1', 'sample_rate': rate,
                         'render_start_frame': begin, 'render_end_frame': begin + frames,
                         'rendered_frames': frames, 'source_domain': 'mix_graph'},
            'source_sha256': hashes, 'output_sha256': output_sha256,
            'export_guard_warnings': export_guard_warnings(request), 'warnings': render_warnings}
