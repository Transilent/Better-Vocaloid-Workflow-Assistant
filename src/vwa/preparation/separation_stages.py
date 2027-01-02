"""Modular separation stage helpers extracted from preparation.pipeline.

Keeps pass-1/pass-2 execution, imported-stem alignment, partition
post-processing, and final atomic stem publication cleanly separated from the
top-level pipeline orchestration and separator registry.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
import copy
from dataclasses import dataclass
import json
from math import gcd
from pathlib import Path
import shutil
from typing import Any

from vwa.app.common import (
    PausedError,
    app_path,
    atomic_json,
    file_hash,
    resolve_component_path,
)
from vwa.app.vwa_io import resilient_tempdir


@dataclass
class SeparationContext:
    """Shared execution context passed to declarative separator executors."""

    job: Path
    request: dict[str, Any]
    config: dict[str, Any]
    mode: str
    source_sha: str
    original_frames: int
    stage_root: Path
    stage_signatures: dict[str, str]
    run_stage: Callable[..., Any]
    record_checkpoint: Callable[[str, str, Path, tuple[str, ...], dict[str, Any]], None]
    cancel: Callable[[Path], Any]
    plan: Any = None


@dataclass
class SeparationPassResult:
    """Raw stem paths and telemetry produced before partition post-processing."""

    raw_vocals_path: Path
    raw_inst_path: Path | None
    raw_lead_path: Path | None
    raw_backing_path: Path | None
    report: dict[str, Any]


def read_sep_checkpoints(job: Path | str) -> dict[str, Any]:
    """Read transient separation checkpoints for resume diagnostics."""
    path = Path(job) / "separation-checkpoints.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def separation_diagnostics(
    job: Path | str,
    request: dict[str, Any],
    report: dict[str, Any],
    *,
    cancel: Callable[[Path], Any],
) -> None:
    """Attach tempo estimation and dry vocal health metrics to separation report."""
    from vwa.analysis.tempo_estimator import estimate_tempo
    from vwa.analysis.vocal_analyzer import analyze_dry_vocal_health
    from vwa.formats.music_timing import resolve_tempo

    audio = Path(job) / "audio"
    source = next(
        (audio / name for name in ("instrumental.wav", "source.wav", "vocals.wav") if (audio / name).is_file()),
        None,
    )
    if source is not None:
        estimate = estimate_tempo(source, cancel=lambda: cancel(Path(job)))
        report["tempo_analysis"] = {**estimate, **resolve_tempo(request, estimated=estimate)}
    vocal_name = "vocals.wav" if request.get("voice_mode", "single") == "single" else "lead.wav"
    vocal = audio / vocal_name
    if vocal.is_file():
        report["dry_vocal_health"] = analyze_dry_vocal_health(vocal, cancel=lambda: cancel(Path(job)))


def run_imported_stems_separation(
    job: Path,
    request: dict[str, Any],
    mode: str,
    *,
    check_audio_fn: Callable[..., Any],
    resolve_tools_fn: Callable[[dict[str, Any]], dict[str, Any]],
    run_process_fn: Callable[..., Any],
    cancel: Callable[[Path], Any],
) -> None:
    """Decode, clean, length-align, and mix user-imported vocal/instrumental stems."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    from vwa.analysis.voice_roles import imported_vocal_keys

    original = check_audio_fn(job / "audio/source.wav")
    stem_warnings: list[str] = []
    ffmpeg = None
    try:
        ffmpeg = resolve_tools_fn(request.get("tools", {})).get("ffmpeg")
    except (OSError, ValueError, KeyError, TypeError):
        ffmpeg = None

    for name, source in request["imported_stems"].items():
        path = app_path(source)
        decoded_tmp = None
        target = job / "audio" / (name + ".wav")
        pending = target.with_name(name + ".pending.wav")
        try:
            sf_info = None
            try:
                sf_info = sf.info(str(path))
            except (sf.LibsndfileError, RuntimeError):
                sf_info = None
            needs_ffmpeg = sf_info is None or sf_info.channels > 2
            read_path = path
            if needs_ffmpeg and ffmpeg and Path(ffmpeg).is_file():
                decoded_tmp = target.with_name(name + ".decoded.wav")
                run_process_fn(
                    [
                        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
                        "-map", "0:a:0", "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_f32le", str(decoded_tmp),
                    ],
                    job,
                    f"decode_stem_{name}",
                )
                read_path = decoded_tmp
                sf_info = sf.info(str(read_path))
            if sf_info is None or sf_info.frames <= 0 or sf_info.channels < 1 or sf_info.samplerate <= 0:
                raise ValueError(f"导入音频格式无效：{path.name}")
            frames = round(sf_info.frames * 44100 / sf_info.samplerate)
            delta_sec = abs(frames - original.frames) / 44100.0
            if delta_sec > 2.0:
                msg = f"{name}（{path.name}）与原曲时长相差 {delta_sec:.2f} 秒，已自动裁剪/补零对齐到原曲长度。"
                stem_warnings.append(msg)
                print("提示：" + msg, flush=True)
            bad_samples = 0
            total_samples = 0
            if sf_info.samplerate == 44100 and sf_info.channels in (1, 2):
                blocks = sf.blocks(str(read_path), blocksize=65536, dtype="float32", always_2d=True)
            else:
                audio, sr = sf.read(str(read_path), dtype="float32", always_2d=True)
                total_samples += audio.size
                bad = int(np.count_nonzero(~np.isfinite(audio)))
                if bad:
                    if bad / max(1, audio.size) >= 0.01:
                        raise ValueError("导入音频含有大量无效采样：" + path.name)
                    bad_samples += bad
                    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
                if audio.shape[1] > 2:
                    left = audio[:, 0::2].mean(axis=1)
                    right = audio[:, 1::2].mean(axis=1)
                    audio = np.stack([left, right], axis=1).astype("float32", copy=False)
                if sr != 44100:
                    divisor = gcd(sr, 44100)
                    audio = resample_poly(audio, 44100 // divisor, sr // divisor, axis=0).astype(
                        "float32", copy=False,
                    )
                blocks = iter((audio,))
            with sf.SoundFile(str(pending), "w", samplerate=44100, channels=2, subtype="FLOAT") as output:
                written = 0
                for block in blocks:
                    cancel(job)
                    if sf_info.samplerate == 44100 and sf_info.channels in (1, 2):
                        total_samples += block.size
                        bad = int(np.count_nonzero(~np.isfinite(block)))
                        if bad:
                            bad_samples += bad
                            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
                    if block.shape[1] == 1:
                        block = np.repeat(block, 2, axis=1)
                    usable = max(0, min(len(block), original.frames - written))
                    if usable > 0:
                        output.write(block[:usable])
                        written += usable
                if written < original.frames:
                    output.write(np.zeros((original.frames - written, 2), dtype="float32"))
            if bad_samples:
                if bad_samples / max(1, total_samples) >= 0.01:
                    raise ValueError("导入音频含有大量无效采样：" + path.name)
                msg = f"{name}（{path.name}）含 {bad_samples} 个稀疏非有限采样，已自动清洗为 0。"
                stem_warnings.append(msg)
                print("提示：" + msg, flush=True)
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
            if decoded_tmp is not None:
                decoded_tmp.unlink(missing_ok=True)

    vocal_keys = imported_vocal_keys(request.get("imported_stems")) or (
        ("lead",) if mode == "single" else ("lead", "backing")
    )
    pending = job / "audio/vocals.pending.wav"
    try:
        with ExitStack() as stack:
            output = stack.enter_context(
                sf.SoundFile(str(pending), "w", samplerate=44100, channels=2, subtype="FLOAT")
            )
            handles = [
                stack.enter_context(sf.SoundFile(str(job / "audio" / f"{key}.wav")))
                for key in vocal_keys
                if (job / "audio" / f"{key}.wav").is_file()
            ]
            if handles:
                primary, others = handles[0], handles[1:]
                for block in primary.blocks(blocksize=65536, dtype="float32", always_2d=True):
                    cancel(job)
                    for extra_handle in others:
                        block += extra_handle.read(len(block), dtype="float32", always_2d=True)
                    output.write(block)
        pending.replace(job / "audio/vocals.wav")
    finally:
        pending.unlink(missing_ok=True)

    report: dict[str, Any] = {
        "method": "imported_stems",
        "sources": request["imported_stems"],
        "samples": original.frames,
        "sample_rate": 44100,
        "timeline_offset_seconds": 0,
        **({"warnings": stem_warnings} if stem_warnings else {}),
    }
    separation_diagnostics(job, request, report, cancel=cancel)
    atomic_json(job / "separation-report.json", report)
    print("已导入分轨，已完成长度对齐。", flush=True)


