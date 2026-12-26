"""Shared score, audio, codec and service fixtures. Optional runtimes load on demand."""
from base64 import b64encode
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import time
import wave
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from vwa.tuning.tuning_clock import SV_QUARTER

APP = Path(__file__).resolve().parents[1]


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def digest_file(path):
    return sha256_bytes(Path(path).read_bytes())


def ace_codecs():
    path = os.environ.get('VWA_EXPORT_RUNTIME') or str(APP / 'dependencies/export')
    sys.path.insert(0, path)
    try:
        from backports import zstd
        import cbor2
        return zstd, cbor2
    finally:
        sys.path.remove(path)


def ace_score():
    def note(pos, duration, key, lyric, **attrs):
        return dict(pos=pos, dur=duration, pitch=key, lyric=lyric, pronunciation='mei', **attrs)

    def clip(i, pos, notes, **attrs):
        return dict(uuid=i, pos=pos, dur=1200, clipPos=0, clipDur=1200, timeUnit='tick',
                    notes=notes, parameters={}, **attrs)

    lead = clip('lead-1', 480, [note(0, 480, 60, '窗'), note(480, 480, 65, '边'),
        note(990, 210, 63, '光', vibrato={'amplitude':.18,'frequency':5.5})])
    lead['parameters'] = {
        'pitchDelta':[{'type':'data','offset':-20,'values':[0.14]*32+[None]*6+[0.23]*180}],
        'breathiness':[{'type':'data','offset':40,'values':[.98]*40}],
        'realEnergy':[{'type':'data','offset':60,'values':[1.2]*18}],
        'futureLane':{'anchors':[1,2,3]},
    }
    anchor = clip('lead-2', 1920, [note(12,900,60,'留')])
    anchor['parameters']['pitchDelta'] = [{'type':'anchor','points':[12,60,900,61]}]
    trimmed = clip('lead-3',3840,[note(0,480,60,'裁')])
    trimmed['clipPos'] = 240
    hidden = clip('lead-4',5400,[note(0,720,60,'藏')],enabled=False)
    hidden['uuid'] = 'lead-shared'
    cloned = clip('lead-shared',6600,[note(0,480,62,'共')])
    overlap = clip('overlap',6720,[note(0,720,64,'叠')])
    bass = clip('harmony-1',720,[note(0,480,55,'和'),note(528,480,57,'声')])
    return {
        'version':9,'versionRevision':0,
        'tempos':[{'position':0,'bpm':120}, {'position':720,'bpm':90},{'position':2400,'bpm':150}],
        'timeSignatures':[{'barPos':0,'numerator':4,'denominator':4},{'barPos':2,'numerator':3,'denominator':4}],
        'tracks':[
            {'type':'sing','name':'主唱','patterns':[lead,anchor,trimmed,hidden,cloned,overlap],
             'singers':[{'singer':{'singerId':123},'randomSeed':77}],'future-track':{'blend':.48}},
            {'type':'audio','name':'伴奏','patterns':[{'path':'Samples/原伴奏.wav', 'timeUnit':'sec',
                                                   'pos':0.123, 'gain':-4,'unknownExtra':'keep'}]},
            {'type':'sing','name':'和声','patterns':[bass]},
            {'type':'instrument','name':'弦乐','patterns':[{'notes':[{'futureNote':True}]}]},
        ],
        'videoTracks':[{'path':'Samples/画面.mp4'}], 'vendor-extra':{'keep':[True,1,2.1,'值']},
    }


def wrap_ace(score, *, binary=False):
    zstd, cbor = ace_codecs()
    if binary:
        contents = cbor.dumps(score)
        zipped = zstd.compress(contents)
        # This header models the bundled reader's unencrypted payload layout.
        prefix = struct.pack('<5sBHQQQH',b'ACEP2',1,0,192,len(zipped),len(contents),138)
        return prefix + bytes(138) + b'\x01' + bytes(19) + zipped
    payload = json.dumps(score, ensure_ascii=False, allow_nan=False).encode('utf-8')
    return json.dumps({'version':1000,'compressMethod':'zstd','content':b64encode(zstd.compress(payload)).decode(),
                       'salt':'','debugInfo':{'build':'fixture'},'unknownEnvelopeField':[42,None]}).encode('utf-8-sig')


