"""Preparation drafts and the desktop process adapter shared by both frontends."""

from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import subprocess
from time import monotonic
from uuid import uuid4

from vwa.preparation import workflow
from vwa.state.ui_state import save_ui_state
from vwa.app.common import ROOT, app_path, effective_data_root, load_config, native_path, workspace_state
from vwa.formats.conversion_registry import PROJECT_FORMATS
from vwa.preparation.preparation_languages import (
    KASHI_G2P_MODEL, LANGUAGES, PROFILES, QWEN_FEATURE, TIFA_MODEL, effective_preparation_options,
)


_MAX_CPU_THREADS = max(64, os.cpu_count() or 64)
_STEMS = ('lead', 'backing', 'instrumental')
_CHOICES = {
    'preparation_mode': ('transcribe', 'inject'),
    'injection_density': ('editable', 'original'),
    'partition_policy': workflow.PARTITION_POLICIES,
    'expression_tier': workflow.EXPRESSION_TIERS,
    'svp_version': workflow.SVP_VERSIONS,
    'wav_bit_depth': workflow.WAV_BIT_DEPTHS,
    'auto_harmony_mode': workflow.AUTO_HARMONY_MODES,
    'input_mode': ('local', 'bilibili'),
    'voice_mode': ('single', 'dual', 'import', 'roformer', 'roformer_onnx', 'duality', 'duality_karaoke'),
    'separator_model': ('dual', 'roformer', 'roformer_onnx', 'duality', 'duality_karaoke'),
    'target': ('separation', 'midi', 'subtitles'),
    'language': LANGUAGES, 'zh_lyric_mode': ('hanzi', 'pinyin'), 'yue_lyric_mode': ('hanzi', 'jyutping'),
    'ja_lyric_mode': ('romaji', 'kana'),
    'roformer_device': ('auto', 'cpu', 'cuda', 'webgpu'), 'separation_flow': ('cascade', 'independent'),
    'separation_device': ('cpu', 'dml'), 'midi_device': ('cpu', 'dml'),
    'midi_steps': (8, 16, 32),
    'midi_quantize_grid': workflow.MIDI_QUANTIZE_GRIDS,
    'midi_quantize_mode': workflow.MIDI_QUANTIZE_MODES,
    'reference_mode': ('local', 'netease'),
}
_TEXT = {'score_path': 4096, 'source': 4096, 'lyrics': 65536, 'backing_lyrics': 65536, 'bpm': 24, 'output_directory': 4096,
         'lyrics_lookup': 4096}
_BOOL = {'injection_pitch', 'injection_backing', 'injection_standard_vpr',
         *('injection_' + key for key in workflow.REFERENCE_FLAGS),
         'suppress_shared_notes', 'recognize_lyrics', 'backing_fill_from_lead', 'include_instrumental', 'export_pitch', 'analysis_dereverb', 'advanced_expanded',
         *workflow.REFERENCE_FLAGS, *workflow.REFERENCE_DETAIL_DEFAULTS}
_FORMATS = {'project_formats': PROJECT_FORMATS, 'audio_formats': ('wav', 'flac', 'mp3', 'ogg')}
_FIELDS = {'preparation_mode': 'transcribe', 'score_path': '', 'injection_density': 'editable',
           'injection_pitch': True, 'injection_backing': False, 'injection_standard_vpr': False,
           'injection_strength': .6,
           **{'injection_' + key: key == 'reference_dynamics' for key in workflow.REFERENCE_FLAGS},
           'source': '', 'lyrics': '', 'backing_lyrics': '', 'target': 'midi', 'input_mode': 'local',
           'output_directory': '', 'bpm': '', 'reference_mode': 'local',
           'lyrics_lookup': '', 'advanced_expanded': False}
_PERSIST_OPTION_KEYS = (
    'partition_policy', 'suppress_shared_notes',
    'language', 'recognize_lyrics', 'backing_fill_from_lead', 'zh_lyric_mode', 'yue_lyric_mode', 'ja_lyric_mode',
    'midi_steps', 'midi_quantize_grid', 'midi_quantize_mode', 'midi_quantize_simplicity', 'midi_backend',
    'alignment_engine', 'separation_flow', 'separation_device', 'midi_device',
    'roformer_device', 'dml_adapter', 'cpu_threads', 'bpm', 'project_formats', 'svp_version', 'auto_harmony_mode',
    'audio_formats', 'wav_bit_depth', 'project_export_enabled', 'audio_export_enabled', 'export_pitch', 'analysis_dereverb',
    'include_instrumental', 'subtitles_mode', 'expression_tier', 'dynamics_strength',
    *workflow.REFERENCE_FLAGS, *workflow.REFERENCE_DETAIL_DEFAULTS,
)


def _default_fields():
    return {**deepcopy(workflow.DEFAULT_OPTIONS), **_FIELDS, 'imported_stems': {}}


def _choice_validator(key):
    def _validate(value):
        if isinstance(value, bool) or value not in _CHOICES[key]:
            raise ValueError('选项无效。')
        return value
    return _validate


