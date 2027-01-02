"""Resumable BV -> video/WAV -> vocals/instrumental -> MIDI workflow."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import copy
import datetime as dt
import json
import os
import re
import sys
import time
import traceback
import uuid
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
from vwa.app.common import ROOT, BV_PATTERN, PausedError, atomic_json, cancelled, clean_lyrics, extract_bv, load_config, resolve_component_path, resolve_tools, completed_voice, file_hash, app_path, saved_path, remember_job, validate_job_root
from vwa.state.project_state import read_preparation_status, save_preparation_status, update_project
from vwa.app.common import direct_urlopen, native_path
from vwa.app.common import cancellation_requested
from vwa.preparation.check_dependencies import validate as validate_dependencies
from vwa.preparation.preparation_languages import (
    LANGUAGES, DEFAULT_ALIGNMENT_ENGINE, DEFAULT_MIDI_BACKEND, load_preparation_request,
)
from vwa.preparation.source_contract import extract_bilibili_page, reject_unsupported_bilibili_subpage

sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "vendor"))
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}


def singer_candidate(description, title=""):
    lead = re.search(r"(?im)^\s*(?:歌|演唱|主唱|虚拟歌手|歌手|歌姬|vocal)\s*[:：]\s*(.+)$", description)
    if not lead:
        lead = re.search(r"(?m)^\s*原唱\s*[:：]\s*(.+)$", description)
    if not lead:
        lead = re.search(r"【([^】]+?)(?:原创|翻唱|翻调|[Cc]over)[^】]*】", title)
    harmony = re.search(r"(?m)^\s*和声\s*[:：]\s*(.+)$", description)
    return ((lead.group(1).strip() if lead else "[虚拟歌手待核对]") +
            (f"（和声：{harmony.group(1).strip()}）" if harmony else ""))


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
               performance_style='none', style_strength=.6, style_scope='lead',style_pitch=False,prepare_only=False,style_detail=None,
               source_provenance=None, local_audio_sha256=None, single_separator=None, expression_tier=None,
               stabilize_pitch_intonation=True, reference_phoneme_timing=False, reference_mouth_opening=False,
               reference_auto_breath=False, svp_version='sv1_compat', analysis_dereverb=True,
               partition_policy=None, suppress_shared_notes=None, backing_reference=None, injection=None,
               auto_harmony_mode='none', wav_bit_depth='float32', backing_fill_from_lead=False,
               midi_quantize_grid='off', midi_quantize_mode='smart', midi_quantize_simplicity=2.5):
    if single_separator is not None and (voice_mode != "single" or single_separator not in ("roformer", "roformer_onnx", "duality")):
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
    if type(prepare_only) is not bool:raise ValueError('准备工作流开关必须为布尔值。')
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
    density_settings({'expression_density':expression_density})
    from vwa.tuning.style_presets import settings as style_settings,detail_settings
    style_detail=detail_settings(style_detail)
    performance_style,style_strength,style_scope=style_settings({
        'performance_style':performance_style,'style_strength':style_strength,'style_scope':style_scope,'style_pitch':style_pitch})
    from vwa.formats.project_exports import validate_options
    projects=list(project_formats or [])
    audios=list(['wav'] if audio_formats is None else audio_formats)
    validate_options(projects,audios)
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
    if project_export_enabled is False: projects=[]
    if audio_export_enabled is False: audios=[]
    if export_preferences is not None:
        if not isinstance(export_preferences, dict):
            raise ValueError('导出偏好格式无效。')
        from vwa.preparation.workflow import export_preferences as checked_export_preferences
        export_preferences=checked_export_preferences(export_preferences)
    if separation_flow == 'independent' and voice_mode == 'duality_karaoke':
        separation_flow = 'cascade'
    if separation_flow not in ('cascade', 'independent') or separation_flow == 'independent' and voice_mode not in ('roformer', 'roformer_onnx'):
        raise ValueError('原曲独立提取目前需要选择 BS-RoFormer 分离组件。')
    if reference_calibration:
        from vwa.tuning.tuning_sources import NO_CALIBRATION
        raise ValueError(NO_CALIBRATION)
    from vwa.tuning.vocal_expression import expression_settings
    expression = {'reference_dynamics':reference_dynamics, 'dynamics_strength':dynamics_strength,
                  'reference_tension':reference_tension, 'reference_breathiness':reference_breathiness,
                  'reference_voicing':reference_voicing, 'reference_falsetto':reference_falsetto}
    from vwa.preparation.workflow import REFERENCE_DETAIL_DEFAULTS, REFERENCE_FLAGS, expression_options, requires_world
    tier_options = expression_options({**expression, 'expression_tier': expression_tier,
                                       'export_pitch': True if export_pitch is None else export_pitch,
                                       'stabilize_pitch_intonation': stabilize_pitch_intonation,
                                       'reference_phoneme_timing': reference_phoneme_timing,
                                       'reference_mouth_opening': reference_mouth_opening,
                                       'reference_auto_breath': reference_auto_breath})
    if expression_tier is not None:
        expression.update({key: tier_options[key] for key in REFERENCE_FLAGS})
    expression_settings(expression)
    export_pitch = tier_options['export_pitch'] if expression_tier is not None or export_pitch is None else export_pitch
    if reference_mode not in ('local','netease') or subtitles_mode not in ('midi','netease'):
        raise ValueError('歌词或字幕匹配方式无效。')
    if midi_backend not in (None, DEFAULT_MIDI_BACKEND) or alignment_engine not in (None, DEFAULT_ALIGNMENT_ENGINE):
        raise ValueError('请选择当前支持的音符提取与歌词对齐方式。')
    midi_backend, alignment_engine = DEFAULT_MIDI_BACKEND, DEFAULT_ALIGNMENT_ENGINE
    if language not in LANGUAGES:
        raise ValueError('歌词语言请选择中文、粤语、日语或英文。')
    from vwa.preparation.workflow import validate_graph
    if workflow_graph is not None:
        end_stage = validate_graph(workflow_graph)
        if end_stage=='separation': projects=[]
        if end_stage == 'subtitles' and not recognize_lyrics:
            raise ValueError('字幕节点需要歌词事件，请开启歌词识别或移除字幕节点。')
        if end_stage=='subtitles' and subtitles_mode!='midi':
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
    validate(tools.get('dml_adapter', 'auto') if dml_adapter is None else dml_adapter,
             tools.get('cpu_threads', 0) if cpu_threads is None else cpu_threads)
    if dml_adapter is not None: tools['dml_adapter'] = dml_adapter
    if cpu_threads is not None: tools['cpu_threads'] = cpu_threads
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
    if voice_mode not in ("single", "dual", "import", "roformer", "roformer_onnx", "duality", "duality_karaoke"):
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
    if separator == 'roformer':
        from vwa.app.optional_components import require_ready
        require_ready()
    elif separator == 'roformer_onnx':
        from vwa.preparation.roformer_onnx_component import require_ready as require_onnx_ready
        require_onnx_ready()
    elif separator == 'duality':
        from vwa.preparation.roformer_onnx_component import duality_require_ready
        duality_require_ready()
    elif separator == 'duality_karaoke':
        from vwa.preparation.roformer_onnx_component import duality_require_ready, require_ready as require_onnx_ready
        duality_require_ready()
        require_onnx_ready()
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
        **({'reference_calibration':saved_path(reference_calibration)} if reference_calibration else {}),
        "midi_steps": int(midi_steps), "bpm": bpm, "backing_lyrics": clean_lyrics(backing_lyrics, language=language),
        **({'backing_fill_from_lead': True} if backing_fill_from_lead else {}),
        **({'midi_quantize_grid': midi_quantize_grid, 'midi_quantize_mode': midi_quantize_mode,
            **({'midi_quantize_simplicity': midi_quantize_simplicity} if midi_quantize_mode == 'smart' else {})}
           if midi_quantize_grid != 'off' else {}),
        'auto_harmony_mode': auto_harmony_mode,
        'project_formats':projects,'svp_version':svp_version,'audio_formats':audios,'wav_bit_depth':wav_bit_depth,'export_pitch':bool(export_pitch),
        'project_export_enabled':bool(projects),'audio_export_enabled':bool(audios),
        **({'export_preferences':export_preferences} if export_preferences is not None else {}),
        'include_instrumental':bool(include_instrumental),'alignment_engine':alignment_engine,
        **({'expression_tier': tier_options['expression_tier']}
           if expression_tier is not None or not any(expression[key] for key in REFERENCE_FLAGS) else {}),
        'dynamics_strength':tier_options['dynamics_strength'],'expression_density':expression_density,
        **{key: expression[key] for key in REFERENCE_FLAGS},
        **{key: tier_options[key] for key in REFERENCE_DETAIL_DEFAULTS},
        'performance_style':performance_style,'style_strength':style_strength,'style_scope':style_scope,'style_pitch':style_pitch,'style_detail':style_detail,
        'prepare_only':prepare_only,
        'reference_mode':reference_mode,'subtitles_mode':subtitles_mode,
        **({'midi_backend':midi_backend} if midi_backend else {}),
        **({'lyric_reference':lyric_reference} if lyric_reference else {}),
        **({'roformer_device': roformer_device} if separator in ('roformer', 'roformer_onnx', 'duality', 'duality_karaoke') else {}),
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
        path = previous/'import-report.json'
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
    from vwa.preparation.artifact_cache import valid_receipt, receipt
    copied = {"steps": {}}
    for stage in ("metadata", "download", "audio"):
        prior_step = prior_steps.get(stage)
        if not isinstance(prior_step, dict) or prior_step.get("state") != "done":
            break
        files = list(requirements(stage, old, job=previous))
        if not all((previous / path).is_file() and (previous / path).stat().st_size > 0 for path in files):
            break
        if not valid_receipt(previous,old,stage,files,prior_step.get('receipt')):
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
            (job/'参考歌词.txt').write_text(new_request.get('lyrics',''),encoding='utf-8')
        copied['steps'][stage]['receipt'] = receipt(job,new_request,stage,requirements(stage, new_request, job=job))
    if ('audio' in copied['steps']
            and old.get('auto_harmony_mode', 'none') != new_request.get('auto_harmony_mode', 'none')):
        from vwa.preparation.artifact_cache import reuse_harmony_inputs
        reuse_harmony_inputs(previous, job, old, new_request, prior_steps, copied['steps'])
    if 'metadata' in copied['steps']:
        from vwa.delivery.cover_art import reuse_cached_cover
        reuse_cached_cover(previous, job)
    if not (new_request.get('prepare_only') and 'expression_tier' in new_request):
        from vwa.tuning.tuning_expression_helpers import inherit_expression
        inherit_expression(previous,job,new_request)
    save_preparation_status(job, copied)
    remember_job(job)
    return job


def get_view(bv, tools=None):
    from vwa.preparation.bilibili_session import fetch_view
    return fetch_view(bv, tools, headers=HEADERS, urlopen=direct_urlopen,
                      allow_system_proxy=None, sleeper=time.sleep)


from vwa.app.process_control import job_lock, run_process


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
    if request.get("source_kind") == "local":
        title = request["source_title"]
        atomic_json(job / "source-info.json", {"kind": "local", "bvid": None,
                    "title": title, "desc": "", "owner": {"name": ""},
                    **({'source_provenance': request['source_provenance'],
                        'local_audio_sha256': request['local_audio_sha256']}
                       if request.get('source_provenance') else {})})
        atomic_json(job / "upstream-info.json", [])
        (job / "发布简介草稿.txt").write_text(
            f"本家：待填写（本地音乐导入）\n歌曲：{title}\n原作者 / 虚拟歌手：待填写\nSTAFF：待填写", encoding="utf-8")
        (job / "参考歌词.txt").write_text(request["lyrics"], encoding="utf-8")
        (job / "歌词候选_需核对.txt").write_text("", encoding="utf-8")
        print(f"已准备本地音乐：{title}；本家与 STAFF 可在发布页手填。", flush=True)
        return
    data = get_view(request["bv"], request.get('tools', {}))
    candidate = singer_candidate(data.get('desc') or '', data.get('title') or '')
    if not candidate.startswith('[虚拟歌手待核对]'):
        data['singer_candidate'] = candidate
    atomic_json(job / "source-info.json", data)
    (job / "原视频简介.txt").write_text(data.get("desc", ""), encoding="utf-8")
    linked = [x for x in dict.fromkeys(BV_PATTERN.findall(data.get("desc", ""))) if x != request["bv"]]
    upstream = []
    # Keep one-hop citations as citations: do not silently change the input.
    for bv in linked[:5]:
        try:
            detail = get_view(bv, request.get('tools', {}))
            upstream.append(detail)
        except Exception as exc:
            upstream.append({"bvid": bv, "desc": "", "retrieval_error": str(exc)})
            print(f"来源 {bv} 的简介暂时读取失败，草稿中保留 BV 号。", flush=True)
    atomic_json(job / "upstream-info.json", upstream)
    description = [
        f"本家：{request['bv']}/@{data.get('owner', {}).get('name', '待填写')}/{singer_candidate(data.get('desc', ''), data.get('title', ''))}",
        f"本家视频：{data.get('title', '')}", request["url"],
        "", "本家简介及 STAFF（原文，发布前可编辑）：", data.get("desc", ""),
    ]
    for detail in upstream:
        description += ["", f"本家引用来源：{detail['bvid']}/@{detail.get('owner', {}).get('name', '待核对')}/{singer_candidate(detail.get('desc', ''), detail.get('title', ''))}",
                        f"https://www.bilibili.com/video/{detail['bvid']}/", detail.get("desc", "")]
    (job / "发布简介草稿.txt").write_text("\n".join(description), encoding="utf-8")
    # Only labeled lyric sections qualify as candidates. They are never
    # automatically submitted without review, and empty input means ASR.
    candidate = ""
    marker = re.search(r"(?m)^\s*(?:歌词|Lyrics)\s*[:：]\s*", data.get("desc", ""), re.I)
    if marker:
        remaining = data["desc"][marker.end():]
        candidate = re.split(r"\n\s*\n|\n\s*(?:STAFF|作词|作曲|编曲|调教|混音|曲绘|PV)\s*[:：]", remaining, maxsplit=1, flags=re.I)[0]
    (job / "歌词候选_需核对.txt").write_text(clean_lyrics(candidate), encoding="utf-8")
    (job / "参考歌词.txt").write_text(request["lyrics"], encoding="utf-8")
    print(f"已读取：{data['title']}，作者：{data['owner']['name']}。", flush=True)
    print("简介未标出歌词；使用本地自动识别。" if not request["lyrics"] and not candidate else "已保存参考歌词或歌词候选。", flush=True)


class BilibiliDownloadError(RuntimeError):
    """Bilibili CDN failure with safe, machine-readable recovery guidance."""

    def __init__(self, attempts, cause):
        message = (
            f'B站媒体下载失败：已尝试 {len(attempts)} 条官方或备用 CDN 路由。'
            '请先重试准备阶段；若仍失败，请取得同一视频的 WAV 音频后改用本地音频导入。')
        super().__init__(message)
        self.code = 'bilibili_download_failed'
        self.component = 'download'
        retryable = _download_error_is_retryable(cause)
        self.retryable = retryable
        self.remediation = [
            '重新运行准备任务；下载器会刷新播放链接并再次尝试官方和备用 CDN。',
            '若提示登录、会员或地区限制，请刷新 B站登录，并确认视频能在浏览器中直接播放。',
            '若网络持续失败，请将同一视频的 WAV 音频放入 allowed_asset_roots，再改用本地音频准备；可用 source_url 保留未经验证的来源声明。',
        ]
        self.details = {
            'attempted_routes': attempts,
            'fallback_exhausted': True,
            'next_action': 'retry_preparation',
            'local_import': {
                'supported': True,
                'instructions': [
                    '在“音乐来源”选择存在且非空的本地音频文件。',
                    '通过 source_url 保存调用方声明的原视频链接；系统不会自动验证音频同源。',
                ],
            },
            'last_error': _download_error_summary(cause),
        }


_URL_IN_ERROR = re.compile(r'https?://[^\s]+', re.I)
_SECRET_URL_FIELD = re.compile(r'(?i)\b(token|upsig|deadline|oi|os|sig)=([^&\s]+)')


def _download_error_summary(error):
    """Keep diagnostics useful without exposing signed CDN URLs or query secrets."""
    text = _URL_IN_ERROR.sub('<redacted-url>', str(error).strip())
    text = _SECRET_URL_FIELD.sub(r'\1=<redacted>', text)
    text = re.sub(r'\s+', ' ', text)
    return text[:320]


def _download_error_is_retryable(error):
    text = str(error).casefold()
    permanent = (
        'unsupported url', 'requested format is not available', 'video unavailable',
        'video does not exist', 'deleted video', 'private video', 'copyright',
    )
    return not any(marker in text for marker in permanent)


def _bilibili_cid(job, request):
    try:
        info = json.loads((job / 'source-info.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise RuntimeError('B站媒体元数据缺少视频分P信息。') from error
    page_number = 1
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.get('url') or '').query)
        raw_page = (query.get('p') or query.get('page') or [str(request.get('bilibili_page') or 1)])[-1]
        page_number = max(1, int(raw_page))
    except (TypeError, ValueError):
        page_number = 1
    pages = info.get('pages') if isinstance(info, dict) else None
    cid = info.get('cid') if isinstance(info, dict) else None
    if isinstance(pages, list) and 0 < page_number <= len(pages):
        page = pages[page_number - 1]
        if isinstance(page, dict):
            cid = page.get('cid') or cid
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        cid = 0
    if cid <= 0:
        raise RuntimeError('B站媒体元数据缺少有效的 cid。')
    try:
        bvid = extract_bv(request.get('bv') or request.get('url') or '')
    except ValueError as error:
        raise RuntimeError('B站媒体地址缺少有效的 BV 号。') from error
    return bvid, cid


def _bilibili_retry_media(downloader, job, request):
    """Fetch fresh playback URLs, including every backupUrl, through yt-dlp."""
    from yt_dlp.extractor.bilibili import BiliBiliIE
    bvid, cid = _bilibili_cid(job, request)
    extractor = BiliBiliIE(downloader)
    play_info = extractor._download_playinfo(
        bvid, cid, headers={'Referer': request.get('url') or 'https://www.bilibili.com/'},
        query={'try_look': 1}, fatal=False)
    if not isinstance(play_info, dict) or not (play_info.get('dash') or play_info.get('durl')):
        raise RuntimeError('B站播放接口没有返回可下载媒体。')
    formats = [fmt for fmt in extractor.extract_formats(play_info)
               if isinstance(fmt, dict) and (fmt.get('url') or fmt.get('fragments'))]
    if not formats:
        raise RuntimeError('B站播放接口没有返回可用格式。')
    return play_info, formats


def _download_urls(value):
    result = []
    pending = list(value) if isinstance(value, (list, tuple)) else [value]
    while pending:
        raw = pending.pop(0)
        if isinstance(raw, (list, tuple)):
            pending[:0] = raw
            continue
        if not isinstance(raw, str) or any(char in raw for char in '\r\n\x00'):
            continue
        url = 'https:' + raw if raw.startswith('//') else raw
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            continue
        if url not in result:
            result.append(url)
    return result


def _bilibili_mirror_variants(formats, play_info):
    """Return base and corresponding backupUrl variants without changing yt-dlp."""
    lookup = {}
    streams = []
    dash = play_info.get('dash') if isinstance(play_info, dict) else None
    if isinstance(dash, dict):
        for group in ('audio', 'video'):
            rows = dash.get(group)
            if isinstance(rows, list):
                streams.extend(row for row in rows if isinstance(row, dict))
    durl = play_info.get('durl') if isinstance(play_info, dict) else None
    if isinstance(durl, list):
        streams.extend(row for row in durl if isinstance(row, dict))
    for row in streams:
        urls = _download_urls([row.get('baseUrl'), row.get('base_url'), row.get('url'),
                               row.get('backupUrl'), row.get('backup_url'), row.get('backup_urls')])
        if not urls:
            continue
        for base in (row.get('baseUrl'), row.get('base_url'), row.get('url')):
            base_urls = _download_urls(base)
            if base_urls:
                lookup[base_urls[0]] = urls
    if not lookup:
        return [copy.deepcopy(formats)]
    route_count = 1
    for fmt in formats:
        route_count = max(route_count, len(lookup.get(fmt.get('url'), [])))
    variants, seen = [], set()
    for index in range(route_count):
        variant = []
        for fmt in formats:
            item = copy.deepcopy(fmt)
            candidates = lookup.get(fmt.get('url'), _download_urls(fmt.get('url')))
            if candidates:
                # Different streams may have different backup counts. Keep
                # the last available mirror instead of returning to a known
                # broken primary while trying another stream's later mirror.
                item['url'] = candidates[index] if index < len(candidates) else candidates[-1]
            fragments = item.get('fragments')
            if isinstance(fragments, list):
                for fragment in fragments:
                    if not isinstance(fragment, dict):
                        continue
                    fragment_candidates = lookup.get(fragment.get('url'), _download_urls(fragment.get('url')))
                    if fragment_candidates:
                        fragment['url'] = (fragment_candidates[index]
                                           if index < len(fragment_candidates) else fragment_candidates[-1])
            variant.append(item)
        signature = tuple((item.get('url'), tuple(fragment.get('url') for fragment in item.get('fragments') or []))
                          for item in variant)
        if signature not in seen:
            variants.append(variant)
            seen.add(signature)
    return variants


def _bilibili_route_info(info, request, formats):
    """Build a fresh yt-dlp video result for one verified URL/format route."""
    source_url = request.get('url') or f"https://www.bilibili.com/video/{request.get('bv')}/"
    headers = copy.deepcopy(info.get('http_headers') or {})
    headers.setdefault('Referer', source_url)
    result = {
        '_type': 'video',
        'id': info.get('id') or request.get('bv'),
        'display_id': info.get('display_id') or info.get('id') or request.get('bv'),
        'title': info.get('title'),
        'duration': info.get('duration'),
        'webpage_url': info.get('webpage_url') or source_url,
        'original_url': info.get('original_url') or source_url,
        'extractor': info.get('extractor') or 'BiliBili',
        'extractor_key': info.get('extractor_key') or 'BiliBili',
        'http_headers': headers,
        'formats': copy.deepcopy(formats),
    }
    return {key: value for key, value in result.items() if value is not None}


def _download_attempt(index, transport, formats=None, error=None):
    hosts = set()
    for fmt in formats or []:
        if isinstance(fmt, dict) and fmt.get('url'):
            host = urllib.parse.urlsplit(fmt['url']).hostname
            if host:
                hosts.add(host)
    row = {
        'route': 'baseUrl' if index == 0 else f'backupUrl[{index}]',
        'transport': transport,
        # These are candidates in the format set; yt-dlp may select only some.
        'candidate_servers': sorted(hosts),
        'result': 'failed' if error is not None else 'success',
    }
    if error is not None:
        row['error_type'] = type(error).__name__
        row['error'] = _download_error_summary(error)
    return row


def _bilibili_download_with_fallback(job, request, options, cookies, source, first_error):
    """Refresh Bilibili formats and retry base/backup CDNs without accepting bad output."""
    import yt_dlp
    from vwa.preparation.bilibili_session import configure_downloader
    attempts = [_download_attempt(0, 'standard', error=first_error)]
    source_url = request['url']
    metadata = None
    play_info = None
    formats = None
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            if cookies:
                configure_downloader(downloader, cookies)
            metadata = downloader.extract_info(source_url, download=False)
            if isinstance(metadata, dict) and metadata.get('_type') not in (None, 'video'):
                entries = metadata.get('entries') or []
                if len(entries) == 1 and isinstance(entries[0], dict):
                    metadata = entries[0]
            try:
                play_info, formats = _bilibili_retry_media(downloader, job, request)
            except InterruptedError:
                raise
            except Exception as error:
                attempts.append(_download_attempt(0, 'playback-refresh', error=error))
    except InterruptedError:
        raise
    except Exception as error:
        attempts.append(_download_attempt(0, 'metadata-refresh', error=error))
    if not isinstance(metadata, dict):
        metadata = {'id': request.get('bv'), 'title': request.get('bv'), 'http_headers': {}}
    if not formats:
        formats = [fmt for fmt in metadata.get('formats', []) if isinstance(fmt, dict)]
    if not formats:
        raise BilibiliDownloadError(attempts, first_error)
    variants = _bilibili_mirror_variants(formats, play_info or {})
    last_error = first_error
    for transport in ('standard', 'chunked'):
        for index, route_formats in enumerate(variants):
            cancelled(job)
            source.unlink(missing_ok=True)
            retry_options = dict(options)
            if transport == 'chunked':
                retry_options['http_chunk_size'] = 4 * 1024**2
                retry_options['http_headers'] = {'Connection': 'close'}
            try:
                with yt_dlp.YoutubeDL(retry_options) as downloader:
                    if cookies:
                        configure_downloader(downloader, cookies)
                    info = downloader.process_ie_result(
                        _bilibili_route_info(metadata, request, route_formats), download=True)
                if not source.is_file() or source.stat().st_size < 1024:
                    source.unlink(missing_ok=True)
                    raise RuntimeError('没有得到完整的 source.mp4。')
                attempts.append(_download_attempt(index, transport, route_formats))
                print(f'B站媒体已通过 {attempts[-1]["route"]}（{transport}）下载。', flush=True)
                return info, attempts
            except InterruptedError:
                raise
            except Exception as error:
                last_error = error
                attempts.append(_download_attempt(index, transport, route_formats, error))
    raise BilibiliDownloadError(attempts, last_error)


def download(job, request):
    if request.get("source_kind") == "local":
        import hashlib
        source = Path(native_path(app_path(request["source_audio"])))
        if not source.is_file():
            raise FileNotFoundError("本地音乐文件已移动，请重新选择文件。")
        target = Path(native_path(job / request["input_file"]))
        target.parent.mkdir(exist_ok=True)
        temporary = target.with_name(target.name + ".part")
        before = source.stat()
        digest = hashlib.sha256()
        try:
            for copy_attempt in range(2):
                digest = hashlib.sha256()
                with source.open("rb") as reader, temporary.open("wb") as writer:
                    for block in iter(lambda: reader.read(4 * 1024**2), b""):
                        cancelled(job)
                        digest.update(block)
                        writer.write(block)
                after = source.stat()
                if before.st_size == after.st_size and temporary.stat().st_size == before.st_size:
                    break
                if copy_attempt == 0:
                    before = after
                    time.sleep(0.1)
                    continue
                raise ValueError("音乐文件在导入时大小发生变化，请等待文件写入完成后重试。")
            if request.get('local_audio_sha256') and digest.hexdigest() != request['local_audio_sha256']:
                raise ValueError('本地音乐与计划摘要不一致，请重新生成准备计划。')
            temporary.replace(target)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        atomic_json(job / "import-report.json", {"kind": "local", "file": request["input_file"],
                    "bytes": before.st_size, "sha256": digest.hexdigest()})
        print("已保存本地音乐副本；原文件保持不变。", flush=True)
        return
    import yt_dlp
    from vwa.preparation.bilibili_session import (
        bilibili_proxy_policy,
        configure_downloader,
        download_cookies,
        task_options as download_options,
        verify_login,
    )
    settings = download_options(request.get('tools', {}))
    cookies = download_cookies(settings)
    if cookies:
        try:
            verify_login(cookies, settings['timeout'])
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            print(f"提示：B站登录状态校验遇到临时网络波动（{type(exc).__name__}），将继续使用已保存的登录信息尝试下载。", flush=True)
    source = job / 'video/source.mp4'
    report_path = job / 'download-report.json'
    if source.is_file():
        try:
            old = json.loads(report_path.read_text(encoding='utf-8'))
            if (old.get('sha256') == file_hash(source)
                    and bool(old.get('authenticated', False)) == settings['use_login']):
                print('原视频已校验，可以继续使用。',flush=True)
                return
        except (OSError,ValueError): pass
        # Called only for a new/interrupted/invalidated download stage. Detach a
        # stale final snapshot so yt-dlp cannot silently accept it with no-overwrite.
        source.unlink()
    last = [0.0]

    def progress(info):
        cancelled(job)
        now = time.monotonic()
        if info["status"] == "finished":
            print("一个媒体轨下载完成。", flush=True)
        elif now - last[0] > 5:
            last[0] = now
            total = info.get("total_bytes") or info.get("total_bytes_estimate") or 0
            current = info.get("downloaded_bytes", 0)
            from vwa.state.progress_state import publish
            speed = info.get('speed') or 0
            publish(job, 'download', '下载媒体轨', current, total, speed=speed,
                    downloaded=current, bytes_total=total, eta=info.get('eta'))
            print(f"下载进度：{current / 1048576:.1f} MB" + (f" / {total / 1048576:.1f} MB" if total else ""), flush=True)

    _allow_proxy, ytdlp_proxy = bilibili_proxy_policy(request.get('tools', {}))
    options = {
        "noplaylist": True, "cachedir": False, "quiet": True, "noprogress": True,
        "format": "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio/best[ext=mp4]/best",
        "outtmpl": str(job / "video/source.%(ext)s"),
        "merge_output_format": "mp4", "ffmpeg_location": resolve_tools(request["tools"])["ffmpeg"],
        "progress_hooks": [progress], "socket_timeout": settings['timeout'], "retries": settings['retries'],
        "fragment_retries": settings['retries'], "overwrites": False,
    }
    if ytdlp_proxy is not None:
        options["proxy"] = ytdlp_proxy
    (job / "video").mkdir(exist_ok=True)
    attempts = []
    used_fallback = False
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            if cookies:
                configure_downloader(downloader, cookies)
            info = downloader.extract_info(request["url"], download=True)
        attempts.append(_download_attempt(0, 'standard',
                                          info.get('requested_formats') or [info]))
    except InterruptedError:
        raise
    except Exception as first_error:
        print('官方 CDN 下载失败，正在刷新播放信息并切换备用 CDN。', flush=True)
        info, attempts = _bilibili_download_with_fallback(
            job, request, options, cookies, source, first_error)
        used_fallback = True
    selected = [{k: item.get(k) for k in ("format_id", "width", "height", "vcodec", "acodec", "abr")}
                for item in info.get("requested_formats", [info])]
    if not source.is_file() or source.stat().st_size < 1024:
        raise RuntimeError("没有得到完整的 source.mp4。")
    atomic_json(report_path, {"title": info.get("title"), "duration": info.get("duration"),
                             "formats": selected, 'sha256':file_hash(source),
                             'authenticated': bool(cookies), 'used_fallback': used_fallback,
                             'download_attempts': attempts})
    print("原视频下载完成。", flush=True)


def audio_and_cover(job, request):
    (job / "audio").mkdir(exist_ok=True)
    ffmpeg = resolve_tools(request["tools"])["ffmpeg"]
    local = request.get("source_kind") == "local"
    source = str(job / (request["input_file"] if local else "video/source.mp4"))
    # Earlier development jobs shared source WAVs via hard links. Detach
    # this job's old output before ffmpeg opens it for rewriting.
    (job / "audio/source.wav").unlink(missing_ok=True)
    run_process([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", source,
                 "-map", "0:a:0", "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_f32le",
                 str(job / "audio/source.wav")], job, "extract_audio")
    info = check_audio(job / "audio/source.wav")
    if local:
        atomic_json(job / "audio-info.json", {"sample_rate": info.samplerate, "samples": info.frames,
                    "duration": info.duration, "source_kind": "local", "cover_kind": None})
        print(f"已解码完整本地音乐：{info.duration:.3f} 秒，44100Hz 双声道浮点 WAV。", flush=True)
        return
    import http.client
    import ssl
    from vwa.delivery.cover_art import job_cover
    try:
        image, art = job_cover(job)
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, ssl.SSLError) as exc:
        # The full PCM is verified. Artwork is fetched independently at delivery.
        atomic_json(job / "audio-info.json", {"sample_rate": info.samplerate, "samples": info.frames,
                    "duration": info.duration, "cover_kind": "deferred"})
        print(f"原封面暂不可用（{type(exc).__name__}），已保留完整音频，继续准备。", flush=True)
        return
    if image.read_bytes().startswith(b"\xff\xd8\xff"):
        import shutil
        shutil.copy2(image, job / "cover.jpg")
    else:
        run_process([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(image),
                     "-frames:v", "1", "-q:v", "2", str(job / "cover.jpg")], job, "cover")
    atomic_json(job / "audio-info.json", {"sample_rate": info.samplerate, "samples": info.frames,
                                         "duration": info.duration, "cover_kind": "original", "cover_url": art["url"]})
    print(f"已提取完整音频：{info.duration:.3f} 秒；已保存本家原始封面。", flush=True)


def _read_sep_checkpoints(job):
    path = Path(job) / "separation-checkpoints.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _separation_diagnostics(job, request, report):
    from vwa.analysis.tempo_estimator import estimate_tempo
    from vwa.analysis.vocal_analyzer import analyze_dry_vocal_health
    from vwa.formats.music_timing import resolve_tempo

    audio = Path(job) / 'audio'
    source = next((audio / name for name in ('instrumental.wav', 'source.wav', 'vocals.wav')
                   if (audio / name).is_file()), None)
    if source is not None:
        estimate = estimate_tempo(source, cancel=lambda: cancelled(job))
        report['tempo_analysis'] = {**estimate, **resolve_tempo(request, estimated=estimate)}
    vocal_name = 'vocals.wav' if request.get('voice_mode', 'single') == 'single' else 'lead.wav'
    vocal = audio / vocal_name
    if vocal.is_file():
        report['dry_vocal_health'] = analyze_dry_vocal_health(vocal, cancel=lambda: cancelled(job))


def _run_model(job, function, *args, **kwargs):
    from vwa.app.compute_slot import inference_slot

    with inference_slot.acquire(check=lambda: cancelled(job)):
        return function(*args, **kwargs)


def separate(job, request, *, audition=False, raw_stage=None, plan=None):
    mode = request.get("voice_mode", "single")
    if plan is not None:
        mode = plan.mode
        request = dict(request, voice_mode=mode, partition_policy=plan.partition_policy,
                       single_separator=plan.single_separator, separation_flow=plan.separation_flow,
                       suppress_shared_notes=plan.suppress_shared_notes)
    if request.get("imported_stems"):
        import numpy as np
        import soundfile as sf
        from scipy.signal import resample_poly
        from math import gcd
        original = check_audio(job / "audio/source.wav")
        stem_warnings = []
        ffmpeg = None
        try:
            ffmpeg = resolve_tools(request.get("tools", {})).get("ffmpeg")
        except (OSError, ValueError, KeyError, TypeError):
            ffmpeg = None
        for name, source in request["imported_stems"].items():
            path = app_path(source)
            decoded_tmp = None
            target = job / 'audio' / (name + '.wav')
            pending = target.with_name(name + '.pending.wav')
            try:
                sf_info = None
                try:
                    sf_info = sf.info(str(path))
                except (sf.LibsndfileError, RuntimeError):
                    sf_info = None
                needs_ffmpeg = (sf_info is None or sf_info.channels > 2)
                read_path = path
                if needs_ffmpeg and ffmpeg and Path(ffmpeg).is_file():
                    decoded_tmp = target.with_name(name + '.decoded.wav')
                    run_process(
                        [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
                         "-map", "0:a:0", "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_f32le", str(decoded_tmp)],
                        job, f"decode_stem_{name}",
                    )
                    read_path = decoded_tmp
                    sf_info = sf.info(str(read_path))
                if sf_info is None or sf_info.frames <= 0 or sf_info.channels < 1 or sf_info.samplerate <= 0:
                    raise ValueError(f'导入音频格式无效：{path.name}')
                frames = round(sf_info.frames * 44100 / sf_info.samplerate)
                delta_sec = abs(frames - original.frames) / 44100.0
                if delta_sec > 2.0:
                    msg = (f"{name}（{path.name}）与原曲时长相差 {delta_sec:.2f} 秒，已自动裁剪/补零对齐到原曲长度。")
                    stem_warnings.append(msg)
                    print("提示：" + msg, flush=True)
                bad_samples = 0
                total_samples = 0
                if sf_info.samplerate == 44100 and sf_info.channels in (1, 2):
                    blocks = sf.blocks(str(read_path), blocksize=65536, dtype='float32', always_2d=True)
                else:
                    audio, sr = sf.read(str(read_path), dtype='float32', always_2d=True)
                    total_samples += audio.size
                    bad = int(np.count_nonzero(~np.isfinite(audio)))
                    if bad:
                        if bad / max(1, audio.size) >= 0.01:
                            raise ValueError('导入音频含有大量无效采样：' + path.name)
                        bad_samples += bad
                        audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
                    if audio.shape[1] > 2:
                        left = audio[:, 0::2].mean(axis=1)
                        right = audio[:, 1::2].mean(axis=1)
                        audio = np.stack([left, right], axis=1).astype('float32', copy=False)
                    if sr != 44100:
                        divisor = gcd(sr, 44100)
                        audio = resample_poly(audio, 44100 // divisor, sr // divisor, axis=0).astype('float32', copy=False)
                    blocks = iter((audio,))
                with sf.SoundFile(str(pending), 'w', samplerate=44100, channels=2, subtype='FLOAT') as output:
                    written = 0
                    for block in blocks:
                        cancelled(job)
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
                        output.write(np.zeros((original.frames - written, 2), dtype='float32'))
                if bad_samples:
                    if bad_samples / max(1, total_samples) >= 0.01:
                        raise ValueError('导入音频含有大量无效采样：' + path.name)
                    msg = f"{name}（{path.name}）含 {bad_samples} 个稀疏非有限采样，已自动清洗为 0。"
                    stem_warnings.append(msg)
                    print("提示：" + msg, flush=True)
                pending.replace(target)
            finally:
                pending.unlink(missing_ok=True)
                if decoded_tmp is not None:
                    decoded_tmp.unlink(missing_ok=True)
        from contextlib import ExitStack
        from vwa.analysis.voice_roles import imported_vocal_keys
        vocal_keys = imported_vocal_keys(request.get('imported_stems')) or (('lead',) if mode == 'single' else ('lead', 'backing'))
        pending = job / 'audio/vocals.pending.wav'
        try:
            with ExitStack() as stack:
                output = stack.enter_context(sf.SoundFile(str(pending), 'w', samplerate=44100, channels=2, subtype='FLOAT'))
                handles = [stack.enter_context(sf.SoundFile(str(job / 'audio' / f'{key}.wav')))
                           for key in vocal_keys if (job / 'audio' / f'{key}.wav').is_file()]
                if handles:
                    primary, others = handles[0], handles[1:]
                    for block in primary.blocks(blocksize=65536, dtype='float32', always_2d=True):
                        cancelled(job)
                        for extra_handle in others:
                            block += extra_handle.read(len(block), dtype='float32', always_2d=True)
                        output.write(block)
            pending.replace(job / 'audio/vocals.wav')
        finally:
            pending.unlink(missing_ok=True)
        report = {"method": "imported_stems", "sources": request["imported_stems"],
                  "samples": original.frames, "sample_rate": 44100, "timeline_offset_seconds": 0,
                  **({"warnings": stem_warnings} if stem_warnings else {})}
        _separation_diagnostics(job, request, report)
        atomic_json(job / "separation-report.json", report)
        print("已导入分轨，已完成长度对齐。", flush=True)
        return
    from vwa.preparation.mdx import separate as separate_mdx
    from vwa.preparation.separation_artifacts import (
        commit_stage_cache,
        load_stage_cache,
        normalize_partition_policy,
        pass1_signature,
        pass2_signature,
        partition_signature,
        publish_audio_files,
        resolve_suppress_shared_notes,
    )
    from vwa.app.vwa_io import resilient_tempdir
    import shutil

    config = resolve_tools(request["tools"])
    original = check_audio(job / "audio/source.wav")
    source_sha = file_hash(job / "audio/source.wav")
    checkpoints = _read_sep_checkpoints(job)
    separator_kind = request.get('single_separator') or mode
    stage_signatures: dict[str, str] = {}
    stage_root = Path(job) / "separation"
    stage_root.mkdir(parents=True, exist_ok=True)
    from vwa.preparation.separation_plan import build_separation_plan
    plan = plan or build_separation_plan(mode, request)
    if plan.candidate and not audition:
        raise ValueError('Candidate models require audition mode')
    is_dual_output = mode != 'single'

    computed = set()
    model_seconds = 0.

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

    pass1_dir: Path
    raw_vocals_path: Path
    raw_inst_path: Path
    raw_lead_path: Path | None = None
    raw_backing_path: Path | None = None

    if audition and raw_stage is not None:
        directory, report, reused, model_seconds = raw_stage(job, source_sha, original.frames)
        if not reused:
            computed.add('pass1')
        raw_vocals_path = directory / 'vocals.wav'
        raw_lead_path = directory / 'lead.wav'
        raw_backing_path = directory / 'backing.wav'
    elif plan.candidate:
        from vwa.preparation.roformer_onnx import separate_duality_3stem, separate_vocals
        from vwa.preparation.separation_artifacts import spec_stage_signature
        from vwa.preparation.separation_onnx import run_isolated_onnx_step

        source = job / 'audio/source.wav'
        device = request.get('roformer_device', 'auto')
        report = {}
        for step in plan.steps:
            cancelled(job)
            spec = step.spec
            files = tuple(name + '.wav' for name in step.output_stems)
            args = (spec, device)
            options = dict(input_kind=step.input_stem)
            function = run_isolated_onnx_step
            if spec.model_id == 'duality_kara2':
                function, args = separate_duality_3stem, (device,)
                options = {}
                signature = pass1_signature(source_sha, 'duality', request, config)
            elif spec.model_id == 'bs_roformer_karaoke_onnx':
                function, args = separate_vocals, (device,)
                signature = pass2_signature(file_hash(source), 'roformer_onnx', request, config)
            else:
                if not spec.model_path:
                    raise ValueError(f'Missing local model for {spec.model_id}')
                signature = spec_stage_signature(file_hash(source), spec, stage=step.stage)
            stage_signatures[step.stage] = signature
            cached = load_stage_cache(job, step.stage, signature, files, original.frames)
            if cached:
                directory, payload = cached
            else:
                with resilient_tempdir(stage_root, prefix=f'.work-{step.stage}-') as scratch:
                    payload = run_stage(job, function, source, Path(scratch), job, *args, **options)
                    directory, _ = commit_stage_cache(job, step.stage, signature, scratch, files, payload,
                                                       original.frames, check=lambda: cancelled(job))
                _record_transient_checkpoint(step.stage, signature, directory, files, payload)
            if step.stage == 'pass1':
                raw_vocals_path = source = directory / 'vocals.wav'
                report.update(payload)
            else:
                raw_lead_path = directory / 'lead.wav'
                raw_backing_path = directory / 'backing.wav'
                report['chorus'] = payload
        report.update(method=mode, maximum_model_depth=plan.maximum_model_depth,
                      model_invocations=plan.model_invocations)
    elif separator_kind in ('duality', 'duality_karaoke'):
        from vwa.preparation.roformer_onnx import separate_duality_3stem, run_pipeline_separation
        merge_single = (mode == 'single')
        duality_files = ("vocals.wav", "instrumental.wav") if merge_single else ("vocals.wav", "instrumental.wav", "lead.wav", "backing.wav")
        duality_sig = pass1_signature(source_sha, mode, request, config)
        stage_signatures["pass1"] = duality_sig
        cancelled(job)
        cached_p1 = load_stage_cache(job, "pass1", duality_sig, duality_files, original.frames)
        if cached_p1 is not None:
            pass1_dir, report = cached_p1
            print("已保留上一轮 Duality+KARA2 分离结果，跳过重复计算。", flush=True)
        else:
            with resilient_tempdir(stage_root, prefix=".work-pass1-") as scratch:
                work_dir = Path(scratch)
                report = run_stage(
                    job, separate_duality_3stem, job / "audio/source.wav", work_dir, job,
                    request.get('roformer_device', 'auto'), merge=merge_single,
                )
                pass1_dir, _ = commit_stage_cache(
                    job, "pass1", duality_sig, work_dir, duality_files, report, original.frames,
                    check=lambda: cancelled(job),
                )
            _record_transient_checkpoint("pass1", duality_sig, pass1_dir, duality_files, report)
        raw_vocals_path = pass1_dir / "vocals.wav"
        raw_inst_path = pass1_dir / "instrumental.wav"
        if not merge_single:
            raw_lead_path = pass1_dir / "lead.wav"
            raw_backing_path = pass1_dir / "backing.wav"
        cancelled(job)
        if mode == 'duality_karaoke':
            vocals_sha = file_hash(raw_vocals_path)
            p2_sig = pass2_signature(vocals_sha, 'roformer_onnx', request, config)
            stage_signatures["pass2"] = p2_sig
            pass2_files = ("lead.wav", "backing.wav")
            cached_p2 = load_stage_cache(job, "pass2", p2_sig, pass2_files, original.frames)
            if cached_p2 is not None:
                pass2_dir, saved_report = cached_p2
                report = saved_report or report
                print("已保留上一轮 BS-RoFormer 和声精修结果，跳过重复计算。", flush=True)
            else:
                with resilient_tempdir(stage_root, prefix=".work-pass2-") as scratch:
                    work_dir = Path(scratch)
                    run_stage(
                        job, run_pipeline_separation, 'roformer_onnx', job, request, report,
                        source_wav=raw_vocals_path, output_dir=work_dir, vocals_wav=raw_vocals_path,
                    )
                    report.update(method='duality_plus_bs_roformer_karaoke', maximum_model_depth=2, model_invocations=2)
                    pass2_dir, _ = commit_stage_cache(
                        job, "pass2", p2_sig, work_dir, pass2_files, report, original.frames,
                        check=lambda: cancelled(job),
                    )
                _record_transient_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, report)
            raw_lead_path = pass2_dir / "lead.wav"
            raw_backing_path = pass2_dir / "backing.wav"
    else:
        pass1_files = ("vocals.wav", "instrumental.wav")
        p1_sig = pass1_signature(source_sha, mode, request, config)
        stage_signatures["pass1"] = p1_sig
        cancelled(job)
        cached_p1 = load_stage_cache(job, "pass1", p1_sig, pass1_files, original.frames)
        if cached_p1 is not None:
            pass1_dir, report = cached_p1
            print("已保留上一轮人声 / 伴奏分离结果，跳过重复计算。", flush=True)
        else:
            with resilient_tempdir(stage_root, prefix=".work-pass1-") as scratch:
                work_dir = Path(scratch)
                report = run_stage(job, separate_mdx, job / "audio/source.wav", work_dir, config, job)
                pass1_dir, _ = commit_stage_cache(
                    job, "pass1", p1_sig, work_dir, pass1_files, report, original.frames,
                    check=lambda: cancelled(job),
                )
            _record_transient_checkpoint("pass1", p1_sig, pass1_dir, pass1_files, report)
        raw_vocals_path = pass1_dir / "vocals.wav"
        raw_inst_path = pass1_dir / "instrumental.wav"
        cancelled(job)
        vocals_sha = file_hash(raw_vocals_path)
        independent = (mode in ('roformer', 'roformer_onnx') and request.get('separation_flow', 'cascade') == 'independent')
        p2_input_sha = source_sha if independent else vocals_sha
        p2_sig = pass2_signature(p2_input_sha, mode, request, config)
        if mode == 'single' and request.get('single_separator'):
            stage_signatures["pass2"] = p2_sig
            pass2_files = ("vocals.wav",)
            cached_p2 = load_stage_cache(job, "pass2", p2_sig, pass2_files, original.frames)
            if cached_p2 is not None:
                pass2_dir, report = cached_p2
                print("已保留上一轮人声精修结果，跳过重复计算。", flush=True)
            else:
                from vwa.preparation.roformer_onnx import run_pipeline_separation
                with resilient_tempdir(stage_root, prefix=".work-pass2-") as scratch:
                    work_dir = Path(scratch)
                    run_stage(
                        job, run_pipeline_separation, request['single_separator'], job, request, report,
                        merge=True, source_wav=raw_vocals_path, output_dir=work_dir, vocals_wav=raw_vocals_path,
                    )
                    pass2_dir, _ = commit_stage_cache(
                        job, "pass2", p2_sig, work_dir, pass2_files, report, original.frames,
                        check=lambda: cancelled(job),
                    )
                _record_transient_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, report)
            raw_vocals_path = pass2_dir / "vocals.wav"
        elif mode == "dual":
            stage_signatures["pass2"] = p2_sig
            pass2_files = ("lead.wav", "backing.wav")
            cached_p2 = load_stage_cache(job, "pass2", p2_sig, pass2_files, original.frames)
            if cached_p2 is not None:
                pass2_dir, saved_p2 = cached_p2
                if "chorus" in saved_p2:
                    report["chorus"] = copy.deepcopy(saved_p2["chorus"])
                print("已保留上一轮主唱 / 和声分离结果，跳过重复计算。", flush=True)
            else:
                mdx_pass2_cfg = dict(config)
                mdx_pass2_cfg["mdx_model"] = str(resolve_component_path(config["chorus_model"]))
                mdx_pass2_cfg["mdx_metadata"] = str(resolve_component_path(config["chorus_metadata"]))
                print("进一步拆分主唱与和声（Karaoke 2）……", flush=True)
                with resilient_tempdir(stage_root, prefix=".work-pass2-") as scratch:
                    work_dir = Path(scratch)
                    report["chorus"] = run_stage(
                        job, separate_mdx, raw_vocals_path, work_dir, mdx_pass2_cfg,
                        job, output_names=("lead.wav", "backing.wav"),
                    )
                    pass2_dir, _ = commit_stage_cache(
                        job, "pass2", p2_sig, work_dir, pass2_files, {"chorus": report["chorus"]},
                        original.frames, check=lambda: cancelled(job),
                    )
                _record_transient_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, {"chorus": report["chorus"]})
            raw_lead_path = pass2_dir / "lead.wav"
            raw_backing_path = pass2_dir / "backing.wav"
        elif mode in ('roformer', 'roformer_onnx'):
            stage_signatures["pass2"] = p2_sig
            pass2_files = ("lead.wav", "backing.wav")
            cached_p2 = load_stage_cache(job, "pass2", p2_sig, pass2_files, original.frames)
            if cached_p2 is not None:
                pass2_dir, report = cached_p2
                print("已保留上一轮主唱 / 和声分离结果，跳过重复计算。", flush=True)
            else:
                from vwa.preparation.roformer_onnx import run_pipeline_separation
                with resilient_tempdir(stage_root, prefix=".work-pass2-") as scratch:
                    work_dir = Path(scratch)
                    p2_src = (job / "audio/source.wav") if independent else raw_vocals_path
                    run_stage(
                        job, run_pipeline_separation, mode, job, request, report,
                        source_wav=p2_src, output_dir=work_dir, vocals_wav=raw_vocals_path,
                    )
                    pass2_dir, _ = commit_stage_cache(
                        job, "pass2", p2_sig, work_dir, pass2_files, report, original.frames,
                        check=lambda: cancelled(job),
                    )
                _record_transient_checkpoint("pass2", p2_sig, pass2_dir, pass2_files, report)
            raw_lead_path = pass2_dir / "lead.wav"
            raw_backing_path = pass2_dir / "backing.wav"
    cancelled(job)

    final_lead_path = raw_lead_path
    final_backing_path = raw_backing_path
    policy = normalize_partition_policy(request.get('partition_policy'))
    suppress_midi = resolve_suppress_shared_notes(request)
    if is_dual_output:
        from vwa.tuning.vocal_partition import repair, validate_raw_partition
        from vwa.state.progress_state import publish

        voc_sha = file_hash(raw_vocals_path)
        lead_sha = file_hash(raw_lead_path)
        back_sha = file_hash(raw_backing_path)
        collect_intervals = (policy == 'raw' and suppress_midi)
        part_sig = partition_signature(voc_sha, lead_sha, back_sha, policy, collect_intervals=collect_intervals)
        stage_signatures["partition"] = part_sig
        part_files = ("lead.wav", "backing.wav")
        cached_part = load_stage_cache(job, "partition", part_sig, part_files, original.frames)
        if cached_part is not None:
            part_dir, part_report = cached_part
            report['partition'] = part_report
            print('已保留上一轮声部后处理结果，跳过重复计算。', flush=True)
        else:
            with resilient_tempdir(stage_root, prefix=".work-partition-") as scratch:
                scratch_path = Path(scratch)
                in_dir = scratch_path / "in"
                out_dir = scratch_path / "out"
                in_dir.mkdir()
                out_dir.mkdir()
                shutil.copy2(raw_vocals_path, in_dir / "vocals.wav")
                shutil.copy2(raw_lead_path, in_dir / "lead.wav")
                shutil.copy2(raw_backing_path, in_dir / "backing.wav")
                if policy in ('repair', 'limited'):
                    scale = 0.5 if policy == 'limited' else 1.0
                    print('检查主唱与和声中的重复成分……', flush=True)
                    part_report = repair(
                        in_dir, job,
                        output_directory=out_dir,
                        transfer_scale=scale,
                        policy=policy,
                        progress=lambda done, total: publish(job, 'separation', '检查声部串音', done, total),
                    )
                    # Support unit tests that mock vocal_partition.repair without writing WAV files.
                    for stem_name in part_files:
                        if not (out_dir / stem_name).is_file():
                            shutil.copy2(in_dir / stem_name, out_dir / stem_name)
                    print('声部检查完成：已保留时间轴和总人声。', flush=True)
                else:
                    print('校验原始分离声部完整性（保持模型原始输出）……', flush=True)
                    part_report = validate_raw_partition(
                        in_dir, job,
                        policy=policy,
                        detect_intervals=collect_intervals,
                        progress=lambda done, total: publish(job, 'separation', '校验分离声部', done, total),
                    )
                    shutil.copy2(in_dir / "lead.wav", out_dir / "lead.wav")
                    shutil.copy2(in_dir / "backing.wav", out_dir / "backing.wav")
                part_dir, _ = commit_stage_cache(
                    job, "partition", part_sig, out_dir, part_files, part_report, original.frames,
                    check=lambda: cancelled(job),
                )
            report['partition'] = part_report
        final_lead_path = part_dir / "lead.wav"
        final_backing_path = part_dir / "backing.wav"
        report['partition_policy'] = policy
        report['suppress_shared_notes'] = suppress_midi

    if audition:
        # Keep the immutable padded stems. Auditions never publish into a song.
        (Path(job) / "separation-checkpoints.json").unlink(missing_ok=True)
        paths = dict(vocals=raw_vocals_path, raw_lead=raw_lead_path, raw_backing=raw_backing_path,
                     lead=final_lead_path, backing=final_backing_path)
        return paths, report, computed, model_seconds

    final_map = {"vocals.wav": raw_vocals_path, "instrumental.wav": raw_inst_path}
    if is_dual_output and final_lead_path is not None and final_backing_path is not None:
        final_map["lead.wav"] = final_lead_path
        final_map["backing.wav"] = final_backing_path
    publish_audio_files(final_map, job / "audio", check=lambda: cancelled(job))
    report['stage_signatures'] = stage_signatures

    for name in final_map:
        if check_audio(job / "audio" / name).frames != original.frames:
            raise RuntimeError("分离输出长度与原音频不一致。")
    _separation_diagnostics(job, request, report)
    from vwa.preparation import dereverb_analysis
    try:
        report['analysis_dereverb'] = _run_model(job, dereverb_analysis.maybe_prepare_analysis_vocal, job, request, report)
    except (InterruptedError, PausedError):
        raise
    except Exception as exc:
        print(f'提示：可选去混响（FoxJoy）失败（{exc}），已降级使用原始交付人声继续后续步骤。', flush=True)
        report['analysis_dereverb'] = {'status': 'skipped', 'reason': 'dereverb_failed', 'error': str(exc)[:400]}
    atomic_json(job / "separation-report.json", report)
    (Path(job) / "separation-checkpoints.json").unlink(missing_ok=True)
    print("人声、伴奏验证通过，采样数与原音频一致。", flush=True)


_NATIVE_CRASH_EXIT_CODES = frozenset({
    3221225477,   # 0xC0000005 STATUS_ACCESS_VIOLATION (unsigned)
    -1073741819,  # 0xC0000005 STATUS_ACCESS_VIOLATION (signed)
    3221226505,   # 0xC0000409 STATUS_STACK_BUFFER_OVERRUN (unsigned)
    -1073740791,  # 0xC0000409 STATUS_STACK_BUFFER_OVERRUN (signed)
})


def _native_crash_exit_code(error):
    match = re.search(r'失败（退出码\s*(-?\d+)）', str(error))
    if not match:
        return None
    code = int(match.group(1))
    return code if code in _NATIVE_CRASH_EXIT_CODES else None


def _worker_gpu_fault_reason(job, label, error):
    code = _native_crash_exit_code(error)
    if code is not None:
        return f"退出码 {code} / 0x{code & 0xFFFFFFFF:08X}"
    log_path = Path(job) / f"{label}.log"
    if not log_path.is_file():
        return None
    try:
        with log_path.open('rb') as stream:
            stream.seek(max(0, log_path.stat().st_size - 16000))
            tail = stream.read().decode('utf-8', errors='replace')
    except OSError:
        return None
    from vwa.app.error_recovery import _log_cause, explain
    cause = _log_cause(tail)
    if not cause:
        return None
    classified = explain(cause, stage='midi')
    if classified.get('action') == 'cpu':
        return cause[:200]
    return None


def _run_midi_worker(argv, job, label, midi_device):
    try:
        _run_model(job, run_process, argv, job, label, cooperative=True)
    except RuntimeError as error:
        if str(midi_device or '').strip().lower() == 'cpu' or cancellation_requested(job):
            raise
        reason = _worker_gpu_fault_reason(job, label, error)
        if not reason:
            raise
        print(f"检测到 GPU 推理进程异常退出（{reason}），自动切换 CPU 重试当前声部……", flush=True)
        _run_model(job, run_process, [*argv, '--device', 'cpu'], job, label + '_cpu', cooperative=True)


def _stem_levels(path, cancel):
    """Measure active RMS and sustained activity in 20 ms stereo-safe windows."""
    import numpy as np
    import soundfile as sf

    powers = []
    with sf.SoundFile(str(path)) as stream:
        hop = max(1, round(stream.samplerate * .02))
        for block in stream.blocks(blocksize=hop * 500, always_2d=True):
            cancel()
            if not np.isfinite(block).all():
                raise ValueError('Non-finite stem samples')
            samples = np.mean(block**2, axis=1)
            powers.extend(np.add.reduceat(samples, np.arange(0, len(samples), hop)) / hop)
    if not powers:
        raise ValueError('Empty stem')
    powers = np.asarray(powers)
    active = powers[powers >= powers.max() * .001]
    level = 10 * np.log10(max(1e-12, float(active.mean())))
    edges = np.flatnonzero(np.diff(np.r_[False, powers > 10**(-48 / 10), False]))
    sustained = bool(np.any(edges[1::2] - edges[::2] >= 15))
    return level, sustained


def _silent_backing(job):
    backing = job / 'audio/backing.wav'
    lead = job / 'audio/lead.wav'
    if not backing.is_file():
        return False
    level, sustained = _stem_levels(backing, lambda: cancelled(job))
    if level < -50:
        return True
    if sustained or not lead.is_file():
        return False
    lead_level, _ = _stem_levels(lead, lambda: cancelled(job))
    return lead_level - level > 30


def midi(job, request):
    config = resolve_tools(request["tools"])
    midi_device = str(config.get('midi_device', 'dml') or 'dml').strip().lower()
    if request.get("voice_mode", "single") == "single":
        _run_midi_worker([config["python"], "-B", "-u", str(ROOT / 'src/vwa/formats/midi_bridge.py'), str(job)],
                         job, "midi", midi_device)
        return
    from vwa.formats.project_io import voices_for
    from vwa.analysis.voice_roles import classify_voice_roles, default_voice_title
    voices = list(voices_for(request))
    pending = []
    skip_backing = False
    for voice in voices:
        cancelled(job)
        if completed_voice(job, request, voice):
            from vwa.state.task_contract import index_voice
            index_voice(job, voice, replace=True)
            print(f"已完成，跳过 {voice} 的提取。", flush=True)
            continue
        if voice == 'backing' and _silent_backing(job):
            skip_backing = True
        else:
            pending.append(voice)
    # Under DirectML/GPU, keeping 10+ ONNX sessions resident across lead and
    # backing in one process can trigger native 0xC0000005 access violations
    # on 8 GiB laptops. Isolate GPU voices into separate workers; reuse only on CPU.
    reuse = (midi_device == 'cpu')
    if pending and reuse:
        _run_midi_worker([config['python'], '-B', '-u', str(ROOT / 'src/vwa/formats/midi_bridge.py'), str(job), '--voices', *pending],
                         job, 'midi_voices', midi_device)
    for voice in ([] if reuse else pending):
        from vwa.state.progress_state import publish
        stage_label = '主唱' if voice == 'lead' else ('和声' if voice == 'backing' else default_voice_title(voice))
        publish(job, 'midi', stage_label + ' · 准备模型')
        _run_midi_worker([config["python"], "-B", "-u", str(ROOT / 'src/vwa/formats/midi_bridge.py'), str(job), voice],
                         job, "midi_" + voice, midi_device)
    if skip_backing:
        # Publish through the normal worker to preserve edited files, native USTX and signatures.
        _run_midi_worker([config['python'], '-B', '-u', str(ROOT / 'src/vwa/formats/midi_bridge.py'),
                          str(job), '--silent-backing'], job, 'midi_backing', midi_device)
    from vwa.formats.midi_io import merge_voices, review_midi_notes
    try:
        previous_merge = json.loads((job/'midi/report.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):
        previous_merge = {}
    from vwa.formats.music_timing import effective_bpm
    try:
        separation = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        separation = {}
    voice_notes = {}
    for voice in voices:
        mid_path = job / "midi" / voice / f"{voice}.mid"
        try:
            voice_notes[voice] = review_midi_notes(mid_path) if mid_path.is_file() else []
        except (OSError, ValueError):
            voice_notes[voice] = []
    voice_roles = classify_voice_roles(voice_notes, lead_hint='lead')
    stem_labels = request.get('imported_stem_labels') if isinstance(request.get('imported_stem_labels'), dict) else {}
    merge_inputs = [
        (default_voice_title(voice, labels=stem_labels, roles=voice_roles.get('tracks')),
         job / "midi" / voice / f"{voice}.mid")
        for voice in voices
    ]
    report = merge_voices(merge_inputs, job / "midi/voices.mid",
                          job=job, expected_sha256=previous_merge.get('merged_sha256'),
                          bpm=effective_bpm({**request, 'tempo_analysis': separation.get('tempo_analysis')}))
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
            expected_sha256=previous_merge.get('merged_ustx_sha256'),
        )
        if merged_ustx:
            report["merged_ustx_sha256"] = merged_ustx["sha256"]
    report.update({key: separation[key] for key in ('tempo_analysis', 'dry_vocal_health') if key in separation})
    report["voices"] = {voice: json.loads((job / "midi" / voice / "report.json").read_text(encoding="utf-8"))
                         for voice in voices}
    if report['voices'].get('backing', {}).get('backing_status') == 'silent_skipped':
        report['backing_status'] = 'silent_skipped'
    report["voice_roles"] = voice_roles
    report["merged_sha256"] = file_hash(job / "midi/voices.mid")
    from vwa.formats.midi_io import merge_voice_review_items, write_review_csv
    items, truncated = merge_voice_review_items(report['voices'], limit=60)
    categories = {}
    for item in items:
        category = item.get('category', 'legacy')
        categories[category] = categories.get(category, 0) + 1
    high = sum(item.get('tier', 'high') == 'high' for item in items)
    report['phrases'] = [p for details in report['voices'].values() for p in details.get('phrases', ())]
    report['review_items'] = items
    report['review_summary'] = {'total': len(items), 'high_count': high,
        'secondary_count': len(items) - high, 'by_category': categories,
        'auto_cleanable_ghost_count': sum(item.get('category') == 'ghost_note' and
            item.get('suggested_action', {}).get('high_confidence', False) for item in items),
        'truncated': truncated}
    write_review_csv(job / 'midi/需要核对的音符.csv', items)
    atomic_json(job / "midi/report.json", report)
    print(f"已合并多轨 MIDI：voices.mid（{' / '.join(title for title, _ in merge_inputs)}）。", flush=True)


def ensure_merged_review_ustx(job, *, index=True):
    """Lazily synthesize midi/voices.ustx for legacy dual-track jobs created before PM-048."""
    from vwa.analysis.voice_roles import default_voice_title, imported_vocal_keys
    from vwa.formats.ustx_adapter import merge_voice_ustx
    from vwa.state import task_contract

    root = Path(job).resolve()
    target = root / 'midi/voices.ustx'
    if target.is_file():
        return target
    req_path = root / 'request.json'
    if not req_path.is_file():
        return None
    try:
        request = json.loads(req_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(request, dict) or request.get('voice_mode', 'single') == 'single':
        return None
    stems = request.get('imported_stems')
    voices = (imported_vocal_keys(stems) if stems else None) or ('lead', 'backing')
    if len(voices) < 2:
        return None
    ustx_paths = [(voice, root / 'midi' / voice / f'{voice}.ustx') for voice in voices]
    if not all(path.is_file() for _, path in ustx_paths):
        return None
    report_path = root / 'midi/report.json'
    try:
        report = json.loads(report_path.read_text(encoding='utf-8')) if report_path.is_file() else {}
    except (OSError, ValueError):
        report = {}
    roles = (report.get('voice_roles') or {}).get('tracks') if isinstance(report, dict) else None
    stem_labels = request.get('imported_stem_labels') if isinstance(request.get('imported_stem_labels'), dict) else {}
    inputs = [(default_voice_title(voice, labels=stem_labels, roles=roles), path) for voice, path in ustx_paths]
    merged = merge_voice_ustx(inputs, target, job=root, expected_sha256=report.get('merged_ustx_sha256'))
    if not merged:
        return None
    if isinstance(report, dict):
        report['merged_ustx_sha256'] = merged['sha256']
        atomic_json(report_path, report)
    if index:
        existing_files = [name for name in ('midi/voices.ustx', 'midi/report.json') if (root / name).is_file()]
        task_contract.index_stage(root, 'midi', existing_files, replace=True)
    return target


def subtitles(job, request):
    from vwa.formats.lyrics_io import export_job
    export_job(job, request)


def exports(job, request):
    if request.get('injection'):
        from vwa.preparation.score_vocal_injection import inject_prepared_vocals
        from vwa.state.progress_state import publish
        return inject_prepared_vocals(job, request, cancel=lambda: cancelled(job),
                                       progress=lambda message: publish(job, 'exports', message))
    run_process(
        [resolve_tools(request['tools'])['python'], '-B', '-u', str(ROOT / 'src/vwa/formats/project_exports.py'), '--job', str(job)],
        job, 'exports', cooperative=True,
    )


STEPS = [("metadata", "抓取简介与来源", prepare_metadata), ("download", "下载原视频", download),
         ("audio", "提取原音频和封面", audio_and_cover), ("separation", "分离人声和伴奏", separate),
         ("midi", "生成 MIDI", midi), ('subtitles', '导出字幕', subtitles), ('exports','导出工程与音频',exports)]
from vwa.state.task_contract import requirements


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
    source=job/'video/source.mp4'
    from vwa.preparation.artifact_cache import valid_receipt
    try:
        state=read_preparation_status(job)
        step=state.get('steps',{}).get('download',{})
        if (step.get('state')=='done' and source.is_file() and source.stat().st_size>=1024
                and valid_receipt(job,request,'download',requirements('download',request),step.get('receipt'))):
            return source
    except (OSError,ValueError):pass
    run(job, until='download')
    return source


def planned_steps(request, until=None):
    """Resolve one ordered stage plan for CLI, resume and publication calls."""
    from vwa.preparation.workflow import validate_graph
    if until is not None and until not in {item[0] for item in STEPS}:
        raise ValueError('未知的结束阶段：'+str(until)+'。可选阶段：'+', '.join(item[0] for item in STEPS))
    target = validate_graph(request['workflow_graph']) if 'workflow_graph' in request else 'midi'
    formats = request.get('audio_formats', ['wav'])
    wants_exports = (bool(request.get('project_formats')) and target != 'separation'
                     or any(fmt != 'wav' for fmt in formats)
                     or 'wav' in formats and request.get('wav_bit_depth', 'float32') != 'float32')
    enabled={'metadata','download','audio','separation'}
    if target!='separation' or until in ('midi','subtitles'):
        enabled.add('midi')
    if target=='subtitles' or until=='subtitles':
        enabled.add('subtitles')
    if request.get('injection'):
        enabled.difference_update(('midi', 'subtitles'))
        wants_exports = True
    if wants_exports:
        enabled.add('exports')
    steps=[item for item in STEPS if item[0] in enabled]
    if wants_exports:
        target='exports'
    until = until or target
    if until not in enabled:
        raise ValueError('当前工作流未启用 '+until+' 阶段，请检查处理步骤和导出格式。')
    steps = steps[:[item[0] for item in steps].index(until) + 1]
    return steps, target, until


def _run(job, until):
    job = Path(job).resolve()
    from vwa.state.task_contract import (
        read as read_contract, begin_stage, index_stage, fail_stage, reconcile, record_skipped_style_profile,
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
    enabled = {item[0] for item in steps}
    config = resolve_tools(request["tools"])
    keys = (['python', 'ffmpeg'] if enabled - {'metadata'} else []) + (['vocal2midi'] if 'midi' in enabled else [])
    from vwa.preparation.preparation_capabilities import separation_uses_mdx
    needs_mdx_vocals, needs_mdx_karaoke = separation_uses_mdx(request, enabled)
    if needs_mdx_vocals:
        keys += ["mdx_model", "mdx_metadata"]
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
        from vwa.preparation.artifact_cache import valid_receipt, receipt
        cached_stages = {'metadata', 'download', 'audio', 'separation', 'subtitles'}
        if request.get('injection'):
            cached_stages.add('exports')

        def _stage_intact(key):
            completed = status["steps"].get(key, {}).get("state") == "done"
            if not completed:
                return False
            intact = all((job / x).is_file() and (job / x).stat().st_size > 0 for x in requirements(key, request, job=job))
            if key in cached_stages and intact:
                intact = valid_receipt(job, request, key, requirements(key, request, job=job),
                                       status['steps'].get(key, {}).get('receipt'))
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
        if 'separation' in active_stages and separator == 'roformer':
            from vwa.app.optional_components import require_ready
            require_ready()
        elif 'separation' in active_stages and separator == 'roformer_onnx':
            from vwa.preparation.roformer_onnx_component import require_ready as require_onnx_ready
            require_onnx_ready()
        elif 'separation' in active_stages and separator == 'duality':
            from vwa.preparation.roformer_onnx_component import duality_require_ready
            duality_require_ready()
        elif 'separation' in active_stages and separator == 'duality_karaoke':
            from vwa.preparation.roformer_onnx_component import duality_require_ready, require_ready as require_onnx_ready
            duality_require_ready()
            require_onnx_ready()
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
    from vwa.tuning.style_presets import PRESETS
    parser = argparse.ArgumentParser(description="BV / 本地音乐 → 分离 → Vocal2Midi")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", help="BV 号或 B站链接")
    inputs.add_argument("--audio-file", help="直接导入本地音乐")
    inputs.add_argument("--job", help="继续已有任务")
    parser.add_argument("--language", choices=LANGUAGES, default="zh")
    parser.add_argument("--lyrics-file")
    parser.add_argument("--notes-only", action="store_true")
    parser.add_argument('--output-dir', help='Parent directory for a new task; defaults to the application jobs folder')
    parser.add_argument('--zh-lyric-mode', choices=('hanzi', 'pinyin'), default='hanzi')
    parser.add_argument('--yue-lyric-mode', choices=('hanzi', 'jyutping'), default='hanzi')
    parser.add_argument('--ja-lyric-mode', choices=('romaji', 'kana'), default='romaji')
    parser.add_argument("--voice-mode", choices=("single", "dual", "import", "roformer", "roformer_onnx", "duality", "duality_karaoke"), default="dual")
    parser.add_argument('--roformer-device', choices=('auto', 'cpu', 'cuda', 'webgpu'), default='auto')
    parser.add_argument('--separation-flow', choices=('cascade','independent'), default='cascade')
    parser.add_argument('--calibration-profile', type=Path, help='可选的声库试音校准配置')
    parser.add_argument("--lead-wav")
    parser.add_argument("--backing-wav")
    parser.add_argument("--instrumental-wav")
    parser.add_argument("--midi-steps", type=int, choices=(8, 16, 32), default=16)
    parser.add_argument('--bpm', type=float, help='Constant export tempo, 20–400 BPM; omitted: 120 BPM time reference')
    parser.add_argument('--midi-backend',choices=(DEFAULT_MIDI_BACKEND,),default=DEFAULT_MIDI_BACKEND)
    from vwa.formats.project_io import PROJECT_FORMATS
    parser.add_argument('--project-formats',nargs='+',choices=PROJECT_FORMATS,default=[])
    audio_export = parser.add_mutually_exclusive_group()
    audio_export.add_argument('--audio-formats',nargs='+',choices=('wav','flac','mp3','ogg'),default=['wav'])
    audio_export.add_argument('--no-audio-export',action='store_true',help='Keep internal WAV stems without selecting audio exports')
    parser.add_argument('--no-pitch-curve', action='store_true')
    parser.add_argument('--no-stabilize-pitch-intonation', dest='stabilize_pitch_intonation', action='store_false')
    parser.add_argument('--reference-phoneme-timing', action='store_true')
    parser.add_argument('--reference-mouth-opening', action='store_true')
    parser.add_argument('--reference-auto-breath', action='store_true')
    from vwa.preparation.workflow import EXPRESSION_TIERS, WAV_BIT_DEPTHS
    parser.add_argument('--wav-bit-depth', choices=WAV_BIT_DEPTHS, default='float32')
    parser.add_argument('--expression-tier', choices=EXPRESSION_TIERS)
    parser.add_argument('--reference-dynamics', action='store_true', help='Transfer reference dynamics to SVP loudness (experimental)')
    parser.add_argument('--dynamics-strength', type=float, default=.6, help='Reference dynamics amount, from 0 to 1')
    parser.add_argument('--expression-density', choices=('editable','original','dense'), default='editable', help='SVP expression sampling; dense preserves the original linear contour at 5 ms')
    parser.add_argument('--performance-style',choices=tuple(PRESETS),default='none',help='Independent experimental SVP style candidate')
    parser.add_argument('--style-strength',type=float,default=.6)
    parser.add_argument('--style-scope',choices=('lead','all_vocals'),default='lead')
    parser.add_argument('--style-pitch',action='store_true',help='Optional structural pitch style gestures')
    parser.add_argument('--style-detail',type=json.loads,help='JSON phase multipliers for a style candidate')
    parser.add_argument('--prepare-only',action='store_true',help='Prepare score/projects; tune in the independent tuning workflow')
    parser.add_argument('--reference-tension', action='store_true', help='Add relative SVP tension (experimental; WORLD component required)')
    parser.add_argument('--reference-breathiness', action='store_true', help='Add relative SVP breathiness (experimental)')
    parser.add_argument('--reference-voicing', action='store_true', help='Add relative SVP voicing (experimental)')
    parser.add_argument('--netease-song',help='NetEase song ID or URL for reference lyrics')
    parser.add_argument("--until", choices=[x[0] for x in STEPS])
    parser.add_argument("--cancel-token", help=argparse.SUPPRESS)
    parser.add_argument("--retry-cpu", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.cancel_token:
        if not args.job or not re.fullmatch(r'[a-f0-9]{32}', args.cancel_token):
            parser.error('invalid preparation cancellation token')
        os.environ['VWA_RUN_CANCEL_TOKEN'] = args.cancel_token
    if args.retry_cpu and not args.job:
        parser.error('--retry-cpu requires --job')
    try:
        if args.job:
            job = Path(args.job)
        else:
            reference=None
            if args.netease_song:
                from vwa.preparation.lyrics_sources import fetch
                reference=fetch(args.netease_song)
            elif args.lyrics_file:
                from vwa.preparation.lyrics_sources import from_file
                reference=from_file(args.lyrics_file)
            lyrics=reference.display_text if reference else ''
            job = create_job(args.source or "", lyrics, args.language, not args.notes_only,
                             voice_mode=args.voice_mode, midi_steps=args.midi_steps, bpm=args.bpm,
                             roformer_device=args.roformer_device,
                             separation_flow=args.separation_flow,reference_calibration=args.calibration_profile,
                             zh_lyric_mode=args.zh_lyric_mode,
                             yue_lyric_mode=args.yue_lyric_mode,
                             ja_lyric_mode=args.ja_lyric_mode,
                             parent=args.output_dir,
                             local_music=args.audio_file,
                             midi_backend=args.midi_backend,project_formats=args.project_formats,
                             wav_bit_depth=args.wav_bit_depth,
                             audio_formats=[] if args.no_audio_export else args.audio_formats,
                             export_pitch=not args.no_pitch_curve,expression_tier=args.expression_tier,
                             stabilize_pitch_intonation=args.stabilize_pitch_intonation,
                             reference_phoneme_timing=args.reference_phoneme_timing,
                             reference_mouth_opening=args.reference_mouth_opening,
                             reference_auto_breath=args.reference_auto_breath,
                             reference_dynamics=args.reference_dynamics,dynamics_strength=args.dynamics_strength,expression_density=args.expression_density,
                             performance_style=args.performance_style,style_strength=args.style_strength,style_scope=args.style_scope,style_pitch=args.style_pitch,
                             style_detail=args.style_detail,prepare_only=args.prepare_only,
                             reference_tension=args.reference_tension,reference_breathiness=args.reference_breathiness,reference_voicing=args.reference_voicing,
                             lyric_reference=reference,
                             reference_mode='netease' if args.netease_song else 'local',
                             imported_stems={"lead": args.lead_wav, "backing": args.backing_wav, "instrumental": args.instrumental_wav})
        print(f"任务目录：{job}", flush=True)
        if args.retry_cpu:
            run(job, args.until, retry_cpu=True)
        else:
            run(job, args.until)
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


if __name__ == "__main__":
    sys.exit(main())
