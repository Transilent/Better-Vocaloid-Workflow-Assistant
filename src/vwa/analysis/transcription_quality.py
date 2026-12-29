"""Syllable boundaries and evidence-based repairs for generated transcriptions."""
import copy
import json
import math
from pathlib import Path
from vwa.analysis.vocal_analyzer import energy_frames, verify_acoustic_pitch

ALGORITHM_VERSION = 15
PAUSE_LIMIT = .15
CONSONANT_LIMIT = .35
_state = {}
_installed = False
_UNVOICED_PHONES = {
    'ja': frozenset('p t k s sh ch ts f h cl'.split()),
    'zh': frozenset('p t k s sh ch c q f h x'.split()),
    'yue': frozenset('p t k s f h c z'.split()),
}


def _pitch_step(result, start, end, key, lane):
    """Fit two constant voiced regions, allowing the transition to be off-center."""
    import numpy as np
    from vwa.analysis.vocal_structure import local_score_scale, scale_aware_target

    step = result.time_step_seconds
    a, b = max(0, math.ceil(start / step)), math.ceil(end / step)
    values = np.asarray(result.midi_pitch[a:b], dtype=float)
    voiced = np.isfinite(values)
    if result.voiced_mask is not None:
        voiced &= result.voiced_mask[a:b]
    frames = np.flatnonzero(voiced) + a
    values = values[voiced]
    minimum = math.ceil(.09 / step)
    cuts = np.arange(minimum, len(values) - minimum + 1)
    cuts = cuts[(frames[cuts] * step >= start + .08) & (frames[cuts] * step <= end - .08)]
    if not len(cuts):
        return None
    # Total sum of squares is fixed. Maximize the explained sum of squares.
    sums = np.cumsum(values)
    left_sum = sums[cuts - 1]
    explained = left_sum**2 / cuts + (sums[-1] - left_sum)**2 / (len(values) - cuts)
    cut = cuts[np.argmax(explained)]
    left, right = values[:cut], values[cut:]
    low, high = float(np.median(left)), float(np.median(right))
    if (abs(high - low) < 2 or abs(right[0] - left[-1]) < .5
            or np.median(abs(left - low)) >= .45
            or np.median(abs(right - high)) >= .45):
        return None
    split = float(frames[cut] * step)
    if (abs(high - key) <= .65 and low < key - 1
            and (end - start < .42 or np.all(np.diff(left) >= 0))):
        return None
    scale = local_score_scale(lane, start, end, window=16.) if len(lane) >= 10 else None
    first = scale_aware_target(low, split - start, scale)
    second = max(0, min(127, scale_aware_target(high, end - split, scale)))
    if second == key or abs(second - first) < 2:
        return None
    return split, second


def build_transcription_review_items(notes, *, voice='lead', pitch_result=None,
                                     aligned_phonemes=None, coverage_gaps=None,
                                     pitch_spike_hints=None, audio_path=None,
                                     reference_lyrics='', quality_report=None,
                                     falsetto_series=None, breaths=None, harmony_reference_notes=None,
                                     reference_cues=None, bpm=120., confirmed_phrases=None, language='zh'):
    """Build bounded, inspection-only findings from available acoustic evidence."""
    import numpy as np
    from types import SimpleNamespace
    from dataclasses import asdict
    from vwa.analysis.phrase_segmenter import segment_vocal_phrases
    from vwa.analysis.score_matching import detect_harmony_phrases, inspect_score_anomalies
    from vwa.analysis.vocal_structure import local_score_scale, note_body_median_pitch, scale_aware_target
    def field(row, name, default=None):
        return row.get(name, default) if isinstance(row, dict) else getattr(row, name, default)

    normalized = []
    for row in notes:
        normalized.append({'start': float(field(row, 'start', field(row, 'onset', 0))),
                           'end': float(field(row, 'end', field(row, 'offset', 0))),
                           'pitch': int(round(field(row, 'pitch', 0))),
                           'lyric': str(field(row, 'lyric', '') or '')})
    lane = [SimpleNamespace(**n, center_midi=n['pitch']) for n in normalized]
    reference = [SimpleNamespace(start=field(n, 'start', field(n, 'onset')),
                                 end=field(n, 'end', field(n, 'offset')), pitch=field(n, 'pitch'))
                 for n in harmony_reference_notes or ()]
    reference.sort(key=lambda n: n.start)
    protected = detect_harmony_phrases(lane, reference)
    priority = {'score_anomaly': 6, 'octave_or_pitch': 0, 'ghost_note': 1, 'over_segmented': 2,
                'under_segmented': 3, 'lyric_suspect': 4, 'short_ornament': 5,
                'falsetto_flip': 5, 'mild_pitch_offset': 5}
    findings = {}
    extras = []

    def add(index, category, reason, action, severity='medium', note=None):
        row = normalized[index] if index is not None else note
        tier = 'secondary' if category in ('score_anomaly', 'short_ornament', 'falsetto_flip', 'mild_pitch_offset') else 'high'
        item = {**row, 'id': f'{voice}:{index if index is not None else "gap:" + str(row["start"])}',
                'voice': voice, 'note_index': index, 'tier': tier, 'category': category,
                'severity': severity, 'reason': reason, 'secondary_tags': [], 'suggested_action': action}
        if index is None:
            extras.append(item)
        elif index not in findings:
            findings[index] = item
        else:
            previous = findings[index]
            if priority[category] < priority[previous['category']]:
                item['secondary_tags'] = [previous['category'], *previous['secondary_tags']]
                findings[index] = item
            elif category != previous['category'] and category not in previous['secondary_tags']:
                previous['secondary_tags'].append(category)

    def pitch_action(value, original):
        pitch = int(round(value)); delta = pitch - original
        label = ('降八度 (-12)' if delta == -12 else '升八度 (+12)' if delta == 12
                 else f'改为 {("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")[pitch % 12]}{pitch // 12 - 1}')
        return {'type': 'set_pitch', 'pitch': pitch, 'delta': delta, 'label': label}

    phones = aligned_phonemes or []
    review_energy = None
    if audio_path and Path(audio_path).is_file():
        try:
            e_times, e_db, _ = energy_frames(audio_path)
            if len(e_times) >= 8:
                review_energy = (e_times, e_db)
        except Exception:
            review_energy = None
    if pitch_result is not None and phones:
        values = np.asarray(pitch_result.midi_pitch).copy()
        mask = (np.isfinite(values) if pitch_result.voiced_mask is None
                else np.asarray(pitch_result.voiced_mask, dtype=bool).copy())
        step = pitch_result.time_step_seconds
        for phone in phones:
            if field(phone, 'kind') == 'unvoiced_consonant' or field(phone, 'unvoiced', False):
                left = max(0, math.ceil(field(phone, 'start', 0) / step))
                right = min(len(mask), math.ceil(field(phone, 'end', 0) / step))
                mask[left:right] = False
        pitch_result = SimpleNamespace(midi_pitch=values, voiced_mask=mask, time_step_seconds=step)
    summaries = []
    for n in lane:
        if pitch_result is not None and n.end - n.start >= .14:
            summary = note_body_median_pitch(pitch_result.midi_pitch, pitch_result.time_step_seconds,
                                             n.start, n.end, voiced_mask=pitch_result.voiced_mask)
        else:
            summary = _pitch_summary(pitch_result, n.start, n.end)
        summaries.append(summary)
        if summary and summary['count']:
            n.center_midi = summary['median']
    if reference or voice == 'backing':
        protected.update(detect_harmony_phrases(lane, reference or lane))
    for i, note in enumerate(normalized):
        start, end, key = note['start'], note['end'], note['pitch']
        duration = end - start
        summary = summaries[i]
        # A genuine step takes precedence over correcting the whole note to its longer half.
        transition = _pitch_step(pitch_result, start, end, key, lane) if pitch_result is not None and duration >= .18 else None
        if transition:
            split, second = transition
            add(i, 'under_segmented', '音符内存在持续变音',
                {'type': 'split_note', 'split_time': split, 'second_pitch': second, 'label': '在变音处拆分'})
        elif i not in protected and summary and summary['count'] and summary['mad'] < 1.0:
            delta = abs(summary['median'] - key)
            if delta >= 1.2:
                scale = local_score_scale(lane, start, end, window=16.) if len(lane) >= 10 else None
                target = max(0, min(127, scale_aware_target(summary['median'], duration, scale)))
                if target == key:
                    delta = 0.
            if delta >= 2.5:
                add(i, 'octave_or_pitch', '稳定音高与音符不一致', pitch_action(target, key), 'high')
            elif delta >= 1.2:
                add(i, 'mild_pitch_offset', '稳定音高略有偏差', pitch_action(target, key), 'low')
        overlap_breath = any(field(b, 'start', 0) < end and field(b, 'end', 0) > start for b in (breaths or []))
        if duration < .09 and ((summary is not None and summary['fraction'] < .35) or overlap_breath):
            add(i, 'ghost_note', '短音符缺少有声支持', {'type': 'delete_note', 'high_confidence': overlap_breath or bool(summary and summary['fraction'] < .1), 'label': '删除碎音'}, 'high')
        elif duration < .06 and summary and summary['fraction'] >= .7:
            add(i, 'short_ornament', '短音符有有声音高支持', {'type': 'review_only', 'label': '定位核对'}, 'low')
        if i + 1 < len(normalized):
            nxt = normalized[i + 1]
            continuation = nxt['lyric'] in ('-', '+') or (nxt['lyric'].lower() in ('a', 'e', 'i', 'o', 'u') and nxt['lyric'].lower() == note['lyric'].lower())
            unvoiced = any(field(p, 'start', 0) <= nxt['start'] < field(p, 'end', 0) and
                           (field(p, 'unvoiced', False) or field(p, 'kind') == 'unvoiced_consonant') for p in phones)
            boundary = _pitch_summary(pitch_result, max(start, end - .04), min(nxt['end'], nxt['start'] + .04))
            if (0 <= nxt['start'] - end <= .025 and abs(key - nxt['pitch']) <= 1 and continuation
                    and min(duration, nxt['end'] - nxt['start']) < .14 and not unvoiced
                    and boundary and boundary['fraction'] >= .8 and boundary.get('spread', 99) < 1.5):
                add(i, 'over_segmented', '连续有声段可能被拆分', {'type': 'merge_next', 'partner_index': i + 1, 'partner_start': nxt['start'], 'partner_end': nxt['end'], 'label': '合并为单音符'})
        if duration >= .45 and review_energy is not None and (i not in findings or findings[i]['category'] != 'under_segmented'):
            dip_splits = detect_rearticulation_splits(
                SimpleNamespace(onset=start, offset=end, pitch=key),
                review_energy, pitch_result,
            )
            if dip_splits:
                add(i, 'under_segmented', '同音高长音内存在明显能量谷，可能合并了相邻重起音',
                    {'type': 'review_only', 'seconds': round(dip_splits[0], 4), 'label': '定位核对'})
        if reference_lyrics and any('\u3040' <= c <= '\u9fff' for c in reference_lyrics) and note['lyric'].strip().lower() in ('', 'a'):
            add(i, 'lyric_suspect', '歌词可能为占位内容', {'type': 'edit_lyric', 'label': '修改歌词'})
        for window in (quality_report or {}).get('alignment_retries', []):
            if not window.get('accepted') and window.get('start', end) < end and window.get('end', start) > start:
                add(i, 'lyric_suspect', '歌词对齐存在未解决的压缩区间', {'type': 'edit_lyric', 'label': '修改歌词'})
        for transition in (falsetto_series or []):
            time = field(transition, 'time', -1)
            if start < time < end and field(transition, 'confidence', 0) >= .8:
                add(i, 'falsetto_flip', '音符跨越真假声转换', {'type': 'review_only', 'label': '定位核对'}, 'low')
                break
    gaps = coverage_gaps or []
    if isinstance(gaps, dict):
        gaps = gaps.get('gaps', [])
    for gap in gaps:
        evidence = gap.get('pitch_evidence') or {}
        if gap.get('status') == 'voiced_uncovered' and gap['end'] - gap['start'] >= .1 and evidence.get('median') is not None:
            row = {'start': float(gap['start']), 'end': float(gap['end']), 'pitch': int(round(evidence['median'])), 'lyric': str(gap.get('lyric', ''))}
            add(None, 'missed_syllable', '有声歌词未覆盖', {'type': 'insert_note', **row, 'label': '补回音符'}, note=row)
    score = SimpleNamespace(lanes=[SimpleNamespace(id=voice, name=voice, notes=lane)])
    by_time = {(round(n.start, 3), n.pitch): i for i, n in enumerate(lane)}
    warned = set()
    for flag in inspect_score_anomalies(score)['anomalies']:
        i = by_time[flag['start'], flag['pitch']]
        if i in protected or i in warned or i-1 in warned or len(warned) >= 8:
            continue
        if flag['kind'] == 'range' and any(0 <= j < len(lane) and abs(lane[j].pitch-lane[i].pitch) < 5
                                           for j in (i-1, i+1)):
            continue
        warned.add(i)
        add(i, 'score_anomaly', flag['detail'], {'type': 'review_only', 'label': '定位核对'}, 'low')
    phrases = segment_vocal_phrases(normalized, track_id=voice, cues=reference_cues, raw_text=reference_lyrics,
                                    language=language, breaths=breaths, bpm=bpm, confirmed_phrases=confirmed_phrases,
                                    energy=review_energy[1] if review_energy else None,
                                    energy_frame_sec=float(review_energy[0][1]-review_energy[0][0]) if review_energy else .01)
    items = list(findings.values()) + extras
    items.sort(key=lambda item: (item['tier'] != 'high', {'high': 0, 'medium': 1, 'low': 2}[item['severity']], item['start'], item['id']))
    truncated = len(items) > 60
    items = items[:60]
    counts = {}
    for item in items:
        center = (item['start'] + item['end']) / 2
        phrase = min(phrases, key=lambda p: max(p.start-center, center-p.end, 0), default=None)
        item['phrase_id'] = phrase.phrase_id if phrase else ''
        counts[item['category']] = counts.get(item['category'], 0) + 1
    high = sum(item['tier'] == 'high' for item in items)
    return {'items': items, 'phrases': [asdict(p) for p in phrases], 'summary': {'total': len(items), 'high_count': high,
            'secondary_count': len(items) - high, 'by_category': counts,
            'auto_cleanable_ghost_count': sum(item['category'] == 'ghost_note' and item['suggested_action']['high_confidence'] for item in items),
            'truncated': truncated}}


