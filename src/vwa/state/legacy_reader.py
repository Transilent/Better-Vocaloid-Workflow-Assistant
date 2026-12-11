"""Read v3 state without changing existing files."""
from __future__ import annotations

import json
from pathlib import Path


def read_object(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def read_workspace(root):
    return read_object(Path(root) / 'cache/workspace.json')


def read_config(root, raw=None):
    root = Path(root)
    config = dict(raw) if raw is not None else read_object(root / 'config.json')
    if config.get('schema_version') != 4:
        workspace = read_workspace(root)
        appearance = workspace.get('appearance')
        if not isinstance(appearance, dict):
            appearance = read_object(root / 'cache/appearance.json')
        for key in ('ui_language', 'material', 'ui_scale', 'reduce_motion', 'render_backend'):
            if isinstance(appearance, dict) and key in appearance:
                config.setdefault(key, appearance[key])
        config.setdefault('output_directory', workspace.get('output_directory', ''))
    return config


def read_job(job):
    return {name: read_object(job / (name + '.json'))
            for name in ('request', 'status', 'task', 'source-info', 'artifacts')}


def read_presets(root):
    """Yield the v3 preset files with their complete original JSON payload."""
    root = Path(root)
    for path in sorted(root.glob('**/*.json')):
        if path.is_file() and path.resolve().is_relative_to(root.resolve()):
            data = read_object(path)
            if data:
                yield path, data
