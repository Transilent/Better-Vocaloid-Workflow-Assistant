"""M6C clip-level forced-alignment benchmark. Run in a dedicated CLI process."""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from vwa.app.vwa_io import atomic_json, atomic_write_bytes


def _span(start, end, label):
    start, end = float(start), float(end)
    if not 0 <= start < end < math.inf:
        raise ValueError(f'Invalid span {start}..{end}')
    return start, end, label


def parse_gtsinger_gold(json_path):
    """Keep AP/SP in both tiers. MIDI zero denotes a rest."""
    result = {'words': [], 'phonemes': [], 'notes': []}
    for row in json.loads(Path(json_path).read_text(encoding='utf-8-sig')):
        result['words'].append(_span(row['start_time'], row['end_time'], row['word']))
        for key, tier in [('ph', 'phonemes'), ('note', 'notes')]:
            for label, start, end in zip(row.get(key, []), row.get(key + '_start', []),
                                         row.get(key + '_end', []), strict=True):
                if key == 'note':
                    label = int(label)
                    if label == 0:
                        continue
                result[tier].append(_span(start, end, label))
    return result


# Praat long and short files have identical free-standing data tokens.
_TOKEN = re.compile(r'![^\n]*|"(?:""|[^"])*"|<exists>|(?<![\w\[])[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?(?![\w\]])')
_TIERS = {'words': 'words', 'word': 'words', 'syllables': 'words', 'syllable': 'words',
          'phones': 'phonemes', 'phone': 'phonemes', 'phonemes': 'phonemes', 'phoneme': 'phonemes', 'ph': 'phonemes'}


def parse_textgrid(path):
    raw = Path(path).read_bytes()
    source = raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
    tokens = iter(t[1:-1].replace('""', '"') if t.startswith('"') else t
                  for t in _TOKEN.findall(source) if not t.startswith('!'))
    result = {}
    try:
        next(tokens)
        if next(tokens) != 'TextGrid':
            raise ValueError('Expected Praat TextGrid')
        next(tokens), next(tokens)
        if next(tokens) != '<exists>':
            raise ValueError('Missing tiers')
        for _ in range(int(next(tokens))):
            kind, name = next(tokens), next(tokens)
            next(tokens), next(tokens)
            tier = _TIERS.get(name.split(' - ')[-1].strip().lower())
            size = int(next(tokens))
            if kind == 'TextTier':
                for _ in range(size):
                    next(tokens), next(tokens)
                continue
            if kind != 'IntervalTier':
                raise ValueError(f'Unsupported tier {kind}')
            spans = []
            for _ in range(size):
                start, end, label = next(tokens), next(tokens), next(tokens)
                if label.strip() and tier:
                    spans.append(_span(start, end, label))
            if tier:
                if tier in result:
                    raise ValueError(f'Ambiguous {tier} tiers')
                result[tier] = spans
    except StopIteration as exc:
        raise ValueError('Truncated TextGrid') from exc
    if not result:
        raise ValueError('No word or phone tier')
    return result


def _lexical(label):
    return str(label).split('/')[-1].strip().strip('<>').lower() not in {
        '', 'ap', 'sp', 'ep', 'sil', 'br', 'pau', 'spn', 'gs'}


def _score(pairs, tier):
    """Pair by minimum squared onset distance. Independently maximize hits per tolerance."""
    import numpy as np
    from scipy.optimize import linear_sum_assignment

    notes = tier == 'notes'
    errors, offsets = [], []
    hits = {20: 0, 50: 0, 100: 0}
    pitched = gold = predicted = 0
    for reference, estimate in pairs:
        def events(rows):
            return sorted(_span(a, b, v) for a, b, v in rows
                          if (math.isfinite(v) and v > 0 if notes else _lexical(v)))

        ref, pred = events(reference[tier]), events(estimate[tier])
        gold += len(ref)
        predicted += len(pred)
        if not ref or not pred:
            continue
        if len(ref) * len(pred) > 25_000_000:
            raise ValueError('Split long recordings before benchmarking')
        delta = np.abs(np.subtract.outer([r[0] for r in ref], [p[0] for p in pred])) * 1000
        i, j = linear_sum_assignment(delta ** 2)
        errors.extend(delta[i, j].tolist())
        if notes:
            offsets.extend(abs(ref[a][1] - pred[b][1]) * 1000 for a, b in zip(i, j))

        def count(valid):
            return int(valid[linear_sum_assignment(~valid)].sum())

        for ms in hits:
            hits[ms] += count(delta <= ms + 1e-7)
        if notes:
            pitch = np.abs(np.subtract.outer([r[2] for r in ref], [p[2] for p in pred]))
            pitched += count((delta <= 50 + 1e-7) & (pitch <= .5 + 1e-9))

    def f1(n):
        return 2 * n / (gold + predicted) if gold + predicted else None

    result = dict(gold=gold, predicted=predicted, paired=len(errors),
                  mae_ms=float(np.mean(errors)) if errors else None)
    if notes:
        result.update(offset_mae_ms=float(np.mean(offsets)) if offsets else None,
                      con_f1=f1(hits[50]), conp_f1=f1(pitched))
    else:
        result.update(median_ms=float(np.median(errors)) if errors else None,
                      p90_ms=float(np.percentile(errors, 90)) if errors else None)
        for ms, n in hits.items():
            result[f'hit_{ms}ms'] = n / gold if gold else None
        if tier == 'phonemes':
            result.update(f1_20ms=f1(hits[20]), f1_50ms=f1(hits[50]))
    return result


