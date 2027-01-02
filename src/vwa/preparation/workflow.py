"""Small validated workflow graphs and private, portable processing presets."""
import copy
import math
from vwa.app.common import ROOT, effective_data_root, workspace_state, load_config
from vwa.state.ui_state import save_ui_state
from vwa.preparation.preparation_languages import (
    DEFAULT_ALIGNMENT_ENGINE, DEFAULT_MIDI_BACKEND, LANGUAGES, effective_preparation_options,
)
from vwa.preparation.separation_artifacts import DEFAULT_PARTITION_POLICY, PARTITION_POLICIES, resolve_suppress_shared_notes
from vwa.tuning import style_catalog
from vwa.tuning.harmony_generator import AUTO_HARMONY_MODES
from vwa.tuning.tuning_expression_helpers import REFERENCE_DETAIL_DEFAULTS, REFERENCE_DETAIL_FLAGS, reference_detail_options
from vwa.formats.music_timing import (
    DEFAULT_MIDI_QUANTIZE_MODE,
    DEFAULT_MIDI_QUANTIZE_SIMPLICITY,
    MIDI_QUANTIZE_GRIDS,
    MIDI_QUANTIZE_MODES,
    MIDI_QUANTIZE_STEP_TICKS as MIDI_QUANTIZE_STEP_TICKS,
    normalize_midi_quantize_mode,
    resolve_midi_quantization as resolve_midi_quantization,
    validate_midi_quantize_simplicity,
)
from vwa.preparation.workflow_graph import default_graph, validate_graph

EXPRESSION_TIERS = ('notes_only', 'pitch_only', 'full_reference')
WAV_BIT_DEPTHS = ('float32', 'pcm24', 'pcm16')
SVP_VERSIONS = ('sv1_compat', 'sv2_native')
DEFAULT_SVP_VERSION = 'sv1_compat'
REFERENCE_FLAGS = (
    'reference_dynamics', 'reference_tension', 'reference_breathiness', 'reference_voicing',
    'reference_falsetto',
)
REFERENCE_SELECTIONS = (*REFERENCE_FLAGS, *REFERENCE_DETAIL_FLAGS)


def expression_options(options):
    """Resolve the preparation tier and its derived export options."""
    tier = options.get('expression_tier')
    pitch = options.get('export_pitch', True)
    flags = {key: options.get(key, False) for key in REFERENCE_FLAGS}
    details = reference_detail_options(options)
    detail_selected = any(details[key] for key in REFERENCE_DETAIL_FLAGS)
    if type(pitch) is not bool or any(type(flag) is not bool for flag in flags.values()):
        raise ValueError('工程导出参数无效。')
    if tier is None:
        tier = 'full_reference' if any(flags.values()) or detail_selected else 'pitch_only' if pitch else 'notes_only'
    if tier not in EXPRESSION_TIERS:
        raise ValueError('选项无效。')
    strength = options.get('dynamics_strength', .6)
    if (isinstance(strength, bool) or not isinstance(strength, (int, float))
            or not math.isfinite(strength) or not 0 <= strength <= 1):
        raise ValueError('参考强度必须是 0 到 1 之间的有限数值。')
    if tier != 'full_reference':
        resolved_flags = dict.fromkeys(REFERENCE_FLAGS, False)
    elif any(flags.values()) or (detail_selected and (
            options.get('expression_tier') is None or any(key in options for key in REFERENCE_FLAGS))):
        # Explicitly unchecked curves stay off. A tier-only request still gets its full defaults.
        resolved_flags = flags
    else:
        resolved_flags = dict.fromkeys(REFERENCE_FLAGS, True)
    return {'expression_tier': tier, 'export_pitch': tier != 'notes_only',
            'dynamics_strength': float(strength),
            **details,
            **resolved_flags}


def requires_world(options):
    if options.get('target') == 'separation' or not options.get('project_formats'):
        return False
    resolved = expression_options(options)
    return any(resolved[key] for key in REFERENCE_FLAGS) or resolved['reference_mouth_opening']


