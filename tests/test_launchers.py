"""Run the actual Windows launcher with bundled Python."""
import unittest
import json
import os
import subprocess
import struct
import shutil
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]


class LaunchersTests(unittest.TestCase):
    def test_bundled_runtime_and_launcher_state(self):
        config = APP / 'config.json'
        before = config.read_bytes()
        workspace = APP/'cache/ui-state.json'
        before_workspace = workspace.read_bytes() if workspace.exists() else None
        log = APP / 'launcher.log'
        before_log = log.read_bytes() if log.exists() else None
        diagnostic_log = APP/'diagnostics.log'
        before_diagnostic = diagnostic_log.read_bytes() if diagnostic_log.exists() else None
        env = dict(os.environ, PYTHONUTF8='1', PYTHONNOUSERSITE='1', VWA_TEST_INTERPRETER=sys.executable)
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

        # The launchers resolve a relative python.exe. A small test forwarder
        # invokes the installed interpreter without copying its runtime.
        portable = APP / 'dependencies/vocal2midi/python'
        shimmed = not portable.is_dir()
        if shimmed:
            assert env.get('VWA_TESTING') == '1' and APP.parent.name in ('sb', 'test-sandboxes')
            portable.mkdir(parents=True)
            forwarder = APP / 'work/TestPythonForwarder.cs'
            forwarder.write_text(r"""
using System;
using System.Diagnostics;
using System.Text.RegularExpressions;

class TestPythonForwarder
{
    static int Main()
    {
        string args = Regex.Replace(Environment.CommandLine, @"^(""[^""]+""|\S+)\s*", "");
        var info = new ProcessStartInfo(Environment.GetEnvironmentVariable("VWA_TEST_INTERPRETER"), args);
        info.UseShellExecute = false;
        using (var child = Process.Start(info))
        {
            child.WaitForExit();
            return child.ExitCode;
        }
    }
}
""", encoding='utf-8')
            compiler = Path(env['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
            subprocess.run([str(compiler), '/nologo', '/out:' + str(portable / 'python.exe'), str(forwarder)],
                           check=True, capture_output=True, timeout=20)
            shutil.copyfile(portable / 'python.exe', portable / 'pythonw.exe')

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
            assert 'workspaces are ready.' in diagnostic_log.read_text(encoding='utf-8'), (
                diagnostic.stdout.decode(errors='replace'), diagnostic.stderr.decode(errors='replace'))
            for retired in ('Use-CPU.bat', 'Use-GPU.bat', 'Check-Dependencies.bat'):
                assert not (APP / 'tools' / retired).exists()
        finally:
            if shimmed:
                (portable / 'python.exe').unlink()
                (portable / 'pythonw.exe').unlink()
                portable.rmdir()
                forwarder.unlink()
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
        print('PASS: actual batch launcher and startup diagnostics; configuration restored')


if __name__ == '__main__':
    unittest.main()