def alignment_metrics(pairs):
    """Pool errors and counts across clips without allowing cross-clip matches."""
    result = {}
    for tier in ('words', 'phonemes', 'notes'):
        included = [(a, b) for a, b in pairs if tier in b and tier in a]
        if included:
            result[tier] = _score(included, tier)
            result[tier]['clips'] = len(included)
    return result


def _prediction(words):
    return {'words': [_span(w.start, w.end, w.text) for w in words],
            'phonemes': [_span(p.start, p.end, p.text) for w in words for p in w.phonemes]}


class _Installed:
    """Wrap the two installed Vocal2Midi trees in the benchmark process only."""

    def __init__(self, root, config, base):
        self.models = root / 'models'
        legacy = root.parent / 'vocal2midi'
        experiments = legacy / 'experiments'
        self.game = base / config.get('game_model_dir', experiments / 'GAME-1.0.3-medium-onnx')
        self.hfa = base / config.get('hubertfa_model_dir', experiments / '1218_hfa_model_new_dict')
        if not (root / 'inference').is_dir():
            raise FileNotFoundError(root / 'inference')
        sys.path.insert(0, str(root))
        import inference
        if str(legacy / 'inference') not in inference.__path__:
            inference.__path__.append(str(legacy / 'inference'))
        self.hubert = None

    def align(self, backend, folder, lang, lyrics):
        kashi = self.models / 'kashi-g2p-onnx'
        if backend == 'hubertfa_onnx':
            from inference.HubertFA.onnx_infer import InferenceOnnx
            from inference.API import lfa_api

            if self.hubert is None:
                model = InferenceOnnx(self.hfa / 'model.onnx')
                model.load_config()
                model.init_decoder()
                model.load_model(device='cpu')
                self.hubert = model
            model = self.hubert
            if lang == 'ja':
                lyrics = lfa_api.get_ja_g2p(model_dir=kashi).convert(lyrics)
            elif lang == 'zh':
                lyrics = lfa_api.get_zh_g2p().convert(lyrics)
            atomic_write_bytes(folder / 'chunk_0.lab', lyrics.encode())
            model.dataset, model.predictions = [], []
            model.get_dataset(folder, lang)
            if not model.dataset:
                raise ValueError(str(model.dataset_errors))
            model.infer('AP,EP')
            return _prediction(model.predictions[0][2])

        from inference.TiFA.aligner import run_tifa_fa
        from inference.TiFA.runtime import load_tifa_model

        atomic_write_bytes(folder / 'chunk_0.txt', lyrics.encode())
        model = load_tifa_model(self.models / 'tifa-1.0-onnx', device='cpu')
        pred, display = run_tifa_fa(model, folder, language=lang, kashi_g2p_model_dir=kashi)
        if 'chunk_0' not in pred:
            raise ValueError('TiFA skipped chunk_0, see worker log')
        return _prediction(pred['chunk_0'][2]), pred, display

    def notes(self, folder, lang, lyrics, pred, display):
        from inference.API import game_api
        from inference.TiFA.aligner import _load_chunk_waveform

        if not self.game.is_dir():
            raise FileNotFoundError(self.game)
        game = game_api.load_game_model(str(self.game), device='cpu')
        wave = _load_chunk_waveform(folder / 'chunk_0.wav', game.samplerate)
        tokens = [r for r, _ in display.get('chunk_0', [])] or lyrics.split()
        notes, processed = game_api.extract_pitches_and_align(
            [{'waveform': wave, 'offset': 0.0}], game.samplerate, pred, {'chunk_0': tokens},
            game, [i / 8 for i in range(8)], .2, .02, .2, language=lang)
        if 0 not in processed:
            raise ValueError('GAME did not process chunk_0')
        return [_span(n.onset, n.offset, float(n.pitch)) for n in notes]