def run_candidate_plan_separation(ctx: SeparationContext) -> SeparationPassResult:
    """Execute a multi-step local ablation candidate plan (audition mode only)."""
    from vwa.preparation import roformer_onnx, separation_onnx
    from vwa.preparation.separation_artifacts import (
        commit_stage_cache,
        load_stage_cache,
        pass1_signature,
        pass2_signature,
        spec_stage_signature,
    )

    source = ctx.job / "audio/source.wav"
    device = ctx.request.get("roformer_device", "auto")
    report: dict[str, Any] = {}
    raw_vocals_path = source
    raw_inst_path: Path | None = None
    raw_lead_path: Path | None = None
    raw_backing_path: Path | None = None

    for step in ctx.plan.steps:
        ctx.cancel(ctx.job)
        spec = step.spec
        files = tuple(name + ".wav" for name in step.output_stems)
        args: tuple[Any, ...] = (spec, device)
        options: dict[str, Any] = dict(input_kind=step.input_stem)
        function: Callable[..., Any] = separation_onnx.run_isolated_onnx_step
        if spec.model_id == "duality_kara2":
            function, args = roformer_onnx.separate_duality_3stem, (device,)
            options = {}
            signature = pass1_signature(ctx.source_sha, "duality", ctx.request, ctx.config)
        elif spec.model_id == "bs_roformer_karaoke_onnx":
            function, args = roformer_onnx.separate_vocals, (device,)
            signature = pass2_signature(file_hash(source), "roformer_onnx", ctx.request, ctx.config)
        else:
            if not spec.model_path:
                raise ValueError(f"Missing local model for {spec.model_id}")
            signature = spec_stage_signature(file_hash(source), spec, stage=step.stage)
        ctx.stage_signatures[step.stage] = signature
        cached = load_stage_cache(ctx.job, step.stage, signature, files, ctx.original_frames)
        if cached:
            directory, payload = cached
        else:
            with resilient_tempdir(ctx.stage_root, prefix=f".work-{step.stage}-") as scratch:
                payload = ctx.run_stage(ctx.job, function, source, Path(scratch), ctx.job, *args, **options)
                directory, _ = commit_stage_cache(
                    ctx.job, step.stage, signature, scratch, files, payload,
                    ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
                )
            ctx.record_checkpoint(step.stage, signature, directory, files, payload)
        if step.stage == "pass1":
            raw_vocals_path = source = directory / "vocals.wav"
            inst_candidate = directory / "instrumental.wav"
            if inst_candidate.is_file():
                raw_inst_path = inst_candidate
            report.update(payload)
        else:
            raw_lead_path = directory / "lead.wav"
            raw_backing_path = directory / "backing.wav"
            report["chorus"] = payload
    report.update(
        method=ctx.mode,
        maximum_model_depth=ctx.plan.maximum_model_depth,
        model_invocations=ctx.plan.model_invocations,
    )
    return SeparationPassResult(
        raw_vocals_path=raw_vocals_path,
        raw_inst_path=raw_inst_path,
        raw_lead_path=raw_lead_path,
        raw_backing_path=raw_backing_path,
        report=report,
    )


