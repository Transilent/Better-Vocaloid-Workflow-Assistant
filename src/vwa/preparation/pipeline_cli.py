"""Command-line interface for the preparation pipeline."""
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import json
import os
from pathlib import Path
import re
import sys
import traceback
from typing import Any

from vwa.app.common import PausedError
from vwa.preparation.preparation_languages import DEFAULT_MIDI_BACKEND, LANGUAGES


def build_parser(
    *,
    steps: Sequence[tuple[str, str, Callable[..., Any]]],
    separator_ids: Sequence[str],
) -> argparse.ArgumentParser:
    """Build the preparation CLI ArgumentParser."""
    from vwa.formats.project_io import PROJECT_FORMATS
    from vwa.preparation.workflow import EXPRESSION_TIERS, WAV_BIT_DEPTHS
    from vwa.tuning.style_presets import PRESETS

    parser = argparse.ArgumentParser(description="BV / 本地音乐 → 分离 → Vocal2Midi")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", help="BV 号或 B站链接")
    inputs.add_argument("--audio-file", help="直接导入本地音乐")
    inputs.add_argument("--job", help="继续已有任务")
    parser.add_argument("--language", choices=LANGUAGES, default="zh")
    parser.add_argument("--lyrics-file")
    parser.add_argument("--notes-only", action="store_true")
    parser.add_argument("--output-dir", help="Parent directory for a new task; defaults to the application jobs folder")
    parser.add_argument("--zh-lyric-mode", choices=("hanzi", "pinyin"), default="hanzi")
    parser.add_argument("--yue-lyric-mode", choices=("hanzi", "jyutping"), default="hanzi")
    parser.add_argument("--ja-lyric-mode", choices=("romaji", "kana"), default="romaji")
    voice_mode_choices = tuple(dict.fromkeys((
        "single", "dual", "import", "roformer", "roformer_onnx", "duality", "duality_karaoke",
        *separator_ids,
    )))
    parser.add_argument("--voice-mode", choices=voice_mode_choices, default="dual")
    parser.add_argument("--roformer-device", choices=("auto", "cpu", "cuda", "webgpu"), default="auto")
    parser.add_argument("--separation-flow", choices=("cascade", "independent"), default="cascade")
    parser.add_argument("--calibration-profile", type=Path, help="可选的声库试音校准配置")
    parser.add_argument("--lead-wav")
    parser.add_argument("--backing-wav")
    parser.add_argument("--instrumental-wav")
    parser.add_argument("--midi-steps", type=int, choices=(8, 16, 32), default=16)
    parser.add_argument("--bpm", type=float, help="Constant export tempo, 20–400 BPM; omitted: 120 BPM time reference")
    parser.add_argument("--midi-backend", choices=(DEFAULT_MIDI_BACKEND,), default=DEFAULT_MIDI_BACKEND)
    parser.add_argument("--project-formats", nargs="+", choices=PROJECT_FORMATS, default=[])
    audio_export = parser.add_mutually_exclusive_group()
    audio_export.add_argument("--audio-formats", nargs="+", choices=("wav", "flac", "mp3", "ogg"), default=["wav"])
    audio_export.add_argument("--no-audio-export", action="store_true", help="Keep internal WAV stems without selecting audio exports")
    parser.add_argument("--no-pitch-curve", action="store_true")
    parser.add_argument("--no-stabilize-pitch-intonation", dest="stabilize_pitch_intonation", action="store_false")
    parser.add_argument("--reference-phoneme-timing", action="store_true")
    parser.add_argument("--reference-mouth-opening", action="store_true")
    parser.add_argument("--reference-auto-breath", action="store_true")
    parser.add_argument("--wav-bit-depth", choices=WAV_BIT_DEPTHS, default="float32")
    parser.add_argument("--expression-tier", choices=EXPRESSION_TIERS)
    parser.add_argument("--reference-dynamics", action="store_true", help="Transfer reference dynamics to SVP loudness (experimental)")
    parser.add_argument("--dynamics-strength", type=float, default=0.6, help="Reference dynamics amount, from 0 to 1")
    parser.add_argument(
        "--expression-density",
        choices=("editable", "original", "dense"),
        default="editable",
        help="SVP expression sampling; dense preserves the original linear contour at 5 ms",
    )
    parser.add_argument("--performance-style", choices=tuple(PRESETS), default="none", help="Independent experimental SVP style candidate")
    parser.add_argument("--style-strength", type=float, default=0.6)
    parser.add_argument("--style-scope", choices=("lead", "all_vocals"), default="lead")
    parser.add_argument("--style-pitch", action="store_true", help="Optional structural pitch style gestures")
    parser.add_argument("--style-detail", type=json.loads, help="JSON phase multipliers for a style candidate")
    parser.add_argument("--prepare-only", action="store_true", help="Prepare score/projects; tune in the independent tuning workflow")
    parser.add_argument("--reference-tension", action="store_true", help="Add relative SVP tension (experimental; WORLD component required)")
    parser.add_argument("--reference-breathiness", action="store_true", help="Add relative SVP breathiness (experimental)")
    parser.add_argument("--reference-voicing", action="store_true", help="Add relative SVP voicing (experimental)")
    parser.add_argument("--netease-song", help="NetEase song ID or URL for reference lyrics")
    parser.add_argument("--until", choices=[item[0] for item in steps])
    parser.add_argument("--cancel-token", help=argparse.SUPPRESS)
    parser.add_argument("--retry-cpu", action="store_true", help=argparse.SUPPRESS)
    return parser


