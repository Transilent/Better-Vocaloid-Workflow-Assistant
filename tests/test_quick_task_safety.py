"""Synthetic task-reference protection for the Quick results boundary."""
import json
import sys
import tempfile
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))

from vwa.app import i18n
from vwa.ui import quick_results, quick_history
from vwa.state.project_state import update_project
from vwa.state import task_contract
from vwa.state import task_store
from vwa.ui.quick_bridge import QuickBridge, _task_reference_groups


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def make_job(root, name):
    job = root / 'jobs' / name
    (job / 'audio').mkdir(parents=True)
    write_json(job / 'request.json', {'source_title': name, 'bv': 'BV1SAFETY'})
    write_json(job / 'status.json', {'state': 'done'})
    write_json(job / 'task.json', {'name': name})
    audio = job / 'audio' / 'lead.wav'
    audio.write_bytes(('audio-' + name).encode('ascii'))
    task_contract.register(job, [{'path': audio, 'role': 'audio'}], 'audio')
    return job, audio


i18n.set_language('zh-CN')
(APP / 'work').mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='quick-task-safety-') as temp:
    root = Path(temp)
    (root / 'cache').mkdir()
    job_a, audio_a = make_job(root, 'task-a')
    job_b, audio_b = make_job(root, 'task-b')
    job_c, _ = make_job(root, 'task-c')
    outside = root / 'outside'
    outside.mkdir()

    groups = _task_reference_groups(
        mixdown=SimpleNamespace(view={'job': str(job_a), 'playing': True, 'busy': False}),
        mixdown_tracks=[{'path': str(audio_a)}],
        tuning=SimpleNamespace(view={'job': str(job_a), 'source': str(job_a / 'exports/a.svp')}),
        preparation={'job': str(job_a)},
        operations=[
            {'label': '任务产物 · 正在核验', 'paths': [str(job_a)]},
            {'label': '交付 · 已打开的文件', 'paths': [str(audio_b)]},
        ],
        chorus_paths=(str(audio_a),),
    )
    signature = QuickBridge._task_safety_signature(job_a, groups, [])
    signature_repeat = QuickBridge._task_safety_signature(job_a, [dict(row) for row in groups], [])
    changed_label = [dict(row) for row in groups]
    changed_label[1] = {**changed_label[1], 'label': '调音 · 正在处理'}
    assert signature == signature_repeat
    assert signature != QuickBridge._task_safety_signature(job_a, changed_label, [])
    blockers_a = quick_results.task_reference_blockers(job_a, groups)
    labels_a = {row['label'] for row in blockers_a}
    assert '简易混音 · 正在播放' in labels_a
    assert '调音 · 已载入' in labels_a
    assert '准备任务 · 正在运行' in labels_a
    assert '任务产物 · 正在核验' in labels_a
    assert '修音工作台 · 已载入' in labels_a
    blockers_b = quick_results.task_reference_blockers(job_b, groups)
    labels_b = {row['label'] for row in blockers_b}
    assert labels_b == {'交付 · 已打开的文件'}
    assert quick_results.task_reference_blockers(job_c, groups) == []

    pack = job_b / 'delivery/pack'
    delivery = SimpleNamespace(view={'busy': False, 'last_pack_dir': str(pack)})
    bridge = SimpleNamespace(
        loaded_panel=lambda name: delivery if name == 'delivery' else None,
        preparationBusy=False, _work_task_lock=None, _detail_job_id='', _task_mutation_job='',
    )
    live = QuickBridge._task_reference_groups(bridge)
    assert quick_results.task_reference_blockers(job_a, live) == []
    assert quick_results.task_reference_blockers(job_b, live)[0]['paths'] == [str(pack)]

    base = {capability: True for capability in quick_results.TASK_MUTATION_CAPABILITIES}
    base.update(canResume=True, canReprocess=True, canDispatch=True, canRead=True)
    protected = quick_results.protect_task_detail(base, blockers_a)
    assert protected['taskBlocked'] is True
    assert protected['taskBlockers'] == blockers_a
    assert '简易混音' in protected['taskBlockReason']
    assert all(protected[name] is False for name in quick_results.TASK_MUTATION_CAPABILITIES)
    assert protected['canResume'] and protected['canReprocess'] and protected['canDispatch']
    assert '不能删除任务' in quick_results.task_mutation_error('删除任务', blockers_a)
    assert quick_results.protect_task_detail(base, [])['canDelete'] is True

    for suffix in ('.svp', '.ustx', '.vpr', '.vsqx'):
        assert quick_results.is_tuning_project({'available': True, 'role': 'tuned_project', 'path': 'a' + suffix})
    assert not quick_results.is_tuning_project({'available': True, 'role': 'tuned_project', 'path': 'a.wav'})
    assert not quick_results.is_tuning_project({'available': False, 'role': 'tuned_project', 'path': 'a.svp'})

    ustx = outside / 'manual.ustx'
    ustx.write_text('voice_parts:\n  - notes:\n      - lyric: a\n      - lyric: b\n', encoding='utf-8')
    vsqx = outside / 'manual.vsqx'
    vsqx.write_text(
        '<vsq4 xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq4/">'
        '<masterTrack><resolution>480</resolution><preMeasure>0</preMeasure>'
        '<tempo><t>0</t><v>12000</v></tempo></masterTrack>'
        '<vsTrack><name>Fixture</name><vsPart><t>0</t><playTime>960</playTime>'
        '<note><t>0</t><dur>480</dur><n>60</n><y>a</y><p>a</p></note>'
        '<note><t>480</t><dur>480</dur><n>62</n><y>i</y><p>i</p></note>'
        '</vsPart></vsTrack></vsq4>', encoding='utf-8')
    with patch.object(task_store, 'job_directories', return_value=[job_a, job_b, job_c]):
        first = quick_results.register_external(
            job_a, 'project', ustx, expected_binding_id='', expected_binding_revision='')
        after_ustx = quick_results.detail(job_a)
        project = after_ustx['bindings']['project']
        assert first == project['id'] and project['path'] == str(ustx.resolve())
        assert quick_results.is_tuning_project(
            next(row for row in after_ustx['artifacts'] if row['id'] == first))
        second = quick_results.register_external(
            job_a, 'project', vsqx, expected_binding_id=project['id'],
            expected_binding_revision=project['revision'])
        after_vsqx = quick_results.detail(job_a)
        assert second != first
        assert after_vsqx['bindings']['project']['path'] == str(vsqx.resolve())
        assert ustx.is_file() and vsqx.is_file()

    analysis = job_b / 'cache/analysis/feature.npz'
    analysis.parent.mkdir(parents=True)
    analysis.write_bytes(b'cache')
    delivery = job_b / 'delivery/finished.mp4'
    delivery.parent.mkdir()
    delivery.write_bytes(b'final')
    referenced = job_b / 'temp/reference.wav'
    referenced.parent.mkdir()
    referenced.write_bytes(b'keep')
    update_project(job_b, {'delivery': {'last_mp4_path': str(delivery)}})
    update_project(job_a, {'linked_external_files': [{'path': str(referenced)}]})
    with patch.object(task_store, 'job_directories', return_value=[job_a, job_b, job_c]), \
            patch.object(quick_history, 'job_directories', return_value=[job_a, job_b, job_c]):
        sizes = quick_history._sizes([job_a, job_b, job_c], Event())
        assert sizes[str(job_b)]['cache'] == len(b'cache'), sizes
        assert sizes[str(job_b)]['bytes'] > sizes[str(job_b)]['cache']
        quick_history.clear_projects([str(job_b)], True, Event())
        assert not analysis.exists()
        assert delivery.read_bytes() == b'final' and referenced.read_bytes() == b'keep'
        try:
            quick_history.clear_projects([str(job_b)], False, Event())
        except ValueError:
            pass
        else:
            raise AssertionError('protected cross-song file would have been removed')
        assert job_b.exists()
        quick_history.clear_projects([str(job_c)], False, Event())
        assert not job_c.exists()

assert callable(getattr(QuickBridge, '_schedule_task_safety', None))
assert callable(getattr(QuickBridge, '_hold_tuning_handoff_lock', None))
print('PASS: current task blockers, cache/deletion safety and external editor handoff')
