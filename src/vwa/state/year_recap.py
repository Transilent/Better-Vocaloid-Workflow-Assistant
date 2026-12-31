"""Local-only 2026 Creative Recap aggregation and New Year greeting state (zero Qt)."""
from __future__ import annotations

from collections import Counter
import datetime as dt
import json
from pathlib import Path
import re
from typing import Any

from vwa.app.vwa_paths import ROOT, effective_data_root
from vwa.state.ui_state import load_ui_state, save_ui_state

RECAP_YEAR = 2026
NEW_YEAR_GREETING_KEY = 'new_year_2027_greeted'
NEW_YEAR_GREETING_TEXT = '2026辛苦啦，愿新的一年我们都能唱出自己的心声，都能被别人看见～'
NEW_YEAR_GREETING_ACTION = 'open_year_recap_2026'

_GREETING_START = dt.date(2026, 12, 31)
_GREETING_END = dt.date(2027, 1, 3)
_BANNER_START = dt.date(2026, 12, 31)
_BANNER_END = dt.date(2027, 1, 10)

_DIR_TIMESTAMP_RE = re.compile(r'(\d{8})-(\d{6})')
_FORMAT_META: dict[str, tuple[str, str]] = {
    'svp': ('SynthV', 'SVP'),
    'ustx': ('OpenUtau', 'USTX'),
    'vsqx': ('VOCALOID', 'VSQX'),
    'vpr': ('VOCALOID', 'VPR'),
    'vprx': ('VOCALOID 7', 'VPRX'),
    'acep': ('ACE Studio', 'ACEP'),
    'tlpx': ('TuneLab', 'TLPX'),
    'ufdata': ('UFData', 'UFData'),
    'ust': ('UTAU', 'UST'),
    'svip': ('X Studio', 'SVIP'),
    'ccs': ('CeVIO', 'CCS'),
    'ds': ('DiffSinger', 'DS'),
    'dspx': ('OpenVPI', 'DSPX'),
    'mid': ('MIDI', 'MID'),
    'musicxml': ('MusicXML', 'XML'),
}
_LANGUAGE_LABELS: dict[str, str] = {
    'zh': '中文',
    'ja': '日语',
    'en': '英文',
    'yue': '粤语',
}
_PERSONAS: dict[str, tuple[str, str, str]] = {
    'late_night': ('深夜调音师', '00:00–05:59 最常打开 VWA', '凌晨的耳机里，藏着最诚实的旋律。'),
    'morning': ('晨光早起党', '06:00–11:59 最常打开 VWA', '在清晨最清醒的时刻，把灵感落成音符。'),
    'afternoon': ('午后慢工匠', '12:00–17:59 最常打开 VWA', '伴着午后微光，一笔一画细磨每句唱腔。'),
    'evening': ('夜幕造梦人', '18:00–23:59 最常打开 VWA', '晚风、键盘与音轨，拼出一天里最松弛的时刻。'),
}


def is_new_year_greeting_window(today: dt.date | None = None) -> bool:
    current = today if today is not None else dt.date.today()
    return _GREETING_START <= current <= _GREETING_END


def is_recap_banner_window(today: dt.date | None = None) -> bool:
    current = today if today is not None else dt.date.today()
    return _BANNER_START <= current <= _BANNER_END


def should_show_new_year_greeting(root: Path | None = None, *, today: dt.date | None = None) -> bool:
    if not is_new_year_greeting_window(today):
        return False
    target = effective_data_root(ROOT) if root is None else Path(root)
    return not bool(load_ui_state(target).get(NEW_YEAR_GREETING_KEY, False))


def mark_new_year_greeting_shown(root: Path | None = None) -> None:
    target = effective_data_root(ROOT) if root is None else Path(root)
    save_ui_state({NEW_YEAR_GREETING_KEY: True}, target)


def consume_new_year_greeting(root: Path | None = None, *, today: dt.date | None = None) -> str:
    """Return the greeting text once within the New Year window and persist the shown flag."""
    if not should_show_new_year_greeting(root, today=today):
        return ''
    mark_new_year_greeting_shown(root)
    return NEW_YEAR_GREETING_TEXT