def _validate_midi_steps(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or value not in _CHOICES['midi_steps']:
        raise ValueError('选项无效。')
    return value


def _text_validator(key):
    def _validate(value):
        if not isinstance(value, str) or len(value) > _TEXT[key]:
            raise ValueError('输入文本过长或格式无效。')
        return value
    return _validate


def _validate_bool(value):
    if type(value) is not bool:
        raise ValueError('开关值无效。')
    return value


def _formats_validator(key):
    def _validate(value):
        if not isinstance(value, list) or any(item not in _FORMATS[key] for item in value):
            raise ValueError('导出格式无效。')
        return [item for item in _FORMATS[key] if item in value]
    return _validate


def _validate_strength(value):
    return workflow.expression_options({'dynamics_strength': value})['dynamics_strength']


def _validate_dml_adapter(value):
    if value != 'auto' and (type(value) is not int or value < 0):
        raise ValueError('DirectML 显卡选择无效。')
    return value


def _validate_cpu_threads(value):
    if type(value) is not int or value < 0:
        raise ValueError(f'CPU 线程数应为自动或 1–{_MAX_CPU_THREADS}。')
    return min(value, _MAX_CPU_THREADS)


_EDIT_FIELD_SPECS = {
    **{key: _choice_validator(key) for key in _CHOICES},
    **{key: _text_validator(key) for key in _TEXT},
    **{key: _validate_bool for key in _BOOL},
    **{key: _formats_validator(key) for key in _FORMATS},
    'midi_steps': _validate_midi_steps,
    'midi_quantize_simplicity': workflow.validate_midi_quantize_simplicity,
    'dynamics_strength': _validate_strength,
    'injection_strength': _validate_strength,
    'dml_adapter': _validate_dml_adapter,
    'cpu_threads': _validate_cpu_threads,
}


def _update_voice_mode(draft, value):
    next_sep = 'duality' if value == 'single' and draft.separator_model == 'duality_karaoke' else draft.separator_model
    if draft.voice_mode == value and draft.separator_model == next_sep:
        return draft
    return replace(draft, voice_mode=value, separator_model=next_sep, revision=draft.revision + 1)


def _update_separator_model(draft, value):
    if value == 'duality_karaoke' and draft.voice_mode == 'single':
        value = 'duality'
    return draft if draft.separator_model == value else replace(draft, separator_model=value, revision=draft.revision + 1)


def _update_roformer_device(draft, value):
    return draft if draft.roformer_device == value else replace(draft, roformer_device=value, revision=draft.revision + 1)


_DRAFT_ATTR_UPDATERS = {
    'voice_mode': _update_voice_mode,
    'separator_model': _update_separator_model,
    'roformer_device': _update_roformer_device,
}


_PREPARATION_PRESET_VERSION = '0.1.0'
_PREPARATION_CAPABILITY = 'preparation.parameters'


def _preset_label(name):
    label = name.strip() if isinstance(name, str) else ''
    if not label or len(label) > 80 or label.startswith('内置') or label == '自定义':
        raise ValueError('请填写 1–80 字的名称，不以“内置”开头。')
    return label


def make_preset_document(draft, name):
    """Build a portable preparation preset without song, lyric or machine data."""
    from vwa.tuning.preset_documents import CONTRACTS, PREPARATION_KEYS, validate_document

    label = _preset_label(name)
    values = effective_preparation_options(draft.preferences())
    options = {key: deepcopy(values[key]) for key in PREPARATION_KEYS}
    if values.get('voice_mode') == 'single' and values.get('single_separator') in ('roformer', 'roformer_onnx', 'duality'):
        options['single_separator'] = values['single_separator']
    if values.get('expression_tier') == 'full_reference' and not all(values.get(k) for k in workflow.REFERENCE_FLAGS):
        for key in workflow.REFERENCE_FLAGS:
            options[key] = bool(values.get(key))
    slots = []
    if options['voice_mode'] == 'import':
        slots.append({'id': 'stems', 'kind': 'separated_stems', 'required': True})
    document = {
        'format': 'vwa.preset',
        'format_version': 1,
        'id': 'user.preparation.' + uuid4().hex,
        'type': 'preparation',
        'version': _PREPARATION_PRESET_VERSION,
        'metadata': {
            'name': label,
            'description': '保存自 Quick 准备页；只包含处理参数和工作流步骤，不包含歌曲、歌词、路径或设备选择。',
        },
        'requires': {
            'preset_api': 1,
            'engine_contract': CONTRACTS['preparation'],
            'capabilities': [_PREPARATION_CAPABILITY],
        },
        'binding_slots': slots,
        'payload': {'graph': graph_for(draft.view['target']), 'options': options},
    }
    return validate_document(document)


def append_preset(library, draft, name):
    """Append one uniquely identified user preset without replacing library rows."""
    document = make_preset_document(draft, name)
    revision = library.snapshot()['revision']
    return library.put_document(document, expected_revision=revision)


def remove_preset(library, identifier, version):
    """Remove one active user-library row while retaining immutable history bytes."""
    revision = library.snapshot()['revision']
    return library.delete(identifier, version, expected_revision=revision)


def apply_preset(draft, payload):
    """Apply preparation choices while retaining the draft's media and device choices."""
    if not isinstance(payload, dict) or not isinstance(payload.get('options'), dict):
        raise ValueError('准备预设参数格式无效。')
    graph = deepcopy(payload.get('graph'))
    if not isinstance(graph, dict):
        raise ValueError('准备预设工作流格式无效。')
    preset_options = deepcopy(payload['options'])
    preset_options.setdefault('wav_bit_depth', 'float32')
    preset_options.setdefault('auto_harmony_mode', 'none')
    preset_options.setdefault('ja_lyric_mode', 'romaji')
    preset_options.setdefault('midi_quantize_simplicity', workflow.DEFAULT_MIDI_QUANTIZE_SIMPLICITY)
    values = {**draft.preferences(), **preset_options, **workflow.expression_options(preset_options)}
    if preset_options.get('voice_mode') == 'single' and 'single_separator' not in preset_options:
        values.pop('single_separator', None)
    return draft.with_options(workflow.validate_options(values), graph)


def preset_catalog(snapshot, legacy_presets):
    """Merge shared-library preparation entries with readable legacy workflow saves."""
    entries = []
    values = snapshot.get('entries', []) if isinstance(snapshot, dict) else []
    for row in values:
        if not isinstance(row, dict) or row.get('type') != 'preparation':
            continue
        identifier = row.get('id')
        version = row.get('version')
        if not isinstance(identifier, str) or not isinstance(version, str):
            continue
        name = row.get('name') if isinstance(row.get('name'), str) else identifier
        entries.append({
            'key': 'library:' + identifier + '@' + version,
            'name': name,
            'preset_name': name,
            'id': identifier,
            'version': version,
            'source': 'library',
            'builtin': bool(row.get('builtin')),
            'removable': not bool(row.get('builtin')),
        })
    known_names = {row['name'] for row in entries}
    legacy = legacy_presets if isinstance(legacy_presets, dict) else {}
    for name, preset in legacy.items():
        if (not isinstance(name, str) or not isinstance(preset, dict)
                or not isinstance(preset.get('graph'), dict)
                or not isinstance(preset.get('options'), dict)):
            continue
        entries.append({
            'key': 'legacy:' + name,
            'name': name + ' · 旧版' if name in known_names else name,
            'preset_name': name,
            'id': '',
            'version': '',
            'source': 'legacy',
            'builtin': False,
            'removable': True,
        })
    return entries


def fallback_preset_catalog(legacy_presets):
    """Keep built-ins and legacy saves available if the shared library is unreadable."""
    entries = []
    for name in workflow.builtins():
        entries.append({
            'key': 'workflow:' + name,
            'name': name,
            'preset_name': name,
            'id': '',
            'version': '',
            'source': 'workflow',
            'builtin': True,
            'removable': False,
        })
    known_names = {row['name'] for row in entries}
    legacy = legacy_presets if isinstance(legacy_presets, dict) else {}
    for name, preset in legacy.items():
        if (not isinstance(name, str) or not isinstance(preset, dict)
                or not isinstance(preset.get('graph'), dict)
                or not isinstance(preset.get('options'), dict)):
            continue
        entries.append({
            'key': 'legacy:' + name,
            'name': name + ' · 旧版' if name in known_names else name,
            'preset_name': name,
            'id': '',
            'version': '',
            'source': 'legacy',
            'builtin': False,
            'removable': True,
        })
    return entries


def graph_for(target):
    if target == 'separation':
        return {'nodes': {'source': [60, 150], 'separation': [295, 150]}, 'edges': [['source', 'separation']]}
    return workflow.default_graph(target == 'subtitles')


@dataclass(frozen=True)
class PreparationDraft:
    music_path: str = ''
    voice_mode: str = 'dual'
    separator_model: str = 'dual'
    roformer_device: str = 'auto'
    revision: int = 0
    fields: dict = field(default_factory=_default_fields)
    lyric_reference: dict | None = None
    recommended_devices: frozenset[str] = frozenset()
    backing_reference: dict | None = None

    @property
    def injecting(self):
        return self.fields['preparation_mode'] == 'inject'

    @property
    def injection_controls(self):
        if not self.injecting:
            return ()
        from vwa.tuning.tuning_sources import reference_controls
        fmt = Path(self.fields['score_path']).suffix.lower()[1:]
        return reference_controls(fmt, vpr_standard=self.fields['injection_standard_vpr'])

    @property
    def injection_timbre(self):
        return any(key != 'dynamics' and self.fields['injection_reference_' + key]
                   for key in self.injection_controls)

    @property
    def view(self):
        return {**deepcopy(self.fields), 'injection_controls': list(self.injection_controls),
                'music_path': self.music_path, 'music_name': Path(self.music_path).name,
                'voice_mode': self.voice_mode, 'separator_model': self.separator_model,
                'roformer_device': self.roformer_device, 'revision': self.revision,
                'reference_title': (self.lyric_reference or {}).get('title', '')}

    def with_options(self, options, graph):
        mode = options['voice_mode']
        single_sep = options.get('single_separator')
        values = {**self.fields, **deepcopy(options)}
        values['target'] = workflow.validate_graph(graph)
        values['bpm'] = str(options['bpm']) if options['bpm'] is not None else ''
        for key in ('project', 'audio'):
            if not options[key + '_export_enabled']:
                values[key + '_formats'] = []
        values['reference_mode'] = self.fields.get('reference_mode', 'local')
        sep = (mode if mode in ('roformer', 'roformer_onnx', 'duality', 'duality_karaoke')
               else (single_sep if mode == 'single' and single_sep in ('roformer', 'roformer_onnx', 'duality') else 'dual'))
        return replace(self, fields=values,
                       voice_mode='dual' if mode in ('roformer', 'roformer_onnx', 'duality', 'duality_karaoke') else mode,
                       separator_model=sep,
                       roformer_device=options['roformer_device'], revision=self.revision + 1,
                       recommended_devices=frozenset())

    def edit(self, name, value):
        validator = _EDIT_FIELD_SPECS.get(name) if isinstance(name, str) else None
        if validator is None:
            raise ValueError('未知的准备选项。')
        value = validator(value)
        attr_updater = _DRAFT_ATTR_UPDATERS.get(name)
        if attr_updater is not None:
            return attr_updater(self, value)
        if self.fields[name] == value:
            return self
        fields = {**self.fields, name: value}
        if name == 'score_path':
            fields['injection_standard_vpr'] = False
        if name == 'export_pitch':
            fields['expression_tier'] = 'pitch_only' if value else 'notes_only'
        if name in workflow.REFERENCE_SELECTIONS:
            if value:
                fields['expression_tier'] = 'full_reference'
            elif fields.get('expression_tier') == 'full_reference' and not any(
                fields.get(key) for key in workflow.REFERENCE_SELECTIONS
            ):
                fields['expression_tier'] = 'pitch_only'
        if name in ('expression_tier', 'export_pitch', *workflow.REFERENCE_SELECTIONS):
            fields.update(workflow.expression_options(fields))
        if name == 'backing_lyrics':
            return replace(self, fields=fields, backing_reference=None, revision=self.revision + 1)
        if name == 'lyrics':
            fields['reference_mode'] = 'local'
            return replace(self, fields=fields, lyric_reference=None, revision=self.revision + 1)
        return replace(self, fields=fields, revision=self.revision + 1)

    def with_export_format(self, field, format_id, selected):
        """Apply one checkbox intent to the current draft's format selection."""
        if field not in _FORMATS or format_id not in _FORMATS[field] or type(selected) is not bool:
            raise ValueError('导出格式无效。')
        values = [value for value in self.fields[field] if value != format_id]
        if selected:
            values.append(format_id)
        return self.edit(field, values)

    def set_stem(self, key, path):
        from vwa.analysis.voice_roles import EXTRA_VOICE_RE
        if key not in _STEMS and not EXTRA_VOICE_RE.fullmatch(str(key)):
            raise ValueError('分轨名称无效。')
        stems = dict(self.fields['imported_stems'])
        if path:
            file = Path(path)
            if not file.is_file():
                raise ValueError('所选分轨文件无法读取。')
            stems[key] = str(file.resolve())
        else:
            stems.pop(key, None)
        if stems == self.fields['imported_stems']:
            return self
        return replace(self, fields={**self.fields, 'imported_stems': stems}, revision=self.revision + 1)

    def apply_lyrics(self, voice, reference, *, display_raw=False):
        name = 'lyrics' if voice == 'lead' else 'backing_lyrics'
        updated = self.edit(name, reference.display_text if display_raw else reference.text_for(self.fields['language']))
        from dataclasses import asdict
        if voice != 'lead':
            return replace(updated, backing_reference=asdict(reference))
        return replace(updated, lyric_reference={**asdict(reference),
                        'title': reference.origin.get('title') or reference.origin.get('name')
                        or reference.origin.get('song_id', '')})

    def preferences(self):
        values = self.view
        values['voice_mode'] = self.separator_model if self.voice_mode == 'dual' else self.voice_mode
        if self.voice_mode == 'single' and self.separator_model in ('roformer', 'roformer_onnx', 'duality'):
            values['single_separator'] = self.separator_model
        else:
            values.pop('single_separator', None)
        values['separation_flow'] = values['separation_flow'] if values['voice_mode'] in ('roformer', 'roformer_onnx') else 'cascade'
        separator = self.separator_model if self.voice_mode in ('single', 'dual') else values['voice_mode']
        if separator in ('roformer_onnx', 'duality', 'duality_karaoke') and values['roformer_device'] == 'cuda':
            values['roformer_device'] = 'auto'
        elif separator == 'roformer' and values['roformer_device'] == 'webgpu':
            values['roformer_device'] = 'auto'
        values['bpm'] = float(values['bpm']) if values['bpm'].strip() else None
        for key in ('project', 'audio'):
            values[key + '_export_enabled'] = bool(values[key + '_formats'])
        return workflow.validate_options(values)


def save_draft_settings(draft):
    """Persist reusable preparation choices in common workspace settings."""
    if changes := draft_settings_changes(draft):
        save_ui_state(changes, effective_data_root(ROOT))


def draft_settings_changes(draft):
    try:
        values = draft.preferences()
    except (TypeError, ValueError, OverflowError):
        # Intermediate text such as a partially typed BPM is allowed in the
        # draft; retain the last valid persisted choices until it becomes valid.
        return {}
    fields = draft.fields
    options = {key: deepcopy(values[key]) for key in _PERSIST_OPTION_KEYS}
    options['target'] = fields['target']
    record = {
        'version': 1,
        'options': options,
        'input_mode': fields['input_mode'],
        'separator_model': draft.separator_model,
        # Per-run output override ("本次单独指定输出目录") must not stick across restarts;
        # the persistent default lives in config.json (Settings -> Storage).
        'output_directory': '',
        'advanced_expanded': bool(fields['advanced_expanded']),
    }
    return {'quick_preparation': record, 'preparation_formats': options.get('project_formats', [])}


def default_separator_model():
    """Prefer installed Duality+KARA2 -> BS-RoFormer ONNX -> legacy PyTorch -> built-in Karaoke 2."""
    try:
        from vwa.preparation import roformer_onnx_component
        if roformer_onnx_component.duality_status().get('ready'):
            return 'duality'
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        pass
    try:
        from vwa.preparation import roformer_onnx_component
        if roformer_onnx_component.status().get('ready'):
            return 'roformer_onnx'
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        pass
    try:
        from vwa.app import optional_components
        if optional_components.status().get('ready'):
            return 'roformer'
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        pass
    return 'dual'


def _separator_model_ready(model):
    if model == 'dual':
        return True
    try:
        if model == 'duality':
            from vwa.preparation import roformer_onnx_component
            return bool(roformer_onnx_component.duality_status().get('ready'))
        if model == 'duality_karaoke':
            from vwa.preparation import roformer_onnx_component
            return bool(roformer_onnx_component.duality_status().get('ready')
                        and roformer_onnx_component.status().get('ready'))
        if model == 'roformer':
            from vwa.app import optional_components
            return bool(optional_components.status().get('ready'))
        if model == 'roformer_onnx':
            from vwa.preparation import roformer_onnx_component
            return bool(roformer_onnx_component.status().get('ready'))
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        return False
    return False


def restore_draft_settings(draft):
    """Restore reusable choices without loading song, lyric, path or account data."""
    state = workspace_state()
    record = state.get('quick_preparation', {})
    if not isinstance(record, dict) or record.get('version') != 1:
        if not state.get('workflow') and not state.get('preparation_formats'):
            return draft.edit('separator_model', default_separator_model()).edit('project_formats', ['svp'])
        return draft
    saved = record.get('options', {})
    if not isinstance(saved, dict):
        return draft
    try:
        options = {key: deepcopy(saved[key]) for key in (*_PERSIST_OPTION_KEYS, 'target') if key in saved}
        # Pre-tier ui-state files persisted legacy export_pitch=False before the
        # 3-tier selector defaulted to 'pitch_only'; migrate unless tier was explicitly saved.
        if 'expression_tier' not in options and not any(options.get(key) for key in workflow.REFERENCE_FLAGS):
            options.pop('export_pitch', None)
        target = options.get('target', 'midi')
        if target not in ('separation', 'midi', 'subtitles'):
            raise ValueError('保存的准备步骤无效。')
        values = {**draft.preferences(), **options, **workflow.expression_options(options)}
        restored = draft.with_options(workflow.validate_options(values), graph_for(target))
        input_mode = record.get('input_mode', 'local')
        if input_mode not in ('local', 'bilibili'):
            raise ValueError('保存的来源模式无效。')
        restored = restored.edit('input_mode', input_mode)
        model = record.get('separator_model')
        if model in _CHOICES['separator_model']:
            restored = restored.edit('separator_model', model if _separator_model_ready(model) else default_separator_model())
        # Always revert per-run output override back to Settings default on startup,
        # clearing any stale path saved by earlier versions or migrations.
        restored = restored.edit('output_directory', '')
        advanced = record.get('advanced_expanded', False)
        if type(advanced) is bool:
            restored = restored.edit('advanced_expanded', advanced)
        return restored
    except (KeyError, TypeError, ValueError):
        return draft


_STEM_AUDIO_EXTS = frozenset({
    '.wav', '.flac', '.mp3', '.m4a', '.aac', '.ogg', '.aif', '.aiff', '.opus',
})


def validate_imported_stems(draft):
    """Require a lead stem audio file and validate each optional/extra stem before creating a job."""
    if draft.voice_mode != 'import':
        return {}
    from vwa.analysis.voice_roles import EXTRA_VOICE_RE, imported_vocal_keys
    labels = {'lead': '主唱', 'backing': '和声', 'instrumental': '伴奏'}
    paths = {}
    values = draft.view['imported_stems']
    extra_keys = [k for k in imported_vocal_keys(values) if k not in _STEMS]
    check_keys = [*_STEMS, *extra_keys]
    if isinstance(values, dict):
        for k, v in values.items():
            if v and k not in check_keys and not EXTRA_VOICE_RE.fullmatch(str(k)):
                raise ValueError('分轨名称无效：' + str(k))
    for key in check_keys:
        raw = values.get(key) if isinstance(values, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            if key == 'lead':
                raise ValueError('请先选择人声干声音频。')
            continue
        label = labels.get(key, f"额外干声 {key.split('_', 1)[1]}" if key.startswith('vocal_') else str(key))
        path = app_path(raw)
        if path.suffix.casefold() not in _STEM_AUDIO_EXTS:
            raise ValueError(label + '分轨格式不受支持，请选择 WAV/FLAC/MP3/M4A/AAC/OGG/AIFF/OPUS 音频文件。')
        try:
            if not path.is_file() or path.stat().st_size == 0:
                raise OSError
        except OSError as error:
            raise ValueError(label + '分轨文件不存在或为空。') from error
        try:
            import soundfile as sf
            info = sf.info(str(path))
            if info.frames <= 0 or info.channels < 1 or info.samplerate <= 0:
                raise ValueError(label + '分轨不是有效的音频文件。')
        except (ImportError, OSError, RuntimeError):
            # Container formats like .m4a/.aac/.opus are decoded via FFmpeg in the separation stage.
            if path.suffix.casefold() == '.wav':
                raise ValueError(label + '分轨不是可读取的完整 WAV 文件。')
        paths[key] = path
    if len(set(paths.values())) != len(paths):
        raise ValueError('请选择不同的分轨文件。')
    return paths


def selected_component_issues(draft):
    """Check optional/selected components using SeparationPlan as the single source of truth."""
    from vwa.preparation.preparation_capabilities import draft_to_capability_request, separation_requirements

    data = draft.view
    issues = []
    req, stages = draft_to_capability_request(draft)
    sep_ids = {r.component_id for r in separation_requirements(req, stages)}
    if 'roformer' in sep_ids:
        from vwa.app import optional_components
        if not optional_components.status()['ready']:
            issues.append('BS-RoFormer 尚未就绪。请安装组件，或改用内置分离。')
    if 'duality_kara2' in sep_ids:
        from vwa.preparation import roformer_onnx_component
        if not roformer_onnx_component.duality_status()['ready']:
            issues.append('Mel-Band RoFormer 三轨尚未就绪。请在模型与组件中安装，或改用内置分离。')
    if 'roformer_onnx' in sep_ids:
        from vwa.preparation import roformer_onnx_component
        if not roformer_onnx_component.status()['ready']:
            if 'duality_kara2' in sep_ids:
                issues.append('双段精修和声还需要 BS-RoFormer ONNX 组件，请在模型与组件中安装。')
            else:
                issues.append('BS-RoFormer ONNX 尚未就绪。请在模型与组件中单独下载，或改用内置分离。')
    needs_world = draft.injection_timbre if draft.injecting else workflow.requires_world(
        {**data, **workflow.expression_options(data)})
    if needs_world:
        from vwa.analysis.expression_component import REPAIR_GUIDANCE, status
        if not status()['ready']:
            issues.append(REPAIR_GUIDANCE)
    if draft.injecting or data['target'] == 'separation' or not data['recognize_lyrics']:
        return issues
    if PROFILES[data['language']].asr_feature == QWEN_FEATURE:
        from vwa.preparation.check_dependencies import QWEN_MISSING_GUIDANCE
        from vwa.app.feature_components import status
        if not status(QWEN_FEATURE)['ready']:
            issues.append(QWEN_MISSING_GUIDANCE)
    from vwa.app.vwa_paths import resolve_component_path
    tifa_dir = resolve_component_path('dependencies/vocal2midi2/' + TIFA_MODEL)
    if not (tifa_dir / 'model.onnx').is_file():
        issues.append('TiFA 模型尚未安装，请在“模型与组件”检查本机文件。')
    kashi_dir = resolve_component_path('dependencies/vocal2midi2/' + KASHI_G2P_MODEL)
    if data['language'] == 'ja' and not all(
            (kashi_dir / name).is_file() for name in ('model.onnx', 'lexicon.txz')):
        issues.append('日语读音模型尚未安装，请在“模型与组件”检查本机文件。')
    return issues


def bilibili_draft_bv(draft):
    from vwa.app.common import extract_bv
    from vwa.preparation.source_contract import reject_unsupported_bilibili_subpage
    data = draft.view
    if data['input_mode'] != 'bilibili':
        raise ValueError('当前准备未选择 B站来源。')
    reject_unsupported_bilibili_subpage(data['source'])
    return extract_bv(data['source'])


def apply_recommendation(draft, changes):
    devices = frozenset(changes.keys() & {'separation_device', 'midi_device', 'roformer_device'})
    for name, value in changes.items():
        draft = draft.edit(name, value)
    if devices != draft.recommended_devices:
        draft = replace(draft, recommended_devices=devices, revision=draft.revision + 1)
    return draft


def configured_hardware(draft, hardware):
    """Use global settings for devices that the current draft has not explicitly selected."""
    threads = hardware.get('cpu_threads', 0)
    if type(threads) is int and threads >= 0:
        draft = draft.edit('cpu_threads', min(threads, _MAX_CPU_THREADS))
    accelerator = hardware.get('gpu_backend', 'auto')
    for name, choices in (('separation_device', ('cpu', 'dml')), ('midi_device', ('cpu', 'dml')),
                          ('roformer_device', ('cpu', 'cuda', 'webgpu'))):
        if accelerator in choices and name not in draft.recommended_devices:
            draft = draft.edit(name, accelerator)
    return draft


def inspect_injection_score(path):
    from vwa.formats.host_capabilities import inspect_project_capabilities
    from vwa.formats.project_io import read_source
    from vwa.formats.svp_curve_codec import DEFAULT_REGISTRY
    from vwa.app.i18n import tr

    score = Path(path)
    fmt = score.suffix.lower()[1:]
    if not path:
        raise ValueError(tr('请先选择要注入原唱的工程。'))
    if fmt not in DEFAULT_REGISTRY.list():
        raise ValueError(tr('无损写入曲线需要 SVP、USTX、ACEP、VPR、VPRX 或 VSQX。MIDI 不含原生曲线，ACEP2 仅支持读取。'))
    if not score.is_file():
        raise ValueError(tr('找不到工程文件，请重新选择。'))
    if fmt == 'acep':
        with score.open('rb') as stream:
            if stream.read(5) == b'ACEP2':
                raise ValueError(tr('此 ACEP2 工程只读，请另存为可写的 ACEP 工程。'))
    snapshot = read_source(score)
    caps = inspect_project_capabilities(snapshot.data, fmt)
    if caps.writable_container is False:
        raise ValueError(tr('此 ACE 工程只读，请另存为可写的 ACEP 工程。'))
    return snapshot, caps.host_variant == 'standard'


def _injection_arguments(draft):
    from vwa.app.i18n import tr
    data = draft.fields
    snapshot, standard = inspect_injection_score(data['score_path'])
    controls = draft.edit('injection_standard_vpr', standard).injection_controls
    options = {key: key.removeprefix('reference_') in controls and data['injection_' + key]
               for key in workflow.REFERENCE_FLAGS}
    options['export_pitch'] = data['injection_pitch']
    if not any(options.values()) or not data['injection_strength']:
        raise ValueError(tr('请选择至少一条曲线并将强度设为大于零。'))
    return dict(score_path=data['score_path'], source_sha256=snapshot.sha256,
                options=options, strength=data['injection_strength'], density=data['injection_density'],
                backing=data['injection_backing'] and draft.voice_mode != 'single'
                and (draft.voice_mode != 'import' or bool(data['imported_stems'].get('backing'))))


def _job_arguments(draft):
    data = draft.view
    injection = _injection_arguments(draft) if draft.injecting else None
    if injection:
        draft = draft.edit('target', 'separation').edit('bpm', '').edit('recognize_lyrics', False)
        data = draft.view
    options = draft.preferences()
    graph = graph_for(data['target'])
    issues = selected_component_issues(draft)
    if issues:
        raise ValueError(' '.join(issues))
    if (options['reference_mode'] == 'netease' and data['target'] != 'separation'
            and options['recognize_lyrics'] and
            (not (draft.lyric_reference or {}).get('origin', {}).get('provider') == 'netease' or not data['lyrics'].strip())):
        # Gracefully fall back to local / ASR mode instead of blocking job creation.
        options['reference_mode'] = 'local'
    execution = workflow.execution_options(options, midi_enabled=data['target'] != 'separation')
    if injection:
        execution.update(injection=injection, audio_formats=['wav'], wav_bit_depth='float32', audio_export_enabled=True,
                         expression_tier='pitch_only', reference_mode='local', analysis_dereverb=False,
                         backing_fill_from_lead=False, midi_quantize_grid='off',
                         midi_quantize_mode=workflow.DEFAULT_MIDI_QUANTIZE_MODE,
                         midi_quantize_simplicity=workflow.DEFAULT_MIDI_QUANTIZE_SIMPLICITY)
    single_sep = 'duality' if draft.separator_model == 'duality_karaoke' else draft.separator_model
    return dict(
        lyrics='' if injection else data['lyrics'], backing_lyrics='' if injection else data['backing_lyrics'],
        **({'single_separator': single_sep}
           if draft.voice_mode == 'single' and single_sep != 'dual' else {}),
        imported_stems=data['imported_stems'] if not injection or draft.voice_mode == 'import' else {},
        parent=data['output_directory'] or None,
        workflow_graph=graph, export_preferences=workflow.export_preferences(options),
        lyric_reference=None if injection else draft.lyric_reference,
        backing_reference=None if injection else draft.backing_reference, **execution,
    )


def create_from_draft(draft, *, reuse_job=''):
    """Compile the draft with the shared preparation policy and task writer."""
    stems = validate_imported_stems(draft)
    from vwa.preparation.pipeline import create_job, reuse_download
    data = draft.view
    arguments = _job_arguments(draft)
    if reuse_job:
        from vwa.state.task_store import known_job
        return reuse_download(known_job(reuse_job), expected_bv=bilibili_draft_bv(draft), **arguments)
    return create_job(data['source'] if data['input_mode'] == 'bilibili' else '',
                      local_music=(draft.music_path or stems.get('lead')) if data['input_mode'] == 'local' or stems else None,
                      remember=False, **arguments)


def reprocess_task(draft, previous):
    """Use a known task's source with the current draft, creating a new job."""
    validate_imported_stems(draft)
    from vwa.preparation.pipeline import reuse_download
    from vwa.state.task_store import known_job
    return reuse_download(known_job(previous), **_job_arguments(draft))


def progress_view(job):
    from vwa.state.progress_state import TITLES, snapshot
    from vwa.app.operation_diagnostics import meter

    data = snapshot(job)
    state = data['status'].get('state', 'ready')
    message = data['event'].get('detail') or TITLES.get(data['current'], '')
    steps = data['status'].get('steps', {})
    stages = [{'key': key, 'label': TITLES.get(key, key), 'state': steps.get(key, {}).get('state', 'pending')}
              for key in data['stages']]
    event = data['event']
    unit = 'bytes' if data['current'] == 'download' else 'items'
    stage_progress = meter(event.get('done'), event.get('total'), unit)
    lyric_notices = []
    if steps.get('midi', {}).get('state') == 'done':
        try:
            midi_report = json.loads((Path(job) / 'midi/report.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            midi_report = {}
        voices = midi_report.get('voices', {'vocals': midi_report}) if isinstance(midi_report, dict) else {}
        if isinstance(voices, dict):
            for voice, report in voices.items():
                if isinstance(report, dict) and report.get('language') == 'en':
                    alignment = report.get('alignment')
                    if isinstance(alignment, dict) and alignment.get('state') in ('unavailable', 'partial'):
                        lyric_notices.append({'voice': voice, 'state': alignment['state'],
                                              'chunks': alignment.get('pitch_only_chunks', 0)})
    injection_receipt = {}
    pronunciation_reviews = 0
    reference_notice = ''
    if steps.get('exports', {}).get('state') == 'done':
        receipt_path = Path(job) / 'injection_receipt.json'
        if receipt_path.is_file():
            try:
                report = json.loads(receipt_path.read_bytes())
                injection_receipt = {
                    'available': report['notes_preserved_exact'] is True,
                    'offset_ms': round(report['global_offset_s'] * 1000),
                    'transpose': report['transpose_semitones'],
                    'octaves': report['octave_shift'] / 12,
                    'phrases': len(report['phrase_alignments']),
                    'pitch_written': report.get('pitch_written', False),
                    **report['capability_negotiation']['summary'],
                }
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
                injection_receipt = {}
        from vwa.formats.project_exports import read_receipts
        vsqx = read_receipts(Path(job)).get('exports/voices.vsqx', {})
        pronunciation_reviews = vsqx.get('english_pronunciation', {}).get('review_count', 0)
        try:
            export_report = json.loads((Path(job) / 'exports/report.json').read_bytes())
            reference_notice = export_report.get('projects', {}).get('reference_notice', '')
        except (OSError, ValueError, AttributeError):
            pass
    return {'state': state, 'job': str(job), 'current': data['current'] or '', 'message': message,
            'completed': data['completed'], 'total': len(stages), 'elapsed': data['elapsed'],
            'stage_progress': stage_progress, 'stages': stages, 'lyric_notices': lyric_notices,
            'injection_receipt': injection_receipt,
            'vsqx_pronunciation_reviews': pronunciation_reviews, 'reference_notice': reference_notice}


def recovery_view(job):
    from vwa.app.error_recovery import failure

    detail = failure(job)
    return {'message': detail['raw'][:1600], 'recovery_title': detail['title'], 'recovery_action': detail['action'],
            'recovery_message': detail['message']}


def read_log_tail(path, size=16384):
    """Read recent diagnostics without loading or watching the entire log."""
    with Path(native_path(path)).open('rb') as stream:
        end = stream.seek(0, 2)
        stream.seek(max(0, end - size))
        data = stream.read(size)
    if end > size and b'\n' in data:
        data = data.split(b'\n', 1)[1]
    return data.decode('utf-8', errors='replace').replace('\x00', '')


def run_process(job, *, stop=None, pause=None, on_progress=None, on_line=None, retry_cpu=False,
                cancel_grace_seconds=None, is_closing=None):
    """Run the established pipeline in a child, with cancel/pause flags unique to it."""
    from vwa.app.process_control import assign_process_job, is_app_closing, terminate_tree

    job = app_path(job)
    token = uuid4().hex if (stop is not None or pause is not None) else None
    marker = Path(native_path(job / f'.cancel-{token}.flag')) if token else None
    pause_marker = Path(native_path(job / f'.pause-{token}.flag')) if token else None
    argv = [load_config()['python'], '-B', '-u', str(ROOT / 'src/vwa/preparation/pipeline.py'), '--job', str(job)]
    if token:
        argv.extend(('--cancel-token', token))
    if retry_cpu:
        argv.append('--retry-cpu')
    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    env.pop('VWA_RUN_CANCEL_TOKEN', None)
    path = Path(native_path(job / 'pipeline.log'))
    requested = False
    pause_sent = False
    cancel_deadline = None
    last_read = 0.
    try:
        if marker is not None and stop is not None and stop.is_set():
            marker.touch()
            requested = True
            grace = (float(cancel_grace_seconds) if cancel_grace_seconds is not None
                     else 1.5 if (bool(is_closing() if callable(is_closing) else is_closing) or is_app_closing())
                     else 3.0)
            cancel_deadline = monotonic() + max(0.0, grace)
        elif pause_marker is not None and pause is not None and pause.is_set():
            pause_marker.touch()
            pause_sent = True
        with path.open('ab', buffering=0) as log:
            offset = log.tell()
            with path.open('rb') as reader:
                reader.seek(offset)
                process = subprocess.Popen(argv, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env,
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                assign_process_job(process)
                try:
                    while True:
                        if on_line:
                            for line in reader.readlines(65536):
                                on_line(line.decode('utf-8', errors='replace').rstrip())
                        now = monotonic()
                        if on_progress and now - last_read >= .20:
                            try:
                                value = progress_view(job)
                            except (OSError, TypeError, ValueError):
                                value = None
                            if value is not None and value['state'] == 'running':
                                on_progress(value)
                            last_read = now
                        try:
                            code = process.wait(timeout=.10)
                        except subprocess.TimeoutExpired:
                            if stop is not None and stop.is_set():
                                if not requested and marker is not None:
                                    marker.touch()
                                    requested = True
                                if cancel_deadline is None:
                                    grace = (float(cancel_grace_seconds) if cancel_grace_seconds is not None
                                             else 1.5 if (bool(is_closing() if callable(is_closing) else is_closing)
                                                          or is_app_closing())
                                             else 3.0)
                                    cancel_deadline = monotonic() + max(0.0, grace)
                                if monotonic() >= cancel_deadline:
                                    terminate_tree(process)
                                    try:
                                        return process.wait(timeout=2.0)
                                    except subprocess.TimeoutExpired:
                                        return 1
                            if pause is not None and pause.is_set() and not pause_sent and pause_marker is not None:
                                pause_marker.touch()
                                pause_sent = True
                            continue
                        if on_line:
                            for line in reader:
                                on_line(line.decode('utf-8', errors='replace').rstrip())
                        return code
                finally:
                    if process.poll() is None:
                        terminate_tree(process)
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            pass
    finally:
        if marker is not None:
            marker.unlink(missing_ok=True)
        if pause_marker is not None:
            pause_marker.unlink(missing_ok=True)