def _report(result):
    lines = ['# Alignment benchmark', '', 'Errors in ms, rates in [0, 1]. Missing values use a dash.', '']
    for group in ('clips', 'languages', 'overall'):
        lines += [f'## {group.title()}', '']
        for tier in ('words', 'phonemes', 'notes'):
            rows = [row for row in result[group] if tier in row]
            if not rows:
                continue
            keys = list(rows[0][tier])
            headings = ['Backend', 'Scope', 'Seconds', 'RTF', *keys]
            lines += [f'### {tier.title()}', '', ' | '.join(headings), ' | '.join(['---'] * len(headings))]
            for row in rows:
                values = [row['backend'], row['scope'], row['elapsed_s'], row['rtf'], *row[tier].values()]
                lines.append(' | '.join('-' if v is None else f'{v:.4f}' if isinstance(v, float) else str(v)
                                        for v in values))
            lines.append('')
    for row in result['unavailable']:
        lines.append(f"- Unavailable {row['backend']} / {row['scope']} — {row['reason']}")
    return '\n'.join(lines) + '\n'


def run_benchmark(*, output_dir, manifest=None, synthetic_smoke=False, sofa_model_dir=None):
    if bool(manifest) == synthetic_smoke:
        raise ValueError('Select one input mode')
    result = {'clips': [], 'languages': [], 'overall': [], 'unavailable': []}
    groups = defaultdict(list)

    def record(backend, estimate, elapsed):
        for group, scope in [('clips', clip['id']), ('languages', lang), ('overall', 'all')]:
            groups[group, backend, scope].append((gold, estimate, duration, elapsed))

    if synthetic_smoke:
        clip, lang, duration = {'id': 'example'}, 'en', 1.0
        gold = {'words': [(0, 1, 'me')], 'phonemes': [(0, .2, 'M'), (.2, 1, 'IY1')], 'notes': [(0, 1, 60)]}
        record('synthetic', {**gold, 'phonemes': [(0, .23, 'm'), (.23, 1, 'i')]}, None)
    else:
        import soundfile as sf

        base = Path(manifest).resolve().parent
        config = json.loads(Path(manifest).read_text(encoding='utf-8-sig'))
        backends = config.get('backends', ['tifa_onnx', 'tifa_game'])
        if not config['clips'] or not backends:
            raise ValueError('Expected clips and backends')
        worker = None
        for clip in config['clips']:
            lang = clip['language']
            gold = parse_gtsinger_gold(base / clip['gold'])
            audio = base / clip['audio']
            duration = sf.info(audio).duration
            lyrics = (' ' if lang == 'en' else '').join(w for _, _, w in gold['words'] if _lexical(w))
            with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                folder = Path(tmp)
                tifa = None
                for backend in backends:
                    try:
                        if backend.endswith('textgrid'):
                            path = clip.get(backend)
                            if not path:
                                raise ValueError(f'Missing {backend} prediction path')
                            record(backend, parse_textgrid(base / path), None)
                            continue
                        if backend == 'sofa_onnx':
                            raise ValueError(f'SOFA {sofa_model_dir or "--sofa-model-dir missing"} needs '
                                             'config.yaml, vocabulary, G2P and AP decoder. Export sofa_textgrid.')
                        if backend not in ('tifa_onnx', 'tifa_game', 'hubertfa_onnx'):
                            raise ValueError(f'Unknown backend {backend}')
                        if worker is None:
                            worker = _Installed(base / config['runtime'], config, base)
                        if not (folder / 'chunk_0.wav').exists():
                            shutil.copyfile(audio, folder / 'chunk_0.wav')
                        start = perf_counter()
                        if backend == 'hubertfa_onnx':
                            estimate = worker.align(backend, folder, lang, lyrics)
                            record(backend, estimate, perf_counter() - start)
                            continue
                        if tifa is None:
                            tifa, pred, display = worker.align(backend, folder, lang, lyrics)
                            latency = perf_counter() - start
                        if backend == 'tifa_game':
                            start = perf_counter()
                            notes = worker.notes(folder, lang, lyrics, pred, display)
                            record(backend, {**tifa, 'notes': notes}, latency + (perf_counter() - start))
                        else:
                            record(backend, tifa, latency)
                    except (ImportError, OSError, RuntimeError, ValueError, KeyError, AssertionError) as exc:
                        result['unavailable'].append(dict(scope=clip['id'], backend=backend,
                                                          reason=f'{type(exc).__name__}: {exc}'))

    for (group, backend, scope), rows in groups.items():
        duration = sum(row[2] for row in rows)
        elapsed = sum(row[3] for row in rows) if rows[0][3] is not None else None
        metrics = alignment_metrics([(a, b) for a, b, _, _ in rows])
        result[group].append(dict(scope=scope, backend=backend, duration_s=duration, elapsed_s=elapsed,
                                  rtf=elapsed / duration if duration and elapsed is not None else None, **metrics))
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(output_dir / 'alignment_metrics.json', result)
    atomic_write_bytes(output_dir / 'alignment_report.md', _report(result).encode())
    return result
