"""Merge vocal projects with LibreSVIP and export separated audio with FFmpeg."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import io
import json
import logging
import math
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from uuid import uuid4


from vwa.app.common import atomic_json, cancelled, file_hash, resolve_tools, preserve_changed_file
from vwa.app.vwa_io import atomic_write_bytes, cached_file_hash, publish_without_overwrite
from vwa.preparation.artifact_cache import fingerprint
from vwa.preparation.preparation_languages import lyric_continuation
from vwa.formats.host_capabilities import inspect_project_capabilities, negotiate_expression, requested_expression
from vwa.tuning.expression_proposal import ExpressionProposal

REFERENCE_FORMAT_NOTICE = 'SVP、USTX 与 ACEP 写入各自支持的唱腔曲线；VPR、VSQX 支持力度与气声，其他格式按能力保留音高。'

SVP_LANGUAGES = {'zh': 'mandarin', 'yue': 'cantonese', 'ja': 'japanese', 'en': 'english'}
# Bank and program from Yamaha's English CYBER DIVA demonstration project.
ENGLISH_VSQX_VOICE = {'default_lang_id': 1, 'default_comp_id': 'BCLPDYL3MBTL2CD5',
                      'default_singer_name': 'CYBER_DIVA'}
ENGLISH_VSQX_PROGRAM = 4
JAPANESE_VSQX_VOICE = {'default_lang_id': 0, 'default_comp_id': 'BCX538C32N675365',
                       'default_singer_name': 'VY1V4'}


from vwa.formats.export_receipts import (
    PREPARATION_NATIVE_REFERENCE_FORMATS, audio_signature, cached_output, clean_base_request, commit_receipt, project_expression_request, project_signatures, read_receipts, _compact_receipt_value,
)
from vwa.preparation.workflow import REFERENCE_SELECTIONS, expression_options
from vwa.state.task_contract import STYLE_PROFILE_FILE, read_style_profile, style_profile_path
from vwa.formats.project_io import (
    library,
    read_ustx,
    ustx_playback as _ustx_playback,
    validate_export_options as validate_options,
    voices_for,
)


from vwa.tuning.tuning_expression_helpers import density_settings

STYLE_CANDIDATE_CACHE_VERSION = 5  # Bump when style candidate generation or style/pitch recipe semantics change.


def _style_target(job, request, baseline):
    from vwa.tuning.style_presets import VERSION as style_presets_version, detail_settings, settings
    from vwa.tuning.style_pitch import VERSION as style_pitch_version, enabled
    from vwa.tuning.tuning_plan_core import VERSION as tuning_plan_version
    from vwa.tuning.vocal_expression import ALGORITHM_VERSION as expression_algorithm_version

    preset, strength, scope = settings(request)
    signature = fingerprint([
        f'style-candidate-v{STYLE_CANDIDATE_CACHE_VERSION}',
        baseline['sha256'], preset, strength, scope, enabled(request),
        detail_settings(request.get('style_detail')),
        density_settings(request),
        (STYLE_CANDIDATE_CACHE_VERSION, style_presets_version, style_pitch_version,
         tuning_plan_version, expression_algorithm_version),
    ])
    return job / 'exports' / f'voices-style-{preset}-{signature[:10]}.svp', signature


def _style_active(request):
    from vwa.tuning.style_presets import settings
    preset,strength,_=settings(request)
    return preset!='none' and strength>0 and 'svp' in request.get('project_formats',[])


def _style_intact(job, request, receipts):
    active={name:item for name,item in receipts.items() if isinstance(item,dict)
        and item.get('kind')=='style_candidate' and item.get('active',True)}
    if not _style_active(request):
        return not active
    signature=project_signatures(job,request)['svp']
    baseline=cached_output(job,job/'exports/voices.svp',signature,receipts)
    if not baseline:return False
    path,signature=_style_target(job,request,baseline)
    return bool(cached_output(job,path,signature,receipts)) and set(active)=={path.relative_to(job).as_posix()}


def export_style(job, request):
    """Keep baseline SVP and style candidates separate, including on cache reuse."""
    from vwa.tuning.style_presets import settings,track_indices_for,detail_settings
    from vwa.tuning.tuning_engine import process_project
    from vwa.tuning.style_pitch import enabled
    preset,strength,scope=settings(request)
    job=Path(job).resolve();receipts=read_receipts(job)
    previous=[name for name,item in receipts.items() if isinstance(item,dict)
              and item.get('kind')=='style_candidate' and item.get('active',True)]
    def retire(keep=None):
        old=[name for name in previous if name!=keep]
        if old:
            for name in old:receipts[name]['active']=False
            atomic_json(job/'exports/receipts.json',receipts)
            from vwa.state.task_contract import retire_exports
            retire_exports(job,old)
    if not _style_active(request):
        retire()
        return {'status':'not_selected','preset':preset,'strength':strength,'scope':scope,'outputs':[]}
    baseline=cached_output(job,job/'exports/voices.svp',project_signatures(job,request)['svp'],receipts)
    if not baseline:raise ValueError('风格预设需要本次有效的原表现 SVP。')
    path,signature=_style_target(job,request,baseline)
    item=cached_output(job,path,signature,receipts)
    if item:
        from vwa.state.task_contract import index_export
        index_export(job,item,replace=True)
    else:
        source=job/'exports/voices.svp';original_hash=baseline['sha256']
        data=json.loads(source.read_text(encoding='utf-8-sig').rstrip('\x00'))
        result,transaction=process_project(data,{'performance_style':preset,'style_strength':strength,
            'track_indices':track_indices_for(data,scope),'expression_density':density_settings(request),
            'style_pitch':enabled(request),'style_detail':detail_settings(request.get('style_detail'))},cancel=lambda:cancelled(job))
        adaptation=dict(transaction['style'])
        adaptation['transaction']={key:value for key,value in transaction.items() if key!='style'}
        adaptation['expression_density']=transaction['expression_density']
        adaptation['stage_output_content_sha256']=adaptation.get('output_content_sha256')
        adaptation['output_content_sha256']=transaction['output_content_sha256']
        if adaptation['status']=='skipped':
            print('提示：本次风格没有可应用的参数通道，已跳过独立风格候选，原表现工程已保留。', flush=True)
            return {'status':'skipped','preset':preset,'strength':strength,'scope':scope,'outputs':[],
                    'reason':'本次风格没有可应用的参数通道，原表现工程已保留。'}
        pending=path.with_name(path.stem+'.pending.svp')
        try:
            atomic_json(pending,result)
            decoded=json.loads(pending.read_text(encoding='utf-8-sig'))
            if not isinstance(decoded, dict) or not isinstance(decoded.get('tracks'), list):
                raise ValueError('风格工程结构无效。')
            if file_hash(source)!=original_hash:raise ValueError('生成风格期间原表现工程发生变化。')
            if _style_target(job,request,baseline)[1]!=signature:raise ValueError('风格预设代码发生变化，请重试。')
            cancelled(job)
            preserved=preserve_changed_file(job,path,receipts.get(path.relative_to(job).as_posix(),{}).get('sha256'),file_hash(pending))
            pending.replace(path)
            item=commit_receipt(job,path,signature,receipts,kind='style_candidate',active=True,
                preset=preset,strength=strength,scope=scope,style_pitch=enabled(request),
                style_detail=detail_settings(request.get('style_detail')),baseline_sha256=original_hash,
                adaptation=adaptation,verified_notes=sum(len(t.get('mainGroup',{}).get('notes',[])) for t in result['tracks']))
            if preserved:
                item['preserved_copy']=preserved;atomic_json(job/'exports/receipts.json',receipts)
        finally:pending.unlink(missing_ok=True)
    retire(item['file'])
    status=item['adaptation']['status']
    print('已生成独立风格候选：'+item['adaptation']['label']+'，状态 '+status+'；原表现 SVP 已保留。',flush=True)
    if status=='partial':print('提示：部分参数通道保持原样，原因已记入风格回执。',flush=True)
    return {'status':status,'preset':preset,'strength':strength,'scope':scope,'outputs':[item]}


def _audio_voices(job, request):
    voices = list(voices_for(request))
    if (job / 'audio/instrumental.wav').is_file() or not request.get('imported_stems'):
        voices.append('instrumental')
    return tuple(voices)


def audio_inputs(job, request, receipts):
    """One bounded peak scan per input revision; all encoded stems share gain."""
    sources = {voice: job/'audio'/(voice+'.wav') for voice in _audio_voices(job, request)}
    hashes = {voice: file_hash(path) for voice, path in sources.items()}
    if request.get('wav_bit_depth', 'float32') == 'float32' and not any(
            fmt != 'wav' for fmt in request.get('audio_formats', ['wav'])):
        return hashes, 1.0, None
    import numpy as np
    import soundfile as sf
    saved = receipts.get('_audio_peaks', {})
    if not isinstance(saved,dict): saved = {}
    peaks = {}
    for voice, source in sources.items():
        item = saved.get(voice, {})
        peak = item.get('peak') if isinstance(item,dict) else None
        valid = (isinstance(item,dict) and item.get('sha256') == hashes[voice]
                 and type(peak) in (int,float) and math.isfinite(peak) and peak >= 0)
        if not valid:
            peak, frames, bad, total = 0.0, 0, 0, 0
            for block in sf.blocks(str(source),blocksize=65536,dtype='float32',always_2d=True):
                cancelled(job)
                total += block.size
                nonfinite = int(np.count_nonzero(~np.isfinite(block)))
                if nonfinite:
                    bad += nonfinite
                    block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
                frames += len(block)
                peak = max(peak,float(np.max(np.abs(block),initial=0)))
            if not frames: raise ValueError('音频没有有效采样：'+source.name)
            if bad:
                if bad / max(1, total) >= 0.01:
                    raise ValueError('音频包含大量无效采样，无法导出：'+source.name)
                print(f'提示：{source.name} 含 {bad} 个稀疏非有限采样，导出时已按 0 清洗。', flush=True)
            if file_hash(source) != hashes[voice]:
                raise ValueError('导出期间音频发生变化，请重试：'+source.name)
        peaks[voice] = {'sha256':hashes[voice], 'peak':peak}
    maximum = max(item['peak'] for item in peaks.values())
    gain = .95 / maximum if maximum > 1 else 1.0
    return hashes, gain, peaks


def _audio_output(source, fmt, depth):
    if fmt == 'wav' and depth == 'float32':
        return source
    return source.parents[1] / 'exports/audio' / (source.stem + '.' + fmt)


def outputs_intact(job, request):
    """Check selected outputs and their own inputs, rather than a stale format list."""
    job = Path(job)
    receipts = read_receipts(job)
    request = project_expression_request(request)
    try:
        if request.get('project_formats'):
            if vsqx_audio_required(job, request) and not cached_output(job, vsqx_audio_path(job), vsqx_audio_signature(job), receipts):
                return False
            signatures = project_signatures(job, request)
            base_signatures = _base_signatures(job, request)
            for fmt in request['project_formats']:
                item = cached_output(job, job / 'exports' / ('voices.' + fmt), signatures[fmt], receipts)
                if not item or (fmt in base_signatures and not _verified_base(job, item, base_signatures[fmt], receipts)):
                    return False
            report = json.loads((job / 'exports/report.json').read_text(encoding='utf-8'))
            profile = report.get('style_profile', {})
            if profile.get('status') not in ('ready', 'skipped'):
                return False
            if profile['status'] == 'ready' and not read_style_profile(job):
                return False
        if not _style_intact(job,request,receipts):
            return False
        if not request.get('audio_formats', ['wav']):
            return True
        depth = request.get('wav_bit_depth', 'float32')
        if 'wav' in request.get('audio_formats', ['wav']) and (job / 'exports/report.json').is_file():
            report = json.loads((job / 'exports/report.json').read_text(encoding='utf-8'))
            encoding = report.get('audio_encoding') if isinstance(report, dict) else None
            if isinstance(encoding, dict) and 'wav_bit_depth' in encoding and encoding['wav_bit_depth'] != depth:
                return False
        hashes, gain, _ = audio_inputs(job, request, receipts)
        for voice in _audio_voices(job, request):
            source = job / 'audio' / (voice + '.wav')
            source_hash = hashes[voice]
            for fmt in request.get('audio_formats', ['wav']):
                path = _audio_output(source, fmt, depth)
                if not cached_output(job, path, audio_signature(source_hash, fmt, gain, depth), receipts):
                    return False
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def project_output_options(fmt, language, *, svp_version='sv1_compat'):
    if fmt == 'acep':
        return {'lyric_language': {'ja': 'JPN', 'en': 'ENG'}.get(language, 'CHN')}
    if fmt == 'vprx':
        return {'default_lang_id': {'ja': 0, 'en': 1, 'zh': 4, 'yue': 4}[language]}
    if fmt == 'svp':
        if svp_version == 'sv2_native':
            return {
                'down_sample': 5,
                'language_override': SVP_LANGUAGES[language],
                'version_compatibility': 182,
            }
        return {
            'down_sample': 0,
            'language_override': SVP_LANGUAGES[language],
            'version_compatibility': 135,
        }
    if fmt == 'vsqx' and language == 'en':
        return ENGLISH_VSQX_VOICE.copy()
    if fmt == 'vsqx' and language == 'ja':
        return JAPANESE_VSQX_VOICE.copy()
    if fmt == 'tlpx':
        return {'version_compatibility': 1}
    return {}


def _note_key(note):
    return note.start_pos, note.length, note.key_number


def _vsqx_export_rows(root, project):
    """Match native note identities before restoring or verifying lyric data."""
    from collections import defaultdict, deque
    from vwa.formats.vsqx_adapter import _NAMES

    version = 3 if root.tag.endswith('}vsq3') else 4
    names = _NAMES[version]
    space = root.tag.split('}')[0] + '}'
    tracks = root.findall(space + 'vsTrack')
    singing = [track for track in project.track_list if hasattr(track, 'note_list')]
    if len(tracks) != len(singing):
        raise ValueError('VSQX 导出声部数量不一致。')
    # The pinned exporter starts its generated parts after a single pre-measure.
    origin = round(project.time_signature_list[0].bar_length())
    for track, reference in zip(tracks, singing):
        expected = defaultdict(deque)
        for note in reference.note_list:
            expected[_note_key(note)].append(note)
        rows = []
        for part in track.findall(space + names['part']):
            offset = int(part.findtext(space + names['tick'])) - origin
            for element in part.findall(space + 'note'):
                key = (offset + int(element.findtext(space + names['tick'])),
                       int(element.findtext(space + names['duration'])),
                       int(element.findtext(space + names['pitch'])))
                lyric = element.find(space + names['lyric'])
                phones = element.find(space + names['phoneme'])
                queue = expected.get(key)
                if not queue or lyric is None or phones is None:
                    raise ValueError('VSQX 导出音符位置、歌词或音素节点不一致。')
                rows.append((queue.popleft(), lyric, phones))
        if any(expected.values()):
            raise ValueError('VSQX 导出漏写音符。')
        yield rows


def _vsqx_lyrics(rows, language, *, adapt_continuations, english_phones):
    """Translate holds at the VSQX boundary, not in the source project.

    OpenUtau +~, +* and hyphen variants all represent a sustained vowel.
    In English, bare + and numbered +N can instead begin a new syllable.
    """
    texts = [note.lyric for note, _, _ in rows]
    if adapt_continuations:
        kinds = ('hold',) if language == 'en' else ('hold', 'syllable')
        texts = [
            '-' if lyric_continuation(text) in kinds else text for text in texts
        ]
    if language != 'en' or not english_phones:
        return texts, [None if not adapt_continuations or text != '-' else '-' for text in texts], []

    from vwa.formats.vocaloid_english import pronounce_notes, syllables_for

    if adapt_continuations:
        # Legacy/manual sources also use + as a plain hold. Recover that case
        # only when one syllable is attested; never guess over a numbered anchor.
        index = 0
        while index < len(rows):
            head = rows[index][0]
            end = head.start_pos + head.length
            cursor = index + 1
            bare = []
            numbered = False
            while cursor < len(rows):
                following = rows[cursor][0]
                kind = lyric_continuation(texts[cursor])
                if not kind or not 0 <= following.start_pos - end <= 1:
                    break
                if kind == 'syllable':
                    bare.append(cursor)
                numbered |= kind == 'anchor'
                end = following.start_pos + following.length
                cursor += 1
            if bare and not numbered and lyric_continuation(texts[index]) is None and len(syllables_for(texts[index])) == 1:
                for hold in bare:
                    texts[hold] = '-'
            index = cursor

    phones, issues = pronounce_notes([
        (note.start_pos, note.length, text)
        for (note, _, _), text in zip(rows, texts, strict=True)
    ])
    return texts, phones, issues


def restore_vsqx_lyrics(path, project, language, *, adapt_continuations=True, english_phones=True):
    """Restore ordinary lyrics and write native holds/English pronunciation."""
    tree = ET.parse(path)
    root = tree.getroot()
    namespace = root.tag.partition('}')[0].removeprefix('{')
    ET.register_namespace('', namespace)
    reviews, count = [], 0
    if language == 'en' and english_phones:
        voices = root.findall('./{*}vVoiceTable/{*}vVoice')
        singers = root.findall('./{*}vsTrack/{*}vsPart/{*}singer')
        if len(voices) != 1:
            raise ValueError('VSQX 导出缺少英文声库声明。')
        for element in voices + singers:
            element.find('{*}bs').text = str(ENGLISH_VSQX_VOICE['default_lang_id'])
            element.find('{*}pc').text = str(ENGLISH_VSQX_PROGRAM)
    elif language == 'ja':
        voices = root.findall('./{*}vVoiceTable/{*}vVoice')
        singers = root.findall('./{*}vsTrack/{*}vsPart/{*}singer')
        for element in voices + singers:
            bs = element.find('{*}bs')
            if bs is not None:
                bs.text = str(JAPANESE_VSQX_VOICE['default_lang_id'])
    for index, rows in enumerate(_vsqx_export_rows(root, project)):
        texts, phonemes, issues = _vsqx_lyrics(rows, language, adapt_continuations=adapt_continuations,
                                                english_phones=english_phones)
        for (_, lyric, field), text, phones in zip(rows, texts, phonemes, strict=True):
            lyric.text = text
            if phones is not None:
                field.text = phones
        count += len(rows)
        reviews.extend({'track': index, **issue} for issue in issues)
    tree.write(path, encoding='utf-8', xml_declaration=True)
    if language == 'en' and english_phones:
        return {'notes': count, 'review_count': len(reviews), 'reviews': reviews[:128]}


def verify_vsqx_export_lyrics(path, project, language, *, adapt_continuations=True, english_phones=True):
    """Check the final XML against the source identities and target lyric rules."""
    root = ET.parse(path).getroot()
    rows = list(_vsqx_export_rows(root, project))
    if language == 'en' and english_phones:
        voice = root.find('./{*}vVoiceTable/{*}vVoice')
        singers = root.findall('./{*}vsTrack/{*}vsPart/{*}singer')
        if (voice is None or voice.findtext('{*}id') != ENGLISH_VSQX_VOICE['default_comp_id']
                or len(singers) != sum(bool(track) for track in rows)
                or any((record.findtext('{*}bs'), record.findtext('{*}pc')) != ('1', str(ENGLISH_VSQX_PROGRAM))
                       for record in [voice, *singers])):
            raise ValueError('VSQX 英文声库声明回读不一致。')
    elif language == 'ja':
        records = root.findall('./{*}vVoiceTable/{*}vVoice') + root.findall('./{*}vsTrack/{*}vsPart/{*}singer')
        if any(el.findtext('{*}bs') != str(JAPANESE_VSQX_VOICE['default_lang_id']) for el in records):
            raise ValueError('VSQX 日文声库声明回读不一致。')
    for track in rows:
        lyrics, phonemes, _ = _vsqx_lyrics(track, language, adapt_continuations=adapt_continuations,
                                            english_phones=english_phones)
        for (_, lyric, field), text, phones in zip(track, lyrics, phonemes, strict=True):
            if (lyric.text or '') != text or phones is not None and field.text != phones:
                raise ValueError('VSQX 歌词或延音音素回读不一致。')


from vwa.formats.libresvip_compat import (
    protect_svp_continuations as protect_svp_continuations,
    svp_continuation_marker as svp_continuation_marker,
)


def adapt_midi_svp_lyrics(project):
    tracks = []
    for track in project.track_list:
        if not hasattr(track, 'note_list'):
            tracks.append(track)
            continue
        notes = []
        for note in track.note_list:
            marker = svp_continuation_marker(note.lyric)
            notes.append(note.model_copy(update={'lyric': marker}) if marker and marker != note.lyric else note)
        tracks.append(track.model_copy(update={'note_list': notes}))
    return project.model_copy(update={'track_list': tracks})


def english_project_lyric(fmt, text):
    if fmt == 'ustx' and text == '-':
        return '+~'
    if fmt == 'svp':
        if marker := svp_continuation_marker(text):
            return marker
        if marker := lyric_continuation(text):
            return '-' if marker == 'hold' else '+'
    return text


def english_svp_project(project):
    """Use Synthesizer V's syllable and sustain markers on a separate draft."""
    tracks, numbered = [], []
    for index, track in enumerate(project.track_list):
        if not hasattr(track, 'note_list'):
            tracks.append(track)
            continue
        notes = []
        for note in track.note_list:
            text = english_project_lyric('svp', note.lyric)
            if lyric_continuation(note.lyric) == 'anchor':
                numbered.append({'track': index, 'tick': note.start_pos, 'lyric': note.lyric})
            notes.append(note.model_copy(update={'lyric': text}) if text != note.lyric else note)
        tracks.append(track.model_copy(update={'note_list': notes}))
    return project.model_copy(update={'track_list': tracks}), numbered