def run_duality_pass(ctx: SeparationContext) -> SeparationPassResult:
    """Execute Duality+KARA2 3-stem pass1 and optional BS-RoFormer ONNX pass2."""
    from vwa.preparation import roformer_onnx
    from vwa.preparation.separation_artifacts import (
        commit_stage_cache,
        load_stage_cache,
        pass1_signature,
        pass2_signature,
    )

    merge_single = ctx.mode == "single"
    duality_files = (
        ("vocals.wav", "instrumental.wav")
        if merge_single
        else ("vocals.wav", "instrumental.wav", "lead.wav", "backing.wav")
    )
    duality_sig = pass1_signature(ctx.source_sha, ctx.mode, ctx.request, ctx.config)
    ctx.stage_signatures["pass1"] = duality_sig
    ctx.cancel(ctx.job)
    cached_p1 = load_stage_cache(ctx.job, "pass1", duality_sig, duality_files, ctx.original_frames)
    if cached_p1 is not None:
        pass1_dir, report = cached_p1
        print("已保留上一轮 Duality+KARA2 分离结果，跳过重复计算。", flush=True)
    else:
        with resilient_tempdir(ctx.stage_root, prefix=".work-pass1-") as scratch:
            work_dir = Path(scratch)
            report = ctx.run_stage(
                ctx.job,
                roformer_onnx.separate_duality_3stem,
                ctx.job / "audio/source.wav",
                work_dir,
                ctx.job,
                ctx.request.get("roformer_device", "auto"),
                merge=merge_single,
            )
            pass1_dir, _ = commit_stage_cache(
                ctx.job, "pass1", duality_sig, work_dir, duality_files, report,
                ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
            )
        ctx.record_checkpoint("pass1", duality_sig, pass1_dir, duality_files, report)

    raw_vocals_path = pass1_dir / "vocals.wav"
    raw_inst_path = pass1_dir / "instrumental.wav"
    raw_lead_path: Path | None = None if merge_single else pass1_dir / "lead.wav"
    raw_backing_path: Path | None = None if merge_single else pass1_dir / "backing.wav"
    ctx.cancel(ctx.job)

    if ctx.mode == "duality_karaoke":
        vocals_sha = file_hash(raw_vocals_path)
        p2_sig = pass2_signature(vocals_sha, "roformer_onnx", ctx.request, ctx.config)
        ctx.stage_signatures["pass2"] = p2_sig
        pass2_files = ("lead.wav", "backing.wav")
        cached_p2 = load_stage_cache(ctx.job, "pass2", p2_sig, pass2_files, ctx.original_frames)
        if cached_p2 is not None:
            pass2_dir, saved_report = cached_p2
            report = saved_report or report
            print("已保留上一轮 BS-RoFormer 和声精修结果，跳过重复计算。", flush=True)
        else:
            with resilient_tempdir(ctx.stage_root, prefix=".work-pass2-") as scratch:
                work_dir = Path(scratch)
                ctx.run_stage(
                    ctx.job,
                    roformer_onnx.run_pipeline_separation,
                    "roformer_onnx",
                    ctx.job,
                    ctx.request,
                    report,
                    source_wav=raw_vocals_path,
                    output_dir=work_dir,
                    vocals_wav=raw_vocals_path,
                )
                report.update(
                    method="duality_plus_bs_roformer_karaoke",
                    maximum_model_depth=2,
                    model_invocations=2,
                )
                pass2_dir, _ = commit_stage_cache(
                    ctx.job, "pass2", p2_sig, work_dir, pass2_files, report,
                    ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
                )
            ctx.record_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, report)
        raw_lead_path = pass2_dir / "lead.wav"
        raw_backing_path = pass2_dir / "backing.wav"

    return SeparationPassResult(
        raw_vocals_path=raw_vocals_path,
        raw_inst_path=raw_inst_path,
        raw_lead_path=raw_lead_path,
        raw_backing_path=raw_backing_path,
        report=report,
    )


