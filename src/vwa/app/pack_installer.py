"""Qt-free model pack installer invoked by VWA-Setup after Pure Core publishes Split Layout v2.

Reads canonical pack definitions from ``packaging/pack-policy.json`` and dispatches atomic
component installation via ``component_operations.install()`` into ``components-data/`` so
the installer and the in-app Components Manager share a single source of truth.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable

# Embedded Windows Python (python312._pth) ignores PYTHONPATH; bootstrap app/src explicitly.
_SRC_ROOT = str(Path(__file__).resolve().parents[2])
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)

_DEFAULT_PACK_COMPONENTS: dict[str, tuple[str, ...]] = {
    'core': ('ffmpeg', 'export_engine', 'expression'),
    'pack_ai_base': ('ort_webgpu', 'duality_kara2', 'game', 'rmvpe', 'tifa'),
    'pack_ja_lyrics': ('romaji_asr', 'kashi_g2p'),
    'pack_zh_lyrics': ('chinese', 'qwen_runtime'),
}
# Order keeps lightweight packs first and streams large Qwen3-ASR last.
_PACK_ORDER: tuple[str, ...] = ('pack_ai_base', 'pack_ja_lyrics', 'pack_zh_lyrics')


def load_pack_components(root: Path | str | None = None) -> dict[str, tuple[str, ...]]:
    """Return canonical pack_id -> executable component_id tuple from pack-policy.json."""
    from vwa import APP_ROOT
    from vwa.app import component_operations

    base = Path(APP_ROOT if root is None else root).resolve()
    raw_map = dict(_DEFAULT_PACK_COMPONENTS)
    for rel in (Path('packaging/pack-policy.json'), Path('pack-policy.json')):
        cand = base / rel
        if not cand.is_file():
            continue
        try:
            doc = json.loads(cand.read_text(encoding='utf-8-sig'))
            packs = doc.get('packs') if isinstance(doc, dict) else None
            if isinstance(packs, dict):
                loaded: dict[str, tuple[str, ...]] = {}
                for pid, spec in packs.items():
                    if isinstance(spec, dict) and isinstance(spec.get('components'), list):
                        loaded[str(pid).strip().lower()] = tuple(
                            str(c).strip() for c in spec['components'] if str(c).strip()
                        )
                if loaded:
                    raw_map.update(loaded)
                    break
        except (OSError, ValueError, TypeError):
            break

    resolved: dict[str, tuple[str, ...]] = {}
    for pid, comps in raw_map.items():
        # Filter implicit shared-runtime markers (ort_webgpu is installed by duality_kara2,
        # qwen_runtime is installed by chinese) to executable component_operations IDs.
        resolved[pid] = tuple(cid for cid in comps if cid in component_operations.COMPONENT_IDS)
    return resolved


def normalize_requested_packs(packs: list[str] | tuple[str, ...]) -> list[str]:
    """Return deduplicated, canonically ordered non-core model pack IDs."""
    want = {str(p or '').strip().lower() for p in packs if str(p or '').strip()}
    ordered = [pid for pid in _PACK_ORDER if pid in want]
    for pid in sorted(want):
        if pid != 'core' and pid not in ordered and pid in _DEFAULT_PACK_COMPONENTS:
            ordered.append(pid)
    return ordered


def _emit(event: dict[str, Any], stream=None) -> None:
    out = sys.stdout if stream is None else stream
    out.write(json.dumps(event, ensure_ascii=False, separators=(',', ':')) + '\n')
    out.flush()


def _map_setup_route(route: str) -> str:
    val = str(route or 'auto').strip().lower()
    if val in ('modelscope', 'mirror', 'gitproxy', 'gh-proxy', 'auto'):
        return 'auto' if val != 'modelscope' else 'modelscope'
    if val == 'direct':
        return 'direct'
    return 'auto'


def _apply_proxy_override(proxy_mode: str, proxy_url: str) -> None:
    mode = str(proxy_mode or '').strip().lower()
    if not mode:
        return
    from vwa.app import vwa_config

    cfg, _ = vwa_config.load_validated_config()
    changes = {'network_proxy_mode': mode}
    if mode == 'custom':
        changes['network_proxy_url'] = proxy_url
    if any(cfg.get(key) != value for key, value in changes.items()):
        vwa_config.save_config_changes(changes)


def install_packs(
    requested_packs: list[str] | tuple[str, ...],
    *,
    route: str = 'auto',
    root: Path | str | None = None,
    existing_installed: list[str] | tuple[str, ...] = ('core',),
    emit: Callable[[dict[str, Any]], None] | None = None,
    catalog_fn: Callable[..., list[dict[str, Any]]] | None = None,
    install_fn: Callable[..., Any] | None = None,
    check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Install requested model packs into components-data/ and return honest installation summary."""
    sink = emit if callable(emit) else _emit
    target_packs = normalize_requested_packs(requested_packs)
    pack_map = load_pack_components(root)
    from vwa.app import component_operations
    from vwa.preparation.download_sources import normalize_component_source

    source = normalize_component_source(_map_setup_route(route))
    get_catalog = catalog_fn or component_operations.catalog
    do_install = install_fn or component_operations.install

    ready_ids: set[str] = set()
    try:
        rows = get_catalog(check=check)
        ready_ids = {str(r.get('id')) for r in rows if isinstance(r, dict) and r.get('status') == 'ready'}
    except InterruptedError:
        raise
    except Exception as exc:
        sink({'event': 'warning', 'message': f'Catalog pre-scan warning: {exc}'})

    failed_packs: list[dict[str, str]] = []
    total_packs = len(target_packs)
    for p_idx, pid in enumerate(target_packs, 1):
        comps = list(pack_map.get(pid, ()))
        sink({
            'event': 'pack_start',
            'pack': pid,
            'index': p_idx,
            'total_packs': total_packs,
            'components': comps,
        })
        pack_ok = True
        for c_idx, cid in enumerate(comps, 1):
            if check is not None and check():
                raise InterruptedError('Model pack installation cancelled.')
            if cid in ready_ids:
                sink({
                    'event': 'component_done',
                    'pack': pid,
                    'component': cid,
                    'index': c_idx,
                    'total_components': len(comps),
                    'skipped': True,
                })
                continue

            sink({
                'event': 'component_start',
                'pack': pid,
                'component': cid,
                'index': c_idx,
                'total_components': len(comps),
            })

            comp_count = len(comps)

            def _on_progress(done, total, text='', *, _pid=pid, _cid=cid, _p_idx=p_idx, _c_idx=c_idx, _c_len=comp_count):
                try:
                    d_val = max(0, int(done or 0))
                    t_val = max(0, int(total or 0))
                except (TypeError, ValueError):
                    d_val, t_val = 0, 0
                comp_pct = min(100.0, (d_val * 100.0 / t_val)) if t_val > 0 else 0.0
                pack_pct = (((_c_idx - 1) + (comp_pct / 100.0)) / max(1, _c_len)) * 100.0
                overall_pct = (((_p_idx - 1) + (pack_pct / 100.0)) / max(1, total_packs)) * 100.0
                sink({
                    'event': 'progress',
                    'pack': _pid,
                    'component': _cid,
                    'done': d_val,
                    'total': t_val,
                    'percent': round(overall_pct, 2),
                    'message': str(text or ''),
                })

            try:
                do_install(cid, source=source, progress=_on_progress, check=check)
                ready_ids.add(cid)
                sink({
                    'event': 'component_done',
                    'pack': pid,
                    'component': cid,
                    'index': c_idx,
                    'total_components': len(comps),
                    'skipped': False,
                })
            except InterruptedError:
                raise
            except Exception as exc:
                pack_ok = False
                err_msg = ' '.join(str(exc).splitlines()).strip() or exc.__class__.__name__
                failed_packs.append({'pack': pid, 'component': cid, 'error': err_msg})
                sink({
                    'event': 'pack_error',
                    'pack': pid,
                    'component': cid,
                    'error': err_msg,
                })
                break

        sink({'event': 'pack_done', 'pack': pid, 'ok': pack_ok})

    # Receipts are hints only. Components can be removed between runs.
    ready = {row['id'] for row in get_catalog(check=check) if row.get('status') == 'ready'}
    failed = {row['pack'] for row in failed_packs}
    installed_ordered = ['core']
    for pid in _PACK_ORDER:
        if pid in failed:
            continue
        components = pack_map.get(pid, ())
        if components and ready.issuperset(components):
            installed_ordered.append(pid)
        elif pid in target_packs:
            missing = next((cid for cid in components if cid not in ready), '')
            failure = {'pack': pid, 'component': missing, 'error': 'Component readiness check failed'}
            failed_packs.append(failure)
            sink({'event': 'pack_error', **failure})
    summary = {
        'event': 'summary',
        'ok': len(failed_packs) == 0,
        'installed_packs': installed_ordered,
        'failed_packs': failed_packs,
    }
    sink(summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--packs', default='', help='Comma-separated pack IDs (e.g. pack_ai_base,pack_ja_lyrics)')
    parser.add_argument('--existing-packs', default='core', help='Comma-separated already-installed pack IDs')
    parser.add_argument('--route', default='auto', help='Installer download route (modelscope|auto|direct|mirror)')
    parser.add_argument('--proxy-mode', default='', help='Optional proxy mode override (system|direct|custom)')
    parser.add_argument('--proxy-url', default='', help='Optional custom proxy URL')
    parser.add_argument('--install-root', type=Path, default=None, help='Optional Split Layout v2 install root')
    args = parser.parse_args(argv)

    requested = [p.strip() for p in str(args.packs or '').split(',') if p.strip()]
    existing = [p.strip() for p in str(args.existing_packs or 'core').split(',') if p.strip()]
    try:
        if args.install_root is not None:
            os.environ['VWA_INSTALL_ROOT'] = str(args.install_root.resolve())
            from vwa import resolve_layout_roots
            resolve_layout_roots()
        _apply_proxy_override(args.proxy_mode, args.proxy_url)
        summary = install_packs(requested, route=args.route, existing_installed=existing)
        return 0 if summary['ok'] else 1
    except InterruptedError as exc:
        _emit({'event': 'cancelled', 'message': str(exc)})
        return 2
    except Exception as exc:
        _emit({'event': 'fatal', 'error': str(exc)})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