DEFAULT_OPTIONS = {'language': 'zh', 'recognize_lyrics': True, 'zh_lyric_mode': 'hanzi', 'yue_lyric_mode': 'hanzi',
                   'ja_lyric_mode': 'romaji',
                   'backing_fill_from_lead': False,
                   'midi_quantize_grid': 'off', 'midi_quantize_mode': DEFAULT_MIDI_QUANTIZE_MODE,
                   'midi_quantize_simplicity': DEFAULT_MIDI_QUANTIZE_SIMPLICITY,
                   'voice_mode': 'dual', 'midi_steps': 8, 'bpm':None, 'roformer_device': 'auto', 'separation_flow':'cascade',
                   'analysis_dereverb': True, 'partition_policy': DEFAULT_PARTITION_POLICY, 'suppress_shared_notes': True,
                   'separation_device': 'dml', 'midi_device': 'dml', 'midi_backend':DEFAULT_MIDI_BACKEND,
                   'alignment_engine':DEFAULT_ALIGNMENT_ENGINE,'project_formats':['svp'],
                   'svp_version': DEFAULT_SVP_VERSION, 'auto_harmony_mode': 'none',
                   'wav_bit_depth':'float32','audio_formats':['wav'],'project_export_enabled':True,'audio_export_enabled':True,
                   'expression_tier':'pitch_only','export_pitch':True,'include_instrumental':True,'expression_density':'editable',
                   'performance_style':style_catalog.DEFAULT_STYLE_ID,'style_strength':.6,'style_scope':'lead','style_pitch':False,'style_detail':None,
                   'style_technique':style_catalog.DEFAULT_TECHNIQUE_ID,'technique_strength':.6,'technique_pitch':True,
                   'reference_dynamics':False,'dynamics_strength':.6,
                   'reference_tension':False,'reference_breathiness':False,'reference_voicing':False,
                   'reference_falsetto':False,
                   'reference_mode':'local','subtitles_mode':'midi','dml_adapter':'auto','cpu_threads':0,
                   **REFERENCE_DETAIL_DEFAULTS}
EXPORT_PREFERENCE_KEYS = ('project_export_enabled', 'audio_export_enabled', 'project_formats', 'audio_formats',
                          'svp_version', 'wav_bit_depth', 'auto_harmony_mode',
                          'expression_tier', 'export_pitch', 'include_instrumental', 'reference_dynamics', 'reference_tension',
                          'reference_breathiness', 'reference_voicing', 'reference_falsetto', 'dynamics_strength', 'expression_density',
                          'performance_style', 'style_strength', 'style_scope','style_pitch','style_detail',
                          'style_technique','technique_strength','technique_pitch', *REFERENCE_DETAIL_DEFAULTS)


def validate_options(options):
    from vwa.tuning.style_presets import PRESETS,detail_settings,technique_settings
    if not isinstance(options, dict):
        raise ValueError('预设参数格式无效。')
    result = effective_preparation_options({key: options.get(key, value) for key, value in DEFAULT_OPTIONS.items()})
    result.update(expression_options(options))
    # Legacy presets encode disabled exports only as an empty format list.
    for kind in ('project', 'audio'):
        key = kind + '_export_enabled'
        if key not in options:
            result[key] = bool(result[kind + '_formats'])
        if type(result[key]) is not bool:
            raise ValueError('导出开关必须为开启或关闭。')
    result['midi_quantize_mode'] = normalize_midi_quantize_mode(
        result.get('midi_quantize_mode'), default=DEFAULT_MIDI_QUANTIZE_MODE, allow_legacy=True,
    )
    result['midi_quantize_simplicity'] = validate_midi_quantize_simplicity(result.get('midi_quantize_simplicity'))
    choices = {'language': LANGUAGES, 'voice_mode': ('dual', 'single', 'import', 'roformer', 'roformer_onnx', 'duality', 'duality_karaoke'),
               'zh_lyric_mode': ('hanzi', 'pinyin'), 'yue_lyric_mode': ('hanzi', 'jyutping'),
               'ja_lyric_mode': ('romaji', 'kana'), 'midi_steps': (8, 16, 32),
               'roformer_device': ('auto', 'cpu', 'cuda', 'webgpu'),
               'separation_device': ('cpu', 'dml'), 'midi_device': ('cpu', 'dml')}
    choices.update(partition_policy=PARTITION_POLICIES)
    if type(result['suppress_shared_notes']) is not bool:
        raise ValueError('Invalid shared-note suppression flag')
    choices.update(reference_mode=('local','netease'),subtitles_mode=('midi','netease'))
    choices.update(separation_flow=('cascade','independent'),
                   svp_version=SVP_VERSIONS, wav_bit_depth=WAV_BIT_DEPTHS, auto_harmony_mode=AUTO_HARMONY_MODES,
                   midi_quantize_grid=MIDI_QUANTIZE_GRIDS, midi_quantize_mode=MIDI_QUANTIZE_MODES,
                   performance_style=tuple(PRESETS),
                   style_scope=('lead','all_vocals'))
    if any(result[key] not in values for key, values in choices.items()) or type(result['recognize_lyrics']) is not bool or type(result['analysis_dereverb']) is not bool or type(result['backing_fill_from_lead']) is not bool:
        raise ValueError('预设中的语言、模型或设备参数无效。')
    single_sep = options.get('single_separator')
    if single_sep is not None:
        if single_sep not in ('dual', 'roformer', 'roformer_onnx', 'duality'):
            raise ValueError('单轨分离模型参数无效。')
        if single_sep != 'dual':
            result['single_separator'] = single_sep
    strength = result['style_strength']
    if isinstance(strength, bool) or not isinstance(strength, (int, float)) or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise ValueError('风格强度必须是 0 到 1 之间的有限数值。')
    result['style_strength'] = float(strength)
    result['style_detail'] = detail_settings(result['style_detail'])
    result.update(technique_settings(result))
    if type(result['style_pitch']) is not bool:raise ValueError('风格音高开关必须为布尔值。')
    from vwa.formats.project_io import validate_export_options
    validate_export_options(result['project_formats'],result['audio_formats'])
    from vwa.formats.music_timing import validate_bpm
    result['bpm'] = validate_bpm(result['bpm'])
    if type(result['export_pitch']) is not bool or type(result['include_instrumental']) is not bool:
        raise ValueError('工程导出参数无效。')
    from vwa.tuning.vocal_expression import expression_settings
    expression_settings(result)
    from vwa.tuning.tuning_expression_helpers import density_settings
    result['expression_density'] = density_settings(options)
    from vwa.app.runtime_devices import validate
    validate(result['dml_adapter'], result['cpu_threads'])
    return result


