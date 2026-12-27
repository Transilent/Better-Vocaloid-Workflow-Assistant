"""Run with --installed to smoke-test the console script from a clean venv."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
INSTALLED = '--installed' in sys.argv


class Smoke(unittest.TestCase):
    def test_stdio(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs/song'
            job.mkdir(parents=True)
            (job / 'request.json').write_text('{}', encoding='utf-8')
            score = job / 'test.svp'
            note = dict(onset=0, duration=705600000, pitch=60, lyrics='la', phonemes='', attributes={})
            score.write_text(json.dumps(dict(
                version=130,
                time=dict(meter=[dict(index=0, numerator=4, denominator=4)],
                          tempo=[dict(position=0, bpm=120)]),
                library=[],
                tracks=[dict(
                    name='Lead', dispColor='ff7db235', dispOrder=0, renderEnabled=False,
                    mixer=dict(gainDecibel=0.0, pan=0.0, mute=False, solo=False, display=True),
                    mainRef=dict(groupID='lead', blickOffset=0, pitchOffset=0, isInstrumental=False,
                                 database=dict(name='', language='', phoneset='', backendType='')),
                    mainGroup=dict(name='main', uuid='lead', parameters=dict(
                        pitchDelta=dict(mode='cubic', points=[]),
                        loudness=dict(mode='cubic', points=[]),
                        tension=dict(mode='cubic', points=[]),
                        breathiness=dict(mode='cubic', points=[]),
                        voicing=dict(mode='cubic', points=[]),
                        gender=dict(mode='cubic', points=[]),
                    ), notes=[note]),
                    groups=[],
                )],
            )), encoding='utf-8')
            original = score.read_bytes()
            if INSTALLED:
                cmd = [str(Path(sys.executable).with_name('vwa-mcp.exe' if os.name == 'nt' else 'vwa-mcp'))]
            else:
                from tools import build_vwa_mcp_wheel as builder
                builder.stage(root)
                cmd = [sys.executable, '-B', '-c',
                       f'import sys; sys.path.insert(0, {tmp!r}); from vwa.mcp.server import main; main()']
            cmd.extend(['--jobs-dir', str(root / 'jobs'), '--exchange-root', tmp])
            env = dict(os.environ, VWA_DESKTOP_ROOT=str(root / 'absent'))
            env.pop('PYTHONPATH', None)

            def rpc(*requests):
                payload = ''.join(json.dumps(dict(jsonrpc='2.0', id=i, method=m, params=p)) + '\n'
                                  for i, (m, p) in enumerate(requests))
                proc = subprocess.run(cmd, input=payload.encode(), capture_output=True, env=env, cwd=root,
                                      timeout=40)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                rows = [json.loads(line) for line in proc.stdout.splitlines()]
                self.assertEqual([row['id'] for row in rows], list(range(len(requests))), proc.stderr)
                return [row['result'] for row in rows]

            def call(name, **args):
                return 'tools/call', dict(name=name, arguments=args)

            def song(action, **args):
                return call('song_ops', project='song', action=action, args=args)

            init = ('initialize', dict(protocolVersion='2025-06-18', capabilities={},
                                       clientInfo=dict(name='smoke', version='1')))
            hello, listing, info, caps, inspected = rpc(init, ('tools/list', {}), call('get_diagnostics'),
                                                       song('describe_capabilities'), song('inspect_tuning', source='test.svp'))
            self.assertEqual(hello['serverInfo']['name'], 'VWA')
            self.assertEqual(len(listing['tools']), 10)
            for row in (info, caps):
                data = row['structuredContent']
                self.assertEqual(data['runtime_tier'], 'lightweight_score')
                self.assertIn('run_preparation', data['desktop_required_tools'])
                self.assertIn('song_ops', data['available_tools'])
            self.assertFalse(inspected['isError'], inspected)
            target = inspected['structuredContent']['notes'][0]['note_id']
            edit = dict(source='test.svp', ops=[dict(op='transpose', note_id=target, semitones=1)])
            _, preview, changed, after, undo, heavy = rpc(
                init, song('preview_edits', **edit), song('edit_notes', **edit),
                song('inspect_tuning', source='test.svp'), song('undo_last'), call('run_preparation'))
            for row in (preview, changed, after, undo):
                self.assertFalse(row['isError'], row)
            self.assertTrue(preview['structuredContent']['dry_run'])
            self.assertEqual(after['structuredContent']['notes'][0]['pitch'], 61)
            self.assertEqual(score.read_bytes(), original)
            self.assertTrue(heavy['isError'])
            self.assertEqual(heavy['structuredContent']['code'], 'RUNTIME_REQUIRED')
            # Phase C2 lightweight_score white-box actions: inspect_phrases + arrange_phrase_styles
            _, harmony = rpc(init, song('generate_harmony_track', source='test.svp'))
            self.assertFalse(harmony['isError'], harmony)
            self.assertGreater(harmony['structuredContent']['note_count'], 0)
            _, phrases_res, arranged_res = rpc(
                init,
                song('inspect_phrases', source='test.svp', attach_reference_lyrics='你好。'),
                song('arrange_phrase_styles', source='test.svp',
                     assignments=[dict(phrase_indices=[0], source='style', card='gentle', strength=0.6)]),
            )
            self.assertFalse(phrases_res['isError'], phrases_res)
            self.assertEqual(phrases_res['structuredContent']['phrases'][0]['lyric_display'], '你好。')
            self.assertEqual(phrases_res['structuredContent']['phrases'][0]['score_lyrics'], 'la')
            self.assertFalse(arranged_res['isError'], arranged_res)
            self.assertTrue(Path(arranged_res['structuredContent']['file']).is_file())
            # Wave 3-4 lightweight_score actions: audit_score + audit_tone_alignment + finalize_host_project
            _, audited, tone_audited, rescue, fin_dry, fin_ok, fin_xhost = rpc(
                init,
                song('audit_score', source='test.svp'),
                song('audit_tone_alignment', source='test.svp'),
                song('rescue_tone_pitch', source='test.svp', dry_run=True),
                song('finalize_host_project', source='test.svp', voicebank_name='Asterian', dry_run=True),
                song('finalize_host_project', source='test.svp', voicebank_name='Asterian'),
                song('finalize_host_project', source='test.svp', target_host='ustx', voicebank_name='DiffSinger'),
            )
            self.assertFalse(audited['isError'], audited)
            self.assertFalse(tone_audited['isError'], tone_audited)
            self.assertFalse(rescue['isError'], rescue)
            self.assertTrue(rescue['structuredContent']['dry_run'])
            self.assertFalse(fin_dry['isError'], fin_dry)
            self.assertTrue(fin_dry['structuredContent']['host_ready'], fin_dry)
            self.assertFalse(fin_ok['isError'], fin_ok)
            self.assertTrue(fin_ok['structuredContent']['host_ready'], fin_ok)
            self.assertTrue(Path(fin_ok['structuredContent']['file']).is_file())
            if info['structuredContent'].get('export_runtime_ready'):
                self.assertFalse(fin_xhost['isError'], fin_xhost)
                self.assertTrue(fin_xhost['structuredContent']['host_ready'], fin_xhost)
                self.assertEqual(fin_xhost['structuredContent']['target_host'], 'ustx')
                self.assertTrue(Path(fin_xhost['structuredContent']['file']).is_file())
            else:
                self.assertTrue(fin_xhost['isError'], fin_xhost)
                self.assertEqual(fin_xhost['structuredContent']['code'], 'RUNTIME_REQUIRED', fin_xhost)

    def test_installed_wheel_modules_import_cleanly(self):
        """Run on both Windows and Ubuntu CI (--installed) to catch missing transitive imports & OS traps."""
        if not INSTALLED:
            return
        import importlib
        import vwa as installed_vwa
        pkg_root = Path(installed_vwa.__file__).resolve().parent
        mods = []
        for py_file in sorted(pkg_root.rglob('*.py')):
            rel = py_file.relative_to(pkg_root.parent).with_suffix('')
            parts = rel.parts[:-1] if rel.name == '__init__' else rel.parts
            mods.append('.'.join(parts))
        self.assertGreater(len(mods), 80)
        for name in mods:
            importlib.import_module(name)


class WindowsImports(ast.NodeVisitor):
    """Inspect code executed on import, including class bodies and function defaults."""

    def __init__(self):
        self.aliases = {}
        self.errors = []

    def check(self, node, name):
        if name.split('.')[0] in {'winreg', 'msvcrt', 'winsound', 'nt'} or name in {
            'os.startfile', 'ctypes.windll', 'ctypes.WinDLL'
        }:
            self.errors.append((node.lineno, name))

    def visit_Import(self, node):
        for alias in node.names:
            self.check(node, alias.name)
            if alias.asname:
                self.aliases[alias.asname] = alias.name

    def visit_ImportFrom(self, node):
        if not node.level:
            for alias in node.names:
                self.check(node, f'{node.module}.{alias.name}')

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name):
            name = node.value.id
            self.check(node, f'{self.aliases.get(name, name)}.{node.attr}')
        self.generic_visit(node)

    def visit_If(self, node):
        test = node.test
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.NotEq)):
            pair = {ast.unparse(test.left), ast.unparse(test.comparators[0])}
            if pair in ({"os.name", "'nt'"}, {"sys.platform", "'win32'"}):
                for stmt in node.orelse if isinstance(test.ops[0], ast.Eq) else node.body:
                    self.visit(stmt)
                return
        self.generic_visit(node)

    def visit_Try(self, node):
        def catches_import_error(handler):
            types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            return any(isinstance(t, ast.Name) and t.id == 'ImportError' for t in types)

        if any(catches_import_error(handler) for handler in node.handlers):
            for stmt in (*node.handlers, *node.orelse, *node.finalbody):
                self.visit(stmt)
        else:
            self.generic_visit(node)

    def visit_FunctionDef(self, node):
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        self.visit(node.args)


class Package(unittest.TestCase):
    def test_windows_import_guard_branches(self):
        guard = WindowsImports()
        guard.visit(ast.parse("""
