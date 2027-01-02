"""Public NetEase song/lyric lookup and offline lyric-reference import."""
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import stat
from urllib.parse import parse_qs, urlencode, urlparse
import urllib.request

from vwa.app.common import clean_lyrics, direct_urlopen
from vwa.app.endpoints import NETEASE, netease_song_url
from vwa.formats.lyrics_io import Cue, TimedWord
from vwa.app.vwa_io import atomic_json



def song_id(value):
    text = str(value).strip()
    if re.fullmatch(r'[1-9][0-9]{0,17}', text):
        return text
    parsed = urlparse(text)
    if parsed.hostname not in ('music.163.com', 'y.music.163.com') or parsed.scheme not in ('http','https'):
        raise ValueError('请输入网易云歌曲 ID 或歌曲链接。')
    query = parse_qs(parsed.query or urlparse(parsed.fragment).query)
    route = urlparse(parsed.fragment).path if parsed.fragment.startswith('/') else parsed.path
    if not re.fullmatch(r'/(m/)?song/?',route):
        raise ValueError('请选择歌曲链接，不是歌单或歌手链接。')
    result = (query.get('id') or [''])[0]
    if not re.fullmatch(r'[1-9][0-9]{0,17}', result):
        raise ValueError('链接中没有有效的歌曲 ID。短链接请先在浏览器中展开。')
    return result


def request_api(path, payload, opener=direct_urlopen):
    endpoint = 'api/cloudsearch/pc' if path.startswith('cloudsearch/') else 'api/song/lyric'
    request = urllib.request.Request(NETEASE.base_url+endpoint+'?'+urlencode(payload),
        headers={'User-Agent':'Mozilla/5.0','Referer':NETEASE.referer})
    with opener(request,timeout=15) as response:
        data = response.read(4*1024**2+1)
    if len(data) > 4*1024**2:
        raise ValueError('歌词服务响应超过大小限制。')
    try:
        result = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise OSError('网易云歌词服务返回了异常响应。可重试或导入本地歌词文件。') from exc
    if result.get('code') != 200:
        raise OSError('网易云请求未完成：'+str(result.get('message') or result.get('code'))+'。可重试或导入本地歌词文件。')
    return result


def search(keyword, offset=0, reader=request_api):
    keyword = keyword.strip()
    if not keyword or len(keyword)>120 or offset < 0:
        raise ValueError('请输入歌名或歌手，最多 120 个字符。')
    response = reader('cloudsearch/get/web', {'s':keyword,'type':'1','limit':'20','offset':str(offset),'csrf_token':''})
    songs = (response.get('result') or {}).get('songs') or []
    return [{'id':str(s['id']), 'title':str(s.get('name','')),
             'artists':' / '.join(str(a.get('name','')) for a in (s.get('ar') or s.get('artists') or [])),
             'album':str((s.get('al') or s.get('album') or {}).get('name','')),
             'duration':float(s.get('dt') or s.get('duration') or 0)/1000} for s in songs]


@dataclass
class LyricReference:
    text: str
    cues: list
    origin: dict
    raw: str = ''
    raw_lines: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.raw_lines:
            self.raw_lines = (tuple(c.text for c in self.cues) or
                              tuple(line for line in (self.raw or self.text).splitlines() if not is_credit(line)))

    @property
    def display_text(self):
        return '\n'.join(self.raw_lines)

    def text_for(self, language):
        if self.origin.get('file_order') or language != 'en' or not (self.cues or self.raw):
            return self.text
        lines = (cue.text for cue in self.cues) if self.cues else self.raw.splitlines()
        return clean_lyrics('\n'.join(line for line in lines if not is_credit(line)),
                            preserve_lines=True, language=language)


