"""Immutable separation stage caches, schema-2 signatures, and atomic publication.

Each separation stage (``pass1``, ``pass2``, ``partition``) commits its outputs
into its own immutable content-addressed directory under ``job/separation/`` so
later stages or post-processing toggles never invalidate earlier checkpoints or
mutate raw model baselines.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import time
from typing import Any

from vwa.app.common import (
    atomic_json,
    file_hash,
    fingerprint,
    model_identity,
    native_path,
    resolve_component_path,
)
from vwa.app.multi_file_commit import commit_file_pair
from vwa.app.vwa_io import replace_file, resilient_tempdir, safe_rmtree
from vwa.preparation.artifact_cache import (
    MDX_ADAPTER_VERSION,
    ROFORMER_ADAPTER_VERSION,
    ROFORMER_ONNX_ADAPTER_VERSION,
)

SEPARATION_SIGNATURE_SCHEMA = 2
PARTITION_POLICIES = ('repair', 'limited', 'raw', 'keep_unison')
PARTITION_POLICY_ALIASES = {
    'light_repair': 'repair',
    'strong_repair': 'limited',
    'preserve_unison': 'keep_unison',
}
DEFAULT_PARTITION_POLICY = 'repair'


def normalize_partition_policy(value: Any) -> str:
    """Validate and normalize separation leakage-repair policy."""
    if value is None or value == '':
        return DEFAULT_PARTITION_POLICY
    if not isinstance(value, str):
        raise ValueError('声部串音处理策略须为字符串。')
    key = value.strip().lower()
    key = PARTITION_POLICY_ALIASES.get(key, key)
    if key not in PARTITION_POLICIES:
        raise ValueError(
            f'不支持的声部串音处理策略：{value}（可选：repair / limited / raw / keep_unison；兼容别名：light_repair / strong_repair / preserve_unison）。'
        )
    return key


def resolve_suppress_shared_notes(request: dict[str, Any]) -> bool:
    """Resolve MIDI shared-note suppression independently from audio repair."""
    explicit = request.get('suppress_shared_notes')
    if explicit is not None:
        if type(explicit) is not bool:
            raise ValueError('和声共享音符抑制开关必须为布尔值。')
        return explicit
    return normalize_partition_policy(request.get('partition_policy')) != 'keep_unison'


def _safe_model_identity(path_value: str | Path | None) -> dict[str, str]:
    """Return deterministic (name, sha256) for a model/config file without hashing Python sources."""
    if not path_value:
        return {'name': '', 'sha256': ''}
    raw = str(path_value)
    name = Path(raw).name
    try:
        resolved = resolve_component_path(raw)
        if resolved.is_file() and resolved.suffix.lower() != '.py':
            ident = model_identity(resolved)
            if isinstance(ident, dict):
                return {'name': name, 'sha256': str(ident.get('sha256') or '')}
            return {'name': name, 'sha256': str(ident or '')}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    try:
        candidate = Path(raw)
        if candidate.is_file() and candidate.suffix.lower() != '.py':
            return {'name': name, 'sha256': file_hash(candidate)}
    except (OSError, ValueError):
        pass
    return {'name': name, 'sha256': ''}


def _roformer_onnx_weight_identity() -> dict[str, Any]:
    try:
        from vwa.preparation import roformer_onnx_component
        st = roformer_onnx_component.status()
        prec = st.get('precision') or 'fp16_10s'
        spec = roformer_onnx_component.manifest()
        weight = spec.get('weights', {}).get(prec, {})
        cfg = spec.get('config', {})
        return {
            'model_id': str(spec.get('component') or 'bs-roformer-karaoke-onnx'),
            'revision': str(spec.get('version') or '1'),
            'precision': prec,
            'files': [
                (str(weight.get('name') or ''), str(weight.get('sha256') or '')),
                (str(cfg.get('name') or 'config.yaml'), str(cfg.get('sha256') or '')),
            ],
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {'model_id': 'bs-roformer-karaoke-onnx', 'revision': '', 'precision': '', 'files': []}


def _duality_weight_identity() -> dict[str, Any]:
    try:
        from vwa.preparation import roformer_onnx_component
        d_spec = roformer_onnx_component.duality_spec()
        return {
            'model_id': 'duality_kara2',
            'revision': str(d_spec.get('revision') or ''),
            'files': [(str(f.get('name') or ''), str(f.get('sha256') or '')) for f in d_spec.get('files', ())],
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {'model_id': 'duality_kara2', 'revision': '', 'files': []}


def _roformer_legacy_weight_identity() -> dict[str, Any]:
    try:
        from vwa.app.optional_components import manifest
        spec = manifest()
        return {
            'model_id': str(spec.get('component') or 'bs-roformer-karaoke'),
            'revision': str(spec.get('version') or '1'),
            'files': [(str(w.get('name') or ''), str(w.get('sha256') or '')) for w in spec.get('weights', ())],
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {'model_id': 'bs-roformer-karaoke', 'revision': '', 'files': []}


def spec_stage_signature(input_sha, spec, *, stage='pass1'):
    """Bind local graphs, external weights and all declared DSP settings."""
    from dataclasses import asdict
    from vwa.app.vwa_io import cached_file_hash

    settings = asdict(spec)
    model = Path(settings.pop('model_path'))
    config = settings.pop('config_path')
    external = Path(str(model) + '.data')
    digest = cached_file_hash(model)
    if spec.sha256 and digest != spec.sha256.lower():
        raise ValueError('Model SHA-256 mismatch')
    return fingerprint(dict(schema=SEPARATION_SIGNATURE_SCHEMA, stage=stage, input_sha=input_sha,
                            settings=settings, model=digest, config=cached_file_hash(config) if config else '',
                            external=cached_file_hash(external) if external.is_file() else ''))


def pass1_signature(source_sha: str, mode: str, request: dict[str, Any], config: dict[str, Any]) -> str:
    """Compute schema-2 cache signature for Pass 1 separation (excludes midi_device)."""
    separator_kind = request.get('single_separator') or mode
    if separator_kind in ('duality', 'duality_karaoke'):
        ident = _duality_weight_identity()
        return fingerprint({
            'schema': SEPARATION_SIGNATURE_SCHEMA,
            'stage': 'pass1',
            'source_sha': source_sha,
            'model_id': ident['model_id'],
            'model_revision': ident['revision'],
            'files': ident['files'],
            'adapter': 'roformer_onnx_duality',
            'adapter_version': ROFORMER_ONNX_ADAPTER_VERSION,
            'settings': {'merge': mode == 'single'},
        })
    return fingerprint({
        'schema': SEPARATION_SIGNATURE_SCHEMA,
        'stage': 'pass1',
        'source_sha': source_sha,
        'model_id': 'mdx_pass1',
        'files': [
            _safe_model_identity(config.get('mdx_model')),
            _safe_model_identity(config.get('mdx_metadata')),
        ],
        'adapter': 'mdx',
        'adapter_version': MDX_ADAPTER_VERSION,
        'settings': {
            'mdx_overlap': float(config.get('mdx_overlap', 0.5)),
            'mdx_denoise': bool(config.get('mdx_denoise', True)),
        },
    })


def pass2_signature(input_sha: str, mode: str, request: dict[str, Any], config: dict[str, Any]) -> str:
    """Compute schema-2 cache signature for Pass 2 vocal/harmony refinement."""
    single_sep = request.get('single_separator') or ''
    effective = single_sep if (mode == 'single' and single_sep) else mode
    base = {
        'schema': SEPARATION_SIGNATURE_SCHEMA,
        'stage': 'pass2',
        'input_sha': input_sha,
        'mode': mode,
        'single_separator': single_sep,
        'separation_flow': request.get('separation_flow', 'cascade'),
    }
    if effective in ('roformer_onnx', 'duality_karaoke'):
        ident = _roformer_onnx_weight_identity()
        base.update(
            model_id=ident['model_id'],
            model_revision=ident['revision'],
            precision=ident['precision'],
            files=ident['files'],
            adapter='roformer_onnx',
            adapter_version=ROFORMER_ONNX_ADAPTER_VERSION,
        )
    elif effective == 'roformer':
        ident = _roformer_legacy_weight_identity()
        base.update(
            model_id=ident['model_id'],
            model_revision=ident['revision'],
            files=ident['files'],
            adapter='roformer_legacy',
            adapter_version=ROFORMER_ADAPTER_VERSION,
        )
    else:
        base.update(
            model_id='mdx_karaoke',
            files=[
                _safe_model_identity(config.get('chorus_model')),
                _safe_model_identity(config.get('chorus_metadata')),
            ],
            adapter='mdx',
            adapter_version=MDX_ADAPTER_VERSION,
            settings={
                'mdx_overlap': float(config.get('mdx_overlap', 0.5)),
                'mdx_denoise': bool(config.get('mdx_denoise', True)),
            },
        )
    return fingerprint(base)


def partition_signature(
    vocals_sha: str,
    lead_sha: str,
    backing_sha: str,
    policy: str,
    *,
    collect_intervals: bool = False,
) -> str:
    """Compute schema-2 cache signature for post-separation vocal partition stage."""
    from vwa.tuning.vocal_partition import ALGORITHM_VERSION

    return fingerprint({
        'schema': SEPARATION_SIGNATURE_SCHEMA,
        'stage': 'partition',
        'vocals_sha': vocals_sha,
        'lead_sha': lead_sha,
        'backing_sha': backing_sha,
        'policy': normalize_partition_policy(policy),
        'collect_intervals': bool(collect_intervals),
        'algorithm_version': ALGORITHM_VERSION,
    })


def stage_dir(job: Path | str, stage: str, signature: str) -> Path:
    return Path(job) / 'separation' / stage / signature


def _audio_frames(path: Path) -> int:
    import soundfile as sf

    info = sf.info(str(native_path(path)))
    if info.frames <= 0 or info.samplerate != 44100 or info.channels != 2:
        raise ValueError(f'分离音频格式或长度无效：{path.name}')
    return int(info.frames)


def load_stage_cache(
    job: Path | str,
    stage: str,
    signature: str,
    files: tuple[str, ...],
    expected_frames: int,
) -> tuple[Path, dict[str, Any]] | None:
    """Validate and return an immutable separation stage cache hit, or None."""
    directory = stage_dir(job, stage, signature)
    receipt_path = directory / 'receipt.json'
    if not receipt_path.is_file():
        return None
    try:
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(receipt, dict):
        return None
    if receipt.get('schema') != SEPARATION_SIGNATURE_SCHEMA or receipt.get('signature') != signature:
        return None
    hashes = receipt.get('sha256')
    if not isinstance(hashes, dict):
        return None
    for name in files:
        path = directory / name
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        try:
            if _audio_frames(path) != expected_frames:
                return None
            if hashes.get(name) != file_hash(path):
                return None
        except (OSError, ValueError, RuntimeError):
            return None
    return directory, copy.deepcopy(receipt.get('report') or {})


def commit_stage_cache(
    job: Path | str,
    stage: str,
    signature: str,
    source_dir: Path | str,
    files: tuple[str, ...],
    report_payload: dict[str, Any],
    expected_frames: int,
    *,
    check=None,
) -> tuple[Path, dict[str, str]]:
    """Copy verified outputs into an immutable stage directory with atomic receipt."""
    stage_root = Path(job) / 'separation' / stage
    stage_root.mkdir(parents=True, exist_ok=True)
    target = stage_root / signature
    src = Path(source_dir)
    hashes: dict[str, str] = {}
    with resilient_tempdir(stage_root, prefix=f'.stage-{stage}-') as scratch:
        staging = Path(scratch)
        for name in files:
            if check:
                check()
            origin = src / name
            if not origin.is_file() or _audio_frames(origin) != expected_frames:
                raise RuntimeError(f'分离阶段 {stage} 输出不完整或长度不一致：{name}')
            dest = staging / name
            shutil.copy2(origin, dest)
            hashes[name] = file_hash(dest)
        receipt = {
            'schema': SEPARATION_SIGNATURE_SCHEMA,
            'stage': stage,
            'signature': signature,
            'files': list(files),
            'sha256': hashes,
            'report': copy.deepcopy(report_payload),
            'saved_at': time.time(),
        }
        atomic_json(staging / 'receipt.json', receipt)
        if check:
            check()
        if target.exists():
            # Existing directory with identical content-addressed signature: replace cleanly.
            stale = stage_root / f'.replaced-{signature}-{int(time.time() * 1000)}'
            target.rename(stale)
            try:
                staging.rename(target)
            except OSError:
                if not target.exists() and stale.exists():
                    stale.rename(target)
                raise
            safe_rmtree(stale)
        else:
            staging.rename(target)
    return target, hashes


def publish_audio_files(
    source_map: dict[str, Path],
    target_dir: Path | str,
    *,
    check=None,
) -> dict[str, str]:
    """Atomically publish a complete set of stem WAVs into ``job/audio/``."""
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    names = tuple(source_map.keys())
    pending: list[Path] = []
    expected_hashes: dict[str, str] = {}
    try:
        for name in names:
            if check:
                check()
            src = Path(source_map[name])
            dst_pending = target / f'{Path(name).stem}.publish.pending.wav'
            shutil.copy2(src, dst_pending)
            expected_hashes[name] = file_hash(dst_pending)
            pending.append(dst_pending)
        if check:
            check()
        if len(names) == 2:
            commit_file_pair(pending, [target / name for name in names])
        else:
            backups: list[tuple[Path, Path]] = []
            try:
                for name, staged in zip(names, pending):
                    final_path = target / name
                    backup_path = target / f'{Path(name).stem}.publish.previous.wav'
                    if final_path.exists():
                        replace_file(final_path, backup_path)
                        backups.append((final_path, backup_path))
                    replace_file(staged, final_path)
            except Exception:
                for final_path, backup_path in reversed(backups):
                    if backup_path.exists():
                        try:
                            replace_file(backup_path, final_path)
                        except OSError:
                            pass
                raise
            else:
                for _, backup_path in backups:
                    backup_path.unlink(missing_ok=True)
    finally:
        for staged in pending:
            staged.unlink(missing_ok=True)
    return expected_hashes
