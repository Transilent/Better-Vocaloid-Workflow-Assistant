"""Read-only runtime evidence. Wrap pefile (MIT) for normal and delay imports.

GNU objdump -p is a fallback for development hosts without pefile. A nonempty
delay table requires pefile and is reported unresolved on fallback. No package
is safe to remove based on static evidence alone.
"""
import argparse
import ast
from email.parser import BytesHeaderParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

PROTECTED = {
    'joblib', 'scikit-learn', 'sklearn', 'sympy', 'mpmath', 'pywin32', 'win32crypt', 'pyworld',
    'QtNetwork.pyd', 'Qt6Network.dll', 'Qt6OpenGL.dll', 'opengl32sw.dll',
}
QML_IMPORT = re.compile(r'^\s*import\s+([\w.]+)', re.MULTILINE)
PLUGIN = re.compile(r'^\s*(?:optional\s+)?plugin\s+(\S+)', re.MULTILINE)


def python_imports(source, registered=None):
    names = set()
    for node in ast.walk(ast.parse(source)):
        if (registered is not None and isinstance(node, ast.Call) and len(node.args) > 1
                and getattr(node.func, 'id', '') == 'qmlRegisterType'
                and isinstance(node.args[1], ast.Constant)):
            registered.add(node.args[1].value)
        if isinstance(node, ast.Import):
            names.update(item.name.split('.')[0] for item in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names.add(node.module.split('.')[0])
        elif (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
              and isinstance(node.args[0].value, str)
              and (getattr(node.func, 'id', '') in ('__import__', 'import_module')
                   or getattr(node.func, 'attr', '') == 'import_module')):
            names.add(node.args[0].value.split('.')[0])
    return names - {''}


def parse_objdump(output):
    delay = re.search(r'Entry d\s+([0-9a-f]+)\s+([0-9a-f]+)\s+Delay Import', output, re.I)
    if not delay or int(delay[2], 16):
        raise ValueError('Install pefile to inspect the delay import table')
    return {'imports': sorted(set(re.findall(r'DLL Name:\s+(\S+)', output))), 'delay_imports': []}


def pe_imports(path):
    try:
        import pefile
    except ImportError:
        executable = shutil.which('objdump')
        if not executable:
            raise ValueError('Install pefile for PE analysis')
        output = subprocess.run([executable, '-p', str(path)], capture_output=True, check=True,
                                text=True, errors='replace', timeout=30).stdout
        return parse_objdump(output)
    try:
        with pefile.PE(str(path), fast_load=True) as pe:
            pe.parse_data_directories(directories=[1, 13], import_dllnames_only=True)
            result = {}
            for index, field, key in ((1, 'DIRECTORY_ENTRY_IMPORT', 'imports'),
                                      (13, 'DIRECTORY_ENTRY_DELAY_IMPORT', 'delay_imports')):
                names = {row.dll.decode('ascii') for row in getattr(pe, field, ())}
                if pe.OPTIONAL_HEADER.DATA_DIRECTORY[index].Size and not names:
                    raise ValueError('Unreadable ' + field)
                result[key] = sorted(names)
            return result
    except pefile.PEFormatError as error:
        raise ValueError(str(error)) from error


def audit(runtime_dir):
    root = Path(runtime_dir).resolve(strict=True)
    qt = root / 'runtime/qt6/PySide6'
    unresolved = []
    imports, qml, registered, protected = set(), set(), set(), set(PROTECTED)
    metadata, binaries, plugins = {}, {}, {}
    for folder in (root / 'src', root / 'vendor/yt_dlp'):
        if not folder.is_dir():
            unresolved.append(folder.relative_to(root).as_posix())
        for path in sorted(folder.rglob('*.py')):
            try:
                imports.update(python_imports(path.read_bytes(), registered))
            except (SyntaxError, OSError, ValueError) as exc:
                unresolved.append(f'{path.relative_to(root)}: {exc}')
        for path in folder.rglob('*.qml'):
            qml.update(QML_IMPORT.findall(path.read_text(encoding='utf-8-sig')))
    available = set()
    for folder in (root / 'dependencies', root / 'vendor', root / 'runtime'):
        for path in sorted(folder.rglob('*.dist-info/METADATA')):
            with path.open('rb') as stream:
                message = BytesHeaderParser().parse(stream)
            name = message.get('Name')
            if not name:
                unresolved.append(str(path.relative_to(root)))
                continue
            metadata[path.relative_to(root).as_posix()] = {
                'name': name, 'version': message.get('Version'),
                'requires_dist': message.get_all('Requires-Dist', []),
            }
        for path in folder.rglob('*.dll'):
            available.add(path.name.lower())
            if path.name.lower().startswith(('msvcp', 'vcruntime', 'concrt')):
                protected.add(path.name)
    if not metadata:
        unresolved.append('No distribution metadata found')
    for path in sorted(qt.rglob('qmldir')):
        plugins[path.relative_to(qt).as_posix()] = PLUGIN.findall(path.read_text(encoding='utf-8-sig'))
    for module in sorted(qml):
        if module not in registered and not any(
                base.joinpath(*module.split('.'), 'qmldir').is_file()
                for base in (qt / 'qml', root / 'src/quick_ui')):
            unresolved.append('QML ' + module)
    needed = set()
    for path in sorted(qt.rglob('*')):
        if path.suffix.lower() not in ('.pyd', '.dll') or not path.is_file():
            continue
        key = path.relative_to(qt).as_posix()
        try:
            row = binaries[key] = pe_imports(path)
            needed.update(row['imports'] + row['delay_imports'])
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            unresolved.append(f'{key}: {exc}')
    if not binaries:
        unresolved.append('No Qt PE files parsed')
    system = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32'
    for name in needed:
        if name.lower() in available:
            protected.add(name)
        elif not name.lower().startswith(('api-ms-', 'ext-ms-')) and not (system / name).is_file():
            unresolved.append('DLL ' + name)
    return dict(schema=1, distributions=metadata, python_imports=sorted(imports),
                pe_imports=binaries, qml_imports=sorted(qml), qml_plugins=plugins,
                do_not_prune=sorted(protected), candidate_removals=[], unresolved=sorted(set(unresolved)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-dir', type=Path, required=True)
    args = parser.parse_args()
    json.dump(audit(args.runtime_dir), sys.stdout, indent=2, sort_keys=True)
    print()


if __name__ == '__main__':
    main()
