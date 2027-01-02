"""Physical inventory adapters projecting disk/UI component states into ComponentHealth."""
from __future__ import annotations

from typing import Any, Iterable, Mapping, cast

from vwa.app.capability_registry import COMPONENT_METADATA, ComponentHealth, ComponentState

_VALID_STATES: frozenset[str] = frozenset({
    'unknown', 'checking', 'ready', 'missing', 'partial',
    'damaged', 'incompatible', 'busy', 'error',
})


def _normalize_state(value: Any) -> ComponentState:
    text = str(value or '').strip().lower()
    if text == 'not_installed':
        return 'missing'
    if text in _VALID_STATES:
        return cast(ComponentState, text)
    return 'unknown'


def inventory_from_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    requested_roformer_device: str = 'auto',
) -> dict[str, ComponentHealth]:
    """Convert UI catalog rows into a normalized ComponentHealth map without disk I/O."""
    result: dict[str, ComponentHealth] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        cid = str(row.get('id') or '').strip()
        if not cid:
            continue
        state = _normalize_state(row.get('status'))
        if cid == 'builtin' and row.get('can_use') is False and state == 'ready':
            state = 'missing'
        health = row.get('health') if isinstance(row.get('health'), Mapping) else {}
        if cid == 'roformer' and health:
            installed_list = health.get('installed_runtimes')
            if isinstance(installed_list, (list, tuple)):
                installed_set = {rt for rt in installed_list if rt in ('cpu', 'cuda')}
            else:
                ready_rt = health.get('ready_runtime')
                installed_set = {ready_rt} if ready_rt in ('cpu', 'cuda') else set()
            if ('cuda' in installed_set) or (requested_roformer_device != 'cuda' and 'cpu' in installed_set):
                state = 'ready'
            elif state == 'ready':
                state = 'incompatible' if installed_set else 'missing'
        elif cid == 'roformer_onnx' and health:
            if health.get('installed_precisions'):
                state = 'ready'
            elif state == 'ready':
                state = 'missing'
        elif cid == 'duality_kara2':
            state = 'ready' if state == 'ready' else state

        dl = int(row.get('download_bytes') or 0)
        req = int(row.get('required_bytes') or 0)
        inst = int(row.get('installed_bytes') or 0)
        missing_bytes = dl if dl > 0 else max(0, req - inst)
        result[cid] = ComponentHealth(
            component_id=cid,
            state=state,
            verification='metadata',
            installed_bytes=max(0, inst),
            missing_bytes=max(0, missing_bytes),
            reserve_bytes=max(0, req) if req > 0 else (max(0, dl) if dl > 0 else 0),
            can_install=bool(row.get('can_install')),
            error_code='component_incompatible' if state == 'incompatible' else '',
        )
    return result


def probe_component_health(component_id: str, *, requested_roformer_device: str = 'auto') -> ComponentHealth:
    """Fast live metadata probe for one component ID on disk."""
    if component_id == 'duality_kara2':
        from vwa.preparation import roformer_onnx_component
        st = roformer_onnx_component.duality_status()
        ready = bool(st.get('ready'))
        return ComponentHealth(
            component_id=component_id,
            state='ready' if ready else _normalize_state(st.get('state') or 'missing'),
            missing_bytes=0 if ready else int(st.get('download_bytes') or 0),
            reserve_bytes=int(st.get('install_bytes') or st.get('download_bytes') or 0),
            can_install=True,
        )
    if component_id == 'roformer_onnx':
        from vwa.preparation import roformer_onnx_component
        st = roformer_onnx_component.status()
        ready = bool(st.get('ready') or st.get('installed_precisions'))
        return ComponentHealth(
            component_id=component_id,
            state='ready' if ready else _normalize_state(st.get('state') or 'missing'),
            missing_bytes=0 if ready else int(st.get('download_bytes') or 0),
            reserve_bytes=int(st.get('install_bytes') or st.get('download_bytes') or 0),
            can_install=True,
        )
    if component_id == 'roformer':
        from vwa.app import optional_components
        st = optional_components.status()
        installed = set(st.get('installed_runtimes') or ())
        if not installed and st.get('ready_runtime'):
            installed.add(st['ready_runtime'])
        ready = ('cuda' in installed) or (requested_roformer_device != 'cuda' and 'cpu' in installed)
        state: ComponentState = (
            'ready' if ready else ('incompatible' if installed else _normalize_state(st.get('state') or 'missing'))
        )
        return ComponentHealth(
            component_id=component_id,
            state=state,
            missing_bytes=0 if ready else int(st.get('download_bytes') or 0),
            reserve_bytes=int(st.get('required_bytes') or 0),
            can_install=True,
            error_code='component_incompatible' if state == 'incompatible' else '',
        )
    if component_id == 'chinese':
        from vwa.app import feature_components
        st = feature_components.status('chinese')
        ready = bool(st.get('ready'))
        state = 'ready' if ready else _normalize_state(st.get('state') or 'missing')
        return ComponentHealth(
            component_id=component_id,
            state=state,
            installed_bytes=int(st.get('complete_bytes') or 0),
            missing_bytes=0 if ready else max(0, int(st.get('bytes') or 0) - int(st.get('complete_bytes') or 0)),
            reserve_bytes=int(st.get('bytes') or 0),
            can_install=True,
        )
    if component_id == 'expression':
        from vwa.analysis import expression_component
        st = expression_component.status()
        ready = bool(st.get('ready'))
        return ComponentHealth(
            component_id=component_id,
            state='ready' if ready else _normalize_state(st.get('state') or 'missing'),
            can_install=True,
        )
    if component_id == 'dereverb_foxjoy':
        from vwa.preparation import dereverb_analysis
        st = dereverb_analysis.status()
        ready = bool(st.get('ready'))
        return ComponentHealth(
            component_id=component_id,
            state='ready' if ready else _normalize_state(st.get('state') or 'missing'),
            can_install=True,
        )
    if component_id == 'jizura_pv':
        from vwa.delivery import jizura_studio
        st = jizura_studio.jizura_status()
        ready = bool(st.get('ready'))
        return ComponentHealth(
            component_id=component_id,
            state='ready' if ready else _normalize_state(st.get('state') or 'missing'),
            installed_bytes=int(st.get('installed_bytes') or 0),
            missing_bytes=0 if ready else int(st.get('download_bytes') or 0),
            reserve_bytes=int(st.get('download_bytes') or 0),
            can_install=True,
        )
    if component_id in ('pv_jianying', 'pv_midivisualizer'):
        from vwa.delivery import pv_optional_components
        st = pv_optional_components.status(component_id)
        ready = bool(st.get('ready'))
        return ComponentHealth(
            component_id=component_id,
            state='ready' if ready else _normalize_state(st.get('state') or 'missing'),
            can_install=True,
        )

    from vwa.app import component_operations as ops
    if component_id in ops._CORE_FILES:
        row = ops._core_row(component_id)
        return inventory_from_rows((row,), requested_roformer_device=requested_roformer_device)[component_id]

    return ComponentHealth(component_id=component_id, state='unknown')


def probe_inventory(
    component_ids: Iterable[str] | None = None,
    *,
    requested_roformer_device: str = 'auto',
) -> dict[str, ComponentHealth]:
    """Probe live metadata health for the requested component IDs."""
    targets = tuple(COMPONENT_METADATA) if component_ids is None else tuple(dict.fromkeys(component_ids))
    return {
        cid: probe_component_health(cid, requested_roformer_device=requested_roformer_device)
        for cid in targets
    }
