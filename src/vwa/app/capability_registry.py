"""Single-source declarative capability and component dependency registry.

Pure domain contract: zero Qt imports, zero network calls, zero filesystem I/O.
Callers supply a ``CapabilityRequest`` and a ``Mapping[str, ComponentHealth]``
inventory snapshot; ``CapabilityRegistry`` computes deterministic readiness,
missing/damaged component IDs, and deduplicated download/disk projections.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Iterable, Literal, Mapping

ComponentState = Literal[
    'unknown',
    'checking',
    'ready',
    'missing',
    'partial',
    'damaged',
    'incompatible',
    'busy',
    'error',
]

VerificationLevel = Literal[
    'metadata',
    'hash',
    'runtime',
]

RequirementKind = Literal[
    'required',
    'optional',
]

_BLOCKING_STATES: frozenset[str] = frozenset({
    'missing', 'partial', 'damaged', 'incompatible', 'busy', 'error', 'unknown', 'checking',
})
_DAMAGED_STATES: frozenset[str] = frozenset({'damaged', 'incompatible', 'error'})
_MISSING_STATES: frozenset[str] = frozenset({'missing', 'partial'})

COMPONENT_METADATA: dict[str, dict[str, Any]] = {
    'ffmpeg': {
        'title': '音视频编解码工具（FFmpeg）',
        'category': 'runtime',
        'pack': 'core',
        'depends_on': (),
    },
    'export_engine': {
        'title': '工程格式互转引擎（LibreSVIP）',
        'category': 'runtime',
        'pack': 'core',
        'depends_on': (),
    },
    'expression': {
        'title': '唱腔与参数提取（WORLD）',
        'category': 'analysis',
        'pack': 'core',
        'depends_on': (),
    },
    'duality_kara2': {
        'title': '高质三轨人声分离（Mel-Band RoFormer）',
        'category': 'separation',
        'pack': 'pack_ai_base',
        'depends_on': (),
    },
    'game': {
        'title': '人声自动扒谱（GAME）',
        'category': 'analysis',
        'pack': 'pack_ai_base',
        'depends_on': (),
    },
    'rmvpe': {
        'title': '音高曲线提取（RMVPE）',
        'category': 'analysis',
        'pack': 'pack_ai_base',
        'depends_on': (),
    },
    'tifa': {
        'title': '歌词时间轴对齐（TiFA）',
        'category': 'analysis',
        'pack': 'pack_ai_base',
        'depends_on': (),
    },
    'romaji_asr': {
        'title': '日语自动听词（RomajiASR）',
        'category': 'lyrics',
        'pack': 'pack_ja_lyrics',
        'depends_on': (),
    },
    'kashi_g2p': {
        'title': '日语汉字读音（kashi-g2p）',
        'category': 'lyrics',
        'pack': 'pack_ja_lyrics',
        'depends_on': (),
    },
    'chinese': {
        'title': '中文、粤语与英文歌词识别（Qwen3-ASR）',
        'category': 'lyrics',
        'pack': 'pack_zh_lyrics',
        'depends_on': (),
    },
    'uvr_inst': {
        'title': '人声伴奏基础分离（UVR Inst HQ 3）',
        'category': 'separation',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'builtin': {
        'title': '内置快速分离（Karaoke 2）',
        'category': 'separation',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'roformer_onnx': {
        'title': '和声深度精修（BS-RoFormer ONNX）',
        'category': 'separation',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'roformer': {
        'title': '旧版人声分离（BS-RoFormer PyTorch）',
        'category': 'separation',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'dereverb_foxjoy': {
        'title': '扒谱前自动去混响（FoxJoy）',
        'category': 'analysis',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'jizura_pv': {
        'title': '动态文字 PV 工作台（JIZURA）',
        'category': 'delivery',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'pv_jianying': {
        'title': '剪映草稿导出（pyJianYingDraft）',
        'category': 'delivery',
        'pack': 'pack_optional',
        'depends_on': (),
    },
    'pv_midivisualizer': {
        'title': '3D 钢琴瀑布流（MIDIVisualizer）',
        'category': 'delivery',
        'pack': 'pack_optional',
        'depends_on': (),
    },
}


@dataclass(frozen=True)
class Requirement:
    component_id: str
    stage: str = ''
    kind: RequirementKind = 'required'
    variant: str = ''
    runtime: str = ''
    reason: str = ''


@dataclass(frozen=True)
class ComponentHealth:
    component_id: str
    state: ComponentState
    verification: VerificationLevel = 'metadata'
    installed_bytes: int = 0
    missing_bytes: int = 0
    reserve_bytes: int | None = 0
    variant: str = ''
    runtime: str = ''
    inventory_sha256: str = ''
    error_code: str = ''
    can_install: bool = False
    asset_hashes: tuple[str, ...] = ()


@dataclass(frozen=True)
class CapabilityRequest:
    workflow: str
    action: str
    requirements: tuple[Requirement, ...]
    fingerprint: str = ''

    def resolved_fingerprint(self) -> str:
        if self.fingerprint:
            return self.fingerprint
        payload = {
            'workflow': self.workflow,
            'action': self.action,
            'requirements': [
                {
                    'component_id': r.component_id,
                    'stage': r.stage,
                    'kind': r.kind,
                    'variant': r.variant,
                    'runtime': r.runtime,
                }
                for r in self.requirements
            ],
        }
        raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class CapabilityPlan:
    workflow: str
    action: str
    fingerprint: str
    generation: int
    state: str
    required: tuple[Requirement, ...]
    optional: tuple[Requirement, ...]
    missing_ids: tuple[str, ...]
    damaged_ids: tuple[str, ...]
    install_ids: tuple[str, ...]
    blocking_codes: tuple[str, ...]
    download_bytes: int
    reserve_bytes: int | None

    @property
    def ready(self) -> bool:
        return self.state == 'ready'

    @property
    def required_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.component_id for r in self.required))

    @property
    def optional_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.component_id for r in self.optional))

    def to_dict(self) -> dict[str, Any]:
        actions: list[dict[str, Any]] = []
        if self.install_ids:
            actions.append({'type': 'install', 'component_ids': list(self.install_ids)})
        return {
            'schema': 1,
            'workflow': self.workflow,
            'action': self.action,
            'fingerprint': self.fingerprint,
            'generation': self.generation,
            'state': self.state,
            'required': list(self.required_ids),
            'optional': list(self.optional_ids),
            'missing_ids': list(self.missing_ids),
            'damaged_ids': list(self.damaged_ids),
            'install_ids': list(self.install_ids),
            'download_bytes': self.download_bytes,
            'reserve_bytes': self.reserve_bytes,
            'blocking_codes': list(self.blocking_codes),
            'actions': actions,
        }


class CapabilityError(RuntimeError):
    """Raised when a workflow action cannot proceed due to missing/damaged components."""

    error_code: str = 'capability_unavailable'

    def __init__(self, plan: CapabilityPlan, message: str = '') -> None:
        self.plan = plan
        self.missing_ids = plan.missing_ids
        self.damaged_ids = plan.damaged_ids
        self.install_ids = plan.install_ids
        super().__init__(message or self._default_message(plan))

    @staticmethod
    def _default_message(plan: CapabilityPlan) -> str:
        ids = plan.install_ids or plan.missing_ids or plan.damaged_ids
        if not ids:
            return '所需组件尚未就绪，请在「模型与组件」中检查后重试。'
        titles = [COMPONENT_METADATA.get(cid, {}).get('title', cid) for cid in ids]
        return '缺少或损坏所需组件：' + '、'.join(titles) + '。请前往「模型与组件」一键安装或修复后重试。'


class CapabilityRegistry:
    """Pure capability dependency evaluator."""

    def __init__(self, metadata: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self._metadata: dict[str, Mapping[str, Any]] = dict(COMPONENT_METADATA if metadata is None else metadata)

    def describe(self, component_id: str) -> dict[str, Any]:
        info = self._metadata.get(component_id)
        if info is None:
            return {'id': component_id, 'title': component_id, 'category': 'unknown', 'pack': 'pack_optional', 'depends_on': ()}
        return {'id': component_id, **dict(info)}

    def dependency_closure(self, requirements: Iterable[Requirement]) -> tuple[Requirement, ...]:
        ordered: list[Requirement] = []
        seen: dict[tuple[str, str, str, str], int] = {}

        def add(req: Requirement) -> None:
            key = (req.component_id, req.kind, req.variant, req.runtime)
            if key in seen:
                return
            info = self._metadata.get(req.component_id, {})
            for dep in info.get('depends_on', ()):
                add(Requirement(
                    component_id=dep,
                    stage=req.stage,
                    kind=req.kind,
                    reason=req.reason or f'required by {req.component_id}',
                ))
            seen[key] = len(ordered)
            ordered.append(req)

        for req in requirements:
            add(req)
        return tuple(ordered)

    def plan(
        self,
        request: CapabilityRequest,
        inventory: Mapping[str, ComponentHealth],
        *,
        generation: int = 0,
    ) -> CapabilityPlan:
        closed = self.dependency_closure(request.requirements)
        required = tuple(r for r in closed if r.kind == 'required')
        optional = tuple(r for r in closed if r.kind == 'optional')

        missing_ids: list[str] = []
        damaged_ids: list[str] = []
        install_ids: list[str] = []
        blocking_codes: list[str] = []

        download_bytes = 0
        seen_download_keys: set[str] = set()
        reserve_bytes: int | None = 0
        space_unknown = False

        evaluated_ids: set[str] = set()
        for req in required:
            cid = req.component_id
            if cid in evaluated_ids:
                continue
            evaluated_ids.add(cid)
            health = inventory.get(cid)
            if health is None:
                if 'component_unknown' not in blocking_codes:
                    blocking_codes.append('component_unknown')
                missing_ids.append(cid)
                continue
            state = health.state
            if state == 'ready':
                continue
            if state == 'checking':
                if 'component_checking' not in blocking_codes:
                    blocking_codes.append('component_checking')
                continue
            if state == 'busy':
                if 'component_busy' not in blocking_codes:
                    blocking_codes.append('component_busy')
                continue
            if state == 'unknown':
                if 'component_unknown' not in blocking_codes:
                    blocking_codes.append('component_unknown')
                missing_ids.append(cid)
                continue
            if state in _DAMAGED_STATES:
                damaged_ids.append(cid)
                code = health.error_code or ('component_incompatible' if state == 'incompatible' else 'component_damaged')
                if code not in blocking_codes:
                    blocking_codes.append(code)
            elif state in _MISSING_STATES:
                missing_ids.append(cid)
                if 'component_missing' not in blocking_codes:
                    blocking_codes.append('component_missing')
            if cid not in install_ids:
                install_ids.append(cid)
            if health.asset_hashes:
                fresh = [h for h in health.asset_hashes if h not in seen_download_keys]
                if fresh:
                    seen_download_keys.update(fresh)
                    download_bytes += max(0, int(health.missing_bytes))
            elif cid not in seen_download_keys:
                seen_download_keys.add(cid)
                download_bytes += max(0, int(health.missing_bytes))
            if health.reserve_bytes is None:
                space_unknown = True
            elif reserve_bytes is not None:
                reserve_bytes += max(0, int(health.reserve_bytes))

        if space_unknown:
            reserve_bytes = None
            if 'space_unknown' not in blocking_codes:
                blocking_codes.append('space_unknown')

        if not blocking_codes and not missing_ids and not damaged_ids:
            overall = 'ready'
        elif damaged_ids:
            overall = 'damaged'
        elif missing_ids:
            overall = 'missing'
        elif 'component_checking' in blocking_codes:
            overall = 'checking'
        elif 'component_busy' in blocking_codes:
            overall = 'busy'
        else:
            overall = 'unknown'

        return CapabilityPlan(
            workflow=request.workflow,
            action=request.action,
            fingerprint=request.resolved_fingerprint(),
            generation=int(generation),
            state=overall,
            required=required,
            optional=optional,
            missing_ids=tuple(missing_ids),
            damaged_ids=tuple(damaged_ids),
            install_ids=tuple(install_ids),
            blocking_codes=tuple(blocking_codes),
            download_bytes=download_bytes,
            reserve_bytes=reserve_bytes,
        )

    def require(
        self,
        request: CapabilityRequest,
        inventory: Mapping[str, ComponentHealth],
        *,
        generation: int = 0,
    ) -> CapabilityPlan:
        result = self.plan(request, inventory, generation=generation)
        if not result.ready:
            raise CapabilityError(result)
        return result


DEFAULT_CAPABILITY_REGISTRY: CapabilityRegistry = CapabilityRegistry()