def run_mdx_pass(ctx: SeparationContext) -> SeparationPassResult:
    """Execute MDX pass1 (vocals/instrumental) and pass2 dispatch (single/dual/roformer)."""
    from vwa.preparation import mdx, roformer_onnx
    from vwa.preparation.separation_artifacts import (
        commit_stage_cache,
        load_stage_cache,
        pass1_signature,
        pass2_signature,
    )

    pass1_files = ("vocals.wav", "instrumental.wav")
    p1_sig = pass1_signature(ctx.source_sha, ctx.mode, ctx.request, ctx.config)
    ctx.stage_signatures["pass1"] = p1_sig
    ctx.cancel(ctx.job)
    cached_p1 = load_stage_cache(ctx.job, "pass1", p1_sig, pass1_files, ctx.original_frames)
    if cached_p1 is not None:
        pass1_dir, report = cached_p1
        print("已保留上一轮人声 / 伴奏分离结果，跳过重复计算。", flush=True)
    else:
        with resilient_tempdir(ctx.stage_root, prefix=".work-pass1-") as scratch:
            work_dir = Path(scratch)
            report = ctx.run_stage(
                ctx.job, mdx.separate, ctx.job / "audio/source.wav", work_dir, ctx.config, ctx.job
            )
            pass1_dir, _ = commit_stage_cache(
                ctx.job, "pass1", p1_sig, work_dir, pass1_files, report,
                ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
            )
        ctx.record_checkpoint("pass1", p1_sig, pass1_dir, pass1_files, report)

    raw_vocals_path = pass1_dir / "vocals.wav"
    raw_inst_path = pass1_dir / "instrumental.wav"
    raw_lead_path: Path | None = None
    raw_backing_path: Path | None = None
    ctx.cancel(ctx.job)

    vocals_sha = file_hash(raw_vocals_path)
    independent = (
        ctx.mode in ("roformer", "roformer_onnx")
        and ctx.request.get("separation_flow", "cascade") == "independent"
    )
    p2_input_sha = ctx.source_sha if independent else vocals_sha
    p2_sig = pass2_signature(p2_input_sha, ctx.mode, ctx.request, ctx.config)

    if ctx.mode == "single" and ctx.request.get("single_separator"):
        ctx.stage_signatures["pass2"] = p2_sig
        pass2_files = ("vocals.wav",)
        cached_p2 = load_stage_cache(ctx.job, "pass2", p2_sig, pass2_files, ctx.original_frames)
        if cached_p2 is not None:
            pass2_dir, report = cached_p2
            print("已保留上一轮人声精修结果，跳过重复计算。", flush=True)
        else:
            with resilient_tempdir(ctx.stage_root, prefix=".work-pass2-") as scratch:
                work_dir = Path(scratch)
                ctx.run_stage(
                    ctx.job,
                    roformer_onnx.run_pipeline_separation,
                    ctx.request["single_separator"],
                    ctx.job,
                    ctx.request,
                    report,
                    merge=True,
                    source_wav=raw_vocals_path,
                    output_dir=work_dir,
                    vocals_wav=raw_vocals_path,
                )
                pass2_dir, _ = commit_stage_cache(
                    ctx.job, "pass2", p2_sig, work_dir, pass2_files, report,
                    ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
                )
            ctx.record_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, report)
        raw_vocals_path = pass2_dir / "vocals.wav"
    elif ctx.mode == "dual":
        ctx.stage_signatures["pass2"] = p2_sig
        pass2_files = ("lead.wav", "backing.wav")
        cached_p2 = load_stage_cache(ctx.job, "pass2", p2_sig, pass2_files, ctx.original_frames)
        if cached_p2 is not None:
            pass2_dir, saved_p2 = cached_p2
            if "chorus" in saved_p2:
                report["chorus"] = copy.deepcopy(saved_p2["chorus"])
            print("已保留上一轮主唱 / 和声分离结果，跳过重复计算。", flush=True)
        else:
            mdx_pass2_cfg = dict(ctx.config)
            mdx_pass2_cfg["mdx_model"] = str(resolve_component_path(ctx.config["chorus_model"]))
            mdx_pass2_cfg["mdx_metadata"] = str(resolve_component_path(ctx.config["chorus_metadata"]))
            print("进一步拆分主唱与和声（Karaoke 2）……", flush=True)
            with resilient_tempdir(ctx.stage_root, prefix=".work-pass2-") as scratch:
                work_dir = Path(scratch)
                report["chorus"] = ctx.run_stage(
                    ctx.job,
                    mdx.separate,
                    raw_vocals_path,
                    work_dir,
                    mdx_pass2_cfg,
                    ctx.job,
                    output_names=("lead.wav", "backing.wav"),
                )
                pass2_dir, _ = commit_stage_cache(
                    ctx.job, "pass2", p2_sig, work_dir, pass2_files, {"chorus": report["chorus"]},
                    ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
                )
            ctx.record_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, {"chorus": report["chorus"]})
        raw_lead_path = pass2_dir / "lead.wav"
        raw_backing_path = pass2_dir / "backing.wav"
    elif ctx.mode in ("roformer", "roformer_onnx"):
        ctx.stage_signatures["pass2"] = p2_sig
        pass2_files = ("lead.wav", "backing.wav")
        cached_p2 = load_stage_cache(ctx.job, "pass2", p2_sig, pass2_files, ctx.original_frames)
        if cached_p2 is not None:
            pass2_dir, report = cached_p2
            print("已保留上一轮主唱 / 和声分离结果，跳过重复计算。", flush=True)
        else:
            with resilient_tempdir(ctx.stage_root, prefix=".work-pass2-") as scratch:
                work_dir = Path(scratch)
                p2_src = (ctx.job / "audio/source.wav") if independent else raw_vocals_path
                ctx.run_stage(
                    ctx.job,
                    roformer_onnx.run_pipeline_separation,
                    ctx.mode,
                    ctx.job,
                    ctx.request,
                    report,
                    source_wav=p2_src,
                    output_dir=work_dir,
                    vocals_wav=raw_vocals_path,
                )
                pass2_dir, _ = commit_stage_cache(
                    ctx.job, "pass2", p2_sig, work_dir, pass2_files, report,
                    ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
                )
            ctx.record_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, report)
        raw_lead_path = pass2_dir / "lead.wav"
        raw_backing_path = pass2_dir / "backing.wav"

    return SeparationPassResult(
        raw_vocals_path=raw_vocals_path,
        raw_inst_path=raw_inst_path,
        raw_lead_path=raw_lead_path,
        raw_backing_path=raw_backing_path,
        report=report,
    )


