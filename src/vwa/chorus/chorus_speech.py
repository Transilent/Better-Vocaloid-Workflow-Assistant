"""Local singing transcription and forced-alignment adapters."""
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import unicodedata

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vwa.chorus.chorus_project import ALIGNMENT_ENGINES


TIFA_FILES = (
    'config.json', 'vocabulary.json', 'spectrogram.onnx', 'prepare.onnx',
    'score.onnx', 'select.onnx', 'model.onnx', 'dictionaries/japanese_dict_full.txt',
    'dictionaries/ds-zh-pinyin-lite.txt', 'dictionaries/ds_cmudict-07b.txt',
)
ALIGNER_LABEL = 'TiFA'


def _alignment_files():
    from vwa.app.common import resolve_component_path

    return resolve_component_path('dependencies/vocal2midi2/models/tifa-1.0-onnx'), TIFA_FILES


def alignment_ready(engine):
    folder, names = _alignment_files()
    return engine == 'tifa' and all((folder / name).is_file() for name in names)


def alignment_source(selection):
    """Stamp the files backing cached boundaries."""
    if selection not in ALIGNMENT_ENGINES:
        raise ValueError('唱段对齐引擎无效。')
    folder, names = _alignment_files()
    stamps = []
    for name in names:
        try:
            info = (folder / name).stat()
        except FileNotFoundError:
            raise FileNotFoundError(f'{ALIGNER_LABEL} 模型不完整，请检查 {folder.name}。') from None
        stamps.append((info.st_size, info.st_mtime_ns))
    return 'tifa', folder, tuple(stamps)


@dataclass(frozen=True)
class SpeechClip:
    track: object
    start: float
    end: float
    language: str
    text: str = ''

    @property
    def frames(self):
        return (max(0, round((self.start - self.track.offset) * self.track.rate)),
                min(self.track.frames, round((self.end - self.track.offset) * self.track.rate)))

    @property
    def key(self):
        return self.track.sha, self.frames, self.language, self.text


def normalized_lyrics(value):
    value = unicodedata.normalize('NFKC', value).casefold()
    # Compare the two kana scripts equivalently while preserving the input
    # notation for pronunciation in the model.
    return ''.join(chr(ord(c) - 0x60) if 'ァ' <= c <= 'ヶ' else c for c in value)


def same_text(a, b):
    def canonical(value):
        return ''.join(c for c in normalized_lyrics(value) if c.isalnum() or c == 'ー')
    return bool(a and b and a.confirmed and b.confirmed and a.language == b.language
                and canonical(a.text) and canonical(a.text) == canonical(b.text))


def speech_batch(clips, operation, cache, check, progress, *, aligner='auto', source=None):
    from vwa.app.model_batch import model_batch
    from vwa.app.vwa_paths import app_resource, component_directory

    runtime = app_resource('dependencies/vocal2midi2')
    if not (runtime / 'inference').is_dir():
        raise FileNotFoundError('未找到 Vocal2Midi 本地运行库。')
    models = {key: str(component_directory(key, require_complete=False))
              for key in ('romaji_asr', 'kashi_g2p', 'chinese')}
    rows = []
    for clip in clips:
        check()
        clip.track.check_source()
        left, right = clip.frames
        rows.append({'path': clip.track.path, 'left': left, 'right': right, 'lang': clip.language, 'text': clip.text})
    if not rows:
        return []
    spec = {'runtime': str(runtime), 'models': models, 'operation': operation, 'clips': rows}
    if operation == 'phones':
        engine, model, _ = source or alignment_source(aligner)
        spec.update(engine=engine, model=str(model))
        label = f'{ALIGNER_LABEL} · 提取音素'
    else:
        label = '识别歌词'
    with model_batch(__file__, spec, cache, check, progress, [f'{label} · {clip.track.name}' for clip in clips],
                     f'{label}运行失败') as folder:
        results = json.loads((folder / 'results.json').read_text(encoding='utf-8'))
    if len(results) != len(clips):
        raise RuntimeError('歌词分析返回的唱段数不一致。')
    for clip in clips:
        clip.track.check_source()
    return results


def _read_clip(row, path, rate, *, subtype='FLOAT'):
    import numpy as np
    import soundfile as sf
    import soxr

    with sf.SoundFile(row['path']) as stream:
        if row['right'] <= row['left']:
            return False
        stream.seek(row['left'])
        samples = stream.read(row['right'] - row['left'], dtype='float32', always_2d=True)
        source_rate = stream.samplerate
    if not len(samples) or not np.isfinite(samples).all():
        return False
    mono = samples.mean(axis=1)
    powers = np.mean(samples * samples, axis=0)
    if np.mean(mono * mono) < powers.max() * .2:
        mono = samples[:, int(powers.argmax())]
    if float(np.max(np.abs(mono), initial=0.)) < .0003:
        return False
    if source_rate != rate:
        mono = soxr.resample(mono, source_rate, rate)
    sf.write(path, mono, rate, subtype=subtype)
    return True