def read_english_svp_lyrics(path, project, *, inserted_breaths=()):
    from vwa.tuning.vocal_expression import SV_QUARTER

    from collections import defaultdict, deque

    factor = SV_QUARTER // 480
    data = json.loads(path.read_bytes().removesuffix(b'\x00').decode('utf-8-sig'))
    native_tracks = []
    for index, track in enumerate(data['tracks']):
        ref = track['mainRef']
        if not ref.get('isInstrumental'):
            database = ref.get('database', {})
            if (database.get('languageOverride'), database.get('phonesetOverride')) != ('english', 'arpabet'):
                raise ValueError('SVP 导出未写入英文发音设置。')
            notes = defaultdict(deque)
            for note in track['mainGroup']['notes']:
                if (index, note) in inserted_breaths:
                    continue
                key = note['onset'] // factor, note['duration'] // factor, note['pitch']
                notes[key].append(note['lyrics'])
            native_tracks.append(notes)
    _read_native_lyrics(project, native_tracks, 'SVP')


def remove_pitch_data(path, fmt):
    """Remove explicit tuning data while retaining editor structure and notes."""
    if fmt == 'ustx':
        import yaml
        data = read_ustx(path)
        for part in data.get('voice_parts', []):
            part['curves'] = [curve for curve in part.get('curves', []) if curve.get('abbr') not in ('pitd','pbs')]
            for note in part.get('notes', []):
                note.pop('pitch', None)
                # Keep vibrato disabled without injecting depth/period presets.
                note['vibrato'] = {'length': 0}
        atomic_write_bytes(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode('utf-8'))
    elif fmt == 'svp':
        from vwa.analysis.pitch_accuracy import clear_explicit_pitch_scaffolding
        raw = path.read_bytes()
        data = json.loads(raw.removesuffix(b'\x00').decode('utf-8-sig'))
        groups = list(data.get('library', [])) + [track.get('mainGroup', {}) for track in data.get('tracks', [])]
        for group in groups:
            clear_explicit_pitch_scaffolding(group)
            parameters = group.get('parameters', {})
            parameters.pop('pitchDelta', None)
            for note in group.get('notes', []):
                attributes = note.get('attributes', {})
                for key in list(attributes):
                    if key.startswith(('tF0','dF0','pF0')):
                        attributes.pop(key)
        atomic_write_bytes(path, json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                           + (b'\x00' if raw.endswith(b'\x00') else b''))
    elif fmt == 'vsqx':
        tree = ET.parse(path)
        root = tree.getroot()
        namespace = root.tag.partition('}')[0].removeprefix('{')
        ET.register_namespace('',namespace)
        for parent in root.iter():
            for child in list(parent):
                if child.tag.rsplit('}',1)[-1] in ('cc','mCtrl') and any(
                    element.get('id') in ('P','S','PIT','PBS','pit','pbs') for element in child.iter()
                ):
                    parent.remove(child)
        buf = io.BytesIO()
        tree.write(buf, encoding='utf-8', xml_declaration=True)
        atomic_write_bytes(path, buf.getvalue())
    elif fmt in ('tlpx', 'tlp'):
        if fmt == 'tlpx':
            from vwa.app.common import ROOT, bundled_export_module
            cbor2 = bundled_export_module(ROOT, 'cbor2')
            data = cbor2.loads(path.read_bytes())
        else:
            data = json.loads(path.read_bytes().decode('utf-8-sig'))
        for track in data.get('tracks', ()):
            for part in track.get('parts', ()):
                if isinstance(part, dict) and part.get('type') == 'midi':
                    part['pitch'] = []
        if fmt == 'tlpx':
            # Preserve key order (version before tracks, type before notes) for TuneLab's sequential CBOR reader.
            atomic_write_bytes(path, cbor2.dumps(data, canonical=False))
        else:
            atomic_write_bytes(path, json.dumps(data, ensure_ascii=False, sort_keys=False).encode('utf-8'))