def run_partition_stage(
    ctx: SeparationContext,
    raw_vocals_path: Path,
    raw_lead_path: Path,
    raw_backing_path: Path,
    report: dict[str, Any],
) -> tuple[Path, Path]:
    """Run or reuse the immutable vocal partition post-processing stage."""
    from vwa.preparation.separation_artifacts import (
        commit_stage_cache,
        load_stage_cache,
        normalize_partition_policy,
        partition_signature,
        resolve_suppress_shared_notes,
    )
    from vwa.state.progress_state import publish
    from vwa.tuning.vocal_partition import repair, validate_raw_partition

    policy = normalize_partition_policy(ctx.request.get("partition_policy"))
    suppress_midi = resolve_suppress_shared_notes(ctx.request)
    voc_sha = file_hash(raw_vocals_path)
    lead_sha = file_hash(raw_lead_path)
    back_sha = file_hash(raw_backing_path)
    collect_intervals = policy == "raw" and suppress_midi
    part_sig = partition_signature(voc_sha, lead_sha, back_sha, policy, collect_intervals=collect_intervals)
    ctx.stage_signatures["partition"] = part_sig
    part_files = ("lead.wav", "backing.wav")
    cached_part = load_stage_cache(ctx.job, "partition", part_sig, part_files, ctx.original_frames)
    if cached_part is not None:
        part_dir, part_report = cached_part
        report["partition"] = part_report
        print("已保留上一轮声部后处理结果，跳过重复计算。", flush=True)
    else:
        with resilient_tempdir(ctx.stage_root, prefix=".work-partition-") as scratch:
            scratch_path = Path(scratch)
            in_dir = scratch_path / "in"
            out_dir = scratch_path / "out"
            in_dir.mkdir()
            out_dir.mkdir()
            shutil.copy2(raw_vocals_path, in_dir / "vocals.wav")
            shutil.copy2(raw_lead_path, in_dir / "lead.wav")
            shutil.copy2(raw_backing_path, in_dir / "backing.wav")
            if policy in ("repair", "limited"):
                scale = 0.5 if policy == "limited" else 1.0
                print("检查主唱与和声中的重复成分……", flush=True)
                part_report = repair(
                    in_dir,
                    ctx.job,
                    output_directory=out_dir,
                    transfer_scale=scale,
                    policy=policy,
                    progress=lambda done, total: publish(ctx.job, "separation", "检查声部串音", done, total),
                )
                # Support unit tests that mock vocal_partition.repair without writing WAV files.
                for stem_name in part_files:
                    if not (out_dir / stem_name).is_file():
                        shutil.copy2(in_dir / stem_name, out_dir / stem_name)
                print("声部检查完成：已保留时间轴和总人声。", flush=True)
            else:
                print("校验原始分离声部完整性（保持模型原始输出）……", flush=True)
                part_report = validate_raw_partition(
                    in_dir,
                    ctx.job,
                    policy=policy,
                    detect_intervals=collect_intervals,
                    progress=lambda done, total: publish(ctx.job, "separation", "校验分离声部", done, total),
                )
                shutil.copy2(in_dir / "lead.wav", out_dir / "lead.wav")
                shutil.copy2(in_dir / "backing.wav", out_dir / "backing.wav")
            part_dir, _ = commit_stage_cache(
                ctx.job, "partition", part_sig, out_dir, part_files, part_report,
                ctx.original_frames, check=lambda: ctx.cancel(ctx.job),
            )
        report["partition"] = part_report
    report["partition_policy"] = policy
    report["suppress_shared_notes"] = suppress_midi
    return part_dir / "lead.wav", part_dir / "backing.wav"