def _phones(words):
    excluded = {'sp', 'sil', 'pau', 'ap', 'ep', 'gs', 'br'}
    return [[phone.text, round(phone.start, 6), round(phone.end, 6)] for word in words
            for phone in word.phonemes if phone.text.casefold() not in excluded and phone.end > phone.start]


def _align(request, runtime):
    from inference.TiFA.aligner import run_tifa_fa
    from inference.TiFA.g2p_pipeline import build_g2p_pipeline
    from inference.TiFA.runtime import load_tifa_model

    route = ALIGNER_LABEL
    model_dir = Path(request['model'])
    folder = Path(request['folder'])
    model = load_tifa_model(model_dir, device='cpu')
    kashi = Path(request['models']['kashi_g2p'])
    pipeline = build_g2p_pipeline(model_dir, kashi)
    rate = model.samplerate

    for index, row in enumerate(request['clips']):
        (folder / 'progress.txt').write_text(str(index), encoding='utf-8')
        one = folder / f'clip-{index}'
        one.mkdir()
        wav = one / 'chunk_0.wav'
        try:
            if not _read_clip(row, wav, rate):
                yield {'route': route, 'phones': [], 'detail': '唱段没有有效录音'}
                continue
            wav.with_suffix('.txt').write_text(row['text'], encoding='utf-8')
            found, _ = run_tifa_fa(model, wav.parent, language=row['lang'], g2p_pipeline=pipeline)
            phones = _phones(found[wav.stem][2]) if wav.stem in found else []
            yield {'route': route, 'phones': phones,
                   'detail': '' if phones else f'{route} 未从歌词取得可用音素边界'}
        except Exception as error:
            yield {'route': route, 'phones': [], 'detail': f'{route}：{error}'[:300]}


def _recognize(request, runtime):
    romaji_dir = Path(request['models']['romaji_asr'])
    from vwa.app.v2m_runtime import configure

    romaji = qwen = None
    folder = Path(request['folder'])
    wav = folder / 'asr.wav'
    try:
        for index, row in enumerate(request['clips']):
            (folder / 'progress.txt').write_text(str(index), encoding='utf-8')
            lang = row['lang']
            try:
                if not _read_clip(row, wav, 16000, subtype='PCM_16'):
                    yield {'text': '', 'route': '', 'detail': '唱段没有有效录音'}
                    continue
                if lang == 'ja' and (romaji_dir / 'model.onnx').is_file():
                    from inference.romaji_asr.runtime import RomajiASROnnxModel
                    from inference.API.lfa_api import _phoneme_tokens_to_romaji_moras

                    if romaji is None:
                        romaji = RomajiASROnnxModel.from_model_path(romaji_dir, device='cpu')
                    rows = romaji.transcribe(wav)
                    tokens = _phoneme_tokens_to_romaji_moras(rows[0]['phonemes']) if rows else []
                    yield {'text': ' '.join(tokens), 'route': 'RomajiASR'}
                    continue
                directory = Path(request['models']['chinese'])
                if not directory.is_dir():
                    yield {'text': '', 'route': '', 'detail': '请先通过模型与组件安装歌词识别模型'}
                    continue
                if qwen is None:
                    configure(runtime)
                    from inference.qwen3asr_dml.runtime import Qwen3ASRDmlModel

                    qwen = Qwen3ASRDmlModel.from_model_path(directory, device='auto', llama_backend='auto',
                                                            chunk_size=28, max_decode_tokens=384, verbose=False)
                language = {'ja': 'Japanese', 'zh': 'Chinese', 'yue': 'Cantonese', 'en': 'English'}[lang]
                result = qwen.transcribe(wav, language=language)
                yield {'text': result.text.strip(), 'route': 'Qwen3-ASR'}
            except Exception as error:
                yield {'text': '', 'route': '', 'detail': f'歌词识别失败：{error}'[:300]}
    finally:
        if qwen is not None:
            qwen.shutdown()


def _worker(request):
    from vwa.app.runtime_devices import prepare_environment
    from vwa.app.v2m_runtime import configure

    spec = json.loads(request.read_text(encoding='utf-8'))
    spec['folder'] = str(request.parent)
    runtime = Path(spec['runtime'])
    configure(runtime, pitch_only=True)
    prepare_environment({'midi_device': 'cpu', 'cpu_threads': 4, 'dml_adapter': 'auto'})
    result = list(_recognize(spec, runtime) if spec['operation'] == 'asr' else _align(spec, runtime))
    (request.parent / 'results.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    _worker(Path(sys.argv[1]))
