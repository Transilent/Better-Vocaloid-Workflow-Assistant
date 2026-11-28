"""Run the actual Windows launcher and device switches with bundled Python."""
import json
import os
import subprocess
import struct
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
config = APP / 'config.json'
before = config.read_bytes()
workspace = APP/'cache/workspace.json'
before_workspace = workspace.read_bytes() if workspace.exists() else None
log = APP / 'launcher.log'
before_log = log.read_bytes() if log.exists() else None
diagnostic_log = APP/'diagnostics.log'
before_diagnostic = diagnostic_log.read_bytes() if diagnostic_log.exists() else None
env = dict(os.environ, PYTHONUTF8='1', PYTHONNOUSERSITE='1')
from tools import build_windows_launcher

release_version = json.loads((APP / 'packaging/version.json').read_text(encoding='utf-8'))['version']
assembly_version = build_windows_launcher.assembly_version(release_version)
launcher_template = (APP / 'tools/windows/Launcher.cs').read_text(encoding='utf-8')
assert build_windows_launcher.ASSEMBLY_VERSION_TOKEN in launcher_template
assert build_windows_launcher.INFORMATIONAL_VERSION_TOKEN in launcher_template
rendered_launcher = build_windows_launcher.render_launcher_source(launcher_template, release_version)
assert ('AssemblyVersion("%s")' % assembly_version) in rendered_launcher
assert ('AssemblyFileVersion("%s")' % assembly_version) in rendered_launcher

def run(name, *args):
    launcher = APP / name
    if not launcher.is_file():
        launcher = APP / 'tools' / name
    result = subprocess.run([str(Path(os.environ['WINDIR']) / 'System32/cmd.exe'),
                             '/d', '/c', str(launcher), *args], cwd=APP, env=env,
                            capture_output=True, timeout=60)
    assert result.returncode == 0, result.stdout.decode('utf-8', errors='replace')[-2000:]
    return result

try:
    assert not list(APP.glob('*.cmd')), 'The application must have one startup entry.'
    executable = APP / 'VWA.exe'
    if executable.is_file():
        data = executable.read_bytes()
        pe = struct.unpack_from('<I', data, 0x3c)[0]
        assert data[pe:pe + 4] == b'PE\x00\x00'
        assert struct.unpack_from('<H', data, pe + 24 + 68)[0] == 2, 'The launcher must use the Windows GUI subsystem'
        result = subprocess.run([str(executable), '--smoke-test', '--quick-runtime', env['VWA_TEST_QT6_ROOT']],
                                cwd=APP, env=env, timeout=60)
        assert result.returncode == 0
        text = log.read_text(encoding='utf-8')
        assert 'VWA Quick' in text and 'Quick GUI ready' in text
    diagnostic=run('Start-Diagnostics.bat', '--check', '--quick-runtime', env['VWA_TEST_QT6_ROOT'])
    assert '11 workspaces and startup dialogs are ready.' in diagnostic_log.read_text(encoding='utf-8'), (
        diagnostic_log.read_text(encoding='utf-8'),diagnostic.stdout.decode(errors='replace'),diagnostic.stderr.decode(errors='replace'))
    original_state = json.loads(before_workspace) if before_workspace else {}
    from vwa.preparation.workflow import default_graph, DEFAULT_OPTIONS
    fixture_state = {**original_state, 'workflow': {'graph': default_graph(), 'options': dict(DEFAULT_OPTIONS), 'presets': {}, 'preset': '自定义'},
                     'quick_preparation': {'version': 1, 'options': {'separation_device': 'cpu', 'midi_device': 'cpu'}}}
    workspace.parent.mkdir(exist_ok=True)
    workspace.write_text(json.dumps(fixture_state),encoding='utf-8')
    for launcher, device in [('Use-CPU.bat', 'cpu'), ('Use-GPU.bat', 'dml')]:
        run(launcher)
        actual = json.loads(config.read_text(encoding='utf-8'))
        assert actual['separation_device'] == actual['midi_device'] == device
        actual_state = json.loads(workspace.read_text(encoding='utf-8'))
        assert actual_state['workflow']['options']['separation_device'] == actual_state['workflow']['options']['midi_device'] == device
        assert actual_state['quick_preparation']['options'] == {'separation_device': device, 'midi_device': device}
        assert {k:v for k,v in actual_state.items() if k not in ('workflow', 'quick_preparation')} == {
            k:v for k,v in original_state.items() if k not in ('workflow', 'quick_preparation')}
        original = json.loads(before)
        assert {k: v for k, v in actual.items() if k not in {'separation_device', 'midi_device'}} == {
            k: v for k, v in original.items() if k not in {'separation_device', 'midi_device'}}
finally:
    config.write_bytes(before)
    if before_workspace is None:
        workspace.unlink(missing_ok=True)
    else:
        workspace.write_bytes(before_workspace)
    if before_log is None:
        log.unlink(missing_ok=True)
    else:
        log.write_bytes(before_log)
    if before_diagnostic is None:
        diagnostic_log.unlink(missing_ok=True)
    else:
        diagnostic_log.write_bytes(before_diagnostic)
print('PASS: actual batch launcher and CPU/GPU settings; configuration restored')