def uf_score(*, relative=False, empty=False):
    pitch = ({'isAbsolute':False,'ticks':[0,70,310,480,600,1000], 'values':[0,.22,0,.3,0,0]}
             if relative else {'isAbsolute':True,'ticks':[0,0,70,310,479,480,480,720,960,1250,1340],
             'values':[0,60,60.25,59.93,0,0,64,63.9,None,67.25,None]})
    if empty:
        pitch = None
    return {'formatVersion':1,'project':{
        'measurePrefix':2,'name':'exchange','tempos':[{'tickPosition':0,'bpm':120},{'tickPosition':500,'bpm':90}],
        'timeSignatures':[{'measurePosition':0,'numerator':4,'denominator':4},
                          {'measurePosition':1,'numerator':7,'denominator':8}],
        'tracks':[
            {'name':'主唱','notes':[dict(tickOn=0,tickOff=480,key=60,lyric='春',phoneme='chun'),
                                  dict(tickOn=480,tickOff=1000,key=64,lyric='江',phoneme=None),
                                  dict(tickOn=1200,tickOff=1680,key=67,lyric='水')],
             'pitch':pitch,'unknown':{'mustStay':True}},
            {'name':'和声','notes':[dict(tickOn=120,tickOff=1050,key=50,lyric='伴')],'pitch':None},
        ],'unknown':{'mustStay':True}}, 'extension':{'schema':'keep'}}


def write_vocal_wav(path: Path, rate: int = 44100, *, freq_a: float = 264.6, freq_b: float = 297.0,
                     delay: float = 0.0, duration: float = 2.6) -> None:
    """Synthesize a clean two-note voiced vocal clip with gentle envelopes."""
    import numpy as np
    import soundfile as sf

    n = round(duration * rate)
    t = np.arange(n, dtype=np.float64) / rate - delay
    pcm = np.zeros(n, dtype=np.float64)
    for start, end, freq in ((0.35, 1.10, freq_a), (1.30, 2.05, freq_b)):
        mask = (t >= start) & (t < end)
        if not np.any(mask):
            continue
        local = t[mask] - start
        span = end - start
        env = np.minimum(1.0, local / 0.04) * np.minimum(1.0, (span - local) / 0.05)
        wave = (
            np.sin(2.0 * np.pi * freq * local)
            + 0.30 * np.sin(2.0 * np.pi * 2.0 * freq * local)
            + 0.10 * np.sin(2.0 * np.pi * 3.0 * freq * local)
        )
        pcm[mask] = 0.30 * env * wave
    sf.write(path, pcm.astype(np.float32), rate, subtype='FLOAT')


def wait_until(predicate, *, timeout=3.0, message="condition was not reached"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.005)
    raise AssertionError("%s; last=%r" % (message, last))


def latest_state(events, generation):
    states = [
        item for item in list(events)
        if item.get("type") == "live_state"
        and item.get("request_id") == generation
    ]
    return states[-1] if states else None


def wait_state(events, generation, predicate, *, timeout=3.0):
    return wait_until(
        lambda: (
            latest_state(events, generation)
            if latest_state(events, generation)
            and predicate(latest_state(events, generation)["snapshot"])
            else None
        ),
        timeout=timeout,
        message="live state did not satisfy the predicate",
    )["snapshot"]


NOTES = ((0, 480, 72), (480, 480, 60), (1440, 480, 64))


BLICK = SV_QUARTER // 480


