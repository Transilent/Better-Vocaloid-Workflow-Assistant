"""Resumable BV -> video/WAV -> vocals/instrumental -> MIDI workflow."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import copy
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from vwa.app.common import (
    BV_PATTERN as BV_PATTERN,
    PausedError,
    ROOT,
    app_path,
    atomic_json,
    cancellation_requested,
    cancelled,
    clean_lyrics,
    completed_voice,
    direct_urlopen,
    extract_bv,
    file_hash,
    load_config,
    native_path,
    remember_job,
    resolve_component_path,
    resolve_tools,
    saved_path,
    validate_job_root,
)
from vwa.app.process_control import job_lock, run_process
from vwa.preparation.check_dependencies import validate as validate_dependencies
from vwa.preparation.media_acquisition import (
    BilibiliDownloadError as BilibiliDownloadError,
    HEADERS as HEADERS,
    _SECRET_URL_FIELD as _SECRET_URL_FIELD,
    _URL_IN_ERROR as _URL_IN_ERROR,
    _bilibili_cid as _bilibili_cid,
    _bilibili_mirror_variants as _bilibili_mirror_variants,
    _bilibili_route_info as _bilibili_route_info,
    _download_attempt as _download_attempt,
    _download_error_is_retryable as _download_error_is_retryable,
    _download_error_summary as _download_error_summary,
    _download_urls as _download_urls,
    bilibili_download_with_fallback as _run_bilibili_fallback,
    download_media as _download_media,
    extract_audio_and_cover as _extract_audio_and_cover,
    prepare_metadata as _prepare_metadata_stage,
    singer_candidate as singer_candidate,
)
from vwa.preparation.midi_stage import (
    _NATIVE_CRASH_EXIT_CODES as _NATIVE_CRASH_EXIT_CODES,
    _native_crash_exit_code as _native_crash_exit_code,
    _silent_backing as _silent_backing,
    _stem_levels as _stem_levels,
    _worker_gpu_fault_reason as _worker_gpu_fault_reason,
    ensure_merged_review_ustx as ensure_merged_review_ustx,
    run_midi_stage as _run_midi_stage,
    run_midi_worker as _run_midi_worker_stage,
)
from vwa.preparation.preparation_languages import (
    DEFAULT_ALIGNMENT_ENGINE,
    DEFAULT_MIDI_BACKEND,
    LANGUAGES,
    load_preparation_request,
)
from vwa.preparation.separation_stages import (
    SeparationContext,
    finalize_separation_outputs,
    read_sep_checkpoints as _read_sep_checkpoints,
    run_candidate_plan_separation,
    run_imported_stems_separation,
    run_partition_stage,
    separation_diagnostics as _run_separation_diagnostics,
)
from vwa.preparation.separator_registry import (
    DEFAULT_SEPARATOR_REGISTRY,
    SeparatorEngine as SeparatorEngine,
    SeparatorSpec as SeparatorSpec,
    list_separators as list_separators,
    register_separator as register_separator,
    require_separator_ready,
    resolve_separator as resolve_separator,
)
from vwa.preparation.source_contract import extract_bilibili_page, reject_unsupported_bilibili_subpage
from vwa.state.project_state import read_preparation_status, save_preparation_status, update_project
from vwa.state.task_contract import requirements

sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "vendor"))
_URLLIB_MODULES = (urllib.error, urllib.parse, urllib.request)


def create_job_from_spec(spec):
    """Create a preparation job from a validated Pydantic v2 ``CreateJobSpec`` (or mapping)."""
    if hasattr(spec, 'model_dump'):
        params = spec.model_dump()
    else:
        from vwa.app.vwa_schemas import build_create_job_spec
        params = build_create_job_spec(**dict(spec)).model_dump()
    return create_job(**params)


def create_job(source="", lyrics="", language="zh", recognize_lyrics=True, parent=None,
               voice_mode="dual", imported_stems=None, midi_steps=8, backing_lyrics="", remember=True,
               local_music=None, roformer_device='auto', zh_lyric_mode='hanzi', yue_lyric_mode='hanzi',
               ja_lyric_mode='romaji',
               workflow_graph=None, separation_device=None, midi_device=None,
               midi_backend=None, alignment_engine=None, project_formats=None,
               audio_formats=None, export_pitch=None, include_instrumental=True, lyric_reference=None,
               reference_mode='local', subtitles_mode='midi', dml_adapter=None, cpu_threads=None,
               reference_dynamics=False, dynamics_strength=.6,
               reference_tension=False, reference_breathiness=False, reference_voicing=False,
               reference_falsetto=False,
               separation_flow='cascade', reference_calibration=None, bpm=None, expression_density='editable',
               project_export_enabled=None, audio_export_enabled=None, export_preferences=None,
               performance_style='none', style_strength=.6, style_scope='lead', style_pitch=False, prepare_only=False, style_detail=None,
               source_provenance=None, local_audio_sha256=None, single_separator=None, expression_tier=None,
               stabilize_pitch_intonation=True, reference_phoneme_timing=False, reference_mouth_opening=False,
               reference_auto_breath=False, svp_version='sv1_compat', analysis_dereverb=True,
               partition_policy=None, suppress_shared_notes=None, backing_reference=None, injection=None,
               auto_harmony_mode='none', wav_bit_depth='float32', backing_fill_from_lead=False,
               midi_quantize_grid='off', midi_quantize_mode='smart', midi_quantize_simplicity=2.5):
    if single_separator is not None:
        single_spec = DEFAULT_SEPARATOR_REGISTRY.get(single_separator)
        if (
            voice_mode != "single"
            or single_spec is None
            or single_separator == "single"
            or not single_spec.supports_single_mode
        ):
            raise ValueError("所选分离引擎无法用于当前人声输出。")
    if type(analysis_dereverb) is not bool:
        raise ValueError("分析去混响开关必须为布尔值。")
    if type(backing_fill_from_lead) is not bool:
        raise ValueError("和声主唱歌词填充开关必须为布尔值。")
    if partition_policy is not None:
        from vwa.preparation.separation_artifacts import normalize_partition_policy
        partition_policy = normalize_partition_policy(partition_policy)
    if suppress_shared_notes is not None and type(suppress_shared_notes) is not bool:
        raise ValueError("和声共享音符抑制开关必须为布尔值。")
    separator = single_separator or voice_mode
    if type(prepare_only) is not bool:
        raise ValueError('准备工作流开关必须为布尔值。')
    if prepare_only:
        if expression_tier is None:
            reference_dynamics = reference_tension = reference_breathiness = reference_voicing = reference_falsetto = False
        performance_style = 'none'
        style_pitch = False
        style_detail = None
        expression_density = 'original'
    from vwa.formats.music_timing import validate_bpm
    bpm = validate_bpm(bpm)
    from vwa.tuning.tuning_expression_helpers import density_settings
    density_settings({'expression_density': expression_density})
    from vwa.tuning.style_presets import detail_settings, settings as style_settings
    style_detail = detail_settings(style_detail)
    performance_style, style_strength, style_scope = style_settings({
        'performance_style': performance_style, 'style_strength': style_strength,
        'style_scope': style_scope, 'style_pitch': style_pitch,
    })
    from vwa.formats.project_exports import validate_options
    projects = list(project_formats or [])
    audios = list(['wav'] if audio_formats is None else audio_formats)
    validate_options(projects, audios)
    from vwa.preparation.workflow import (
        AUTO_HARMONY_MODES, MIDI_QUANTIZE_GRIDS, MIDI_QUANTIZE_MODES, WAV_BIT_DEPTHS,
        normalize_midi_quantize_mode, validate_midi_quantize_simplicity,
    )
    if wav_bit_depth not in WAV_BIT_DEPTHS:
        raise ValueError('Invalid WAV bit depth')
    if auto_harmony_mode not in AUTO_HARMONY_MODES:
        raise ValueError('Invalid automatic harmony mode')
    if midi_quantize_grid not in MIDI_QUANTIZE_GRIDS:
        raise ValueError('MIDI 量化精度无效。')
    midi_quantize_mode = normalize_midi_quantize_mode(midi_quantize_mode, allow_legacy=True)
    if midi_quantize_mode not in MIDI_QUANTIZE_MODES:
        raise ValueError('MIDI 量化算法无效。')
    midi_quantize_simplicity = validate_midi_quantize_simplicity(midi_quantize_simplicity)
    if svp_version not in ('sv1_compat', 'sv2_native'):
        raise ValueError('SVP 导出版本无效。')
    for value in (project_export_enabled, audio_export_enabled):
        if value is not None and type(value) is not bool:
            raise ValueError('导出开关必须为开启或关闭。')
    if project_export_enabled is False:
        projects = []
    if audio_export_enabled is False:
        audios = []
    if export_preferences is not None:
        if not isinstance(export_preferences, dict):
            raise ValueError('导出偏好格式无效。')
        from vwa.preparation.workflow import export_preferences as checked_export_preferences
        export_preferences = checked_export_preferences(export_preferences)
    mode_spec = DEFAULT_SEPARATOR_REGISTRY.get(voice_mode)
    if separation_flow == 'independent' and mode_spec is not None and mode_spec.normalizes_independent_to_cascade:
        separation_flow = 'cascade'
    if separation_flow not in ('cascade', 'independent') or (
        separation_flow == 'independent' and (mode_spec is None or not mode_spec.supports_independent_flow)
    ):
        raise ValueError('原曲独立提取目前需要选择 BS-RoFormer 分离组件。')
    if reference_calibration:
        from vwa.tuning.tuning_sources import NO_CALIBRATION
        raise ValueError(NO_CALIBRATION)
    from vwa.tuning.vocal_expression import expression_settings
    expression = {
        'reference_dynamics': reference_dynamics, 'dynamics_strength': dynamics_strength,
        'reference_tension': reference_tension, 'reference_breathiness': reference_breathiness,
        'reference_voicing': reference_voicing, 'reference_falsetto': reference_falsetto,
    }
    from vwa.preparation.workflow import REFERENCE_DETAIL_DEFAULTS, REFERENCE_FLAGS, expression_options, requires_world
    tier_options = expression_options({
        **expression, 'expression_tier': expression_tier,
        'export_pitch': True if export_pitch is None else export_pitch,
        'stabilize_pitch_intonation': stabilize_pitch_intonation,
        'reference_phoneme_timing': reference_phoneme_timing,
        'reference_mouth_opening': reference_mouth_opening,
        'reference_auto_breath': reference_auto_breath,
    })
    if expression_tier is not None:
        expression.update({key: tier_options[key] for key in REFERENCE_FLAGS})
    expression_settings(expression)
    export_pitch = tier_options['export_pitch'] if expression_tier is not None or export_pitch is None else export_pitch
    if reference_mode not in ('local', 'netease') or subtitles_mode not in ('midi', 'netease'):
        raise ValueError('歌词或字幕匹配方式无效。')
    if midi_backend not in (None, DEFAULT_MIDI_BACKEND) or alignment_engine not in (None, DEFAULT_ALIGNMENT_ENGINE):
        raise ValueError('请选择当前支持的音符提取与歌词对齐方式。')
    midi_backend, alignment_engine = DEFAULT_MIDI_BACKEND, DEFAULT_ALIGNMENT_ENGINE
    if language not in LANGUAGES:
        raise ValueError('歌词语言请选择中文、粤语、日语或英文。')
    from vwa.preparation.workflow import validate_graph
    if workflow_graph is not None:
        end_stage = validate_graph(workflow_graph)
        if end_stage == 'separation':
            projects = []
        if end_stage == 'subtitles' and not recognize_lyrics:
            raise ValueError('字幕节点需要歌词事件，请开启歌词识别或移除字幕节点。')
        if end_stage == 'subtitles' and subtitles_mode != 'midi':
            raise ValueError('自动字幕使用 MIDI 匹配；网易云时间轴请在字幕卡片中编辑并导出。')
    if expression_tier is None and not projects and any(expression[key] for key in REFERENCE_FLAGS):
        raise ValueError('参考演唱参数需要启用 MIDI 与工程导出。')
    if requires_world({**tier_options, 'project_formats': projects}):
        from vwa.analysis.expression_component import REPAIR_GUIDANCE, status
        if not status()['ready']:
            raise FileNotFoundError(REPAIR_GUIDANCE)
    tools = load_config(resolve_paths=False)
    tools['vocal2midi'] = 'dependencies/vocal2midi2'
    for key, value in [('separation_device', separation_device), ('midi_device', midi_device)]:
        if value is not None:
            if value not in ('cpu', 'dml'):
                raise ValueError('推理设备应为 CPU 或 DirectML。')
            tools[key] = value
    from vwa.app.runtime_devices import validate
    validate(
        tools.get('dml_adapter', 'auto') if dml_adapter is None else dml_adapter,
        tools.get('cpu_threads', 0) if cpu_threads is None else cpu_threads,
    )
    if dml_adapter is not None:
        tools['dml_adapter'] = dml_adapter
    if cpu_threads is not None:
        tools['cpu_threads'] = cpu_threads
    if local_music is not None and not str(local_music).strip().strip('"'):
        raise ValueError("请选择本地音乐文件。")
    local = app_path(local_music) if local_music is not None else None
    if source_provenance is not None:
        from vwa.preparation.source_contract import normalize_source_url
        if (local is None or not isinstance(source_provenance, dict)
                or set(source_provenance) != {'kind', 'url'}
                or source_provenance.get('kind') != 'caller_supplied_unverified'
                or normalize_source_url(source_provenance.get('url')) != source_provenance.get('url')
                or not isinstance(local_audio_sha256, str)
                or not re.fullmatch(r'[0-9a-f]{64}', local_audio_sha256)):
            raise ValueError('本地音频来源声明或摘要无效。')
    if local is not None and (not local.is_file() or local.stat().st_size == 0):
        raise ValueError("请选择存在且非空的本地音乐文件。")
    if local is None:
        reject_unsupported_bilibili_subpage(source)
    bv = None if local is not None else extract_bv(source)
    bilibili_page = 1 if local is not None else extract_bilibili_page(source)
    if voice_mode != "import" and voice_mode not in DEFAULT_SEPARATOR_REGISTRY:
        raise ValueError("未知的分轨模式。")
    if zh_lyric_mode not in ('hanzi', 'pinyin'):
        raise ValueError('中文歌词格式请选择汉字或拼音。')
    if yue_lyric_mode not in ('hanzi', 'jyutping'):
        raise ValueError('粤语歌词格式请选择汉字或粤拼。')
    if ja_lyric_mode not in ('romaji', 'kana'):
        raise ValueError('日语歌词格式请选择罗马音或假名。')
    if midi_steps not in (8, 16, 32):
        raise ValueError("MIDI 推理步数应为 8、16 或 32。")
    if roformer_device not in ('auto', 'cpu', 'cuda', 'webgpu'):
        raise ValueError('新模型的设备请选择自动、CPU、CUDA 或 WebGPU。')
    require_separator_ready(separator)
    if voice_mode == "import":
        from vwa.analysis.voice_roles import EXTRA_VOICE_RE, imported_vocal_keys
        imported_stems = {key: saved_path(path) for key, path in (imported_stems or {}).items()
                          if path and (key in ('lead', 'backing', 'instrumental') or EXTRA_VOICE_RE.fullmatch(str(key)))}
        if 'lead' not in imported_stems or any(not app_path(path).is_file() for path in imported_stems.values()):
            raise ValueError('请选择可以读取的人声干声 WAV。')
        if imported_vocal_keys(imported_stems) == ('lead',):
            voice_mode = 'single'
    timestamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y%m%d-%H%M%S-%f")
    destination = validate_job_root(parent)
    job = destination / f"{bv or 'Local'}_{timestamp}"
    try:
        Path(native_path(job)).mkdir(parents=True)
    except OSError as exc:
        raise ValueError('无法在所选目录创建任务文件夹，请检查目录权限和磁盘状态。') from exc
    from vwa.preparation.lyrics_sources import LyricReference, reference_from_dict, save_reference_lyrics

    def preserve(value, text, voice):
        ref = reference_from_dict(value) if isinstance(value, dict) else value
        if ref is not None and not isinstance(ref, LyricReference):
            raise ValueError('Invalid lyric reference')
        raw = (ref.display_text if ref else '') or text
        if raw or ref:
            save_reference_lyrics(job, ref, raw_text=raw, voice=voice)
        return raw, {'origin': ref.origin} if ref else None

    lyrics_raw, lyric_reference = preserve(lyric_reference, lyrics, 'lead')
    backing_raw, _ = preserve(backing_reference, backing_lyrics, 'backing')
    lyrics = lyrics or lyrics_raw
    backing_lyrics = backing_lyrics or backing_raw
    sep_spec = DEFAULT_SEPARATOR_REGISTRY.get(separator)
    atomic_json(job / "request.json", {
        **({'injection': injection} if injection else {}),
        'lyrics_raw': lyrics_raw, 'backing_lyrics_raw': backing_raw,
        "version": 3, "bv": bv,
        "url": (f"https://www.bilibili.com/video/{bv}/?p={bilibili_page}" if (bv and bilibili_page > 1)
                else (f"https://www.bilibili.com/video/{bv}/" if bv else None)),
        **({"bilibili_page": bilibili_page} if (bv and bilibili_page > 1) else {}),
        "source_kind": "local" if local is not None else "bilibili",
        **({'source_provenance': source_provenance, 'local_audio_sha256': local_audio_sha256}
           if source_provenance is not None else {}),
        "output_directory": saved_path(destination),
        **({"source_audio": saved_path(local), "source_title": local.stem,
            "input_file": "input/source" + local.suffix.lower()} if local is not None else {}),
        "language": language, "lyrics": clean_lyrics(lyrics, language=language),
        'lyric_lines': clean_lyrics(lyrics, preserve_lines=True, language=language).splitlines(),
        'backing_lyric_lines': clean_lyrics(backing_lyrics, preserve_lines=True, language=language).splitlines(),
        "zh_lyric_mode": zh_lyric_mode,
        **({"yue_lyric_mode": yue_lyric_mode} if language == "yue" else {}),
        **({"ja_lyric_mode": ja_lyric_mode} if language == "ja" else {}),
        "recognize_lyrics": bool(recognize_lyrics), "tools": tools,
        'created_at': dt.datetime.now().astimezone().isoformat(),
        **({'workflow_graph': workflow_graph} if workflow_graph is not None else {}),
        "voice_mode": voice_mode, "imported_stems": imported_stems or {},
        'separation_flow': separation_flow,
        'analysis_dereverb': bool(analysis_dereverb),
        **({'partition_policy': partition_policy} if partition_policy is not None else {}),
        **({'suppress_shared_notes': suppress_shared_notes} if suppress_shared_notes is not None else {}),
        **({'reference_calibration': saved_path(reference_calibration)} if reference_calibration else {}),
        "midi_steps": int(midi_steps), "bpm": bpm, "backing_lyrics": clean_lyrics(backing_lyrics, language=language),
        **({'backing_fill_from_lead': True} if backing_fill_from_lead else {}),
        **({'midi_quantize_grid': midi_quantize_grid, 'midi_quantize_mode': midi_quantize_mode,
            **({'midi_quantize_simplicity': midi_quantize_simplicity} if midi_quantize_mode == 'smart' else {})}
           if midi_quantize_grid != 'off' else {}),
        'auto_harmony_mode': auto_harmony_mode,
        'project_formats': projects, 'svp_version': svp_version, 'audio_formats': audios,
        'wav_bit_depth': wav_bit_depth, 'export_pitch': bool(export_pitch),
        'project_export_enabled': bool(projects), 'audio_export_enabled': bool(audios),
        **({'export_preferences': export_preferences} if export_preferences is not None else {}),
        'include_instrumental': bool(include_instrumental), 'alignment_engine': alignment_engine,
        **({'expression_tier': tier_options['expression_tier']}
           if expression_tier is not None or not any(expression[key] for key in REFERENCE_FLAGS) else {}),
        'dynamics_strength': tier_options['dynamics_strength'], 'expression_density': expression_density,
        **{key: expression[key] for key in REFERENCE_FLAGS},
        **{key: tier_options[key] for key in REFERENCE_DETAIL_DEFAULTS},
        'performance_style': performance_style, 'style_strength': style_strength,
        'style_scope': style_scope, 'style_pitch': style_pitch, 'style_detail': style_detail,
        'prepare_only': prepare_only,
        'reference_mode': reference_mode, 'subtitles_mode': subtitles_mode,
        **({'midi_backend': midi_backend} if midi_backend else {}),
        **({'lyric_reference': lyric_reference} if lyric_reference else {}),
        **({'roformer_device': roformer_device} if (sep_spec is not None and sep_spec.uses_roformer_device) else {}),
        **({'single_separator': single_separator} if single_separator else {}),
    })
    update_project(job, {})
    if remember:
        remember_job(job)
    return job.resolve()


def verified_download_reuse(previous, bv):
    """Check exact same-BV acquisition receipts without changing either task."""
    from vwa.preparation.artifact_cache import valid_receipt
    previous = Path(previous)
    try:
        request = load_preparation_request(previous)
        status = read_preparation_status(previous)
        if request.get('source_kind') != 'bilibili' or request.get('bv') != bv:
            return False
        for stage in ('metadata', 'download'):
            step = status['steps'].get(stage, {})
            saved = step.get('receipt')
            files = requirements(stage, request)
            if step.get('state') != 'done' or not saved or not valid_receipt(previous, request, stage, files, saved):
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def reuse_download(previous, *, expected_bv=None, **options):
    """Create a new job from a stable view of the old task's acquisition files."""
    previous = app_path(previous)
    if not Path(native_path(previous / 'request.json')).is_file():
        raise FileNotFoundError('没有找到上次任务。请先新建一个任务。')
    with job_lock(previous):
        if expected_bv is not None and not verified_download_reuse(previous, expected_bv):
            raise ValueError('同一 BV 的下载回执已变化；请重新查找可复用素材。')
        return _reuse_download_locked(previous, **options)


