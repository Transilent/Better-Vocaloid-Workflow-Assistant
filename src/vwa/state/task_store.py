"""Task metadata, bounded deletion and stale-run detection."""
import json
import math
import os
import re
import stat
from pathlib import Path
from vwa.app.common import DATA_ROOT, ROOT, app_path, is_registered_job, job_directories, workspace_state
from vwa.state.project_state import PROJECT_FILE, read_preparation_status, read_project, update_project
from vwa.state.ui_state import save_ui_state
from vwa.app.vwa_io import rmtree_checked
from vwa.app.vwa_paths import effective_data_root, is_link_reparse, native_path

INDEX_MAX_ENTRIES = 256
INDEX_MAX_BYTES = 8 * 1024**2


def _bounded_index(entries, rows):
    """Cache recent metadata only. All tasks remain visible in the returned rows."""
    selected, used = {}, 128
    for row in rows:
        if len(selected)>=INDEX_MAX_ENTRIES: break
        key=str(row['path']);record=entries[key]
        text=json.dumps({key:record},ensure_ascii=False,indent=2)
        cost=len(text.encode('utf-8'))+4*(text.count('\n')+1)+16
        if used+cost>INDEX_MAX_BYTES: continue
        selected[key]=record;used+=cost
    return selected


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


from vwa.app.common import checked_tree, locked


def _metadata_row(path, modified):
    request = read_json(path / 'request.json')
    project = read_project(path)
    if not request and not (path / PROJECT_FILE).exists():
        return None
    source_ref = str(project.get('source', {}).get('origin_ref') or '')
    if not request.get('bv') and re.search(r'(?<![\w])BV[0-9A-Za-z]+', source_ref, flags=re.I):
        request['bv'] = source_ref
    status = read_preparation_status(path)
    if not status:
        state = project['preparation'].get('status')
        state = 'done' if state == 'completed' else 'failed' if state == 'error' else state
        status = {'state': state} if state and state != 'idle' else {}
    title = project['title']
    return {'title': str(title or request.get('bv') or path.name), 'request': request, 'status': status,
            'created': request.get('created_at') or path.name.split('_')[-1], 'modified': modified}


def _task_state(path, status):
    state = status.get('state', 'ready')
    return 'interrupted' if state == 'running' and not locked(path) else state


def record(job):
    """Read a single registered task without rescanning every artifact index."""
    if not is_registered_job(job):
        raise ValueError('任务不存在或已移出任务列表。')
    path = Path(os.path.abspath(job))
    try:
        metadata = path / PROJECT_FILE
        modified = (metadata if metadata.is_file() else path / 'status.json').stat().st_mtime
    except FileNotFoundError:
        modified = path.stat().st_mtime
    row = _metadata_row(path, modified)
    if row is None:
        raise ValueError('任务参数无法读取。')
    return {**row, 'path': path, 'state': _task_state(path, row['status'])}


def records(check=None):
    from vwa.state import task_index

    data_root = effective_data_root(ROOT)
    old, valid = task_index.load_cached_entries(data_root)
    if not valid:
        legacy_path = data_root / 'cache/task-index.json'
        try:
            data = read_json(legacy_path) if legacy_path.stat().st_size <= INDEX_MAX_BYTES else {}
        except OSError:
            data = {}
        if data.get('version') == 1 and isinstance(data.get('entries'), dict):
            old = {task_index.path_key(key): entry for key, entry in data['entries'].items()}
    entries = {}
    rows = []
    for path in job_directories(check=check):
        if check and check():
            return []
        try:
            stamps = {}
            for name in (PROJECT_FILE, 'request.json', 'status.json', 'source-info.json', 'task.json', 'artifacts.json'):
                try:
                    info = os.stat(native_path(path / name))
                    stamps[name] = [info.st_size, info.st_mtime_ns]
                except FileNotFoundError:
                    stamps[name] = None
            saved = old.get(task_index.path_key(path), {})
            if not isinstance(saved, dict):
                saved = {}
            cached = saved.get('row', {})
            if (saved.get('stamps') == stamps and isinstance(cached, dict)
                    and isinstance(cached.get('request'), dict) and isinstance(cached.get('status'), dict)
                    and isinstance(cached.get('title'), str) and type(cached.get('modified')) in (int, float)
                    and math.isfinite(cached['modified'])):
                row = dict(saved['row'])
            else:
                stamp = stamps[PROJECT_FILE] or stamps['status.json']
                row = _metadata_row(path, stamp[1] / 1e9 if stamp else path.stat().st_mtime)
                if row is None:
                    continue
            entries[str(path)] = {'stamps': stamps, 'row': row}
        except (OSError, ValueError):
            continue  # A deleted/moved or unreadable task must not fail the entire library.
        status = _task_state(path, row['status'])
        from vwa.state.task_contract import handoff
        action = row.get('next_action')
        if row['status'].get('state') == 'running' or not isinstance(action, str):
            try:
                action = handoff(path) if status != 'interrupted' else 'retry'
            except (OSError, ValueError, KeyError, TypeError):
                action = 'needs_review'
        row['next_action'] = action
        rows.append({**row, 'path': path, 'state': status})
    rows.sort(key=lambda r: r['modified'], reverse=True)
    if check and check():
        return []
    task_index.sync_entries(data_root, entries)
    return rows