def structural_note_fixture(path, format, notes=NOTES, *, protected=False, linked=False):
    import yaml
    from vwa.formats.vpr_adapter import SEQUENCE

    if format == 'svp':
        native = [dict(onset=a * BLICK, duration=b * BLICK, pitch=c, lyrics='a', phonemes='', attributes={})
                  for a, b, c in notes]
        if protected:
            native[0]['phonemes'] = 'a'
        data = {'version': '1.0.0', 'time': {'tempo': [{'position': 0, 'bpm': 120}]},
                'tracks': [{'name': 'Fixtures', 'mainRef': {'isInstrumental': False},
                            'mainGroup': {'notes': native, 'parameters': {}}, 'groups': []}]}
    elif format == 'ustx':
        native = [dict(position=a, duration=b, tone=c, lyric='a') for a, b, c in notes]
        if protected:
            native[0]['pitch'] = {'data': [{'x': 0, 'y': 30, 'shape': 'io'}]}
        data = {'ustx_version': '0.6', 'tempos': [{'position': 0, 'bpm': 120}],
                'tracks': [{'track_name': 'Fixtures'}], 'wave_parts': [], 'expressions': {},
                'voice_parts': [dict(track_no=0, position=0, duration=2400, notes=native, curves=[])]}
        path.write_text(yaml.safe_dump(data), encoding='utf-8')
        return path
    elif format == 'acep':
        native = [dict(pos=a, dur=b, pitch=c, lyric='a') for a, b, c in notes]
        if protected:
            native[0]['pronunciation'] = 'a'
        data = {'version': 9, 'beatsPerBar': 4, 'tempos': [{'position': 0, 'bpm': 120}],
                'tracks': [{'type': 'sing', 'name': 'Fixtures', 'patterns': [
                    dict(uuid='clip', pos=0, dur=2400, clipPos=0, clipDur=2400, notes=native, parameters={})]}]}
    elif format == 'vpr':
        native = [dict(pos=a, duration=b, number=c, lyric='a', phoneme='a', velocity=64,
                       isProtected=protected and a == 0) for a, b, c in notes]
        if linked:
            native[0].update(lyric='man', phoneme='m { n')
            native[1].update(lyric='-', phoneme='- n')
        model = {'version': {'major': 6, 'minor': 0, 'revision': 0},
                 'masterTrack': {'tempo': {'events': [{'pos': 0, 'value': 12000}]}},
                 'tracks': [{'type': 0, 'name': 'Fixtures', 'parts': [
                     dict(pos=0, duration=2400, voice={'langID': int(linked)}, notes=native, controllers=[])]}]}
        with ZipFile(path, 'w') as archive:
            archive.writestr(SEQUENCE, json.dumps(model))
            archive.writestr('Project/Additional/opaque.bin', b'preserve archive member')
        return path
    else:
        version = int(format[-1])
        part, tick, duration, tone, volume, lyric, phone, style, bank, bpm, name, controller, value = (
            ('musicalPart', 'posTick', 'durTick', 'noteNum', 'velocity', 'lyric', 'phnms',
             'noteStyle', 'vBS', 'bpm', 'trackName', 'mCtrl', 'attr') if version == 3
            else ('vsPart', 't', 'dur', 'n', 'v', 'y', 'p', 'nStyle', 'bs', 'v', 'name', 'cc', 'v'))
        nodes = []
        for index, (at, length, pitch) in enumerate(notes):
            lock = int(protected and index == 0)
            nodes.append(f'<note f:id="original-{index}"><{tick}>{at}</{tick}><{duration}>{length}</{duration}>'
                         f'<{tone}>{pitch}</{tone}><{volume}>64</{volume}><{lyric}>a</{lyric}>'
                         f'<{phone} lock="{lock}">a</{phone}><{style}/><f:note keep="{index}"/></note>')
        static = (f'<{controller}><{tick}>0</{tick}><{value} id="{"PBS" if version == 3 else "S"}">'
                  f'2</{value}></{controller}>')
        content = '<f:sibling/><!--ordered metadata-->'.join(nodes)
        path.write_text(f'<vsq{version} xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq{version}/" '
                        f'xmlns:f="urn:fixture"><masterTrack><resolution>480</resolution><preMeasure>0</preMeasure>'
                        f'<tempo><{tick}>0</{tick}><{bpm}>12000</{bpm}></tempo></masterTrack>'
                        f'<vsTrack><{name}>Fixtures</{name}><{part}><{tick}>0</{tick}><playTime>2400</playTime>'
                        f'<singer><{tick}>0</{tick}><{bank}>0</{bank}></singer>{static}{content}'
                        f'<f:tail/></{part}></vsTrack></vsq{version}>', encoding='utf-8')
        return path
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


