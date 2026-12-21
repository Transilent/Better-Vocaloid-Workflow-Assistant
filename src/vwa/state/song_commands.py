"""Durable, per-song command history shared by offline and interactive clients."""
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from vwa.app.vwa_io import atomic_json
from vwa.state.project_state import job_state_lock, read_project, update_project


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
    undone = {row['reverted_seq'] for row in entries if row['status'] == 'undone'}
    return next((row for row in reversed(entries)
                 if row['status'] == 'committed' and row['seq'] not in undone), None)


def read_journal(job, *, limit=10, since_seq=None):
    with job_state_lock(job):
        entries = _history(job)
        rows = [row for row in entries if since_seq is None or row['seq'] > since_seq]
        return {'entries': rows[-limit:] if limit > 0 else [],
                'song_revision': read_project(job).get('song_revision', 0),
                'can_undo': _last(entries) is not None}


def _check(doc, entries, actor, command_id, expected):
    if actor not in ('human', 'agent') or (command_id is not None and
            (not isinstance(command_id, str) or not command_id.strip())):
        raise ValueError('命令标识或操作者无效。')
    for row in reversed(entries):
        if row['command_id'] == command_id:
            return {**row, 'idempotent_replay': True}
    actual = doc.get('song_revision', 0)
    if expected is not None and (type(expected) is not int or actual != expected):
        raise RevisionConflictError(expected, actual)


def prepare_mutation(job, actor, command_id, if_revision):
    """Pin even an unconditional render to the revision its inputs came from."""
    with job_state_lock(job):
        doc = read_project(job)
        return doc, _check(doc, _history(job), actor, command_id, if_revision)


def commit_song_mutation(job, *, action, actor='agent', summary_zh='', if_revision=None,
                         command_id=None, note='', metrics_diff=None, mutate_fn, result=None):
    with job_state_lock(job):
        before = read_project(job)
        entries = _history(job)
        if replay := _check(before, entries, actor, command_id, if_revision):
            return replay
        seq = entries[-1]['seq'] + 1 if entries else 1
        revision = before.get('song_revision', 0)
        snapshot = f'snapshots/{seq}.json'
        atomic_json(_state(job, snapshot), before)
        doc = deepcopy(before)
        mutate_fn(doc)
        doc['song_revision'] = revision + 1
        row = dict(result or {}, seq=seq, command_id=command_id or uuid4().hex, action=action,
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
        return row


def create_checkpoint(job, *, label='', actor='agent'):
    with job_state_lock(job):
        doc = read_project(job)
        _check(doc, [], actor, None, None)
        meta = dict(checkpoint_id=uuid4().hex, label=label, actor=actor,
                    created_at=_now(), song_revision=doc.get('song_revision', 0))
        atomic_json(_state(job, f"checkpoints/{meta['checkpoint_id']}.json"), dict(meta, document=doc))
        return meta


def _checkpoint(job, key):
    if not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('检查点编号无效。')
    return json.loads(_state(job, f'checkpoints/{key}.json').read_text(encoding='utf-8'))


def list_checkpoints(job):
    with job_state_lock(job):
        return [{k: v for k, v in _checkpoint(job, path.stem).items() if k != 'document'}
                for path in sorted(_state(job, 'checkpoints').glob('*.json'))]


def restore_checkpoint(job, checkpoint_id, *, actor='agent', if_revision=None, command_id=None):
    def restore(doc):
        saved = _checkpoint(job, checkpoint_id)
        doc.clear()
        doc.update(saved['document'])

    return commit_song_mutation(job, action='restore_checkpoint', summary_zh='已恢复歌曲检查点',
                                actor=actor, command_id=command_id, if_revision=if_revision,
                                result={'checkpoint_id': checkpoint_id}, mutate_fn=restore)


def undo_last_command(job, *, actor='agent', if_revision=None, command_id=None):
    with job_state_lock(job):
        _, replay = prepare_mutation(job, actor, command_id, if_revision)
        if replay:
            return replay
        last = _last(_history(job))
        if not last:
            raise ValueError('没有可撤销的歌曲命令。')

        def restore(doc):
            path = _state(job, f"snapshots/{int(last['seq'])}.json")
            doc.clear()
            doc.update(json.loads(path.read_text(encoding='utf-8')))

        return commit_song_mutation(job, action='undo_last', actor=actor, command_id=command_id,
                                    if_revision=if_revision, mutate_fn=restore,
                                    result=dict(reverted_seq=last['seq'], reverted_action=last['action']),
                                    summary_zh='已撤销：' + (last['summary_zh'] or last['action']))