def is_credit(text):
    if re.search(r'版权声明|未经授权|著作权人|人工智能|AI.*训练', text, re.I):
        return True
    return bool(re.match(r'^\s*(?:作词|作詞|作曲|编曲|編曲|词曲|词|曲|混音|母带|录音|制作人|制作|监制|发行|出品|演唱|歌手|翻译|lyrics?|composer|arranger|vocal)\s*[:：]',text,re.I))


def parse_yrc(text):
    cues=[]
    for line in text.splitlines():
        match=re.match(r'^\[(\d+),(\d+)\](.*)$',line)
        if not match:
            continue
        start,duration=int(match[1]),int(match[2])
        tags = list(re.finditer(r'\((\d+),(\d+),-?\d+\)', match[3]))
        words = []
        for i, tag in enumerate(tags):
            until = tags[i+1].start() if i+1 < len(tags) else len(match[3])
            onset, length = int(tag[1]), int(tag[2])
            words.append(TimedWord(onset / 1000, (onset + length) / 1000, match[3][tag.end():until]))
        content = re.sub(r'\(\d+,\d+,-?\d+\)', '', match[3]).strip()
        if duration>0 and content:
            cues.append(Cue(start/1000,(start+duration)/1000,content,tuple(words)))
    if not cues:
        raise ValueError('没有找到有效的 YRC 歌词行。')
    return cues


def parse_lrc(text, *, preserve_order=False):
    offset_match=re.search(r'\[offset:([+-]?\d+)\]',text,re.I)
    offset=int(offset_match[1])/1000 if offset_match else 0
    rows=[]
    for line in text.splitlines():
        times=list(re.finditer(r'\[(\d+):(\d+(?:\.\d+)?)\]',line))
        if not times:
            continue
        content=line[times[-1].end():].strip()
        if content:
            rows.extend((max(0,int(m[1])*60+float(m[2])+offset),content) for m in times)
    starts = sorted({start for start, _ in rows})
    ends = dict(zip(starts, starts[1:]))
    if not preserve_order:
        rows.sort(key=lambda row: row[0])
    return [Cue(start, max(start+.05, ends.get(start, start+5)), line) for start, line in rows]


def fetch(value, reader=request_api):
    identifier=song_id(value)
    response=reader('song/lyric?csrf_token=', {'id':identifier,'os':'pc','lv':'-1','kv':'-1','tv':'-1','rv':'-1','yv':'-1','ytv':'-1','yrv':'-1','csrf_token':''})
    yrc=(response.get('yrc') or {}).get('lyric','')
    lrc=(response.get('lrc') or {}).get('lyric','')
    if not yrc and not lrc:
        raise ValueError('这首歌没有可用的原文歌词，可选择其他版本或导入本地文件。')
    for format_name, raw in (('yrc', yrc), ('lrc', lrc)):
        if not raw:
            continue
        try:
            parsed = parse_yrc(raw) if format_name == 'yrc' else parse_lrc(raw)
        except ValueError:
            continue
        cues=[cue for cue in parsed if not is_credit(cue.text)]
        text=clean_lyrics(''.join(cue.text for cue in cues))
        if text:
            break
    else:
        raise ValueError('没有找到可用于校准的歌词。')
    return LyricReference(text,cues,{'provider':'netease','song_id':identifier,
        'url':netease_song_url(identifier),'format':format_name},raw)


# Preparation takes text in file order. The cue readers above still serve timed consumers.
_PREPARATION_LRC_LIMIT = 256 * 1024
_LRC_CLOCK = r'\d{1,4}:[0-5]?\d(?:[.:]\d{1,3})?'
_LRC_TIME = re.compile(r'^\s*(?:\[' + _LRC_CLOCK + r'\]\s*)+')
_LRC_WORD = re.compile(r'<' + _LRC_CLOCK + r'>|\[' + _LRC_CLOCK + r'\]')
_LRC_FIELD = re.compile(r'^\s*\[(?:ar|al|ti|au|by|offset|re|ve|length|id|la|tool|language):[^\]]*\]\s*', re.I)
_LRC_TRANSLATION = re.compile(
    r'^(?:\[(?:tr|trans|translation|tlyric|翻译|翻譯)(?::[^\]]*)?\]'
    r'|(?:translation|翻译|翻譯|译文|譯文)\s*[:：])', re.I)