def _parse_local_datetime(row: dict[str, Any]) -> dt.datetime | None:
    created = row.get('created')
    if isinstance(created, str) and created.strip():
        text = created.strip()
        try:
            parsed = dt.datetime.fromisoformat(text.replace('Z', '+00:00'))
            return parsed.astimezone() if parsed.tzinfo is not None else parsed
        except ValueError:
            match = _DIR_TIMESTAMP_RE.search(text)
            if match:
                try:
                    return dt.datetime.strptime(match.group(1) + match.group(2), '%Y%m%d%H%M%S')
                except ValueError:
                    pass
    modified = row.get('modified')
    if isinstance(modified, (int, float)) and not isinstance(modified, bool) and modified > 0:
        try:
            return dt.datetime.fromtimestamp(float(modified))
        except (OSError, OverflowError, ValueError):
            pass
    return None


def _sanitize_song_title(raw: Any) -> str:
    text = str(raw or '').strip()
    if not text:
        return '未命名作品'
    # Strip any accidental filesystem path prefix so share cards never leak local paths.
    if '\\' in text or '/' in text or (len(text) >= 2 and text[1] == ':'):
        text = Path(text.replace('\\', '/')).stem or Path(text.replace('\\', '/')).name
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:42] + ('…' if len(text) > 42 else '')


def _read_export_stats(job_path: Any) -> tuple[int, int, list[str]]:
    if not job_path:
        return 0, 0, []
    report_path = Path(job_path) / 'exports/report.json'
    if not report_path.is_file():
        return 0, 0, []
    try:
        data = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0, 0, []
    if not isinstance(data, dict):
        return 0, 0, []
    projects = data.get('projects') if isinstance(data.get('projects'), dict) else {}
    tracks = projects.get('tracks') if isinstance(projects.get('tracks'), list) else []
    notes = sum(int(t.get('notes', 0)) for t in tracks if isinstance(t, dict) and isinstance(t.get('notes'), int) and t['notes'] > 0)
    proj_outputs = projects.get('outputs') if isinstance(projects.get('outputs'), list) else []
    audio_outputs = data.get('audio') if isinstance(data.get('audio'), list) else []
    formats: list[str] = []
    for item in proj_outputs:
        if isinstance(item, dict) and isinstance(item.get('file'), str):
            ext = Path(item['file']).suffix.lstrip('.').lower()
            if ext:
                formats.append(ext)
    return notes, len(proj_outputs) + len(audio_outputs), formats


def _persona_bucket(hour: int) -> str:
    if hour < 6:
        return 'late_night'
    if hour < 12:
        return 'morning'
    if hour < 18:
        return 'afternoon'
    return 'evening'


def _format_count(value: int) -> str:
    return f'{int(value):,}'


def _build_share_text(payload: dict[str, Any]) -> str:
    year = payload['year']
    if not payload['has_data']:
        return (
            f'✨ 我的 {year} VWA 创作小记\n'
            f'新的声音正准备启程。\n'
            f'{NEW_YEAR_GREETING_TEXT}'
        )
    lines = [f'✨ 我的 {year} VWA 声音手账']
    detail = f"🎵 共创作 {payload['song_count']} 首歌曲"
    if payload['total_notes'] > 0:
        detail += f" · 累计扒谱 {_format_count(payload['total_notes'])} 个音符"
    elif payload['exported_files'] > 0:
        detail += f" · 导出 {payload['exported_files']} 份分轨与产物"
    lines.append(detail)
    host_bits = []
    if payload['top_format_name']:
        host_bits.append(f"最常合作：{payload['top_format_name']}")
    if payload['persona_title']:
        host_bits.append(f"创作画像：{payload['persona_title']}")
    if host_bits:
        lines.append('🎹 ' + ' · '.join(host_bits))
    if payload['latest_song_title']:
        lines.append(f"🌙 年度收官：《{payload['latest_song_title']}》（{payload['latest_song_date']}）")
    lines.append(f'💫 {NEW_YEAR_GREETING_TEXT}')
    return '\n'.join(lines)


