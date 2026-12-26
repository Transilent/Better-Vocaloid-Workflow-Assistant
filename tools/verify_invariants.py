"""Verify docs/invariants.json schema and repository-relative file anchors.

Pure standard-library check designed to run in L0 CI without Qt or GPU runtime.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path, PurePosixPath
import sys

ROOT = Path(__file__).resolve().parents[1]
VALID_SEVERITIES = frozenset({'must', 'should'})


def _guard_symbols(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    symbols = set()
    for node in tree.body:
        if isinstance(node, functions):
            symbols.add(node.name)
        elif isinstance(node, ast.ClassDef):
            symbols.update(f'{node.name}.{method.name}' for method in node.body
                           if isinstance(method, functions))
    return symbols


def _validate_guard(root: Path, ref: str, symbols: dict[Path, set[str]]) -> None:
    name, separator, symbol = ref.partition('::')
    path = PurePosixPath(name)
    if (not separator or not symbol or path.is_absolute() or path.as_posix() != name
            or '..' in path.parts or '\\' in name or ':' in name or path.suffix != '.py'):
        raise ValueError('expected a clean repo-relative Python path and symbol')
    target = (root / path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError('missing file or path outside repository')
    if target not in symbols:
        symbols[target] = _guard_symbols(target)
    if symbol not in symbols[target]:
        raise ValueError('missing function or class method')


def verify(root: Path = ROOT) -> int:
    root = Path(root).resolve()
    inv_path = root / 'docs/invariants.json'
    if not inv_path.is_file():
        raise ValueError(f'Missing canonical invariants registry: {inv_path}')
    data = json.loads(inv_path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or not isinstance(data.get('invariants'), list):
        raise ValueError('docs/invariants.json must contain a top-level "invariants" list')
    entries = data['invariants']
    if not entries:
        raise ValueError('docs/invariants.json cannot be empty')

    seen_ids: set[str] = set()
    symbols: dict[Path, set[str]] = {}
    errors: list[str] = []
    for idx, row in enumerate(entries):
        if not isinstance(row, dict):
            errors.append(f'Entry #{idx} is not an object')
            continue
        inv_id = str(row.get('id') or '').strip()
        if not inv_id:
            errors.append(f'Entry #{idx} missing non-empty "id"')
        elif inv_id in seen_ids:
            errors.append(f'Duplicate invariant id: {inv_id}')
        else:
            seen_ids.add(inv_id)

        severity = str(row.get('severity') or '').strip().lower()
        if severity not in VALID_SEVERITIES:
            errors.append(f'{inv_id or idx}: invalid severity {severity!r}')

        area = row.get('area')
        if not isinstance(area, list) or not area or not all(isinstance(a, str) and a.strip() for a in area):
            errors.append(f'{inv_id or idx}: "area" must be a non-empty list of strings')

        rule = str(row.get('rule') or '').strip()
        if not rule:
            errors.append(f'{inv_id or idx}: missing "rule"')

        anchor = str(row.get('anchor') or '').strip()
        if not anchor or '\\' in anchor or anchor.startswith('/') or '..' in Path(anchor).parts:
            errors.append(f'{inv_id or idx}: anchor must be a clean repo-relative POSIX path, got {anchor!r}')
        else:
            target = (root / anchor).resolve()
            if not target.is_relative_to(root) or not target.exists():
                errors.append(f'{inv_id or idx}: broken anchor {anchor!r}')

        if 'guard' in row:
            guards = row['guard']
            if isinstance(guards, str):
                guards = [guards]
            if not isinstance(guards, list) or not guards or not all(isinstance(g, str) for g in guards):
                errors.append(f'{inv_id or idx}: guard must be a string or non-empty list of strings')
                continue
            for guard in guards:
                try:
                    _validate_guard(root, guard, symbols)
                except (ValueError, OSError, SyntaxError) as exc:
                    errors.append(f'{inv_id or idx}: broken guard {guard!r} ({exc})')

    if errors:
        raise ValueError('Invariants verification failed:\n  - ' + '\n  - '.join(errors))
    return len(entries)


def main() -> int:
    try:
        count = verify(ROOT)
    except (OSError, ValueError) as exc:
        print(f'FAIL verify_invariants: {exc}', file=sys.stderr)
        return 1
    print(f'PASS verify_invariants ({count} invariants, 0 broken anchors)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