def run_cli(
    *,
    create_job_fn: Callable[..., Path],
    run_fn: Callable[..., Any],
    steps: Sequence[tuple[str, str, Callable[..., Any]]],
    separator_ids: Sequence[str],
    argv: Sequence[str] | None = None,
) -> int:
    """Parse CLI arguments and run a preparation job."""
    parser = build_parser(steps=steps, separator_ids=separator_ids)
    args = parser.parse_args(argv)
    if args.cancel_token:
        if not args.job or not re.fullmatch(r"[a-f0-9]{32}", args.cancel_token):
            parser.error("invalid preparation cancellation token")
        os.environ["VWA_RUN_CANCEL_TOKEN"] = args.cancel_token
    if args.retry_cpu and not args.job:
        parser.error("--retry-cpu requires --job")
    try:
        if args.job:
            job = Path(args.job)
        else:
            reference = None
            if args.netease_song:
                from vwa.preparation.lyrics_sources import fetch

                reference = fetch(args.netease_song)
            elif args.lyrics_file:
                from vwa.preparation.lyrics_sources import from_file

                reference = from_file(args.lyrics_file)
            lyrics = reference.display_text if reference else ""
            job = create_job_fn(
                args.source or "",
                lyrics,
                args.language,
                not args.notes_only,
                voice_mode=args.voice_mode,
                midi_steps=args.midi_steps,
                bpm=args.bpm,
                roformer_device=args.roformer_device,
                separation_flow=args.separation_flow,
                reference_calibration=args.calibration_profile,
                zh_lyric_mode=args.zh_lyric_mode,
                yue_lyric_mode=args.yue_lyric_mode,
                ja_lyric_mode=args.ja_lyric_mode,
                parent=args.output_dir,
                local_music=args.audio_file,
                midi_backend=args.midi_backend,
                project_formats=args.project_formats,
                wav_bit_depth=args.wav_bit_depth,
                audio_formats=[] if args.no_audio_export else args.audio_formats,
                export_pitch=not args.no_pitch_curve,
                expression_tier=args.expression_tier,
                stabilize_pitch_intonation=args.stabilize_pitch_intonation,
                reference_phoneme_timing=args.reference_phoneme_timing,
                reference_mouth_opening=args.reference_mouth_opening,
                reference_auto_breath=args.reference_auto_breath,
                reference_dynamics=args.reference_dynamics,
                dynamics_strength=args.dynamics_strength,
                expression_density=args.expression_density,
                performance_style=args.performance_style,
                style_strength=args.style_strength,
                style_scope=args.style_scope,
                style_pitch=args.style_pitch,
                style_detail=args.style_detail,
                prepare_only=args.prepare_only,
                reference_tension=args.reference_tension,
                reference_breathiness=args.reference_breathiness,
                reference_voicing=args.reference_voicing,
                lyric_reference=reference,
                reference_mode="netease" if args.netease_song else "local",
                imported_stems={
                    "lead": args.lead_wav,
                    "backing": args.backing_wav,
                    "instrumental": args.instrumental_wav,
                },
            )
        print(f"任务目录：{job}", flush=True)
        if args.retry_cpu:
            run_fn(job, args.until, retry_cpu=True)
        else:
            run_fn(job, args.until)
    except PausedError as exc:
        print(f"\n{exc}", flush=True)
        return 2
    except (ValueError, FileNotFoundError) as exc:
        print(f"处理失败：{exc}", file=sys.stderr, flush=True)
        return 1
    except Exception:
        traceback.print_exc()
        return 1
    return 0