# checked_tree and locked re-exported from common above.


def list_cached_rows():
    """Load the last task list without probing any job directory."""
    from vwa.state import task_index

    entries, _ = task_index.load_cached_entries(effective_data_root(ROOT))
    return [{**row, 'path': Path(row['path']), 'state': row['status'].get('state', 'ready')}
            for entry in entries.values() if isinstance((row := entry['row']).get('path'), str)]


def size(path, *, check=None, max_entries=100_000):
    target = native_path(path)
    try:
        info = os.lstat(target)
    except OSError:
        return 0
    if is_link_reparse(info, target):
        return 0
    if stat.S_ISREG(info.st_mode):
        return info.st_size
    total, scanned = 0, 0
    pending = [target] if stat.S_ISDIR(info.st_mode) else []
    while pending:
        if check is not None and check():
            raise InterruptedError('Storage scan cancelled')
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if check is not None and check():
                        raise InterruptedError('Storage scan cancelled')
                    if scanned >= max_entries:
                        return total
                    scanned += 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_link_reparse(info, entry.path):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        except InterruptedError:
            raise
        except OSError:
            continue
    return total


def known_job(job, *, known=None):
    job = Path(job).resolve()
    if job not in (job_directories() if known is None else known) or not any((job / name).is_file() for name in ('request.json', PROJECT_FILE)):
        raise ValueError('只能管理任务列表中已登记的任务。')
    if locked(job):
        raise ValueError('任务正在运行，请停止后再操作。')
    return job


def rename(job, name):
    job = known_job(job)
    if not name.strip() or len(name.strip()) > 120:
        raise ValueError('任务名应为 1 到 120 个字符。')
    from vwa.state.task_contract import update_metadata
    update_metadata(job, name=name.strip())
    update_project(job, {"title": name.strip()})


def delete(job, *, known=None, references=None):
    if known is None:
        known = set(job_directories())
    job = known_job(job, known=known)
    if references is None:
        from vwa.state.task_contract import protected_references
        references = protected_references(known)
    for path, owner, _ in references:
        if owner != job and (path == job or path.is_relative_to(job)):
            raise ValueError('其他任务仍引用此目录中的文件，请先更换引用：' + str(owner))
    checked_tree(job, job.parent)
    rmtree_checked(job)
    data_root = effective_data_root(ROOT)
    last = workspace_state().get('last_song_path')
    if last is None:
        try:
            last = (data_root / 'last_job.txt').read_text(encoding='utf-8').strip()
        except OSError:
            pass
    try:
        was_last_job = bool(last and app_path(last) == job)
    except (OSError, ValueError):
        was_last_job = False
    if was_last_job:
        save_ui_state({'last_song_id': '', 'last_song_path': ''}, data_root)


def format_size(value):
    kib = 1024
    if value >= kib ** 3:
        return f'{value / kib ** 3:.2f} GB'
    if value >= kib ** 2:
        return f'{value / kib ** 2:.1f} MB'
    if 0 < value < kib:
        return '< 1 KB'
    return f'{value / kib:.0f} KB'