PCM16_FORMATS = frozenset(('vsqx', 'vpr', 'vprx', 'ccs'))
VOCALOID_PCM16_FORMATS = PCM16_FORMATS


def vsqx_audio_path(job):
    return job/'exports/voices.wavparts/instrumental.wav'


def vsqx_audio_required(job, request):
    return (bool(PCM16_FORMATS.intersection(request.get('project_formats',[])))
            and request.get('include_instrumental',True)
            and (job/'audio/instrumental.wav').is_file())


def vsqx_audio_signature(job):
    return fingerprint([1, file_hash(job/'audio/instrumental.wav'), 'pcm_s16le', 44100, 2])


def encode_pcm16_companion(source, pending, ffmpeg, run, check):
    """Write editor-compatible stereo audio, checking the decoded input and output."""
    import numpy as np
    import soundfile as sf

    peak, bad, total = 0., 0, 0
    for block in sf.blocks(str(source), blocksize=65536, dtype='float32', always_2d=True):
        check()
        total += block.size
        nonfinite = int(np.count_nonzero(~np.isfinite(block)))
        if nonfinite:
            bad += nonfinite
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
        peak = max(peak, float(np.max(np.abs(block), initial=0)))
    if bad:
        if bad / max(1, total) >= 0.01:
            raise ValueError('伴奏包含大量无效采样，无法导出。')
        print(f'提示：{Path(source).name} 含 {bad} 个稀疏非有限采样，导出时已按 0 清洗。', flush=True)
    gain = .95 / peak if peak > 1 else 1.
    run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-n', '-i', str(source),
         '-map', '0:a:0', '-vn', '-af', f'volume={gain:.12g}', '-ar', '44100',
         '-ac', '2', '-c:a', 'pcm_s16le', str(pending)])
    info, original = sf.info(str(pending)), sf.info(str(source))
    if (info.samplerate != 44100 or info.channels != 2 or info.subtype != 'PCM_16'
            or not info.frames or abs(info.frames - original.frames) > 16):
        raise ValueError('伴奏转换后的格式或时长不一致。')
    return gain