def synth_vocal_phrase(rate, segments, *, total_sec=5.0, offset_s=0.0, gain=0.25, noise_gain=0.0):
    """Synthesize a clean multi-harmonic vocal-like signal with controllable pitch/timing/loudness/breathiness."""
    import numpy as np

    n = int(round(total_sec * rate))
    out = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(42)
    for start, end, midi, amp_scale in segments:
        s = max(0, int(round((start + offset_s) * rate)))
        e = min(n, int(round((end + offset_s) * rate)))
        if e <= s + 16:
            continue
        t = np.arange(e - s, dtype=np.float64) / rate
        freq = 440.0 * (2.0 ** ((midi - 69.0) / 12.0))
        wave = (
            np.sin(2.0 * np.pi * freq * t)
            + 0.45 * np.sin(2.0 * np.pi * 2.0 * freq * t)
            + 0.20 * np.sin(2.0 * np.pi * 3.0 * freq * t)
        )
        # Smooth 15ms fade edges.
        fade = min(len(t) // 4, int(round(0.015 * rate)))
        if fade > 1:
            ramp = np.linspace(0.0, 1.0, fade)
            wave[:fade] *= ramp
            wave[-fade:] *= ramp[::-1]
        if noise_gain > 0.0:
            # High-frequency breathy hiss (first-difference emphasizes >3.5 kHz).
            raw = rng.standard_normal(len(t) + 2)
            hf = np.diff(raw, n=2)
            hf = hf / (np.std(hf) + 1e-8)
            wave = wave + noise_gain * hf
        out[s:e] += (gain * amp_scale * wave).astype(np.float32)
    return np.clip(out, -0.95, 0.95)


def pinyin_svp_dict():
    step = 705600000 // 2
    phrases = [
        ('wo', 'lian', 'ai', 'de'),
        ('suo', 'yi', 'shen', 'shou'),
        ('yu', 'luo', 'zheng', 'ye'),
    ]
    notes = []
    cursor = 705600000  # 0.5s
    for pi, syls in enumerate(phrases):
        for si, sy in enumerate(syls):
            notes.append({
                'onset': cursor,
                'duration': int(step * 0.85),
                'pitch': 62 + si * 2 + (pi % 2),
                'lyrics': sy,
                'phonemes': '',
                'attributes': {},
            })
            cursor += step
        cursor += 705600000 * 2  # 1.0s gap
    return {
        'version': 150,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff7db235',
            'dispOrder': 0,
            'renderEnabled': False,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': '00000000-0000-0000-0000-000000000001',
                'parameters': {
                    'pitchDelta': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                    'loudness': {'mode': 'cubic', 'points': []},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                },
                'notes': notes,
            },
            'mainRef': {
                'groupID': '00000000-0000-0000-0000-000000000001',
                'blickOffset': 0,
                'pitchOffset': 0,
                'isInstrumental': False,
                'database': {'name': '', 'language': '', 'phoneset': ''},
                'dictionary': '',
                'voice': {},
            },
            'groups': [],
        }],
    }