def execution_options(preferences, *, midi_enabled=True):
    """Compile selected preferences without discarding inactive UI choices."""
    result = effective_preparation_options(copy.deepcopy(validate_options(preferences)))
    result['project_export_enabled'] &= bool(midi_enabled)
    if not result['project_export_enabled']:
        result['project_formats'] = []
    if not result['audio_export_enabled']:
        result['audio_formats'] = []
    result['prepare_only'] = True
    result['style_pitch'] = False
    result['performance_style'] = style_catalog.DEFAULT_STYLE_ID
    result['expression_density'] = 'original'
    # These belong to the independent tuning transaction. Preparation's public
    # create_job API keeps its existing signature; export_preferences stores
    # the user's technique choices separately for later tuning.
    for key in ('style_technique','technique_strength','technique_pitch','single_separator'):result.pop(key,None)
    return result


def export_preferences(preferences):
    values = validate_options(preferences)
    return {key: copy.deepcopy(values[key]) for key in EXPORT_PREFERENCE_KEYS}


def request_options(request):
    """Restore a task's saved choices; old tasks retain their effective settings."""
    values = {key: request[key] for key in DEFAULT_OPTIONS if key in request}
    from vwa.tuning.tuning_expression_helpers import density_settings
    values['expression_density'] = density_settings(request)
    values['suppress_shared_notes'] = resolve_suppress_shared_notes(request)
    tools = request.get('tools', {})
    if not isinstance(tools, dict):
        raise ValueError('任务中的工具设置格式无效。')
    values.update({key: tools[key] for key in (
        'separation_device', 'midi_device', 'dml_adapter', 'cpu_threads') if key in tools})
    saved = request.get('export_preferences', {})
    if not isinstance(saved, dict):
        raise ValueError('任务中的导出偏好格式无效。')
    values.update({key: saved[key] for key in EXPORT_PREFERENCE_KEYS if key in saved})
    if 'expression_tier' not in saved and (saved.keys() & {'export_pitch', *REFERENCE_FLAGS}):
        values.update(expression_options(saved))
    return validate_options(values)


def builtins():
    return {'内置 · 中文双轨': {'graph': default_graph(), 'options': dict(DEFAULT_OPTIONS)},
            '内置 · 日语双轨': {'graph': default_graph(), 'options': dict(DEFAULT_OPTIONS, language='ja')},
            '内置 · 仅分离音频': {'graph': {'nodes': {'source': [60, 150], 'separation': [310, 150]},
                                 'edges': [['source', 'separation']]}, 'options': dict(DEFAULT_OPTIONS)},
            '内置 · MIDI 与字幕': {'graph': default_graph(True), 'options': dict(DEFAULT_OPTIONS)}}


def read_state():
    state = workspace_state().get('workflow', {})
    if not isinstance(state, dict):
        state = {}
    graph = copy.deepcopy(state.get('graph', default_graph()))
    try:
        validate_graph(graph)
        config = load_config(False)
        options = validate_options(state.get('options', {**DEFAULT_OPTIONS, **config,
            'alignment_engine': DEFAULT_ALIGNMENT_ENGINE if config.get('alignment_engine') == 'auto'
                                else config.get('alignment_engine', DEFAULT_ALIGNMENT_ENGINE)}))
    except (ValueError, TypeError):
        graph, options = default_graph(), dict(DEFAULT_OPTIONS)
    presets = {}
    for name, preset in state.get('presets', {}).items() if isinstance(state.get('presets', {}), dict) else []:
        try:
            if not isinstance(name, str) or not name.strip() or len(name) > 80 or name.startswith('内置'):
                continue
            validate_graph(preset['graph'])
            presets[name] = {'graph': preset['graph'], 'options': validate_options(preset['options'])}
        except (ValueError, KeyError, TypeError):
            continue
    return {'graph': graph, 'options': options, 'presets': presets, 'preset': state.get('preset', '自定义')}


def save_state(graph, options, presets, name='自定义'):
    validate_graph(graph)
    workflow = {'graph': copy.deepcopy(graph), 'options': validate_options(options),
                         'presets': copy.deepcopy(presets), 'preset': name}
    save_ui_state({'workflow': workflow}, effective_data_root(ROOT))
