"""MIDI extraction worker management, silent-backing detection, and multi-voice merge."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
from typing import Any

from vwa.app.common import atomic_json, cancelled, file_hash

_NATIVE_CRASH_EXIT_CODES = frozenset({
    3221225477,   # 0xC0000005 STATUS_ACCESS_VIOLATION (unsigned)
    -1073741819,  # 0xC0000005 STATUS_ACCESS_VIOLATION (signed)
    3221226505,   # 0xC0000409 STATUS_STACK_BUFFER_OVERRUN (unsigned)
    -1073740791,  # 0xC0000409 STATUS_STACK_BUFFER_OVERRUN (signed)
})


def _native_crash_exit_code(error: object) -> int | None:
    match = re.search(r"失败（退出码\s*(-?\d+)）", str(error))
    if not match:
        return None
    code = int(match.group(1))
    return code if code in _NATIVE_CRASH_EXIT_CODES else None


def _worker_gpu_fault_reason(job: Path | str, label: str, error: object) -> str | None:
    code = _native_crash_exit_code(error)
    if code is not None:
        return f"退出码 {code} / 0x{code & 0xFFFFFFFF:08X}"
    log_path = Path(job) / f"{label}.log"
    if not log_path.is_file():
        return None
    try:
        with log_path.open("rb") as stream:
            stream.seek(max(0, log_path.stat().st_size - 16000))
            tail = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    from vwa.app.error_recovery import _log_cause, explain

    cause = _log_cause(tail)
    if not cause:
        return None
    classified = explain(cause, stage="midi")
    if classified.get("action") == "cpu":
        return cause[:200]
    return None


def run_midi_worker(
    argv: list[str],
    job: Path,
    label: str,
    midi_device: str,
    *,
    run_model_fn: Callable[..., Any],
    run_process_fn: Callable[..., Any],
    cancel_requested_fn: Callable[[Path], bool],
) -> None:
    try:
        run_model_fn(job, run_process_fn, argv, job, label, cooperative=True)
    except RuntimeError as error:
        if str(midi_device or "").strip().lower() == "cpu" or cancel_requested_fn(job):
            raise
        reason = _worker_gpu_fault_reason(job, label, error)
        if not reason:
            raise
        print(f"检测到 GPU 推理进程异常退出（{reason}），自动切换 CPU 重试当前声部……", flush=True)
        run_model_fn(job, run_process_fn, [*argv, "--device", "cpu"], job, label + "_cpu", cooperative=True)


def _stem_levels(path: Path, cancel: Callable[[], Any]) -> tuple[float, bool]:
    """Measure active RMS and sustained activity in 20 ms stereo-safe windows."""
    import numpy as np
    import soundfile as sf

    powers = []
    with sf.SoundFile(str(path)) as stream:
        hop = max(1, round(stream.samplerate * 0.02))
        for block in stream.blocks(blocksize=hop * 500, always_2d=True):
            cancel()
            if not np.isfinite(block).all():
                raise ValueError("Non-finite stem samples")
            samples = np.mean(block**2, axis=1)
            powers.extend(np.add.reduceat(samples, np.arange(0, len(samples), hop)) / hop)
    if not powers:
        raise ValueError("Empty stem")
    powers_arr = np.asarray(powers)
    active = powers_arr[powers_arr >= powers_arr.max() * 0.001]
    level = 10 * np.log10(max(1e-12, float(active.mean())))
    edges = np.flatnonzero(np.diff(np.r_[False, powers_arr > 10 ** (-48 / 10), False]))
    sustained = bool(np.any(edges[1::2] - edges[::2] >= 15))
    return level, sustained


def _silent_backing(job: Path, *, cancel: Callable[[Path], Any] = cancelled) -> bool:
    backing = job / "audio/backing.wav"
    lead = job / "audio/lead.wav"
    if not backing.is_file():
        return False
    level, sustained = _stem_levels(backing, lambda: cancel(job))
    if level < -50:
        return True
    if sustained or not lead.is_file():
        return False
    lead_level, _ = _stem_levels(lead, lambda: cancel(job))
    return lead_level - level > 30


def run_midi_stage(
    job: Path,
    request: dict[str, Any],
    *,
    resolve_tools_fn: Callable[[dict[str, Any]], dict[str, Any]],
    completed_voice_fn: Callable[[Path, dict[str, Any], str], bool],
    run_midi_worker_fn: Callable[[list[str], Path, str, str], Any],
    cancel: Callable[[Path], Any],
    root: Path,
) -> None:
    config = resolve_tools_fn(request["tools"])
    midi_device = str(config.get("midi_device", "dml") or "dml").strip().lower()
    if request.get("voice_mode", "single") == "single":
        run_midi_worker_fn(
            [config["python"], "-B", "-u", str(root / "src/vwa/formats/midi_bridge.py"), str(job)],
            job,
            "midi",
            midi_device,
        )
        return

    from vwa.analysis.voice_roles import classify_voice_roles, default_voice_title
    from vwa.formats.project_io import voices_for

    voices = list(voices_for(request))
    pending = []
    skip_backing = False
    for voice in voices:
        cancel(job)
        if completed_voice_fn(job, request, voice):
            from vwa.state.task_contract import index_voice

            index_voice(job, voice, replace=True)
            print(f"已完成，跳过 {voice} 的提取。", flush=True)
            continue
        if voice == "backing" and _silent_backing(job, cancel=cancel):
            skip_backing = True
        else:
            pending.append(voice)

    # Under DirectML/GPU, keeping 10+ ONNX sessions resident across lead and
    # backing in one process can trigger native 0xC0000005 access violations
    # on 8 GiB laptops. Isolate GPU voices into separate workers; reuse only on CPU.
    reuse = midi_device == "cpu"
    if pending and reuse:
        run_midi_worker_fn(
            [config["python"], "-B", "-u", str(root / "src/vwa/formats/midi_bridge.py"), str(job), "--voices", *pending],
            job,
            "midi_voices",
            midi_device,
        )
    for voice in [] if reuse else pending:
        from vwa.state.progress_state import publish

        stage_label = "主唱" if voice == "lead" else ("和声" if voice == "backing" else default_voice_title(voice))
        publish(job, "midi", stage_label + " · 准备模型")
        run_midi_worker_fn(
            [config["python"], "-B", "-u", str(root / "src/vwa/formats/midi_bridge.py"), str(job), voice],
            job,
            "midi_" + voice,
            midi_device,
        )
    if skip_backing:
        # Publish through the normal worker to preserve edited files, native USTX and signatures.
        run_midi_worker_fn(
            [config["python"], "-B", "-u", str(root / "src/vwa/formats/midi_bridge.py"), str(job), "--silent-backing"],
            job,
            "midi_backing",
            midi_device,
        )

    from vwa.formats.midi_io import merge_voice_review_items, merge_voices, review_midi_notes, write_review_csv
    from vwa.formats.music_timing import effective_bpm

    try:
        previous_merge = json.loads((job / "midi/report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous_merge = {}
    try:
        separation = json.loads((job / "separation-report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        separation = {}

    voice_notes = {}
    for voice in voices:
        mid_path = job / "midi" / voice / f"{voice}.mid"
        try:
            voice_notes[voice] = review_midi_notes(mid_path) if mid_path.is_file() else []
        except (OSError, ValueError):
            voice_notes[voice] = []
    voice_roles = classify_voice_roles(voice_notes, lead_hint="lead")
    stem_labels = request.get("imported_stem_labels") if isinstance(request.get("imported_stem_labels"), dict) else {}
    merge_inputs = [
        (
            default_voice_title(voice, labels=stem_labels, roles=voice_roles.get("tracks")),
            job / "midi" / voice / f"{voice}.mid",
        )
        for voice in voices
    ]
    report = merge_voices(
        merge_inputs,
        job / "midi/voices.mid",
        job=job,
        expected_sha256=previous_merge.get("merged_sha256"),
        bpm=effective_bpm({**request, "tempo_analysis": separation.get("tempo_analysis")}),
    )
    ustx_inputs = [
        (title, job / "midi" / voice / f"{voice}.ustx")
        for (title, _), voice in zip(merge_inputs, voices)
        if (job / "midi" / voice / f"{voice}.ustx").is_file()
    ]
    if len(ustx_inputs) == len(voices):
        from vwa.formats.ustx_adapter import merge_voice_ustx

        merged_ustx = merge_voice_ustx(
            ustx_inputs,
            job / "midi/voices.ustx",
            job=job,
            expected_sha256=previous_merge.get("merged_ustx_sha256"),
        )
        if merged_ustx:
            report["merged_ustx_sha256"] = merged_ustx["sha256"]
    report.update({key: separation[key] for key in ("tempo_analysis", "dry_vocal_health") if key in separation})
    report["voices"] = {
        voice: json.loads((job / "midi" / voice / "report.json").read_text(encoding="utf-8"))
        for voice in voices
    }
    if report["voices"].get("backing", {}).get("backing_status") == "silent_skipped":
        report["backing_status"] = "silent_skipped"
    report["voice_roles"] = voice_roles
    report["merged_sha256"] = file_hash(job / "midi/voices.mid")
    items, truncated = merge_voice_review_items(report["voices"], limit=60)
    categories: dict[str, int] = {}
    for item in items:
        category = item.get("category", "legacy")
        categories[category] = categories.get(category, 0) + 1
    high = sum(item.get("tier", "high") == "high" for item in items)
    report["phrases"] = [p for details in report["voices"].values() for p in details.get("phrases", ())]
    report["review_items"] = items
    report["review_summary"] = {
        "total": len(items),
        "high_count": high,
        "secondary_count": len(items) - high,
        "by_category": categories,
        "auto_cleanable_ghost_count": sum(
            item.get("category") == "ghost_note" and item.get("suggested_action", {}).get("high_confidence", False)
            for item in items
        ),
        "truncated": truncated,
    }
    write_review_csv(job / "midi/需要核对的音符.csv", items)
    atomic_json(job / "midi/report.json", report)
    print(f"已合并多轨 MIDI：voices.mid（{' / '.join(title for title, _ in merge_inputs)}）。", flush=True)


def ensure_merged_review_ustx(job: Path | str, *, index: bool = True) -> Path | None:
    """Lazily synthesize midi/voices.ustx for legacy dual-track jobs created before PM-048."""
    from vwa.analysis.voice_roles import default_voice_title, imported_vocal_keys
    from vwa.formats.ustx_adapter import merge_voice_ustx
    from vwa.state import task_contract

    root = Path(job).resolve()
    target = root / "midi/voices.ustx"
    if target.is_file():
        return target
    req_path = root / "request.json"
    if not req_path.is_file():
        return None
    try:
        request = json.loads(req_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(request, dict) or request.get("voice_mode", "single") == "single":
        return None
    stems = request.get("imported_stems")
    voices = (imported_vocal_keys(stems) if stems else None) or ("lead", "backing")
    if len(voices) < 2:
        return None
    ustx_paths = [(voice, root / "midi" / voice / f"{voice}.ustx") for voice in voices]
    if not all(path.is_file() for _, path in ustx_paths):
        return None
    report_path = root / "midi/report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    except (OSError, ValueError):
        report = {}
    roles = (report.get("voice_roles") or {}).get("tracks") if isinstance(report, dict) else None
    stem_labels = request.get("imported_stem_labels") if isinstance(request.get("imported_stem_labels"), dict) else {}
    inputs = [(default_voice_title(voice, labels=stem_labels, roles=roles), path) for voice, path in ustx_paths]
    merged = merge_voice_ustx(inputs, target, job=root, expected_sha256=report.get("merged_ustx_sha256"))
    if not merged:
        return None
    if isinstance(report, dict):
        report["merged_ustx_sha256"] = merged["sha256"]
        atomic_json(report_path, report)
    if index:
        existing_files = [name for name in ("midi/voices.ustx", "midi/report.json") if (root / name).is_file()]
        task_contract.index_stage(root, "midi", existing_files, replace=True)
    return target