def prepared_reference(root, *, wet=False):
    import numpy as np
    import soundfile as sf
    from vwa.analysis import vocal_analyzer
    from vwa.tuning import vocal_expression

    rate, duration = 16000, 9.5
    time = np.arange(round(rate * duration)) / rate
    grid = np.arange(round(duration * 100)) / 100.
    midi = np.full(len(grid), np.nan)
    frames = np.column_stack((grid, np.zeros((len(grid), 6))))
    frames[:, 4:6] = [-100., -1.]
    waveform = np.zeros(len(time))
    notes = []
    q = vocal_expression.SV_QUARTER
    for phrase in range(2):
        for index, key in enumerate((60, 62, 62, 59)):
            start = .1 + 5 * phrase + index * 1.02
            local = time - start
            inside = (local >= 0.) & (local < .98)
            phase = local[inside] / .98
            f0 = 440 * 2 ** ((key - 69) / 12)
            waveform[inside] = (.035 + .16 * np.sin(np.pi * phase)) * np.sin(2 * np.pi * f0 * time[inside])
            local = grid - start
            indices = np.flatnonzero((local >= 0.) & (local < .98))
            phase = local[indices] / .98
            bend = .65 if index == 3 else -.65
            onset = bend * np.exp(-((phase - .052) / .041) ** 2)
            release = -.55 * np.exp(-((phase - .925) / .070) ** 2)
            vibrato = .21 * np.sin(2 * np.pi * 5.2 * local[indices]) * (phase > .38) * (phase < .89)
            midi[indices] = key + onset + release + vibrato
            gesture = np.exp(-((phase - .14) / .12) ** 2) + .8 * np.exp(-((phase - .84) / .12) ** 2)
            frames[indices, 1] = (index - 1) * 1.15 + 5.5 * gesture
            frames[indices, 2] = -52 + index * 2 + 17 * gesture
            sustained = np.exp(-((phase - .52) / .26) ** 2)
            frames[indices, 3] = .985 - .31 * gesture - index * (.02 + .065 * sustained)
            frames[indices, 4:7] = np.column_stack((-18 + np.sin(np.pi * phase) * 6, midi[indices], np.ones(len(indices))))
            notes.append({'onset': round(start * 2 * q), 'duration': round(.98 * 2 * q), 'pitch': key,
                          'lyrics': 'la', 'attributes': {'dF0Vbr': 0}})
    project = {'version': 125, 'time': {'tempo': [{'position': 0, 'bpm': 120.}], 'meter': []}, 'library': [],
               'tracks': [{'name': 'Lead', 'mainRef': {'blickOffset': 0, 'isInstrumental': False},
                           'mainGroup': {'uuid': 'lead', 'name': 'Lead', 'notes': notes, 'parameters': {}}}]}
    audio = root / 'lead.wav'
    if wet:
        side = .045 * np.sin(2 * np.pi * 523 * time)
        waveform = np.column_stack((waveform + side, waveform - side))
    sf.write(audio, waveform, rate)
    source = root / 'reference.svp'
    source.write_bytes(json.dumps(project).encode() + b'\x00')
    return source, audio, project, vocal_analyzer.PitchResult(.01, midi, np.isfinite(midi)), frames


def viewport(**changes):
    return dict(activeTrack='lead', visibleStart=0., visibleSpan=10., plotLeft=60., plotRight=1060.,
                plotTop=44., plotBottom=244., pitchRowHeight=20., pitchOffset=63., scale=1.,
                rulerHeight=25., regionRowHeight=19., regionRowCount=1, regionBandHeight=17.,
                font='test', accent='#123456', **changes)


Q = 705600000


def svp_note(onset, duration, pitch, lyric):
    return {'onset': onset, 'duration': duration, 'pitch': pitch, 'lyrics': lyric,
            'attributes': {'retakes': [2, 1], 'paramTension': .1}}


def make_svp_project(media='media/accompaniment.wav'):
    return {
        'version': '1.0.0',
        'uuid': 'session-fixture',
        'library': [{'name': 'keep', 'private': 7}],
        'renderConfig': {'setting': 'keep'},
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120}],
        },
        'tracks': [{
            'name': 'Lead Vocal',
            'mainRef': {'blickOffset': Q // 3, 'pitchOffset': 0, 'isInstrumental': False,
                        'database': {'name': 'Test Bank'}, 'voice': {'preset': 'keep'}},
            'mainGroup': {'uuid': 'lead-group', 'notes': [svp_note(0, 2 * Q, 60, 'a'), svp_note(2 * Q, Q, 64, 'b')],
                          'parameters': {
                              'loudness': {'mode': 'linear', 'points': [0, -2., 3 * Q, 1.]},
                              'tension': {'mode': 'linear', 'points': [0, 0., Q, .1]},
                              'pitchDelta': {'mode': 'linear', 'points': [0, 1., Q, 2.]},
                              'unknownVendor': {'mode': 'cosine', 'points': [0, 4., Q, 5.], 'tag': 'keep'},
                          }},
            'retakes': {'keep': True}, 'groups': [],
        }, {
            'name': 'Instrumental',
            'mainRef': {'isInstrumental': True, 'audio': {'filename': media, 'gain': 1.0}},
            'mainGroup': {'notes': [], 'parameters': {}},
        }],
    }


def write_svp(path, data=None, *, nul=True):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data or make_svp_project(), ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if nul:
        payload += b'\x00'
    path.write_bytes(payload)
    return path


