"""Verify the source checkout and portable mapping without generating mirrors."""
import unittest
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

APP = Path(__file__).resolve().parents[1]


class SourceLayoutTests(unittest.TestCase):
    def test_portable_mapping_impact_selection_and_source_inventory(self):
        if str(APP) not in sys.path:
            sys.path.insert(0, str(APP))

        from tools.build_portable import package_sources
        from tools.package_inventory import load_source_inventory, select_application_entries
        from tools.select_impacted_tests import impacted_tests
        from tools.update_apply import validate_file, validate_quick_program
        from tools.verify_source_layout import verify
        shell = Path(os.environ['WINDIR']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        portable = json.loads((APP / 'packaging/portable-files.json').read_text(encoding='utf-8'))['entries']
        catalog = sorted({row['source'] for row in portable} | {'packaging/portable-files.json', 'packaging/package-rules.json', 'tools/Prepare-Source.ps1'})
        for entry in portable:
            name = entry['file']
            if name != 'config.json' and not name.startswith(('dependencies/', 'models/', 'vendor/')):
                validate_file({'file': name, 'bytes': 0, 'sha256': '0' * 64})

        canonical_count = verify(APP)
        qml_guards = {'test_governance_guards.py', 'test_wave3_qml_zero_warning_gate.py',
                      'test_qml_loader_and_dialog_matrix.py'}
        assert qml_guards | {'test_workspace_routes.py'} <= set(impacted_tests(APP, ['src/quick_ui/core/ArtifactDrawer.qml']))
        assert qml_guards | {'test_chorus_workbench.py'} <= set(impacted_tests(APP, ['src/quick_ui/ChorusTimeline.qml']))
        assert 'test_tuning_workflow.py' in impacted_tests(APP, ['tests/factories.py'])
        assert 'test_stage3b_desktop_ux.py' in impacted_tests(APP, ['tests/qt_harness.py'])
        source_map = package_sources()
        _, rows = load_source_inventory(APP)
        candidate, _, _ = select_application_entries(rows)
        mandatory = {'src/launch.py', 'src/vwa/app/launch.py', 'src/quick_ui/Main.qml'}
        assert mandatory <= source_map.keys() and mandatory <= candidate.keys()
        program = {target for target in source_map
                   if target == 'src/launch.py' or target.startswith(('src/vwa/', 'src/quick_ui/'))}
        assert len(program) == canonical_count and all(source_map[target] == target for target in program)
        validate_quick_program({*program, 'tools/update_apply.py', 'version.json'})
        diagnostics = (APP / 'tools/Start-Diagnostics.bat').read_text(encoding='utf-8')
        assert 'if exist' in diagnostics.lower() and 'prepare-source.ps1' in diagnostics.lower()
        assert r'src\launch.py' in diagnostics

        (APP / 'work').mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='source-layout-', dir=APP / 'work', ignore_cleanup_errors=True) as folder:
            checkout = Path(folder) / 'checkout with spaces'
            for name in catalog:
                if name.startswith(('src/', 'packaging/')) or name == 'tools/Prepare-Source.ps1':
                    target = checkout / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(APP / name, target)

            existing = {
                'config.json': b'KEEP SETTINGS',
                'jobs/task.json': b'KEEP PROJECT',
                'user-presets/library.json': b'KEEP PRESETS',
            }
            for name, content in existing.items():
                path = checkout / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            stale = [checkout / 'app.py', checkout / 'launch.py', checkout / 'quick_ui/Main.qml']
            for path in stale:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'old mirror')
            try:
                verify(checkout)
            except ValueError as error:
                assert 'Generated files remain' in str(error)
            else:
                raise AssertionError('Generated mirrors passed the layout check.')

            command = [str(shell), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                       str(checkout / 'tools/Prepare-Source.ps1')]
            for attempt in range(2):
                result = subprocess.run(command, capture_output=True, timeout=30)
                assert result.returncode == 0, (result.stdout + result.stderr).decode(errors='replace')
                assert verify(checkout) == verify(APP)
                assert not any(path.exists() for path in stale)
                assert all((checkout / name).read_bytes() == content for name, content in existing.items())
                if attempt == 0:
                    (checkout / 'src/launch.py').write_bytes(b'# Updated developer source\n')
            assert (checkout / 'src/launch.py').read_bytes() == b'# Updated developer source\n'
            (checkout / 'config.json').unlink()
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            assert (checkout / 'config.json').read_bytes() == (checkout / 'packaging/config.example.json').read_bytes()
        print('PASS: canonical source layout, repeat preparation and user-data preservation')


if __name__ == '__main__':
    unittest.main()
