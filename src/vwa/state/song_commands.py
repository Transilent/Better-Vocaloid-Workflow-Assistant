"""Durable, per-song command history shared by offline and interactive clients."""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from typing import Sequence
import os
from pathlib import Path
import re
from uuid import uuid4

from vwa.app.vwa_io import atomic_json, atomic_write_bytes
from vwa.state.project_state import job_state_lock, read_project, update_project


class CommandIdReuseError(ValueError):
    code = 'COMMAND_ID_REUSED'

    def __init__(self, command_id, expected_digest, actual_digest):
        self.command_id = command_id
        self.expected_digest = expected_digest
        self.actual_digest = actual_digest
        super().__init__('Command ID already belongs to a different request.')


def _digest(action, actor, payload, summary='', note=''):
    request = (action, actor, payload) if payload is not None else (action, actor, summary, note)
    raw = json.dumps(request, sort_keys=True, ensure_ascii=False, allow_nan=False,
                     separators=(',', ':'), default=str)
    return sha256(raw.encode()).hexdigest()


class RevisionConflictError(ValueError):
    def __init__(self, expected_revision, actual_revision):
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(f'歌曲版本已从 {expected_revision} 更新至 {actual_revision}，请重新读取。')


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _state(job, name):
    path = Path(job) / 'state' / name
    if not path.resolve().is_relative_to(Path(job).resolve()):
        raise ValueError('歌曲状态路径无效。')
    return path


def _history(job):
    path = _state(job, 'command-journal.jsonl')
    if not path.exists():
        return []
    with path.open(encoding='utf-8') as stream:
        return [json.loads(line) for line in stream if line.strip()]


def _last(entries):
    undone = set()
    for row in reversed(entries):
        if row['seq'] in undone:
            continue
        if row['status'] == 'undone':
            undone.add(row['reverted_seq'])
        elif row['status'] == 'committed':
            return row


def read_journal(job, *, limit=10, since_seq=None):
    with job_state_lock(job):
        entries = _history(job)
        rows = [row for row in entries if since_seq is None or row['seq'] > since_seq]
        return {'entries': rows[-limit:] if limit > 0 else [],
                'song_revision': read_project(job).get('song_revision', 0),
                'can_undo': _last(entries) is not None}


def _check(doc, entries, actor, command_id, expected, digest=None):
    if actor not in ('human', 'agent') or (command_id is not None and
            (not isinstance(command_id, str) or not command_id.strip())):
        raise ValueError('命令标识或操作者无效。')
    for row in reversed(entries):
        if row['command_id'] == command_id:
            if digest and row.get('request_digest') and digest != row['request_digest']:
                raise CommandIdReuseError(command_id, row['request_digest'], digest)
            return {**row, 'idempotent_replay': True}
    actual = doc.get('song_revision', 0)
    if expected is not None and (type(expected) is not int or actual != expected):
        raise RevisionConflictError(expected, actual)


def prepare_mutation(job, actor, command_id, if_revision, *, action=None, request_payload=None,
                     summary_zh='', note=''):
    """Pin even an unconditional render to the revision its inputs came from."""
    with job_state_lock(job):
        doc = read_project(job)
        digest = _digest(action, actor, request_payload, summary_zh, note) if action else None
        return doc, _check(doc, _history(job), actor, command_id, if_revision, digest)


def _asset_path(job, name):
    root = Path(job).resolve()
    path = (root / name).resolve()
    rel = path.relative_to(root)
    if not rel.parts or rel.parts[0].lower() in ('state', 'project.vwa.json'):
        raise ValueError('Expected a song asset inside the job.')
    return path, rel.as_posix()


def _snapshot_assets(job, paths):
    rows = []
    for path, rel in dict.fromkeys(_asset_path(job, name) for name in paths):
        exists = path.exists()
        data = path.read_bytes() if exists else b''
        digest = sha256(data).hexdigest() if exists else None
        if exists:
            target = _state(job, 'assets/' + digest)
            if not target.exists() or sha256(target.read_bytes()).hexdigest() != digest:
                atomic_write_bytes(target, data)
        rows.append(dict(rel_path=rel, existed=exists, sha256=digest, size=len(data)))
    return rows


def _restore_assets(job, rows):
    for row in rows:
        path, _ = _asset_path(job, row['rel_path'])
        if row['existed']:
            digest = row['sha256']
            if not re.fullmatch('[a-f0-9]{64}', digest):
                raise ValueError('Invalid asset digest')
            data = _state(job, 'assets/' + digest).read_bytes()
            if len(data) != row['size'] or sha256(data).hexdigest() != digest:
                raise ValueError('Corrupt asset snapshot')
            atomic_write_bytes(path, data)
        else:
            path.unlink(missing_ok=True)


