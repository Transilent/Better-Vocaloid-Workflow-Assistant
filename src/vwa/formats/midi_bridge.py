"""Call the bundled Vocal2Midi application layer with portable runtime paths."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import json
import os
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
from vwa.app.common import atomic_json, cancelled, clean_lyrics, midi_signature, file_hash, resolve_tools, app_path, preserve_changed_file
from vwa.app.common import cancellation_requested, inference_model_path
from vwa.app.vwa_paths import resolve_component_path
from vwa.formats.midi_io import inspect_midi, new_midi, write_midi
from vwa.preparation.preparation_languages import (
    KASHI_G2P_MODEL, PROFILES, QWEN_FEATURE, QWEN_MODEL,
    ROMAJI_MODEL, TIFA_MODEL, load_preparation_request, lyric_output_mode,
)
from vwa.app.v2m_runtime import configure, qwen_bin

_QSETTINGS_SIMPLE_ESCAPES = {
    "a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r",
    "t": "\t", "v": "\v", "\\": "\\", '"': '"',
}


def _decode_qsettings_value(raw):
    """Decode one scalar value as written by QSettings IniFormat."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1]
    if raw.startswith("@@"):
        raw = raw[1:]
    result = []
    index = 0
    while index < len(raw):
        if raw[index] != "\\" or index + 1 >= len(raw):
            result.append(raw[index])
            index += 1
            continue
        marker = raw[index + 1]
        if marker == "x" and re.fullmatch(r"[0-9a-fA-F]{4}", raw[index + 2:index + 6]):
            code = int(raw[index + 2:index + 6], 16)
            index += 6
            if (0xD800 <= code <= 0xDBFF
                    and raw[index:index + 2] == "\\x"
                    and re.fullmatch(r"[0-9a-fA-F]{4}", raw[index + 2:index + 6])):
                low = int(raw[index + 2:index + 6], 16)
                if 0xDC00 <= low <= 0xDFFF:
                    code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                    index += 6
            result.append(chr(code))
            continue
        if marker in _QSETTINGS_SIMPLE_ESCAPES:
            result.append(_QSETTINGS_SIMPLE_ESCAPES[marker])
            index += 2
            continue
        # Preserve an unknown escape instead of silently deleting data.
        result.append("\\" + marker)
        index += 2
    return "".join(result)


def _read_qsettings_ini(path):
    """Read the top-level [General] scalar keys using stdlib configparser (zero-interpolation)."""
    import configparser

    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    # QSettings IniFormat may omit a leading [General] header when keys appear at file top.
    lines = text.splitlines()
    first_nonempty = next((ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith((";", "#"))), "")
    if first_nonempty and not first_nonempty.startswith("["):
        text = "[General]\n" + text
    parser = configparser.RawConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # preserve exact QSettings key case
    parser.read_string(text)
    if not parser.has_section("General"):
        return {}
    return {key.strip(): raw.strip() for key, raw in parser.items("General") if key.strip()}


def _qsettings_typed_value(values, key, default):
    raw = values.get(key)
    if raw is None:
        return default
    text = _decode_qsettings_value(raw)
    expected = type(default)
    if expected is str:
        return text
    if "," in text:
        raise ValueError(
            f"Vocal2Midi setting {key!r} uses a QSettings list; this bridge accepts scalars only"
        )
    if expected is bool:
        lowered = text.strip().lower()
        if lowered in ("true", "yes", "on", "1"):
            return True
        if lowered in ("false", "no", "off", "0"):
            return False
        try:
            return int(lowered, 10) != 0
        except ValueError as error:
            raise ValueError(f"Vocal2Midi setting {key!r} is not a boolean: {text!r}") from error
    if expected in (int, float):
        try:
            return expected(text.strip())
        except ValueError as error:
            raise ValueError(
                f"Vocal2Midi setting {key!r} is not a valid {expected.__name__}: {text!r}"
            ) from error
    raise TypeError(f"Unsupported Vocal2Midi setting type for {key!r}: {expected.__name__}")


