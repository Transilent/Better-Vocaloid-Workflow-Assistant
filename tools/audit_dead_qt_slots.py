"""List Qt members without textual consumers for manual dynamic-use review."""
import ast
from collections import Counter
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def candidates():
    references = Counter()
    definitions = []
    for folder, suffixes in [('src', {'.qml', '.js', '.py'}), ('tests', {'.py'}), ('tools', {'.py'})]:
        for path in (ROOT / folder).rglob('*'):
            if path.suffix not in suffixes:
                continue
            source = path.read_text(encoding='utf-8-sig')
            # Include quoted getattr/invokeMethod names, connections and QML bindings.
            references.update(re.findall(r'\w+', source))
            if path.parent != ROOT / 'src/vwa/ui' or not path.match('quick_*.py'):
                continue
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.FunctionDef):
                    continue
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and ast.unparse(dec.func).split('.')[-1] in ('Property', 'Slot'):
                        if not any(k.arg == 'name' for k in dec.keywords):
                            definitions.append((path.name, node.lineno, node.name))
                        break
    for path, line, name in sorted(definitions):
        if references[name] == 1 and not name.endswith('Event') and name not in {
            'event', 'eventFilter', 'componentComplete', 'classBegin', 'rowCount', 'data',
            'roleNames', 'setData', 'flags', 'paint', 'updatePaintNode', 'geometryChange',
        }:
            yield path, line, name


if __name__ == '__main__':
    for path, line, name in candidates():
        print(f'{path}:{line} {name}')
