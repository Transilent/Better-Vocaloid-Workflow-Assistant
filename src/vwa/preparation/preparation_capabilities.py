"""Preparation workflow capability planner backed by SeparationPlan & CapabilityRegistry."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from vwa.app.capability_registry import (
    DEFAULT_CAPABILITY_REGISTRY,
    CapabilityPlan,
    CapabilityRequest,
    ComponentHealth,
    Requirement,
)
from vwa.preparation.preparation_languages import PROFILES, QWEN_FEATURE
from vwa.preparation.separation_plan import build_separation_plan

MODEL_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    'mdx_vocals': ('uvr_inst',),
    'mdx_karaoke': ('builtin',),
    'duality_kara2': ('duality_kara2',),
    'bs_roformer_karaoke_onnx': ('roformer_onnx',),
    'bs_roformer_karaoke_pt': ('roformer',),
}


def resolve_separation_mode(request: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Normalize voice_mode + separator_model/single_separator into SeparationPlan inputs."""
    voice_mode = str(request.get('voice_mode') or 'dual').strip()
    if voice_mode == 'import' or request.get('imported_stems'):
        return 'import', {}
    sep_model = str(request.get('separator_model') or '').strip()
    single_sep = str(request.get('single_separator') or '').strip()
    if voice_mode == 'single':
        chosen = single_sep or (sep_model if sep_model and sep_model not in ('dual', 'single', 'builtin') else '')
        plan_req = dict(request)
        if chosen:
            plan_req['single_separator'] = chosen
        else:
            plan_req.pop('single_separator', None)
        return 'single', plan_req
    if voice_mode == 'dual' and sep_model in ('duality', 'duality_karaoke', 'roformer_onnx', 'roformer'):
        return sep_model, dict(request)
    if voice_mode in ('duality', 'duality_karaoke', 'roformer_onnx', 'roformer', 'dual'):
        return voice_mode, dict(request)
    return 'dual', dict(request)


def separation_requirements(request: Mapping[str, Any], enabled_stages: Iterable[str]) -> tuple[Requirement, ...]:
    """Derive exact separation component requirements directly from build_separation_plan()."""
    stages = set(enabled_stages)
    if 'separation' not in stages or request.get('imported_stems'):
        return ()
    mode, plan_req = resolve_separation_mode(request)
    if mode == 'import':
        return ()
    plan = build_separation_plan(mode, plan_req)
    reqs: list[Requirement] = []
    seen: set[str] = set()
    for step in plan.steps:
        ids = MODEL_REQUIREMENTS.get(step.spec.model_id)
        if ids is None:
            raise ValueError(f'Unregistered separation model: {step.spec.model_id}')
        for cid in ids:
            if cid in seen:
                continue
            seen.add(cid)
            reqs.append(Requirement(component_id=cid, stage=f'separation.{step.stage}'))
    return tuple(reqs)


def separation_uses_mdx(request: Mapping[str, Any], enabled_stages: Iterable[str]) -> tuple[bool, bool]:
    """Return (needs_mdx_vocals, needs_mdx_karaoke) strictly from SeparationPlan."""
    ids = {r.component_id for r in separation_requirements(request, enabled_stages)}
    return ('uvr_inst' in ids), ('builtin' in ids)


def draft_to_capability_request(draft) -> tuple[dict[str, Any], set[str]]:
    """Project a PreparationDraft into canonical (request, enabled_stages) for CapabilityRegistry."""
    fields = dict(draft.fields)
    injecting = bool(getattr(draft, 'injecting', False))
    target = str(fields.get('target') or 'project')
    voice_mode = str(getattr(draft, 'voice_mode', fields.get('voice_mode') or 'dual'))
    sep_model = str(getattr(draft, 'separator_model', fields.get('separator_model') or ''))
    request: dict[str, Any] = {
        **fields,
        'voice_mode': voice_mode,
        'separator_model': sep_model,
        'injection': injecting,
        'injection_timbre': bool(getattr(draft, 'injection_timbre', False)),
        'roformer_device': str(getattr(draft, 'roformer_device', 'auto') or 'auto'),
    }
    if voice_mode == 'single' and sep_model in ('duality', 'duality_karaoke', 'roformer_onnx', 'roformer'):
        request['single_separator'] = sep_model
    if voice_mode == 'import':
        request['imported_stems'] = True
    stages = {'audio'}
    if voice_mode != 'import':
        stages.add('separation')
    if injecting:
        stages.add('exports')
    elif target != 'separation':
        stages.add('midi')
        if fields.get('project_formats'):
            stages.add('exports')
    return request, stages


def preparation_request(request: Mapping[str, Any], enabled_stages: Iterable[str]) -> CapabilityRequest:
    """Build a complete CapabilityRequest for a preparation job or draft."""
    from vwa.preparation.workflow import requires_world

    stages = set(enabled_stages)
    reqs: list[Requirement] = []
    if stages - {'metadata'}:
        reqs.append(Requirement('ffmpeg', stage='audio'))
    reqs.extend(separation_requirements(request, stages))

    injecting = bool(request.get('injection'))
    if 'midi' in stages:
        reqs.append(Requirement('game', stage='midi'))
        reqs.append(Requirement('rmvpe', stage='midi'))
        if request.get('recognize_lyrics', True):
            lang = str(request.get('language') or 'zh')
            profile = PROFILES.get(lang) or PROFILES['zh']
            reqs.append(Requirement('tifa', stage='midi'))
            asr_cid = QWEN_FEATURE if profile.asr_feature == QWEN_FEATURE else 'romaji_asr'
            reqs.append(Requirement(asr_cid, stage='midi'))
            if lang == 'ja':
                reqs.append(Requirement('kashi_g2p', stage='midi'))
        if request.get('dereverb_for_analysis', True):
            reqs.append(Requirement('dereverb_foxjoy', stage='midi', kind='optional'))
    if 'exports' in stages:
        if injecting:
            reqs.append(Requirement('rmvpe', stage='exports'))
        if injecting or request.get('project_formats'):
            reqs.append(Requirement('export_engine', stage='exports'))

    needs_world = bool(request.get('injection_timbre')) if injecting else bool(requires_world(request))
    if needs_world:
        reqs.append(Requirement('expression', stage='exports' if injecting else 'midi'))

    return CapabilityRequest(
        workflow='preparation',
        action='execute',
        requirements=tuple(reqs),
    )


def evaluate_preparation(
    request: Mapping[str, Any],
    enabled_stages: Iterable[str],
    inventory: Mapping[str, ComponentHealth],
    *,
    generation: int = 0,
) -> CapabilityPlan:
    req = preparation_request(request, enabled_stages)
    return DEFAULT_CAPABILITY_REGISTRY.plan(req, inventory, generation=generation)