def write_job(root, model=None):
    root = Path(root)
    (root / 'exports').mkdir(parents=True, exist_ok=True)
    (root / 'audio').mkdir(parents=True, exist_ok=True)
    (root / 'request.json').write_text(json.dumps({'language': 'zh'}), encoding='utf-8')
    baseline = write_svp(root / 'exports/voices.svp', model or make_svp_project())
    return baseline


def ustx_project():
    def note(position, tone, lyric):
        return {'position': position, 'duration': 480, 'tone': tone, 'lyric': lyric,
                'pitch': {'data': [{'x': -40.0, 'y': 0.0}, {'x': 22.0, 'y': -4.5}], 'snap_first': True},
                'vibrato': {'length': 56, 'period': 175, 'depth': 21},
                'phoneme_overrides': [{'index': 0, 'phoneme': 'no', 'offset': 12}],
                'phoneme_expressions': [{'index': 0, 'abbr': 'vol', 'value': 82}]}

    return {
        'ustx_version': '0.10', 'resolution': 480,
        'tempos': [{'position': 0, 'bpm': 120}, {'position': 1200, 'bpm': 60}],
        'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4},
                            {'bar_position': 1, 'beat_per_bar': 3, 'beat_unit': 4}],
        'tracks': [
            {'track_name': 'Lead', 'singer': 'A', 'phonemizer': 'P', 'mute': False,
             'renderer_settings': {'renderer': 'CLASSIC', 'resampler': 'builtin'}},
            {'track_name': 'Harmony', 'singer': 'B', 'phonemizer': 'Q', 'mute': True},
            {'track_name': 'Backing', 'volume': -2},
        ],
        'voice_parts': [
            {'track_no': 0, 'position': 480, 'duration': 1920, 'notes': [note(120, 60, 'no'), note(960, 62, '012')],
             'curves': [
                 {'abbr': 'pitd', 'xs': [-12, 109, 987, 1379], 'ys': [9, -14, 47, 2], 'future_meta': 'off'},
                 {'abbr': 'dyn', 'xs': [0, 42, 1235], 'ys': [-6, 4, 13]},
                 {'abbr': 'velc', 'xs': [0, 480], 'ys': [100, 108]},
             ]},
            {'track_no': 0, 'position': 3100, 'duration': 960, 'notes': [note(0, 64, '春')]},
            {'track_no': 1, 'position': 480, 'duration': 960, 'notes': [note(120, 67, 'no')]},
        ],
        'wave_parts': [{'track_no': 2, 'position': 36, 'relative_path': 'media/backing.wav',
                        'file_duration_ms': 7000, 'skip_ms': 35.0, 'trim_ms': 55.0}],
        'custom': {'voice_color_alias': 'yes'},
    }


def write_ustx_source(directory, data):
    from vwa.formats.ustx_tuning import encode

    source = Path(directory) / 'source.ustx'
    source.write_bytes(encode(data, b'\xef\xbb\xbf').replace(b"lyric: '012'", b"lyric: 012"))
    return source


AUDIO = 'Project/Audio/demo.wav'


EXTRA = 'Project/Additional/source.bin'


def vpr_note(pos, duration, pitch, lyric):
    return {'pos': pos, 'duration': duration, 'number': pitch, 'lyric': lyric, 'phoneme': 'a',
            'isProtected': True, 'exp': {'accent': 70}, 'vibrato': {
                'type': 1, 'duration': duration // 2, 'depths': [{'pos': 0, 'value': 35}],
                'rates': [{'pos': 0, 'value': 30}]}}


