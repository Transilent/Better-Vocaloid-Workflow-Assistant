"""Content receipts for resumable stages and narrowly scoped inference inputs."""
from pathlib import Path

from vwa.app.common import (app_path, file_hash,
                    fingerprint, model_identity, native_path, resolve_tools)
from vwa.app.vwa_io import cached_file_hash, file_hash as _RAW_FILE_HASH

ARTIFACT_CACHE_SCHEMA_VERSION = 4  # Bump when preparation stage receipt semantics change.
ROFORMER_ADAPTER_VERSION = 1
ROFORMER_ONNX_ADAPTER_VERSION = 2
MDX_ADAPTER_VERSION = 1
SUBTITLES_ADAPTER_VERSION = 1


def _fast_hash(path):
    return cached_file_hash(path) if file_hash is _RAW_FILE_HASH else file_hash(path)


def stage_signature(job, request, key):
    job = Path(job)
    tools = resolve_tools(request['tools'])
    local = request.get('source_kind') == 'local'
    data = {'schema': ARTIFACT_CACHE_SCHEMA_VERSION, 'stage': key}
    if key == 'metadata':
        data.update(bv=request.get('bv'), title=request.get('source_title'), lyrics=request.get('lyrics', ''))
    elif key == 'download':
        data.update(source=request.get('source_audio') if local else request.get('bv'))
        if not local:
            from vwa.preparation.bilibili_session import task_options
            data['authenticated'] = task_options(request['tools'])['use_login']
            if request.get('bilibili_page', 1) > 1:
                data['bilibili_page'] = int(request['bilibili_page'])
    elif key == 'audio':
        data.update(source=_fast_hash(job / (request['input_file'] if local else 'video/source.mp4')),
                    pcm='44100/stereo/float32')
    elif key == 'separation':
        mode = request.get('voice_mode', 'single')
        data.update(audio=_fast_hash(job / 'audio/source.wav'), mode=mode,
                    separation_flow=request.get('separation_flow','cascade'),
                    analysis_dereverb=bool(request.get('analysis_dereverb', True)))
        separator = request.get('single_separator') or mode
        if separator != mode:
            data['single_separator'] = separator
        if mode == 'import':
            data['stems'] = {name: _fast_hash(app_path(path)) for name, path in request['imported_stems'].items()}
        elif separator in ('duality', 'duality_karaoke'):
            from vwa.preparation import roformer_onnx_component
            d_spec = roformer_onnx_component.duality_spec()
            data['duality_model'] = [(f['name'], f['sha256']) for f in d_spec['files']]
            if separator == 'duality_karaoke':
                st = roformer_onnx_component.status()
                prec = st.get('precision') or 'fp16_10s'
                spec = roformer_onnx_component.manifest()
                w = spec['weights'].get(prec, {})
                data['roformer_onnx_model'] = (prec, w.get('name', ''), w.get('sha256', ''), spec['config']['sha256'])
            data['roformer_onnx_adapter'] = ROFORMER_ONNX_ADAPTER_VERSION
        else:
            data['models'] = {name: model_identity(tools[name]) for name in ('mdx_model', 'mdx_metadata')}
            # Exclude execution-device fields (separation_device, dml_adapter) so GPU<->CPU switch preserves cache.
            data['parameters'] = {name: tools.get(name) for name in ('mdx_denoise', 'mdx_overlap')}
            if mode == 'dual':
                data['chorus'] = {name: model_identity(tools[name]) for name in ('chorus_model', 'chorus_metadata')}
            elif separator == 'roformer':
                from vwa.app.optional_components import manifest
                data['roformer_model'] = [(e['name'], e['sha256']) for e in manifest()['weights']]
                data['roformer_adapter'] = ROFORMER_ADAPTER_VERSION
            elif separator == 'roformer_onnx':
                from vwa.preparation import roformer_onnx_component
                st = roformer_onnx_component.status()
                prec = st.get('precision') or 'fp16_10s'
                spec = roformer_onnx_component.manifest()
                w = spec['weights'].get(prec, {})
                data['roformer_onnx_model'] = (prec, w.get('name', ''), w.get('sha256', ''), spec['config']['sha256'])
                data['roformer_onnx_adapter'] = ROFORMER_ONNX_ADAPTER_VERSION
        if request.get('analysis_dereverb', True):
            from vwa.preparation import dereverb_analysis
            if dereverb_analysis.available():
                data['dereverb'] = (dereverb_analysis.MODEL_SPEC['sha256'], dereverb_analysis.DEREVERB_ADAPTER_VERSION)
        data['adapter'] = MDX_ADAPTER_VERSION if mode != 'import' else 1
        if mode in ('dual', 'roformer', 'roformer_onnx', 'duality', 'duality_karaoke'):
            from vwa.tuning.vocal_partition import ALGORITHM_VERSION as partition_algorithm_version
            data['partition_adapter'] = partition_algorithm_version
            if request.get('partition_policy') not in (None, '', 'repair'):
                data['partition_policy'] = request.get('partition_policy')
            if request.get('suppress_shared_notes') is not None:
                data['suppress_shared_notes'] = bool(request.get('suppress_shared_notes'))
    elif key == 'exports' and request.get('injection'):
        data['injection'] = request['injection']
        if request.get('auto_harmony_mode', 'none') != 'none':
            data['auto_harmony_mode'] = request['auto_harmony_mode']
        voice = 'vocals' if request['voice_mode'] == 'single' else 'lead'
        data['lead'] = _fast_hash(job / 'audio' / (voice + '.wav'))
        if request['injection']['backing']:
            data['backing'] = _fast_hash(job / 'audio/backing.wav')
    elif key == 'subtitles':
        data['reference_lines'] = [request.get('lyric_lines', []), request.get('backing_lyric_lines', [])]
        voices = ('vocals',) if request.get('voice_mode') == 'single' else ('lead', 'backing')
        data['midi'] = {voice: _fast_hash(job / 'midi' / ('' if voice == 'vocals' else voice) / (voice + '.mid'))
                        for voice in voices}
        data['adapter'] = SUBTITLES_ADAPTER_VERSION
    return fingerprint(data)