def lead_check_context(job, request):
    """Only consume the current, hash-verified lead analysis from this task."""
    from vwa.app.common import completed_voice
    from vwa.analysis.pitch_accuracy import load_pitch
    from vwa.preparation.separation_artifacts import resolve_suppress_shared_notes

    if not resolve_suppress_shared_notes(request):
        return None
    if not completed_voice(job,request,'lead'):
        return None
    separation=job/'separation-report.json'
    if not separation.is_file():return None
    report=json.loads(separation.read_text(encoding='utf-8')).get('partition',{})
    if report.get('method')!='coherent_shared_components' or not report.get('intervals'):return None
    sidecar=job/'midi/lead/lead.pitch.npz'
    if not sidecar.is_file():return None
    receipt=json.loads((job/'midi/lead/report.json').read_text(encoding='utf-8'))
    if (receipt.get('pitch_source')!='absolute_rmvpe'
            or receipt.get('output_sha256',{}).get('pitch.npz')!=file_hash(sidecar)):return None
    return {'pitch':load_pitch(sidecar),'audio':job/'audio/lead.wav','intervals':report['intervals']}


def lead_lyric_context(job, request):
    """Return hash-verified lead notes for experimental backing lyric filling."""
    from vwa.app.common import completed_voice
    from vwa.formats.midi_io import review_midi_notes

    if not bool(request.get('backing_fill_from_lead', False)):
        return None
    if not request.get('recognize_lyrics', True):
        return None
    if str(request.get('backing_lyrics', '') or '').strip():
        return None
    lead_ref = clean_lyrics(request.get('lyrics', ''), language=request['language'])
    if not lead_ref:
        return None
    if not completed_voice(job, request, 'lead'):
        return None
    lead_midi = job / 'midi/lead/lead.mid'
    lead_report = job / 'midi/lead/report.json'
    if not lead_midi.is_file() or not lead_report.is_file():
        return None
    try:
        receipt = json.loads(lead_report.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    expected_hash = (receipt.get('output_sha256') or {}).get('mid')
    if expected_hash and expected_hash != file_hash(lead_midi):
        return None
    lead_notes = review_midi_notes(lead_midi)
    if not lead_notes:
        return None
    return {'lead_notes': lead_notes, 'lead_reference': lead_ref}

# Windows spawn executes this module in each ASR/slicer worker. Apply the
# runtime paths there too, before the worker target starts loading models.
if os.environ.get("VOCALFLOW_V2M_ROOT"):
    configure(
        os.environ["VOCALFLOW_V2M_ROOT"],
        pitch_only=os.environ.get("VOCALFLOW_V2M_PITCH_ONLY") == "1",
    )


_DIRECTML_USED = False


class _IsolatedAsr:
    """Allow slow local inference while releasing Qwen before TiFA loads."""

    def transcribe(self, *args, **kwargs):
        from inference.API.asr_api import AsrSubprocessSession

        session = AsrSubprocessSession(startup_timeout_sec=360, batch_timeout_sec=420)
        try:
            return session.transcribe(*args, **kwargs)
        finally:
            session.close()


GAME_ALIGNED_THRESHOLDS = (0.2, 0.2)
GAME_PITCH_ONLY_THRESHOLDS = (0.10, 0.15)


def resolve_game_thresholds(recognize_lyrics, *, seg_setting=None, est_setting=None):
    """Select mode-adaptive GAME decoding thresholds (credit: @茉茶旷世奇才 ablation).

    Aligned TiFA+GAME keeps conservative 0.20/0.20 to prevent intra-word false splits;
    pitch-only (no-lyrics) mode lowers to 0.10/0.15 for stronger onset recall.
    Explicit non-default INI overrides are preserved.
    """
    seg = GAME_ALIGNED_THRESHOLDS[0] if seg_setting is None else float(seg_setting)
    est = GAME_ALIGNED_THRESHOLDS[1] if est_setting is None else float(est_setting)
    if not recognize_lyrics:
        if seg_setting is None or abs(seg - GAME_ALIGNED_THRESHOLDS[0]) < 1e-6:
            seg = GAME_PITCH_ONLY_THRESHOLDS[0]
        if est_setting is None or abs(est - GAME_ALIGNED_THRESHOLDS[1]) < 1e-6:
            est = GAME_PITCH_ONLY_THRESHOLDS[1]
    return seg, est, ('aligned' if recognize_lyrics else 'pitch_only')


def _write_empty_midi(path, tempo):
    import mido
    empty = new_midi()
    empty.tracks.append(mido.MidiTrack([mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(tempo))]))
    write_midi(empty, path)


def _alignment_paths():
    return {
        'tifa_model_path': str(resolve_component_path('dependencies/vocal2midi2/' + TIFA_MODEL)),
        'kashi_g2p_model_path': str(resolve_component_path('dependencies/vocal2midi2/' + KASHI_G2P_MODEL)),
    }


