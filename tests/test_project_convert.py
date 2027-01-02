"""L0 unit & native inspection tests for the standalone Project Format Converter service."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

import mido

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src' if (APP / 'src').is_dir() else APP
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.formats import project_convert_service as svc
from vwa.formats.project_score_reader import read_score


def _sample_svp(path: Path, *, version: int = 122, two_tracks: bool = True) -> Path:
    blick = 705_600_000 // 480
    tracks = [
        {
            'name': '主唱 Lead',
            'mainRef': {'isInstrumental': False, 'blickOffset': 0},
            'mainGroup': {
                'notes': [
                    {'onset': 0, 'duration': 480 * blick, 'pitch': 60, 'lyrics': '梦'},
                    {'onset': 480 * blick, 'duration': 480 * blick, 'pitch': 62, 'lyrics': '灯'},
                    {'onset': 960 * blick, 'duration': 480 * blick, 'pitch': 64, 'lyrics': '笼'},
                ],
                'parameters': {
                    'pitchDelta': {'mode': 'linear', 'points': [0, 0, 240 * blick, 35, 480 * blick, 0]},
                },
            },
        },
    ]
    if two_tracks:
        tracks.append({
            'name': '和声 Harmony',
            'mainRef': {'isInstrumental': False, 'blickOffset': 0},
            'mainGroup': {
                'notes': [
                    {'onset': 0, 'duration': 480 * blick, 'pitch': 64, 'lyrics': '梦'},
                    {'onset': 480 * blick, 'duration': 480 * blick, 'pitch': 67, 'lyrics': '灯'},
                ],
                'parameters': {},
            },
        })
    tracks.append({
        'name': '伴奏 Inst',
        'mainRef': {'isInstrumental': True, 'audio': {'filename': 'inst.wav'}},
        'mainGroup': {'notes': []},
    })
    doc = {
        'version': version,
        'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}], 'tempo': [{'position': 0, 'bpm': 128}]},
        'library': [],
        'tracks': tracks,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


def _sample_ufdata(path: Path) -> Path:
    doc = {
        'formatVersion': 1,
        'project': {
            'name': 'UF Sample',
            'tracks': [
                {
                    'name': 'Lead',
                    'notes': [
                        {'key': 60, 'tickOn': 0, 'tickOff': 480, 'lyric': 'あ'},
                        {'key': 62, 'tickOn': 480, 'tickOff': 960, 'lyric': 'い'},
                    ],
                    'pitch': {'ticks': [0, 240, 480], 'values': [60.0, 60.5, 60.0], 'isAbsolute': True},
                }
            ],
            'timeSignatures': [{'measurePosition': 0, 'numerator': 4, 'denominator': 4}],
            'tempos': [{'tickPosition': 0, 'bpm': 120.0}],
            'measurePrefix': 0,
        },
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    return path


def _sample_vsqx(path: Path) -> Path:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<vsq4 xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq4/">\n'
        '  <masterTrack>\n'
        '    <resolution>480</resolution>\n'
        '    <preMeasure>1</preMeasure>\n'
        '    <timeSig><m>0</m><nu>4</nu><de>4</de></timeSig>\n'
        '    <tempo><t>0</t><v>13200</v></tempo>\n'
        '  </masterTrack>\n'
        '  <vsTrack>\n'
        '    <tNo>0</tNo>\n'
        '    <name><![CDATA[Lead]]></name>\n'
        '    <vsPart>\n'
        '      <t>1920</t><playTime>3840</playTime>\n'
        '      <singer><t>0</t><bs>0</bs><pc>0</pc></singer>\n'
        '      <cc><t>0</t><v id="S">2</v></cc>\n'
        '      <cc><t>240</t><v id="P">1024</v></cc>\n'
        '      <note><t>0</t><dur>480</dur><n>60</n><v>64</v><y><![CDATA[あ]]></y><p><![CDATA[a]]></p></note>\n'
        '      <note><t>480</t><dur>480</dur><n>62</n><v>64</v><y><![CDATA[い]]></y><p><![CDATA[i]]></p></note>\n'
        '    </vsPart>\n'
        '  </vsTrack>\n'
        '</vsq4>\n'
    )
    path.write_text(xml, encoding='utf-8')
    return path


def _sample_midi(path: Path) -> Path:
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage('track_name', name='Melody', time=0))
    track.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(116), time=0))
    track.append(mido.MetaMessage('lyrics', text='la', time=0))
    track.append(mido.Message('note_on', note=60, velocity=90, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=480))
    track.append(mido.MetaMessage('lyrics', text='ra', time=0))
    track.append(mido.Message('note_on', note=64, velocity=90, time=0))
    track.append(mido.Message('note_off', note=64, velocity=0, time=480))
    mid.save(str(path))
    return path


def _mixed_lyric_midi(path):
    midi = mido.MidiFile(type=1, ticks_per_beat=480, charset='latin1')
    fixtures = (
        [('lyrics', '唱', 'utf-8', 0), ('lyrics', '-', 'utf-8', 2), ('lyrics', '+', 'utf-8', 1),
         ('lyrics', 'かな', 'shift_jis', 2), ('text', '你好', 'gbk', 1),
         ('lyrics', '－', 'utf-8', 4), ('lyrics', '−', 'utf-8', 0), ('lyrics', '—', 'utf-8', 0),
         ('lyrics', '―', 'utf-8', 0), ('lyrics', 're-entry', 'utf-8', 0)],
        [('text', '-', 'utf-8', 1), ('text', '+', 'utf-8', 0), ('text', '歌', 'utf-8', 2)],
    )
    for index, fixture in enumerate(fixtures):
        track = mido.MidiTrack([mido.MetaMessage('track_name', name=f'Voice {index + 1}')])
        midi.tracks.append(track)
        last = 0
        for row, (kind, lyric, encoding, early) in enumerate(fixture):
            onset = 20 + 120 * row
            if row == 0:
                # A metadata text event at the exact note position must not
                # defeat a slightly early lyric, even on a text-only track.
                track.append(mido.MetaMessage('text', text='@KMIDI KARAOKE FILE'))
            track.append(mido.MetaMessage(kind, text=lyric.encode(encoding).decode('latin1'),
                                          time=onset - early - last))
            if row == 0:
                track.append(mido.MetaMessage('text', text='Title: Sample', time=early))
                early = 0
            if index == 0 and row == 1:
                track.append(mido.MetaMessage('text', text='An exact text event', time=early))
                early = 0
            track.append(mido.Message('note_on', note=60 + row, velocity=90, time=early))
            track.append(mido.Message('note_off', note=60 + row, time=60))
            last = onset + 60
    midi.save(str(path))
    return [[row[1] for row in track] for track in fixtures]


class ProjectConvertServiceTests(unittest.TestCase):
    def test_ccs_ja_syllables_and_controls_without_runtime(self):
        from types import SimpleNamespace
        from vwa.formats.project_convert_compat import ccs_lyric, detect_tracks_language

        tokens = ('a na ta no hi to mi wa shi tsu chi fu ji zu si ti tu hu n nn wo '
                  'kya sha cha nya hya mya rya gya ja bya pya fa fi fe fo va vi vu ve vo tto kka '
                  'so me do go be - ー キ あ br R sil sp pau ap hello').split()
        expected = ('あ な た の ひ と み わ し つ ち ふ じ ず し ち つ ふ ん ん を '
                    'きゃ しゃ ちゃ にゃ ひゃ みゃ りゃ ぎゃ じゃ びゃ ぴゃ ふぁ ふぃ ふぇ ふぉ ゔぁ ゔぃ ゔ ゔぇ ゔぉ っと っか '
                    'そ め ど ご べ ー ー キ あ br R sil sp pau ap hello').split()
        self.assertEqual([ccs_lyric(t) for t in tokens], expected)
        for text, lang in ((tokens[:8], 'ja'), ('hello world no hi to me'.split(), 'en')):
            track = SimpleNamespace(note_list=[SimpleNamespace(lyric=t) for t in text])
            self.assertEqual(detect_tracks_language([track]), lang)

    def test_ccs_conversion_cancel_removes_partial_companions(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            payload = {
                'output_dir': tmp, 'source_format': 'ustx', 'target_format': 'ccs',
                'options': {'include_instrumental': True},
                'planned_outputs': [{'path': str(root / 'song.ccs')}],
            }

            def worker(_cmd, request, **kwargs):
                (Path(request['audio_dir']) / 'vwa-ccs-0.wav').write_bytes(b'partial')
                raise InterruptedError('cancelled')

            with self.assertRaises(InterruptedError):
                svc._run_conversion_batch(payload, runner=worker)
            self.assertEqual(list(root.iterdir()), [])

    def test_midi_lyrics_use_event_bytes_and_note_positions(self):
        with tempfile.TemporaryDirectory(prefix='vwa-midi-lyrics-', ignore_cleanup_errors=True) as tmp:
            source = Path(tmp) / 'mixed.mid'
            expected = _mixed_lyric_midi(source)
            score = read_score(source)
            by_track = [[note['lyric'] for note in score['notes'] if note['track_index'] == i]
                        for i in range(len(expected))]
            self.assertEqual(by_track, expected)
            self.assertEqual([t['lyric_count'] for t in score['tracks']], [10, 3])

    def test_midi_to_svp_preserves_holds_through_libresvip(self):
        if not svc.catalog()['runtimeAvailable']:
            self.skipTest('LibreSVIP required; set VWA_EXPORT_RUNTIME to the existing export runtime')
        from vwa.formats.project_io import read_source

        with tempfile.TemporaryDirectory(prefix='vwa-midi-svp-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = root / 'mixed.mid'
            preserved = _mixed_lyric_midi(source)
            source_bytes = source.read_bytes()
            for mode in ('adapt', 'raw'):
                with self.subTest(mode=mode):
                    output, = svc.convert_project_file(source, 'svp', root / mode,
                        {'lyric_mode': mode})['outputs']
                    self.assertTrue(output['verified'], output)
                    self.assertEqual(output['outputNotes'], 13)
                    project = read_source(output['path']).data
                    notes = [row['mainGroup']['notes'] for row in project['tracks']]
                    expected = [[('-' if mode == 'adapt' and word in '－−—―' else word)
                                 for word in row] for row in preserved]
                    self.assertEqual([[note['lyrics'] for note in row] for row in notes], expected)
                    for row in notes:
                        for note in row:
                            if note['lyrics'] in ('-', '+', '－', '−', '—', '―'):
                                self.assertNotIn(note.get('phonemes', ''), ('l a', 'la', 'a'))
            self.assertEqual(source.read_bytes(), source_bytes)

    def test_catalog_groups_and_acep_export(self):
        from vwa.formats.conversion_registry import FORMAT_SPECS
        import subprocess
        cat = svc.catalog()
        core_out = {row['id'] for row in cat['outputCoreFormats']}
        lyrics_out = {row['id'] for row in cat['outputLyricsFormats']}
        ext_out = {row['id'] for row in cat['outputExtendedFormats']}
        readable = {row['id'] for row in cat['inputFormats']}

        self.assertEqual(core_out, {s.id for s in FORMAT_SPECS if s.group == 'core' and s.can_write})
        self.assertEqual(lyrics_out, {s.id for s in FORMAT_SPECS if s.group == 'lyrics' and s.can_write})
        self.assertEqual(ext_out, {s.id for s in FORMAT_SPECS if s.group == 'extended' and s.can_write})
        self.assertTrue({'tlpx', 'tlp', 'ust', 'musicxml'}.issubset(ext_out))
        self.assertIn('acep', readable)
        self.assertIn('acep', core_out)
        # Importing service in a clean process must never eagerly pull LibreSVIP or PySide6
        probe = (
            "import sys; "
            f"sys.path.insert(0, {str((Path(__file__).resolve().parents[1] / 'src'))!r}); "
            "import vwa.formats.project_convert_service; "
            "assert 'libresvip' not in sys.modules and 'PySide6' not in sys.modules"
        )
        subprocess.run([sys.executable, '-B', '-c', probe], check=True)

    def test_vprx_native_inspection_keeps_track_identity_and_timing(self):
        from vwa.chorus.chorus_project import Score
        from vwa.formats.project_io import read_source
        from vwa.state.ui_state import classify_dropped_files

        document = {
            'version': {'major': 7, 'minor': 0, 'revision': 0},
            'masterTrack': {'tempo': {'events': [{'pos': 0, 'value': 12000}]}},
            'tracks': [{'type': 0, 'name': 'Lead', 'voice': {'compID': 'fixture', 'langID': 4},
                        'parts': [{'pos': 480, 'duration': 960,
                                   'notes': [{'pos': 480, 'duration': 480, 'number': 61, 'lyric': '青',
                                              'directPitches': [{'pos': 1, 'value': 5}, {'pos': 240, 'value': 17}]}]}]}],
        }
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / 'sample.vprx'
            with ZipFile(path, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps(document))
            self.assertEqual(svc.detect_format(path), 'vprx')
            info = svc.inspect_project_file(path)
            self.assertEqual(info['totalNotes'], 1)
            self.assertTrue(info['tracks'][0]['hasPitch'])
            self.assertEqual(read_source(path).data, document)
            note = Score.read(path).lanes[0].notes[0]
            self.assertEqual((note.start, note.end, note.pitch, note.lyric), (1., 1.5, 61, '青'))
            self.assertEqual(classify_dropped_files([path])['category'], 'vocal_project')

    def test_native_inspection_svp_sv2_ufdata_and_midi(self):
        with tempfile.TemporaryDirectory(prefix='vwa-conv-l0-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            svp = _sample_svp(root / 'demo.svp', version=122)
            info = svc.inspect_project_file(svp)
            self.assertEqual(info['format'], 'svp')
            self.assertEqual(info['engineSource'], 'native')
            self.assertFalse(info['sv2'])
            self.assertEqual(info['vocalTrackCount'], 2)
            self.assertEqual(info['instrumentalTrackCount'], 1)
            self.assertEqual(info['totalNotes'], 5)
            self.assertTrue(info['tracks'][0]['hasPitch'])
            self.assertTrue(info['tracks'][0]['hasLyrics'])

            sv2 = _sample_svp(root / 'demo_sv2.svp', version=189, two_tracks=False)
            info2 = svc.inspect_project_file(sv2)
            self.assertTrue(info2['sv2'])
            self.assertIn('SV2', info2['formatVersion'])
            self.assertTrue(any('Synthesizer V 2' in s for s in info2['sourceNotes']))

            uf = _sample_ufdata(root / 'demo.ufdata')
            info_uf = svc.inspect_project_file(uf)
            self.assertEqual(info_uf['format'], 'ufdata')
            self.assertEqual(info_uf['totalNotes'], 2)
            self.assertTrue(info_uf['tracks'][0]['hasPitch'])

            vsqx = _sample_vsqx(root / 'demo.vsqx')
            info_vsqx = svc.inspect_project_file(vsqx)
            self.assertEqual(info_vsqx['format'], 'vsqx')
            self.assertEqual(info_vsqx['totalNotes'], 2)
            self.assertTrue(info_vsqx['tracks'][0]['hasPitch'])
            self.assertTrue(info_vsqx['tracks'][0]['hasLyrics'])

            mid = _sample_midi(root / 'demo.mid')
            info_mid = svc.inspect_project_file(mid)
            self.assertEqual(info_mid['format'], 'mid')
            self.assertEqual(info_mid['tempoSummary'], '116 BPM')
            self.assertEqual(info_mid['totalNotes'], 2)
            self.assertTrue(info_mid['tracks'][0]['hasLyrics'])

    def test_precheck_warnings_and_non_clobbering_plan(self):
        with tempfile.TemporaryDirectory(prefix='vwa-plan-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            svp = _sample_svp(root / '测试工程.svp', version=122)
            info = svc.inspect_project_file(svp)

            # Multi-track to LRC without split should warn
            w_lrc = svc.build_precheck_warnings(info, 'lrc', {'selected_tracks': [0, 1], 'split_tracks': False})
            self.assertTrue(any('单轨歌词' in w for w in w_lrc), w_lrc)

            # Target UFData should advise about instrumental omission & ACE compatibility
            w_uf = svc.build_precheck_warnings(info, 'ufdata', {'selected_tracks': [0], 'include_instrumental': True})
            self.assertTrue(any('伴奏' in w for w in w_uf), w_uf)
            self.assertTrue(any('ACE Studio' in w for w in w_uf), w_uf)

            # Output planning never clobbers source or existing files and sanitizes illegal chars
            same = svc.plan_output_paths(svp, 'svp', root)
            self.assertNotEqual(Path(same[0]['path']).resolve(), svp.resolve())
            self.assertTrue(same[0]['fileName'].endswith('_2.svp'))

            split = svc.plan_output_paths(
                svp, 'ustx', root, vocal_track_names=['Lead:A/B', 'Harmony*1'], split_tracks=True,
            )
            self.assertEqual(len(split), 2)
            self.assertNotIn(':', split[0]['fileName'])
            self.assertNotIn('/', split[0]['fileName'])
            self.assertNotIn('*', split[1]['fileName'])

            self.assertTrue(svc.plan_output_paths(svp, 'acep', root)[0]['fileName'].endswith('.acep'))

    def test_svp_native_envelope_keeps_bom_and_mixed_trailer(self):
        from vwa.formats import svp_adapter

        doc = {'version': 126, 'time': {}, 'tracks': []}
        for tail in (b'\0\r\n', b'\r\n\0', b'\0\0', b'', b'\r\n'):
            raw = json.dumps(doc).encode('utf-8-sig') + tail
            self.assertEqual(svp_adapter.read(raw), doc)
            self.assertEqual(svp_adapter.encode(doc, raw), raw)
            edited = {**doc, 'extension': 1}
            saved = svp_adapter.encode(edited, raw)
            self.assertTrue(saved.startswith(b'\xef\xbb\xbf'))
            self.assertEqual(saved[len(svp_adapter.json_payload(saved)):], tail)
            self.assertEqual(svp_adapter.read(saved), edited)
        with self.assertRaises(ValueError):
            svp_adapter.read(json.dumps(doc).encode() + b'\0\ncorrupt\0')

    def test_native_midi_selection_keeps_events_and_rejects_shared_state(self):
        import mido
        with tempfile.TemporaryDirectory(prefix='vwa-event-midi-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = root / 'source.mid'
            mf = mido.MidiFile(type=1, ticks_per_beat=960, charset='latin1')
            mf.add_track('clock').extend([
                mido.MetaMessage('time_signature', numerator=5, denominator=8),
                mido.MetaMessage('set_tempo', tempo=470000, time=240),
                mido.MetaMessage('marker', text='cue'),
            ])
            for channel, velocity in ((2, 55), (4, 88)):
                track = mf.add_track(f'Track {channel}')
                track.extend([
                    mido.Message('program_change', program=14, channel=channel),
                    mido.Message('control_change', control=64, value=127, channel=channel, time=9),
                    mido.Message('note_on', note=60, velocity=velocity, channel=channel, time=1),
                    mido.Message('pitchwheel', pitch=99, channel=channel, time=11),
                    mido.Message('note_off', note=60, velocity=30, channel=channel, time=12),
                ])
            mf.save(source)
            original = source.read_bytes()
            info = svc.inspect_project_file(source)
            self.assertEqual(info['meterSummary'], '5/8')
            warnings = svc.build_precheck_warnings(info, 'ustx')
            self.assertTrue(any('力度 2 档' in w and '弯音 2 条' in w and '控制器' in w for w in warnings))
            all_tracks, = svc.convert_project_file(source, 'mid', root / 'all')['outputs']
            self.assertTrue(all_tracks['byteIdentical'])
            self.assertEqual(Path(all_tracks['path']).read_bytes(), original)
            row, = svc.convert_project_file(source, 'mid', root / 'subset', {
                'selected_tracks': [1], 'pitch_mode': 'strip',
            })['outputs']
            self.assertEqual(row['retainedTracks'], [0, 2])
            self.assertEqual(row['removedPitchWheelEvents'], 1)
            inp, out = mido.MidiFile(source), mido.MidiFile(row['path'])
            self.assertEqual(out.ticks_per_beat, 960)
            self.assertEqual(list(out.tracks[0]), list(inp.tracks[0]))
            expected = [m for m in inp.tracks[2] if m.type != 'pitchwheel']
            expected[-2] = expected[-2].copy(time=23)
            self.assertEqual(list(out.tracks[1]), expected)
            self.assertEqual(source.read_bytes(), original)
            mf.tracks[1].append(mido.Message('control_change', control=7, value=99, channel=4))
            mf.save(source)
            # Wave U3 (PF-3/PF-5): source edited between inspect and convert is silently re-read,
            # and SMF Type 1 tracks sharing channels split cleanly without rejecting shared channels.
            refreshed = svc.convert_project_file(source, 'mid', root / 'stale', inspection=info)
            self.assertEqual(len(refreshed['outputs']), 1)
            shared = svc.convert_project_file(source, 'mid', root / 'shared', {'selected_tracks': [1]})
            self.assertEqual(len(shared['outputs']), 1)


    def test_exact_copy_preserves_bytes_name_suffix_and_source_directory(self):
        with tempfile.TemporaryDirectory(prefix='vwa-exact-copy-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            source = root / '模版.midi'
            original = b'MThd native data\x00\r\n'
            source.write_bytes(original)
            occupied = root / '模版_2.midi'
            occupied.write_bytes(b'other user file')
            receipt = svc.save_project_copy(source)
            row, = receipt['outputs']
            output = Path(row['path'])
            self.assertEqual(receipt['operation'], 'native_copy')
            self.assertEqual(row['validationLevel'], 'byte_identity')
            self.assertTrue(output.parent.samefile(root))
            self.assertEqual(output.name, '模版_3.midi')
            self.assertEqual(output.read_bytes(), original)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(occupied.read_bytes(), b'other user file')
            with self.assertRaises(InterruptedError):
                svc.save_project_copy(source, cancel=lambda: True)
            self.assertEqual(len(list(root.iterdir())), 3)

    def test_output_publication_never_overwrites_a_racing_writer(self):
        with tempfile.TemporaryDirectory(prefix='vwa-publish-', ignore_cleanup_errors=True) as tmp:
            pending, target = Path(tmp)/'.pending', Path(tmp)/'same.svp'
            pending.write_bytes(b'new')
            target.write_bytes(b'existing')
            with self.assertRaises(FileExistsError):
                svc.publish_new_file(pending, target)
            self.assertEqual(target.read_bytes(), b'existing')

    def test_split_is_staged_before_publish_and_never_overwrites(self):
        for scenario in ('failed readback', 'cancelled worker', 'late cancel', 'late claim', 'success'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                root = Path(tmp)
                first, second = root / 'lead.svp', root / 'harmony.svp'
                source = root / 'source.vprx'
                source.write_bytes(b'original')
                payload = {
                    'output_dir': str(root), 'source_format': 'vprx', 'target_format': 'svp',
                    'options': {'include_instrumental': True},
                    'planned_outputs': [{'path': str(path)} for path in (first, second)],
                }
                cancelled = False

                def worker(_cmd, request, **kwargs):
                    nonlocal cancelled
                    media = Path(request['audio_dir']) / 'vwa-vprx-0123456789abcdefabcd-1-1.wav'
                    media.write_bytes(b'audio')
                    for index, item in enumerate(request['planned_outputs']):
                        pending = Path(item['staged_path'])
                        self.assertEqual(pending.parent, root)
                        self.assertEqual(pending.suffix, '.svp')
                        self.assertFalse(first.exists())
                        if index == 1 and scenario == 'failed readback':
                            raise ValueError('failed second readback')
                        if index == 1 and scenario == 'cancelled worker':
                            raise InterruptedError('worker killed')
                        pending.write_bytes(str(index).encode())
                    if scenario == 'late claim':
                        second.write_bytes(b'prior')
                    cancelled = scenario == 'late cancel'
                    return {'outputs': [{'path': str(path), 'verified': True} for path in (first, second)]}

                def run():
                    return svc._run_conversion_batch(payload, runner=worker, cancel=lambda: cancelled)

                if scenario == 'success':
                    receipt = run()
                    self.assertEqual([path.read_bytes() for path in (first, second)], [b'0', b'1'])
                    self.assertEqual(Path(receipt['companionFiles'][0]).read_bytes(), b'audio')
                else:
                    error = {'failed readback': ValueError, 'cancelled worker': InterruptedError,
                             'late cancel': InterruptedError, 'late claim': FileExistsError}[scenario]
                    with self.assertRaises(error):
                        run()
                    self.assertFalse(first.exists())
                    if scenario == 'late claim':
                        self.assertEqual(second.read_bytes(), b'prior')
                    else:
                        self.assertFalse(second.exists())
                    self.assertFalse(list(root.glob('vwa-convert-media-*')))
                self.assertFalse(list(root.glob('.vwa-stage-*')))
                self.assertEqual(source.read_bytes(), b'original')

    def test_vsqx_language_options_and_still_image_detection(self):
        """Regression tests for ISS-006 (still image detection) and ISS-007 (Japanese VSQX voice)."""
        from vwa.formats import project_exports
        from vwa.delivery import video_mixdown

        ja_opts = project_exports.project_output_options('vsqx', 'ja')
        self.assertEqual(ja_opts.get('default_lang_id'), 0)
        self.assertEqual(ja_opts.get('default_singer_name'), 'VY1V4')

        en_opts = project_exports.project_output_options('vsqx', 'en')
        self.assertEqual(en_opts.get('default_lang_id'), 1)

        zh_opts = project_exports.project_output_options('vsqx', 'zh')
        self.assertNotEqual(zh_opts.get('default_lang_id'), 0)

        self.assertTrue(video_mixdown._is_still_image(Path('cover.PNG')))
        self.assertTrue(video_mixdown._is_still_image(Path('cover.jpg')))
        self.assertFalse(video_mixdown._is_still_image(Path('source.mp4')))
        self.assertFalse(video_mixdown._is_still_image(Path('clip.mkv')))

    def test_ufdata_pitch_normalization_and_verification(self):
        """UFData conversion writes strict-monotonic ticks with null breaks instead of 0/duplicate pairs."""
        from types import SimpleNamespace
        from vwa.formats.acep_adapter import _uf_curve
        from vwa.formats.project_convert_compat import (
            extract_ufdata_pitch_from_curve,
            normalize_ufdata_pitch,
            sanitize_ufdata_pitch_dict,
            verify_ufdata_pitch_output,
        )

        # 1) OpenSVIP ParamCurve (3/4 first bar = 1440 ticks) -> UFData v1 absolute pitch
        raw_curve = [
            SimpleNamespace(x=-192000, y=-100),
            SimpleNamespace(x=1920, y=-100),
            SimpleNamespace(x=1920, y=6000),
            SimpleNamespace(x=2160, y=6085),
            SimpleNamespace(x=2400, y=6000),
            SimpleNamespace(x=2400, y=-100),
            SimpleNamespace(x=3360, y=-100),
            SimpleNamespace(x=3360, y=6200),
            SimpleNamespace(x=3600, y=6130),
            SimpleNamespace(x=3600, y=-100),
            SimpleNamespace(x=1073741823, y=-100),
        ]
        rebuilt = extract_ufdata_pitch_from_curve(raw_curve, first_bar_tick=1440)
        self.assertEqual(
            rebuilt,
            {
                'ticks': [480, 720, 960, 961, 1920, 2160, 2161],
                'values': [60.0, 60.85, 60.0, None, 62.0, 61.3, None],
                'isAbsolute': True,
            },
        )
        self.assertIsNotNone(_uf_curve({'pitch': rebuilt}))

        # 2) Legacy LibreSVIP 0-break + duplicate-tick pitch -> cleaned UFData v1
        legacy = {
            'ticks': [480, 480, 720, 960, 960],
            'values': [0, 60.0, 60.85, 60.0, 0],
            'isAbsolute': True,
        }
        cleaned = sanitize_ufdata_pitch_dict(legacy)
        self.assertEqual(
            cleaned,
            {
                'ticks': [480, 720, 960, 961],
                'values': [60.0, 60.85, 60.0, None],
                'isAbsolute': True,
            },
        )

        # 3) normalize_ufdata_pitch restores dropped/malformed UFData pitch and passes read-back verification
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            uf_path = Path(tmp) / 'converted.ufdata'
            doc = {
                'formatVersion': 1,
                'project': {
                    'name': 'demo',
                    'measurePrefix': 0,
                    'tempos': [{'tickPosition': 0, 'bpm': 120.0}],
                    'timeSignatures': [{'measurePosition': 0, 'numerator': 3, 'denominator': 4}],
                    'tracks': [
                        {'name': 'Lead', 'notes': [{'key': 60, 'tickOn': 480, 'tickOff': 960, 'lyric': 'a'}], 'pitch': None},
                        {'name': 'Backing', 'notes': [{'key': 64, 'tickOn': 480, 'tickOff': 960, 'lyric': 'a'}], 'pitch': legacy},
                    ],
                },
            }
            uf_path.write_text(json.dumps(doc), encoding='utf-8')
            fake_project = SimpleNamespace(
                time_signature_list=[SimpleNamespace(bar_length=lambda: 1440.0)],
                track_list=[
                    SimpleNamespace(
                        note_list=[SimpleNamespace(start_pos=480, length=480, key_number=60)],
                        edited_params=SimpleNamespace(pitch=SimpleNamespace(points=SimpleNamespace(root=raw_curve))),
                    ),
                    SimpleNamespace(
                        note_list=[SimpleNamespace(start_pos=480, length=480, key_number=64)],
                        edited_params=SimpleNamespace(pitch=SimpleNamespace(points=SimpleNamespace(root=[]))),
                    ),
                ],
            )
            stats = normalize_ufdata_pitch(uf_path, fake_project, strip_pitch=False)
            self.assertEqual(stats['expected_tracks_with_pitch'], 1)
            self.assertEqual(stats['tracks_with_pitch'], 2)
            saved = json.loads(uf_path.read_text(encoding='utf-8'))
            verify_ufdata_pitch_output(saved, expected_tracks_with_pitch=1, strip_pitch=False)
            self.assertEqual(saved['project']['tracks'][0]['pitch'], rebuilt)
            self.assertEqual(saved['project']['tracks'][1]['pitch'], cleaned)

            # Strip mode clears pitch on every track
            normalize_ufdata_pitch(uf_path, fake_project, strip_pitch=True)
            stripped = json.loads(uf_path.read_text(encoding='utf-8'))
            verify_ufdata_pitch_output(stripped, expected_tracks_with_pitch=0, strip_pitch=True)
            self.assertIsNone(stripped['project']['tracks'][0]['pitch'])
            self.assertIsNone(stripped['project']['tracks'][1]['pitch'])

            # Verification rejects 0-break / duplicate-tick corruption
            corrupted = {
                'formatVersion': 1,
                'project': {'tracks': [{'name': 'Lead', 'notes': [], 'pitch': legacy}]},
            }
            with self.assertRaises(ValueError):
                verify_ufdata_pitch_output(corrupted, expected_tracks_with_pitch=1, strip_pitch=False)

    def test_acep_v30_mute_ramps_and_sampling_limit(self):
        from vwa.formats.project_convert_compat import (
            _UFDATA_PITCH_POINT_LIMIT,
            _extract_acep_track_pitch,
            _parse_acep_anchor_runs,
        )
        points = [0, 0, 1, 4, 2, 11, 5, 40, 6, 40.1, 7, 22, 8, 0]
        self.assertEqual(_parse_acep_anchor_runs(points), [[(5, 40), (6, 40.1)]])
        # Wave U3 (PF-5): huge ACEP pitch spans dynamically downsample to stay within point budget.
        pattern = {'parameters': {'pitchDelta': [{'type': 'anchor', 'points': [0, 60, 10**12, 61]}]}}
        pitch = _extract_acep_track_pitch({'patterns': [pattern]}, float)
        self.assertIsNotNone(pitch)
        self.assertLessEqual(len(pitch['ticks']), _UFDATA_PITCH_POINT_LIMIT)

    def test_native_acep_to_ufdata_preserves_anchor_and_string_data_pitch(self):
        """Native ACEP -> UFData handles ACEP2 absolute anchor curves (incl. >E4) and string data deltas."""
        from vwa.formats.acep_adapter import _uf_curve
        from vwa.formats.project_convert_compat import (
            build_ufdata_from_acep,
            verify_ufdata_pitch_output,
        )

        acep_doc = {
            'container': 'acep2',
            'project': {
                'version': 9,
                'tempos': [{'position': 0, 'bpm': 120.0}],
                'timeSignatures': [{'barPos': 0, 'numerator': 4, 'denominator': 4}],
                'tracks': [
                    {
                        'type': 'sing',
                        'name': 'AnchorLead',
                        'patterns': [
                            {
                                'pos': 480,
                                'clipPos': 0,
                                'clipDur': 1920,
                                'enabled': True,
                                'notes': [
                                    {'pos': 0, 'dur': 480, 'pitch': 68, 'lyric': 'あ', 'syllable': 'a'},
                                    {'pos': 480, 'dur': 480, 'pitch': 72, 'lyric': 'い'},
                                ],
                                'parameters': {
                                    # Absolute MIDI anchors above E4 (previously overflowed >12700 when treated as delta)
                                    'pitchDelta': [
                                        {'type': 'anchor', 'points': [0, 68.0, 240, 69.5, 480, 72.0, 720, 72.8, 960, 72.0]},
                                    ],
                                },
                            },
                            {
                                'pos': 2400,
                                'clipPos': 0,
                                'clipDur': 960,
                                'enabled': True,
                                'notes': [{'pos': 0, 'dur': 480, 'pitch': 60, 'lyric': 'う'}],
                                'parameters': {
                                    # Real ACE Studio string-encoded data deltas + vuv mask
                                    'pitchDelta': [
                                        {'type': 'data', 'offset': 0, 'values': ['0.500'] * 100 + ['1.250'] * 100},
                                    ],
                                    'vuv': [
                                        {'type': 'data', 'offset': 0, 'values': ['0.000'] * 50 + ['1.000'] * 150},
                                    ],
                                },
                            },
                        ],
                    },
                ],
            },
        }
        doc, stats = build_ufdata_from_acep(acep_doc, project_name='acep_demo', include_pitch=True)
        self.assertEqual(stats['total_notes'], 3)
        self.assertEqual(stats['tracks_with_pitch'], 1)
        verify_ufdata_pitch_output(doc, expected_tracks_with_pitch=1, strip_pitch=False)
        pitch = doc['project']['tracks'][0]['pitch']
        self.assertIsNotNone(_uf_curve({'pitch': pitch}))
        self.assertTrue(pitch['isAbsolute'])
        # Anchor segment (global 480..1440) keeps exact high-register absolute semitones (68..72.8)
        pairs = dict(zip(pitch['ticks'], pitch['values']))
        self.assertAlmostEqual(pairs[480], 68.0, places=3)
        self.assertAlmostEqual(pairs[720], 69.5, places=3)
        self.assertAlmostEqual(pairs[1200], 72.8, places=3)
        # String-encoded data segment (global 2400..2600): first 50 ticks masked by vuv=0, voiced starts at 2450
        self.assertNotIn(2410, pairs)
        self.assertAlmostEqual(pairs[2450], 60.5, places=2)
        self.assertAlmostEqual(pairs[2520], 61.25, places=2)

        # ACEP v24+ sparse curve format (type='curve', both list and dict forms, with null gap marker)
        acep_v24 = {
            'container': 'acep2',
            'project': {
                'version': 24,
                'tempos': [{'position': 0, 'bpm': 120.0}],
                'timeSignatures': [{'barPos': 0, 'numerator': 4, 'denominator': 4}],
                'tracks': [{
                    'type': 'sing',
                    'name': 'V24Lead',
                    'patterns': [{
                        'pos': 0, 'clipPos': 0, 'clipDur': 1920, 'enabled': True,
                        'notes': [{'pos': 0, 'dur': 960, 'pitch': 65, 'lyric': 'la'}],
                        'parameters': {
                            'pitchDelta': [
                                {'type': 'curve', 'points': [0, 65.0, 240, 66.25, 480, None, 600, 65.5, 960, 65.0]},
                            ],
                        },
                    }],
                }],
            },
        }
        v24_doc, v24_stats = build_ufdata_from_acep(acep_v24, project_name='acep_v24', include_pitch=True)
        self.assertEqual(v24_stats['tracks_with_pitch'], 1)
        verify_ufdata_pitch_output(v24_doc, expected_tracks_with_pitch=1, strip_pitch=False)
        v24_pairs = dict(zip(v24_doc['project']['tracks'][0]['pitch']['ticks'], v24_doc['project']['tracks'][0]['pitch']['values']))
        self.assertAlmostEqual(v24_pairs[0], 65.0, places=3)
        self.assertAlmostEqual(v24_pairs[240], 66.25, places=3)
        self.assertIsNone(v24_pairs[241])
        self.assertAlmostEqual(v24_pairs[600], 65.5, places=3)

        # Edge cases: pointsVUV with 0.0 unvoiced flag, overlapping runs null-break, duplicate tempos/meters
        from vwa.formats.project_convert_compat import _emit_ufdata_absolute_runs
        nested_pitch = _emit_ufdata_absolute_runs([
            [(480, 60.0), (960, 60.0)],
            [(500, 61.0), (900, 61.0)],
            [(2000, 62.0), (2400, 62.0)],
        ])
        self.assertEqual(
            nested_pitch,
            {'ticks': [480, 960, 961, 2000, 2400, 2401], 'values': [60.0, 60.0, None, 62.0, 62.0, None], 'isAbsolute': True},
        )
        acep_vuv_dup = {
            'container': 'acep2',
            'project': {
                'version': 24,
                'tempos': [{'position': 0, 'bpm': 120.0}, {'position': 0, 'bpm': 128.0}],
                'timeSignatures': [{'barPos': 0, 'numerator': 4, 'denominator': 4}, {'barPos': 0, 'numerator': 3, 'denominator': 4}],
                'tracks': [{
                    'type': 'sing',
                    'name': 'VuvLead',
                    'patterns': [{
                        'pos': 0, 'clipPos': 0, 'clipDur': 1920, 'enabled': True,
                        'notes': [{'pos': 0, 'dur': 480, 'pitch': 60, 'lyric': 'a'}],
                        'parameters': {
                            'pitchDelta': [{
                                'type': 'anchor',
                                'points': [0, 60.0, 200, 61.0, 400, 60.0],
                                'pointsVUV': [0, 0.0, 100, 1.0],
                            }],
                        },
                    }],
                }],
            },
        }
        vuv_doc, _ = build_ufdata_from_acep(acep_vuv_dup, project_name='vuv_dup', include_pitch=True)
        self.assertEqual(len(vuv_doc['project']['tempos']), 1)
        self.assertEqual(vuv_doc['project']['tempos'][0]['bpm'], 128.0)
        self.assertEqual(len(vuv_doc['project']['timeSignatures']), 1)
        vuv_ticks = vuv_doc['project']['tracks'][0]['pitch']['ticks']
        self.assertGreaterEqual(vuv_ticks[0], 100)


class AceBridgeTests(unittest.TestCase):
    def test_hold_and_error_contract(self):
        from vwa.formats import ace_bridge as ace
        for bad in ('', '{}', '{"ok":false}', '{"error":"failed"}'):
            with self.assertRaises(RuntimeError):
                ace._response(bad)
        self.assertTrue(ace._response('banner\n{"ok":true}')['ok'])
        track = {'notes': [{'tickOn': 0, 'key': 60}],
                 'pitch': {'ticks': [0, 480], 'values': [60, None], 'isAbsolute': True}}
        self.assertEqual(ace.pitch_points(track, 0, 960), [[0, 60], [479, 60], [480, None]])

    def test_track_isolation_failure_and_cancellation(self):
        from vwa.formats import ace_bridge as ace

        for mode in ('ok', 'empty', 'occupied', 'mismatch', 'cancel', 'switched', 'bad_ack'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                path = _sample_ufdata(Path(temp) / 'song.ufdata')
                doc = json.loads(path.read_bytes())
                tracks = doc['project']['tracks']
                tracks.append(dict(tracks[0], name='Harmony'))
                path.write_text(json.dumps(doc), encoding='utf8')
                written = []
                created = []
                placed = []
                current = ['target']

                def call(*args):
                    op = args[:2]
                    if op == ('app', 'status'):
                        return {'state': 'bridge-ready', 'projectUuid': current[0]}
                    if op == ('track', 'create'):
                        created.append(args[-1])
                        return {'trackIndex': len(created) + 4}
                    uid = str(len(created))
                    if op == ('clip', 'list'):
                        if mode == 'empty' or (mode != 'occupied' and uid not in placed):
                            return {'clips': []}
                        return {'clips': [{'clipUuid': uid, 'clipType': 'sing', 'dur': 1000}]}
                    if op == ('import', 'file'):
                        self.assertEqual(args[args.index('--with-tempo') + 1], 'false')
                        self.assertEqual(args[args.index('--with-time-signatures') + 1], 'false')
                        self.assertEqual(args[args.index('--pos') + 1], '1.1.0')
                        placed.append(uid)
                        return {'clipUuid': uid}
                    if op == ('clip', 'note-content'):
                        return {'notes': [{'pos': 0, 'pitch': 60}, {'pos': 480, 'pitch': 63 if mode == 'mismatch' else 62}]}
                    self.assertEqual(op, ('vocalpitch', 'write'))
                    self.assertEqual(args[3], uid)
                    written.append(uid)
                    return {'pointsWritten': 0} if mode == 'bad_ack' else {'ok': True}

                plan = ace.prepare(path, [0, 1], True, 'raw', lambda: False, lambda _: None, call=call)
                if mode == 'switched':
                    current[0] = 'other'
                def run():
                    return ace.send(plan, call=call, progress=lambda _: None,
                                    cancelled=lambda: mode == 'cancel' and bool(written))
                if mode == 'ok':
                    self.assertEqual(run()['clips'], ['1', '2'])
                    self.assertEqual(written, ['1', '2'])
                else:
                    with self.assertRaises(InterruptedError if mode == 'cancel' else RuntimeError):
                        run()
                    self.assertEqual(written, ['1'] if mode in ('cancel', 'bad_ack') else [])
                    if mode == 'switched':
                        self.assertFalse(created)
                    if mode == 'occupied':
                        self.assertFalse(placed)


if __name__ == '__main__':
    unittest.main(verbosity=2)
