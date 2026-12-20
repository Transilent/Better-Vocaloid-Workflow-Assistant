"""Model identities, local benchmark declarations and production policy."""
from dataclasses import dataclass, replace
import json
from pathlib import Path
import re

from vwa.app.vwa_io import cached_file_hash
from vwa.preparation.separation_spectrogram import (
    DEFAULT_CHUNK_SIZE, DEFAULT_NUM_OVERLAP, DEFAULT_DIM_FREQS_IN, DEFAULT_STFT_HOP,
    DEFAULT_STFT_N_FFT, DEFAULT_STFT_WIN, SPECTROGRAM_ADAPTERS, load_roformer_audio_config,
)

PRODUCTION_FORBIDDEN_LICENSES = ('CC BY-NC-SA', 'GPL', 'AGPL', 'LGPL', 'NC')


@dataclass(frozen=True)
class SeparationModelSpec:
    model_id: str
    backend: str = 'onnx_webgpu'
    adapter: str = 'stft_4ch_ri'
    license: str = 'unverified'
    status: str = 'candidate'
    allowed_in_production: bool = False
    output_stems: tuple[str, ...] = ('vocals',)
    model_path: str = ''
    config_path: str = ''
    sha256: str = ''
    adapter_version: int = 1
    chunk_size: int = DEFAULT_CHUNK_SIZE
    num_overlap: int = DEFAULT_NUM_OVERLAP
    stft_n_fft: int = DEFAULT_STFT_N_FFT
    stft_hop_length: int = DEFAULT_STFT_HOP
    stft_win_length: int = DEFAULT_STFT_WIN
    dim_freqs_in: int = DEFAULT_DIM_FREQS_IN
    mask_layout: str = '4ch_ri'
    zero_dc: bool = False
    precision: str = ''


@dataclass(frozen=True)
class SeparationPresetSpec:
    name: str
    pass1: str
    pass2: str = ''
    candidate: bool = False


@dataclass(frozen=True)
class SeparationRegistry:
    models: dict[str, SeparationModelSpec]
    presets: dict[str, SeparationPresetSpec]


def validate_model_spec(spec):
    if spec.status == 'production' or spec.allowed_in_production:
        license_id = re.sub('[^A-Z0-9]', '', spec.license.upper())
        if (any(token.replace(' ', '').replace('-', '') in license_id for token in PRODUCTION_FORBIDDEN_LICENSES)
                or 'NONCOMMERCIAL' in license_id or spec.backend == 'pytorch_legacy'):
            raise ValueError('Forbidden production license or backend')
    if spec.adapter not in SPECTROGRAM_ADAPTERS:
        raise ValueError(f'Unknown adapter {spec.adapter}')
    stems = spec.output_stems
    if not stems or not all(isinstance(s, str) and s for s in stems) or len(set(stems)) != len(stems):
        raise ValueError('Expected distinct ordered output stems')
    if spec.adapter == 'duality_mask_2stem' and stems != ('vocals', 'backing'):
        raise ValueError('Expected vocals and backing masks')
    if spec.adapter == 'stft_4ch_ri' and len(stems) != 1:
        raise ValueError('Expected one stereo spectrum')
    if spec.adapter == 'stft_complex_mask' and spec.mask_layout not in ('4ch_ri', 'ch_f_t_ri', 'frames_major'):
        raise ValueError('Unsupported mask layout')
    if any(type(value) is not int for value in (spec.chunk_size, spec.num_overlap, spec.stft_n_fft,
                                                spec.stft_win_length, spec.stft_hop_length, spec.dim_freqs_in)):
        raise ValueError('Expected integer audio settings')
    if not 1 <= spec.num_overlap <= spec.chunk_size:
        raise ValueError('Invalid overlap')
    if spec.adapter != 'waveform_stereo' and (
        spec.stft_n_fft % 2 or spec.stft_win_length != spec.stft_n_fft
        or not 0 < spec.stft_hop_length <= spec.stft_n_fft
        or not 0 < spec.dim_freqs_in <= spec.stft_n_fft // 2 + 1
    ):
        raise ValueError('Invalid STFT settings')
    return spec


