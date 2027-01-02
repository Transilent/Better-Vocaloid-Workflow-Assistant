"""The shareable journal is bounded, local, and does not copy raw error text."""
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import URLError

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from vwa.app.common import direct_urlopen
from vwa.app import operation_diagnostics as diag
from vwa.app.optional_components import download
from vwa.preparation.preparation_commands import progress_view


PRIVATE = 'LYRICS_AND_ACCOUNT_MUST_NOT_APPEAR'
WEIGHT = 'bs_roformer_karaoke_frazer_becruily.ckpt'


class LocalJournal(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='op-', dir=APP / 'work', ignore_cleanup_errors=True)
        self.root = Path(self.temp.name)
        self.journal = diag.Journal(self.root, max_bytes=4096, version='2.0.0')

    def tearDown(self):
        self.journal.close()
        self.temp.cleanup()

    def test_current_project_processor_failure_in_bundle(self):
        job = self.root / 'jobs' / 'song'
        job.mkdir(parents=True)
        processor = {'state': 'failed', 'current_step': 'exports', 'error': 'exports 失败（退出码 1）'}
        doc = {'preparation': {'status': 'error', 'processor': processor}}
        (job / 'project.vwa.json').write_text(json.dumps(doc), encoding='utf8')
        (job / 'exports.log').write_text(
            PRIVATE + '\nTraceback (most recent call last):\nValueError: SVP 的发声强度未写入有效变化',
            encoding='utf8',
        )
        files = diag._recent_failed_job_bundle_entries(self.root, str(self.root))
        self.assertEqual(json.loads(files['last-failed-job/status.json'])['current_step'], 'exports')
        trace = files['last-failed-job/failure-trace.txt'].decode()
        self.assertIn('ValueError', trace)
        self.assertNotIn(PRIVATE, trace)

        # Full exported diagnostic ZIP carries schema=2 manifest.json alongside failure trace.
        import zipfile
        out_zip = self.root / 'diag.zip'
        res = diag.export_diagnostic_bundle(
            out_zip,
            'VWA: 4.2.1',
            root=self.root,
            bundle_meta={
                'app_version': '4.2.1',
                'install_mode': 'velopack',
                'backend': 'cuda',
                'latest_failure': {'id': '3edcf82a9ae6', 'kind': 'preparation', 'area': 'preparation', 'phase': 'exports', 'code': 'child_exit', 'exit_code': 1},
            },
        )
        self.assertIn('manifest.json', res['files'])
        with zipfile.ZipFile(out_zip, 'r') as zf:
            manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
            self.assertEqual(manifest['schema'], 2)
            self.assertEqual(manifest['app_version'], '4.2.1')
            self.assertEqual(manifest['install_mode'], 'velopack')
            self.assertEqual(manifest['backend'], 'cuda')
            self.assertTrue(manifest['has_failed_job_trace'])
            self.assertEqual(manifest['latest_failure']['id'], '3edcf82a9ae6')
            self.assertIn('last-failed-job/failure-trace.txt', manifest['files'])

    def test_legacy_vwa_project_filename_still_collected(self):
        job = self.root / 'jobs' / 'song_legacy'
        job.mkdir(parents=True)
        processor = {'state': 'failed', 'current_step': 'midi', 'error': 'midi_lead 失败（退出码 1）'}
        doc = {'preparation': {'status': 'error', 'processor': processor}}
        (job / 'vwa-project.json').write_text(json.dumps(doc), encoding='utf8')
        (job / 'midi_lead.log').write_text(
            PRIVATE + '\nTraceback (most recent call last):\nTimeoutError: ASR batch 4/16 timed out',
            encoding='utf8',
        )
        files = diag._recent_failed_job_bundle_entries(self.root, str(self.root))
        self.assertEqual(json.loads(files['last-failed-job/status.json'])['current_step'], 'midi')
        trace = files['last-failed-job/failure-trace.txt'].decode()
        self.assertIn('TimeoutError', trace)
        self.assertNotIn(PRIVATE, trace)

    def test_rotation_and_structured_whitelist(self):
        for i in range(70):
            self.journal.event('finished', kind='component', id=f'{i:012x}', route='components',
                               state='failed', code='network_timeout', file=WEIGHT, elapsed=i,
                               source='modelscope', component='roformer', runtime='cpu',
                               origin='modelscope.cn', target='cdn-lfs-cn-1.modelscope.cn',
                               redirects=[PRIVATE, 'cdn-lfs-cn-1.modelscope.cn'],
                               message=PRIVATE, path=r'C:\Users\private\mix.wav')
        self.journal.close()
        files = list((self.root / diag.LOG_DIR).glob('operations.jsonl*'))
        self.assertEqual(len(files), 2)
        self.assertTrue(all(p.stat().st_size <= 4096 for p in files))
        for path in files:
            self.assertNotIn(PRIVATE, path.read_text())
            self.assertNotIn('mix.wav', path.read_text())
        history = diag.Journal(self.root, max_bytes=4096).history()
        self.assertEqual(history[-1]['elapsed'], 69)
        self.assertEqual(history[-1]['redirects'], ['cdn-lfs-cn-1.modelscope.cn'])
        self.assertEqual(history[-1]['source'], 'modelscope')

    def test_shareable_read_sanitizes_invalid_records(self):
        folder = self.root / diag.LOG_DIR
        folder.mkdir(parents=True)
        file = folder / diag.LOG_NAME
        file.write_text('{"schema":1,"event":[]}\n{"schema":1,"event":"finished","state":"failed",'
                        '"file":"private.wav","message":"'+PRIVATE+'"}\n{"unfinished":', encoding='utf-8')
        self.assertEqual(self.journal.history(), [{'schema': 1, 'event': 'finished', 'state': 'failed'}])

    def test_closing_failure_hint_does_not_resurface_old_failures(self):
        for i in range(2):
            self.journal.event('finished', kind='component', id=f'{i:012x}', component='roformer',
                               state='failed', code='network_timeout')
        issue = self.journal.latest_failure()
        self.assertEqual(issue['id'], '000000000001')
        self.assertFalse(self.journal.latest_failure(issue['id']))
        self.journal.event('finished', kind='component', id='000000000002', component='roformer',
                           state='succeeded')
        self.assertFalse(self.journal.latest_failure())

    def test_structured_network_retry_remembers_cached_bytes(self):
        import hashlib
        from io import BytesIO
        item = {'name': WEIGHT, 'bytes': 4, 'sha256': hashlib.sha256(b'abcd').hexdigest(),
                'url': 'https://huggingface.co/repo/resolve/a/asset'}
        class Reply(BytesIO):
            status = 206
            headers = {'Content-Range': 'bytes 2-3/4'}
            def geturl(self):
                return 'https://release-assets.githubusercontent.com/file?token='+PRIVATE
        def open_request(request, timeout):
            if request.host == 'huggingface.co':
                error = TimeoutError(PRIVATE)
                error.winerror = 10060
                raise URLError(error)
            self.assertEqual(request.get_header('Range'), 'bytes=2-')
            return Reply(b'cd')
        (self.root / (WEIGHT+'.partial')).write_bytes(b'ab')
        token = diag.bind(self.journal, {'id': 'aabbcc112233', 'kind': 'component', 'route': 'components'})
        try:
            with patch('vwa.app.optional_components.ranked_download_urls', return_value=[
                    item['url'], 'https://github.com/owner/repo/releases/download/tag/file']):
                target = download(item, self.root, lambda *_: None, workers=1, opener=open_request)
                self.assertEqual(target.read_bytes(), b'abcd')
        finally:
            diag.unbind(token)
        failed, succeeded = self.journal.current()
        self.assertEqual((failed['code'], failed['winerror'], failed['cached_bytes']), ('network_timeout', 10060, 2))
        self.assertEqual(succeeded['target'], 'release-assets.githubusercontent.com')
        self.assertNotIn(PRIVATE, json.dumps(self.journal.current()))

    def test_direct_redirect_trace_carries_target_even_on_failure(self):
        # A local HTTP fixture exercises urllib's redirect handler. Unknown
        # hosts are intentionally replaced with "other" in shareable evidence.
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                if self.path == '/first':
                    self.send_response(302)
                    self.send_header('Location', '/fail?token='+PRIVATE)
                    self.end_headers()
                else:
                    self.send_error(503)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        token = diag.bind(self.journal, {'id': 'aabbcc112233', 'kind': 'component'})
        try:
            from urllib.request import Request
            url = f'http://127.0.0.1:{server.server_port}/first'
            trace = diag.DownloadTrace(direct_urlopen, url, {'name': WEIGHT}, 'parallel')
            try:
                trace.open(Request(url), timeout=2)
                self.fail('HTTP 503 was not propagated')
            except OSError as error:
                trace.record('failed', 17, error)
            row = self.journal.current()[-1]
            self.assertEqual((row['http'], row['cached_bytes'], row['redirects']), (503, 17, ['other']))
            self.assertNotIn(PRIVATE, json.dumps(row))
        finally:
            diag.unbind(token)
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)

    def test_progress_from_old_attempt_is_not_exposed(self):
        status = {'state': 'running', 'run_started': 800, 'current_step': 'separation',
                  'planned_steps': ['separation'], 'steps': {}}
        (self.root/'status.json').write_text(json.dumps(status))
        record = {'stage': 'separation', 'updated': 700, 'detail': 'old', 'done': 8, 'total': 8}
        (self.root/'progress.json').write_text(json.dumps(record))
        with patch('vwa.state.task_store.locked', return_value=True), patch('vwa.state.progress_state.time.time', return_value=900):
            self.assertFalse(progress_view(self.root)['stage_progress'])
            record.update(updated=850, detail='now', done=2)
            (self.root/'progress.json').write_text(json.dumps(record))
            self.assertEqual(progress_view(self.root)['stage_progress'], {'done': 2, 'total': 8, 'unit': 'items'})

    def test_disk_and_permission_are_not_network_failures(self):
        self.assertEqual(diag.failure_fields(OSError(errno.ENOSPC, 'cannot write'))['code'], 'disk_full')
        self.assertEqual(diag.failure_fields(PermissionError('cannot write'))['code'], 'permission')

    def test_raw_network_timeout_and_bad_gateway_classification(self):
        self.assertEqual(diag.failure_fields(raw='TimeoutError: ASR batch 4/16 timed out after 180s\nmidi 失败（退出码 1）')['code'], 'asr_timeout')
        self.assertEqual(diag.failure_fields(raw='The read operation timed out')['code'], 'network_timeout')
        self.assertEqual(diag.failure_fields(raw='<urlopen error _ssl.c:999: The handshake operation timed out>')['code'], 'network_timeout')
        self.assertEqual(diag.failure_fields(raw='Error transferring resource - server replied: Bad Gateway')['code'], 'http')
        self.assertEqual(diag.failure_fields(raw='<urlopen error [WinError 10061] Connection refused>')['code'], 'network')

    def test_missing_dependency_and_native_audio_classification_and_redaction(self):
        from vwa.app import error_recovery
        from vwa.mixdown.mixdown_native_output import NativeOutputError
        from vwa.preparation import check_dependencies

        single_msg = check_dependencies.missing_guidance([
            {'component': 'dependency_file', 'file': 'dependencies/vocal2midi/experiments/GAME-1.0.3-medium-onnx/encoder.onnx'},
        ])
        self.assertTrue(single_msg.startswith('缺少：MIDI 提取'), single_msg)
        self.assertNotIn('同时缺少', single_msg)
        self.assertIn('模型与组件', single_msg)

        for sample in (
            single_msg,
            '同时缺少：MIDI 提取。运行库与模型可在配套文件中恢复。',
        ):
            explained = error_recovery.explain(sample)
            self.assertEqual(explained['action'], 'components', sample)
            self.assertEqual(explained['title'], '所需组件未就绪', sample)
            self.assertEqual(diag.failure_fields(raw=sample)['code'], 'dependency', sample)

        audio_fields = diag.failure_fields(NativeOutputError('ma_device_init(shared WASAPI) failed: Device busy (-302)'))
        self.assertEqual(audio_fields['code'], 'audio_output')
        self.assertIn('ma_device_init(shared WASAPI) failed', audio_fields.get('stderr_tail', ''))
        self.assertNotIn('CPU', diag.error_text('audio_output')[1])

        self.journal.event('started', id='aa11bb22cc33', kind='component', component='rmvpe', action='install')
        self.journal.event('started', id='aa11bb22cc44', kind='component', component='game', action='install')
        recorded_components = [row.get('component') for row in self.journal.history()[-2:]]
        self.assertEqual(recorded_components, ['rmvpe', 'game'])

        import zipfile
        bundle = self.root / 'diag-redacted.zip'
        fake_dep_report = {
            'state': 'failed',
            'checked_files': 10,
            'qt6_ready': True,
            'native_audio': {},
            'errors': [
                {'component': 'mdx_model', 'file': str(self.root / 'dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx'), 'reason': None},
                {'component': 'mdx_metadata', 'file': r'C:\Users\AliceSecret\VWA\dependencies\models\mdx-model-data.json', 'reason': r'missing under C:\Users\AliceSecret\VWA'},
            ],
        }
        diag.export_diagnostic_bundle(bundle, 'summary', root=self.root, dependency_check=lambda full=False: fake_dep_report)
        with zipfile.ZipFile(bundle, 'r') as zf:
            dep_json = zf.read('dependency-quick-check.json').decode('utf-8')
        self.assertNotIn(str(self.root), dep_json)
        self.assertNotIn('AliceSecret', dep_json)
        self.assertIn('<VWA_ROOT>', dep_json)
        self.assertIn('<USER_HOME>', dep_json)

    def test_mixdown_preview_and_output_dir_classification(self):
        from vwa.app import error_recovery
        from vwa.mixdown.mixdown_transport import ServiceStartError, ServiceUnavailable

        explained = error_recovery.explain(ValueError('任务目录不能是磁盘根目录、系统目录或网络位置。'))
        self.assertEqual(explained['action'], 'output_directory')
        self.assertEqual(explained['title'], '输出目录不可用')

        self.assertEqual(
            diag.failure_fields(RuntimeError('ma_device_init(shared WASAPI) failed: (-200)'))['code'],
            'audio_output',
        )
        self.assertEqual(
            diag.failure_fields(RuntimeError('WASAPI output callback stopped responding'))['code'],
            'audio_output',
        )
        self.assertEqual(
            diag.failure_fields(ServiceStartError('常驻试听进程未就绪（returncode=None）'))['code'],
            'child_exit',
        )
        self.assertEqual(
            diag.failure_fields(ServiceUnavailable('常驻试听进程正在关闭'))['code'],
            'child_exit',
        )
        self.assertEqual(
            diag.failure_fields(RuntimeError('连续试听准备超时（45 秒），已自动取消'))['code'],
            'runtime',
        )
        self.assertEqual(
            diag.failure_fields(RuntimeError('找不到应用配置的 FFmpeg，请先检查 VWA 的运行时依赖。'))['code'],
            'dependency',
        )
        self.assertEqual(
            diag.failure_fields(RuntimeError('解码失败：test.wav。'))['code'],
            'invalid_input',
        )

    def test_failed_job_discovered_from_registered_paths_ui_state_and_explicit_hint(self):
        import zipfile

        def _make_failed_job(job_dir: Path, step: str, log_name: str, exc_line: str) -> None:
            job_dir.mkdir(parents=True, exist_ok=True)
            processor = {
                'state': 'failed',
                'current_step': step,
                'error': f'{log_name[:-4]} 失败（退出码 1）: {job_dir}\\audio\\lead.wav',
            }
            (job_dir / 'project.vwa.json').write_text(
                json.dumps({'preparation': {'status': 'error', 'processor': processor}}, ensure_ascii=False),
                encoding='utf-8',
            )
            (job_dir / log_name).write_text(
                f'{PRIVATE}\n'
                f'Traceback (most recent call last):\n'
                f'  File "{job_dir}\\midi.py", line 42, in run\n'
                f'{exc_line}\n',
                encoding='utf-8',
            )

        # 1) Single custom folder in config.json network_storage.registered_jobs (outside root/jobs)
        ext_root = Path(tempfile.mkdtemp(prefix='vwa-ext-job-', dir=APP / 'work'))
        try:
            secret_song = 'SecretTitle_20261229'
            reg_job = ext_root / 'single_parent' / secret_song
            _make_failed_job(reg_job, 'midi', 'midi_lead.log', 'RuntimeError: midi decode failed')
            (self.root / 'config.json').write_text(
                json.dumps({'network_storage': {'registered_jobs': [str(reg_job)]}}, ensure_ascii=False),
                encoding='utf-8',
            )
            out_zip = self.root / 'bundle-reg-job.zip'
            diag.export_diagnostic_bundle(out_zip, 'VWA: 4.2.4', root=self.root)
            with zipfile.ZipFile(out_zip, 'r') as zf:
                manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                status_text = zf.read('last-failed-job/status.json').decode('utf-8')
                trace_text = zf.read('last-failed-job/failure-trace.txt').decode('utf-8')
            self.assertTrue(manifest['has_failed_job_trace'])
            self.assertIn('RuntimeError: midi decode failed', trace_text)
            for payload in (json.dumps(manifest), status_text, trace_text):
                self.assertNotIn(PRIVATE, payload)
                self.assertNotIn(secret_song, payload)
                self.assertNotIn(str(reg_job), payload)

            # 2) Custom root in config.json network_storage.registered_job_roots
            roots_dir = ext_root / 'custom_roots'
            root_job = roots_dir / 'AnotherSecretSong'
            _make_failed_job(root_job, 'midi', 'midi_backing.log', 'ValueError: empty backing notes')
            (self.root / 'config.json').write_text(
                json.dumps({'network_storage': {'registered_job_roots': [str(roots_dir)]}}, ensure_ascii=False),
                encoding='utf-8',
            )
            files_roots = diag._recent_failed_job_bundle_entries(self.root, str(self.root))
            trace_roots = files_roots['last-failed-job/failure-trace.txt'].decode('utf-8')
            self.assertIn('ValueError: empty backing notes', trace_roots)
            self.assertNotIn('AnotherSecretSong', trace_roots)
            self.assertNotIn(PRIVATE, trace_roots)

            # 3) cache/ui-state.json last_song_path when config.json has no registered roots
            (self.root / 'config.json').unlink()
            ui_job = ext_root / 'ui_state_parent' / 'UiStateSecretSong'
            _make_failed_job(ui_job, 'separation', 'separation.log', 'MemoryError: allocation failed')
            ui_state = self.root / 'cache' / 'ui-state.json'
            ui_state.parent.mkdir(parents=True, exist_ok=True)
            ui_state.write_text(json.dumps({'last_song_path': str(ui_job)}, ensure_ascii=False), encoding='utf-8')
            files_ui = diag._recent_failed_job_bundle_entries(self.root, str(self.root))
            trace_ui = files_ui['last-failed-job/failure-trace.txt'].decode('utf-8')
            self.assertIn('MemoryError: allocation failed', trace_ui)
            self.assertNotIn('UiStateSecretSong', trace_ui)

            # 4) Explicit failed_job_dir hint (e.g., redirected Documents\VWA Jobs / in-memory task)
            ui_state.unlink()
            hint_job = ext_root / 'redirected_docs' / 'RedirectedSecretSong'
            _make_failed_job(hint_job, 'midi', 'midi_lead.log', 'KeyError: missing_track')
            hint_zip = self.root / 'bundle-hint.zip'
            diag.export_diagnostic_bundle(hint_zip, 'VWA: 4.2.4', root=self.root, failed_job_dir=hint_job)
            with zipfile.ZipFile(hint_zip, 'r') as zf:
                manifest_hint = json.loads(zf.read('manifest.json').decode('utf-8'))
                trace_hint = zf.read('last-failed-job/failure-trace.txt').decode('utf-8')
            self.assertTrue(manifest_hint['has_failed_job_trace'])
            self.assertIn('KeyError: missing_track', trace_hint)
            self.assertNotIn('RedirectedSecretSong', trace_hint)

            # 5) Implicit DEFAULT_JOBS_ROOT only activates when root == DATA_ROOT (never leaks into temp tests)
            docs_jobs = ext_root / 'docs_vwa_jobs'
            docs_job = docs_jobs / 'DocsSecretSong'
            _make_failed_job(docs_job, 'midi', 'midi_lead.log', 'IndexError: frame out of range')
            with patch.object(diag, 'DEFAULT_JOBS_ROOT', docs_jobs):
                # Isolated temp root != DATA_ROOT must NOT pick up DEFAULT_JOBS_ROOT
                self.assertEqual(diag._recent_failed_job_bundle_entries(self.root, str(self.root)), {})
                # When root == DATA_ROOT, DEFAULT_JOBS_ROOT IS discovered and redacted
                with patch.object(diag, 'DATA_ROOT', self.root):
                    files_docs = diag._recent_failed_job_bundle_entries(self.root, str(self.root))
                    trace_docs = files_docs['last-failed-job/failure-trace.txt'].decode('utf-8')
                    self.assertIn('IndexError: frame out of range', trace_docs)
                    self.assertNotIn('DocsSecretSong', trace_docs)
        finally:
            import shutil
            shutil.rmtree(ext_root, ignore_errors=True)

    def test_child_exit_extracts_allowlisted_exception_and_exit_code_only(self):
        fields = diag.failure_fields(
            raw=f'ValueError: bad pitch frame for {PRIVATE}\nmidi_lead 失败（退出码 1）'
        )
        self.assertEqual(fields['code'], 'child_exit')
        self.assertEqual(fields['exit_code'], 1)
        self.assertEqual(fields['exception'], 'ValueError')
        self.assertNotIn(PRIVATE, json.dumps(fields))

        ort_fields = diag.failure_fields(
            raw='onnxruntime.capi.onnxruntime_pybind11_state.RuntimeException: dml error\nmidi_backing 失败（退出码 1）'
        )
        self.assertEqual(ort_fields['code'], 'child_exit')
        self.assertEqual(ort_fields['exit_code'], 1)
        self.assertEqual(ort_fields['exception'], 'RuntimeException')

        custom_fields = diag.failure_fields(
            raw=f'PrivateSongCustomError: {PRIVATE}\nmidi_lead 失败（退出码 1）'
        )
        self.assertEqual(custom_fields['code'], 'child_exit')
        self.assertEqual(custom_fields['exit_code'], 1)
        self.assertNotIn('exception', custom_fields)
        self.assertNotIn('PrivateSongCustomError', json.dumps(custom_fields))
        self.assertNotIn(PRIVATE, json.dumps(custom_fields))