def expand_reference_match(text, phonetic, reference_text, reference_phonetic, cursor=0):
    """Restore only internal omitted syllables between strong reference anchors."""
    import numpy as np
    query = text.split() if isinstance(text,str) else list(text)
    target = reference_text.split() if isinstance(reference_text,str) else list(reference_text)
    phones = reference_phonetic.split() if isinstance(reference_phonetic,str) else list(reference_phonetic)
    if len(query)<5 or len(target)!=len(phones) or any(len(x)!=1 for x in query+target):
        return text,phonetic,cursor,0
    n,m=len(query),len(target)
    scores=np.zeros((n+1,m+1),dtype=float);scores[:,0]=np.arange(n+1)*4
    trace=np.zeros((n+1,m+1),dtype='int8')
    for i in range(1,n+1):
        for j in range(1,m+1):
            choices=(scores[i-1,j-1]+(0 if query[i-1]==target[j-1] else 4),
                     scores[i,j-1]+1,scores[i-1,j]+4)
            kind=min(range(3),key=choices.__getitem__)
            scores[i,j]=choices[kind];trace[i,j]=kind
    best=float(scores[n,1:].min())
    candidates=[j for j in range(1,m+1) if scores[n,j]==best]
    endings=sorted(candidates,key=lambda end:(end<cursor,abs(end-cursor)))
    for end in endings:
        i,j=n,end;matches=[]
        while i>0 and j>0:
            kind=int(trace[i,j])
            if kind==0:
                if query[i-1]==target[j-1]:matches.append((i-1,j-1))
                i-=1;j-=1
            elif kind==1:j-=1
            else:i-=1
        matches.reverse()
        if len(matches)<max(5,math.ceil(n*.9)) or matches[0][0]!=0 or matches[-1][0]!=n-1:
            continue
        start,stop=matches[0][1],matches[-1][1]+1
        extra=stop-start-n
        # Longer phrases may lose several short words, including the second
        # word after an intact first anchor. Only internal holes are eligible;
        # prefixes/suffixes outside the recognized span remain unassigned.
        limit = min(8,n//3) if n>=8 else min(4,max(1,n//4))
        if not 0<extra<=limit:
            continue
        # Short queries require two anchors per side. A long, >=90% matching
        # query can anchor one missing pair near its beginning/end. Reject long
        # runs of absent text rather than forcing a whole unsung lyric line.
        holes=[index for index in range(start,stop) if index not in {r for q,r in matches}]
        minimum = 1 if n>=8 else 2
        if any(sum(r<h for q,r in matches)<minimum or sum(r>h for q,r in matches)<minimum for h in holes):
            continue
        if n>=8 and any(holes[i+2]==h+2 for i,h in enumerate(holes[:-2])):
            continue
        return ' '.join(target[start:stop]),' '.join(phones[start:stop]),stop,extra
    return text,phonetic,cursor,0


def _syllable_boundaries(words, tokens, game, language):
    """Consume every lexical token, including failed/zero-duration alignments."""
    ignored = game._NON_SINGABLE_WORD_TOKENS
    durations, voiced, lyrics = [], [], []
    last, token_index = 0., 0
    for index, word in enumerate(words):
        if word.text in ignored:
            if word.end > last:
                durations.append(float(word.end - last)); voiced.append(0); lyrics.append('')
                last = float(word.end)
            continue
        lyric = tokens[token_index] if token_index < len(tokens) else word.text
        token_index += 1
        start = game._find_word_nucleus_start(word, language)
        if start is None:
            if word.end > last:
                durations.append(float(word.end - last)); voiced.append(0); lyrics.append('')
                last = float(word.end)
            continue
        start = max(last, float(start))
        end = float(word.end)
        if index + 1 < len(words) and words[index + 1].text not in ignored:
            following = game._find_word_nucleus_start(words[index + 1], language)
            # A consonant belongs to the following word, not to a phrase
            # pause. Its nucleus can start >150 ms after the previous vowel.
            if (following is not None and 0 <= following - end <= CONSONANT_LIMIT
                    and words[index + 1].start - word.end <= .04):
                end = float(following)
        if end <= start:
            continue
        if start > last:
            durations.append(start - last); voiced.append(0); lyrics.append('')
        durations.append(end - start); voiced.append(1); lyrics.append(str(lyric))
        last = end
    return durations, voiced, lyrics


def chinese_boundaries(words, tokens, game):
    return _syllable_boundaries(words,tokens,game,'zh')


def japanese_boundaries(words, tokens, game):
    return _syllable_boundaries(words,tokens,game,'ja')


def collapsed_windows(words, game, language='zh'):
    """Locate clusters of collapsed nuclei near an unexplained alignment gap."""
    lexical = [i for i, word in enumerate(words) if word.text not in game._NON_SINGABLE_WORD_TOKENS]
    windows = []
    consumed = -1
    for position, index in enumerate(lexical):
        if position <= consumed:
            continue
        word = words[index]
        nucleus = game._find_word_nucleus_start(word, language)
        if nucleus is None or word.end - nucleus >= .045:
            continue
        nearby = lexical[position:position + 5]
        collapsed = sum((start := game._find_word_nucleus_start(words[i], language)) is not None
                        and words[i].end - start < .045 for i in nearby)
        region = words[index:nearby[-1] + 1]
        unexplained_gap = any(w.text in game._NON_SINGABLE_WORD_TOKENS and w.end - w.start >= .20 for w in region)
        if collapsed < 2 or not unexplained_gap:
            continue
        # Include enough following words to anchor the new alignment. A
        # narrow crop can simply push the same error onto its final word.
        last = min(len(lexical) - 1, position + 7)
        while last > position + 4 and words[lexical[last]].end - word.start > 6:
            last -= 1
        if last - position < 4:
            continue
        windows.append((index, lexical[last]))
        consumed = last
    return windows


def alignment_coverage(words, game, language='zh'):
    tokens = [w.text for w in words if w.text not in game._NON_SINGABLE_WORD_TOKENS]
    durations, flags, _ = _syllable_boundaries(words, tokens, game, language)
    return sum(flag and duration >= .06 for duration, flag in zip(durations, flags))


def retry_collapsed_alignment(model, directory, predictions, language, native_run,
                              cancel_checker=None, use_phoneme_g2p=False):
    """Retry only suspicious local Chinese/Cantonese windows, using the loaded TiFA model."""
    import logging
    from vwa.app.vwa_io import resilient_tempdir
    from pathlib import Path
    import soundfile as sf
    from inference.API import game_api as game
    if language not in ('zh', 'yue') or use_phoneme_g2p:
        return []
    audit = []
    # Retry inference replaces these lists. Restore the original run before
    # optional TextGrid export or the next voice reuses the same model.
    saved = {key: getattr(model, key, None) for key in ('dataset', 'predictions', 'alignment_errors', 'dataset_errors')}
    try:
        for stem, prediction in predictions.items():
            if len(audit) >= 8:
                break
            words = prediction[2]
            for first, last in reversed(collapsed_windows(words, game, language)):
                if len(audit) >= 8:
                    break
                if cancel_checker and cancel_checker():
                    raise InterruptedError('音节重对齐已取消。')
                original = list(words[first:last + 1])
                lexical = [w for w in original if w.text not in game._NON_SINGABLE_WORD_TOKENS]
                start, end = max(0., original[0].start - .08), min(float(prediction[1]), original[-1].end + .02)
                entry = {'chunk': stem, 'start': start, 'end': end,
                         'before_usable': alignment_coverage(original, game, language), 'accepted': False}
                try:
                    with resilient_tempdir(prefix='vwa-align-retry-') as folder:
                        with sf.SoundFile(str(Path(directory)/(stem+'.wav'))) as audio:
                            rate = audio.samplerate
                            audio.seek(round(start * rate))
                            samples = audio.read(round((end-start)*rate), dtype='float32', always_2d=True).mean(axis=1)
                        sf.write(folder/'retry.wav', samples, rate)
                        (folder/'retry.lab').write_text(' '.join(w.text for w in lexical), encoding='utf-8')
                        retried = native_run(model, folder, language=language, cancel_checker=cancel_checker)
                    candidate = retried.get('retry')
                    replacement = copy.deepcopy(candidate[2]) if candidate else []
                    for word in replacement:
                        word.start += start; word.end += start
                        for phone in word.phonemes:
                            phone.start += start; phone.end += start
                    bounded = []
                    lower, upper = original[0].start, original[-1].end
                    for word in replacement:
                        phones = [phone for phone in word.phonemes if phone.end > lower and phone.start < upper]
                        for phone in phones:
                            phone.start = max(lower, phone.start)
                            phone.end = min(upper, phone.end)
                        if phones:
                            word.phonemes = phones
                            word.start, word.end = phones[0].start, phones[-1].end
                            bounded.append(word)
                    replacement = bounded
                    names = [w.text for w in replacement if w.text not in game._NON_SINGABLE_WORD_TOKENS]
                    score = alignment_coverage(replacement, game, language)
                    entry['after_usable'] = score
                    if (names == [w.text for w in lexical] and score >= entry['before_usable'] + 2
                            and all(w.end > w.start for w in replacement)):
                        words[first:last + 1] = replacement
                        entry['accepted'] = True
                        logging.getLogger(__name__).info('音节重对齐：%s %.2f–%.2f s，可用音节 %d → %d',
                            stem, start, end, entry['before_usable'], score)
                except (ValueError, KeyError, IndexError, OSError) as error:
                    entry['error'] = type(error).__name__ + ': ' + str(error)
                audit.append(entry)
    finally:
        for key, value in saved.items():
            if value is not None:
                setattr(model, key, value)
            elif hasattr(model, key):
                delattr(model, key)
    return audit


def connect_phrase_notes(notes, syllables):
    """Close short within-phrase articulation gaps without bridging rests."""
    changes = []
    for left, right in zip(notes, notes[1:]):
        gap = right.onset - left.offset
        if not .001 < gap <= CONSONANT_LIMIT:
            continue
        previous = [i for i, u in enumerate(syllables) if u['start'] < left.offset and u['end'] > left.onset]
        following = [i for i, u in enumerate(syllables) if u['start'] < right.offset and u['end'] > right.onset]
        if not previous or not following:
            continue
        a, b = previous[-1], following[0]
        if a == b or (b == a + 1 and syllables[b]['start'] - syllables[a]['end'] <= .08):
            changes.append({'start': left.onset, 'old_end': left.offset, 'new_end': right.onset})
            left.offset = right.onset
    return changes


def retry_voiced_pauses(model, outcome, chunks, sr, pitch, native_run, cancel_checker=None, audio_path=None,
                        language='zh'):
    """Re-align short phrases when TiFA labels a measured sung vowel as SP.

    Uses existing recognized phonemes and the already loaded TiFA model. It
    neither guesses lyric timing nor bridges an acoustically silent rest.
    """
    import numpy as np
    from vwa.app.vwa_io import resilient_tempdir
    import soundfile as sf
    from inference.API import game_api as game
    if pitch is None or not outcome:
        return []
    step = pitch.time_step_seconds
    def voiced(chunk,a,b):
        left=max(0,math.ceil((chunk['offset']+a)/step))
        right=min(len(pitch.midi_pitch),math.ceil((chunk['offset']+b)/step))
        if right<=left:return 0.
        valid=np.isfinite(pitch.midi_pitch[left:right])
        if pitch.voiced_mask is not None:valid &= pitch.voiced_mask[left:right]
        return float(valid.mean())
    def missing(words,chunk):
        return sum((w.end-w.start)*voiced(chunk,w.start,w.end) for w in words
            if w.text in game._NON_SINGABLE_WORD_TOKENS and w.end-w.start>=.2)
    saved = {key:getattr(model,key,None) for key in ('dataset','predictions','alignment_errors','dataset_errors')}
    audit,budget=[],0.
    try:
        for index,chunk in enumerate(chunks):
            stem='chunk_'+str(index)
            prediction=outcome.pred_dict.get(stem)
            if not prediction:continue
            words=prediction[2]
            # Work right-to-left so earlier index ranges stay valid.
            windows=[]
            for pos,w in enumerate(words):
                if (w.text not in game._NON_SINGABLE_WORD_TOKENS or w.end-w.start<.25
                        or voiced(chunk,w.start+.02,w.end-.02)<.8):continue
                if pos==0 or pos+1==len(words):continue
                if (words[pos-1].text in game._NON_SINGABLE_WORD_TOKENS
                        or words[pos+1].text in game._NON_SINGABLE_WORD_TOKENS):continue
                sample=chunk['waveform'][round(w.start*sr):round(w.end*sr)]
                if not len(sample) or float(np.mean(sample**2))<1e-7:continue
                quiet=[k for k,q in enumerate(words) if q.text in game._NON_SINGABLE_WORD_TOKENS
                    and q.end-q.start>=.1 and voiced(chunk,q.start,q.end)<.35]
                first=max([k+1 for k in quiet if k<pos],default=0)
                last=min([k-1 for k in quiet if k>pos],default=len(words)-1)
                while first<pos and words[first].text in game._NON_SINGABLE_WORD_TOKENS:first+=1
                while last>pos and words[last].text in game._NON_SINGABLE_WORD_TOKENS:last-=1
                lexical=[q for q in words[first:last+1] if q.text not in game._NON_SINGABLE_WORD_TOKENS]
                if not 3<=len(lexical)<=16 or words[last].end-words[first].start>6.:continue
                if not any(a<=pos<=b for a,b in windows):windows.append((first,last))
            for first,last in reversed(windows):
                if len(audit)>=8:break
                if cancel_checker and cancel_checker():raise InterruptedError('局部歌词对齐已取消。')
                original=list(words[first:last+1]);lexical=[w for w in original if w.text not in game._NON_SINGABLE_WORD_TOKENS]
                for margin in (.15,.17,.13,.25):
                    if len(audit)>=8:break
                    duration = sf.info(str(audio_path)).duration if audio_path else len(chunk['waveform'])/sr
                    start=max(-chunk['offset'] if audio_path else 0.,original[0].start-margin)
                    end=min(duration-chunk['offset'] if audio_path else duration,original[-1].end+margin)
                    if budget+end-start>32.:continue
                    budget+=end-start
                    entry={'chunk':stem,'start':start+chunk['offset'],'end':end+chunk['offset'],
                        'context_seconds':margin, 'before_voiced_pause':round(missing(original,chunk),4),'accepted':False}
                    try:
                        with resilient_tempdir(prefix='vwa-phrase-retry-') as folder:
                            if audio_path:
                                with sf.SoundFile(str(audio_path)) as source:
                                    source.seek(round((start+chunk['offset'])*source.samplerate))
                                    samples=source.read(round((end-start)*source.samplerate),dtype='float32',always_2d=True).mean(axis=1)
                                    sf.write(folder/'retry.wav',samples,source.samplerate)
                            else:
                                sf.write(folder/'retry.wav',chunk['waveform'][round(start*sr):round(end*sr)],sr)
                            (folder/'retry.lab').write_text(' '.join(w.text for w in lexical),encoding='utf-8')
                            candidate=native_run(model,folder,language=language,cancel_checker=cancel_checker).get('retry')
                        replacement=copy.deepcopy(candidate[2]) if candidate else []
                        for w in replacement:
                            w.start+=start;w.end+=start
                            for p in w.phonemes:p.start+=start;p.end+=start
                        # Keep exactly the original phrase bounds and phoneme order.
                        bounded=[]
                        lower,upper=original[0].start,original[-1].end
                        for w in replacement:
                            phones=[p for p in w.phonemes if p.end>lower and p.start<upper]
                            for p in phones:p.start=max(lower,p.start);p.end=min(upper,p.end)
                            if phones:
                                w.phonemes=phones;w.start=phones[0].start;w.end=phones[-1].end;bounded.append(w)
                        replacement=bounded
                        names=[w.text for w in replacement if w.text not in game._NON_SINGABLE_WORD_TOKENS]
                        new_lexical=[w for w in replacement if w.text not in game._NON_SINGABLE_WORD_TOKENS]
                        after=missing(replacement,chunk)
                        entry['after_voiced_pause']=round(after,4)
                        if (names==[w.text for w in lexical] and new_lexical
                                and all(w.end>w.start for w in replacement)
                                and all(a.end<=b.start+1e-6 for a,b in zip(replacement,replacement[1:]))
                                and alignment_coverage(replacement,game,language)>=alignment_coverage(original,game,language)
                                and after<=entry['before_voiced_pause']-.15
                                and abs(game._find_word_nucleus_start(new_lexical[0],language)-
                                    game._find_word_nucleus_start(lexical[0],language))<=.12
                                and abs(new_lexical[-1].end-lexical[-1].end)<=.12):
                            words[first:last+1]=replacement;entry['accepted']=True
                    except (ValueError,TypeError,KeyError,IndexError,OSError) as error:
                        entry['error']=type(error).__name__+': '+str(error)
                    audit.append(entry)
                    if entry['accepted']:break
    finally:
        for key,value in saved.items():
            if value is not None:setattr(model,key,value)
            elif hasattr(model,key):delattr(model,key)
    return audit


def syllables_from_alignment(outcome, chunks, language):
    from inference.API import game_api as game
    records = []
    for i, chunk in enumerate(chunks):
        stem = 'chunk_' + str(i)
        prediction = outcome.pred_dict.get(stem)
        if not prediction:
            continue
        durations, voiced, lyrics = game.extract_vowel_boundaries(
            prediction[2], outcome.chars_dict.get(stem, []), language=language)
        position = float(chunk['offset'])
        english_head = None
        for duration, flag, lyric in zip(durations, voiced, lyrics):
            if language == 'en':
                if not flag:
                    english_head = None
                elif lyric not in ('+', '-', ''):
                    english_head = lyric
            if flag and duration >= .025:
                row = {'start': position, 'end': position + duration, 'lyric': lyric}
                if language == 'en' and lyric == '+' and english_head:
                    row['english_word_head'] = english_head
                records.append(row)
            position += duration
    return sorted(records, key=lambda row: row['start'])


def unvoiced_from_alignment(outcome, chunks, language):
    """Conservative shared inventory; voiced/unknown consonants stay untouched."""
    unvoiced = _UNVOICED_PHONES.get(language, ())
    records = []
    for index, chunk in enumerate(chunks):
        prediction = outcome.pred_dict.get('chunk_' + str(index))
        if not prediction:
            continue
        offset = float(chunk['offset'])
        for word in prediction[2]:
            for phone in word.phonemes:
                text = str(phone.text).split('/')[-1].strip().lower()
                if text in unvoiced and phone.end-phone.start > .02:
                    records.append({'start':offset+float(phone.start), 'end':offset+float(phone.end), 'phone':text})
    return sorted(records, key=lambda row:row['start'])


def aligned_phonemes_from_alignment(outcome, chunks, language):
    """Return every timed speech phone on the original recording clock."""
    from inference.API import game_api

    unvoiced = _UNVOICED_PHONES.get(language, frozenset('p t k s sh ch f h'.split()))
    ignored = {token.lower() for token in game_api._NON_SINGABLE_WORD_TOKENS}
    records = []
    for index, chunk in enumerate(chunks):
        prediction = outcome.pred_dict.get(f'chunk_{index}')
        if not prediction:
            continue
        offset = float(chunk['offset'])
        for word in prediction[2]:
            for phone in word.phonemes:
                raw = game_api._normalize_phone_text(phone.text)
                text = raw.lower()
                # Onset-only alignment providers cannot establish a timed span.
                if getattr(phone, 'end', None) is None:
                    continue
                start, end = offset + float(phone.start), offset + float(phone.end)
                if not text or text in ignored or not (0 <= start < end < math.inf):
                    continue
                if text in unvoiced or (language == 'en' and text in ('th', 'hh')):
                    kind = 'unvoiced_consonant'
                elif text not in ('m', 'n', 'ng') and game_api._is_singable_phone(
                        raw.rstrip('012') if language == 'en' else raw, language):
                    kind = 'vowel'
                else:
                    kind = 'voiced_consonant'
                records.append({'start': start, 'end': end, 'phone': text, 'kind': kind})
    return sorted(records, key=lambda row: row['start'])


def phoneme_spans(phonemes):
    """Validate both full alignments and older unvoiced-only receipts."""
    if not isinstance(phonemes, (list, tuple)):
        return
    for row in phonemes:
        if not isinstance(row, dict):
            continue
        start, end = row.get('start'), row.get('end')
        phone, kind = row.get('phone'), row.get('kind', 'unvoiced_consonant')
        if (type(start) in (int, float) and type(end) in (int, float)
                and 0 <= start < end < math.inf and isinstance(phone, str) and phone.strip()
                and kind in ('unvoiced_consonant', 'voiced_consonant', 'vowel')):
            yield {'start': start, 'end': end, 'phone': phone, 'kind': kind}


def job_phoneme_reports(job, voice):
    midi = Path(job) / 'midi'
    candidates = [midi / voice / 'report.json', midi / 'report.json', midi / voice / f'{voice}.quality.json']
    if voice == 'vocals':
        candidates.append(midi / 'vocals.quality.json')
    return candidates


def load_job_phonemes(job_or_audio_path, voice, *, report_path=None):
    """Load the requested voice's alignment from a job or its stem path."""
    if voice not in ('lead', 'backing', 'vocals'):
        return None
    try:
        path = Path(job_or_audio_path)
        roots = (path,) if path.is_dir() else tuple(path.parents)[:3]
        job = next((root for root in roots if (root / 'midi').is_dir()), None)
    except (OSError, TypeError, ValueError):
        return None
    if job is None and report_path is None:
        return None
    candidates = [Path(report_path)] if report_path else job_phoneme_reports(job, voice)
    for candidate in candidates:
        try:
            report = json.loads(candidate.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(report, dict) or report.get('voice', voice) != voice:
            continue
        voices = report.get('voices')
        if isinstance(voices, dict):
            report = voices.get(voice, {})
        if not isinstance(report, dict):
            continue
        for key in ('aligned_phonemes', 'unvoiced_phonemes'):
            spans = list(phoneme_spans(report.get(key)))
            if spans:
                return spans
    return None


def phoneme_purification(times, phonemes, hop):
    """Return a frame mask with a 10 ms coarticulation margin on each edge."""
    import numpy as np

    mask = np.zeros(len(times), dtype=bool)
    count = 0
    for span in phoneme_spans(phonemes):
        if span['kind'] != 'unvoiced_consonant' or span['end'] - span['start'] <= .02:
            continue
        left, right = np.searchsorted(times, (span['start'] + .01 - 1e-9, span['end'] - .01 - 1e-9))
        if right > left:
            mask[left:right] = True
            count += 1
    return mask, {'applied': bool(count), 'unvoiced_seconds': round(float(mask.sum()) * hop, 3),
                  'consonant_count': count}


def japanese_tail_windows(outcome, chunks):
    """Retry recognized phrase-final moras, including contiguous weak endings."""
    from inference.API import game_api as game
    windows = []
    for chunk_index, chunk in enumerate(chunks):
        stem = 'chunk_' + str(chunk_index)
        prediction = outcome.pred_dict.get(stem)
        if not prediction:
            continue
        words, tokens = prediction[2], outcome.chars_dict.get(stem, [])
        lexical = [(index, word) for index, word in enumerate(words) if word.text not in game._NON_SINGABLE_WORD_TOKENS]
        for position, (index, word) in enumerate(lexical):
            nucleus = game._find_word_nucleus_start(word, 'ja')
            if (position == 0 or nucleus is None or word.end-nucleus >= .045
                    or (index+1 < len(words) and words[index+1].text not in game._NON_SINGABLE_WORD_TOKENS)):
                continue
            prior_index, previous = lexical[position-1]
            prior_nucleus = game._find_word_nucleus_start(previous, 'ja')
            gap = word.start-previous.end
            if (prior_nucleus is None or previous.end-prior_nucleus < .06 or not -.001 <= gap <= 2.):
                continue
            # A final vowel can be truncated into trailing SP. Give the same
            # recognized token a little acoustic context beyond that boundary.
            upper=float(word.end)
            if index+1<len(words) and words[index+1].text in game._NON_SINGABLE_WORD_TOKENS:
                upper=min(float(words[index+1].end),upper+.25,float(prediction[1]))
            lyric = str(tokens[position] if position < len(tokens) else word.text)
            windows.append({'chunk':chunk_index,'left':max(0.,float(previous.end)-.10),
                'right':min(float(prediction[1]),upper+.05),'anchor_end':float(previous.end),
                'tail_end':upper,'lyric':lyric,'asr_mora':word.text,
                'placeholder_start':float(nucleus),'placeholder_end':float(word.end),
                'collapsed_seconds':float(word.end-nucleus)})
    return windows


def accept_japanese_tails(proposals, result, syllables, energy):
    """Retain the recognized mora only where local GAME and voiced f0 agree."""
    import numpy as np
    if not proposals or result is None:
        return [], [{'status':'skipped','reason':'no_independent_pitch'}] if proposals else []
    times, db = energy
    anchor = np.zeros(len(times),dtype=bool)
    for unit in syllables:
        anchor |= (times >= unit['start']) & (times < unit['end'])
    baseline = float(np.percentile(db[anchor],80)) if anchor.any() else float(np.percentile(db,90))
    floor = max(-55.,baseline-22.)
    added, audit = [], []
    for proposal in proposals:
        accepted = []
        for candidate in proposal['notes']:
            start,end = candidate['onset'],candidate['offset']
            # GAME may extend a release into silence. Trim unsupported margins
            # instead of rejecting an otherwise well-supported sung tail.
            step = result.time_step_seconds
            first,last = max(0,math.ceil(start/step)),min(len(result.midi_pitch),math.ceil(end/step))
            values = result.midi_pitch[first:last]
            valid = np.isfinite(values) & (abs(values-candidate['pitch']) <= 1.5)
            if result.voiced_mask is not None:
                valid &= result.voiced_mask[first:last]
            supported = np.flatnonzero(valid)
            if len(supported):
                start = max(start,(first+int(supported[0]))*step)
                end = min(end,(first+int(supported[-1])+1)*step)
            if end-start < .06 or any(min(end,u['end'])-max(start,u['start']) > .025 for u in syllables+added):
                continue
            measured = _pitch_summary(result,start,end)
            brief = end-start <= .18
            if (not measured or measured['count'] < (4 if brief else 8) or measured['fraction'] < .85
                    or measured.get('spread',100) > (1. if brief else 1.2)
                    or abs(measured['median']-candidate['pitch']) > .9
                    or _interval_level(times,db,start,end) < floor):
                continue
            accepted.append({'start':start,'end':end,'lyric':proposal['lyric'] if not accepted else '-',
                             'source':proposal.get('source','local_GAME_tail')})
        # A skipped middle candidate leaves an ambiguous melisma. Do not assign
        # one recognized mora across a disconnected collection of vocal sounds.
        if accepted and any(b['start']-a['end']>.08 for a,b in zip(accepted,accepted[1:])):
            accepted=[]
        added.extend(accepted)
        audit.append({k:v for k,v in proposal.items() if k!='notes'} | {'candidate_notes':proposal['notes'],
            'status':'applied' if accepted else 'skipped','accepted':accepted,'energy_floor_db':round(floor,2)})
    return added,audit


def chinese_gap_windows(outcome,chunks,pitch,sr=44100,language='zh'):
    """Locate one known collapsed token between voiced, intact word anchors."""
    from inference.API import game_api as game
    if pitch is None:return []
    windows=[]
    for i,chunk in enumerate(chunks):
        stem='chunk_'+str(i);prediction=outcome.pred_dict.get(stem)
        if not prediction:continue
        words=prediction[2];tokens=outcome.chars_dict.get(stem,[])
        lexical=[(k,w) for k,w in enumerate(words) if w.text not in game._NON_SINGABLE_WORD_TOKENS]
        for pos,(index,w) in enumerate(lexical):
            nucleus=game._find_word_nucleus_start(w,language)
            if pos==0 or pos+1>=len(lexical) or nucleus is None or w.end-nucleus>=.025:continue
            a,previous=lexical[pos-1];b,following=lexical[pos+1]
            p=game._find_word_nucleus_start(previous,language);q=game._find_word_nucleus_start(following,language)
            lower,upper=float(previous.end),float(following.start)
            if (p is None or q is None or previous.end-p<.06 or following.end-q<.06
                    or not .08<=upper-lower<=2. or pos>=len(tokens)
                    or not any(x.text in game._NON_SINGABLE_WORD_TOKENS for x in words[a+1:b])):continue
            measured=_pitch_summary(pitch,chunk['offset']+lower,chunk['offset']+upper)
            if not measured or measured['count']<6 or measured['fraction']<.85:continue
            windows.append({'chunk':i,'left':max(0.,lower-.08),
                'right':min(len(chunk['waveform'])/sr,upper+.08),'anchor_end':lower,'tail_end':upper,
                'placeholder_start':nucleus,'placeholder_end':float(w.end),'lyric':str(tokens[pos]),
                'collapsed_seconds':float(w.end-nucleus),'source':'local_GAME_internal'})
    return windows


def bounded_candidates(notes,lower,upper,*,internal=False):
    """Clip internal-gap proposals; tail proposals must begin after the anchor."""
    return [{**vars(n),'onset':max(lower,n.onset),'offset':min(upper,n.offset)} for n in notes
        if (internal or n.onset>=lower-.02) and min(upper,n.offset)-max(lower,n.onset)>=.06]


def continue_releases(notes, result, syllables, energy):
    """Follow supported phrase-final vowels past prematurely aligned offsets.

    A strong voiced anchor starts the continuation; brief evidence dropouts can
    be crossed but the last supported frame determines the end. Existing lyric
    and neighboring note boundaries remain authoritative. No new text/pitch is
    invented, and pitch-only/unaligned passages do not qualify.
    """
    import numpy as np
    if result is None or energy is None or not syllables:return notes,[]
    times,db=energy;step=result.time_step_seconds
    output=[copy.copy(n) for n in notes];audit=[]
    for i,note in enumerate(output):
        if note.offset-note.onset<.08:continue
        anchors=[u for u in syllables if u['start']<=note.offset-.03
            and u['end']>=note.offset-.06 and min(u['end'],note.offset)-max(u['start'],note.onset)>=.04]
        if not anchors:continue
        unit=max(anchors,key=lambda u:u['end'])
        next_unit=min((u['start'] for u in syllables if u['start']>=note.offset-.005
            and u is not unit),default=float('inf'))
        next_note=output[i+1].onset if i+1<len(output) else float('inf')
        limit=min(note.offset+.6,next_unit,next_note,len(result.midi_pitch)*step)
        if limit-note.offset<.12:continue
        seed_start=max(note.onset,note.offset-.12)
        seed=_pitch_summary(result,seed_start,note.offset)
        if (not seed or seed.get('count',0)<6 or seed['fraction']<.8 or seed['mad']>.25
                or abs(seed['median']-round(note.pitch))>.8):continue
        body_level=_interval_level(times,db,seed_start,note.offset)
        if body_level<-55:continue
        floor=max(-65.,body_level-18.)
        first=max(0,math.ceil((note.offset-1e-9)/step));last=min(len(result.midi_pitch),math.floor(limit/step))
        indices=np.arange(first,last)
        values=result.midi_pitch[first:last]
        levels=np.interp(indices*step,times,db)
        valid=np.isfinite(values)&(abs(values-seed['median'])<=.85)&(levels>=floor)
        if result.voiced_mask is not None:valid&=result.voiced_mask[first:last]
        # A new strong attack after an energy dip is a separate event, not a
        # vowel release to absorb into the preceding note.
        bad=0;last_good=None;good=0;previous_level=body_level
        for j,ok in enumerate(valid):
            if levels[j]>previous_level+8.:break
            previous_level=float(levels[j])
            if ok:bad=0;last_good=j;good+=1
            else:bad+=1
            if bad*step>.020001:break
        if last_good is None:continue
        end=min(limit,(first+last_good+1)*step)
        if end-note.offset<.04 or good/(last_good+1)<.85:continue
        audit.append({'start':note.onset,'old_end':note.offset,'new_end':end,'lyric':note.lyric,
            'source':'voiced_release_continuity','supported_frames':good,
            'energy_floor_db':round(floor,2),'maximum_extension_seconds':.6})
        note.offset=end
    return output,audit


def _pitch_summary(result, start, end):
    import numpy as np
    if result is None:
        return None
    step = result.time_step_seconds
    margin = min(.04, max(0, end - start) / 6)
    a, b = max(0, math.ceil((start + margin) / step)), min(len(result.midi_pitch), math.ceil((end - margin) / step))
    values = result.midi_pitch[a:b]
    mask = np.isfinite(values)
    if result.voiced_mask is not None:
        mask &= result.voiced_mask[a:b]
    if not mask.any():
        return {'fraction': 0., 'count': 0}
    values = values[mask]
    median = float(np.median(values))
    return {'fraction': float(mask.mean()), 'count': len(values), 'median': median,
            'mad': float(np.median(abs(values - median))),
            'spread': float(np.percentile(values, 90) - np.percentile(values, 10))}


def _interval_level(times, db, start, end):
    import numpy as np
    left,right=np.searchsorted(times,[start,end])
    return float(np.median(db[left:right])) if right>left else float(np.interp((start+end)/2,times,db))


def _legacy_plateau_splits(note,result):
    """Existing long-note rule, retained for established multi-step melismas."""
    import numpy as np
    if result is None or note.offset-note.onset<.4:return []
    step=result.time_step_seconds;width=max(8,math.ceil(.14/step))
    first=max(0,math.ceil((note.onset+.04)/step));last=min(len(result.midi_pitch),math.floor((note.offset-.04)/step))
    previous=None;boundaries=[]
    for index in range(first,last-width+1,max(1,width//3)):
        values=result.midi_pitch[index:index+width];valid=np.isfinite(values)
        if result.voiced_mask is not None:valid&=result.voiced_mask[index:index+width]
        if valid.mean()<.85:continue
        values=values[valid];median=float(np.median(values))
        if np.percentile(values,90)-np.percentile(values,10)>.45:continue
        if previous is None:previous=median
        elif abs(median-previous)>=1.7:
            target=(previous+median)/2;lo=max(first,index-width)
            segment=result.midi_pitch[lo:index+width//2];candidates=np.flatnonzero(np.isfinite(segment))
            if not len(candidates):continue
            direction=1 if median>previous else -1
            crossing=candidates[(segment[candidates]-target)*direction>=0]
            at=lo+int(crossing[0] if len(crossing) else candidates[np.argmin(abs(segment[candidates]-target))])
            seconds=at*step
            if seconds-(boundaries[-1] if boundaries else note.onset)>=.10 and note.offset-seconds>=.12:
                boundaries.append(seconds);previous=median
        else:previous=median
    return boundaries


def _plateau_splits(note, result, *, confirmed=(), propose=False):
    """New brief/adjacent-step splits require a local GAME boundary as well.

    The existing long-melisma rule remains available. Contour-only short-note
    proposals are research evidence until the normal worker corroborates them
    with local audio inference; no human score is consulted at runtime.
    """
    import numpy as np
    established=_legacy_plateau_splits(note,result)
    if result is None or note.offset - note.onset < .24:
        return established
    step = result.time_step_seconds
    width = max(6, math.ceil(.08 / step))
    first = max(0, math.ceil((note.onset - 1e-9) / step))
    last = min(len(result.midi_pitch), math.floor((note.offset - .015) / step))
    plateaus=[]
    for index in range(first,last-width+1):
        values = result.midi_pitch[index:index+width]
        valid = np.isfinite(values)
        if result.voiced_mask is not None:
            valid &= result.voiced_mask[index:index+width]
        if valid.mean()<.875:
            continue
        positions=np.flatnonzero(valid)*step;values=values[valid]
        median=float(np.median(values));key=round(median)
        # A continuous slope can cross several semitones without representing
        # several notes. Require a compact, nearly stationary pitch core.
        slope=float(np.dot(positions-positions.mean(),values-values.mean())/
                    max(np.sum((positions-positions.mean())**2),1e-12))
        if (abs(median-key)>.23 or np.percentile(values,90)-np.percentile(values,10)>.45
                or abs(slope)>1.8):
            continue
        if plateaus and plateaus[-1]['key']==key and (index-plateaus[-1]['end'])*step<=.04:
            plateaus[-1]['end']=index+width
        else:
            plateaus.append({'start':index,'end':index+width,'key':key,'median':median})
    # Repeated rapid returns around a center are pitch modulation. Retain the
    # measured curve rather than turning each vibrato peak into a MIDI note.
    oscillating=set();modulation_spans=[]
    for i in range(len(plateaus)-2):
        a,b,c=plateaus[i:i+3]
        if (a['key']==c['key'] and abs(b['key']-a['key'])<=2
                and (c['end']-a['start'])*step<=.65):
            trace=result.midi_pitch[a['start']:c['end']]
            adjacent=np.isfinite(trace[:-1])&np.isfinite(trace[1:])
            # Flat alternating steps can be an intentional trill. Suppress
            # smooth periodic modulation, retaining clear step transitions.
            if np.any(abs(np.diff(trace)[adjacent])>=.5):continue
            oscillating.update((i,i+1));modulation_spans.append((a['start']*step,c['end']*step))
    established=[boundary for boundary in established if not any(a<=boundary<=b for a,b in modulation_spans)]
    boundaries=[]
    for i,(previous,current) in enumerate(zip(plateaus,plateaus[1:])):
        if i in oscillating or current['key']==previous['key']:continue
        if (current['start']-previous['end'])*step>.18:continue
        lo=(previous['start']+previous['end'])//2
        hi=(current['start']+current['end'])//2
        segment=result.midi_pitch[lo:hi+1]
        valid=np.isfinite(segment)
        if result.voiced_mask is not None:valid&=result.voiced_mask[lo:hi+1]
        candidates=np.flatnonzero(valid)
        target=(previous['median']+current['median'])/2
        direction=1 if current['key']>previous['key'] else -1
        crossing=candidates[(segment[candidates]-target)*direction>=0]
        if not len(crossing):continue
        seconds=(lo+int(crossing[0]))*step
        if seconds-(boundaries[-1] if boundaries else note.onset)>=.07 and note.offset-seconds>=.07:
            boundaries.append(seconds)
    return sorted(established+[b for b in boundaries if all(abs(b-a)>=.08 for a in established)
                  and (propose or any(abs(b-a)<=.015 for a in confirmed))])


def confirm_note_boundaries(boundaries,candidates,pitch):
    """Require a local GAME split and matching pitch centers on both sides."""
    approved=[]
    for boundary in boundaries:
        left=_pitch_summary(pitch,boundary-.09,boundary-.01)
        right=_pitch_summary(pitch,boundary+.01,boundary+.09)
        if not left or not right or left.get('count',0)<5 or right.get('count',0)<5:continue
        for a,b in zip(candidates,candidates[1:]):
            if (abs(a.offset-boundary)<=.06 and abs(b.onset-boundary)<=.06
                    and a.offset-a.onset>=.06 and b.offset-b.onset>=.06
                    and abs(round(a.pitch)-round(left['median']))<=.5
                    and abs(round(b.pitch)-round(right['median']))<=.5
                    and abs(a.pitch-round(a.pitch))<=.3
                    and abs(b.pitch-round(b.pitch))<=.3
                    # Rounding alone can hide almost a semitone of disagreement.
                    # Compare the measured centers too, before creating a note.
                    and abs(a.pitch-left['median'])<=.45
                    and abs(b.pitch-right['median'])<=.45):
                approved.append(boundary);break
    return approved


def aligned_coverage_gaps(notes, syllables, result, exclusions=()):
    """Expose unresolved timed syllables without inventing notes or lyrics.

    This is an inspection aid, not an error gold label. In particular, a
    varying voiced contour may be an ornament or an alignment mistake; broad
    pitch support is not permission to turn its median into a new note.
    """
    intentional=[n for n in exclusions if n.get('reason') in ('quiet_unmatched_filler','residual_shared_lead')]
    ordered=sorted([(n.onset,n.offset) for n in notes]+
                   [(n['onset'],n['offset']) for n in intentional])
    gaps=[]
    for index,unit in enumerate(syllables):
        start,end=unit['start'],unit['end']
        minimum=.06 if end-start<=.2 else .1
        cursor=start;missing=[]
        for onset,offset in ordered:
            if offset<=cursor or onset>=end:continue
            if onset-cursor>=minimum-1e-9:missing.append((cursor,min(end,onset)))
            cursor=min(end,max(cursor,offset))
        if end-cursor>=minimum-1e-9:missing.append((cursor,end))
        for left,right in missing:
            measured=_pitch_summary(result,left,right)
            supported=bool(measured and measured.get('count',0)>=(4 if right-left<=.18 else 8)
                           and measured['fraction']>=.8)
            gaps.append({'syllable_index':index,'lyric':unit['lyric'],
                'start':left,'end':right,'unit_start':start,'unit_end':end,
                'status':'voiced_uncovered' if supported else
                         'pitch_unavailable' if result is None else 'insufficient_pitch_evidence',
                'pitch_evidence':measured,'confirmed_missed_note':False})
    return {'status':'inspection_only','voiced_gap_count':sum(g['status']=='voiced_uncovered' for g in gaps),
            'gaps':gaps,'intentional_exclusions_ignored':len(intentional),
            'limits':'Only already timed syllables are checked; missing ASR text and score/listening truth remain unknown.'}


def trim_unvoiced_tail(note, pitch_result, *, unvoiced=(), min_excess=.08, tail_pad=.04, min_duration=.07):
    """Shorten a note whose release extends well past the last voiced RMVPE frame.

    Inspired by @茉茶旷世奇才's RMVPE note refinement; guarded so aligned unvoiced
    consonant regions or short notes are never trimmed.
    """
    import numpy as np
    if pitch_result is None or note.offset - note.onset <= min_duration + min_excess:
        return None
    step = float(getattr(pitch_result, 'time_step_seconds', 0.0) or 0.0)
    if step <= 0:
        return None
    values = np.asarray(pitch_result.midi_pitch, dtype=float)
    voiced = (np.isfinite(values) if getattr(pitch_result, 'voiced_mask', None) is None
              else np.asarray(pitch_result.voiced_mask, dtype=bool) & np.isfinite(values))
    i0 = max(0, int(round(note.onset / step)))
    i1 = min(len(voiced), int(round(note.offset / step)))
    if i1 <= i0 + 2:
        return None
    sub = voiced[i0:i1]
    if not sub.any():
        return None
    last = i0 + int(np.max(np.nonzero(sub)[0]))
    candidate = min(note.offset, (last + 1) * step + tail_pad)
    if note.offset - candidate <= min_excess or candidate - note.onset < min_duration:
        return None
    for span in (unvoiced or ()):
        u_start = float(span.get('start', 0.0) if isinstance(span, dict) else getattr(span, 'start', 0.0))
        u_end = float(span.get('end', 0.0) if isinstance(span, dict) else getattr(span, 'end', 0.0))
        if u_start < note.offset and u_end > candidate:
            return None
    return float(candidate)


def detect_rearticulation_splits(note, energy, pitch_result=None, *, min_duration=.45,
                                 dip_db=6.5, min_piece=.10):
    """Detect same-pitch internal re-articulation dips inside sustained notes.

    Inspired by @茉茶旷世奇才's RMVPE/RMS energy-dip detector: locates deep
    smoothed RMS valleys (>= dip_db below the quieter shoulder) inside notes
    longer than min_duration without disturbing pitch-center estimation.
    """
    import numpy as np
    if energy is None or note.offset - note.onset < min_duration:
        return []
    times, db = energy
    times = np.asarray(times, dtype=np.float64)
    db = np.asarray(db, dtype=np.float64)
    if times.size < 8 or times.size != db.size:
        return []
    step = float(np.median(np.diff(times)))
    if not math.isfinite(step) or step <= 0:
        return []
    ker = np.hanning(5)
    ker = ker / ker.sum() if ker.sum() > 0 else np.ones(5) / 5.0
    smooth = np.convolve(db, ker, mode='same')
    floor_db = float(np.percentile(smooth, 15))
    i0 = int(np.searchsorted(times, note.onset, side='left'))
    i1 = int(np.searchsorted(times, note.offset, side='right'))
    edge = max(2, int(round(.06 / step)))
    a, b = i0 + edge, i1 - edge
    wr = max(3, int(round(.12 / step)))
    if b - a < 3 or smooth.size <= 2 * wr:
        return []
    cands = []
    for k in range(max(a, wr), min(b, smooth.size - wr)):
        seg = smooth[k - wr:k + wr + 1]
        if smooth[k] <= float(seg.min()) + 1e-6:
            left = float(smooth[k - wr:k - 2].max()) if k - wr < k - 2 else -120.0
            right = float(smooth[k + 3:k + wr + 1].max()) if k + 3 < k + wr + 1 else -120.0
            depth = min(left, right) - float(smooth[k])
            if depth >= dip_db and min(left, right) > floor_db + 6.0:
                t_val = float(times[k])
                if pitch_result is not None:
                    left_p = _pitch_summary(pitch_result, max(note.onset, t_val - .08), t_val)
                    right_p = _pitch_summary(pitch_result, t_val, min(note.offset, t_val + .08))
                    if not (left_p and right_p and left_p.get('count', 0) >= 2 and right_p.get('count', 0) >= 2):
                        continue
                cands.append((k, t_val, depth))
    if not cands:
        return []
    cluster_span = max(1, int(round(.06 / step)))
    clusters = []
    for item in cands:
        if clusters and item[0] - clusters[-1][-1][0] <= cluster_span:
            clusters[-1].append(item)
        else:
            clusters.append([item])
    chosen = []
    for cl in clusters:
        best_t = max(cl, key=lambda x: x[2])[1]
        if best_t - note.onset >= min_piece - 1e-9 and note.offset - best_t >= min_piece - 1e-9:
            if not chosen or best_t - chosen[-1] >= min_piece - 1e-9:
                chosen.append(best_t)
    return chosen


def _unvoiced_overlap_ratio(start, end, unvoiced):
    dur = end - start
    if dur <= 1e-9 or not unvoiced:
        return 0.0
    covered = 0.0
    for span in unvoiced:
        lo = float(span['start'])
        hi = float(span['end'])
        if hi <= start or lo >= end:
            continue
        covered += max(0.0, min(end, hi) - max(start, lo))
    return covered / dur


def _pitch_evidence_on_grid(times, result):
    import numpy as np

    if result is None or len(times) == 0:
        return None
    voiced = np.asarray(result.voiced_mask, dtype=bool)
    midi = np.asarray(result.midi_pitch, dtype=np.float64)
    step = float(getattr(result, 'time_step_seconds', 0.01) or 0.01)
    if voiced.size == 0 or step <= 0:
        return None
    idx = np.clip(np.round(np.asarray(times, dtype=np.float64) / step).astype(np.int64), 0, voiced.size - 1)
    return voiced[idx] & np.isfinite(midi[idx])


def refine_notes(notes, result, syllables=(), energy=None, verify_pitch=None, reference_text='', *,
                 confirmed_boundaries=(), merge_aligned_continuations=False, unvoiced=(),
                 energy_gate_policy='conservative', voice=None):
    """Preserve raw notes in the report; never guess missing lyric characters."""
    import numpy as np
    report = {'algorithm_version': ALGORITHM_VERSION, 'input_notes': len(notes),
              'removed': [], 'pitch_changes': [], 'splits': [], 'recovered': [], 'phrase_rests': [],
              'trimmed_tails': [], 'rearticulation_splits': [],
              'aligned_continuations': [],
              'aligned_continuation_policy': 'experimental_extend' if merge_aligned_continuations else 'separate'}
    output = []
    local_gate = None
    rescued_notes = []
    if energy is not None:
        times, db = energy
        anchors = np.zeros(len(times), dtype=bool)
        for unit in syllables:
            anchors |= (times >= unit['start']) & (times < unit['end'])
        baseline = float(np.percentile(db[anchors], 80)) if anchors.any() else float(np.percentile(db, 90))
        floor = max(-55., baseline - 26)
        report['fallback_energy_floor_db'] = round(floor, 2)
        if energy_gate_policy == 'conservative' and voice != 'backing' and result is not None:
            from vwa.analysis.vocal_analyzer import local_energy_gate
            evidence_mask = _pitch_evidence_on_grid(times, result)
            local_gate, gate_summary = local_energy_gate(
                times, db, baseline_db=floor, evidence_mask=evidence_mask,
            )
            report['local_energy_gate'] = {**gate_summary, 'rescued_notes': rescued_notes}
        elif voice == 'backing' and energy_gate_policy == 'conservative':
            report['local_energy_gate'] = {
                'applied': False, 'policy': 'deferred_backing',
                'baseline_db': round(floor, 2), 'rescued_notes': rescued_notes,
            }
    else:
        floor = -math.inf
    for original in sorted(notes, key=lambda n: n.onset):
        note = copy.copy(original)
        trimmed_end = trim_unvoiced_tail(note, result, unvoiced=unvoiced)
        if trimmed_end is not None:
            report['trimmed_tails'].append({'start': note.onset, 'old_end': note.offset, 'new_end': trimmed_end})
            note.offset = trimmed_end
        units = [row for row in syllables if min(row['end'], note.offset) - max(row['start'], note.onset) >= .025]
        summary = _pitch_summary(result, note.onset, note.offset)
        level = _interval_level(times,db,note.onset,note.offset) if energy is not None else 0.
        # With a substantial reference selected, a quiet unmatched filler in
        # an interlude is not enough evidence for a synthesized sung vowel.
        # Strong ad-libs, explicitly referenced fillers and no-reference runs stay.
        fillers = {'啊','呀','啦','哦','喔','嗯','呜'}
        unsupported_filler = (len(reference_text)>=10 and energy is not None and bool(units)
            and all(str(unit['lyric']).strip() in fillers and str(unit['lyric']).strip() not in reference_text for unit in units)
            and level < baseline-10)
        if unsupported_filler:
            report['removed'].append({**vars(original),'reason':'quiet_unmatched_filler','level_db':round(level,2)})
            continue
        if not units and summary is not None:
            unsupported = summary['fraction'] < .2
            unstable = summary.get('spread', 0) > 4 and summary['fraction'] < .85
            if level < floor or unsupported or unstable:
                rescued = False
                if (not unsupported and not unstable and level < floor
                        and local_gate is not None and energy is not None):
                    span = (times >= note.onset) & (times < note.offset)
                    if span.any():
                        margin = float(np.median(db[span] - local_gate[span]))
                        short_note = (note.offset - note.onset) < 0.12
                        strong_pitch = (
                            summary['fraction'] >= (0.85 if short_note else 0.75)
                            and summary.get('count', 0) >= (5 if short_note else 4)
                            and summary.get('spread', 100.0) <= 1.2
                            and abs(summary['median'] - round(note.pitch)) <= 1.5
                            and _unvoiced_overlap_ratio(note.onset, note.offset, unvoiced) < 0.5
                        )
                        if margin >= 0.0 and strong_pitch:
                            rescued = True
                            rescued_notes.append({
                                'start': round(note.onset, 4),
                                'end': round(note.offset, 4),
                                'pitch': int(round(note.pitch)),
                                'level_db': round(level, 2),
                                'local_gate_db': round(float(np.median(local_gate[span])), 2),
                                'global_floor_db': round(floor, 2),
                                'voiced_fraction': round(float(summary['fraction']), 3),
                            })
                if not rescued:
                    report['removed'].append({**vars(original), 'reason': 'unsupported_pitch_only', 'level_db': round(level, 2)})
                    continue
        # Timed lyric anchors can describe fast syllables shorter than 70 ms.
        # Keep their boundaries; pitch-only subdivisions remain more conservative.
        lyric_boundaries = [row['start'] for row in units
                            if row['start'] - note.onset >= .035-1e-9 and note.offset - row['start'] >= .035-1e-9]
        pitch_boundaries = _plateau_splits(note, result,confirmed=confirmed_boundaries)
        dip_boundaries = ([] if syllables else
                          detect_rearticulation_splits(note, energy, result))
        boundaries = [(boundary, .035) for boundary in lyric_boundaries]
        boundaries += [(boundary, .07) for boundary in pitch_boundaries
                       if all(abs(boundary-anchor) >= .08 for anchor in lyric_boundaries)]
        boundaries += [(boundary, .10) for boundary in dip_boundaries
                       if all(abs(boundary-anchor) >= .08 for anchor in (*lyric_boundaries, *pitch_boundaries))]
        if dip_boundaries:
            report['rearticulation_splits'].append({'start': note.onset, 'end': note.offset, 'boundaries': dip_boundaries})
        selected = []
        for boundary, minimum in sorted(boundaries):
            if (boundary - (selected[-1] if selected else note.onset) >= minimum-1e-9
                    and note.offset - boundary >= minimum-1e-9):
                selected.append(boundary)
        segments = list(zip([note.onset, *selected], [*selected, note.offset]))
        for previous, following in zip(units, units[1:]):
            left, right = previous['end'], following['start']
            if right-left <= PAUSE_LIMIT:
                continue
            pause = _pitch_summary(result, left, right)
            quiet = energy is not None and _interval_level(times,db,left,right) < floor
            if not quiet and (pause is None or pause['fraction'] >= .2):
                continue
            # A raw note may span two aligned phrases. Preserve both syllables
            # while removing only the unsupported, explicitly bounded pause.
            segments = [(a,b) for start,end in segments
                        for a,b in ((start,min(end,left)),(max(start,right),end)) if b>a]
            report['phrase_rests'].append({'start':left,'end':right})
        for index, (start, end) in enumerate(segments):
            item = copy.copy(note); item.onset, item.offset = start, end
            matching = [row for row in units if row['start'] <= start + .035 and row['end'] > start
                        and min(end,row['end'])-max(start,row['start']) >= min(.025,(end-start)*.5)-1e-9]
            if matching:
                chosen = min(matching,key=lambda row:abs(row['start']-start))
                # A continuation does not repeat the word on each melodic note.
                same_onset = abs(start - chosen['start']) <= .05
                word_head = chosen.get('english_word_head')
                # GAME can carry the word to a later sung syllable when the
                # first one is all rests. Keep it only when this aligned
                # continuation belongs to that exact word in the same chunk.
                if same_onset and index == 0 and chosen['lyric'] == '+' and word_head and note.lyric == word_head:
                    item.lyric = note.lyric
                else:
                    item.lyric = chosen['lyric'] if same_onset else (note.lyric if index == 0 else '-')
            elif index:
                item.lyric = '-'
            measured = _pitch_summary(result, start, end)
            brief = end-start <= .18 and measured and measured['count'] < 8
            if (measured and measured['count'] >= (5 if brief else 8)
                    and measured['fraction'] >= (.85 if brief else .7)
                    and measured.get('mad', 100) <= (.18 if brief else .28)
                    and measured.get('spread', 100) <= (.55 if brief else .9)):
                key = round(measured['median'])
                distance = abs(measured['median'] - round(item.pitch))
                # Small note-center errors can be corrected from a stable plateau.
                # Large disagreements need review rather than an octave guess.
                small = .75 <= distance <= 2.3 and abs(measured['median']-key)<=.3
                independent = (2.3 < distance <= 24 and bool(units) and verify_pitch is not None
                    and verify_pitch(start,end,measured['median']))
                new_plateau = index > 0 and any(abs(start-boundary) <= .08 for boundary in (*pitch_boundaries, *dip_boundaries))
                if key != round(item.pitch) and (small or independent or new_plateau):
                    report['pitch_changes'].append({'start': start, 'old': item.pitch, 'new': key,
                        'evidence_frames': measured['count'], 'brief_evidence': bool(brief)})
                    item.pitch = key
            output.append(item)
        if selected:
            report['splits'].append({'start': note.onset, 'end': note.offset, 'boundaries': selected})
    # Recover only a genuinely aligned syllable with voiced evidence, not a
    # guessed token in an instrumental region or an arbitrary equal subdivision.
    if result is not None:
        for unit in syllables:
            start, end = unit['start'], unit['end']
            if (len(reference_text)>=10 and energy is not None and str(unit['lyric']).strip() in {'啊','呀','啦','哦','喔','嗯','呜'}
                    and str(unit['lyric']).strip() not in reference_text
                    and _interval_level(times,db,start,end)<baseline-10):
                continue
            minimum = .06 if end-start <= .2 else .10
            cursor, gaps = start, []
            for note in sorted(output, key=lambda n: n.onset):
                if note.offset <= cursor or note.onset >= end:
                    continue
                if note.onset - cursor >= minimum-1e-9:
                    gaps.append((cursor, note.onset))
                cursor = max(cursor, note.offset)
            if end - cursor >= minimum-1e-9:
                gaps.append((cursor, end))
            for left, right in gaps:
                measured = _pitch_summary(result, left, right)
                brief = right-left <= .18
                model_tail = unit.get('source') in ('local_GAME_tail','local_GAME_internal')
                # The acoustic consonant veto can remove a few frames from a
                # real aligned vowel. Retain a compact stable core instead of
                # discarding the entire syllable for narrowly missing 80%.
                compact_core = (not brief and measured and measured['count']>=10
                    and measured['fraction']>=.75 and measured.get('mad',100)<=.18
                    and measured.get('spread',100)<=.5)
                if (not measured or measured['count'] < (4 if brief else 8)
                        or (measured['fraction'] < (.85 if brief else .8) and not compact_core)
                        or measured.get('spread', 100) > (.55 if brief and not model_tail else 1.2)):
                    continue
                from inference.io.note_io import NoteInfo
                lyric = unit['lyric'] if abs(left - start) <= .025 else '-'
                # A stable, touching tail within this same aligned vowel does
                # not provide evidence of a new attack at the raw note offset.
                # Only this newly recovered gap can extend a note: existing
                # notes, distinct syllables and melodic steps stay separate.
                previous = next((n for n in reversed(sorted(output,key=lambda n:n.onset))
                    if abs(n.offset-left)<=1e-8 and start<=n.onset<left
                    and round(n.pitch)==round(measured['median'])),None)
                if merge_aligned_continuations and lyric=='-' and previous is not None:
                    report['aligned_continuations'].append({'start':previous.onset,
                        'old_end':previous.offset,'new_end':right,'lyric':previous.lyric,
                        'source':'stable_same_syllable_gap','evidence_frames':measured['count']})
                    previous.offset=right
                    continue
                item = NoteInfo(left, right, round(measured['median']), lyric)
                output.append(item); report['recovered'].append(vars(item).copy())
    output.sort(key=lambda n: n.onset)
    output,report['release_extensions']=continue_releases(output,result,syllables,energy)
    # Resolve only touching-boundary overlap; keep both neighboring notes.
    for left, right in zip(output, output[1:]):
        if left.onset < right.onset < left.offset:
            left.offset = right.onset
    output = [n for n in output if n.offset > n.onset]
    report['connections'] = connect_phrase_notes(output, syllables)
    report['aligned_coverage'] = aligned_coverage_gaps(output,syllables,result,report['removed'])
    report['output_notes'] = len(output)
    report['raw_notes'] = [vars(n).copy() for n in notes]
    return output, report


def english_alignment_fallback(chunks, sr, outcome):
    """Locate chunks with missing text or alignment in source-audio seconds."""
    from inference.API import game_api

    fallback = []
    for index, chunk in enumerate(chunks):
        stem = f'chunk_{index}'
        prediction = outcome.pred_dict.get(stem)
        if not outcome.chars_dict.get(stem):
            reason = 'no_asr_text'
        elif not outcome.aligned or not prediction or not any(
                game_api._find_word_nucleus_start(word, 'en') is not None for word in prediction[2]):
            reason = 'no_tifa_alignment'
        else:
            continue
        start = float(chunk['offset'])
        fallback.append({'chunk': index, 'start': start,
                         'end': start + len(chunk['waveform']) / sr, 'reason': reason})
    return fallback


def install(language, audio_path, report_path, reference_text='', *, pitch_available=True, peer=None, voice=None, backing_lyric_context=None):
    global _state, _installed
    _state = {'language': language, 'audio': audio_path, 'report': report_path, 'syllables': [], 'unvoiced': [],
              'aligned_phonemes': [], 'tail_proposals': [],
              'reference':reference_text, 'alignment_retries': [], 'voiced_pause_retries': [],
              'alignment_retry':None, 'pitch_available':pitch_available, 'peer':peer,'write_pitch':False,
              'note_boundary_checks':[],'confirmed_boundaries':[],
              'english_alignment': None, 'voice': voice,
              'backing_lyric_context': backing_lyric_context}
    if _installed:
        return
    from inference.API import game_api, lfa_api
    import inference.pipeline.auto_lyric_hybrid as hybrid
    import inference.pipeline.lyric_alignment as alignment
    native_boundaries = game_api.extract_vowel_boundaries
    native_load_game = game_api.load_game_model
    native_stage, native_export = hybrid._run_game_stage, hybrid._export_outputs
    native_match = lfa_api.LyricMatcher.align_lyric_with_asr
    native_tifa = alignment.run_tifa_fa
    native_pitch = hybrid._extract_pitch_curve

    def load_game_safe(model_dir, device=None, use_cache=True):
        model = native_load_game(model_dir, device=device, use_cache=use_cache)
        sessions = getattr(model, '_sessions', None)
        if isinstance(sessions, dict) and not sessions:
            cache = getattr(game_api, '_GAME_MODEL_CACHE', None)
            if isinstance(cache, dict):
                stale_keys = [k for k, v in cache.items() if v is model or (isinstance(getattr(v, '_sessions', None), dict) and not v._sessions)]
                for key in stale_keys:
                    cache.pop(key, None)
            model = native_load_game(model_dir, device=device, use_cache=use_cache)
        return model

    def extract_pitch(waveform,sr,**kwargs):
        _state['write_pitch']=bool(kwargs['output_pitch_curve'])
        if _state['pitch_available']:
            kwargs={**kwargs,'output_pitch_curve':True,
                    'output_format_set':frozenset(kwargs['output_format_set'])|{'ustx'}}
        return native_pitch(waveform,sr,**kwargs)

    def match(self, *args, **kwargs):
        import inspect
        bound=inspect.signature(native_match).bind(self,*args,**kwargs)
        text,phonetic,reason=native_match(self,*args,**kwargs)
        if _state['language']=='zh' and text and phonetic:
            expanded,phones,cursor,count=expand_reference_match(text,phonetic,
                bound.arguments['lyric_text'],bound.arguments['lyric_phonetic'],getattr(self,'_vwa_cursor',0))
            if count:
                self._vwa_cursor=cursor
                return expanded,phones,str(reason or '')+f'；依据原文补入 {count} 个内部漏识别音节'
        return text,phonetic,reason

    def boundaries(words, tokens, language=None):
        if language == 'zh':
            return chinese_boundaries(words, tokens, game_api)
        if language == 'ja':
            return japanese_boundaries(words, tokens, game_api)
        return native_boundaries(words, tokens, language)

    def stage(chunks, sr, ctx, outcome, *args, **kwargs):
        if ctx.fa_language == 'en' and outcome is not None:
            fallback = english_alignment_fallback(chunks, sr, outcome)
            for row in fallback:
                outcome.pred_dict.pop(f"chunk_{row['chunk']}", None)
            _state['english_alignment'] = {
                'chunks': len(chunks),
                'fallback': fallback,
            }
        if ctx.fa_language in ('zh', 'yue') and outcome and _state['alignment_retry'] is not None:
            from vwa.analysis.pitch_accuracy import current_pitch
            model, infer = _state['alignment_retry']
            _state['voiced_pause_retries'] = retry_voiced_pauses(
                model, outcome, chunks, sr, current_pitch(), infer, kwargs.get('cancel_checker'), _state['audio'],
                language=ctx.fa_language)
        _state['alignment_retry'] = None
        hybrid.free_memory()
        _state['syllables'] = syllables_from_alignment(outcome, chunks, ctx.fa_language) if outcome else []
        _state['unvoiced'] = unvoiced_from_alignment(outcome, chunks, ctx.fa_language) if outcome else []
        _state['aligned_phonemes'] = aligned_phonemes_from_alignment(outcome, chunks, ctx.fa_language) if outcome else []
        notes = native_stage(chunks, sr, ctx, outcome, *args, **kwargs)
        _state['tail_proposals'] = []
        if ctx.fa_language in ('ja','zh','yue') and outcome and _state['pitch_available']:
            from vwa.analysis.pitch_accuracy import current_pitch
            windows = (japanese_tail_windows(outcome,chunks) if ctx.fa_language=='ja'
                       else chinese_gap_windows(outcome,chunks,current_pitch(),sr,language=ctx.fa_language))
            model, budget = None, 0.
            for window in windows[:16]:
                checker = kwargs.get('cancel_checker')
                if checker and checker(): raise InterruptedError('句尾补提已取消。')
                if budget+window['right']-window['left'] > 24.: break
                budget += window['right']-window['left']
                if model is None:
                    model = game_api.load_game_model(kwargs['game_model_dir'],device=ctx.device)
                chunk = chunks[window['chunk']]
                crop = {'offset':float(chunk['offset'])+window['left'],
                        'waveform':chunk['waveform'][round(window['left']*sr):round(window['right']*sr)]}
                candidates = game_api.extract_pitches_only([crop],sr,model,kwargs['ts'],
                    kwargs['seg_threshold'],kwargs['seg_radius'],kwargs['est_threshold'],1,
                    cancel_checker=checker,language=ctx.fa_language)
                lower,upper = chunk['offset']+window['anchor_end'],chunk['offset']+window['tail_end']
                bounded = bounded_candidates(candidates,lower,upper,internal=window.get('source')=='local_GAME_internal')
                _state['tail_proposals'].append({**window,'offset':float(chunk['offset']),'notes':bounded,
                    'raw_candidates':[vars(n).copy() for n in candidates]})
            # ASR-conditioned inference can merge an internal melodic step.
            # Recheck only ambiguous notes with both a measured contour change
            # and timed lyric support. Share the tail retry's 16-window/24 s
            # budget and loaded model rather than adding another model layer.
            import soundfile as sf
            pitch=current_pitch()
            for note in notes:
                if len(_state['tail_proposals'])+len(_state['note_boundary_checks'])>=16:break
                if not .24<=note.offset-note.onset<=3.:continue
                if not any(min(note.offset,u['end'])-max(note.onset,u['start'])>=.06 for u in _state['syllables']):continue
                established=_plateau_splits(note,pitch)
                proposed=[b for b in _plateau_splits(note,pitch,propose=True) if all(abs(b-a)>.02 for a in established)]
                if not proposed:continue
                lower=max(0.,note.onset-.2);upper=note.offset+.2
                if budget+upper-lower>24.:continue
                budget+=upper-lower
                entry={'start':note.onset,'end':note.offset,'proposed':proposed,'confirmed':[]}
                checker=kwargs.get('cancel_checker')
                if checker and checker():raise InterruptedError('音符边界复查已取消。')
                try:
                    if model is None:model=game_api.load_game_model(kwargs['game_model_dir'],device=ctx.device)
                    with sf.SoundFile(str(_state['audio'])) as audio:
                        audio.seek(round(lower*audio.samplerate))
                        wave=audio.read(round((upper-lower)*audio.samplerate),dtype='float32',always_2d=True).mean(axis=1)
                        rate=audio.samplerate
                    candidates=game_api.extract_pitches_only([{'waveform':wave,'offset':lower}],rate,model,
                        kwargs['ts'],kwargs['seg_threshold'],kwargs['seg_radius'],kwargs['est_threshold'],1,
                        cancel_checker=checker,language=ctx.fa_language)
                    approved=confirm_note_boundaries(proposed,candidates,pitch)
                    entry.update(confirmed=approved,candidates=[vars(n).copy() for n in candidates])
                    _state['confirmed_boundaries'].extend(approved)
                except InterruptedError:raise
                except (OSError,ValueError,RuntimeError) as error:
                    entry['error']=type(error).__name__+': '+str(error)
                _state['note_boundary_checks'].append(entry)
            if model is not None:
                # Never call model.shutdown() on a model borrowed from
                # game_api._GAME_MODEL_CACHE: clearing self._sessions breaks
                # subsequent voices (e.g. backing after lead) in the same worker.
                del model
                hybrid.free_memory()
        return notes

    def align(model, directory, language='zh', cancel_checker=None, **kwargs):
        predictions, display = native_tifa(model, directory, language=language,
                                           cancel_checker=cancel_checker, **kwargs)
        if language in ('zh', 'yue') and predictions:
            def infer(model, folder, **options):
                return native_tifa(model, folder, **options, **kwargs)[0]

            _state['alignment_retry'] = (model, infer)
            _state['alignment_retries'] = retry_collapsed_alignment(
                model, directory, predictions, language, infer, cancel_checker)
        return predictions, display

    def export(notes, ctx, **kwargs):
        from vwa.app.common import atomic_json
        times, db, _ = energy_frames(_state['audio'])
        pitch = kwargs.get('rmvpe_result')
        pitch_audit = {'status':'not_requested', 'excluded_frames':0}
        if pitch is not None:
            from vwa.analysis.pitch_accuracy import exclude_unvoiced_pitch, cache_export_pitch
            pitch, pitch_audit = exclude_unvoiced_pitch(pitch, notes, _state['unvoiced'])
            kwargs['rmvpe_result'] = pitch
            cache_export_pitch(pitch)
        recovered,tail_audit = accept_japanese_tails(_state['tail_proposals'],pitch,_state['syllables'],(times,db))
        _state['syllables'] = sorted(_state['syllables']+recovered,key=lambda unit:unit['start'])
        original_notes, placeholders = list(notes), []
        for entry in tail_audit:
            if entry.get('status') != 'applied':
                continue
            collapsed_start = entry['offset']+entry.get('placeholder_start',entry['tail_end']-entry['collapsed_seconds'])
            collapsed_end = entry['offset']+entry.get('placeholder_end',entry['tail_end'])
            keep=[]
            for note in notes:
                if (note.lyric == entry['lyric'] and note.offset-note.onset < .045
                        and collapsed_start-.025 <= note.onset and note.offset <= collapsed_end+.025):
                    placeholders.append(vars(note).copy())
                else:
                    keep.append(note)
            notes=keep
        result, report = refine_notes(notes, pitch, _state['syllables'], (times, db),
            lambda start,end,pitch: verify_acoustic_pitch(_state['audio'],start,end,pitch),_state['reference'],
            confirmed_boundaries=_state['confirmed_boundaries'], unvoiced=_state['unvoiced'],
            voice=_state.get('voice'))
        report['cross_voice_exclusions']=[]
        if pitch is not None and _state['peer'] is not None:
            from vwa.tuning.vocal_partition import suppress_shared_notes
            result,report['cross_voice_exclusions']=suppress_shared_notes(result,pitch,_state['peer'],_state['audio'])
            report['output_notes']=len(result)
        backing_ctx = _state.get('backing_lyric_context')
        if _state.get('voice') == 'backing' and backing_ctx is not None and result:
            from vwa.tuning.backing_lyric_alignment import fill_backing_lyrics_from_lead
            result, transfer_report = fill_backing_lyrics_from_lead(
                result,
                backing_ctx['lead_notes'],
                language=_state['language'],
                lead_reference=backing_ctx.get('lead_reference', ''),
            )
            report['backing_lyric_transfer'] = transfer_report
            print(
                f"和声歌词填充（实验）：根据主唱对齐写入 {transfer_report['filled_count']} 个和声音节"
                f"（全局时偏 {transfer_report['shift_seconds']:+.3f}s，状态={transfer_report['shift_status']}）。",
                flush=True,
            )
        report['aligned_coverage']=aligned_coverage_gaps(result,_state['syllables'],pitch,
            report['removed']+report['cross_voice_exclusions'])
        report['syllables'] = _state['syllables']
        if _state['english_alignment'] is not None:
            report['english_alignment'] = _state['english_alignment']
        report['unvoiced_phonemes'] = _state['unvoiced']
        report['aligned_phonemes'] = _state['aligned_phonemes']
        report['pitch_phoneme_guard'] = pitch_audit
        report['japanese_tail_repairs'] = [row for row in tail_audit if row.get('source')!='local_GAME_internal']
        report['internal_syllable_repairs'] = [row for row in tail_audit if row.get('source')=='local_GAME_internal']
        report['replaced_tail_placeholders'] = placeholders
        report['raw_notes'] = [vars(note).copy() for note in original_notes]
        report['input_notes'] = len(original_notes)
        report['alignment_retries'] = _state['alignment_retries']
        report['voiced_pause_retries'] = _state['voiced_pause_retries']
        report['note_boundary_checks'] = _state['note_boundary_checks']
        report['note_pitch_analysis']={'available':pitch is not None,
            'independent_of_curve_export':True,'curve_export_requested':_state['write_pitch']}
        atomic_json(_state['report'], report)
        print(f"音符检查：保留 {len(result)} 个音符；移除 {len(report['removed'])} 个缺少依据的片段；补回 {len(report['recovered'])} 个已对齐音节；延续 {len(report['aligned_continuations'])} 个同音节尾部；排除 {len(report['cross_voice_exclusions'])} 个重复主唱片段。", flush=True)
        if report['aligned_coverage']['voiced_gap_count']:
            print(f"音符覆盖提示：{report['aligned_coverage']['voiced_gap_count']} 处已有定时歌词和有声音高，但音符尚未完整覆盖；请按质量回执检查，这不是已确认漏音数。",flush=True)
        if not _state['write_pitch']:kwargs['rmvpe_result']=None
        return native_export(result, ctx, **kwargs)

    game_api.extract_vowel_boundaries = boundaries
    game_api.load_game_model = load_game_safe
    hybrid.load_game_model = load_game_safe
    lfa_api.LyricMatcher.align_lyric_with_asr = match
    hybrid._run_game_stage, hybrid._export_outputs = stage, export
    hybrid._extract_pitch_curve = extract_pitch
    alignment.run_tifa_fa = align
    _installed = True
