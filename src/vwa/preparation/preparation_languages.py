"""Language choices and recognition requirements shared by preparation entry points."""

from dataclasses import dataclass
import re
from typing import Literal, get_args
import unicodedata


PreparationLanguage = Literal['zh', 'yue', 'ja', 'en']
LANGUAGES = get_args(PreparationLanguage)
QWEN_FEATURE = 'chinese'  # Persisted component ID used by existing downloads.
QWEN_TITLE = '中文 / 粤语 / 英文歌词识别'
QWEN_MODEL = 'experiments/Qwen3-ASR-1.7B-dml'
ROMAJI_MODEL = 'experiments/romajiASR'
DEFAULT_MIDI_BACKEND = 'v2'
DEFAULT_ALIGNMENT_ENGINE = 'tifa'
TIFA_MODEL = 'models/tifa-1.0-onnx'
KASHI_G2P_MODEL = 'models/kashi-g2p-onnx'
KASHI_G2P_ENGINE = 'kashi-g2p-onnx'
ENGLISH_DICTIONARY = 'ds_cmudict-07b.txt'
_ENGLISH_JOINERS = str.maketrans('‘’‐‑', "''--")


@dataclass(frozen=True)
class LanguageProfile:
    label: str
    recognition_label: str
    asr_feature: str
    asr_settings_key: str
    asr_model: str


PROFILES = {
    'zh': LanguageProfile('中文', '中文识别', QWEN_FEATURE, 'asr_model', QWEN_MODEL),
    'yue': LanguageProfile('粤语', '粤语识别', QWEN_FEATURE, 'asr_model', QWEN_MODEL),
    'ja': LanguageProfile('日语', '日语识别', 'japanese', 'phoneme_asr_model', ROMAJI_MODEL),
    'en': LanguageProfile('英文', '英文识别', QWEN_FEATURE, 'asr_model', QWEN_MODEL),
}


def normalize_preparation_request(request):
    """Upgrade historical preparation options for execution without writing the request."""
    tools = dict(request.get('tools', {}))
    configured = str(tools.get('vocal2midi', '')).replace('\\', '/').rstrip('/')
    if not configured or configured.rsplit('/', 1)[-1].casefold() == 'vocal2midi':
        tools['vocal2midi'] = 'dependencies/vocal2midi2'
    return {**request, 'midi_backend': DEFAULT_MIDI_BACKEND,
            'alignment_engine': DEFAULT_ALIGNMENT_ENGINE, 'tools': tools}


def load_preparation_request(job):
    import json
    from pathlib import Path

    request = json.loads((Path(job) / 'request.json').read_text(encoding='utf-8-sig'))
    return normalize_preparation_request(request)


def effective_preparation_options(options):
    return {**options, 'midi_backend': DEFAULT_MIDI_BACKEND, 'alignment_engine': DEFAULT_ALIGNMENT_ENGINE}


def normalize_english_punctuation(text):
    return unicodedata.normalize('NFKC', text).translate(_ENGLISH_JOINERS)


def lyric_continuation(text):
    """Classify continuation lyrics used by MIDI, OpenUtau and Synthesizer V."""
    text = normalize_english_punctuation(text.strip())
    if text in ('-', '−', 'ー', '++', '+~', '+*'):
        return 'hold'
    if text == '+':
        return 'syllable'
    if re.fullmatch(r'\+[0-9]+', text):
        return 'anchor'
    return None


def english_words(text):
    """Match the bundled English ASR/HFA word alphabet and joiner rules."""
    text = normalize_english_punctuation(text)
    return re.findall(r"[A-Za-z]+(?:['-][A-Za-z]+)*", text)


def lyric_output_mode(request, get_setting):
    language = request['language']
    if language == 'en':
        return 'word'
    if language == 'zh' and 'zh_lyric_mode' in request:
        mode = request['zh_lyric_mode']
        if mode not in ('hanzi', 'pinyin'):
            raise ValueError('任务中的中文歌词格式无效，请重新建立任务。')
        return mode
    if language == 'yue':
        if 'yue_lyric_mode' in request:
            mode = request['yue_lyric_mode']
            if mode not in ('hanzi', 'jyutping'):
                raise ValueError('任务中的粤语歌词格式无效，请重新建立任务。')
            return mode
        return {'汉字': 'hanzi', '粤拼': 'jyutping'}.get(
            get_setting('lyric_output_mode_yue', '汉字'), 'hanzi')
    if language == 'ja':
        if 'ja_lyric_mode' in request:
            mode = request['ja_lyric_mode']
            if mode not in ('romaji', 'kana'):
                raise ValueError('任务中的日语歌词格式无效，请重新建立任务。')
            return mode
        return {'罗马音': 'romaji', '假名': 'kana'}.get(
            get_setting('lyric_output_mode_ja', '罗马音'), 'romaji')
    default = '汉字' if language == 'zh' else '罗马音'
    return {'汉字': 'hanzi', '拼音': 'pinyin', '罗马音': 'romaji', '假名': 'kana'}.get(
        get_setting('lyric_output_mode_' + language, default), 'auto')