class IssuePackageTests(unittest.TestCase):
    def test_strict_projection_drops_free_form_values_and_identifiers(self):
        payload = {'schema': 1, 'event': 'failure', 'route': 'processing', 'code': 'invalid_input',
                   'kind': 'private-username', 'version': '1.0.0-secret', 'id': 'ab12ab12ab12',
                   'session': '000000000001', 'exception': 'PrivateName', 'frames': [['private_song.py', 2]],
                   'target': 'private.github.com', 'message': 'token=fixture-secret',
                   'audio': 'source.wav', 'lyrics': 'private lyric', 'project': 'private project',
                   'env': {'HOME': '/home/private'}}
        snapshot = diag.issue_diagnostics('4.0.0-beta.2', '6.10.3', 22631, 'idle', [payload, {}])
        raw = diag.issue_package_bytes(snapshot, ('Open the preparation page.', 'Inspect the state.', 'Restore default.'))
        self.assertEqual(snapshot['events'], [{'event': 'failure', 'route': 'processing', 'code': 'invalid_input'}])
        self.assertEqual(snapshot['vwa'], '4.0.0-beta.2')
        for value in (b'private', b'PrivateName', b'fixture-secret', b'ab12ab12ab12', b'source.wav'):
            self.assertNotIn(value, raw)
        self.assertEqual(json.loads(raw)['notes']['rollback'], 'Restore default.')
        self.assertEqual(raw.decode('utf-8').encode('utf-8'), raw)

    def test_flags_manual_leaks_and_limits(self):
        values = (r'C:\Users\Fixture\recording', r'\\fixture\private\song', '/home/fixture/secret',
                  '../private/draft', 'https://example.invalid/?token=value', '?auth=fixture',
                  'someone@example.invalid', 'username: Fixture', 'FixtureUser',
                  'Authorization: Bearer test-token', 'password: demo', 'ghp_1234567890fake',
                  'private.WAV', '[00:01.00] lyric', 'lyrics: original', 'source.ustx',
                  'project: internal data', '%USERPROFILE%', 'PERSONAL_VAR=private', '$env:PRIVATE',
                  'https%3A%2F%2Fexample.invalid%2F%3Fkey%3Dsecret', '隐' * 900, 'control\0value')
        for value in values:
            with self.subTest(value=value):
                self.assertTrue(diag.issue_note_problem(value, ('FixtureUser',)))
        self.assertFalse(diag.issue_note_problem('单击开始。\n恢复原来的开关设置。'))
        with self.assertRaises(ValueError):
            diag.issue_package_bytes({}, ('x' * (diag.ISSUE_PACKAGE_LIMIT + 1), '', ''))

    def test_build_local_agent_prompt_includes_vwa4_layout_and_summary(self):
        prompt = diag.build_local_agent_prompt(
            summary_text='VWA: 4.0.4 (flat)\n计算引擎: NVIDIA CUDA',
            issue_snapshot={'version': '4.0.4', 'task_state': 'failed'},
            install_root=r'D:\Apps\VWA',
            data_root=r'D:\Apps\VWA',
        )
        self.assertIn(r'D:\Apps\VWA', prompt)
        self.assertIn('cache/diagnostics/operations.jsonl', prompt)
        self.assertIn('pipeline.py', prompt)  # Explicitly warns not to look for retired v3 files
        self.assertIn('._pth', prompt)
        self.assertIn('VWA: 4.0.4 (flat)', prompt)
        self.assertIn('"task_state": "failed"', prompt)
        self.assertIn('只读诊断', prompt)