def vpr_project():
    from vwa.formats.vpr_adapter import DYN, PBS, PIT

    return {
        'version': {'major': 6, 'minor': 5, 'revision': 1}, 'vender': 'Fixture',
        'masterTrack': {'tempo': {'global': {'isEnabled': False, 'value': 19000},
                                 'events': [{'pos': 0, 'value': 12000}, {'pos': 1200, 'value': 6000}]},
                        'timeSig': {'events': [{'bar': 0, 'numer': 4, 'denom': 4},
                                               {'bar': 1, 'numer': 3, 'denom': 4}]}},
        'voices': [{'compID': 'fixture-vocaloid', 'name': 'Fixture voice'}],
        'tracks': [
            {'type': 1, 'name': 'Audio', 'parts': [{'pos': 0, 'wav': {'name': 'demo.wav', 'originalName': 'inst.wav'}}]},
            {'type': 0, 'name': 'Lead', 'audioEffects': [{'id': 'existing'}], 'parts': [
                {'pos': 480, 'duration': 1920, 'voice': {'compID': 'fixture-vocaloid'},
                 'notes': [vpr_note(120, 480, 60, '青'), vpr_note(960, 480, 63, '空')],
                 'controllers': [
                     {'name': DYN, 'events': [{'pos': 0, 'value': 67}, {'pos': 240, 'value': 62},
                                              {'pos': 600, 'value': 74}], 'isFolded': True},
                     {'name': PIT, 'events': [{'pos': 80, 'value': 29}, {'pos': 430, 'value': -88},
                                              {'pos': 780, 'value': 36}]},
                     {'name': PBS, 'events': [{'pos': 0, 'value': 2}, {'pos': 360, 'value': 5}]},
                     {'name': 'brightness', 'events': [{'pos': 360, 'value': 74}]},
                 ]},
                {'pos': 3200, 'duration': 480, 'voice': {'compID': 'fixture-vocaloid'},
                 'notes': [vpr_note(0, 360, 65, '春')], 'controllers': None},
            ]},
            {'type': 2, 'name': 'AI', 'parts': [
                {'pos': 480, 'duration': 1920, 'aiVoice': {'compID': 'fixture-ai', 'langIDs': [0]},
                 'notes': [{**vpr_note(120, 480, 67, '青'), 'aiExp': {'pitchFine': 13},
                            'isAiVibratoEnabled': True,
                            'directPitches': [{'pos': 0, 'value': 'ZeroPitch'}, {'pos': 190, 'value': 35}]}]},
            ]},
        ],
        'unknownFutureFields': {'comment': '保留'},
    }


def write_vpr_source(path, data):
    from vwa.formats.vpr_adapter import SEQUENCE

    with io.BytesIO() as sound:
        with wave.open(sound, 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * 800)
        audio = sound.getvalue()
    with ZipFile(path, 'w', compression=ZIP_DEFLATED) as z:
        z.comment = b'fixture archive metadata'
        z.writestr(SEQUENCE, json.dumps(data, ensure_ascii=False).encode('utf-8-sig'))
        info = ZipInfo(AUDIO, date_time=(2024, 6, 12, 10, 0, 0))
        info.compress_type = ZIP_STORED
        info.comment = b'embedded audio unchanged'
        z.writestr(info, audio)
        z.writestr(EXTRA, bytes(range(256)) * 12)
    return path


