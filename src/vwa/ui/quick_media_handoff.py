"""Exact, cancellable media handoffs shared by the Quick workspaces."""
from pathlib import Path

from vwa.state import task_contract
from vwa.state import task_store


_VOCAL_STEMS = {'vocals.wav': 'vocals', 'lead.wav': 'lead', 'backing.wav': 'backing'}


def preparation_vocal_role(job, row):
    """Use only registered, native preparation vocal stems as workshop material."""
    if row.get('role') != 'audio' or row.get('producer') not in ('separation', 'exports'):
        return ''
    path = Path(row.get('path') or '')
    if path.parent != Path(job) / 'audio':
        return ''
    return _VOCAL_STEMS.get(path.name.casefold(), '')


_USABLE_STATES = frozenset(('verified', 'unchecked', 'modified', 'stale'))


def _is_usable_row(row):
    return (isinstance(row, dict) and row.get('state') in _USABLE_STATES
            and bool(row.get('path')) and Path(row['path']).is_file())


def preparation_vocals(job, rows):
    """Offer one usable receipt per stem, preferring verified separation receipts."""
    selected = {}
    for row in rows:
        role = preparation_vocal_role(job, row) if _is_usable_row(row) else ''
        if role:
            prev = selected.get(role)
            if (prev is None
                    or (row.get('state') == 'verified' and prev.get('state') != 'verified')
                    or (row.get('state') == prev.get('state') and row['producer'] == 'separation')):
                selected[role] = row
    return {row['id']: role for role, row in selected.items()}


def artifact_identity(row):
    return tuple(row.get(key) for key in ('id', 'revision', 'sha256', 'path', 'role'))


def verify_task_artifact(job, row, role, check=None, *, platform=None):
    """Recheck one published artifact exists on disk without blocking on external edits."""
    if not isinstance(row, dict) or row.get('role') != role or not row.get('id'):
        raise ValueError('交接产物的类型或身份不匹配。')
    job = task_store.known_job(job)
    if platform is not None and role != 'publication':
        raise ValueError('只有发布资料支持按平台核验。')
    rows = task_contract.inspect(job, check=check, artifact_ids=(row['id'],), publication_platform=platform)
    actual = next((item for item in rows if item['id'] == row['id']), None)
    if not actual or not _is_usable_row(actual):
        raise ValueError('文件已缺失或无法读取，请回到任务与结果重新选择。')
    return actual


def verify_preparation_vocal(job, row, check=None):
    actual = verify_task_artifact(job, row, 'audio', check=check)
    role = preparation_vocal_role(job, actual)
    if not role:
        raise ValueError('请选择准备任务中已核验的全人声、主唱或和声 WAV。')
    return actual, role


def verify_publication_bundle(job, bundle, check=None):
    """Resolve the registered manifest, then verify only its dependency chain."""
    job = task_store.known_job(job)
    manifest = (Path(bundle) / 'manifest.json').resolve()
    rows = task_contract.inspect(job, verify=False, check=check)
    row = next((item for item in rows if item['role'] == 'publication'
                and item['state'] == 'unchecked' and Path(item['path']) == manifest), None)
    if row is None:
        raise ValueError('该发布资料没有登记，或已被替换。')
    return verify_task_artifact(job, row, 'publication', check=check)


def studio_targets(job, rows):
    """Return exact target IDs from the same inspection as the result list."""
    usable = [row for row in rows if _is_usable_row(row)]
    usable.sort(key=lambda row: row.get('state') != 'verified')

    def binding(kind):
        try:
            path = task_contract.selected(job, kind, rows=rows)
        except task_contract.ContractError:
            meta = task_store.read_json(Path(job) / 'task.json')
            bound = (meta.get('bindings') or {}).get(kind) if isinstance(meta, dict) else None
            bound_id = bound.get('id') if isinstance(bound, dict) else None
            return next((row for row in usable if row['id'] == bound_id), None)
        return next((row for row in usable if row['role'] == kind and Path(row['path']) == path), None)

    mix = binding('mixdown')
    video = binding('video')
    targets = {}
    from vwa.formats.project_io import TUNING_SUFFIXES

    projects = [row for row in usable if row['role'] == 'editor_project'
                and Path(row['path']).suffix.casefold() in TUNING_SUFFIXES]
    if projects:
        job_root = Path(job).resolve()
        midi_dir = job_root / 'midi'

        def _is_single_voice_intermediate(row):
            path = Path(row['path']).resolve()
            return row.get('producer') == 'midi' and path.parent.parent == midi_dir

        def _is_merged_midi_project(row):
            path = Path(row['path']).resolve()
            return row.get('producer') == 'midi' and path.parent == midi_dir and path.stem.casefold() == 'voices'

        preferred = [row for row in projects if not _is_single_voice_intermediate(row)]
        selected_projects = preferred if preferred else projects
        selected_projects.sort(key=lambda row: (
            0 if row['producer'] == 'exports' else (1 if _is_merged_midi_project(row) else 2),
            row.get('state') != 'verified',
        ))
        targets['tuning'] = [row['id'] for row in selected_projects]
    stem_names = (*_VOCAL_STEMS, 'instrumental.wav')
    stems = {}
    for row in usable:
        if (row['role'] == 'audio' and row['producer'] == 'separation'
                and Path(row['path']).parent == job / 'audio'):
            name = Path(row['path']).name.casefold()
            if name in stem_names and name not in stems:
                stems[name] = row['id']
    if any(name in stems for name in _VOCAL_STEMS):
        targets['audio_mixdown'] = [stems[name] for name in stem_names if name in stems]
    if mix:
        sources = [row for row in usable if row['role'] == 'source_video'
                   and Path(row['path']).suffix.casefold() in ('.mp4', '.mkv', '.mov', '.webm')]
        primary = next((row for row in sources if Path(row['path']) == job / 'video/source.mp4'), None)
        if primary is None and len(sources) == 1:
            primary = sources[0]
        targets['video_mixdown'] = [mix['id']] + ([primary['id']] if primary else [])
    if video:
        pair = {'id': video['id'], 'revision': video['revision']}
        bundle = next((row for row in usable if row['role'] == 'publication'
                       and pair in row.get('dependencies', ())), None)
        targets['publishing'] = [video['id']] + ([bundle['id']] if bundle else [])
    return targets