class DiagnosticRulePrecedenceTests(unittest.TestCase):
    def test_declarative_rule_table_codes_are_valid(self):
        self.assertGreaterEqual(len(diag._FAILURE_RULES), 20)
        for rule in diag._FAILURE_RULES:
            self.assertIsInstance(rule, diag.DiagnosticRule)
            self.assertIn(rule.code, diag._CODES)

    def test_rule_precedence_and_raw_only_boundaries(self):
        # InterruptedError beats WinError 10060
        interrupted = InterruptedError('winerror 10060')
        self.assertEqual(diag.failure_fields(interrupted)['code'], 'cancelled')

        # URLError(TimeoutError) beats generic URLError -> network
        self.assertEqual(diag.failure_fields(URLError(TimeoutError('slow')))['code'], 'network_timeout')
        self.assertEqual(diag.failure_fields(URLError(ConnectionResetError('reset')))['code'], 'network')

        # HTTP status beats disk_full / network text
        self.assertEqual(diag.failure_fields(raw='HTTP 502 空间不足')['code'], 'http')
        self.assertEqual(diag.failure_fields(raw='WinError 112')['code'], 'disk_full')
        self.assertEqual(diag.failure_fields(raw='WinError 32 PermissionError')['code'], 'file_busy')
        self.assertEqual(diag.failure_fields(raw='WinError 5')['code'], 'permission')
        self.assertEqual(diag.failure_fields(FileExistsError('exists'))['code'], 'file_exists')
        self.assertEqual(diag.failure_fields(FileNotFoundError('missing'))['code'], 'file_missing')
        self.assertEqual(diag.failure_fields(ImportError('x'))['code'], 'dependency')

        # Checksum / range / memory
        self.assertEqual(diag.failure_fields(raw='SHA-256 mismatch')['code'], 'checksum')
        self.assertEqual(diag.failure_fields(raw='不支持续传范围')['code'], 'range')
        self.assertEqual(diag.failure_fields(MemoryError('oom'))['code'], 'memory')

        # audio_output strictly precedes device even when both hints appear
        self.assertEqual(diag.failure_fields(raw='WASAPI failure 0x887a0004')['code'], 'audio_output')

        # device (DirectML / DXGI 0x887a0004) beats child_exit while still extracting exit_code
        dml_fields = diag.failure_fields(raw='DirectML 推理中断 0x887a0004\nmidi_lead 失败（退出码 1）')
        self.assertEqual(dml_fields['code'], 'device')
        self.assertEqual(dml_fields['exit_code'], 1)

        # asr_timeout beats child_exit
        asr_fields = diag.failure_fields(raw='ASR worker failed to start within 30s\nmidi 失败（退出码 2）')
        self.assertEqual(asr_fields['code'], 'asr_timeout')
        self.assertEqual(asr_fields['exit_code'], 2)

        # child_exit from returncode or raw Chinese exit pattern
        self.assertEqual(diag.failure_fields(raw='进程退出（-1073741819）')['exit_code'], -1073741819)
        self.assertEqual(diag.failure_fields(raw='进程退出（-1073741819）')['code'], 'child_exit')

        # raw_only rules apply when error is None, NOT when error is an opaque RuntimeError
        self.assertEqual(diag.failure_fields(raw='SSL: EOF occurred')['code'], 'network')
        self.assertEqual(diag.failure_fields(RuntimeError('The read operation timed out'))['code'], 'unexpected')
        self.assertEqual(diag.failure_fields(RuntimeError('Bad Gateway'))['code'], 'unexpected')

        # runtime / invalid_input / io / unexpected
        self.assertEqual(diag.failure_fields(TimeoutError('local wait'))['code'], 'runtime')
        self.assertEqual(diag.failure_fields(ValueError('bad value'))['code'], 'invalid_input')
        self.assertEqual(diag.failure_fields(OSError('generic io'))['code'], 'io')
        self.assertEqual(diag.failure_fields(RuntimeError('other'))['code'], 'unexpected')

        # Explicit valid code is preserved; invalid code falls back to rule classification
        self.assertEqual(diag.failure_fields(ValueError('x'), code='callback')['code'], 'callback')
        self.assertEqual(diag.failure_fields(ValueError('x'), code='not_a_code')['code'], 'invalid_input')


if __name__ == '__main__':
    unittest.main()