import ctypes as api
if os.name == 'nt':
    import winreg
else:
    import winsound
if sys.platform != 'win32':
    api.windll.kernel32
else:
    import msvcrt
try:
    import nt
except ImportError:
    from os import startfile
class Example:
    library = api.WinDLL('example')
    def deferred(self):
        import winreg
"""))
        self.assertEqual([name for _, name in guard.errors],
                         ['winsound', 'ctypes.windll', 'os.startfile', 'ctypes.WinDLL'])

    def test_staged_windows_imports(self):
        from tools import build_vwa_mcp_wheel as builder
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            builder.stage(root)
            files = sorted(root.rglob('*.py'))
            self.assertTrue(files)
            for path in files:
                with self.subTest(module=path.relative_to(root)):
                    guard = WindowsImports()
                    guard.visit(ast.parse(path.read_bytes(), filename=str(path)))
                    self.assertEqual(guard.errors, [])

    def test_metadata(self):
        registry = json.loads((ROOT / 'server.json').read_text(encoding='utf-8'))
        folder = ROOT / 'packaging/vwa-mcp'
        project = tomllib.loads((folder / 'pyproject.toml').read_text(encoding='utf-8'))['project']
        self.assertEqual(project['scripts']['vwa-mcp'], 'vwa.mcp.server:main')
        self.assertEqual(project['requires-python'], '>=3.11')
        self.assertEqual(set(project['dependencies']), {'numpy', 'mido', 'PyYAML', 'lxml'})
        self.assertEqual(registry['name'], 'io.github.Transilent/vwa-mcp')
        self.assertLessEqual(len(registry['description']), 100)
        self.assertIn('mcp-name: ' + registry['name'], (folder / 'README.md').read_text(encoding='utf-8'))
        self.assertEqual(registry['version'], project['version'])
        self.assertEqual(registry['packages'], [dict(registryType='pypi', identifier=project['name'],
                                                    version=project['version'], transport=dict(type='stdio'))])
        from vwa.mcp import server
        self.assertEqual(server.SERVER_INFO['version'], project['version'])

    def test_detection(self):
        from vwa.state import mcp_runtime_tier as tier
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                patch.dict(os.environ, VWA_DESKTOP_ROOT=tmp):
            self.assertEqual(tier.detect_runtime_tier(), tier.LIGHT)
            root = Path(tmp).resolve()
            python = root / tier.PYTHONS[0]
            for marker in (python, root / 'src/vwa/mcp/server.py'):
                marker.parent.mkdir(parents=True)
                marker.touch()
            self.assertEqual(tier.desktop_root(), root)
            with patch.object(tier, 'APP_ROOT', root), patch.object(sys, 'executable', str(python)):
                self.assertEqual(tier.detect_runtime_tier(), tier.FULL)

    def test_config(self):
        from vwa.state.mcp_setup_helper import config_snippet
        text = config_snippet('Cursor', 'exchange', runtime_tier='lightweight_score', jobs_dir='jobs')
        config = json.loads(text)['mcpServers']['vwa']
        self.assertEqual(config['command'], 'uvx')
        self.assertEqual(config['args'], ['vwa-mcp', '--exchange-root', 'exchange'])
        self.assertEqual(config['env']['VWA_JOBS_DIR'], 'jobs')

    def test_required(self):
        from vwa.mcp import server
        from vwa.state import mcp_runtime_tier as tier
        scope = server.Scope()
        scope.tier = tier.LIGHT
        with patch.object(tier, 'export_runtime', return_value=None):
            for name, args in [('convert_score_project', dict(source='a', target_format='svp')),
                               ('package_delivery', dict(project='song')),
                               *(('song_ops', dict(project='song', action=a)) for a in tier.DESKTOP_ACTIONS)]:
                reply = server.invoke(scope, dict(name=name, arguments=args))
                self.assertTrue(reply['isError'])
                data = reply['structuredContent']
                self.assertEqual(data['error_code'], 'RUNTIME_REQUIRED')
                self.assertTrue(data['never_auto_download'])
                self.assertTrue(data['release_url'].endswith('/releases/latest'))
                self.assertEqual(data['recommended_installer'], 'VWA-Setup-x64.exe')

    def test_wheel(self):
        from tools import build_vwa_mcp_wheel as builder
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            if not all(importlib.util.find_spec(x) for x in ('setuptools', 'wheel')):
                self.skipTest('Build backend unavailable')
            wheel = builder.build(Path(tmp))
            self.assertLess(wheel.stat().st_size, 2**21)
            with ZipFile(wheel, 'a') as archive:
                archive.writestr('vwa/ui/test.dll', b'')
            with self.assertRaises(ValueError):
                builder.validate_wheel(wheel)

    def test_wheel_staged_modules_import_in_isolation(self):
        """Every staged vwa-mcp module must import cleanly with zero missing internal dependencies."""
        from tools import build_vwa_mcp_wheel as builder
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            stage_dir = Path(tmp)
            builder.stage(stage_dir)
            mods = []
            for py_file in sorted((stage_dir / 'vwa').rglob('*.py')):
                rel = py_file.relative_to(stage_dir).with_suffix('')
                parts = rel.parts[:-1] if rel.name == '__init__' else rel.parts
                mods.append('.'.join(parts))
            script = (
                'import importlib, json, sys\n'
                f'sys.path.insert(0, {str(stage_dir)!r})\n'
                f'mods = {json.dumps(mods)}\n'
                'errors = []\n'
                'for name in mods:\n'
                '    try:\n'
                '        importlib.import_module(name)\n'
                '    except Exception as exc:\n'
                '        errors.append(f"{name}: {type(exc).__name__}: {exc}")\n'
                'if errors:\n'
                '    print("\\n".join(errors), file=sys.stderr)\n'
                '    sys.exit(1)\n'
            )
            env = dict(os.environ, VWA_DESKTOP_ROOT=str(stage_dir / 'absent'))
            env.pop('PYTHONPATH', None)
            proc = subprocess.run([sys.executable, '-I', '-B', '-c', script],
                                  capture_output=True, text=True, env=env, cwd=stage_dir, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_oidc_publish_workflow(self):
        import yaml

        wf = ROOT / '.github/workflows/publish-vwa-mcp.yml'
        text = wf.read_text(encoding='utf-8')
        data = yaml.safe_load(text)
        self.assertIn('publish-pypi', data['jobs'])
        self.assertIn('publish-mcp-registry', data['jobs'])
        self.assertEqual(data['jobs']['publish-pypi']['permissions'], {'id-token': 'write'})
        self.assertEqual(data['jobs']['publish-mcp-registry']['permissions'], {'id-token': 'write', 'contents': 'read'})
        self.assertIn('pypa/gh-action-pypi-publish@release/v1', text)
        self.assertIn('mcp-publisher login github-oidc', text)
        self.assertIn('sha256sum -c -', text)
        self.assertNotIn('PYPI_API_TOKEN', text)
        self.assertNotIn('MCP_TOKEN', text)


if __name__ == '__main__':
    if INSTALLED:
        unittest.main(argv=[sys.argv[0], 'Smoke'])
    else:
        sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
        unittest.main()