def build_year_recap(rows: list[dict[str, Any]] | None = None, *, year: int = RECAP_YEAR, check=None) -> dict[str, Any]:
    """Build a privacy-safe, local-only annual creation summary for the given year."""
    if rows is None:
        from vwa.state import task_store
        rows = task_store.records(check=check)

    matched: list[tuple[dt.datetime, dict[str, Any]]] = []
    for row in rows:
        if check and check():
            break
        if not isinstance(row, dict):
            continue
        stamp = _parse_local_datetime(row)
        if stamp is not None and stamp.year == year:
            matched.append((stamp, row))

    matched.sort(key=lambda item: item[0])
    song_count = len(matched)
    if song_count == 0:
        empty = {
            'year': year,
            'has_data': False,
            'song_count': 0,
            'completed_count': 0,
            'active_days': 0,
            'total_notes': 0,
            'total_notes_text': '0',
            'exported_files': 0,
            'top_format': '',
            'top_format_name': '',
            'top_format_detail': '',
            'persona_key': 'evening',
            'persona_title': '新的声音从这里开始',
            'persona_window': '',
            'persona_quote': '2026 末章已至，愿 2027 的第一轨声音在这里轻轻落笔。',
            'peak_month': 0,
            'peak_month_count': 0,
            'peak_month_label': '',
            'latest_song_title': '',
            'latest_song_date': '',
            'greeting': NEW_YEAR_GREETING_TEXT,
        }
        empty['share_text'] = _build_share_text(empty)
        return empty

    completed_count = 0
    total_notes = 0
    exported_files = 0
    format_counts: Counter[str] = Counter()
    language_counts: Counter[str] = Counter()
    bucket_counts: Counter[str] = Counter()
    month_counts: Counter[int] = Counter()
    active_days: set[dt.date] = set()
    dual_count = 0

    for stamp, row in matched:
        if check and check():
            break
        if row.get('state') == 'done':
            completed_count += 1
        active_days.add(stamp.date())
        month_counts[stamp.month] += 1
        bucket_counts[_persona_bucket(stamp.hour)] += 1

        req = row.get('request') if isinstance(row.get('request'), dict) else {}
        lang = str(req.get('language') or '').strip().lower()
        if lang in _LANGUAGE_LABELS:
            language_counts[lang] += 1
        if str(req.get('voice_mode') or 'dual') != 'single':
            dual_count += 1

        notes, files_count, exported_fmts = _read_export_stats(row.get('path'))
        total_notes += notes
        exported_files += files_count
        if exported_fmts:
            for fmt in exported_fmts:
                format_counts[fmt] += 1
        else:
            req_fmts = req.get('project_formats')
            if isinstance(req_fmts, list):
                for fmt in req_fmts:
                    if isinstance(fmt, str) and fmt.strip():
                        format_counts[fmt.strip().lower()] += 1

    top_fmt = format_counts.most_common(1)[0][0] if format_counts else ''
    host_name, ext_tag = _FORMAT_META.get(top_fmt, (top_fmt.upper(), top_fmt.upper())) if top_fmt else ('分轨音频', 'WAV')
    top_lang = _LANGUAGE_LABELS.get(language_counts.most_common(1)[0][0], '') if language_counts else ''
    voice_tag = '双轨人声为主' if dual_count * 2 >= song_count else '单轨人声为主'
    format_detail_parts = [part for part in (ext_tag, f'{top_lang}为主' if top_lang else '', voice_tag) if part]

    persona_key = bucket_counts.most_common(1)[0][0] if bucket_counts else 'evening'
    persona_title, persona_window, persona_quote = _PERSONAS[persona_key]

    peak_month, peak_month_count = month_counts.most_common(1)[0]
    latest_stamp, latest_row = matched[-1]
    latest_title = _sanitize_song_title(latest_row.get('title'))
    latest_date = f'{latest_stamp.month}月{latest_stamp.day}日'

    payload = {
        'year': year,
        'has_data': True,
        'song_count': song_count,
        'completed_count': completed_count,
        'active_days': len(active_days),
        'total_notes': total_notes,
        'total_notes_text': _format_count(total_notes),
        'exported_files': exported_files,
        'top_format': top_fmt,
        'top_format_name': host_name,
        'top_format_detail': ' · '.join(format_detail_parts),
        'persona_key': persona_key,
        'persona_title': persona_title,
        'persona_window': persona_window,
        'persona_quote': persona_quote,
        'peak_month': peak_month,
        'peak_month_count': peak_month_count,
        'peak_month_label': f'{peak_month} 月 · {peak_month_count} 首',
        'latest_song_title': latest_title,
        'latest_song_date': latest_date,
        'greeting': NEW_YEAR_GREETING_TEXT,
    }
    payload['share_text'] = _build_share_text(payload)
    return payload
