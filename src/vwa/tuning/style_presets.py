"""User-selected experimental singing styles over an independent SVP copy.

Recipes are hand-designed audition drafts, not learned coefficients, target-bank
calibration or lyric emotion predictions. Four expression channels may change;
optional structural pitch gestures are recorded separately. Score and bank stay.
"""
from __future__ import annotations

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import bisect
import copy
import hashlib
import json
import math
from pathlib import Path
import sys

# This module is also a standalone CLI in the packaged flat layout. Embedded
# Python builds do not add the script directory automatically, so add it before
# importing the adjacent pure expression boundary.
from vwa.tuning.tuning_expression_helpers import STYLE_CONTROL_NAMES, control_limits
from vwa.tuning import style_catalog as style_registry
from vwa.tuning.preset_documents import recipe_settings
from vwa.tuning.style_patch import recipe_reference
from vwa.tuning.style_helpers import (
    DETAIL_DEFAULTS as DETAIL_DEFAULTS, PHRASE_GAP, _curve, _note_spans, _phrases, _range_gate,
    detail_settings, time_range_settings,
)


def canonical_kind(value):
    return 'vwa.' + value[5:] if isinstance(value, str) and value.startswith('bvwa.') else value


VERSION = 7
# Execution recipes stay here. Metadata is projected from the pure catalogue so
# GUI/MCP/draft/workflow consumers do not maintain parallel copies.
_PRESET_RECIPES = {
    'none': {'controls': {}},
    'gentle': {
        'note_envelope': {'onset': .14, 'release': .22,
                          'sustain_arc': {'loudness': .65, 'tension': .04, 'breathiness': -.015}},
        'controls': {'loudness': (-3.2, -.8, -2.4), 'tension': (-.36, -.10, -.26),
                     'breathiness': (.20, .03, .20), 'voicing': (-.04, 0., -.08)}},
    'sad': {
        'note_envelope': {'onset': .19, 'release': .30,
                          'sustain_arc': {'loudness': -.75, 'tension': -.06, 'breathiness': .035}},
        'controls': {'loudness': (-.8, -.15, -3.0), 'tension': (-.06, -.03, -.25),
                     'breathiness': (.04, 0., .18), 'voicing': (-.015, 0., -.08)}},
    'bold': {
        # The bounded phrase arc is a manual audition shape over eligible
        # singing notes. The XStudio same-score pop/opera F0/energy comparison
        # neither labels happiness nor supplies a conversion from energy to dB.
        'phrase_envelope': {
            'loudness': {'opening': .32, 'body': .55, 'closing': .08},
            'tension': {'opening': .025, 'body': .040, 'closing': .005},
            'breathiness': {'opening': -.018, 'body': -.028, 'closing': -.004}},
        'note_envelope': {'onset': .045, 'release': .075,
                          'sustain_arc': {'loudness': .28, 'tension': .018, 'breathiness': -.010}},
        'controls': {'loudness': (3.0, 1.15, .52), 'tension': (.30, .16, .045),
                     'breathiness': (-.105, -.045, -.005)}},
    # A separate technique layer; authored modulation is retained and flat
    # long notes may receive an additional experimental pitch ornament.
    'chinese_opera': {
        # Phrase dynamics are independent of the X Studio energy scale: its
        # captured energy is uncalibrated, not a SynthV loudness or tension.
        'phrase_envelope': {
            'loudness': {'opening': .24, 'body': .62, 'closing': -.18},
            'tension': {'opening': .045, 'body': .11, 'closing': -.025},
            'breathiness': {'opening': -.012, 'body': -.035, 'closing': .012}},
        'note_envelope': {'onset': .14, 'release': .26,
                          'sustain_arc': {'loudness': 1.35, 'tension': .16, 'breathiness': -.025}},
        'controls': {'loudness': (1.4, .9, -.9), 'tension': (.23, .28, -.04),
                     'breathiness': (-.10, -.08, .04)}},
    # Stored task/CLI IDs retain their original recipes. Only canonical IDs are
    # offered for new selections; loading an old UI choice is explicit.
    'soft_ballad': {'controls': {
        'loudness': (-.8, .5, -1.5), 'tension': (-.18, -.08, -.18),
        'breathiness': (.06, .02, .12), 'voicing': (0., 0., -.06)}},
    'intimate_narration': {'controls': {
        'loudness': (-2.5, -2., -4.), 'tension': (-.40, -.28, -.40),
        'breathiness': (.28, .14, .34), 'voicing': (-.10, -.05, -.20)}},
    'power_pop': {'controls': {
        'loudness': (2.5, 1.8, .5), 'tension': (.30, .20, .10),
        'breathiness': (-.10, -.06, -.02)}},
    'melancholy': {'controls': {
        'loudness': (-1.2, -.4, -1.8), 'tension': (-.16, -.06, -.20),
        'breathiness': (.08, .02, .14), 'voicing': (0., 0., -.06)}},
    'bright_joy': {'controls': {
        'loudness': (.9, .6, .2), 'tension': (.12, .14, .04),
        'breathiness': (-.06, -.03, -.02)}},
    'fragile_tender': {'controls': {
        'loudness': (-1.8, -.7, -2.4), 'tension': (-.18, -.04, -.26),
        'breathiness': (.18, .06, .28), 'voicing': (0., -.02, -.14)}},
}
PRESETS = {}
for _preset_id, _recipe in _PRESET_RECIPES.items():
    _definition = copy.deepcopy(_recipe)
    _definition.update(style_registry.recipe_metadata(_preset_id))
    PRESETS[_preset_id] = _definition