def _reuse_download_locked(previous, **options):
    import shutil
    old = load_preparation_request(previous)
    prior_steps = read_preparation_status(previous).get("steps")
    prior_steps = prior_steps if isinstance(prior_steps, dict) else {}
    local = old.get("source_kind") == "local"
    copied_input_sha = None
    if local:
        snapshot = previous / old['input_file']
        path = previous / 'import-report.json'
        saved = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        saved_sha = saved.get('sha256')
        original = app_path(old['source_audio'])
        expected = old.get('local_audio_sha256') or saved_sha
        source_wav = previous / 'audio/source.wav'
        if snapshot.is_file() and snapshot.stat().st_size > 0:
            snap_sha = file_hash(snapshot)
            copied_input_sha = snap_sha if (not expected or snap_sha == expected or not old.get('source_provenance')) else None
            if old.get('source_provenance') and expected and snap_sha != expected:
                if not original.is_file() or file_hash(original) != expected:
                    raise ValueError('原音乐副本已改变，无法复用。请重新选择要处理的音乐文件。')
                snapshot = original
        elif source_wav.is_file() and source_wav.stat().st_size > 0 and not old.get('source_provenance'):
            snapshot = source_wav
            copied_input_sha = file_hash(source_wav)
        else:
            if not original.is_file() or (old.get('source_provenance') and expected and file_hash(original) != expected):
                raise ValueError('原音乐副本已改变，无法复用。请重新选择要处理的音乐文件。')
            snapshot = original
        options["local_music"] = snapshot
        options.setdefault('source_provenance', old.get('source_provenance'))
        if options['source_provenance'] is None:
            options.pop('local_audio_sha256', None)
        else:
            options.setdefault('local_audio_sha256', expected)
            binding = options['local_audio_sha256']
            if binding != expected or not expected:
                if not snapshot.is_file() or file_hash(snapshot) != binding:
                    raise ValueError('本地音乐与计划摘要不一致，请重新生成准备计划。')
    job = create_job(old.get("bv") or "", remember=False, **options)
    new_request = load_preparation_request(job)
    if local:
        new_request["source_title"] = old["source_title"]
        atomic_json(job / "request.json", new_request)
    from vwa.preparation.artifact_cache import receipt, valid_receipt
    copied = {"steps": {}}
    for stage in ("metadata", "download", "audio"):
        prior_step = prior_steps.get(stage)
        if not isinstance(prior_step, dict) or prior_step.get("state") != "done":
            break
        files = list(requirements(stage, old, job=previous))
        if not all((previous / path).is_file() and (previous / path).stat().st_size > 0 for path in files):
            break
        if not valid_receipt(previous, old, stage, files, prior_step.get('receipt')):
            break
        if stage == 'download' and local and not copied_input_sha:
            break
        if stage == 'metadata' and local:
            try:
                source_info = json.loads((previous / 'source-info.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                source_info = None
            source_fields = ('source_provenance', 'local_audio_sha256')
            if (not isinstance(source_info, dict)
                    or any(source_info.get(field) != new_request.get(field) for field in source_fields)):
                # A declaration change invalidates metadata even when the
                # exact same audio can still be reused.
                prepare_metadata(job, new_request)
                copied['steps'][stage] = {
                    'state': 'done',
                    'receipt': receipt(job, new_request, stage, requirements(stage, new_request)),
                }
                continue
        if stage == "metadata":
            files += [p.name for p in previous.glob("*.txt") if p.name != "last_job.txt"]
        for name in dict.fromkeys(files):
            destination = job / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                continue
            shutil.copy2(previous / name, destination)
        copied["steps"][stage] = {"state": "done", "reused_from": str(previous)}
        if stage == 'metadata':
            (job / '参考歌词.txt').write_text(new_request.get('lyrics', ''), encoding='utf-8')
        copied['steps'][stage]['receipt'] = receipt(job, new_request, stage, requirements(stage, new_request, job=job))
    if ('audio' in copied['steps']
            and old.get('auto_harmony_mode', 'none') != new_request.get('auto_harmony_mode', 'none')):
        from vwa.preparation.artifact_cache import reuse_harmony_inputs
        reuse_harmony_inputs(previous, job, old, new_request, prior_steps, copied['steps'])
    if 'metadata' in copied['steps']:
        from vwa.delivery.cover_art import reuse_cached_cover
        reuse_cached_cover(previous, job)
    if not (new_request.get('prepare_only') and 'expression_tier' in new_request):
        from vwa.tuning.tuning_expression_helpers import inherit_expression
        inherit_expression(previous, job, new_request)
    save_preparation_status(job, copied)
    remember_job(job)
    return job


def get_view(bv, tools=None):
    from vwa.preparation.bilibili_session import fetch_view
    return fetch_view(
        bv, tools, headers=HEADERS, urlopen=direct_urlopen,
        allow_system_proxy=None, sleeper=time.sleep,
    )


def terminate_tree(process):
    """Fallback when an outer Windows job prevents nested JobObject assignment."""
    from vwa.app.process_control import terminate_tree as stop
    stop(process)


def check_audio(path, stereo=True):
    import soundfile as sf
    info = sf.info(str(path))
    if info.frames <= 0 or info.samplerate != 44100 or (stereo and info.channels != 2):
        raise RuntimeError(f"音频验证失败：{Path(path).name}")
    return info


def prepare_metadata(job, request):
    return _prepare_metadata_stage(job, request, get_view_fn=get_view)


def _bilibili_retry_media(downloader, job, request):
    """Fetch fresh playback URLs, including every backupUrl, through yt-dlp."""
    from yt_dlp.extractor.bilibili import BiliBiliIE
    bvid, cid = _bilibili_cid(job, request)
    extractor = BiliBiliIE(downloader)
    play_info = extractor._download_playinfo(
        bvid, cid, headers={'Referer': request.get('url') or 'https://www.bilibili.com/'},
        query={'try_look': 1}, fatal=False,
    )
    if not isinstance(play_info, dict) or not (play_info.get('dash') or play_info.get('durl')):
        raise RuntimeError('B站播放接口没有返回可下载媒体。')
    formats = [fmt for fmt in extractor.extract_formats(play_info)
               if isinstance(fmt, dict) and (fmt.get('url') or fmt.get('fragments'))]
    if not formats:
        raise RuntimeError('B站播放接口没有返回可用格式。')
    return play_info, formats


def _bilibili_download_with_fallback(job, request, options, cookies, source, first_error):
    return _run_bilibili_fallback(
        job, request, options, cookies, source, first_error,
        retry_media_fn=_bilibili_retry_media, cancel=cancelled,
    )


def download(job, request):
    return _download_media(
        job, request, resolve_tools_fn=resolve_tools,
        retry_media_fn=_bilibili_retry_media, cancel=cancelled,
    )


def audio_and_cover(job, request):
    return _extract_audio_and_cover(
        job, request, resolve_tools_fn=resolve_tools,
        run_process_fn=run_process, check_audio_fn=check_audio,
    )


def _separation_diagnostics(job, request, report):
    return _run_separation_diagnostics(job, request, report, cancel=cancelled)


def _run_model(job, function, *args, **kwargs):
    from vwa.app.compute_slot import inference_slot

    with inference_slot.acquire(check=lambda: cancelled(job)):
        return function(*args, **kwargs)


def separate(job, request, *, audition=False, raw_stage=None, plan=None):
    mode = request.get("voice_mode", "single")
    if plan is not None:
        mode = plan.mode
        request = dict(
            request, voice_mode=mode, partition_policy=plan.partition_policy,
            single_separator=plan.single_separator, separation_flow=plan.separation_flow,
            suppress_shared_notes=plan.suppress_shared_notes,
        )
    if request.get("imported_stems"):
        run_imported_stems_separation(
            job, request, mode, check_audio_fn=check_audio,
            resolve_tools_fn=resolve_tools, run_process_fn=run_process, cancel=cancelled,
        )
        return

    config = resolve_tools(request["tools"])
    original = check_audio(job / "audio/source.wav")
    source_sha = file_hash(job / "audio/source.wav")
    checkpoints = _read_sep_checkpoints(job)
    stage_signatures: dict[str, str] = {}
    stage_root = Path(job) / "separation"
    stage_root.mkdir(parents=True, exist_ok=True)
    if plan is None:
        from vwa.preparation.separation_plan import build_separation_plan
        from vwa.preparation.separation_registry import DEFAULT_REGISTRY as _MODEL_REGISTRY

        plan_key = (request.get('single_separator') or mode) if mode == 'single' else mode
        if plan_key in _MODEL_REGISTRY.presets:
            plan = build_separation_plan(mode, request)
        elif plan_key not in DEFAULT_SEPARATOR_REGISTRY:
            raise ValueError(f'Unknown separator {plan_key}')
    if plan is not None and plan.candidate and not audition:
        raise ValueError('Candidate models require audition mode')

    is_dual_output = mode != 'single'
    computed = set()
    model_seconds = 0.0

    def run_stage(*args, **kwargs):
        nonlocal model_seconds
        started = time.perf_counter()
        result = _run_model(*args, **kwargs)
        model_seconds += time.perf_counter() - started
        return result

    def _record_transient_checkpoint(key: str, sig: str, stage_dir_path: Path, files: tuple[str, ...], payload: dict):
        computed.add(key)
        checkpoints[key] = {
            "signature": sig,
            "stage_dir": str(stage_dir_path.relative_to(Path(job)).as_posix()),
            "sha256": {name: file_hash(stage_dir_path / name) for name in files},
            "report": copy.deepcopy(payload),
            "saved_at": time.time(),
        }
        atomic_json(Path(job) / "separation-checkpoints.json", checkpoints)

    ctx = SeparationContext(
        job=Path(job), request=request, config=config, mode=mode,
        source_sha=source_sha, original_frames=original.frames,
        stage_root=stage_root, stage_signatures=stage_signatures,
        run_stage=run_stage, record_checkpoint=_record_transient_checkpoint,
        cancel=cancelled, plan=plan,
    )

    if audition and raw_stage is not None:
        directory, report, reused, model_seconds = raw_stage(job, source_sha, original.frames)
        if not reused:
            computed.add('pass1')
        raw_vocals_path = directory / 'vocals.wav'
        raw_inst_path = None
        raw_lead_path = directory / 'lead.wav'
        raw_backing_path = directory / 'backing.wav'
    elif plan is not None and plan.candidate:
        passed = run_candidate_plan_separation(ctx)
        raw_vocals_path, raw_inst_path = passed.raw_vocals_path, passed.raw_inst_path
        raw_lead_path, raw_backing_path = passed.raw_lead_path, passed.raw_backing_path
        report = passed.report
    else:
        engine = resolve_separator(mode, single_separator=request.get('single_separator'))
        passed = engine.execute(ctx)
        raw_vocals_path, raw_inst_path = passed.raw_vocals_path, passed.raw_inst_path
        raw_lead_path, raw_backing_path = passed.raw_lead_path, passed.raw_backing_path
        report = passed.report
    cancelled(job)

    final_lead_path, final_backing_path = raw_lead_path, raw_backing_path
    if is_dual_output:
        final_lead_path, final_backing_path = run_partition_stage(
            ctx, raw_vocals_path, raw_lead_path, raw_backing_path, report,
        )

    if audition:
        # Keep the immutable padded stems. Auditions never publish into a song.
        (Path(job) / "separation-checkpoints.json").unlink(missing_ok=True)
        paths = dict(
            vocals=raw_vocals_path, raw_lead=raw_lead_path, raw_backing=raw_backing_path,
            lead=final_lead_path, backing=final_backing_path,
        )
        return paths, report, computed, model_seconds

    finalize_separation_outputs(
        Path(job), request, report, raw_vocals_path, raw_inst_path, final_lead_path, final_backing_path,
        is_dual_output=is_dual_output, stage_signatures=stage_signatures,
        original_frames=original.frames, check_audio_fn=check_audio,
        run_model_fn=_run_model, cancel=cancelled,
    )


def _run_midi_worker(argv, job, label, midi_device):
    return _run_midi_worker_stage(
        argv, job, label, midi_device,
        run_model_fn=_run_model, run_process_fn=run_process,
        cancel_requested_fn=cancellation_requested,
    )


def midi(job, request):
    return _run_midi_stage(
        job, request,
        resolve_tools_fn=resolve_tools, completed_voice_fn=completed_voice,
        run_midi_worker_fn=_run_midi_worker, cancel=cancelled, root=ROOT,
    )


def subtitles(job, request):
    from vwa.formats.lyrics_io import export_job
    export_job(job, request)


def exports(job, request):
    if request.get('injection'):
        from vwa.preparation.score_vocal_injection import inject_prepared_vocals
        from vwa.state.progress_state import publish
        return inject_prepared_vocals(
            job, request, cancel=lambda: cancelled(job),
            progress=lambda message: publish(job, 'exports', message),
        )
    run_process(
        [resolve_tools(request['tools'])['python'], '-B', '-u', str(ROOT / 'src/vwa/formats/project_exports.py'), '--job', str(job)],
        job, 'exports', cooperative=True,
    )


STEPS = [
    ("metadata", "抓取简介与来源", prepare_metadata),
    ("download", "下载原视频", download),
    ("audio", "提取原音频和封面", audio_and_cover),
    ("separation", "分离人声和伴奏", separate),
    ("midi", "生成 MIDI", midi),
    ('subtitles', '导出字幕', subtitles),
    ('exports', '导出工程与音频', exports),
]

_TERMINAL_STATUS_STATES = frozenset({'done', 'partial', 'paused', 'cancelled', 'failed', 'interrupted'})


def _restore_cancel_claim(flag, claim):
    """Restore a claimed flag without replacing a newer cancel request."""
    try:
        os.link(claim, flag)
        return True
    except FileExistsError:
        return False
    except OSError:
        # Filesystems without hard links still need a non-overwriting restore.
        try:
            descriptor = os.open(flag, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        except FileExistsError:
            return False
        try:
            target = os.fdopen(descriptor, 'wb')
        except BaseException:
            os.close(descriptor)
            raise
        with target:
            target.write(claim.read_bytes())
        return True


def _discard_obsolete_flag(job, filename):
    """Claim and remove one legacy flag only when older than terminal status."""
    job = Path(native_path(Path(job)))
    flag = job / filename
    status_file = job / 'project.vwa.json'
    if not status_file.is_file():
        status_file = job / 'status.json'
    claim = job / f'{Path(filename).stem}.claim-{uuid.uuid4().hex}.flag'
    try:
        flag.rename(claim)
    except FileNotFoundError:
        return False
    except OSError:
        return False
    try:
        try:
            flag_time = claim.stat().st_mtime_ns
            status_time = status_file.stat().st_mtime_ns
            status = read_preparation_status(job)
        except (OSError, ValueError, TypeError):
            flag_time = status_time = None
            status = {}
        stale = (status.get('state') in _TERMINAL_STATUS_STATES
                 and flag_time is not None and flag_time <= status_time)
        if stale:
            claim.unlink(missing_ok=True)
            return True
        if not flag.exists() and not _restore_cancel_claim(flag, claim):
            pass
        return False
    finally:
        if claim.exists() and flag.exists():
            claim.unlink(missing_ok=True)


def discard_obsolete_cancel_request(job):
    """Claim and remove only cancel/pause requests older than terminal status."""
    removed_cancel = _discard_obsolete_flag(job, 'cancel.flag')
    removed_pause = _discard_obsolete_flag(job, 'pause.flag')
    return removed_cancel or removed_pause


def run(job, until=None, *, retry_cpu=False):
    job = app_path(job)
    with job_lock(job):
        # Only a flag predating the previous terminal status is stale. A stop
        # requested after launch but before this child obtains the lock remains
        # current and is consumed by the first cancelled() check in _run().
        token = os.environ.get('VWA_RUN_CANCEL_TOKEN', '')
        try:
            discard_obsolete_cancel_request(job)
            if retry_cpu and not cancellation_requested(job):
                from vwa.app.error_recovery import retry_with_cpu
                retry_with_cpu(job)
            return _run(job, until)
        finally:
            if re.fullmatch(r'[a-f0-9]{32}', token):
                for kind in ('cancel', 'pause'):
                    Path(native_path(job / f'.{kind}-{token}.flag')).unlink(missing_ok=True)


def ensure_source_video(job):
    """Fetch media on demand for a metadata-only publication task."""
    job = app_path(job)
    request = load_preparation_request(job)
    if request.get('source_kind') == 'local':
        raise ValueError('本地音乐任务没有原视频，请选择自选封面图片。')
    source = job / 'video/source.mp4'
    from vwa.preparation.artifact_cache import valid_receipt
    try:
        state = read_preparation_status(job)
        step = state.get('steps', {}).get('download', {})
        if (step.get('state') == 'done' and source.is_file() and source.stat().st_size >= 1024
                and valid_receipt(job, request, 'download', requirements('download', request), step.get('receipt'))):
            return source
    except (OSError, ValueError):
        pass
    run(job, until='download')
    return source


def planned_steps(request, until=None):
    """Resolve one ordered stage plan for CLI, resume and publication calls."""
    from vwa.preparation.workflow import validate_graph
    if until is not None and until not in {item[0] for item in STEPS}:
        raise ValueError('未知的结束阶段：' + str(until) + '。可选阶段：' + ', '.join(item[0] for item in STEPS))
    target = validate_graph(request['workflow_graph']) if 'workflow_graph' in request else 'midi'
    formats = request.get('audio_formats', ['wav'])
    wants_exports = (bool(request.get('project_formats')) and target != 'separation'
                     or any(fmt != 'wav' for fmt in formats)
                     or 'wav' in formats and request.get('wav_bit_depth', 'float32') != 'float32')
    enabled = {'metadata', 'download', 'audio', 'separation'}
    if target != 'separation' or until in ('midi', 'subtitles'):
        enabled.add('midi')
    if target == 'subtitles' or until == 'subtitles':
        enabled.add('subtitles')
    if request.get('injection'):
        enabled.difference_update(('midi', 'subtitles'))
        wants_exports = True
    if wants_exports:
        enabled.add('exports')
    steps = [item for item in STEPS if item[0] in enabled]
    if wants_exports:
        target = 'exports'
    until = until or target
    if until not in enabled:
        raise ValueError('当前工作流未启用 ' + until + ' 阶段，请检查处理步骤和导出格式。')
    steps = steps[:[item[0] for item in steps].index(until) + 1]
    return steps, target, until


def _run(job, until):
    job = Path(job).resolve()
    from vwa.state.task_contract import (
        begin_stage, fail_stage, index_stage, read as read_contract, reconcile, record_skipped_style_profile,
    )
    read_contract(job)
    request = load_preparation_request(job)
    from vwa.state.progress_state import publish
    requested_until = until
    steps, target, until = planned_steps(request, until)
    if (requested_until is None and target == 'separation'
            and 'exports' not in {item[0] for item in steps}
            and (job / 'exports/report.json').is_file()):
        export_step = next(item for item in STEPS if item[0] == 'exports')
        steps = [*steps, export_step]
        target = until = 'exports'
    config = resolve_tools(request["tools"])
    from vwa.preparation.preparation_capabilities import separation_uses_mdx
    status = read_preparation_status(job) or {"steps": {}}
    status["state"] = "running"
    status['schema'] = 1
    status.pop('current_step', None)
    status['run_started'] = time.time()
    status['planned_steps'] = [key for key, _, _ in steps]
    status.pop("error", None)
    status.pop('error_details', None)
    status.pop('artifact_error', None)
    save_preparation_status(job, status)
    try:
        from vwa.preparation.artifact_cache import receipt, valid_receipt
        cached_stages = {'metadata', 'download', 'audio', 'separation', 'subtitles'}
        if request.get('injection'):
            cached_stages.add('exports')

        def _stage_intact(key):
            completed = status["steps"].get(key, {}).get("state") == "done"
            if not completed:
                return False
            intact = all((job / x).is_file() and (job / x).stat().st_size > 0 for x in requirements(key, request, job=job))
            if key in cached_stages and intact:
                intact = valid_receipt(
                    job, request, key, requirements(key, request, job=job),
                    status['steps'].get(key, {}).get('receipt'),
                )
            if key == 'exports' and intact and not request.get('injection'):
                from vwa.formats.project_exports import outputs_intact
                intact = outputs_intact(job, request)
            if key == 'subtitles' and intact:
                try:
                    output = json.loads((job / 'subtitles/report.json').read_text(encoding='utf-8'))
                    from pathlib import PurePosixPath
                    if output.get('status') == 'skipped':
                        intact = True
                    else:
                        intact = bool(output.get('outputs')) and all(
                            PurePosixPath(name).parts[:1] == ('subtitles',) and '..' not in PurePosixPath(name).parts
                            and (job / name).is_file() and (job / name).stat().st_size > 0 for name in output['outputs'])
                        if intact and output.get('sha256'):
                            intact = all(output['sha256'].get(name) == file_hash(job / name) for name in output['outputs'])
                except (OSError, ValueError, TypeError):
                    intact = False
            if key == "download" and intact and request.get("source_kind") == "local":
                try:
                    saved = json.loads((job / "import-report.json").read_text(encoding="utf-8"))
                    intact = saved["sha256"] == file_hash(job / request["input_file"])
                except (OSError, KeyError, ValueError):
                    intact = False
            if key == "midi" and intact and request.get("version", 1) >= 2:
                voices = ("vocals",) if request.get("voice_mode") == "single" else ("lead", "backing")
                intact = all(completed_voice(job, request, voice) for voice in voices)
                if intact and len(voices) == 2:
                    try:
                        merged_report = json.loads((job / "midi/report.json").read_text(encoding="utf-8"))
                        intact = merged_report.get("merged_sha256") == file_hash(job / "midi/voices.mid")
                        if intact and merged_report.get("merged_ustx_sha256"):
                            intact = (
                                (job / "midi/voices.ustx").is_file()
                                and merged_report["merged_ustx_sha256"] == file_hash(job / "midi/voices.ustx")
                            )
                    except (OSError, ValueError):
                        intact = False
            return intact

        # Validate dependencies and component readiness only for stages that will actually run.
        stage_skip = {}
        active_stages = set()
        upstream_dirty = False
        for key, _title, _fn in steps:
            if not upstream_dirty and _stage_intact(key):
                stage_skip[key] = True
            else:
                stage_skip[key] = False
                upstream_dirty = True
                active_stages.add(key)

        from vwa.app.dependency_profiles import task_features
        if active_stages:
            validate_dependencies(task_features(request, active_stages))
        separator = request.get('single_separator') or request.get('voice_mode')
        if 'separation' in active_stages:
            require_separator_ready(separator)
        active_needs_mdx_vocals, active_needs_mdx_karaoke = separation_uses_mdx(request, active_stages)
        active_keys = (['python', 'ffmpeg'] if active_stages - {'metadata'} else []) + (['vocal2midi'] if 'midi' in active_stages else [])
        if active_needs_mdx_vocals:
            active_keys += ["mdx_model", "mdx_metadata"]
        for key in active_keys:
            if not config.get(key) or not Path(config[key]).exists():
                raise FileNotFoundError(f"工具路径不存在：{config.get(key, key)}（可编辑 config.json 后重做任务）")
        if active_needs_mdx_karaoke:
            for key in ("chorus_model", "chorus_metadata"):
                if not config.get(key) or not resolve_component_path(config[key]).is_file():
                    raise FileNotFoundError(f"主唱/和声分离模型路径不存在：{config.get(key, key)}")
        executed = set()
        for key, title, function in steps:
            if request.get("source_kind") == "local":
                title = {"metadata": "准备本地音乐资料", "download": "导入本地音乐",
                         "audio": "解码本地音乐"}.get(key, title)
            if request.get('injection') and key == 'exports':
                title = '注入原唱曲线'
            cancelled(job)
            completed = status["steps"].get(key, {}).get("state") == "done"
            intact = stage_skip.get(key, False) if not executed else False
            if completed and intact:
                if key == "midi" and request.get("voice_mode", "single") != "single" and not (job / "midi/voices.ustx").is_file():
                    try:
                        ensure_merged_review_ustx(job)
                    except (OSError, ValueError):
                        pass
                if key in cached_stages and not status['steps'][key].get('receipt'):
                    status['steps'][key]['receipt'] = receipt(job, request, key, requirements(key, request, job=job))
                index_stage(job, key, requirements(key, request, job=job), receipt=status['steps'][key].get('receipt'))
                print(f"已完成，跳过：{title}。", flush=True)
            else:
                # An upstream step being regenerated invalidates downstream
                # completion, even if its old output files still exist.
                later = False
                for next_key, _, _ in STEPS:
                    if later:
                        status["steps"].pop(next_key, None)
                    later = later or next_key == key
                status["current_step"] = key
                status["steps"][key] = {"state": "running", 'started': time.time()}
                save_preparation_status(job, status)
                begin_stage(job, key)
                executed.add(key)
                publish(job, key, title)
                print(f"\n正在{title}……", flush=True)
                started = time.monotonic()
                function(job, request)
                status["steps"][key] = {"state": "done", "seconds": round(time.monotonic() - started, 2)}
                if key in cached_stages:
                    status['steps'][key]['receipt'] = receipt(job, request, key, requirements(key, request, job=job))
                index_stage(job, key, requirements(key, request, job=job), receipt=status['steps'][key].get('receipt'), replace=True)
                status.pop('current_step', None)
                save_preparation_status(job, status)
            cancelled(job)
            if key == until:
                break
        if until == target == 'separation':
            try:
                record_skipped_style_profile(job, 'no_reference_project')
            except (OSError, ValueError) as error:
                print(f'Style profile report skipped: {error}', flush=True)
        status["state"] = "done" if until == target else "partial"
        status.pop("error", None)
        status.pop("error_details", None)
        status.pop("current_step", None)
        save_preparation_status(job, status)
        reconcile(job)
        print(f"\n本轮处理完成：{job}", flush=True)
        return {key: key in executed for key, _, _ in steps}
    except Exception as exc:
        if isinstance(exc, PausedError):
            status["state"] = "paused"
            status.pop("error", None)
            status.pop("error_details", None)
            current = status.get('current_step')
            if current and isinstance(status.get('steps', {}).get(current), dict):
                status['steps'][current]['state'] = 'paused'
                status['steps'][current].pop('error', None)
                status['steps'][current].pop('error_details', None)
            save_preparation_status(job, status)
            if current:
                try:
                    fail_stage(job, current, 'paused', exc)
                except Exception as record_error:
                    status['artifact_error'] = str(record_error)
                    save_preparation_status(job, status)
            raise
        status["state"] = "cancelled" if isinstance(exc, InterruptedError) else "failed"
        status["error"] = str(exc)
        from vwa.app.vwa_io import error_payload
        status['error_details'] = error_payload(exc)
        current = status.get('current_step')
        if current:
            status['steps'][current].update(state=status['state'], error=str(exc))
            if 'error_details' in status:
                status['steps'][current]['error_details'] = status['error_details']
        save_preparation_status(job, status)
        if current:
            try:
                fail_stage(job, current, status['state'], exc)
            except Exception as record_error:
                status['artifact_error'] = str(record_error)
                save_preparation_status(job, status)
        raise
    finally:
        status['elapsed_seconds'] = status.get('elapsed_seconds', 0) + max(0, time.time() - status.pop('run_started', time.time()))
        save_preparation_status(job, status)
        legacy_status = job / 'status.json'
        if status['state'] in ('paused', 'cancelled') or legacy_status.is_file():
            atomic_json(legacy_status, status)


def main():
    from vwa.preparation.pipeline_cli import run_cli

    return run_cli(
        create_job_fn=create_job,
        run_fn=run,
        steps=STEPS,
        separator_ids=tuple(spec.id for spec in list_separators()),
    )


if __name__ == "__main__":
    sys.exit(main())