_DUALITY = 'duality_kara2'
_BS = 'bs_roformer_karaoke_onnx'
_PT = 'bs_roformer_karaoke_pt'
_EP = 'viperx_ep317_vocals_onnx'
_POLAR = 'bs_polarformer_vocals_onnx'
_KARA = 'aufr33_viperx_karaoke_onnx'
_PRODUCTION = dict(status='production', allowed_in_production=True)
_MASK = dict(adapter='stft_complex_mask', mask_layout='frames_major', num_overlap=2)
MODELS = {s.model_id: validate_model_spec(s) for s in (
    SeparationModelSpec('mdx_vocals', 'onnx_dml', **_PRODUCTION),
    SeparationModelSpec('mdx_karaoke', 'onnx_dml', output_stems=('lead',), **_PRODUCTION),
    SeparationModelSpec(_DUALITY, adapter='duality_mask_2stem', license='Apache-2.0', **_PRODUCTION,
                        output_stems=('vocals', 'backing'), chunk_size=1099 * 441, stft_hop_length=441, num_overlap=2),
    SeparationModelSpec(_BS, status='experimental', output_stems=('lead',)),
    SeparationModelSpec(_PT, 'pytorch_legacy', status='legacy', output_stems=('lead',)),
    SeparationModelSpec(_EP, **_MASK, stft_hop_length=441, chunk_size=352800),
    SeparationModelSpec(_POLAR, **_MASK, zero_dc=True, chunk_size=588800),
    SeparationModelSpec(_KARA, **_MASK, stft_hop_length=441, chunk_size=352800, output_stems=('lead',)),
)}
PRESETS = {p.name: p for p in (
    SeparationPresetSpec('single', 'mdx_vocals'),
    SeparationPresetSpec('dual', 'mdx_vocals', 'mdx_karaoke'),
    SeparationPresetSpec('duality', _DUALITY),
    SeparationPresetSpec('duality_karaoke', _DUALITY, _BS),
    SeparationPresetSpec('roformer_onnx', 'mdx_vocals', _BS),
    SeparationPresetSpec('roformer', 'mdx_vocals', _PT),
    SeparationPresetSpec('duality+aufr33_karaoke', _DUALITY, _KARA, True),
    SeparationPresetSpec('viperx_ep317+bs_roformer', _EP, _BS, True),
    SeparationPresetSpec('viperx_ep317+aufr33_karaoke', _EP, _KARA, True),
    SeparationPresetSpec('polarformer+bs_roformer', _POLAR, _BS, True),
    SeparationPresetSpec('polarformer+karaoke', _POLAR, _KARA, True),
)}
DEFAULT_REGISTRY = SeparationRegistry(MODELS, PRESETS)


def load_candidate_specs(json_path):
    path = Path(json_path)
    data = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or not isinstance(data.get('models'), dict)
            or not isinstance(data.get('presets', {}), dict)):
        raise ValueError('Expected models and optional presets mappings')
    models, presets = MODELS.copy(), PRESETS.copy()
    for name, row in data['models'].items():
        base = models.get(name, SeparationModelSpec(name))
        if (not isinstance(row, dict) or not name or not row.get('model_path')
                or base.status != 'candidate' or not row.get('license') or not row.get('adapter')
                or set(row) - SeparationModelSpec.__dataclass_fields__.keys()
                or set(row) & {'status', 'backend', 'allowed_in_production', 'model_id'}):
            raise ValueError(f'Invalid candidate declaration {name}')
        model = (path.parent / row['model_path']).resolve(strict=True)
        if model.suffix.lower() != '.onnx' or not model.is_file():
            raise ValueError('Expected local ONNX file')
        config = (path.parent / row['config_path']).resolve(strict=True) if row.get('config_path') else None
        fields = load_roformer_audio_config(config) if config else {}
        fields.update(row)
        stems = fields.get('output_stems', base.output_stems)
        if not isinstance(stems, (list, tuple)):
            raise ValueError('Expected output_stems array')
        fields.update(model_path=str(model), config_path=str(config or ''), output_stems=tuple(stems))
        spec = validate_model_spec(replace(base, **fields))
        if spec.sha256 and cached_file_hash(model) != spec.sha256.lower():
            raise ValueError(f'SHA-256 mismatch for {name}')
        models[name] = spec
    for name, row in data.get('presets', {}).items():
        if not isinstance(row, dict) or set(row) != {'pass1', 'pass2'} or not name:
            raise ValueError('Expected two named stages')
        if name in presets and not presets[name].candidate:
            raise ValueError('Cannot replace production presets')
        first, second = row['pass1'], row['pass2']
        for key, stem in ((first, 'vocals'), (second, 'lead')):
            if (key not in models or models[key].backend != 'onnx_webgpu' or stem not in models[key].output_stems
                    or (models[key].status == 'candidate' and not models[key].model_path)):
                raise ValueError(f'Invalid {stem} model {key}')
        presets[name] = SeparationPresetSpec(name, first, second, True)
    return SeparationRegistry(models, presets)
