"""Shared Quick draft compilation and cancellation ownership."""
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import wave

APP = Path(__file__).resolve().parents[1]
from test_architecture_guards import assert_no_qt_loaded
sys.path.insert(0, str(APP))

from vwa.app import common
from vwa.preparation import workflow
from vwa.preparation.preparation_commands import create_from_draft, restore_draft_settings
from vwa.state.workspace_controller import WorkspaceController


def make_audio(path):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        stream.writeframes(bytes(320))
    return path



def test_draft_and_cancellation():
    with tempfile.TemporaryDirectory(dir=APP, prefix='prep-draft-', ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        from vwa.preparation.preparation_queue import PrepQueueStore

        queue = PrepQueueStore(root)
        ids = [queue.enqueue(make_audio(root / f'queue-{i}.wav'))['id'] for i in range(3)]
        assert queue.move(ids[0], 1)
        assert [row['id'] for row in queue.list_items()] == [ids[1], ids[0], ids[2]]
        assert queue.move(ids[2], -1)
        assert [row['id'] for row in queue.list_items()] == [ids[1], ids[2], ids[0]]
        assert queue.remove(ids[2])
        assert queue.clear() == 2 and not queue.list_items()
        controller = WorkspaceController()
        controller.set_music(str(make_audio(root / '本地源.wav')))
        for name, value in (
            ('output_directory', str(root / 'results')), ('target', 'separation'),
            ('voice_mode', 'import'), ('lyrics', '这一行会保存'), ('lyrics_lookup', '12345'),
            ('wav_bit_depth', 'pcm24'), ('auto_harmony_mode', 'octave_down'), ('advanced_expanded', True), ('project_formats', ['svp']),
        ):
            controller.set_preparation_field(name, value)
        try:
            create_from_draft(controller.draft)
        except ValueError as exc:
            # Wave U3 (PF-2): stems accept all FFmpeg-readable audio formats, not only WAV.
            assert '人声干声' in str(exc), exc
        else:
            raise AssertionError('An import without a lead stem was accepted')
        assert not (root / 'results').exists()

        for voice in ('lead', 'backing', 'instrumental'):
            controller.set_draft(controller.draft.set_stem(voice, str(make_audio(root / f'{voice}.wav'))))
        frozen = controller.draft
        exposed = frozen.view
        exposed['imported_stems'].clear()
        exposed['project_formats'].clear()
        controller.navigate('updates')
        controller.set_preparation_field('lyrics', '另一行')
        controller.navigate('results')
        controller.navigate('processing')
        assert controller.draft.view['advanced_expanded'] and controller.draft.view['lyrics_lookup'] == '12345'
        job = create_from_draft(frozen)
        request = json.loads((job / 'request.json').read_text(encoding='utf-8'))
        from vwa.preparation.pipeline import planned_steps
        assert request['wav_bit_depth'] == request['export_preferences']['wav_bit_depth'] == 'pcm24'
        assert planned_steps(request)[1] == 'exports'
        assert planned_steps(dict(request, wav_bit_depth='float32'))[1] == 'separation'
        assert planned_steps(dict(request, audio_formats=[]))[1] == 'separation'
        assert request['auto_harmony_mode'] == request['export_preferences']['auto_harmony_mode'] == 'octave_down'
        assert job.parent == root / 'results'
        assert request['source_title'] == '本地源' and request['lyrics'] == '这一行会保存'
        assert set(request['imported_stems']) == {'lead', 'backing', 'instrumental'}
        assert request['prepare_only'] and workflow.validate_graph(request['workflow_graph']) == 'separation'
        assert not request['project_formats'] and request['export_preferences']['project_formats'] == ['svp']

        from vwa.preparation import preparation_commands as commands

        for engine in ('roformer', 'roformer_onnx'):
            single = frozen.edit('voice_mode', 'single').edit('separator_model', engine)
            with patch.object(commands, 'selected_component_issues', return_value=[]):
                arguments = commands._job_arguments(single)
            assert arguments['voice_mode'] == 'single'
            assert arguments['single_separator'] == engine
            assert arguments['separation_flow'] == 'cascade'

        lead_only = WorkspaceController()
        lead_only.set_preparation_field('output_directory', str(root / 'lead-only'))
        lead_only.set_preparation_field('voice_mode', 'import')
        lead_only.set_preparation_field('recognize_lyrics', False)
        lead_only.set_draft(lead_only.draft.set_stem('lead', str(root / 'lead.wav')))
        with patch('vwa.analysis.expression_component.status', return_value={'ready': False}):
            # pitch_only / notes_only exports do not require WORLD; full_reference does.
            create_from_draft(lead_only.draft)
            try:
                create_from_draft(lead_only.draft.edit('expression_tier', 'full_reference'))
            except ValueError as exc:
                assert 'WORLD' in str(exc)
            else:
                raise AssertionError('Missing WORLD was accepted for a full_reference project export')
        with patch('vwa.analysis.expression_component.status', return_value={'ready': True}):
            lead_job = create_from_draft(lead_only.draft)
            full = lead_only.draft.edit('expression_tier', 'full_reference').edit('dynamics_strength', .8)
            full = full.edit('project_formats', ['ustx', 'acep'])
            full_job = create_from_draft(full)
        full_request = json.loads((full_job / 'request.json').read_bytes())
        assert full_request['prepare_only'] and full_request['expression_tier'] == 'full_reference'
        assert full_request['export_pitch'] and full_request['dynamics_strength'] == .8
        assert all(full_request[key] for key in workflow.REFERENCE_FLAGS)
        assert full_request['project_formats'] == ['ustx', 'acep']
        lead_request = json.loads((lead_job / 'request.json').read_text(encoding='utf-8'))
        assert set(lead_request['imported_stems']) == {'lead'}
        assert lead_request['source_title'] == 'lead' and lead_request['voice_mode'] == 'single'

        from vwa.preparation.preparation_commands import default_separator_model
        with patch('vwa.preparation.preparation_commands.workspace_state', return_value={}):
            defaults = restore_draft_settings(lead_only.draft)
            assert defaults.separator_model == default_separator_model() and defaults.view['project_formats'] == ['svp']
        legacy_ui = {'quick_preparation': {'version': 1, 'options': {'export_pitch': False, 'target': 'midi'}}}
        with patch('vwa.preparation.preparation_commands.workspace_state', return_value=legacy_ui):
            migrated = restore_draft_settings(lead_only.draft)
            assert migrated.view['expression_tier'] == 'pitch_only' and migrated.view['export_pitch'] is True
        explicit_notes = {'quick_preparation': {'version': 1, 'options': {'expression_tier': 'notes_only', 'export_pitch': False, 'target': 'midi'}}}
        with patch('vwa.preparation.preparation_commands.workspace_state', return_value=explicit_notes):
            kept = restore_draft_settings(lead_only.draft)
            assert kept.view['expression_tier'] == 'notes_only' and kept.view['export_pitch'] is False

        token_a, token_b = 'a' * 32, 'b' * 32
        (job / f'.cancel-{token_a}.flag').touch()
        with patch.dict(os.environ, {'VWA_RUN_CANCEL_TOKEN': token_b}):
            assert not common.cancellation_requested(job)
            (job / 'cancel.flag').touch()
            assert common.cancellation_requested(job)
            (job / 'cancel.flag').unlink()
        with patch.dict(os.environ, {'VWA_RUN_CANCEL_TOKEN': token_a}):
            assert common.cancellation_requested(job)

    assert_no_qt_loaded()
    print('PASS: shared draft preserves source/stems/preferences, rejects invalid jobs, isolates cancellation')


def test_local_preparation_recommendation():
    from dataclasses import replace
    from vwa.preparation.preparation_commands import PreparationDraft, apply_recommendation, configured_hardware
    from vwa.preparation.preparation_recommendation import Resources, recommend

    gib = 1024**3
    draft = PreparationDraft().edit('language', 'ja').edit('lyrics', 'reference').edit(
        'backing_lyrics', 'harmony').edit('voice_mode', 'single').edit('bpm', '132')
    ready = [
        {'id': key, 'status': 'ready', 'can_use': key == 'builtin'}
        for key in ('ffmpeg', 'rmvpe', 'export_engine', 'expression', 'tifa', 'chinese', 'romaji_asr', 'kashi_g2p', 'builtin')
    ]
    cuda = {'id': 'roformer', 'status': 'ready', 'download_bytes': 3500000000, 'required_bytes': 9000000000,
            'health': {'target_runtime': 'cuda', 'installed_runtimes': ['cuda']}}
    amd = {'id': 'roformer_onnx', 'status': 'ready', 'download_bytes': 300000000, 'required_bytes': 800000000,
           'health': {'target_precision': 'fp16', 'installed_precisions': ['fp16']}}

    for hardware, lang, priority, catalog, separator, backend in (
        (Resources(ram=5*gib, dml=False), 'zh', 'speed', ready, 'builtin', 'cpu'),
        (Resources(), 'mixed', 'balanced', ready, 'builtin', 'cpu'),
        (Resources(ram=9*gib, dml=True, vram=9*gib, cuda=True), 'en', 'quality', ready+[cuda], 'roformer', 'dml'),
        (Resources(ram=9*gib, dml=True, vram=12*gib, amd_onnx=True, precision='fp16'),
         'ja', 'balanced', ready+[amd], 'roformer_onnx', 'dml'),
        (Resources(ram=9*gib, dml=True, vram=gib, shared=5*gib, vendor='Intel'),
         'mixed', 'quality', ready, 'builtin', 'dml'),
        (Resources(ram=9*gib, dml=True, vram=9*gib, preference='cpu'),
         'unsure', 'quality', ready, 'builtin', 'cpu'),
    ):
        result = recommend(draft, lang, priority, hardware, catalog)
        assert (result['separator'], result['core_device']) == (separator, backend), result
        assert result['can_apply'], result
        updated = apply_recommendation(draft, result['changes'])
        assert updated.fields['language'] == (lang if lang in ('zh', 'ja', 'en') else 'ja')
        assert updated.fields['lyrics'] == 'reference' and updated.fields['backing_lyrics'] == 'harmony'
        assert updated.voice_mode == 'single' and updated.fields['bpm'] == '132'
        assert updated.fields['project_formats'] == draft.fields['project_formats']
        executed = configured_hardware(updated, {'gpu_backend': 'dml', 'cpu_threads': 4})
        assert executed.fields['midi_device'] == backend and executed.fields['cpu_threads'] == 4
        if 'roformer_device' in result['changes']:
            assert configured_hardware(updated, {'gpu_backend': 'cpu'}).roformer_device == updated.roformer_device

    assert configured_hardware(draft, {'gpu_backend': 'cpu'}).fields['midi_device'] == 'cpu'

    nvidia = Resources(ram=12*gib, dml=True, cuda=True, vram=8*gib, output_free=99*gib, install_free=gib)
    missing_cuda = {**cuda, 'status': 'missing', 'health': {**cuda['health'], 'installed_runtimes': []}}
    result = recommend(draft, 'en', 'quality', nvidia, ready+[missing_cuda])
    assert result['can_apply'] and result['separator'] == 'builtin'
    assert result['alternative']['download'] == 3500000000 and result['alternative']['reserve'] == 9000000000
    assert not result['alternative']['space_ok']

    amd_low = {**amd, 'health': {'target_precision': 'fp16_10s', 'installed_precisions': ['fp16_10s']}}
    hardware = Resources(ram=9*gib, vram=8*gib, dml=True, amd_onnx=True, precision='fp16_10s')
    assert recommend(draft, 'ja', 'quality', hardware, ready+[amd_low])['separator'] == 'roformer_onnx'
    assert recommend(draft, 'ja', 'speed', hardware, ready+[amd_low])['separator'] == 'builtin'

    missing_lyrics = [row for row in ready if row['id'] not in ('romaji_asr', 'kashi_g2p')]
    result = recommend(draft, 'mixed', 'speed', Resources(), missing_lyrics)
    assert result['can_apply'] and result['changes']['recognize_lyrics'] is False
    assert result['missing_lyrics'] == ['romaji_asr', 'kashi_g2p']
    assert not recommend(draft, 'en', 'speed', Resources(), [])['can_apply']
    # Wave U3 (PF-5): low output disk (<512 MiB) shows a warning but keeps can_apply=True.
    low_disk = recommend(draft, 'ja', 'speed', replace(hardware, output_free=10), ready)
    assert low_disk['can_apply'] and low_disk['low_disk_warning']
    imported = recommend(draft.edit('voice_mode', 'import'), 'mixed', 'quality', hardware, ready+[amd_low])
    assert imported['can_apply'] and 'separator_model' not in imported['changes'] and not imported['alternative']


def test_recommendation_cards_language_matching():
    from unittest import mock
    from vwa.preparation import preparation_recommendation as rec
    from vwa.preparation.preparation_commands import PreparationDraft

    gib = 1024**3
    # Low transient free RAM (4 GiB) must NOT blind BS-RoFormer detection!
    nvidia_low_free_ram = rec.Resources(ram=4*gib, dml=True, cuda=True, vram=8*gib,
                                        output_free=50*gib, install_free=50*gib, vendor='NVIDIA')
    base_ready = [
        {'id': key, 'title': f'title_{key}', 'status': 'ready', 'can_use': key == 'builtin'}
        for key in ('ffmpeg', 'rmvpe', 'export_engine', 'expression', 'tifa', 'builtin')
    ]
    missing_cuda = {
        'id': 'roformer', 'title': 'BS-RoFormer', 'status': 'missing',
        'download_bytes': 1600_000_000, 'required_bytes': 4000_000_000,
        'health': {'target_runtime': 'cuda', 'installed_runtimes': []},
    }
    installed_cuda = {
        **missing_cuda, 'status': 'ready',
        'health': {'target_runtime': 'cuda', 'installed_runtimes': ['cuda']},
    }
    zh_missing = {'id': 'chinese', 'title': '中文歌词', 'status': 'missing', 'download_bytes': 250_000_000}
    zh_ready = {**zh_missing, 'status': 'ready'}
    ja_missing = {'id': 'romaji_asr', 'title': '日语歌词', 'status': 'missing', 'download_bytes': 400_000_000}
    kashi_ready = {'id': 'kashi_g2p', 'title': '日语读音', 'status': 'ready'}

    draft_zh = PreparationDraft().edit('language', 'zh')
    missing_duality = {'id': 'duality_kara2', 'title': 'Mel-Band RoFormer 三轨', 'status': 'missing',
                       'can_install': True, 'download_bytes': 268_000_000, 'required_bytes': 600_000_000}
    missing_foxjoy = {'id': 'dereverb_foxjoy', 'title': '去混响分析（FoxJoy）', 'status': 'missing',
                      'can_install': True, 'download_bytes': 67_000_000, 'required_bytes': 180_000_000}
    installed_duality = {'id': 'duality_kara2', 'title': 'Mel-Band RoFormer 三轨', 'status': 'ready', 'health': {}}
    installed_onnx = {'id': 'roformer_onnx', 'title': 'BS-RoFormer ONNX', 'status': 'ready',
                      'health': {'installed_precisions': ['fp16_10s']}}

    # 1. When high-quality separators are NOT installed: all 3 tiers default to built-in Karaoke 2 + recommend hq_separation bundle
    with mock.patch.object(rec, 'local_resources', return_value=nvidia_low_free_ram), \
         mock.patch.object(rec.component_operations, 'preparation_catalog',
                           return_value=base_ready + [zh_missing, missing_duality, missing_foxjoy]):
        _res, active_lang, cards = rec.probe_recommendation_cards(draft_zh, 'zh', 'auto', lambda: False)
        assert active_lang == 'zh'
        assert set(cards.keys()) == {'speed', 'balanced', 'quality'}
        for key, expected_steps in (('speed', 8), ('balanced', 16), ('quality', 32)):
            assert cards[key]['separator'] == 'builtin'
            assert cards[key]['changes']['separator_model'] == 'dual'
            assert cards[key]['changes']['midi_steps'] == expected_steps
            assert cards[key]['changes']['analysis_dereverb'] is (key != 'speed')
            assert cards[key]['can_apply'] is True
            assert cards[key]['bs_installed'] is False
            if key == 'speed':
                assert cards[key]['bs_banner'] == {}
            else:
                assert cards[key]['bs_banner']['component'] == 'duality_kara2'
                assert cards[key]['bs_banner']['bundle_id'] == 'hq_separation'
        assert cards['speed']['missing_lyric_ids'] == ['chinese']
        assert cards['balanced']['missing_install_id'] == 'chinese'

    # 2. When Duality + RoFormer ONNX ARE installed: speed stays built-in, balanced uses duality, quality upgrades to duality_karaoke
    with mock.patch.object(rec, 'local_resources', return_value=nvidia_low_free_ram), \
         mock.patch.object(rec.component_operations, 'preparation_catalog',
                           return_value=base_ready + [zh_ready, ja_missing, kashi_ready, installed_duality, installed_onnx]):
        _res, active_lang, cards = rec.probe_recommendation_cards(draft_zh.edit('language', 'ja'), '', 'auto', lambda: False)
        assert active_lang == 'ja'
        for key, expected_steps, expected_sep, expected_model in (
            ('speed', 8, 'builtin', 'dual'),
            ('balanced', 16, 'duality', 'duality'),
            ('quality', 32, 'duality_karaoke', 'duality_karaoke'),
        ):
            assert cards[key]['separator'] == expected_sep
            assert cards[key]['changes']['separator_model'] == expected_model
            assert cards[key]['changes']['midi_steps'] == expected_steps
            assert cards[key]['bs_installed'] is (key != 'speed')
            assert cards[key]['bs_banner'] == {}
        assert cards['balanced']['missing_lyric_ids'] == ['romaji_asr']
        assert cards['balanced']['missing_install_id'] == 'romaji_asr'
        assert cards['speed']['changes']['language'] == 'ja'

    # 3. Legacy PyTorch BS-RoFormer installed must NOT hijack speed/balanced, and must still surface modern Duality upgrade
    with mock.patch.object(rec, 'local_resources', return_value=nvidia_low_free_ram), \
         mock.patch.object(rec.component_operations, 'preparation_catalog',
                           return_value=base_ready + [zh_ready, installed_cuda, missing_duality, missing_foxjoy]):
        _res, active_lang, cards = rec.probe_recommendation_cards(draft_zh, 'zh', 'auto', lambda: False)
        assert cards['speed']['separator'] == 'builtin'
        assert cards['speed']['changes']['separator_model'] == 'dual'
        assert cards['balanced']['separator'] == 'builtin'
        assert cards['balanced']['bs_banner']['bundle_id'] == 'hq_separation'
        assert cards['quality']['separator'] == 'roformer'
        assert cards['quality']['changes']['roformer_device'] == 'cuda'
        assert cards['quality']['bs_banner']['bundle_id'] == 'hq_separation'


if __name__ == '__main__':
    test_draft_and_cancellation()
    test_local_preparation_recommendation()
    test_recommendation_cards_language_matching()
    print('PASS: recommendation matrix & 3-card language auto-matching')
