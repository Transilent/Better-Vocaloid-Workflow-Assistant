"""Read-only scoring of Mandarin contours and Cantonese 0243 intervals.

Wrap the optional export dictionaries for pronunciation. Keep the score rules
and the JyutFit register tolerances independent of host pitch representations.
"""
from functools import lru_cache
from itertools import groupby
import re

from vwa.analysis.phrase_segmenter import segment_vocal_phrases
from vwa.app.common import ROOT, bundled_export_module

_HAN = re.compile(r'[\u3400-\u9fff]')
_NUMBER = re.compile(r'[a-züv]+[1-6]')
_LIKELY_PINYIN = re.compile(
    r'^(?:[bpmfdtnlgkhjqxrzcsyw]|zh|ch|sh)?'
    r'(?:a|o|e|i|u|v|ü|ai|ei|ui|ao|ou|iu|ie|ve|üe|er|an|en|in|un|vn|ün|ang|eng|ing|ong|ia|iao|ian|iang|iong|ua|uo|uai|uan|uang|ue)$'
)
_YUE = re.compile(r'[嘅喺唔咗嘢睇佢啲嚟]|[a-z]+6$|^(?:[a-z]+m|[a-z]*(?:aa|oe|eo|yuet|oi|au|ung|eot|eon)[a-z]*)[1-6]$|[ptk][136]$')
_PARTICLES = frozenset('的了啊呢吧吗嗎呀嘛着著过過')
_RUNG = {4: 0, 6: 1, 9: 1, 3: 2, 8: 2, 5: 2, 1: 3, 7: 3, 2: 3}
_CHECKED = {1: 7, 3: 8, 6: 9}
_HINT = {2: '字头可低起 -130¢ 上挑', 3: '字头可做 -120¢ 浅凹折回', 4: '字头可抬高 +80¢ 后回落'}