def reuse_harmony_inputs(previous, job, old, request, prior, steps):
    """Carry verified inputs into a new job when changing the harmony arrangement."""
    from shutil import copy2
    from vwa.app.common import completed_voice
    from vwa.app.vwa_paths import relative_file_stat
    from vwa.formats.project_io import voices_for
    from vwa.state.task_contract import requirements

    separation = prior.get('separation', {})
    saved = separation.get('receipt')
    files = requirements('separation', request)
    if (separation.get('state') != 'done' or not saved or old.get('imported_stems') != request.get('imported_stems')
            or not valid_receipt(previous, request, 'separation', files, saved)):
        return
    verified = set()

    def copy_input(name):
        path, info = relative_file_stat(previous, name, verified)
        if info and path.is_file():
            target = job / name
            target.parent.mkdir(parents=True, exist_ok=True)
            copy2(path, target)

    for name in files:
        copy_input(name)
    steps['separation'] = dict(state='done', reused_from=str(previous), receipt=saved)
    if request.get('injection'):
        if (old.get('injection') == request['injection'] and prior.get('exports', {}).get('receipt')
                and valid_receipt(previous, old, 'exports', requirements('exports', old), prior['exports']['receipt'])):
            from vwa.preparation.score_vocal_injection import reuse_injected_score
            reuse_injected_score(previous, job, old)
        return
    if prior.get('midi', {}).get('state') != 'done' or not request.get('project_formats'):
        return
    voices = voices_for(request)
    if not all(completed_voice(previous, request, voice) for voice in voices):
        return
    inputs = set(requirements('midi', request))
    for voice in voices:
        inputs.add(f'temp/analysis/{voice}_dry.wav')
        folder = 'midi' if voice == 'vocals' else f'midi/{voice}'
        inputs.update(f'{folder}/{voice}.{suffix}' for suffix in ('mid', 'ustx', 'pitch.npz', 'quality.json'))
        inputs.update((f'{folder}/report.json', f'{folder}/{voice}_alignment.json'))
    for name in inputs:
        copy_input(name)
    steps['midi'] = dict(state='done', reused_from=str(previous))


def audio_valid(job, key, files, scan=False):
    import soundfile as sf
    import numpy as np
    job = Path(job)
    paths = [job / name for name in files if name.endswith('.wav')]
    source = sf.info(str(native_path(job / 'audio/source.wav')))
    for path in paths:
        info = sf.info(str(native_path(path)))
        if info.frames <= 0 or info.channels != 2 or info.samplerate != 44100 or info.frames != source.frames:
            return False
        if scan:
            bad, total = 0, 0
            for block in sf.blocks(str(native_path(path)), blocksize=65536, dtype='float32', always_2d=True):
                total += block.size
                bad += int(np.count_nonzero(~np.isfinite(block)))
            if total <= 0 or bad / total >= 0.01:
                return False
    return source.frames > 0


def receipt(job, request, key, files):
    if key in ('audio', 'separation') and not audio_valid(job, key, files, scan=True):
        raise ValueError('音频缓存验证失败，请检查采样率、声道和时长。')
    return {'signature': stage_signature(job, request, key),
            'sha256': {name: _fast_hash(Path(job) / name) for name in files}}


def valid_receipt(job, request, key, files, saved):
    try:
        if key in ('audio', 'separation') and not audio_valid(job, key, files, scan=not saved):
            return False
        if not saved:
            return True  # Legacy immutable requests: validate and migrate in place.
        return (saved['signature'] == stage_signature(job, request, key)
                and all(saved['sha256'].get(name) == _fast_hash(Path(job) / name) for name in files))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False
