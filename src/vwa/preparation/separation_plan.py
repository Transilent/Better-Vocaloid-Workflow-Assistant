"""Pure stage planning for production and local evaluation."""
from dataclasses import dataclass

from vwa.preparation.separation_artifacts import normalize_partition_policy, resolve_suppress_shared_notes
from vwa.preparation.separation_registry import DEFAULT_REGISTRY, SeparationModelSpec, validate_model_spec


@dataclass(frozen=True)
class SeparationStep:
    stage: str
    spec: SeparationModelSpec
    input_stem: str
    output_stems: tuple[str, ...]


@dataclass(frozen=True)
class SeparationPlan:
    mode: str
    steps: tuple[SeparationStep, ...]
    partition_policy: str
    suppress_shared_notes: bool
    candidate: bool
    single_separator: str = ''
    separation_flow: str = 'cascade'

    @property
    def maximum_model_depth(self):
        return 2 if self.steps[-1].input_stem == 'vocals' else 1

    @property
    def model_invocations(self):
        return len(self.steps)


def build_separation_plan(mode, request, *, registry=None):
    registry = registry or DEFAULT_REGISTRY
    key = (request.get('single_separator') or mode) if mode == 'single' else mode
    if key not in registry.presets:
        raise ValueError(f'Unknown separator {key}')
    preset = registry.presets[key]
    first = validate_model_spec(registry.models[preset.pass1])
    if 'vocals' not in first.output_stems:
        raise ValueError('Pass 1 must produce vocals')
    outputs = ('vocals', 'instrumental')
    if first.adapter == 'duality_mask_2stem' and mode != 'single':
        outputs += ('lead', 'backing')
    steps = [SeparationStep('pass1', first, 'mix', outputs)]
    if preset.pass2 and not (mode == 'single' and first.adapter == 'duality_mask_2stem'):
        second = validate_model_spec(registry.models[preset.pass2])
        if 'lead' not in second.output_stems:
            raise ValueError('Pass 2 must produce lead')
        independent = mode in ('roformer', 'roformer_onnx') and request.get('separation_flow') == 'independent'
        steps.append(SeparationStep('pass2', second, 'mix' if independent else 'vocals',
                                    ('vocals',) if mode == 'single' else ('lead', 'backing')))
    return SeparationPlan(mode, tuple(steps), normalize_partition_policy(request.get('partition_policy')),
                          resolve_suppress_shared_notes(request), preset.candidate,
                          key if mode == 'single' and key != mode else '',
                          'independent' if steps[-1].stage == 'pass2' and steps[-1].input_stem == 'mix' else 'cascade')