# The bundled character dictionary chooses from a set. Pin both syllables
# together so even the neighbouring character has a reproducible reading.
_WORDS = """
音乐 jam1 ngok6 乐器 ngok6 hei3 乐队 ngok6 deoi6 乐迷 ngok6 mai4 乐章 ngok6 zoeng1
乐曲 ngok6 kuk1 奏乐 zau3 ngok6 快乐 faai3 lok6 乐园 lok6 jyun4 欢乐 fun1 lok6
乐意 lok6 ji3 可乐 ho2 lok6 银行 ngan4 hong4 行业 hong4 jip6 行列 hong4 lit6
同行 tung4 hang4 行走 hang4 zau2 行人 hang4 jan4 旅行 leoi5 hang4 流行 lau4 hang4
行李 hang4 lei5 不会 bat1 wui5 学会 hok6 wui5 都会 dou1 wui5 误会 ng6 wui6
机会 gei1 wui6 体会 tai2 wui6 领会 ling5 wui6 约会 joek3 wui6 相会 soeng1 wui6
社会 se5 wui6 聚会 zeoi6 wui6 开会 hoi1 wui6 总会 zung2 wui5 只会 zi2 wui5
重要 zung6 jiu3 重逢 cung4 fung4 重复 cung4 fuk1 重新 cung4 san1 重来 cung4 loi4
重温 cung4 wan1 重演 cung4 jin2 重生 cung4 sang1 沉重 cam4 zung6 珍重 zan1 zung6
尊重 zyun1 zung6 看重 hon3 zung6 长大 zoeng2 daai6 成长 sing4 zoeng2 长夜 coeng4 je6
长久 coeng4 gau2 漫长 maan6 coeng4 长路 coeng4 lou6 长街 coeng4 gaai1 长发 coeng4 faat3
长空 coeng4 hung1 长相 zoeng2 soeng3 长城 coeng4 sing4 长途 coeng4 tou4 觉得 gok3 dak1
睡觉 seoi6 gaau3 感觉 gam2 gok3 知觉 zi1 gok3 自觉 zi6 gok3 错觉 co3 gok3
可以 ho2 ji5 所以 so2 ji5 可惜 ho2 sik1 可能 ho2 nang4 可爱 ho2 oi3
可是 ho2 si6 还是 waan4 si6 归还 gwai1 waan4 还有 waan4 jau5 还要 waan4 jiu3
发现 faat3 jin6 头发 tau4 faat3 发觉 faat3 gok3 发生 faat3 sang1 出发 ceot1 faat3
明白 ming4 baak6 白色 baak6 sik1 空白 hung1 baak6 告白 gou3 baak6 分开 fan1 hoi1
部分 bou6 fan6 身分 san1 fan6 分手 fan1 sau2 分离 fan1 lei4 分别 fan1 bit6
分秒 fan1 miu5 难过 naan4 gwo3 灾难 zoi1 naan6 困难 kwan3 naan4 苦难 fu2 naan6
难忘 naan4 mong4 难得 naan4 dak1 安静 on1 zing6 宁静 ning4 zing6 平静 ping4 zing6
时间 si4 gaan1 中间 zung1 gaan1 空间 hung1 gaan1 人间 jan4 gaan1 瞬间 seon3 gaan1
房间 fong4 gaan1 之间 zi1 gaan1 间隔 gaan3 gaak3 好像 hou2 zoeng6 好看 hou2 hon3
好好 hou2 hou2 喜好 hei2 hou3 爱好 oi3 hou3 美好 mei5 hou2 你好 nei5 hou2
应该 jing1 goi1 应当 jing1 dong1 应用 jing3 jung6 答应 daap3 jing3 回应 wui4 jing3
反应 faan2 jing3 知道 zi1 dou6 道理 dou6 lei5 味道 mei6 dou6 道别 dou6 bit6
相爱 soeng1 oi3 相信 soeng1 seon3 相遇 soeng1 jyu6 相思 soeng1 si1 相片 soeng3 pin2
照片 ziu3 pin2 真相 zan1 soeng3 模样 mou4 joeng6 将来 zoeng1 loi4 将军 zoeng1 gwan1
将会 zoeng1 wui5 离别 lei4 bit6 别离 bit6 lei4 别人 bit6 jan4 只要 zi2 jiu3
只有 zi2 jau5 只是 zi2 si6 一只 jat1 zek3 为了 wai6 liu5 因为 jan1 wai6
以为 ji5 wai4 成为 sing4 wai4 作为 zok3 wai4 行为 hang4 wai4 再见 zoi3 gin3
看见 hon3 gin3 看着 hon3 zoek6 听见 teng1 gin3 听说 teng1 syut3 说话 syut3 waa6
说过 syut3 gwo3 过去 gwo3 heoi3 经过 ging1 gwo3 了解 liu5 gaai2 了结 liu5 git3
忘记 mong4 gei3 记得 gei3 dak1 得到 dak1 dou3 值得 zik6 dak1 舍得 se2 dak1
"""
_tokens = _WORDS.split()
YUE_WORDS = {word: (a, b) for word, a, b in zip(*[iter(_tokens)] * 3, strict=True)}
_TRADITIONAL = str.maketrans(
    '樂隊章歡銀業會學誤機體領約社聚開總複來溫長發覺錯愛還歸現頭離別難過災靜寧間時應當樣將軍為見聽說話經結記捨隻',
    '乐队章欢银业会学误机体领约社聚开总复来温长发觉错爱还归现头离别难过灾静宁间时应当样将军为见听说话经结记舍只')


@lru_cache(maxsize=2)
def _provider(name):
    try:
        return bundled_export_module(ROOT, name)
    except (ImportError, OSError):
        return None


def _readings(text, language):
    if language == 'zh':
        provider = _provider('pypinyin')
        if provider:
            return provider.lazy_pinyin(text, style=provider.Style.TONE3, neutral_tone_with_five=True,
                                        errors=lambda chars: list(chars))
        return [''] * len(text)
    simple = text.translate(_TRADITIONAL)
    result = [''] * len(text)
    for i in range(len(text) - 1):
        if word := YUE_WORDS.get(simple[i:i+2]):
            result[i:i+2] = word
    if '' in result and (provider := _provider('jyutping')):
        fallback = provider.get(text, multiple=True)
        result = [value or min(options or (), default='') for value, options in zip(result, fallback)]
    return result


