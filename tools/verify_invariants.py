"""Verify docs/invariants.json schema and repository-relative file anchors.

Pure standard-library check designed to run in L0 CI without Qt or GPU runtime.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
VALID_SEVERITIES = frozenset({'must', 'should'})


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