def write_vsqx_fixture(path, version, *, with_audio=False):
    tick, duration, key, lyric, phoneme, name, part, bank, controller, value = (
        ('posTick', 'durTick', 'noteNum', 'lyric', 'phnms', 'trackName', 'musicalPart', 'vBS', 'mCtrl', 'attr')
        if version == 3 else ('t', 'dur', 'n', 'y', 'p', 'name', 'vsPart', 'bs', 'cc', 'v'))
    measure, numer, denom, bpm = ('posMes', 'nume', 'denomi', 'bpm') if version == 3 else ('m', 'nu', 'de', 'v')
    dyn, pit, pbs, other = ('DYN', 'PIT', 'PBS', 'BRE') if version == 3 else ('D', 'P', 'S', 'B')
    style = 'noteStyle' if version == 3 else 'nStyle'

    def note(start, length, pitch, words, phones, lock=0):
        return (f'<note><{tick}>{start}</{tick}><{duration}>{length}</{duration}>'
                f'<{key}>{pitch}</{key}><{lyric}><![CDATA[{words}]]></{lyric}>'
                f'<{phoneme} lock="{lock}"><![CDATA[{phones}]]></{phoneme}>'
                f'<{style}><{value} id="vibLen">0</{value}></{style}></note>')

    def control(at, identity, amount):
        return (f'<{controller}><{tick}>{at}</{tick}>'
                f'<{value} id="{identity}">{amount}</{value}></{controller}>')

    def track(index, title, notes, controls=''):
        return (f'<vsTrack><{name}>{title}</{name}><{part}><{tick}>3120</{tick}><playTime>2840</playTime>'
                f'<singer><{tick}>0</{tick}><{bank}>0</{bank}></singer>'
                f'{controls}{notes}<future:part index="{index}"/></{part}></vsTrack>')

    editable = track(0, 'Lead', note(120, 780, 60, 'ま', 'm a') + note(1700, 480, 63, 'そ', 's o', lock=1))
    controls = ''.join(control(at, identity, amount) for at, identity, amount in
                       ((0, pbs, 2), (0, dyn, 64), (47, pit, 22), (190, other, 31),
                        (248, pit, -157), (460, pbs, 5), (772, pit, 48)))
    controlled = track(1, 'Harmony', note(120, 780, 67, 'ら', '4 a') + note(1320, 600, 65, 'る', '4 M'), controls)
    audio = (f'<stTrack><wavPart><{tick}>2880</{tick}><playTime>1800</playTime>'
             '<filePath><![CDATA[伴奏.wav]]></filePath></wavPart></stTrack>') if with_audio else ''
    xml = (f'<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
           f'<vsq{version} xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq{version}/" xmlns:future="urn:fixture">'
           '<!--fixture annotation--><vVoiceTable><future:bank>keep</future:bank></vVoiceTable>'
           '<mixer><future:effect k="x"/></mixer>'
           f'<masterTrack><resolution>960</resolution><preMeasure>1</preMeasure>'
           f'<timeSig><{measure}>0</{measure}><{numer}>3</{numer}><{denom}>4</{denom}></timeSig>'
           f'<timeSig><{measure}>2</{measure}><{numer}>7</{numer}><{denom}>8</{denom}></timeSig>'
           f'<tempo><{tick}>0</{tick}><{bpm}>12000</{bpm}></tempo>'
           f'<tempo><{tick}>3840</{tick}><{bpm}>9600</{bpm}></tempo></masterTrack>'
           f'{editable}{controlled}{audio}</vsq{version}>\n')
    path.write_bytes(xml.encode('utf-8-sig'))
    return path


def sample_svp_dict():
    quarter = 705_600_000
    notes = [
        {'onset': quarter * 0, 'duration': quarter, 'lyrics': '你', 'pitch': 60, 'phonemes': '', 'attributes': {}},
        {'onset': quarter * 1, 'duration': quarter, 'lyrics': '好', 'pitch': 62, 'phonemes': '', 'attributes': {}},
        {'onset': quarter * 2, 'duration': quarter, 'lyrics': '世', 'pitch': 64, 'phonemes': '', 'attributes': {}},
        {'onset': quarter * 3, 'duration': quarter, 'lyrics': '界', 'pitch': 67, 'phonemes': '', 'attributes': {}},
    ]
    return {
        'version': 152,
        'time': {
            'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
            'tempo': [{'position': 0, 'bpm': 120.0}],
        },
        'library': [],
        'tracks': [{
            'name': 'Lead',
            'dispColor': 'ff58b4ff',
            'dispOrder': 0,
            'renderEnabled': True,
            'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
            'mainGroup': {
                'name': 'main',
                'uuid': '00000000-0000-0000-0000-000000000001',
                'parameters': {
                    'pitchDelta': {'mode': 'cubic', 'points': []},
                    'vibratoEnv': {'mode': 'cubic', 'points': []},
                    'loudness': {'mode': 'cubic', 'points': []},
                    'tension': {'mode': 'cubic', 'points': []},
                    'breathiness': {'mode': 'cubic', 'points': []},
                    'voicing': {'mode': 'cubic', 'points': []},
                    'gender': {'mode': 'cubic', 'points': []},
                },
                'notes': notes,
            },
            'mainRef': {
                'groupID': '00000000-0000-0000-0000-000000000001',
                'blickAbsoluteBegin': 0,
                'blickAbsoluteEnd': -1,
                'blickOffset': 0,
                'pitchOffset': 0,
                'isInstrumental': False,
                'database': {'name': '', 'language': 'mandarin', 'phoneset': 'xsampa'},
                'audio': {'filename': '', 'duration': 0},
            },
            'groups': [],
        }],
    }
