"""Canonical .vwastyle documents and v3 singing-style import."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import math

FORMAT = 'vwa.style'
FEATURES = {
    'attack_glide': ('onset',),
    'note_transition': ('connection', 'repeated', 'rising', 'falling'),
    'long_vibrato': ('vibrato',),
    'ending_dynamics': ('release',),
}
RECIPE_CAPABILITY = 'style.note-envelope'
REFERENCE_MEASUREMENT = 'reference_measurement'
MEASUREMENT_COUNTS = ('notes', 'pitch_notes', 'loudness_notes')
MEASUREMENT_CURVES = (('pitch', 21, 240), ('loudness', 9, 12),
                      ('tension', 9, 1.), ('breathiness', 9, 1.), ('voicing', 9, 1.))


def read_style_sources(raw):
    """Read optional source metadata from already validated preset bytes."""
    value = json.loads(raw.decode('utf-8-sig'))
    return value['sources'] if value.get('format') == FORMAT else []


def reference_measurement(sources):
    """Restore bounded workbench evidence without changing the execution recipe."""
    for row in reversed(sources):
        if not isinstance(row, dict) or row.get('kind') != REFERENCE_MEASUREMENT:
            continue
        curves = row.get('curves')
        counts = row.get('counts')
        if not isinstance(curves, dict) or not isinstance(counts, dict):
            continue
        restored = {}
        for channel, count, limit in MEASUREMENT_CURVES:
            points = curves.get(channel)
            if isinstance(points, list) and len(points) == count and all(
                isinstance(pair, list) and len(pair) == 2
                and type(pair[0]) in (int, float) and type(pair[1]) in (int, float)
                and 0 <= pair[0] <= 1 and abs(pair[0] - index / (count - 1)) < .0001
                and -limit <= pair[1] <= limit and math.isfinite(pair[1])
                for index, pair in enumerate(points)
            ):
                restored[channel] = points
        if restored and all(type(counts.get(key)) is int and 0 <= counts[key] <= counts.get('notes', 0)
                            for key in MEASUREMENT_COUNTS):
            return restored, {key: counts[key] for key in MEASUREMENT_COUNTS}, row.get('vocal_unverified') is True
    return {}, {}, False


@dataclass
class StylePatch:
    attack_glide: dict = field(default_factory=dict)
    note_transition: dict = field(default_factory=dict)
    long_vibrato: dict = field(default_factory=dict)
    ending_dynamics: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    sources: list = field(default_factory=list)
    expert_params: dict = field(default_factory=dict)

    @classmethod
    def from_document(cls, document):
        """Lift the validated v3 recipe or tuning controls without losing values."""
        envelope = deepcopy(document)
        metadata = envelope.get('metadata', {})
        payload = envelope['payload']
        pitch = payload.get('pitch', {}) if document['type'] == 'style_recipe' else {}
        features = {name: {key: pitch.pop(key) for key in keys if key in pitch}
                    for name, keys in FEATURES.items()}
        return cls(**features, tags=deepcopy(metadata.get('tags', [])),
                   sources=deepcopy(metadata.get('sources', [])), expert_params=envelope)

    @classmethod
    def from_dict(cls, value):
        fields = (*FEATURES, 'tags', 'sources', 'expert_params')
        if (not isinstance(value, dict) or set(value) != {'format', 'schema_version', *fields}
                or value.get('format') != FORMAT or value.get('schema_version') != 4
                or not all(isinstance(value[key], dict) for key in (*FEATURES, 'expert_params'))
                or not isinstance(value['tags'], list) or not all(isinstance(tag, str) for tag in value['tags'])
                or not isinstance(value['sources'], list)
                or any(value[name].keys() - set(keys) for name, keys in FEATURES.items())):
            raise ValueError('无法读取唱腔风格，请重新选择文件。')
        patch = cls(**{key: deepcopy(value[key]) for key in fields})
        patch.to_document()
        return patch

    def to_dict(self):
        return {'format': FORMAT, 'schema_version': 4, **deepcopy(vars(self))}

    def to_document(self):
        """Project the features into the existing engine's validated controls."""
        document = deepcopy(self.expert_params)
        if document.get('type') not in ('style_recipe', 'tuning'):
            raise ValueError('唱腔风格缺少可用的参数。')
        controls = {key: value for name in FEATURES for key, value in getattr(self, name).items()}
        if controls and document['type'] == 'style_recipe':
            payload = document.get('payload')
            pitch = payload.get('pitch') if isinstance(payload, dict) else None
            if not isinstance(pitch, dict):
                raise ValueError('唱腔风格缺少可用的音高参数。')
            pitch.update(controls, enabled=True)
        return document


def recipe_reference(recipe):
    document = recipe['document']
    return {'id': document['id'], 'version': document['version'], 'sha256': recipe['sha256']}


def recipe_has_pitch(recipe):
    return bool(recipe and recipe['document']['payload']['pitch']['enabled'])
