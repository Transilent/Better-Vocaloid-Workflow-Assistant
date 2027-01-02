"""Multi-monitor-safe window geometry & last-workspace persistence (zero Qt)."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Sequence

from vwa.app.vwa_io import (
    StatCache,
    atomic_json,
    exclusive_sidecar,
    preserve_corrupt_file,
    read_json_with_recovery,
)
from vwa.app.vwa_paths import DATA_ROOT
from vwa.formats.conversion_registry import (
    EXTENDED_PROJECT_SUFFIXES,
    MIDI_SUFFIXES,
    NATIVE_INSPECT_SUFFIXES,
)
from vwa.state import legacy_reader

UI_STATE_REL: Path = Path("cache/ui-state.json")
_UI_STATE_CACHE = StatCache()
VALID_RESTORE_ROUTES: frozenset[str] = frozenset(
    (
        "processing",
        "results",
        "tuning",
        "tuning_workshop",
        "chorus",
        "project_convert",
        "audio_mixdown",
        "video_mixdown",
        "publishing",
        "components",
        "updates",
    )
)


def load_ui_state(root: str | Path = DATA_ROOT) -> dict[str, Any]:
    root_path = Path(os.path.abspath(root))
    path = root_path / UI_STATE_REL
    return _UI_STATE_CACHE.read(root_path, (path, root_path / 'cache/workspace.json'),
                                lambda: _read_ui_state(root_path, path))


def _read_ui_state(root: Path, path: Path) -> dict[str, Any]:
    data: dict[str, Any] = {key: val for key, val in legacy_reader.read_workspace(root).items()
                            if key not in ('appearance', 'output_directory')}
    recovered, _ = read_json_with_recovery(path, backups=2)
    if isinstance(recovered, dict):
        data.update(recovered)
    if 'last_page' not in data and 'last_route' in data:
        data['last_page'] = data.pop('last_route')
    return data


def save_ui_state(changes: dict[str, Any], root: str | Path = DATA_ROOT) -> dict[str, Any]:
    root_path = Path(os.path.abspath(root))
    changes = dict(changes)
    if "last_route" in changes:
        changes["last_page"] = changes.pop("last_route")
    target = root_path / UI_STATE_REL
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with exclusive_sidecar(target.with_suffix('.lock'), blocking=True):
            _, source = read_json_with_recovery(target, backups=2)
            if source == 'corrupt':
                preserve_corrupt_file(target)
            state = {**load_ui_state(root_path), **changes}
            atomic_json(target, state, backups=2)
            _UI_STATE_CACHE.invalidate(root_path)
            return state
    except OSError:
        return {**load_ui_state(root_path), **changes}


def save_last_route(route: str, root: str | Path = DATA_ROOT) -> None:
    key = str(route or "").strip()
    if key in VALID_RESTORE_ROUTES:
        save_ui_state({"last_route": key}, root=root)


def load_last_route(root: str | Path = DATA_ROOT, *, default: str = "processing") -> str:
    route = load_ui_state(root).get("last_page")
    return route if isinstance(route, str) and route in VALID_RESTORE_ROUTES else default


def clamp_window_geometry(
    saved: dict[str, Any] | None,
    screens: Sequence[tuple[int, int, int, int]],
    *,
    min_width: int = 960,
    min_height: int = 640,
) -> dict[str, Any] | None:
    """Validate saved window bounds against currently connected monitor work areas.

    Returns a safe ``{x, y, width, height, maximized}`` dict if the window is
    visible on at least one connected screen; returns ``None`` if no saved state
    or if the previous monitor was unplugged (caller falls back to primary screen).
    """
    if not isinstance(saved, dict) or not screens:
        return None
    try:
        x = int(saved["x"])
        y = int(saved["y"])
        w = int(saved["width"])
        h = int(saved["height"])
    except (KeyError, TypeError, ValueError):
        return None
    if w < min_width or h < min_height or w > 16384 or h > 16384:
        return None

    # Ensure at least 160x80 of the top window area intersects a live screen
    for sx, sy, sw, sh in screens:
        ix1 = max(x, sx)
        iy1 = max(y, sy)
        ix2 = min(x + w, sx + sw)
        iy2 = min(y + min(h, 120), sy + sh)
        if (ix2 - ix1) >= 160 and (iy2 - iy1) >= 48:
            clamped_w = min(w, sw)
            clamped_h = min(h, sh)
            clamped_x = max(sx, min(x, sx + sw - 160))
            clamped_y = max(sy, min(y, sy + sh - 80))
            return {
                "x": clamped_x,
                "y": clamped_y,
                "width": clamped_w,
                "height": clamped_h,
                "maximized": bool(saved.get("maximized", False)),
            }
    return None


RECENT_SCHEMA: str = 'vwa-recent-items/1'
MAX_RECENT_ITEMS: int = 8

CHORUS_EXTS: frozenset[str] = frozenset({'.vwachorus'})
VOCAL_PROJECT_EXTS: frozenset[str] = NATIVE_INSPECT_SUFFIXES
EXTENDED_PROJECT_EXTS: frozenset[str] = EXTENDED_PROJECT_SUFFIXES
MIDI_EXTS: frozenset[str] = MIDI_SUFFIXES
AUDIO_EXTS: frozenset[str] = frozenset({'.wav', '.flac', '.mp3', '.ogg', '.opus', '.m4a', '.aac', '.aif', '.aiff'})
VIDEO_EXTS: frozenset[str] = frozenset({'.mp4', '.mkv', '.mov', '.webm', '.avi'})

VALID_KINDS: frozenset[str] = frozenset({'chorus', 'tuning', 'project_convert', 'mixdown', 'video', 'preparation'})

KIND_ROUTES: dict[str, str] = {
    'chorus': 'chorus',
    'tuning': 'tuning',
    'project_convert': 'project_convert',
    'mixdown': 'audio_mixdown',
    'video': 'video_mixdown',
    'preparation': 'processing',
}

KIND_LABELS: dict[str, str] = {
    'chorus': '修音工作台',
    'tuning': '校对与快速调教',
    'project_convert': '工程格式互转',
    'mixdown': '简易混音',
    'video': '视频合成',
    'preparation': '一键准备',
}


def _read_raw(root: str | Path = DATA_ROOT) -> list[dict[str, Any]]:
    items = load_ui_state(root).get('recent_songs')
    if items is None:
        legacy = legacy_reader.read_object(Path(root) / 'cache/recent-items.json')
        items = legacy.get('items') if legacy.get('schema') == RECENT_SCHEMA else []
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for row in items:
        if not isinstance(row, dict):
            continue
        raw_path = str(row.get('path') or '').strip()
        kind = str(row.get('kind') or '').strip()
        if not raw_path or kind not in VALID_KINDS:
            continue
        out.append({
            'path': raw_path,
            'kind': kind,
            'route': KIND_ROUTES.get(kind, 'processing'),
            'kindLabel': KIND_LABELS.get(kind, kind),
            'title': str(row.get('title') or Path(raw_path).stem),
            'fileName': Path(raw_path).name,
            'fmt': str(row.get('fmt') or Path(raw_path).suffix.lstrip('.').upper()),
            'opened_at': row.get('opened_at', 0.0),
        })
    return out


def list_recent(
    kind: str | None = None,
    *,
    root: str | Path = DATA_ROOT,
    prune_missing: bool = True,
) -> list[dict[str, Any]]:
    items = _read_raw(root)
    if prune_missing:
        existing = [row for row in items if Path(row['path']).is_file()]
        if len(existing) != len(items):
            save_ui_state({'recent_songs': existing}, root)
        items = existing
    if kind:
        items = [row for row in items if row['kind'] == kind]
    return items[:MAX_RECENT_ITEMS]


def record_recent(
    path: str | Path,
    kind: str,
    *,
    title: str = '',
    fmt: str = '',
    root: str | Path = DATA_ROOT,
) -> list[dict[str, Any]]:
    norm_kind = str(kind or '').strip()
    if norm_kind not in VALID_KINDS:
        raise ValueError(f'Unsupported recent item kind: {kind!r}')
    resolved = str(Path(str(path)).expanduser().resolve())
    key = (os.path.normcase(resolved), norm_kind)
    items = _read_raw(root)
    filtered = [
        row for row in items
        if (os.path.normcase(row['path']), row['kind']) != key
    ]
    entry = {
        'path': resolved,
        'kind': norm_kind,
        'route': KIND_ROUTES.get(norm_kind, 'processing'),
        'kindLabel': KIND_LABELS.get(norm_kind, norm_kind),
        'title': str(title or '').strip() or Path(resolved).stem,
        'fileName': Path(resolved).name,
        'fmt': str(fmt or '').strip().upper() or Path(resolved).suffix.lstrip('.').upper(),
        'opened_at': time.time(),
    }
    updated = [entry, *filtered][:MAX_RECENT_ITEMS]
    save_ui_state({'recent_songs': updated}, root)
    return updated


def clear_recent(root: str | Path = DATA_ROOT) -> None:
    save_ui_state({'recent_songs': []}, root)


def classify_dropped_files(paths: Sequence[str | Path]) -> dict[str, Any]:
    """Classify dropped local file paths into actionable workspace routing targets."""
    clean: list[str] = []
    for raw in paths or ():
        text = str(raw or '').strip()
        if text:
            clean.append(text)
    if not clean:
        return {'category': 'empty', 'paths': [], 'primaryName': '', 'targets': []}

    primary = Path(clean[0])
    exts = {Path(p).suffix.lower() for p in clean}
    name = primary.name if len(clean) == 1 else f'{primary.name} (+{len(clean) - 1})'

    if any(ext in CHORUS_EXTS for ext in exts):
        return {
            'category': 'chorus_project',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'chorus_project', 'route': 'chorus', 'label': '在修音工作台打开工程', 'subtitle': '加载全部人声轨、乐谱与编辑进度'},
            ],
        }
    if any(ext in VOCAL_PROJECT_EXTS for ext in exts):
        return {
            'category': 'vocal_project',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'tuning_project', 'route': 'tuning', 'label': '在校对与快速调教打开', 'subtitle': '进入钢琴卷帘编辑音符、歌词与演唱风格'},
                {'id': 'convert_project', 'route': 'project_convert', 'label': '在工程格式互转打开', 'subtitle': '转换为 SVP / USTX / VPR / VSQX / UFData / MIDI'},
                {'id': 'chorus_score', 'route': 'chorus', 'label': '作为修音对照谱轨导入', 'subtitle': '导入到修音工作台作为音高与节奏参照'},
            ],
        }
    if any(ext in EXTENDED_PROJECT_EXTS for ext in exts):
        return {
            'category': 'extended_project',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'convert_project', 'route': 'project_convert', 'label': '在工程格式互转打开', 'subtitle': '支持扩展格式转换为 SVP / USTX / VPR / VSQX / UFData / MIDI'},
            ],
        }
    if any(ext in MIDI_EXTS for ext in exts) and any(ext in AUDIO_EXTS for ext in exts):
        return {
            'category': 'audio_and_midi',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'chorus_audio_and_score', 'route': 'chorus', 'label': '在修音工作台同时导入干声与参考 MIDI', 'subtitle': '同时导入音频人声轨与背景参考谱轨'},
                {'id': 'chorus_score', 'route': 'chorus', 'label': '仅在修音工作台导入乐谱', 'subtitle': '对照 MIDI 自动对齐与修音'},
                {'id': 'convert_project', 'route': 'project_convert', 'label': '在工程格式互转打开', 'subtitle': '将 MIDI 转为各歌声合成器工程'},
            ],
        }
    if any(ext in MIDI_EXTS for ext in exts):
        return {
            'category': 'midi',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'chorus_score', 'route': 'chorus', 'label': '在修音工作台导入乐谱', 'subtitle': '对照 MIDI 自动对齐与修音'},
                {'id': 'convert_project', 'route': 'project_convert', 'label': '在工程格式互转打开', 'subtitle': '将 MIDI 转为各歌声合成器工程'},
            ],
        }
    if any(ext in VIDEO_EXTS for ext in exts):
        return {
            'category': 'video',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'video_source', 'route': 'video_mixdown', 'label': '在视频合成中载入原视频', 'subtitle': '与混音成品对齐并封装成品 MP4'},
                {'id': 'prep_audio', 'route': 'processing', 'label': '在一键准备中提取音频素材', 'subtitle': '作为翻唱准备源自动分离伴奏与干声'},
            ],
        }
    if any(ext in AUDIO_EXTS for ext in exts):
        return {
            'category': 'audio',
            'paths': clean,
            'primaryName': name,
            'targets': [
                {'id': 'prep_audio', 'route': 'processing', 'label': '在一键准备中开始扒谱/分离', 'subtitle': '分离人声伴奏并生成音符工程'},
                {'id': 'chorus_audio', 'route': 'chorus', 'label': '在修音工作台导入干声', 'subtitle': '添加为人声轨进行节奏对齐与音高精修'},
                {'id': 'mixdown_vocal', 'route': 'audio_mixdown', 'label': '在简易混音中载入人声', 'subtitle': '进入实时混音台调整 EQ、压缩与混响'},
            ],
        }
    return {'category': 'unknown', 'paths': clean, 'primaryName': name, 'targets': []}