def prepare_vsqx_audio(job, request, receipts):
    from vwa.app.process_control import run_process
    source, destination = job/'audio/instrumental.wav', vsqx_audio_path(job)
    signature = vsqx_audio_signature(job)
    if saved := cached_output(job, destination, signature, receipts):
        from vwa.state.task_contract import index_export
        index_export(job, saved, replace=True)
        return saved
    destination.parent.mkdir(parents=True,exist_ok=True)
    pending = destination.with_name('instrumental.pending.wav')
    pending.unlink(missing_ok=True)
    try:
        gain = encode_pcm16_companion(
            source, pending, resolve_tools(request.get('tools', {}))['ffmpeg'],
            lambda command: run_process(command, job, 'export_vsqx_audio'), lambda: cancelled(job))
        if vsqx_audio_signature(job)!=signature: raise ValueError('导出期间伴奏发生变化，请重试。')
        cancelled(job)
        preserved = preserve_changed_file(job,destination,receipts.get(destination.relative_to(job).as_posix(),{}).get('sha256'),file_hash(pending))
        pending.replace(destination)
        result = commit_receipt(job,destination,signature,receipts,gain=gain)
        if preserved:
            result['preserved_copy']=preserved
            atomic_json(job/'exports/receipts.json',receipts)
        return result
    finally: pending.unlink(missing_ok=True)


# read_ustx re-exported from project_io above.


def english_ustx_input_options(language):
    if language != 'en':
        return {}
    return {'plus_handling_mode': 'polysyllabic', 'breath_lyrics': '', 'silence_lyrics': ''}


def _read_native_lyrics(project, native_tracks, label):
    singing = [track for track in project.track_list if hasattr(track, 'note_list')]
    if len(native_tracks) != len(singing):
        raise ValueError(label + ' 英文工程的声部回读不一致。')
    for native, track in zip(native_tracks, singing):
        for note in track.note_list:
            key = _note_key(note)
            queue = native.get(key)
            if not queue:
                raise ValueError(label + ' 英文工程的音符位置回读不一致。')
            note.lyric = queue.popleft()
        if any(native.values()):
            raise ValueError(label + ' 英文工程还有未匹配音符。')


def read_english_ustx_lyrics(path, project, *, ignored_lyrics=(), source_data=None):
    """Recover exact USTX text after import without reviving filtered notes."""
    from collections import defaultdict, deque

    tracks = {}
    data = read_ustx(path) if source_data is None else source_data
    for part in data.get('voice_parts', []):
        for note in part['notes']:
            if note['lyric'] in ignored_lyrics:
                continue
            rows = tracks.setdefault(part['track_no'], defaultdict(deque))
            key = (part['position'] + note['position'], note['duration'], note['tone'])
            rows[key].append(note['lyric'])
    _read_native_lyrics(project, [tracks[index] for index in sorted(tracks)], 'USTX')


def restore_english_ustx_lyrics(path, project):
    """Keep exact words and both continuation markers through LibreSVIP."""
    from collections import defaultdict, deque
    import yaml

    data = read_ustx(path)
    expected = defaultdict(deque)
    restored = 0
    for track_index, track in enumerate(project.track_list):
        for note in getattr(track, 'note_list', ()):
            key = (track_index, note.start_pos, note.length, note.key_number)
            expected[key].append(english_project_lyric('ustx', note.lyric))
            restored += 1
    for part in data.get('voice_parts', []):
        for note in part['notes']:
            key = (part['track_no'], part['position'] + note['position'], note['duration'], note['tone'])
            queue = expected.get(key)
            if not queue:
                raise ValueError('USTX 导出音符位置或时长与英文歌词来源不一致。')
            note['lyric'] = queue.popleft()
    if any(expected.values()):
        raise ValueError('USTX 导出漏写音符，无法保留完整的英文歌词。')
    atomic_write_bytes(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode('utf-8'))
    return restored