del _preset_id, _recipe, _definition
# The legacy-compatible projection owns only bounds and neutral values; the
# shared expression boundary owns their source values and ordering.
CONTROLS = control_limits(STYLE_CONTROL_NAMES)
PRESET_MERGES = style_registry.STYLE_MERGES
MAX_POINTS = 2_000_000
LONG_NOTE_SECONDS = .65
STYLE_GRID = .02
def visible_presets():
    return style_registry.VISIBLE_STYLES


def merged_preset(preset):
    return style_registry.merged_style(preset)


def technique_settings(options):
    """Independent manual ornament layer; old settings default to no technique."""
    if not isinstance(options,dict):raise ValueError('唱腔设置必须为对象。')
    technique=options.get('style_technique',style_registry.DEFAULT_TECHNIQUE_ID)
    strength=options.get('technique_strength',.6)
    pitch=options.get('technique_pitch',True)
    if not style_registry.is_technique(technique):
        raise ValueError('唱腔预设无效。')
    if type(strength) not in (int,float) or not math.isfinite(strength) or not 0<=strength<=1:
        raise ValueError('唱腔强度应为 0–100%。')
    if type(pitch) is not bool:raise ValueError('唱腔音高开关必须为布尔值。')
    return {'style_technique':technique,'technique_strength':float(strength),'technique_pitch':pitch}


