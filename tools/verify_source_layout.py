"""Verify the canonical application source tree and its portable mapping."""
import json
from pathlib import Path


_LEGACY_ROOT_METADATA = (
    'publish-selectors.json',
    'source-files.json',
    'portable-files.json',
    'config.example.json',
    'version.json',
    'requirements-runtime.lock.txt',
)


def verify(root):
    root = Path(root).resolve()
    manifest = json.loads((root / 'packaging/source-files.json').read_text(encoding='utf-8'))
    portable = json.loads((root / 'packaging/portable-files.json').read_text(encoding='utf-8'))
    catalog = manifest['files']
    retired = manifest.get('retired_generated', ())
    stale = {name for name in retired if (root / name).exists()}
    stale.update(path.name for path in root.glob('*.py') if path.is_file())
    stale.update(name for name in _LEGACY_ROOT_METADATA if (root / name).is_file())
    legacy_quick = root / 'quick_ui'
    if legacy_quick.is_dir():
        stale.update(
            path.relative_to(root).as_posix()
            for path in legacy_quick.rglob('*')
            if path.is_file() and (path.suffix in ('.qml', '.js') or path.name == 'qmldir')
        )
    if stale:
        raise ValueError('Generated files remain. Run tools/Prepare-Source.ps1: ' + ', '.join(sorted(stale)))
    if len(catalog) != len(set(catalog)):
        raise ValueError('packaging/source-files.json contains duplicate paths')

    source = root / 'src'
    discovered = {'src/launch.py'} if (source / 'launch.py').is_file() else set()
    discovered.update(path.relative_to(root).as_posix() for path in (source / 'vwa').rglob('*.py'))
    discovered.update(path.relative_to(root).as_posix() for path in (source / 'quick_ui').rglob('*')
                      if path.is_file() and (path.suffix in ('.qml', '.js') or path.name == 'qmldir'))
    if 'src/launch.py' not in discovered or 'src/vwa/__init__.py' not in discovered or 'src/quick_ui/Main.qml' not in discovered:
        raise ValueError('The application entry point, package or main QML file is missing.')
    entries = {row['file']: row['source'] for row in portable['entries']}
    if len(entries) != len(portable['entries']):
        raise ValueError('packaging/portable-files.json contains duplicate paths')

    def application_path(name):
        return name == 'src/launch.py' or name.startswith(('src/vwa/', 'src/quick_ui/'))

    catalogued = {name for name in catalog if application_path(name)}
    packaged = {name for name, path in entries.items() if name == path and application_path(name)}
    wrong_targets = {name for name, path in entries.items() if application_path(path) and name != path}
    stray = {path.name for path in source.glob('*.py') if path.name != 'launch.py'}
    differences = (discovered ^ catalogued) | (discovered ^ packaged) | wrong_targets | stray
    if differences:
        raise ValueError('Canonical source and release inventories differ: ' + ', '.join(sorted(differences)))
    return len(discovered)


if __name__ == '__main__':
    print('Verified canonical source layout:', verify(Path(__file__).resolve().parents[1]))
