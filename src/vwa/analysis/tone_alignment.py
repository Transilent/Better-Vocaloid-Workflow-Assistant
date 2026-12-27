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
_KANA_HANGUL = re.compile(r'[\u3040-\u30ff\uac00-\ud7af]')
_NUMBER = re.compile(r'[a-züv]+[1-6]')
_BARE_LATIN = re.compile(r'[a-züv]+')
_BREATH = re.compile(r'^(?:br[a-z]?\d*|r|rest|breath)$')
_YUE = re.compile(
    r'[嘅喺唔咗嘢睇佢啲嚟冇咁哋嗰咩]|[a-z]+6$|'
    r'^(?:[a-z]+m|[a-z]*(?:aa|oe|eo|yuet|oi|au|ung|eot|eon)[a-z]*)[1-6]$|[ptk][136]$'
)
_PARTICLES = frozenset('的了啊呢吧吗嗎呀嘛着著过過')
_DE_LEXICAL_PREV = frozenset('值舍捨觉覺记記难難获獲赢贏晓曉')
_DE_LEXICAL_NEXT = frozenset('到失罪意知')
_RUNG = {4: 0, 6: 1, 9: 1, 3: 2, 8: 2, 5: 2, 1: 3, 7: 3, 2: 3}
_CHECKED = {1: 7, 3: 8, 6: 9}
_HINT = {2: '字头可低起 -130¢ 上挑', 3: '字头可做 -120¢ 浅凹折回', 4: '字头可抬高 +80¢ 后回落'}

# Canonical Mandarin Pinyin syllable inventory (prevents Japanese romaji ko/ro/no/to/ki/ri... false positives).
_VALID_PINYIN = frozenset((
    'a ai an ang ao '
    'ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu '
    'ca cai can cang cao ce cen ceng cha chai chan chang chao che chen cheng chi chong chou chu chua chuai chuan chuang chui chun chuo ci cong cou cu cuan cui cun cuo '
    'da dai dan dang dao de dei den deng di dia dian diao die ding diu dong dou du duan dui dun duo '
    'e ei en eng er '
    'fa fan fang fei fen feng fo fou fu '
    'ga gai gan gang gao ge gei gen geng gong gou gu gua guai guan guang gui gun guo '
    'ha hai han hang hao he hei hen heng hong hou hu hua huai huan huang hui hun huo '
    'ji jia jian jiang jiao jie jin jing jiong jiu ju juan jue jun '
    'ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo '
    'la lai lan lang lao le lei leng li lia lian liang liao lie lin ling liu lo long lou lu luan lun luo lv lve lü lüe '
    'ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu '
    'na nai nan nang nao ne nei nen neng ni nian niang niao nie nin ning niu nong nou nu nuan nun nuo nv nve nü nüe '
    'o ou '
    'pa pai pan pang pao pei pen peng pi pian piao pie pin ping po pou pu '
    'qi qia qian qiang qiao qie qin qing qiong qiu qu quan que qun '
    'ran rang rao re ren reng ri rong rou ru rua ruan rui run ruo '
    'sa sai san sang sao se sen seng sha shai shan shang shao she shei shen sheng shi shou shu shua shuai shuan shuang shui shun shuo si song sou su suan sui sun suo '
    'ta tai tan tang tao te tei teng ti tian tiao tie ting tong tou tu tuan tui tun tuo '
    'wa wai wan wang wei wen weng wo wu '
    'xi xia xian xiang xiao xie xin xing xiong xiu xu xuan xue xun '
    'ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun '
    'za zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng zhi zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo'
).split())