def region_settings(value=None):
    """Normalize legacy global regions or explicit regions on individual tracks."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError('风格时间片段必须为列表。')
    if len(value) > 128:
        raise ValueError('风格时间片段过多。')
    regions = []
    scope = None
    for row in value:
        if (not isinstance(row, dict) or set(row)-{'start','end','preset','strength','detail','pitch',
                'technique','technique_strength','technique_pitch','track_index','style_recipe',
                'source','base','adherence','pitch_amount','dynamics','transition_ms'}):
            raise ValueError('风格时间片段格式无效。')
        scoped = 'track_index' in row
        if scope is not None and scope != scoped:
            raise ValueError('请先把旧的全轨片段展开到各轨。')
        scope = scoped
        if scoped and (type(row['track_index']) is not int or row['track_index'] < 0):
            raise ValueError('风格片段的轨道索引无效。')
        technique=technique_settings({'style_technique':row.get('technique',style_registry.DEFAULT_TECHNIQUE_ID),
            'technique_strength':row.get('technique_strength',.6),'technique_pitch':row.get('technique_pitch',True)})
        phrase = {}
        if 'source' in row:
            if row['source'] not in ('reference', 'style', 'blend') or type(row.get('base', False)) is not bool:
                raise ValueError('Invalid phrase source')
            phrase.update(source=row['source'], base=row.get('base', False))
            for key in ('adherence', 'pitch_amount', 'dynamics', 'transition_ms'):
                value = row.get(key, 100 if key == 'transition_ms' else 1.)
                if type(value) not in (int, float) or not 0 <= value <= (500 if key == 'transition_ms' else 1):
                    raise ValueError('Invalid phrase parameter')
                phrase[key] = value
        elif row.keys() & {'base','adherence','pitch_amount','dynamics','transition_ms'}:
            raise ValueError('Missing phrase source')
        recipe = row.get('style_recipe')
        if not style_registry.is_visible_style(row.get('preset')) or (
                row.get('preset')==style_registry.DEFAULT_STYLE_ID
                and technique['style_technique']==style_registry.DEFAULT_TECHNIQUE_ID and recipe is None
                and phrase.get('source') != 'reference'):
            raise ValueError('风格时间片段格式无效。')
        start, end = time_range_settings((row.get('start'), row.get('end')))
        preset = row['preset']
        strength = settings({'performance_style':preset,'style_strength':row.get('strength',.6),
                             'style_pitch':row.get('pitch',pitch_default(preset))})[1]
        item={'start':start,'end':end,'preset':preset,'strength':strength,
                        'detail':detail_settings(row.get('detail')),
                        'pitch':row.get('pitch',pitch_default(preset))}
        if recipe is not None:
            item['style_recipe'] = recipe_settings(recipe, preset, item['pitch'])
        if scoped:
            item['track_index'] = row['track_index']
        if technique['style_technique']!=style_registry.DEFAULT_TECHNIQUE_ID:
            item.update(technique=technique['style_technique'],technique_strength=technique['technique_strength'],
                        technique_pitch=technique['technique_pitch'])
        item.update(phrase)
        regions.append(item)
    regions.sort(key=lambda r:(r.get('track_index', -1),r['start'],r['end']))
    for a, b in zip(regions, regions[1:]):
        if a.get('track_index') == b.get('track_index') and b['start'] < a['end']:
            raise ValueError('同一演唱轨上的风格时间片段不能重叠。' if scope else '风格时间片段不能重叠。')
    return regions


def pitch_default(preset):
    """New cards recommend pitch; stored legacy IDs retain their old default."""
    return style_registry.style_pitch_default(preset)


def preset_description(preset):
    return style_registry.style_description(preset)


def settings(options):
    from vwa.tuning.style_pitch import enabled
    enabled(options)
    detail_settings(options.get('style_detail'))
    preset = options.get('performance_style', style_registry.DEFAULT_STYLE_ID)
    strength = options.get('style_strength', .6)
    scope = options.get('style_scope', 'lead')
    if not isinstance(preset, str) or preset not in PRESETS:
        raise ValueError('演唱风格预设无效。')
    if type(strength) not in (int, float) or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise ValueError('演唱风格强度应为 0–100%。')
    if scope not in ('lead', 'all_vocals'):
        raise ValueError('风格作用声部无效。')
    return preset, float(strength), scope


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _protected(project, changed):
    data = copy.deepcopy(project)
    for index, name in changed:
        parameters = data['tracks'][index]['mainGroup'].get('parameters')
        if isinstance(parameters, dict):
            parameters.pop(name, None)
            if not parameters:
                # Missing and an empty parameter map have the same protected
                # content only here; all unknown channel entries are retained.
                data['tracks'][index]['mainGroup'].pop('parameters', None)
    return _canonical(data)


def track_indices_for(project, scope='lead'):
    settings({'style_scope': scope})
    tracks = project.get('tracks')
    if not isinstance(tracks, list):
        raise ValueError('SVP 轨道列表无效。')
    vocals = [i for i,t in enumerate(tracks) if isinstance(t,dict)
              and not t.get('mainRef',{}).get('isInstrumental')]
    if scope == 'all_vocals':
        return vocals
    named = [i for i in vocals if tracks[i].get('name') in ('Vocals','Lead Vocal')]
    return named or vocals[:1]


def _weights(times, phrases, definition):
    import numpy as np
    weights=np.zeros(len(times),dtype=float)
    for a,b in phrases:
        first,last=np.searchsorted(times,[a,b],side='left')
        if last<=first:continue
        duration=b-a;t=times[first:last]-a
        onset=min(.16,duration*.25);release=min(.24,duration*.30)
        # Local accent -> voiced core -> release, with smooth edge guards.
        values=np.interp(t,[0.,onset,max(onset,duration-release),duration],definition)
        edge=min(.04,duration*.15)
        gate=np.minimum(np.clip(t/edge,0,1),np.clip((duration-t)/edge,0,1))
        gate=gate*gate*(3-2*gate)
        weights[first:last]=values*gate
    return weights


def _phrase_weights(times, phrase, channel, recipe, detail):
    """Return a bounded opening/body/closing arc over one complete phrase."""
    import numpy as np
    values = recipe.get(channel)
    if not values:
        return np.zeros(len(times), dtype=float)
    a, b = phrase
    duration = b-a
    opening = min(.18, duration*.22)
    closing = min(.24, duration*.28)
    anchors = [0., opening, max(opening, duration-closing), duration]
    shape = [values['opening']*detail['onset'], values['body']*detail['sustain'],
             values['body']*detail['sustain'], values['closing']*detail['release']]
    return np.interp(times-a, anchors, shape)


def _note_weights(times, spans, phrases, values, recipe, phrase_recipe, detail, channel):
    """Blend guarded note phases with an optional phrase-phase arc."""
    import numpy as np
    weights = np.zeros(len(times), dtype=float)
    smooth = lambda x: (lambda u: u*u*(3-2*u))(np.clip(x, 0., 1.))
    phrase_recipe = phrase_recipe or {}
    phrase_starts = [a for a, _ in phrases]
    for a, b in spans:
        first, last = np.searchsorted(times, [a, b], side='left')
        if first == last:
            continue
        duration = b-a
        t = times[first:last]-a
        onset = min(recipe['onset'], duration*.28)
        release = min(recipe['release'], duration*.30)
        entry = 1-smooth(t/onset)
        ending = smooth((t-(duration-release))/release)
        core = 1-entry-ending
        local = (values[0]*detail['onset']*entry + values[1]*detail['sustain']*core
                 + values[2]*detail['release']*ending)
        arc = recipe['sustain_arc'].get(channel, 0.)
        if duration + 1e-9 >= LONG_NOTE_SECONDS and arc:
            u = np.clip((t-onset)/(duration-onset-release), 0., 1.)
            local += arc*detail['sustain']*np.sin(np.pi*u)**2
        if phrase_recipe.get(channel) and phrases:
            phrase_index = bisect.bisect_right(phrase_starts, a+1e-9)-1
            if phrase_index >= 0:
                phrase = phrases[phrase_index]
                if phrase[0]-1e-9 <= a and b <= phrase[1]+1e-9:
                    local += _phrase_weights(times[first:last], phrase, channel, phrase_recipe, detail)
        edge = min(.025, duration*.1)
        weights[first:last] = local*smooth(t/edge)*smooth((duration-t)/edge)
    return weights


def _recipe_weights(times, spans, points, detail):
    import numpy as np

    weights = np.zeros(len(times))
    phases, values = np.asarray(points).T
    for start, end in spans:
        first, last = np.searchsorted(times, (start, end))
        local = times[first:last] - start
        duration = end - start
        phase = local / duration
        edge = min(.025, duration * .1)
        gate = np.clip(np.minimum(local, duration - local) / edge, 0, 1)
        amount = np.interp(phase, [0, .25, .75, 1],
                           [detail['onset'], detail['sustain'], detail['sustain'], detail['release']])
        weights[first:last] = np.interp(phase, phases, values) * amount * gate**2 * (3 - 2 * gate)
    return weights


def structure_definition(timing, controls):
    """Use the same note and phrase shapes for built-in and authored styles."""
    rows = {row['channel']: row for row in controls}
    return {
        'controls': {name: tuple(row['note'][key] for key in ('onset', 'sustain', 'release'))
                     for name, row in rows.items()},
        'note_envelope': {**timing, 'sustain_arc': {name: row['note']['arc'] for name, row in rows.items()}},
        'phrase_envelope': {name: row['phrase'] for name, row in rows.items() if any(row['phrase'].values())},
    }


def apply_style(project, preset, *, strength=.6, track_indices=None, density_mode='editable', pitch_enabled=None, detail=None, time_range=None, cancel=lambda:None, finalize=True, controls_allowed=None, recipe=None, arrangement=None):
    """Return an independent candidate and a receipt; no synthesis or I/O.

    Baseline linear knots are never removed. Changes are additive smooth
    phrase envelopes. A whole-channel headroom scale avoids per-point clipping
    and preserves the source variation instead of flattening its peaks.
    """
    import numpy as np
    from vwa.tuning.vocal_expression import TempoMap
    from vwa.tuning.tuning_expression_helpers import density_settings, finalize_expression, _serialized_position
    from vwa.tuning.style_pitch import has_native_pitch
    if pitch_enabled is None:
        pitch_enabled = pitch_default(preset)
    preset,strength,_=settings({'performance_style':preset,'style_strength':strength,'style_pitch':pitch_enabled})
    arrangement = arrangement or {}
    definition = PRESETS[preset]
    authored = structured_pitch = None
    if recipe is not None:
        from vwa.tuning.preset_documents import STYLE_STRUCTURE_CONTRACT
        recipe = recipe_settings(recipe, preset, pitch_enabled)
        doc = recipe['document']
        payload = doc['payload']
        if doc['requires']['engine_contract'] == STYLE_STRUCTURE_CONTRACT:
            definition = structure_definition(payload['timing'], payload['controls'])
            structured_pitch = {key: value for key, value in payload['pitch'].items() if key != 'enabled'}
        else:
            authored = {row['channel']: row['points'] for row in payload['controls']}
    reference_only = arrangement.get('source') == 'reference'
    if reference_only:
        definition = {'controls': {name: (0., 0., 0.) for name in CONTROLS}}
    note_recipe = definition.get('note_envelope')
    phrase_recipe = definition.get('phrase_envelope')
    detail = detail_settings(detail)
    time_range = time_range_settings(time_range) if time_range is not None else None
    density_settings({'expression_density':density_mode})
    if not isinstance(project,dict) or not isinstance(project.get('tracks'),list):
        raise ValueError('风格输入必须为 SVP 工程对象。')
    clock=TempoMap(project.get('time',{}).get('tempo',[]))
    selected=track_indices_for(project) if track_indices is None else list(track_indices)
    if (any(type(i) is not int or not 0<=i<len(project['tracks']) for i in selected)
            or len(selected)!=len(set(selected))):
        raise ValueError('风格目标轨道索引无效或重复。')
    out=copy.deepcopy(project);rows=[];changed=set();remaining=MAX_POINTS
    receipt={'schema':1,'kind':'vwa.style-adaptation','version':VERSION,'preset':preset,
        'label':style_registry.style_label(preset),'category':style_registry.style_category(preset),
        'description':preset_description(preset),'strength':strength,'detail':detail,'density_mode':density_mode,
        'track_indices':selected,'time_range_seconds':list(time_range) if time_range else None,
        'status':'not_selected','experimental':True,
        'recipe_origin':'manual_audition_draft','semantic_model_used':False,
        'learned_coefficients':False,'voicebank_calibrated':False,'rendered':False,'listened':False,
        'phrase_gap_seconds':PHRASE_GAP,'style_grid_seconds':STYLE_GRID,'tracks':rows,
        'pitch':{'enabled':pitch_enabled,'status':'not_selected'}}
    if recipe is not None:
        receipt.update(label=recipe['document']['metadata']['name'], category='external',
                       description=recipe['document']['metadata'].get('description', ''),
                       recipe_origin='external_phrase_structure' if structured_pitch is not None else 'external_note_envelope',
                       style_recipe=recipe_reference(recipe))
    if ((preset==style_registry.DEFAULT_STYLE_ID and recipe is None and not reference_only) or strength==0
            or (not any(detail[k] for k in ('onset','sustain','release'))
                                        and (not pitch_enabled or not detail['connection']))):
        return out,receipt
    for index in selected:
        cancel();track=project['tracks'][index];phrases,offset=_phrases(track,clock)
        segments, skipped_notes = _note_spans(track,clock,offset) if note_recipe or authored else (phrases, [])
        edit_segments = ([(max(a,time_range[0]),min(b,time_range[1])) for a,b in segments
                          if min(b,time_range[1])-max(a,time_range[0]) >= .025]
                         if time_range else segments)
        if time_range:
            # The range gate zeros all samples outside this interval. Keep full
            # note boundaries for phase calculations, including crossing notes.
            segments = [(a, b) for a, b in segments if a <= time_range[1] and b >= time_range[0]]
            skipped_notes=[r for r in skipped_notes if r['start']<time_range[1] and r['end']>time_range[0]]
        controls={};row={'track_index':index,'name':track.get('name',''),
            'phrases':[{'start':a,'end':b} for a,b in phrases],'controls':controls,
            'envelope_scope':'phrase+note' if phrase_recipe else 'note' if note_recipe or authored else 'phrase',
            'segments':[{'start':a,'end':b} for a,b in edit_segments],'skipped_notes':skipped_notes}
        rows.append(row)
        if not edit_segments:row['status']='no_eligible_singing_notes';continue
        if not (authored if authored is not None else definition['controls']):
            continue
        parameters=track['mainGroup'].get('parameters',{})
        if not isinstance(parameters,dict):raise ValueError('风格目标参数列表无效。')
        sample_seconds=[]
        for a,b in edit_segments:
            count=math.ceil((b-a)/STYLE_GRID)
            if count>remaining:raise ValueError('风格选区超过参数采样容量。')
            if authored is not None:
                sample_seconds.extend(np.linspace(a, b, count + 1))
            else:
                sample_seconds.extend(a+np.arange(count+1)*STYLE_GRID)
            duration=b-a
            if authored is not None:
                edge = min(.025, duration * .1)
                sample_seconds.extend((a + edge, b - edge))
                if len(sample_seconds) > remaining:
                    raise ValueError('风格工程超过参数采样容量。')
            elif note_recipe:
                sample_seconds.extend([a,b,a+min(.025,duration*.1),b-min(.025,duration*.1),
                    a+min(note_recipe['onset'],duration*.28),
                    b-min(note_recipe['release'],duration*.30),(a+b)/2])
            else:
                sample_seconds.extend([a,b,a+min(.04,duration*.15),b-min(.04,duration*.15),
                    a+min(.16,duration*.25),b-min(.24,duration*.30)])
        if authored is not None:
            phases = sorted({phase for points in authored.values() for phase, _ in points})
            for start, end in segments:
                cancel()
                knots = (start + phase * (end - start) for phase in phases)
                sample_seconds.extend(t for t in knots if time_range is None or time_range[0] <= t <= time_range[1])
                if len(sample_seconds) > remaining:
                    raise ValueError('风格工程超过参数采样容量。')
        # Guards at one blick outside the edited interval preserve extrapolation
        # and all original piecewise-linear spans outside selected phrases.
        positions=[clock.to_position(float(t))-offset for t in sample_seconds]
        positions.extend(p for a,b in edit_segments for p in (clock.to_position(a)-offset-1,clock.to_position(b)-offset+1))
        channels = dict(authored if authored is not None else definition['controls'])
        if (arrangement and pitch_enabled and (parameters.get('pitchDelta') or {}).get('points')
                and not has_native_pitch(track)):
            channels['pitchDelta'] = ()
        for name,values in channels.items():
            cancel();original=parameters.get(name)
            state={'status':'skipped'}
            if authored is not None:
                state['recipe_note_phase'] = copy.deepcopy(values)
            else:
                state['recipe_start_core_release'] = list(values)
            controls[name]=state
            if controls_allowed is not None and name not in controls_allowed:
                state['reason']='unsupported_format_channel';continue
            if phrase_recipe and phrase_recipe.get(name):
                state['phrase_opening_body_closing']=copy.deepcopy(phrase_recipe[name])
            try:xs,ys=_curve(original,track_index=index,channel=name)
            except ValueError as error:
                if str(error)!='preserved_nonlinear':raise
                state['reason']='preserved_nonlinear';continue
            state.update(original_coordinate_types_preserved=True,
                         fractional_input_positions=any(type(x) is float for x in xs))
            grid=np.unique(np.asarray(xs+positions,dtype=np.float64))
            remaining-=len(grid)
            if remaining<0:raise ValueError('风格工程超过参数采样容量。')
            low, high, neutral = (-1200., 1200., 0.) if name == 'pitchDelta' else CONTROLS[name]
            base=np.interp(grid,np.asarray(xs,dtype=np.float64),np.asarray(ys,dtype=np.float64)) if xs else np.full(len(grid),neutral)
            times=np.asarray([clock.to_seconds(float(x)+offset) for x in grid])
            if name == 'pitchDelta':
                delta = np.zeros_like(base)
            elif authored is not None:
                delta = _recipe_weights(times, segments, values, detail)
            elif note_recipe:
                delta = _note_weights(times,segments,phrases,values,note_recipe,phrase_recipe,detail,name)
            else:
                # A repeated core value retains the shape on long notes.
                anchors = [values[0]*detail['onset'],values[1]*detail['sustain'],
                           values[1]*detail['sustain'],values[2]*detail['release']]
                delta = _weights(times,phrases,anchors)
            delta *= strength * arrangement.get('dynamics', 1.)
            if arrangement and xs:
                # A card replaces the reference contribution on its own channels.
                amount = 0. if arrangement['source'] == 'style' else arrangement['adherence']
                if name == 'pitchDelta':
                    amount *= arrangement['pitch_amount']
                elif reference_only:
                    amount *= arrangement['dynamics']
                # Both sides of a crossfade refer to the same original curve.
                # Never attenuate a delta already contributed by the left card.
                source = arrangement['baseline']['tracks'][index]['mainGroup'].get('parameters', {}).get(name)
                sx, sy = _curve(source, track_index=index, channel=name)
                if sx:
                    delta += (neutral - np.interp(grid, sx, sy)) * (1. - amount)
            delta *= _range_gate(times, time_range, arrangement.get('edges'))
            active=np.abs(delta)>1e-12
            if not active.any():state['reason']='no_effective_delta';continue
            if np.any((base[active]<low)|(base[active]>high)):
                state['reason']='source_outside_nominal_range_preserved';continue
            positive=delta>1e-12;negative=delta<-1e-12
            scale=1.
            if positive.any():scale=min(scale,float(np.min((high-base[positive])/delta[positive])))
            if negative.any():scale=min(scale,float(np.min((low-base[negative])/delta[negative])))
            scale=max(0.,scale)
            if scale<=1e-8:state.update(reason='no_headroom_preserved',headroom_scale=scale);continue
            result=base+delta*scale
            # Restore exact source objects wherever no deliberate delta applies.
            lookup={float(x):(x,y) for x,y in zip(xs,ys)}
            points=[]
            for x,before,after,d in zip(grid,base,result,delta):
                source=lookup.get(float(x))
                if source is None:
                    output_x=_serialized_position(x)
                    output_y=float(after) if abs(d)>1e-12 else float(before)
                else:
                    output_x,original_y=source
                    output_y=float(after) if abs(d)>1e-12 else original_y
                points.extend([output_x,output_y])
            curve=copy.deepcopy(original) if isinstance(original,dict) else {}
            curve.update(mode='linear',points=points)
            out['tracks'][index]['mainGroup'].setdefault('parameters',{})[name]=curve
            changed.add((index,name))
            state.update(status='applied',headroom_scale=scale,original_points=len(xs),
                points_before_density=len(grid),original_positions_retained=True,
                original_values_intentionally_changed=True,
                source_range=[min(ys),max(ys)] if ys else [neutral]*2,
                output_range=[float(min(points[1::2])),float(max(points[1::2]))],
                maximum_applied_delta=float(np.max(np.abs(delta*scale))),
                changed_samples=int(np.count_nonzero(np.abs(delta*scale)>1e-12)))
    if pitch_enabled and not reference_only:
        from vwa.tuning.style_pitch import apply_pitch
        gestures = recipe['document']['payload']['pitch']['gestures'] if authored is not None else None
        receipt['pitch'],pitch_changed=apply_pitch(out,preset,strength=strength * arrangement.get('pitch_amount', 1.),
                                                  edges=arrangement.get('edges'),detail=detail,time_range=time_range,
                                                  track_indices=selected,cancel=cancel,external=gestures,
                                                  structure=structured_pitch)
        changed.update(pitch_changed)
    view={'time':out['time'],'tracks':[]}
    pitch_knots = {}
    for index in selected:
        names={name for i,name in changed if i==index}
        if finalize and 'pitchDelta' in names:
            old = project['tracks'][index]['mainGroup'].get('parameters', {}).get('pitchDelta') or {}
            pitch_knots[len(view['tracks'])] = old.get('points', [])[::2]
        if names:view['tracks'].append({'mainRef':out['tracks'][index].get('mainRef',{}),
            'mainGroup':{'notes':out['tracks'][index]['mainGroup']['notes'],
                         'parameters':{n:out['tracks'][index]['mainGroup']['parameters'][n] for n in names}}})
    density=(finalize_expression(view,mode=density_mode,cancel=cancel,pitch_knots=pitch_knots) if changed else None) if finalize else {'status':'deferred','mode':density_mode,'added_points':0}
    assert _protected(project,changed)==_protected(out,changed),'Style changed protected project content'
    applied=sum(s['status']=='applied' for r in rows for s in r['controls'].values())
    skipped=sum(s['status']=='skipped' for r in rows for s in r['controls'].values())
    protected_notes = sum(len(r['skipped_notes']) for r in rows)
    if pitch_enabled and not reference_only:
        applied+=receipt['pitch']['applied_tracks'];skipped+=receipt['pitch']['skipped_tracks']+receipt['pitch']['partial_tracks']
    receipt.update(status='partial' if applied and (skipped or protected_notes) else 'applied' if applied else 'skipped',
        applied_controls=applied,skipped_controls=skipped,protected_notes=protected_notes,expression_density=density,
        source_content_sha256=_sha(_canonical(project).encode('utf-8')),
        output_content_sha256=_sha(_canonical(out).encode('utf-8')),
        protected_content_unchanged=True,notes_unchanged=True,
        notes_and_pitch_unchanged=not any(name=='pitchDelta' for _,name in changed),
        pitch_changed=any(name=='pitchDelta' for _,name in changed),
        source_knot_positions_preserved=True,outside_selected_phrases_unchanged=True)
    return out,receipt


STYLE_RECEIPT_SCHEMA_VERSION = 1  # Bump when style candidate receipt semantics change.


def apply_style_svp(source, destination, *, preset, strength=.6, track_indices=None, density_mode='editable', pitch_enabled=None, detail=None, time_range=None, cancel=lambda:None):
    """Write a recoverable candidate and bound receipt, refusing input overwrite."""
    from vwa.app.common import atomic_json
    from vwa.tuning.style_pitch import VERSION as pitch_version
    import os
    import tempfile
    source,destination=Path(source).resolve(),Path(destination).resolve()
    if source==destination:raise ValueError('风格候选不能覆盖原工程。')
    sidecar=destination.with_suffix(destination.suffix+'.style.json')
    prior=source.with_suffix(source.suffix+'.style.json')
    if prior.is_file():
        record=json.loads(prior.read_text(encoding='utf-8'))
        if canonical_kind(record.get('kind'))=='vwa.style-candidate':raise ValueError('输入已是风格候选；请从原表现工程生成，避免重复叠加。')
    raw=source.read_bytes();source_sha=_sha(raw)
    project=json.loads(raw.decode('utf-8-sig').rstrip('\x00'))
    out,receipt=apply_style(project,preset,strength=strength,track_indices=track_indices,density_mode=density_mode,pitch_enabled=pitch_enabled,detail=detail,time_range=time_range,cancel=cancel)
    if preset!=style_registry.DEFAULT_STYLE_ID and strength>0 and receipt['status']=='skipped':
        raise ValueError('目标曲线未形成可用风格变化；请检查非线性曲线、可用余量或空轨道。')
    payload=(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf-8')
    if source.read_bytes()!=raw:raise ValueError('生成风格期间原工程发生变化，请重试。')
    receipt.update(kind='vwa.style-candidate',source_sha256=source_sha,output_sha256=_sha(payload))
    receipt['producer_sha256']=_sha(f'vwa.style_presets:v{VERSION}:schema={STYLE_RECEIPT_SCHEMA_VERSION}'.encode('utf-8'))
    receipt['pitch_producer_sha256']=_sha(f'vwa.style_pitch:v{pitch_version}'.encode('utf-8')) if receipt['pitch']['enabled'] else None
    if destination.exists() and destination.read_bytes()!=payload:
        raise FileExistsError('已有不同的风格候选，未覆盖：'+str(destination))
    if sidecar.exists():
        previous=json.loads(sidecar.read_text(encoding='utf-8'))
        if previous!=receipt:raise FileExistsError('已有不同的风格回执，未覆盖：'+str(sidecar))
    cancel();destination.parent.mkdir(parents=True,exist_ok=True)
    if not destination.exists():
        with tempfile.NamedTemporaryFile(dir=destination.parent,prefix=destination.name+'.',suffix='.pending',delete=False) as stream:
            pending=Path(stream.name);stream.write(payload)
        try:
            cancel()
            # Windows rename refuses an intervening existing destination. A
            # distinct temporary name also avoids sharing a pending file.
            if os.name=='nt':pending.rename(destination)
            else:
                os.link(pending,destination)
        finally:pending.unlink(missing_ok=True)
    atomic_json(sidecar,receipt)
    return receipt


if __name__=='__main__':
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path);parser.add_argument('destination',type=Path)
    parser.add_argument('--preset',choices=tuple(PRESETS),required=True)
    parser.add_argument('--strength',type=float,default=.6)
    parser.add_argument('--tracks',help='Comma-separated zero-based track indices; default first vocal')
    parser.add_argument('--density',choices=('editable','original','dense'),default='editable')
    parser.add_argument('--style-detail',type=json.loads,help='JSON object of onset/sustain/connection/release multipliers')
    parser.add_argument('--time-range',nargs=2,type=float,metavar=('START','END'),help='Project seconds; expression outside this range is retained')
    pitch_options=parser.add_mutually_exclusive_group()
    pitch_options.add_argument('--style-pitch',dest='style_pitch',action='store_true',default=None,help='Add structural pitch gestures over the original curve')
    pitch_options.add_argument('--no-style-pitch',dest='style_pitch',action='store_false',help='Keep authored pitch unchanged')
    args=parser.parse_args()
    result=apply_style_svp(args.source,args.destination,preset=args.preset,strength=args.strength,
        track_indices=[int(x) for x in args.tracks.split(',')] if args.tracks else None,density_mode=args.density,pitch_enabled=args.style_pitch,
        detail=args.style_detail,time_range=args.time_range)
    print(json.dumps(result,ensure_ascii=False,indent=2))