def portable_audio_reference(path, fmt, source):
    """Resolve probes absolutely, then serialize an editor-relative audio link."""
    base = path.parent/ 'voices.wavparts' if fmt=='vsqx' else path.parent
    relative = Path(os.path.relpath(source,base)).as_posix()
    count=0
    if fmt=='svp':
        raw=path.read_bytes();data=json.loads(raw.removesuffix(b'\x00').decode('utf-8-sig'))
        for track in data.get('tracks',[]):
            ref=track.get('mainRef',{})
            if ref.get('isInstrumental') and ref.get('audio'):
                ref['audio']['filename']=relative
                count+=1
        atomic_write_bytes(path, json.dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf-8')+(b'\x00' if raw.endswith(b'\x00') else b''))
    elif fmt=='ustx':
        import yaml
        data=read_ustx(path)
        for part in data.get('wave_parts',[]): part['relative_path']=relative;count+=1
        atomic_write_bytes(path, yaml.safe_dump(data,allow_unicode=True,sort_keys=False).encode('utf-8'))
    elif fmt=='vsqx':
        tree=ET.parse(path);root=tree.getroot()
        ET.register_namespace('',root.tag.partition('}')[0].removeprefix('{'))
        for element in root.iter():
            if element.tag.rsplit('}',1)[-1]=='filePath': element.text=relative;count+=1
        buf = io.BytesIO()
        tree.write(buf, encoding='utf-8', xml_declaration=True)
        atomic_write_bytes(path, buf.getvalue())
    if count!=1: raise ValueError(fmt.upper()+' 导出未保留伴奏，请检查导出日志。')


def _vsqx_pitch_draft(project, generated_tracks):
    """Leave generated tracks to the native PIT/PBS writer."""
    from libresvip.core.tick_counter import shift_tempo_list
    from libresvip.model.base import ParamCurve

    tracks, index = [], 0
    for track in project.track_list:
        if hasattr(track, 'note_list'):
            if index in generated_tracks:
                params = track.edited_params.model_copy(update={'pitch': ParamCurve()})
                track = track.model_copy(update={'edited_params': params})
            index += 1
        tracks.append(track)
    # The converter removes one bar on write; the file also has one pre-measure.
    first_bar = round(project.time_signature_list[0].bar_length())
    return project.model_copy(update={'track_list': tracks,
        'song_tempo_list': shift_tempo_list(project.song_tempo_list, 2 * first_bar)})


def _base_signatures(job, request):
    if request.get('export_pitch') or any(request.get(key) for key in REFERENCE_SELECTIONS):
        return project_signatures(job, clean_base_request(request))
    return {}


def _verified_base(job, item, signature, receipts):
    name = item.get('base_output', '')
    if not name.startswith('exports/base/') or Path(name).parent.as_posix() != 'exports/base':
        return None
    path = job / name
    if not path.resolve().is_relative_to(job.resolve() / 'exports/base'):
        return None
    return cached_output(job, path, signature, receipts)


def _base_path(destination, fmt, signature):
    path = destination / f'voices.{fmt}'
    if path.exists():
        path = destination / f'voices-{signature[:16]}.{fmt}'
        index = 1
        while path.exists():
            path = destination / f'voices-{signature[:16]}-{index}.{fmt}'
            index += 1
    return path


def _empty_expression_receipt(data, fmt, request):
    proposal = ExpressionProposal(strength=request.get('dynamics_strength', .6))
    capabilities = inspect_project_capabilities(data, fmt, sv2_native=request.get('svp_version') == 'sv2_native')
    return {'expression_proposal': proposal.summary(),
            'capability_negotiation': negotiate_expression(
                proposal, capabilities, requested=requested_expression(request), written=set())}


def _write_native_reference(path, job, request, tracks, fmt):
    from vwa.formats.project_io import native_adapter, read_source, score_layout
    from vwa.tuning.tuning_plan_core import settings
    from vwa.tuning.tuning_sources import (
        all_standard_vpr, apply_native_source, prepared_reference_source, reference_controls,
    )

    data = read_source(path).data
    _, layout = score_layout(data, fmt)
    vocals = [track for track in layout.tracks if not track.instrumental]
    mapped = list(zip(vocals, tracks, strict=True))
    indices = [track.index for track, _ in mapped if track.writable]
    details = {'reference_track_indices': [track.index for track in vocals], 'reference_channels': []}
    if not indices or not request['dynamics_strength']:
        details.update(_empty_expression_receipt(data, fmt, request))
        return details
    controls = reference_controls(fmt, vpr_standard=fmt == 'vpr' and all_standard_vpr(data['tracks'], indices))
    selected = {'reference_' + name: bool(request.get('reference_' + name, True)) for name in controls}
    phoneme_timing = fmt == 'ustx' and bool(request.get('reference_phoneme_timing', False))
    if not any(selected.values()) and not phoneme_timing:
        details.update(_empty_expression_receipt(data, fmt, request))
        return details
    options = settings({
        'expression_mode': 'reference', 'track_indices': indices,
        'dynamics_strength': request['dynamics_strength'],
        'reference_phoneme_timing': phoneme_timing,
        'reference_sources': [prepared_reference_source(job, track.index, row) for track, row in mapped
                              if track.index in indices],
        **selected,
    })
    options['requested_features'] = requested_expression({**selected, **request})
    cancel = lambda: cancelled(job)
    output, changes, skips, report = apply_native_source(
        data, fmt, layout, indices, options, cancel=cancel, progress=lambda message: print(message, flush=True),
        cache=job / 'temp/reference-features',
    )
    if output != data:
        adapter = native_adapter(fmt)
        if fmt in ('vpr', 'vprx'):
            candidate = path.with_name(f'{path.stem}.reference.{fmt}')
            try:
                with candidate.open('w+b') as stream:
                    adapter.write_candidate(path, stream, output, data, cancel=cancel)
                reread = read_source(candidate)
                if reread.data != output:
                    details.setdefault('warnings', []).append(
                        f'{fmt.upper()} 参考唱腔工程回读存在序列化差异，已保留可解析的导出文件。'
                    )
                candidate.replace(path)
            finally:
                candidate.unlink(missing_ok=True)
        else:
            atomic_write_bytes(path, adapter.encode(output, path.read_bytes()))
            reread = read_source(path)
            if reread.data != output:
                details.setdefault('warnings', []).append(
                    f'{fmt.upper()} 参考唱腔工程回读存在序列化差异，已保留可解析的导出文件。'
                )
    details.update(reference_channels=sorted({row['parameter'] for row in changes}),
                   expression_proposal=report['expression_proposal'],
                   capability_negotiation=report['capability_negotiation'],
                   native_reference=report, native_reference_changes=changes, native_reference_skips=skips)
    return details


def _project_report(job, request, outputs, tracks, companion):
    base_outputs = {item['file'].rsplit('.', 1)[-1]: item['base_output']
                    for item in outputs if item.get('base_output')}
    tier = expression_options({'export_pitch': False, **request})
    def bindings(indices, applied):
        return [{'voice': row['voice'], 'track_index': index, 'audio_path': f"audio/{row['voice']}.wav",
                 'applied_controls': applied.get(index, []),
                 **({'phoneme_report': row['phoneme_report']} if row.get('phoneme_report') else {})}
                for index, row in zip(indices, tracks, strict=True)]

    formats = {}
    receipts = {'capability_negotiation': {}, 'expression_proposal': {}}
    outputs = [dict(item) for item in outputs]
    for item in outputs:
        fmt = Path(item['file']).suffix[1:]
        primary = item.get('reference_dynamics' if fmt == 'svp' else 'native_reference', {})
        if tier['expression_tier'] == 'full_reference' and not (item.get('capability_negotiation')
                                                              or primary.get('capability_negotiation')):
            item.update(_empty_expression_receipt(None, fmt, {**request, **tier}))
        for key, by_format in receipts.items():
            if key in primary:
                item[key] = primary[key]
            if key in item:
                by_format[fmt] = item[key]
        if 'reference_track_indices' not in item:
            continue
        applied = {}
        if fmt == 'svp':
            reference = item.get('reference_dynamics', {})
            for index, row in zip(item.get('tuning_transaction', {}).get('track_indices', ()), reference.get('tracks', ())):
                applied[index] = [name for name, status in row.get('parameter_status', {}).items()
                                  if status['status'] == 'applied']
                if row.get('phoneme_timing_notes'):
                    applied[index].append('phoneme_timing')
                if row.get('inserted_breath_notes'):
                    applied[index].append('auto_breath')
        else:
            for row in item.get('native_reference_changes', []):
                applied.setdefault(row['track_index'], set()).add(row['parameter'])
            applied = {index: sorted(names) for index, names in applied.items()}
        formats[fmt] = bindings(item['reference_track_indices'], applied)
    handoff_tracks = formats.get('svp', bindings(range(len(tracks)), {}))
    reference = tier['expression_tier'] == 'full_reference' and any(
        not item['file'].endswith('.svp') for item in outputs)
    from vwa.tuning.tuning_expression_helpers import reference_detail_options
    return {'outputs': outputs, 'tracks': tracks, 'engine': 'LibreSVIP',
            **receipts,
            'pitch_requested': request.get('export_pitch', False), 'vsqx_audio': companion,
            'base_outputs': base_outputs,
            'reference_status': 'as_requested',
            'reference_notice': REFERENCE_FORMAT_NOTICE if reference else '',
            'reference_handoff': {'expression_tier': tier['expression_tier'],
                                  'dynamics_strength': tier['dynamics_strength'],
                                  **reference_detail_options(tier),
                                  'feature_cache_dir': 'temp/reference-features',
                                  'tracks': handoff_tracks, 'tracks_by_format': formats,
                                  'base_outputs': base_outputs}}


def export_projects(job, request):
    from vwa.analysis.transcription_quality import job_phoneme_reports, load_job_phonemes

    job=Path(job).resolve()
    request = project_expression_request(request)
    formats=request.get('project_formats',[])
    if not formats:
        return _project_report(job, request, [], [], None)
    validate_options(formats, [])
    english = request['language'] == 'en'
    english_options = english_ustx_input_options(request['language'])
    receipts = read_receipts(job)
    signatures = project_signatures(job, request)
    base_signatures = _base_signatures(job, request)
    companion = prepare_vsqx_audio(job,request,receipts) if vsqx_audio_required(job,request) else None
    existing = {fmt: cached_output(job, job / 'exports' / ('voices.' + fmt), signatures[fmt], receipts)
                for fmt in formats}
    from vwa.state.task_contract import index_export
    for item in existing.values():
        if item: index_export(job, item, replace=True)
    bases = {fmt: _verified_base(job, existing[fmt] or {}, signature, receipts)
             for fmt, signature in base_signatures.items()}
    if all(existing.values()) and all(bases.values()):
        try:
            previous = json.loads((job / 'exports/report.json').read_text(encoding='utf-8'))
            previous_project = previous.get('projects', {})
            prior_hashes = {row['file']: row['sha256'] for row in previous_project.get('outputs', ())}
            tracks = (previous_project.get('tracks') if all(
                prior_hashes.get(item['file']) == item['sha256'] for item in existing.values()) else None)
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            tracks = None
        if isinstance(tracks, list):
            return _project_report(job, request, [existing[fmt] for fmt in formats], tracks, companion)
    converters,Project,SingingTrack,InstrumentalTrack=library()
    from vwa.analysis.voice_roles import default_voice_title
    try:
        midi_summary = json.loads((job / 'midi/report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        midi_summary = {}
    voice_roles_map = (midi_summary.get('voice_roles') or {}).get('tracks') if isinstance(midi_summary, dict) else {}
    stem_labels = request.get('imported_stem_labels') if isinstance(request.get('imported_stem_labels'), dict) else {}
    voices=voices_for(request)
    projects=[]
    tracks=[]
    generated_tracks = {}
    pitch_requested = bool(request.get('export_pitch',False))
    for voice in voices:
        cancelled(job)
        folder=job/'midi' if voice=='vocals' else job/'midi'/voice
        path=folder/(voice+'.ustx')
        if not path.is_file():
            raise FileNotFoundError('缺少声部工程，请启用工程导出后重新提取 MIDI：'+str(path.name))
        absolute = folder/(voice+'.pitch.npz')
        metadata_path = folder/'report.json'
        metadata = json.loads(metadata_path.read_text(encoding='utf-8')) if metadata_path.is_file() else {}
        phoneme_report = next((candidate.relative_to(job).as_posix()
                               for candidate in job_phoneme_reports(job, voice)
                               if candidate.is_file() and load_job_phonemes(job, voice, report_path=candidate)), None)
        pitch_hash = file_hash(absolute) if pitch_requested and absolute.is_file() else None
        expected_pitch_hash = metadata.get('output_sha256',{}).get('pitch.npz')
        if pitch_requested and metadata.get('pitch_source')=='absolute_rmvpe' and (
                pitch_hash is None or expected_pitch_hash != pitch_hash):
            raise ValueError('连续音高缓存缺失或已改变，请重新提取 MIDI。')
        # A manually edited native score retains its own tuning. New unedited
        # results use the measured f0 instead of a simulated USTX base curve.
        unchanged = pitch_requested and metadata.get('native_sha256',{}).get('ustx') == file_hash(path)
        raw_pitch = unchanged and pitch_hash is not None and expected_pitch_hash == pitch_hash
        project=converters['ustx'].load(path, {'import_pitch':pitch_requested and not raw_pitch,'import_instrumental_track':False,
            'plus_handling_mode':'monosyllabic' if request['language']=='zh' else 'polysyllabic', **english_options})
        if english:
            read_english_ustx_lyrics(path, project)
        vocal=[track for track in project.track_list if isinstance(track,SingingTrack)]
        if not vocal:
            vocal=[SingingTrack(title=voice)]
        if raw_pitch:
            from vwa.analysis.pitch_accuracy import load_pitch, absolute_curve
            if len(vocal) != 1:
                raise ValueError('连续音高缓存与声部无法一一对应，请重新提取 MIDI。')
            measure = load_pitch(absolute)
            if measure.source_sha256 != expected_pitch_hash:
                raise ValueError('导出期间连续音高缓存已改变，请重试。')
            playback = _ustx_playback(project)
        for track in vocal:
            pitch_source = None
            if raw_pitch:
                # Generate once before the protected VSQX controller pass. All
                # writers consume the same phrase boundaries and voiced samples.
                pitch_source = absolute_curve(track, playback, measure,
                                              stabilize_intonation=request['stabilize_pitch_intonation'],
                                              target_mode='absolute_controls')
            if unchanged and (raw_pitch or metadata.get('pitch_curve_requested') is True):
                generated_tracks[len(tracks)] = measure if raw_pitch else None
            if not pitch_requested:
                track.edited_params.pitch.points.root.clear()
            for note in track.note_list:
                note.pronunciation=None
            track.title = default_voice_title(voice, labels=stem_labels, roles=voice_roles_map)
            role_entry = (voice_roles_map or {}).get(voice) if isinstance(voice_roles_map, dict) else None
            tracks.append({'voice':voice,'title':track.title,'notes':len(track.note_list),
                           'pitch_source':pitch_source,
                           **({'role': role_entry.get('role'), 'role_label': role_entry.get('role_label')}
                              if isinstance(role_entry, dict) and role_entry.get('role') else {}),
                           **({'phoneme_report': phoneme_report} if phoneme_report else {}),
                           'pitch_points':sum(point.y!=-100 for point in track.edited_params.pitch.points.root)})
        project.track_list=vocal
        projects.append(project)
    merged=Project.merge_projects(projects) if len(projects)>1 else projects[0]
    destination=job/'exports'
    destination.mkdir(exist_ok=True)
    instrumental=job/'audio/instrumental.wav'
    if request.get('include_instrumental',True) and instrumental.is_file():
        merged.track_list.append(InstrumentalTrack(title='Instrumental',audio_file_path=str(instrumental),offset=0))
    def write_project(fmt, path, score, pitch_requested, *, clean=False, base_output=None):
        cancelled(job)
        pending_name = f'{path.stem}.{uuid4().hex}.pending.{fmt}' if clean else f'{path.stem}.pending.{fmt}'
        pending = path.with_name(pending_name)
        svp_version = request.get('svp_version', 'sv1_compat')
        if svp_version not in ('sv1_compat', 'sv2_native'):
            raise ValueError('SVP 导出版本无效。')
        options = project_output_options(fmt, request['language'], svp_version=svp_version)
        audio_source = vsqx_audio_path(job) if fmt in PCM16_FORMATS and companion else instrumental
        if fmt == 'ccs':
            from vwa.formats.project_convert_compat import prepare_ccs_project
            score = prepare_ccs_project(score, request['language'])
        for track in score.track_list:
            if isinstance(track,InstrumentalTrack): track.audio_file_path=str(audio_source)
        signature = base_signatures[fmt] if clean else signatures[fmt]
        check_request = clean_base_request(request) if clean else request
        inserted_breaths = []
        try:
            vsqx_score = score
            vsqx_safety = None
            if fmt == 'vsqx':
                from vwa.formats.vocaloid_pitch import prepare_vsqx_notes
                vsqx_score, vsqx_safety = prepare_vsqx_notes(score, cancel=lambda: cancelled(job))
            protected_vsqx = fmt=='vsqx' and pitch_requested and bool(generated_tracks)
            playback = _ustx_playback(vsqx_score) if protected_vsqx else None
            draft = _vsqx_pitch_draft(playback, generated_tracks) if protected_vsqx else (vsqx_score if fmt == 'vsqx' else score)
            details = {'kind': 'clean_base'} if clean else {}
            if vsqx_safety is not None and (vsqx_safety['adjusted_count'] or vsqx_safety['conflict_count']):
                details['vsqx_note_safety'] = vsqx_safety
                if vsqx_safety['adjusted_count']:
                    print(f"VSQX 音符防重叠：已缩短 {vsqx_safety['adjusted_count']} 处微重叠音符（≤{vsqx_safety['max_overlap_ticks']} tick），保留原起音与歌词。", flush=True)
                if vsqx_safety['conflict_count']:
                    print(f"VSQX 音符重叠提示：检测到 {vsqx_safety['conflict_count']} 处同刻或大跨度重叠，已保持原样，详见导出回执。", flush=True)
            if fmt == 'svp' and not clean:
                details['svp_version'] = svp_version
            if pitch_requested and any(value is not None for value in generated_tracks.values()):
                details['pitch_target_mode'] = 'absolute_controls'
            if not clean and request.get('expression_tier') == 'full_reference':
                details['reference_channels'] = []
            if base_output:
                details['base_output'] = base_output
            if english and fmt == 'svp':
                draft, numbered = english_svp_project(draft)
                if numbered:
                    details['numbered_continuations'] = numbered
            if fmt == 'svp':
                protect_svp_continuations()
            ds_skipped_rests = 0
            if fmt in ('ust', 'ds'):
                singing_only = [t for t in draft.track_list if isinstance(t, SingingTrack)]
                if singing_only: draft = draft.model_copy(update={'track_list': [singing_only[0]]})
            if fmt == 'ds':
                from vwa.formats.project_convert_compat import prepare_diffsinger_project
                draft, dict_name, ds_skipped_rests, _ds_warns = prepare_diffsinger_project(draft, language=request['language'])
                options = {**options, 'dict_name': dict_name}
            if fmt in ('ufdata', 'acep', 'ustx', 'tlpx', 'tlp'):
                # USTX always uses 1920 ticks, these writers use the actual meter.
                from libresvip.core.tick_counter import shift_tempo_list
                width = round(draft.time_signature_list[0].bar_length())
                if width != 1920:
                    draft = draft.model_copy(deep=True)
                    draft.song_tempo_list = shift_tempo_list(_ustx_playback(draft).song_tempo_list, width)
                    for voice_track in draft.track_list:
                        if isinstance(voice_track, SingingTrack):
                            curve = voice_track.edited_params.pitch.points
                            curve.root = [pt._replace(x=pt.x + width - 1920)
                                          if 0 <= pt.x < 1073741823 else pt for pt in curve.root]
            converters[fmt].dump(pending,draft,options)
            if fmt in ('svp', 'ustx', 'vsqx') and request.get('include_instrumental',True) and instrumental.is_file(): portable_audio_reference(pending,fmt,audio_source)
            if english and fmt == 'ustx': details['english_lyric_notes'] = restore_english_ustx_lyrics(pending, merged)
            if fmt=='vsqx':
                pronunciation = restore_vsqx_lyrics(pending, vsqx_score, request['language'])
                if pronunciation:
                    details['english_pronunciation'] = pronunciation
                    if pronunciation['review_count']: print(f"VSQX 英文发音需核对 {pronunciation['review_count']} 处，位置见导出回执。", flush=True)
                if protected_vsqx:
                    from vwa.formats.vocaloid_pitch import write_vsqx_pitch
                    details['pitch_protection'] = write_vsqx_pitch(pending, playback, generated_tracks, cancel=lambda:cancelled(job))
                    if any(row['status']=='partial' for row in details['pitch_protection']['tracks']): print('VSQX 音高保护：重叠音符和无法编码的音高保持默认弯音，详见导出回执。',flush=True)
            if not pitch_requested:
                remove_pitch_data(pending,fmt)
            if fmt == 'ufdata':
                from vwa.formats.project_convert_compat import normalize_ufdata_pitch, verify_ufdata_pitch_output
                stats = normalize_ufdata_pitch(pending, draft, strip_pitch=not pitch_requested)
                verify_ufdata_pitch_output(json.loads(pending.read_bytes()),
                                           expected_tracks_with_pitch=stats['expected_tracks_with_pitch'],
                                           strip_pitch=not pitch_requested)
                details['ufdata_pitch'] = stats
            if fmt=='svp' and not clean:
                from vwa.tuning.tuning_engine import legacy_export
                original=pending.read_bytes()
                data=json.loads(original.decode('utf-8-sig').rstrip('\x00'))
                lib_ids = {g.get('uuid') for g in data.get('library', []) if isinstance(g, dict) and g.get('uuid')}
                for tr in data.get('tracks', []):
                    mg = tr.get('mainGroup')
                    mr = tr.get('mainRef')
                    if (isinstance(mg, dict) and isinstance(mr, dict) and not mr.get('isInstrumental')
                            and mg.get('uuid') and mr.get('groupID') not in lib_ids):
                        mr['groupID'] = mg['uuid']
                if pitch_requested and svp_version == 'sv1_compat':
                    from vwa.analysis.pitch_accuracy import soften_svp_pitch_delta
                    details['pitch_delta_softening'] = soften_svp_pitch_delta(data)
                details['reference_track_indices'] = [
                    i for i, track in enumerate(data['tracks']) if not track.get('mainRef', {}).get('isInstrumental')]
                data, expression_details = legacy_export(data,job,request,tracks,cancel=lambda:cancelled(job))
                details.update(expression_details)
                primary = details.get('reference_dynamics', {})
                for index, row in zip(details['tuning_transaction']['track_indices'], primary.get('tracks', ())):
                    inserted_breaths.extend((index, note) for note in row.get('inserted_breath_notes', []))
                details['reference_channels'] = sorted({
                    name for row in primary.get('tracks', ())
                    for name, status in row.get('parameter_status', {}).items() if status['status'] == 'applied'
                } | ({'br'} if inserted_breaths else set()) | (
                    {'phonemeDuration', 'phonemeStrength'} if any(
                        row.get('phoneme_timing_notes') for row in primary.get('tracks', ())) else set()
                ))
                if project_signatures(job,request)['svp']!=signatures['svp']:
                    raise ValueError('调音处理期间来源或配置发生变化，请重试。')
                pending.write_bytes(json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')+
                                    (b'\x00' if original.endswith(b'\x00') else b''))
                from vwa.formats.svp_adapter import decode
                decoded_svp = decode(pending.read_bytes())
                if not isinstance(decoded_svp, dict) or not isinstance(decoded_svp.get('tracks'), list):
                    raise ValueError('参考唱腔 SVP 工程结构无效。')
                if decoded_svp != data:
                    details.setdefault('warnings', []).append('SVP 参考唱腔回读存在数值格式差异，已保留可解析的导出工程。')
                density=details['expression_density']
                print('SVP 参数采样：'+density['status']+'，新增 '+str(density['added_points'])+' 个点。',flush=True)
                if density['unsupported_nonlinear_controls']:
                    print('提示：已有非线性编辑器曲线保持原样，回执已记录未加密通道。',flush=True)
            if (not clean and request.get('expression_tier') == 'full_reference'
                    and fmt in PREPARATION_NATIVE_REFERENCE_FORMATS):
                details.update(_write_native_reference(pending, job, request, tracks, fmt))
                if project_signatures(job, request)[fmt] != signature:
                    raise ValueError('调音处理期间来源或配置发生变化，请重试。')
            loaded=converters[fmt].load(pending,{'import_pitch':not protected_vsqx,'import_instrumental_track':False,
                                               **(english_options if fmt == 'ustx' else {})})
            base_expected=(len(draft.track_list[0].note_list) if fmt in ('ust', 'ds') and draft.track_list else sum(item['notes'] for item in tracks))
            expected=max(0, base_expected - ds_skipped_rests)
            actual=sum(len(track.note_list) for track in loaded.track_list if isinstance(track,SingingTrack))
            if expected > 0 and actual <= 0:
                raise ValueError(f'{fmt.upper()} 导出结果为空，请查看导出日志。')
            if actual != expected:
                details['expected_notes'] = expected
                if fmt == 'musicxml':
                    msg = f'MUSICXML 记谱量化提示：源音符 {expected} 个，回读 {actual} 个（跨小节连音/记谱规整属正常现象）。'
                else:
                    msg = f'{fmt.upper()} 回读音符数差异：源音符 {expected} 个，实得 {actual} 个（已保留有效导出文件，请核对）。'
                details.setdefault('warnings', []).append(msg)
                print(msg, flush=True)
            if fmt == 'vsqx':
                try:
                    verify_vsqx_export_lyrics(pending, vsqx_score, request['language'])
                except ValueError as exc:
                    details.setdefault('warnings', []).append(f'VSQX 歌词回读差异提示：{exc}')
            elif fmt == 'svip':
                from vwa.formats.libresvip_compat import svip_continuation_marker
                expected_tracks = [track for track in draft.track_list if isinstance(track, SingingTrack)]
                actual_tracks = [track for track in loaded.track_list if isinstance(track, SingingTrack)]
                if len(expected_tracks) != len(actual_tracks):
                    details.setdefault('warnings', []).append(
                        f'SVIP 回读声部数量差异（源 {len(expected_tracks)}，实得 {len(actual_tracks)}）。'
                    )
                else:
                    for exp_track, act_track in zip(expected_tracks, actual_tracks, strict=True):
                        exp_notes = [n for n in exp_track.note_list if n.lyric or n.pronunciation]
                        if len(exp_notes) != len(act_track.note_list):
                            details.setdefault('warnings', []).append(
                                f'SVIP 回读音符数量差异（源 {len(exp_notes)}，实得 {len(act_track.note_list)}）。'
                            )
                            break
                        if any(svip_continuation_marker(e.lyric) == '-' and (a.lyric != '-' or a.pronunciation)
                               for e, a in zip(exp_notes, act_track.note_list, strict=True)):
                            details.setdefault('warnings', []).append('SVIP 部分连音歌词回读存在差异，请在编辑器内复核。')
                            break
            elif english and fmt in ('ustx', 'svp'):
                try:
                    if fmt == 'ustx': read_english_ustx_lyrics(pending, loaded)
                    else: read_english_svp_lyrics(pending, loaded, inserted_breaths=inserted_breaths)
                    actual_lyrics = [sorted((*_note_key(note), note.lyric) for note in track.note_list) for track in loaded.track_list if isinstance(track, SingingTrack)]
                    expected_lyrics = [sorted((*_note_key(note), english_project_lyric(fmt, note.lyric)) for note in track.note_list) for track in merged.track_list if isinstance(track, SingingTrack)]
                    if actual_lyrics != expected_lyrics:
                        details.setdefault('warnings', []).append(fmt.upper() + ' 英文歌词回读存在差异，已保留导出工程。')
                except ValueError as exc:
                    details.setdefault('warnings', []).append(f'{fmt.upper()} 英文歌词回读差异提示：{exc}')
            if protected_vsqx:
                clock = [(tempo.position, tempo.bpm) for tempo in playback.song_tempo_list]
                read_clock = [(tempo.position, tempo.bpm) for tempo in loaded.song_tempo_list]
                if len(clock) != len(read_clock) or any(t != rt or abs(bpm - rbpm) > .011
                        for (t,bpm),(rt,rbpm) in zip(clock,read_clock)):
                    details.setdefault('warnings', []).append('VSQX 音高保护的导出速度回读存在微小偏差，已保留导出工程。')
            cancelled(job)
            if clean:
                if project_signatures(job, check_request)[fmt] != signature:
                    raise ValueError('导出期间来源或配置发生变化，请重试。')
                if not publish_without_overwrite(pending, path):
                    raise FileExistsError(path)
                return commit_receipt(job, path, signature, receipts, verified_notes=actual, **details)
            if request.get('auto_harmony_mode', 'none') != 'none':
                from vwa.tuning.harmony_native import apply_auto_harmony
                details.update(apply_auto_harmony(pending, request['auto_harmony_mode']))
                actual += details.get('harmony_note_count', 0)
                cancelled(job)
            preserved = preserve_changed_file(job,path,receipts.get(path.relative_to(job).as_posix(),{}).get('sha256'),file_hash(pending))
            pending.replace(path)
            item = commit_receipt(job, path, signature, receipts, verified_notes=actual, **details)
            if preserved:
                receipts[path.relative_to(job).as_posix()]['preserved_copy'] = preserved
                atomic_json(job/'exports/receipts.json',receipts)
            if 'reference_dynamics' in details:
                # Keep fresh caller measurements separate from the compact cache.
                return {**item, 'reference_dynamics': details['reference_dynamics']}
            return item
        finally:
            pending.unlink(missing_ok=True)

    outputs = []
    clean_score = None
    for fmt in formats:
        item = existing[fmt]
        base = bases.get(fmt)
        if fmt in base_signatures and not base:
            folder = destination / 'base'
            if not folder.resolve().is_relative_to(job.resolve()):
                raise ValueError('纯音符底稿必须保存在任务目录内。')
            folder.mkdir(exist_ok=True)
            signature = base_signatures[fmt]
            base = next((verified for name, row in receipts.items()
                         if row.get('kind') == 'clean_base' and name.endswith('.' + fmt)
                         and (verified := _verified_base(job, {'base_output': name}, signature, receipts))), None)
            if base is None:
                if clean_score is None:
                    clean_score = merged.model_copy(deep=True)
                    for track in clean_score.track_list:
                        if isinstance(track, SingingTrack):
                            track.edited_params = type(track.edited_params)()
                base = write_project(fmt, _base_path(folder, fmt, signature), clean_score, False, clean=True)
        base_output = base['file'] if base else None
        if not item or item.get('base_output') != base_output:
            item = write_project(fmt, destination / ('voices.' + fmt), merged, pitch_requested, base_output=base_output)
        outputs.append(item)
    return _project_report(job, request, outputs, tracks, companion)


def export_audio(job, request):
    from vwa.app.process_control import run_process
    formats=request.get('audio_formats',['wav'])
    if not formats:
        return []
    depth = request.get('wav_bit_depth', 'float32')
    pcm = {'pcm16': ('pcm_s16le', 'PCM_16'), 'pcm24': ('pcm_s24le', 'PCM_24')}
    if depth != 'float32' and depth not in pcm:
        raise ValueError('Invalid WAV bit depth')
    destination=job/'exports/audio'
    destination.mkdir(parents=True,exist_ok=True)
    voices=_audio_voices(job, request)
    codec={'flac':['-c:a','flac','-sample_fmt','s32','-compression_level','8'],
           'mp3':['-c:a','libmp3lame','-q:a','2'], 'ogg':['-c:a','libvorbis','-q:a','5']}
    if depth in pcm:
        codec['wav'] = ['-c:a', pcm[depth][0]]
    outputs=[]
    receipts=read_receipts(job)
    hashes, gain, peaks = audio_inputs(job, request, receipts)
    if peaks is not None and receipts.get('_audio_peaks') != peaks:
        receipts['_audio_peaks'] = peaks
        atomic_json(job/'exports/receipts.json',receipts)
    gain_db = 20 * math.log10(gain)
    if gain < 1:
        print(f'编码分轨统一应用 {gain_db:.2f} dB 峰值衰减，保持声部之间的音量关系。增益已记录在导出报告中。',flush=True)
    for voice in voices:
        source=job/'audio'/(voice+'.wav')
        source_hash=hashes[voice]
        missing=[]
        selected={}
        for fmt in formats:
            cancelled(job)
            path = _audio_output(source, fmt, depth)
            signature = audio_signature(source_hash, fmt, gain, depth)
            selected[fmt]=cached_output(job,path,signature,receipts)
            if selected[fmt]:
                from vwa.state.task_contract import index_export
                index_export(job, selected[fmt], replace=True)
                continue
            if path == source:
                selected[fmt]=commit_receipt(job,path,signature,receipts)
            else:
                missing.append((fmt,path,path.with_name(voice+'.pending.'+fmt),signature))
        if missing:
            # One decode per stem; each encoder receives the same original PCM.
            command=[resolve_tools(request['tools'])['ffmpeg'],'-hide_banner','-loglevel','error','-y','-i',str(source)]
            for fmt,path,pending,signature in missing:
                command.extend(['-map','0:a:0','-vn'])
                if gain < 1: command.extend(['-af',f'volume={gain:.17g}:precision=double'])
                command.extend([*codec[fmt],str(pending)])
            try:
                run_process(command,job,'export_'+voice)
                import soundfile as sf
                source_info=sf.info(str(source))
                for fmt,path,pending,signature in missing:
                    info=sf.info(str(pending))
                    if fmt == 'wav' and (info.format not in ('WAV', 'WAVEX') or info.subtype != pcm[depth][1]):
                        raise ValueError('Unexpected WAV encoding: ' + path.name)
                    tolerance = 16 if fmt in ('wav', 'flac') else max(round(source_info.samplerate * 0.25), round(source_info.frames * 0.02))
                    if info.samplerate!=source_info.samplerate or info.channels!=source_info.channels or abs(info.frames-source_info.frames)>tolerance:
                        raise ValueError('音频导出的采样率、声道或时长不一致：'+path.name)
                    cancelled(job)
                    preserved = preserve_changed_file(job,path,receipts.get(path.relative_to(job).as_posix(),{}).get('sha256'),file_hash(pending))
                    pending.replace(path)
                    details = {'wav_bit_depth': depth} if fmt == 'wav' else {}
                    selected[fmt]=commit_receipt(job,path,signature,receipts,gain=gain,gain_db=gain_db,**details)
                    if preserved:
                        selected[fmt]['preserved_copy'] = preserved
                        atomic_json(job/'exports/receipts.json',receipts)
            finally:
                for fmt,path,pending,signature in missing:
                    pending.unlink(missing_ok=True)
        for fmt in formats:
            path = _audio_output(source, fmt, depth)
            if not path.is_file() or path.stat().st_size==0:
                raise ValueError('音频导出未生成有效文件：'+path.name)
            outputs.append(selected[fmt])
        if 'wav' in formats:
            retired = []
            if depth == 'float32':
                stale_path = destination / (voice + '.wav')
                stale_rel = stale_path.relative_to(job).as_posix()
                if stale_path.is_file():
                    stale_path.unlink(missing_ok=True)
                if isinstance(receipts.get(stale_rel), dict) and receipts[stale_rel].get('active', True):
                    receipts[stale_rel]['active'] = False
                    retired.append(stale_rel)
            else:
                internal_rel = source.relative_to(job).as_posix()
                if isinstance(receipts.get(internal_rel), dict) and receipts[internal_rel].get('active', True):
                    receipts[internal_rel]['active'] = False
                    retired.append(internal_rel)
            if retired:
                atomic_json(job / 'exports/receipts.json', receipts)
                from vwa.state.task_contract import retire_exports
                retire_exports(job, retired)
    return outputs


def export_job(job, request):
    job=Path(job).resolve()
    validate_options(request.get('project_formats',[]),request.get('audio_formats',['wav']))
    from vwa.state.task_contract import register_calibration
    register_calibration(job, request)
    project=export_projects(job,request)
    styles=export_style(job,request)
    audio=export_audio(job,request)
    (job/'exports').mkdir(exist_ok=True)
    gain = next((item['gain'] for item in audio if 'gain' in item), 1.)
    report={'projects':project,'styles':styles,'audio':audio,'timeline_offset_seconds':0,'cache_schema':3,
            'base_outputs':project['base_outputs'],'reference_handoff':project['reference_handoff'],
            'style_profile': export_style_profile(job, request, project),
            'audio_encoding':{'wav_bit_depth':request.get('wav_bit_depth','float32'),'gain':gain,'gain_db':20*math.log10(gain),
                              'policy':'shared_peak_headroom','original_wav_preserved':True}}
    atomic_json(job/'exports/report.json', _compact_receipt_value(report))
    print('工程与分轨音频导出完成。',flush=True)
    return report


def _style_snapshot_name(job, request):
    try:
        info = json.loads((job / 'source-info.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        info = {}
    if not isinstance(info, dict):
        info = {}
    title = request.get('source_title') or info.get('title') or request.get('title')
    singer = request.get('singer_candidate') or info.get('singer_candidate')
    parts = [' '.join(value.split()) for value in (title, singer) if isinstance(value, str) and value.strip()]
    return (' · '.join(dict.fromkeys(parts)) or job.name)[:80].strip()


def export_style_profile(job, request, project):
    """Publish a job-local style snapshot as an optional Preparation output."""
    formats = {Path(row['file']).suffix: row for row in project['outputs']}
    source = next((formats[ext] for ext in ('.svp', '.ustx', '.vpr', '.vsqx', '.acep', '.vprx', '.ufdata')
                   if ext in formats), None)
    if source is None:
        return {'status': 'skipped', 'reason': 'no_reference_project'}
    try:
        tracks = {row['voice']: handoff for row, handoff in
                  zip(project['tracks'], project['reference_handoff']['tracks'], strict=True) if row['notes'] > 0}
        if not tracks.keys() & {'lead', 'vocals'}:
            return {'status': 'skipped', 'reason': 'no_vocal_notes'}
        for voice in ('lead', 'vocals'):
            audio = style_profile_path(job, f'audio/{voice}.wav')
            if voice in tracks and audio.is_file():
                break
        else:
            return {'status': 'skipped', 'reason': 'no_reference_audio'}
        from vwa.tuning import style_authoring

        track_index = tracks[voice]['track_index']
        project_path = style_profile_path(job, source.get('base_output') or source['file'])
        feature_cache = style_profile_path(job, 'temp/reference-features')
        source_hashes = {'project_sha256': cached_file_hash(project_path), 'audio_sha256': cached_file_hash(audio)}
        profile = style_authoring.extract_prepared_style(
            project_path, audio, track_index=track_index, voice=voice,
            voice_mode=request.get('voice_mode', 'dual'), name=_style_snapshot_name(job, request),
            feature_cache=feature_cache, cancel=lambda: cancelled(job),
        )
        if profile['status'] != 'ready':
            return {'status': 'skipped', 'reason': profile.get('reason') or 'unusable_reference'}
        profile.update(audio_path=audio.relative_to(job).as_posix(), track_index=track_index,
                       project_path=project_path.relative_to(job).as_posix(), voice=voice, **source_hashes)
        # Keep the library identity stable when a repeat export learns the same style.
        try:
            previous = read_style_profile(job)
        except (OSError, ValueError, KeyError, TypeError):
            previous = {}
        prior_recipe = previous.get('recipe', {})
        if (previous.get('project_path') == profile['project_path'] and previous.get('audio_path') == profile['audio_path']
                and prior_recipe.get('payload') == profile['recipe']['payload']
                and previous.get('evidence') == profile['evidence']):
            profile['recipe']['id'] = prior_recipe['id']
        path = style_profile_path(job, STYLE_PROFILE_FILE)
        cancelled(job)
        atomic_json(path, profile)
        return {'file': STYLE_PROFILE_FILE, 'sha256': file_hash(path), **{
            key: profile[key] for key in ('status', 'span', 'quality_tier', 'source_purity', 'channels', 'suggested_name')
        }}
    except InterruptedError:
        raise
    except Exception as error:
        # Model/runtime failures are optional here, including when resuming an older job.
        logging.getLogger(__name__).warning('Prepared style skipped (%s): %s', type(error).__name__, error)
        return {'status': 'skipped', 'reason': 'extraction_failed'}


if __name__=='__main__':
    from vwa.tuning.style_presets import PRESETS
    parser=argparse.ArgumentParser()
    parser.add_argument('--job',required=True,type=Path)
    parser.add_argument('--performance-style',choices=tuple(PRESETS))
    parser.add_argument('--style-strength',type=float)
    parser.add_argument('--style-scope',choices=('lead','all_vocals'))
    parser.add_argument('--style-pitch',action=argparse.BooleanOptionalAction,default=None)
    parser.add_argument('--style-detail',type=json.loads)
    args=parser.parse_args()
    options=json.loads((args.job/'request.json').read_text(encoding='utf-8'))
    for key in ('performance_style','style_strength','style_scope','style_pitch','style_detail'):
        if getattr(args,key) is not None:options[key]=getattr(args,key)
    export_job(args.job,options)