# High-frequency Mandarin lyric polyphone corrections where pypinyin defaults miss poetic usage.
_ZH_WORDS = {
    '化为': ('hua4', 'wei2'),
    '成为': ('cheng2', 'wei2'),
    '作为': ('zuo4', 'wei2'),
    '以为': ('yi3', 'wei2'),
    '白发': ('bai2', 'fa4'),
    '黑发': ('hei1', 'fa4'),
    '长发': ('chang2', 'fa4'),
    '发尾': ('fa4', 'wei3'),
    '发梢': ('fa4', 'shao1'),
}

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
便宜 pin4 ji4 少年 siu3 nin4 相处 soeng1 cyu2 为何 wai6 ho4 亲切 can1 cit3
数量 sou3 loeng6 命运 ming6 wan6
"""
_tokens = _WORDS.split()
YUE_WORDS = {word: (a, b) for word, a, b in zip(*[iter(_tokens)] * 3, strict=True)}

# Vernacular Cantonese characters missing from jyutping 0.3.4 plus high-frequency
# single-char defaults where alphabetical min() otherwise picks obscure/checked readings.
_YUE_CHAR_STR = """
佢 keoi5 嘅 ge3 喺 hai2 唔 m4 咗 zo2 嘢 je5 睇 tai2 啲 di1 嚟 lai4
裏 lei5 里 lei5 冇 mou5 咁 gam3 哋 dei6 嗰 go2 呢 nei1 咩 me1 嘛 maa3
会 wui5 度 dou6 便 pin4 少 siu3 处 cyu2 为 wai6 切 cit3 数 sou3 量 loeng6
命 ming6 乐 lok6 行 hang4 长 coeng4 重 cung4 觉 gok3 好 hou2 发 faat3 分 fan1
难 naan4 间 gaan1 应 jing1 道 dou6 相 soeng1 将 zoeng1 别 bit6 只 zi2 见 gin3
看 hon3 说 syut3 过 gwo3 了 liu5 得 dak1 运 wan6 亲 can1
"""
_YUE_CHAR_TOKENS = _YUE_CHAR_STR.split()
YUE_CHARS = {ch: reading for ch, reading in zip(*[iter(_YUE_CHAR_TOKENS)] * 2, strict=True)}

_TRADITIONAL = str.maketrans(
    '樂隊章歡銀業會學誤機體領約社聚開總複來溫長發覺錯愛還歸現頭離別難過災靜寧間時應當樣將軍為見聽說話經結記捨隻處數運親',
    '乐队章欢银业会学误机体领约社聚开总复来温长发觉错爱还归现头离别难过灾静宁间时应当样将军为见听说话经结记舍只处数运亲',
)


@lru_cache(maxsize=2)
def _provider(name):
    try:
        return bundled_export_module(ROOT, name)
    except (ImportError, OSError):
        return None


def _norm_pinyin(token):
    return str(token or '').strip().lower().replace('ü', 'v').replace('u:', 'v')


def _readings(text, language):
    simple = text.translate(_TRADITIONAL)
    if language == 'zh':
        provider = _provider('pypinyin')
        if provider:
            result = list(provider.lazy_pinyin(text, style=provider.Style.TONE3, neutral_tone_with_five=True,
                                               errors=lambda chars: list(chars)))
        else:
            result = [''] * len(text)
        for i in range(len(text) - 1):
            if word := _ZH_WORDS.get(simple[i:i+2]):
                result[i:i+2] = word
        return result
    result = [''] * len(text)
    for i in range(len(text) - 1):
        if word := YUE_WORDS.get(simple[i:i+2]):
            result[i:i+2] = word
    for i, (orig, simp) in enumerate(zip(text, simple)):
        if not result[i]:
            result[i] = YUE_CHARS.get(orig) or YUE_CHARS.get(simp, '')
    if '' in result and (provider := _provider('jyutping')):
        fallback = provider.get(text, multiple=True)
        result = [value or min(options or (), default='') for value, options in zip(result, fallback)]
    return result


def _align_reference_hanzi(lexical, hanzi_chars):
    """Align raw Hanzi characters onto Pinyin notes via banded DP when pypinyin is available."""
    latin_indices = [i for i, n in enumerate(lexical) if _BARE_LATIN.fullmatch(n['lyric'])]
    if not latin_indices or not hanzi_chars:
        return {}
    if len(latin_indices) == len(hanzi_chars):
        return {lexical[i]['id']: ch for i, ch in zip(latin_indices, hanzi_chars)}
    provider = _provider('pypinyin')
    if provider is None:
        return {lexical[i]['id']: ch for i, ch in zip(latin_indices, hanzi_chars)}
    ref_py = [
        _norm_pinyin(syl) for syl in provider.lazy_pinyin(
            ''.join(hanzi_chars), style=provider.Style.NORMAL, errors=lambda chars: list(chars),
        )
    ]
    got_py = [_norm_pinyin(lexical[i]['lyric']) for i in latin_indices]
    n, m = len(ref_py), len(got_py)
    band = max(16, abs(n - m) + 12)
    neg = -1e9
    dp = {(0, 0): 0.0}
    bt = {}
    for i in range(n + 1):
        j_lo = max(0, i - band)
        j_hi = min(m, i + band)
        for j in range(j_lo, j_hi + 1):
            if i == 0 and j == 0:
                continue
            best, move = neg, ''
            if i > 0 and j > 0 and (i - 1, j - 1) in dp:
                a, b = ref_py[i - 1], got_py[j - 1]
                score = 2.0 if a == b else (-0.4 if a and b and (a[0] == b[0] or a in b or b in a) else -1.2)
                cand = dp[(i - 1, j - 1)] + score
                if cand > best:
                    best, move = cand, 'M'
            if i > 0 and (i - 1, j) in dp:
                cand = dp[(i - 1, j)] - 1.0
                if cand > best:
                    best, move = cand, 'D'
            if j > 0 and (i, j - 1) in dp:
                cand = dp[(i, j - 1)] - 1.0
                if cand > best:
                    best, move = cand, 'I'
            if move:
                dp[(i, j)] = best
                bt[(i, j)] = move
    i, j = n, m
    mapping = {}
    while i > 0 or j > 0:
        move = bt.get((i, j))
        if move == 'M':
            mapping[lexical[latin_indices[j - 1]]['id']] = hanzi_chars[i - 1]
            i -= 1
            j -= 1
        elif move == 'D':
            i -= 1
        elif move == 'I':
            j -= 1
        else:
            break
    return mapping


def _language(tokens, reference):
    combined = ''.join(tokens) + reference
    if _KANA_HANGUL.search(combined):
        return 'auto'
    # The two numeric alphabets overlap. Prefer Mandarin for shared spellings.
    hanzi = _HAN.findall(combined)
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
        is_breath = bool(_BREATH.fullmatch(token))
        if group and (is_breath or
                      owners.get(n['id'], n['id']) != owners.get(group[-1]['id'], group[-1]['id']) or
                      n['start'] - group[-1]['end'] >= .18 - 1e-9):
            yield group
            group = []
        if is_breath:
            continue
        if token in ('-', '+', '+~', '+*', ''):
            if group:
                group[-1]['end'] = max(group[-1]['end'], n['end'])
                if n.get('pitch') is not None:
                    group[-1]['exit_pitch'] = n['pitch']
            continue
        n.setdefault('exit_pitch', n['pitch'])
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
            n.update(tone=tone, raw_tone=tone, syllable=syllable)
    if language == 'zh':
        for i, n in enumerate(group):
            prev_ch = group[i - 1]['lyric'] if i > 0 else ''
            next_ch = group[i + 1]['lyric'] if i + 1 < len(group) else ''
            # Structural particle 得 (e.g. 去得完美) and reduplicated 地 (e.g. 慢慢地)
            if n['lyric'] == '得' and i > 0 and prev_ch not in _DE_LEXICAL_PREV and next_ch not in _DE_LEXICAL_NEXT:
                n['tone'] = n['raw_tone'] = 5
            elif n['lyric'] == '地' and i >= 2 and prev_ch == group[i - 2]['lyric'] and _HAN.fullmatch(prev_ch):
                n['tone'] = n['raw_tone'] = 5
        for i, (n, following) in enumerate(zip(group, group[1:])):
            after = following['tone']
            prev_ch = group[i - 1]['lyric'] if i > 0 else ''
            if n['tone'] == after == 3:
                n['tone'] = 2
            elif n['lyric'] == '不' and after == 4:
                n['tone'] = 2
            elif n['lyric'] == '一' and prev_ch != '第' and following['lyric'] != '一':
                if after == 4:
                    n['tone'] = 2
                elif after in (1, 2, 3):
                    n['tone'] = 4


def _cantonese(prev, tone, delta):
    change = _RUNG[tone] - _RUNG[prev]
    if ((change * delta < 0 and abs(delta) >= 2) or
            (prev == 4 and tone != 4 and delta <= 0) or (tone == 4 and prev != 4 and delta >= 1)):
        return 'cantonese_tone_clash', 'high'
    if change * delta < 0 or (not change and abs(delta) >= 5):
        return 'cantonese_tone_mild', 'medium'


def _mandarin(prev, tone, delta, duration, following, *, raw_tone=None):
    if tone == 3 and delta >= 3 and duration >= .18 and (following is None or following <= 0):
        return 'tone3_high_peak', 'high'
    if tone == 4 and delta >= 4:
        if prev == 4 and delta >= 5:
            return 'tone4_steep_rise', 'medium'
        if following is None or following >= 0:
            return 'tone4_steep_rise', 'high' if duration >= .16 else 'medium'
    if tone == 2 and delta <= -4:
        # Tone 3 sandhi-derived tone 2 naturally sits comfortably on downward intervals.
        if raw_tone == 3:
            return None
        if following is not None:
            return 'tone2_steep_drop', 'high' if duration >= .16 else 'medium'
        if delta <= -5:
            return 'tone2_steep_drop', 'medium'


RESCUE_INTENSITIES = ('light', 'standard', 'strong')


def plan_tone_rescue_points(duration_s, tone, language='zh', *, intensity='standard', delta_pitch=0):
    """Return note-relative seconds and cents. Keep the dip inside the sampled onset."""
    if intensity not in RESCUE_INTENSITIES:
        raise ValueError('Unknown rescue intensity.')
    if not 0 < duration_s < float('inf'):
        raise ValueError('Expected a positive finite duration.')
    scale = (.65, 1., 1.35)[RESCUE_INTENSITIES.index(intensity)]
    if tone == 2 or (language == 'yue' and tone == 5):
        shape = [(0., -130), (.12, -115), (.32, -20), (.52, 0), (1., 0)]
    elif language == 'zh' and tone == 3:
        dip = min(.18, .08 / duration_s)
        shape = [(0., -15), (dip, -120), (.50, 0), (1., 0)]
    elif tone == 4:
        shape = [(0., 80), (.14, 70), (.48, 5), (.90, -55), (1., -45)]
    else:
        return [(0., 0.), (duration_s, 0.)]
    if duration_s < .10:
        scale = min(scale, 80 / max(abs(y) for _, y in shape))
    return [(x * duration_s, y * scale) for x, y in shape]


def _rescued(stats, tone, language, *, delta_pitch=0):
    if not stats:
        return False
    if tone == 4:
        onset_max = stats.get('onset_max_cents', 0)
        body = stats.get('body_cents', 0)
        tail = stats.get('tail_cents', 0)
        return onset_max >= 35 and (onset_max - tail) >= 60 and (onset_max - body) >= 25
    low = stats.get('onset_min_cents', 0)
    rise = stats.get('body_cents', 0) - low
    if tone == 2 or (language == 'yue' and tone == 5):
        return low <= -65 and rise >= 55
    if language == 'zh' and tone == 3:
        if not (low <= -60 and rise >= 45):
            return False
        # On steep upward leaps (>= 5st), a pure monotonic incoming portamento is not a Tone-3 dip.
        if delta_pitch >= 5 and 'onset_start_cents' in stats:
            start_c = stats['onset_start_cents']
            return (start_c - low) >= 20 or low <= -100 and stats.get('body_cents', 0) <= -15
        return True
    return False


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
    report = dict(language=language, status='ok', issues=[], rescued_count=0, resolved_count=0)
    if not lexical:
        return dict(report, status='unsupported_language')
    if language == 'auto' and _KANA_HANGUL.search(''.join(tokens) + text):
        return dict(report, status='unsupported_language')
    if language == 'auto':
        language = _language(tokens, text)
        if language == 'auto' and overrides:
            language = 'zh'
        report['language'] = language

    hanzi_chars = _HAN.findall(text)
    if mapping:
        for n in lexical:
            if (char := mapping.get(n['id'])) and _BARE_LATIN.fullmatch(n['lyric']):
                n['lyric'] = char
    elif hanzi_chars:
        aligned = _align_reference_hanzi(lexical, hanzi_chars)
        for n in lexical:
            if (char := aligned.get(n['id'])) and _BARE_LATIN.fullmatch(n['lyric']):
                n['lyric'] = char

    bare_latin = [n['lyric'] for n in lexical if _BARE_LATIN.fullmatch(n['lyric'])]
    has_han = any(_HAN.fullmatch(n['lyric']) for n in lexical)
    has_num = any(_NUMBER.fullmatch(n['lyric']) for n in lexical)
    if not overrides and not has_han and not has_num and len(bare_latin) >= max(1, len(lexical) * .85):
        pinyin_hits = sum(_norm_pinyin(tok) in _VALID_PINYIN for tok in bare_latin)
        if language in ('zh', 'yue') or pinyin_hits >= max(1, len(bare_latin) * .85):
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
            prev_note = group[i - 1]
            delta = n['pitch'] - prev_note.get('exit_pitch', prev_note['pitch'])
            gap = n['start'] - prev_note['end']
            if abs(delta) >= 11 and gap >= .12 - 1e-9:
                continue
            following = group[i+1]['pitch'] - n.get('exit_pitch', n['pitch']) if i+1 < len(group) else None

            def clash(candidate, *, raw=None):
                if yue:
                    return _cantonese(prev, candidate, delta)
                return _mandarin(prev, candidate, delta, duration, following, raw_tone=raw)

            finding = clash(tone, raw=n.get('raw_tone'))
            if not finding:
                continue
            stats = pitch_sampler(n) if pitch_sampler else (pitch_contours or {}).get(n['id'])
            rescued = _rescued(stats, tone, language, delta_pitch=delta)
            report['rescued_count'] += int(rescued)
            if rescued and not include_rescued:
                continue
            base.update(category=finding[0], severity=finding[1], prev_note_id=prev_note['id'],
                        prev_tone=prev, delta_pitch=delta, rescued_by_pitch=rescued,
                        candidate_tones=[t for t in range(1, 7 if yue else 5) if not clash(t)])
            if not yue:
                base['rescue_hint'] = _HINT[tone]
            report['issues'].append(base)
    if not report['resolved_count']:
        report['status'] = 'tone_unavailable'
    return report