def commit_song_mutation(job, *, action, actor='agent', summary_zh='', if_revision=None,
                         command_id=None, note='', metrics_diff=None, mutate_fn, result=None,
                         request_payload=None, asset_paths: Sequence[str | Path] = ()):
    with job_state_lock(job):
        before = read_project(job)
        entries = _history(job)
        digest = _digest(action, actor, request_payload, summary_zh, note)
        if replay := _check(before, entries, actor, command_id, if_revision, digest):
            return replay
        seq = entries[-1]['seq'] + 1 if entries else 1
        revision = before.get('song_revision', 0)
        snapshot = f'snapshots/{seq}.json'
        assets = _snapshot_assets(job, asset_paths)
        saved = dict(document=before, assets=assets)
        atomic_json(_state(job, snapshot), saved)
        doc = deepcopy(before)
        try:
            mutate_fn(doc)
            created = [r['rel_path'] for r in assets if not r['existed']
                       and _asset_path(job, r['rel_path'])[0].is_file()]
            if created:
                atomic_json(_state(job, snapshot), dict(saved, created_assets=created))
            doc['song_revision'] = revision + 1
            row = dict(result or {}, seq=seq, request_digest=digest, created_assets=created,
                       command_id=command_id or uuid4().hex, action=action,
                       actor=actor, summary_zh=summary_zh, note=note, revision_before=revision,
                       revision_after=revision + 1, song_revision=revision + 1, metrics_diff=metrics_diff,
                       created_at=_now(), status='undone' if action == 'undo_last' else 'committed',
                       snapshot_file='state/' + snapshot)
            payload = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n'
            with _state(job, 'command-journal.jsonl').open('ab', buffering=0) as stream:
                start = stream.tell()
                encoded = payload.encode('utf-8')
                update_project(job, doc, replace_document=True)
                try:
                    if stream.write(encoded) != len(encoded):
                        raise OSError('歌曲日志写入不完整。')
                    os.fsync(stream.fileno())
                except OSError:
                    stream.truncate(start)
                    update_project(job, before, replace_document=True)
                    raise
        except Exception:
            _restore_assets(job, assets)
            raise
        return row


def create_checkpoint(job, *, label='', actor='agent', asset_paths: Sequence[str | Path] = ()):
    with job_state_lock(job):
        doc = read_project(job)
        _check(doc, [], actor, None, None)
        meta = dict(checkpoint_id=uuid4().hex, label=label, actor=actor,
                    created_at=_now(), song_revision=doc.get('song_revision', 0))
        atomic_json(_state(job, f"checkpoints/{meta['checkpoint_id']}.json"), dict(meta, document=doc, assets=_snapshot_assets(job, asset_paths)))
        return meta


def _checkpoint(job, key):
    if not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('检查点编号无效。')
    return json.loads(_state(job, f'checkpoints/{key}.json').read_text(encoding='utf-8'))


def list_checkpoints(job):
    with job_state_lock(job):
        return [{k: v for k, v in _checkpoint(job, path.stem).items() if k not in ('document', 'assets')}
                for path in sorted(_state(job, 'checkpoints').glob('*.json'))]


def restore_checkpoint(job, checkpoint_id, *, actor='agent', if_revision=None, command_id=None):
    with job_state_lock(job):
        payload = {'checkpoint_id': checkpoint_id}
        _, replay = prepare_mutation(job, actor, command_id, if_revision, action='restore_checkpoint',
                                     request_payload=payload)
        if replay:
            return replay
        saved = _checkpoint(job, checkpoint_id)
        assets = saved.get('assets', [])

        def restore(doc):
            _restore_assets(job, assets)
            doc.clear()
            doc.update(saved['document'])

        return commit_song_mutation(job, action='restore_checkpoint', summary_zh='已恢复歌曲检查点',
                                    actor=actor, command_id=command_id, if_revision=if_revision,
                                    asset_paths=[r['rel_path'] for r in assets],
                                    request_payload=payload,
                                    result={'checkpoint_id': checkpoint_id}, mutate_fn=restore)


def undo_last_command(job, *, actor='agent', if_revision=None, command_id=None, undo_previous_undo=False):
    payload = {'undo_previous_undo': True} if undo_previous_undo else {}
    with job_state_lock(job):
        _, replay = prepare_mutation(job, actor, command_id, if_revision, action='undo_last',
                                     request_payload=payload)
        if replay:
            return replay
        entries = _history(job)
        last = _last(entries)
        if undo_previous_undo:
            last = entries[-1] if entries and entries[-1]['status'] == 'undone' else None
        if not last:
            raise ValueError('没有可撤销的歌曲命令。')

        path = _state(job, f"snapshots/{int(last['seq'])}.json")
        saved = json.loads(path.read_text(encoding='utf-8'))
        assets = saved.get('assets', []) if 'document' in saved else []

        def restore(doc):
            _restore_assets(job, assets)
            doc.clear()
            doc.update(saved.get('document', saved))

        return commit_song_mutation(job, action='undo_last', actor=actor, command_id=command_id,
                                    if_revision=if_revision, mutate_fn=restore, request_payload=payload,
                                    asset_paths=[r['rel_path'] for r in assets],
                                    result=dict(reverted_seq=last['seq'], reverted_action=last['action']),
                                    summary_zh='已撤销：' + (last['summary_zh'] or last['action']))