_CONTROL_CHARS_RE = re.compile(r'[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SRT_VTT_TIME_RE = re.compile(
    r'(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})'
)
_ASS_DIALOGUE_RE = re.compile(
    r'^Dialogue:\s*[^,]*,(\d+):(\d{2}):(\d{2})[.,](\d{1,3}),(\d+):(\d{2}):(\d{2})[.,](\d{1,3}),[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,(.*)$',
    re.I,
)
_ASS_TAGS_RE = re.compile(r'\{[^}]*\}')


def _strip_stray_controls(text: str) -> str:
    return _CONTROL_CHARS_RE.sub('', text)


def _parse_srt_vtt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    blocks = re.split(r'\r?\n\s*\r?\n', text.strip())
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith('WEBVTT') or lines[0].upper().startswith('NOTE'):
            continue
        timing_idx = next((i for i, ln in enumerate(lines) if _SRT_VTT_TIME_RE.search(ln)), -1)
        if timing_idx < 0:
            continue
        m = _SRT_VTT_TIME_RE.search(lines[timing_idx])
        h1, m1, s1, ms1, h2, m2, s2, ms2 = m.groups()
        start = int(h1 or 0) * 3600 + int(m1) * 60 + int(s1) + int(ms1.ljust(3, '0')[:3]) / 1000.0
        end = int(h2 or 0) * 3600 + int(m2) * 60 + int(s2) + int(ms2.ljust(3, '0')[:3]) / 1000.0
        body = ' '.join(re.sub(r'<[^>]+>', '', ln).strip() for ln in lines[timing_idx + 1:]).strip()
        if body:
            cues.append(Cue(max(0.0, start), max(start + 0.05, end), body))
    return cues


def _parse_ass(text: str) -> list[Cue]:
    cues: list[Cue] = []
    for line in text.splitlines():
        m = _ASS_DIALOGUE_RE.match(line.strip())
        if not m:
            continue
        h1, m1, s1, cs1, h2, m2, s2, cs2, raw_body = m.groups()
        start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(cs1.ljust(3, '0')[:3]) / 1000.0
        end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(cs2.ljust(3, '0')[:3]) / 1000.0
        body = _ASS_TAGS_RE.sub('', raw_body).replace('\\N', ' ').replace('\\n', ' ').strip()
        if body:
            cues.append(Cue(max(0.0, start), max(start + 0.05, end), body))
    return cues


def preparation_lrc(path):
    """Keep the preparation text in file order and collect separate timestamp cues."""
    path = Path(path)
    if path.suffix.casefold() != '.lrc':
        raise ValueError('请选择一个本地 .lrc 文件。')
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError
        if info.st_size > _PREPARATION_LRC_LIMIT:
            raise ValueError('LRC 文件超过 256 KiB。')
        with path.open('rb') as stream:
            raw = stream.read(_PREPARATION_LRC_LIMIT + 1)
    except OSError as error:
        raise ValueError('无法读取本地 LRC 文件。') from error
    if len(raw) > _PREPARATION_LRC_LIMIT:
        raise ValueError('LRC 文件超过 256 KiB。')
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        encodings = ('utf-16',)
    elif raw.startswith(b'\xef\xbb\xbf'):
        encodings = ('utf-8-sig',)
    else:
        encodings = ('utf-8', 'gb18030', 'big5')
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('歌词文件编码无法识别，请保存为 UTF-8 文本后重试。')
    if '\x00' in text or '\ufffd' in text:
        raise ValueError('LRC 文件包含损坏或非文本内容。')
    text = _strip_stray_controls(text)
    lines, timed = [], []
    for line in text.splitlines():
        line = line.strip()
        timing = _LRC_TIME.match(line)
        if timing:
            line = line[timing.end():]
        while (metadata := _LRC_FIELD.match(line)):
            line = line[metadata.end():]
        if not line or _LRC_TRANSLATION.match(line) or is_credit(line):
            continue
        line = _LRC_WORD.sub('', line).strip()
        if line:
            lines.append(line)
            if timing:
                timed.append(re.sub(r'(\[\d+:\d+):', r'\1.', timing[0]) + line)
    if not lines:
        raise ValueError('LRC 文件没有可用的歌词。')
    if timed:
        offset = re.search(r'\[offset:[+-]?\d+\]', text, re.I)
        tags = ([offset[0]] if offset else []) + timed
        cues = parse_lrc('\n'.join(tags), preserve_order=True)
    else:
        cues = []
    return LyricReference('\n'.join(lines), cues,
                          {'provider': 'file', 'name': path.name, 'format': 'lrc', 'file_order': True},
                          text, tuple(lines))