def _language(tokens, reference):
    # The two numeric alphabets overlap. Prefer Mandarin for shared spellings.
    hanzi = _HAN.findall(''.join(tokens) + reference)
    if any(_YUE.search(t) for t in tokens if _NUMBER.fullmatch(t)) or (
            hanzi and sum(bool(_YUE.fullmatch(c)) for c in hanzi) >= .1 * len(hanzi)):
        return 'yue'
    if hanzi or any(_NUMBER.fullmatch(t) for t in tokens):
        return 'zh'
    return 'auto'


def _groups(notes, phrases):
    if phrases is None:
        phrases = segment_vocal_phrases(notes)
    owners = {}
    for i, p in enumerate(phrases):
        ids = p.get('note_ids', ()) if isinstance(p, dict) else getattr(p, 'note_ids', p)
        owners.update(dict.fromkeys(ids, i))
    group = []
    for n in notes:
        token = n['lyric']
        if group and (token in ('br', 'r', 'rest', 'breath') or
                      owners.get(n['id'], n['id']) != owners.get(group[-1]['id'], group[-1]['id']) or
                      n['start'] - group[-1]['end'] >= .22 - 1e-9):
            yield group
            group = []
        if token in ('br', 'r', 'rest', 'breath'):
            continue
        if token in ('-', '+', '+~', '+*', ''):
            if group:
                group[-1]['end'] = max(group[-1]['end'], n['end'])
            continue
        group.append(n)
    if group:
        yield group


def _resolve(group, language, overrides):
    for han, items in groupby(group, key=lambda n: bool(_HAN.fullmatch(n['lyric']))):
        rows = list(items)
        if han and any(n['id'] not in overrides and n['lyric'] not in overrides for n in rows):
            readings = _readings(''.join(n['lyric'] for n in rows), language)
        else:
            readings = [n['lyric'] for n in rows]
        for n, reading in zip(rows, readings):
            syllable = str(overrides.get(n['id'], overrides.get(n['lyric'], reading))).lower()
            tone = int(syllable[-1]) if re.fullmatch('[a-züv]*[1-9]', syllable) else 0
            if language == 'yue':
                if syllable[:-1].endswith(('p', 't', 'k')):
                    tone = _CHECKED.get(tone, tone)
            elif n['lyric'] in _PARTICLES:
                tone = 5
            elif tone > 5:
                tone = 0
            n.update(tone=tone, syllable=syllable)
    if language == 'zh':
        for n, following in zip(group, group[1:]):
            after = following['tone']
            if n['tone'] == after == 3:
                n['tone'] = 2
            elif n['lyric'] in ('一', '不') and after == 4:
                n['tone'] = 2
            elif n['lyric'] == '一' and after in (1, 2, 3):
                n['tone'] = 4


def _cantonese(prev, tone, delta):
    change = _RUNG[tone] - _RUNG[prev]
    if ((change * delta < 0 and abs(delta) >= 2) or
            (prev == 4 and tone != 4 and delta <= 0) or (tone == 4 and prev != 4 and delta >= 1)):
        return 'cantonese_tone_clash', 'high'
    if change * delta < 0 or (not change and abs(delta) >= 5):
        return 'cantonese_tone_mild', 'medium'


def _mandarin(prev, tone, delta, duration, following):
    if tone == 3 and delta >= 3 and duration >= .18 and (following is None or following <= 0):
        return 'tone3_high_peak', 'high'
    if tone == 4 and delta >= 4:
        if prev == 4 and delta >= 5:
            return 'tone4_steep_rise', 'medium'
        if following is None or following >= 0:
            return 'tone4_steep_rise', 'high'
    if tone == 2 and delta <= -4:
        if following is not None:
            return 'tone2_steep_drop', 'high'
        if delta <= -5:
            return 'tone2_steep_drop', 'medium'


def _rescued(stats, tone, language):
    if not stats:
        return False
    if tone == 4:
        return stats.get('onset_max_cents', 0) - stats.get('tail_cents', 0) >= 60
    low = stats.get('onset_min_cents', 0)
    rise = stats.get('body_cents', 0) - low
    if tone == 2 or (language == 'yue' and tone == 5):
        return low <= -65 and rise >= 55
    return language == 'zh' and tone == 3 and low <= -60 and rise >= 45

