"""Reference expression capabilities of VWA's native writers."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

FEATURES: tuple[str, ...] = (
    'loudness', 'tension', 'breathiness', 'voicing', 'mouthOpening', 'falsetto',
    'phoneme_timing', 'auto_breath', 'vocal_modes',
)
_OPTIONS: dict[str, str] = {'loudness': 'dynamics', 'mouthOpening': 'mouth_opening'}
NATIVE_DYNAMICS: dict[str, str] = {
    'vpr': 'dynamics', 'vprx': 'dynamics', 'vsqx': 'dynamics', 'ustx': 'dyn', 'acep': 'energy',
}
NATIVE_TIMBRE: dict[str, tuple[str, ...]] = {
    'vpr': ('breathiness',),
    'vsqx': ('breathiness',),
    'ustx': ('tension', 'breathiness', 'voicing'),
    'acep': ('tension', 'breathiness', 'falsetto'),
}
USTX_REFERENCE_CHANNELS: dict[str, str] = {
    'dynamics': 'dyn', 'tension': 'tenc', 'breathiness': 'brec',
    'voicing': 'voic', 'energy': 'ene', 'phoneme_timing': 'velc',
}
_SVP_DIRECT: dict[str, str] = {
    'loudness': 'loudness', 'tension': 'tension', 'breathiness': 'breathiness',
    'voicing': 'voicing', 'phoneme_timing': 'dur/strength', 'auto_breath': 'br',
}
_SCORE_ONLY: frozenset[str] = frozenset({
    'tlpx', 'tlp', 'ufdata', 'midi', 'mid', 'ust', 'svip', 'ccs', 'ds', 'dspx', 'musicxml',
})


@dataclass(frozen=True)
class FeatureCapability:
    status: str
    target_channel: str = ''
    reason: str = ''
    detail: str = ''


@dataclass(frozen=True)
class HostCapabilities:
    format: str
    host_variant: str
    features: dict[str, FeatureCapability]
    declared_vocal_modes: tuple[str, ...] = ()
    declared_expressions: tuple[str, ...] = ()
    declared_voice_colors: tuple[str, ...] = ()
    curve_modes: tuple[str, ...] = ()
    supports_sv2_pitch_controls: bool = False
    supports_acep_anchor: bool = False
    acep_container: str | None = None
    writable_container: bool | None = None
    min_native_tick: int = 1
    available_takes: tuple[Any, ...] = ()

    def note_field_status(self, key: str, status: str) -> str:
        if self.writable_container is False:
            return 'unsupported'
        feature = self.features.get(key)
        return feature.status if feature else status


def requested_expression(options: Mapping[str, Any]) -> dict[str, bool]:
    return {name: bool(options.get('reference_' + _OPTIONS.get(name, name))) for name in FEATURES}


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _svp_declarations(
    data: Mapping[str, Any],
    tracks: list[dict[str, Any]],
) -> tuple[bool, tuple[str, ...]]:
    modes: set[str] = set()
    library: dict[str, dict[str, Any]] = {
        group['uuid']: group for group in data.get('library') or []
        if isinstance(group, dict) and group.get('uuid')
    }
    has_pitch = 'pitchControls' in data
    for track in tracks:
        main = _mapping(track.get('mainRef'))
        if main.get('isInstrumental'):
            continue
        groups = [_mapping(track.get('mainGroup'))]
        for ref in [main, *(track.get('groups') or [])]:
            if not isinstance(ref, dict):
                continue
            params = _mapping(ref.get('voice')).get('vocalModeParams')
            if isinstance(params, (dict, list)):
                for key in params:
                    name = key.get('name') if isinstance(key, dict) else key
                    if isinstance(name, str) and name.strip():
                        modes.add(name)
            group_id = ref.get('groupID')
            if isinstance(group_id, str) and (group := library.get(group_id)):
                groups.append(group)
        for group in groups:
            has_pitch |= 'pitchControls' in group
            modes.update(k for k in _mapping(group.get('vocalModes')) if isinstance(k, str))
            modes.update(key.removeprefix('vocalMode_') for key in _mapping(group.get('parameters'))
                         if isinstance(key, str) and key.startswith('vocalMode_'))
    return has_pitch, tuple(sorted(mode for mode in modes if isinstance(mode, str) and mode.strip()))


def inspect_project_capabilities(
    data: Any,
    fmt: str,
    *,
    track_index: int | None = None,
    sv2_native: bool | None = None,
) -> HostCapabilities:
    fmt = fmt.lower().lstrip('.')
    doc = _mapping(data)
    tracks = [row for i, row in enumerate(doc.get('tracks') or []) if isinstance(row, dict)
              and (track_index is None or i == track_index)]
    variant = fmt
    version: Any = None
    modes: tuple[str, ...] = ()
    expressions: tuple[str, ...] = ()
    colors: tuple[str, ...] = ()
    reason = 'pitch_or_notes_only' if fmt in _SCORE_ONLY else 'no_native_mapping'
    features: dict[str, FeatureCapability] = {
        name: FeatureCapability('unsupported', reason=reason) for name in FEATURES
    }
    if fmt in NATIVE_DYNAMICS:
        features['loudness'] = FeatureCapability('direct', NATIVE_DYNAMICS[fmt])
        for key in NATIVE_TIMBRE.get(fmt, ()):
            features[key] = FeatureCapability('direct', USTX_REFERENCE_CHANNELS[key] if fmt == 'ustx' else key)
    if fmt == 'svp':
        features.update({key: FeatureCapability('direct', value) for key, value in _SVP_DIRECT.items()})
        pitch, modes = _svp_declarations(doc, tracks)
        version = doc.get('version')
        sv2 = bool(sv2_native) or pitch or (isinstance(version, (int, float)) and version >= 200)
        variant = 'sv2' if sv2 else 'sv1'
        features['mouthOpening'] = (FeatureCapability('direct', 'mouthOpening') if sv2 else
                                    FeatureCapability('unsupported', reason='requires_sv2'))
        features['vocal_modes'] = (FeatureCapability('direct', 'vocalModeParams') if modes else
                                   FeatureCapability('unsupported', reason='no_declared_vocal_modes'))
        features['falsetto'] = FeatureCapability(
            'approximated', 'tension/breathiness', 'falsetto_synergy', 'Modulates selected timbre curves')
    elif fmt == 'ustx':
        declared = _mapping(doc.get('expressions'))
        expressions = tuple(sorted(key for key in declared if isinstance(key, str)))
        options = _mapping(declared.get('clr')).get('options')
        if isinstance(options, list):
            colors = tuple(option for option in options if isinstance(option, str) and option.strip())
        features['phoneme_timing'] = FeatureCapability(
            'approximated', USTX_REFERENCE_CHANNELS['phoneme_timing'], 'onset_velocity',
            'Velocity adjusts onset timing only')
        if colors:
            features['vocal_modes'] = FeatureCapability('unsupported', reason='voice_color_writer_unavailable')
    elif fmt == 'vpr':
        types = {row.get('type') for row in tracks if row.get('type') != 1}
        variant = 'standard' if types == {0} else 'ai' if types == {2} else 'mixed' if types else 'unknown'
        features['breathiness'] = (FeatureCapability('direct', 'breathiness') if variant == 'standard' else
                                   FeatureCapability('unsupported', reason='requires_standard_vpr'))
    container: str | None = None
    writable: bool | None = None
    curve_modes: tuple[str, ...] = ()
    if fmt in ('acep', 'acep2'):
        from vwa.formats.edit_bindings import ace_container
        container, writable = ace_container(doc, fmt)
        curve_modes = ('linear', 'pchip', 'step')
    elif fmt == 'svp':
        curve_modes = ('linear', 'cosine', 'cubic')
    elif fmt == 'ustx':
        curve_modes = ('linear', 'cosine')
    elif fmt in ('vsqx', 'vsqx3', 'vsqx4', 'vpr', 'vprx'):
        curve_modes = ('step',)
    return HostCapabilities(fmt, variant, features, modes, expressions, colors,
                            curve_modes, variant == 'sv2' or (fmt == 'svp' and isinstance(version, (int, float))
                                                             and version >= 182),
                            container is not None, container, writable)


def _feature_set(value: Any) -> set[str]:
    if isinstance(value, Mapping):
        return {str(key) for key, enabled in value.items() if enabled}
    if hasattr(value, 'tracks'):
        return set().union(*(_feature_set(track) for track in value.tracks))
    if hasattr(value, 'curves'):
        return set(value.curves) | set(value.events)
    return {value} if isinstance(value, str) else set(value or ())


def negotiate_expression(
    proposal_or_features: Any,
    capabilities: HostCapabilities,
    *,
    requested: Any = None,
    written: Any = None,
) -> dict[str, Any]:
    """Without write evidence describe potential mappings. With it report actual delivery."""
    wanted = _feature_set(proposal_or_features if requested is None else requested)
    delivered = _feature_set(written) if written is not None else None
    summary: dict[str, Any] = {key: [] for key in ('direct', 'approximated', 'unsupported', 'disabled', 'skipped')}
    rows: dict[str, dict[str, Any]] = {}
    for name, capability in capabilities.features.items():
        status, reason = capability.status, capability.reason
        if name not in wanted:
            status, reason = 'disabled', 'not_requested'
        elif status != 'unsupported' and delivered is not None and name not in delivered:
            status, reason = 'skipped', 'not_written'
        summary[status].append(name)
        rows[name] = {'requested': name in wanted, 'status': status, 'target_channel': capability.target_channel,
                      'reason': reason, 'detail': capability.detail}
    for status in ('direct', 'approximated', 'unsupported'):
        summary[status + '_count'] = len(summary[status])
    notice = '；'.join(label + ' ' + '、'.join(summary[key]) for key, label in
                      (('approximated', '近似映射'), ('unsupported', '不支持'), ('skipped', '未写入')) if summary[key])
    voicebank = {key: list(getattr(capabilities, key)) for key in
                 ('declared_vocal_modes', 'declared_expressions', 'declared_voice_colors')}
    return {'schema_version': 1, 'format': capabilities.format, 'host_variant': capabilities.host_variant,
            'voicebank_capabilities': voicebank, 'features': rows, 'summary': summary, 'notice': notice}