def from_file(path):
    path=Path(path)
    if path.stat().st_size > 4*1024**2:
        raise ValueError('歌词文件超过 4 MB，请选择纯歌词文本。')
    raw=path.read_bytes()
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):
        text=raw.decode('utf-16')
    else:
        try: text=raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            try: text=raw.decode('gb18030')
            except UnicodeDecodeError as exc: raise ValueError('歌词文件编码无法识别，请保存为 UTF-8 文本后重试。') from exc
    if '\x00' in text: raise ValueError('请选择文本歌词文件，当前文件包含二进制内容。')
    text = _strip_stray_controls(text)
    suffix = path.suffix.lower()
    if suffix == '.yrc':
        cues = parse_yrc(text)
    elif suffix == '.lrc':
        cues = parse_lrc(text)
    elif suffix in ('.srt', '.vtt'):
        cues = _parse_srt_vtt(text)
    elif suffix == '.ass':
        cues = _parse_ass(text)
    elif suffix == '.txt':
        cues = []
    else:
        raise ValueError('参考歌词支持 LRC、YRC、SRT、VTT、ASS 或 TXT 文件。')
    cues=[cue for cue in cues if not is_credit(cue.text)]
    plain=clean_lyrics(''.join(cue.text for cue in cues) if cues else '\n'.join(line for line in text.splitlines() if not is_credit(line)))
    if not plain:
        raise ValueError('歌词文件没有有效文本。')
    return LyricReference(plain,cues,{'provider':'file','name':path.name,'format':suffix[1:]},text)


def reference_from_dict(data):
    cues = [Cue(row['start'], row['end'], row['text'],
                tuple(TimedWord(**word) for word in row.get('words', ()))) for row in data.get('cues', ())]
    return LyricReference(data.get('text', data.get('raw_text', '')), cues, data.get('origin', {}),
                          data.get('raw', ''), tuple(data.get('raw_lines', ())))


def save_reference_lyrics(job_dir, ref, *, raw_text='', voice='lead'):
    if isinstance(ref, dict):
        ref = reference_from_dict(ref)
    if not ref or (raw_text and not ref.raw_lines):
        ref = LyricReference(raw_text, [], ref.origin if ref else {}, raw_text, tuple(raw_text.splitlines()))
    path = Path(job_dir) / 'lyrics' / ('backing_reference_lyrics.json' if voice == 'backing' else 'reference_lyrics.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {**asdict(ref), 'provider': ref.origin.get('provider', 'manual'),
                       'format': ref.origin.get('format', 'text'), 'raw_text': raw_text or ref.display_text})
    return path


def load_reference_lyrics(job_dir, *, voice='lead'):
    path = Path(job_dir) / 'lyrics' / ('backing_reference_lyrics.json' if voice == 'backing' else 'reference_lyrics.json')
    if not path.is_file():
        return None
    return reference_from_dict(json.loads(path.read_text(encoding='utf-8')))