def analyze_tone_alignment(notes, *, phrases=None, language='auto', reference_text=None, attached_hanzi=None,
                           pitch_contours=None, pitch_sampler=None, tone_overrides=None, include_rescued=False):
    """Score ordered note dictionaries. Overrides map note IDs or lyrics to tones or numbered syllables.

    The sampler receives a note dictionary only when a clash needs checking.
    Missing pronunciations break comparisons, never bridge an unknown word.
    """
    if language not in ('zh', 'yue', 'auto'):
        raise ValueError('Expected auto, zh or yue.')
    rows = [dict(n, lyric=str(n.get('lyric') or '').strip().lower()) for n in notes]
    reference = reference_text or attached_hanzi or ''
    mapping = reference if isinstance(reference, dict) else {}
    text = ''.join(mapping.values()) if mapping else str(reference)
    groups = list(_groups(rows, phrases))
    lexical = [n for group in groups for n in group]
    tokens = [n['lyric'] for n in lexical]
    overrides = tone_overrides or {}
    if language == 'auto':
        language = _language(tokens, text)
        if language == 'auto' and overrides:
            language = 'zh'
    report = dict(language=language, status='ok', issues=[], rescued_count=0, resolved_count=0)
    if not lexical:
        return dict(report, status='unsupported_language')
    chars = iter(_HAN.findall(text))
    for n in lexical:
        char = mapping.get(n['id']) if mapping else next(chars, None)
        if char and re.fullmatch('[a-züv]+', n['lyric']):
            n['lyric'] = char
    if not overrides and all(re.fullmatch('[a-züv]+', n['lyric']) for n in lexical):
        pinyin_hits = sum(bool(_LIKELY_PINYIN.fullmatch(n['lyric'])) for n in lexical)
        if language in ('zh', 'yue') or pinyin_hits >= max(1, len(lexical) * .7):
            return dict(report, language='zh' if language == 'auto' else language,
                        status='needs_hanzi_reference', message='挂汉字对照后即可启用倒字协音体检')
        return dict(report, status='unsupported_language')
    if language == 'auto':
        return dict(report, status='unsupported_language')

    yue = language == 'yue'
    for group in groups:
        _resolve(group, language, overrides)
        for i, n in enumerate(group):
            tone = n['tone']
            if not tone:
                continue
            report['resolved_count'] += 1
            duration = round(n['end'] - n['start'], 9)
            base = dict(note_id=n['id'], lyric=n['lyric'], tone=tone, syllable=n['syllable'],
                        start=n['start'], end=n['end'], pitch=n['pitch'], rescued_by_pitch=False)
            if yue and tone in (7, 8, 9) and duration > .45:
                report['issues'].append(dict(base, category='checked_tone_too_long', severity='medium',
                                             duration=duration, candidate_tones=[]))
            if not i or not (prev := group[i-1]['tone']) or (not yue and 5 in (tone, prev)):
                continue
            delta = n['pitch'] - group[i-1]['pitch']
            following = group[i+1]['pitch'] - n['pitch'] if i+1 < len(group) else None

            def clash(candidate):
                if yue:
                    return _cantonese(prev, candidate, delta)
                return _mandarin(prev, candidate, delta, duration, following)

            finding = clash(tone)
            if not finding:
                continue
            stats = pitch_sampler(n) if pitch_sampler else (pitch_contours or {}).get(n['id'])
            rescued = _rescued(stats, tone, language)
            report['rescued_count'] += int(rescued)
            if rescued and not include_rescued:
                continue
            base.update(category=finding[0], severity=finding[1], prev_note_id=group[i-1]['id'],
                        prev_tone=prev, delta_pitch=delta, rescued_by_pitch=rescued,
                        candidate_tones=[t for t in range(1, 7 if yue else 5) if not clash(t)])
            if not yue:
                base['rescue_hint'] = _HINT[tone]
            report['issues'].append(base)
    if not report['resolved_count']:
        report['status'] = 'tone_unavailable'
    return report