def finalize_separation_outputs(
    job: Path,
    request: dict[str, Any],
    report: dict[str, Any],
    raw_vocals_path: Path,
    raw_inst_path: Path | None,
    final_lead_path: Path | None,
    final_backing_path: Path | None,
    *,
    is_dual_output: bool,
    stage_signatures: dict[str, str],
    original_frames: int,
    check_audio_fn: Callable[..., Any],
    run_model_fn: Callable[..., Any],
    cancel: Callable[[Path], Any],
) -> None:
    """Publish verified stems, attach diagnostics, run optional dereverb, and clean checkpoints."""
    from vwa.preparation import dereverb_analysis
    from vwa.preparation.separation_artifacts import publish_audio_files

    if raw_inst_path is None:
        raise RuntimeError("分离输出缺少伴奏轨。")
    final_map: dict[str, Path] = {"vocals.wav": raw_vocals_path, "instrumental.wav": raw_inst_path}
    if is_dual_output and final_lead_path is not None and final_backing_path is not None:
        final_map["lead.wav"] = final_lead_path
        final_map["backing.wav"] = final_backing_path
    publish_audio_files(final_map, job / "audio", check=lambda: cancel(job))
    report["stage_signatures"] = stage_signatures

    for name in final_map:
        if check_audio_fn(job / "audio" / name).frames != original_frames:
            raise RuntimeError("分离输出长度与原音频不一致。")
    separation_diagnostics(job, request, report, cancel=cancel)
    try:
        report["analysis_dereverb"] = run_model_fn(
            job, dereverb_analysis.maybe_prepare_analysis_vocal, job, request, report
        )
    except (InterruptedError, PausedError):
        raise
    except Exception as exc:
        print(f"提示：可选去混响（FoxJoy）失败（{exc}），已降级使用原始交付人声继续后续步骤。", flush=True)
        report["analysis_dereverb"] = {"status": "skipped", "reason": "dereverb_failed", "error": str(exc)[:400]}
    atomic_json(job / "separation-report.json", report)
    (Path(job) / "separation-checkpoints.json").unlink(missing_ok=True)
    print("人声、伴奏验证通过，采样数与原音频一致。", flush=True)