def run(job, voice="vocals", asr_session=None, *, device_override=None, silent_backing=False):
    global _DIRECTML_USED
    from vwa.analysis.voice_roles import is_valid_voice_id
    if not is_valid_voice_id(voice):
        raise ValueError("声部名称无效。")
    job = app_path(job)
    request = load_preparation_request(job)
    language = request["language"]
    recognize_lyrics = request.get('recognize_lyrics', True)
    lyric_text = (request.get('backing_lyrics', '') if voice == 'backing'
                  else request.get('lyrics', '') if voice in ('vocals', 'lead') else '')
    reference_lyrics = (clean_lyrics(lyric_text, language=language) if recognize_lyrics else '')
    active_device = str(device_override or request["tools"].get("midi_device", "dml") or "dml").strip().lower()
    os.environ["VWA_MIDI_DEVICE"] = active_device
    if active_device not in ("cpu", "metal"):
        _DIRECTML_USED = True
    root = Path(resolve_tools(request["tools"])["vocal2midi"]).resolve()
    from vwa.app.runtime_devices import prepare_environment
    prepare_environment(request['tools'])
    needs_qwen = bool(not silent_backing and recognize_lyrics and PROFILES[language].asr_feature == QWEN_FEATURE)
    if needs_qwen:
        configure(root)
    else:
        configure(root, pitch_only=True)
    delivery_audio = job / 'audio' / (voice + '.wav')
    analysis_audio = delivery_audio
    analysis_audio_rel = f'audio/{voice}.wav'
    analysis_audio_sha = None
    try:
        sep_meta = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
        derev = sep_meta.get('analysis_dereverb') if isinstance(sep_meta, dict) else None
        if (isinstance(derev, dict) and derev.get('status') == 'applied'
                and derev.get('voice') == voice and delivery_audio.is_file()
                and derev.get('source_sha256') == file_hash(delivery_audio)):
            candidate = job / str(derev.get('output') or '')
            if candidate.is_file():
                cand_sha = file_hash(candidate)
                if cand_sha == derev.get('output_sha256'):
                    analysis_audio = candidate
                    analysis_audio_rel = str(derev['output'])
                    analysis_audio_sha = cand_sha
                    print(f'使用分析专用去混响人声（{analysis_audio_rel}）提取音高与音符；交付人声轨保持原样。', flush=True)
    except (OSError, ValueError, TypeError):
        pass
    if not silent_backing and (root/'backend-version.json').is_file():
        from vwa.app.v2m_runtime import validate_backend_contract
        validate_backend_contract()
        from vwa.analysis.pitch_accuracy import install as install_pitch_guards
        install_pitch_guards(job/'temp/midi-output'/voice/(voice+'.pitch.npz'),
                             source=analysis_audio)
        from vwa.analysis.transcription_quality import install as install_transcription_guards
        install_transcription_guards(language,analysis_audio,
            job/'temp/midi-output'/voice/(voice+'.quality.json'),
            reference_lyrics,
            pitch_available=True,
            peer=lead_check_context(job,request) if voice=='backing' else None,
            voice=voice,
            backing_lyric_context=lead_lyric_context(job,request) if voice=='backing' else None)
    # ONNX and llama native libraries use the same locations as run.bat.
    os.environ["PATH"] = os.pathsep.join([str(root / "python"), str(root / "python/DLLs"),
                                         str(qwen_bin(root)), os.environ.get("PATH", "")])
    from application.config import PipelineConfig
    from application.pipeline import run_auto_lyric_job

    # QSettings fallbacks were disabled. This reader keeps that boundary while
    # avoiding a Qt binding import in the native worker; it accepts the scalar
    # types used by this bridge and rejects unsupported QSettings collections.
    settings = _read_qsettings_ini(root / "settings/vocal2midi.ini")

    def value(key, default):
        return _qsettings_typed_value(settings, key, default)

    def model(key, default):
        return str(inference_model_path(root, value(key, default)))

    def is_cancelled():
        return cancellation_requested(job)

    from vwa.formats.music_timing import install_midi_tempo, resolve_tempo
    try:
        separation = json.loads((job / 'separation-report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        separation = {}
    tempo_analysis = resolve_tempo(request, estimated=separation.get('tempo_analysis'))
    tempo = tempo_analysis['effective_bpm']
    install_midi_tempo(tempo)
    mode = lyric_output_mode(request, value)
    t0, nsteps = value("t0", 0.0), request.get("midi_steps", value("nsteps", 8))
    if not 0 <= t0 < 1 or nsteps < 1:
        raise ValueError("Vocal2Midi 的 t0/nsteps 设置无效。")
    out = job / "midi" if voice == "vocals" else job / "midi" / voice
    out.mkdir(parents=True, exist_ok=True)
    pending = job / "temp/midi-output" / voice
    pending.mkdir(parents=True, exist_ok=True)
    signature = midi_signature(job, request, voice)
    alignment_file = pending / (voice + "_alignment.json")
    alignment_file.unlink(missing_ok=True)
    for suffix in ('pitch.npz','quality.json'):
        (pending/(voice+'.'+suffix)).unlink(missing_ok=True)
    formats=['mid','csv','txt']
    if request.get('project_formats'):
        # The backend VSQX is only a pitch scratch (it writes "a" on every
        # note). Publish the native USTX input; final VSQX is voiced in export.
        formats.append('ustx')
    seg_threshold, est_threshold, threshold_mode = resolve_game_thresholds(
        recognize_lyrics,
        seg_setting=settings.get("seg_thresh"),
        est_setting=settings.get("est_thresh"),
    )
    from vwa.formats.music_timing import resolve_midi_quantization
    q_step, q_mode, q_grid, q_simplicity = resolve_midi_quantization(request)
    config_values = dict(
        audio_path=str(analysis_audio),
        output_filename=voice + ".wav", output_dir=pending,
        game_model_dir=model("game_model", "experiments/GAME-1.0.3-medium-onnx"),
        asr_model_path=model("asr_model", QWEN_MODEL),
        device=active_device, language=language,
        ts=[t0 + i * (1 - t0) / nsteps for i in range(nsteps)],
        lyric_output_mode=mode, original_lyrics=reference_lyrics,
        output_formats=formats,
        output_lyrics=recognize_lyrics, output_pitch_curve=bool(request.get('export_pitch') and request.get('project_formats')),
        slicing_method='smart' if (root/'backend-version.json').is_file() else '智能切片', slice_min_sec=value("slice_min_sec", 5.0),
        slice_max_sec=value("slice_max_sec", 10.0), tempo=tempo,
        quantization_step=q_step, quantization_mode=q_mode, quant_simplicity=q_simplicity, pitch_format="name",
        round_pitch=value("round_pitch", True),
        seg_threshold=seg_threshold, seg_radius=value("seg_rad", 0.02),
        est_threshold=est_threshold, batch_size=value("batch_size", 1),
        asr_batch_size=value("asr_batch", 2),
        rmvpe_model_path=model("rmvpe_model", "experiments/RMVPE/rmvpe.onnx"),
        phoneme_asr_model_path=model("phoneme_asr_model", ROMAJI_MODEL),
        cancel_checker=is_cancelled,
    )
    config_values.update(
        chinese_asr_engine='qwen', japanese_asr_engine='romaji',
        **_alignment_paths(),
    )
    if asr_session is not None or needs_qwen:
        config_values['asr_session'] = asr_session if asr_session is not None else _IsolatedAsr()
    import inspect
    cfg=PipelineConfig(**{key:value for key,value in config_values.items() if key in inspect.signature(PipelineConfig).parameters})
    cancelled(job)
    if not silent_backing:
        if q_step > 0 and q_mode == 'smart':
            print(f"开始提取 {voice}：GAME 推理 {nsteps} 步，MIDI 智能音乐量化（规整度 {q_simplicity:g}，BPM={tempo:g}）。", flush=True)
        elif q_step > 0:
            print(f"开始提取 {voice}：GAME 推理 {nsteps} 步，MIDI 严格网格量化 {q_grid}（BPM={tempo:g}）。", flush=True)
        else:
            print(f"开始提取 {voice}：GAME 推理 {nsteps} 步。", flush=True)
    print('[VWA Progress] '+json.dumps({'voice':voice,'detail':'音符 / 歌词提取','done':0,'total':1}), flush=True)
    import logging
    warnings=[]
    class AlignmentMessages(logging.Handler):
        def emit(self,record):
            message=record.getMessage()
            if 'pitch-only GAME fallback for ' in message:
                count=re.search(r'fallback for\s+(\d+)',message)
                if count: warnings.append(int(count[1]))
    listener=AlignmentMessages()
    def _write_empty_voice(reason_text):
        _write_empty_midi(pending / (voice + '.mid'), tempo)
        for suffix in ("csv", "txt"):
            (pending / (voice + '.' + suffix)).write_text("", encoding="utf-8")
        if 'ustx' in formats:
            from inference.API.ustx_api import save_ustx
            save_ustx([], pending / (voice + '.ustx'), tempo=tempo)
        alignment_file.unlink(missing_ok=True)
        for suffix in ('pitch.npz', 'quality.json'):
            (pending / (voice + '.' + suffix)).unlink(missing_ok=True)
        print(reason_text, flush=True)

    silent = silent_backing or silent_audio(cfg.audio_path)
    empty_voice_reason = 'below_silence_threshold' if silent else None
    if silent:
        _write_empty_voice('未检测到该声部的有效人声，已保留空轨道。')
    else:
        logger = logging.getLogger()
        logger.addHandler(listener)
        try:
            run_auto_lyric_job(cfg)
        except Exception as exc:
            if not is_cancelled() and 'no audio chunks generated in slicing stage' in str(exc).lower():
                silent = True
                empty_voice_reason = 'no_slices'
                _write_empty_voice('音频不完全静音，但未通过有效唱段切片，已保留空轨道。请检查分离后的人声是否过弱。')
            else:
                raise
        finally:
            logger.removeHandler(listener)
    cancelled(job)
    if not cfg.output_pitch_curve:
        from vwa.formats.project_exports import remove_pitch_data
        if 'ustx' in formats:
            remove_pitch_data(pending/(voice+'.ustx'),'ustx')
    if 'ustx' in formats:
        from vwa.analysis.voice_roles import default_voice_title
        from vwa.formats.ustx_adapter import rename_default_track
        stem_labels = request.get('imported_stem_labels') if isinstance(request.get('imported_stem_labels'), dict) else {}
        rename_default_track(pending / (voice + '.ustx'), default_voice_title(voice, labels=stem_labels))
    report = inspect_midi(pending / (voice + ".mid"), allow_empty=True, language=language)
    if report['notes'] == 0 and not silent:
        report.setdefault('warnings', []).append('未检测到该声部的有效音符，已保留空轨道。')
        print('提示：未检测到该声部的有效音符，已保留空轨道。', flush=True)
    print('[VWA Progress] '+json.dumps({'voice':voice,'detail':'文件验证','done':1,'total':1}), flush=True)
    alignment = json.loads(alignment_file.read_text(encoding="utf-8")) if alignment_file.exists() else None
    quality_path = pending / (voice + '.quality.json')
    quality = json.loads(quality_path.read_text(encoding='utf-8')) if quality_path.is_file() else {}
    from vwa.analysis.transcription_quality import build_transcription_review_items
    from vwa.analysis.pitch_accuracy import load_pitch
    from vwa.formats.midi_io import review_midi_notes, write_review_csv
    pitch_path = pending / (voice + '.pitch.npz')
    from vwa.preparation.lyrics_sources import load_reference_lyrics
    from vwa.state.project_state import load_confirmed_phrases
    reference = load_reference_lyrics(job, voice=voice) if recognize_lyrics and voice in ('lead', 'vocals', 'backing') else None
    lead_midi = job / 'midi' / 'lead' / 'lead.mid'
    review = build_transcription_review_items(
        review_midi_notes(pending / (voice + '.mid')), voice=voice,
        pitch_result=load_pitch(pitch_path) if pitch_path.is_file() else None,
        aligned_phonemes=quality.get('aligned_phonemes'),
        coverage_gaps=quality.get('aligned_coverage'),
        pitch_spike_hints=quality.get('pitch_spike_hints'),
        reference_lyrics=reference.display_text if reference else reference_lyrics, quality_report=quality,
        reference_cues=reference.cues if reference else None, language=language, bpm=request.get('bpm') or 120.,
        harmony_reference_notes=review_midi_notes(lead_midi) if voice == 'backing' and lead_midi.is_file() else None,
        confirmed_phrases=load_confirmed_phrases(job),
        audio_path=None if silent else cfg.audio_path)
    report['phrases'] = review['phrases']
    report['review_items'] = review['items']
    report['review_summary'] = review['summary']
    report.update({name: quality[name] for name in ('aligned_phonemes', 'unvoiced_phonemes') if name in quality})
    if language == 'en':
        word_events = report['word_events']
        english = quality.get('english_alignment', {})
        fallback = english.get('fallback', [])
        pitch_only = max(len(fallback), sum(warnings))
        state = ('disabled' if not cfg.output_lyrics else 'no_vocals' if not report['notes']
                 else 'unavailable' if not word_events else 'partial' if pitch_only else 'aligned')
        alignment = {**english, 'requested_lyrics': cfg.output_lyrics, 'state': state,
                     'pitch_only_chunks': pitch_only, 'word_events': word_events}
        atomic_json(alignment_file, alignment)
    elif alignment is None and warnings:
        alignment={'requested_lyrics':cfg.output_lyrics,'pitch_only_chunks':sum(warnings)}
        atomic_json(alignment_file,alignment)
    if (pending/(voice+'.pitch.npz')).is_file():
        formats.append('pitch.npz')
    if quality_path.is_file():
        formats.append('quality.json')
    try:
        old = json.loads((out/'report.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):
        old = {}
    preserved = {}
    for suffix in formats:
        expected = old.get('output_sha256',{}).get(suffix) or old.get('native_sha256',{}).get(suffix)
        if suffix == 'mid': expected = expected or old.get('midi_sha256')
        saved = preserve_changed_file(job,out/(voice+'.'+suffix),expected,file_hash(pending/(voice+'.'+suffix)))
        if saved: preserved[suffix] = saved
        (pending / (voice + "." + suffix)).replace(out / (voice + "." + suffix))
    if alignment_file.exists():
        alignment_file.replace(out / alignment_file.name)
    else:
        (out / alignment_file.name).unlink(missing_ok=True)
    report.update({
        "alignment": alignment,
        "analysis_audio_source": analysis_audio_rel,
        **({"analysis_audio_sha256": analysis_audio_sha} if analysis_audio_sha else {}),
        "language": language, "reference_lyrics_used": bool(cfg.original_lyrics),
        "recognize_lyrics": cfg.output_lyrics,
        "lyric_output_mode": mode,
        'project_formats':formats, 'pitch_curve_requested':cfg.output_pitch_curve,
        'native_sha256':{suffix:file_hash(out/(voice+'.'+suffix)) for suffix in formats if suffix == 'ustx'},
        'output_sha256':{suffix:file_hash(out/(voice+'.'+suffix)) for suffix in formats},
        'pitch_source': 'absolute_rmvpe' if 'pitch.npz' in formats else None,
        'preserved_copies':preserved,
        "voice": voice, "inference_steps": nsteps,
        "game_thresholds": {"seg_threshold": seg_threshold, "est_threshold": est_threshold, "mode": threshold_mode},
        "input_signature": signature, "midi_sha256": file_hash(out / (voice + ".mid")),
        'cache_schema': 6,
        "silent_input": empty_voice_reason == 'below_silence_threshold',
        "empty_voice_reason": empty_voice_reason,
        "tempo": tempo, "tempo_source": tempo_analysis['tempo_source'],
        'tempo_analysis': tempo_analysis,
        'dry_vocal_health': separation.get('dry_vocal_health'),
        "quantization": (
            "disabled"
            if q_step == 0
            else (
                {"mode": "smart", "simplicity": q_simplicity, "step_ticks": q_step}
                if q_mode == "smart"
                else {"grid": q_grid, "step_ticks": q_step, "mode": q_mode}
            )
        ),
        "note": (
            f"BPM 用于换算节拍位置；已启用智能音乐量化（规整度 {q_simplicity:g}），不拉伸音频。"
            if q_step > 0 and q_mode == "smart"
            else (
                f"BPM 用于换算节拍位置；已按 {q_grid} 严格网格量化音符起止时间，不拉伸音频。"
                if q_step > 0
                else "BPM 用于换算节拍位置；保留音符的实际时间和开头静音，不拉伸音频。"
            )
        ),
    })
    if silent_backing:
        report['backing_status'] = 'silent_skipped'
    atomic_json(out / "report.json", report)
    if voice == 'vocals':
        write_review_csv(out / '需要核对的音符.csv', report['review_items'])
    from vwa.state.task_contract import index_voice
    index_voice(job, voice, replace=True)
    print(f"MIDI 验证通过：{report['notes']} 个音符，{report['lyrics_events']} 个歌词事件。", flush=True)
    if alignment and alignment["requested_lyrics"] and alignment["pitch_only_chunks"]:
        print(f"提示：{alignment['pitch_only_chunks']} 个片段保留音符但没有可靠歌词对齐；"
              f"详情见 {alignment_file.name}。", flush=True)
    if language == 'en' and alignment['state'] == 'unavailable':
        print('英文歌词未能对齐，已保留 MIDI 音符。请核对人声、语言和参考歌词。', flush=True)


def run_many(job, voices, *, device_override=None):
    """Reuse sequential native sessions for one job; never issue concurrent DML Run calls."""
    import time
    request = load_preparation_request(app_path(job))
    root = Path(resolve_tools(request['tools'])['vocal2midi'])
    from vwa.app.runtime_devices import prepare_environment
    prepare_environment(request['tools'])
    needs_qwen = bool(
        request.get('recognize_lyrics', True)
        and PROFILES[request['language']].asr_feature == QWEN_FEATURE
    )
    if needs_qwen:
        configure(root)
    else:
        configure(root, pitch_only=True)
    session = None
    midi_device = str(device_override or request['tools'].get('midi_device', 'dml') or 'dml').strip().lower()
    os.environ['VWA_MIDI_DEVICE'] = midi_device
    if (len(voices) > 1
            and PROFILES[request['language']].asr_feature == QWEN_FEATURE
            and request.get('recognize_lyrics', True)):
        # Retain the multi-GB text model across lead/backing only when host RAM
        # (>= 16 GiB) and, for GPU runs, dedicated VRAM (>= 12 GiB) have ample margin.
        from vwa.app.runtime_devices import available_memory, preferred_gpu_adapter
        has_host_margin = available_memory() >= 16 * 1024**3
        if midi_device == 'cpu':
            can_reuse = has_host_margin
        else:
            adapter = preferred_gpu_adapter()
            vram = int(getattr(adapter, 'dedicated_vram_bytes', 0) or 0) if adapter is not None else 0
            can_reuse = has_host_margin and vram >= 12 * 1024**3
        if can_reuse:
            from application.pipeline import open_asr_session
            session = open_asr_session()
    durations = {}
    try:
        for voice in voices:
            cancelled(job)
            print('[VWA Voice] ' + voice, flush=True)
            started = time.monotonic()
            if device_override is not None:
                run(job, voice, asr_session=session, device_override=device_override)
            else:
                run(job, voice, asr_session=session)
            durations[voice] = round(time.monotonic() - started, 3)
            # A completed voice is committed before starting the next one, so a
            # later error/cancel does not discard useful work.
            atomic_json(app_path(job) / 'midi/worker-report.json',
                        {'sequential_reuse': True, 'asr_reused': session is not None, 'seconds': durations})
    finally:
        if session is not None:
            session.close()


def silent_audio(path, threshold=1e-6):
    """Bounded-memory silence scan; nonfinite input is an error, not silence."""
    import numpy as np
    import soundfile as sf
    frames = 0
    silent = True
    for block in sf.blocks(str(path), blocksize=65536, dtype='float32', always_2d=True):
        frames += len(block)
        if not np.isfinite(block).all():
            raise ValueError('音频包含无效数值，请重新导入或分离音频。')
        if float(np.max(np.abs(block), initial=0)) >= threshold:
            silent = False
    if not frames:
        raise ValueError('音频没有有效采样，请重新导入。')
    return silent


def _parse_cli_args(argv):
    args = list(argv)
    device_override = None
    if '--device' in args:
        idx = args.index('--device')
        if idx + 1 >= len(args):
            raise ValueError('Missing value for --device')
        device_override = args[idx + 1]
        del args[idx:idx + 2]
    if not args:
        raise ValueError('Missing job directory')
    job_arg = args[0]
    rest = args[1:]
    if rest and rest[0] == '--voices':
        return job_arg, rest[1:], True, device_override
    return job_arg, [rest[0] if rest else "vocals"], False, device_override


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    _job_arg, _voices_arg, _multi, _device_override = _parse_cli_args(sys.argv[1:])
    if _voices_arg == ['--silent-backing']:
        run(_job_arg, 'backing', device_override=_device_override, silent_backing=True)
    elif _multi:
        run_many(_job_arg, _voices_arg, device_override=_device_override)
    else:
        run(_job_arg, _voices_arg[0], device_override=_device_override)
    # DirectML sessions held in process-wide caches can trigger 0xC0000005 during
    # Py_FinalizeEx / DLL unload after all outputs are already atomically saved.
    if os.name == "nt" and _DIRECTML_USED:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
