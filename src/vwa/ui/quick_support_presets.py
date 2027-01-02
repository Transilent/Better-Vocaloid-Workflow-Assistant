"""Storage cache & preset library view helpers and QuickSupportPresetsMixin.

Kept acyclic (never imports quick_support) and free of eager heavy imports.
"""
from __future__ import annotations

from pathlib import Path
import shutil

from PySide6.QtCore import QUrl, Slot

from vwa.app.common import output_directory
from vwa.app.i18n import tr
from vwa.state import storage
from vwa.state.task_store import format_size

MAX_PRESET_INSPECT_CHARS = 256 * 1024


def existing_directory(value):
    try:
        path = Path(value)
    except (TypeError, ValueError):
        return None
    for candidate in (path, *path.parents):
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def initial_storage_view() -> dict:
    return {
        'busy': False,
        'scanned': False,
        'rows': [],
        'free': None,
        'free_label': '',
        'message': '点击“扫描占用”查看磁盘和可清理缓存。',
        'error': '',
        'freed': 0,
        'freed_label': '',
        'generation': 0,
    }


def initial_preset_view() -> dict:
    return {
        'busy': False,
        'loaded': False,
        'revision': None,
        'entries': [],
        'message': '正在读取本机预设库…',
        'error': '',
        'error_code': '',
        'conflict': False,
        'import_preview': {},
        'last_entry_key': '',
        'inspect_busy': False,
        'inspect_key': '',
        'inspect_text': '',
        'inspect_error': '',
    }


def scan_storage(output_path=None, *, check=None) -> dict:
    """Return the protected and disposable cache view."""
    rows = storage.candidates(include_protected=True, check=check)
    directory = existing_directory(output_path or output_directory())
    free = shutil.disk_usage(directory).free if directory is not None else None
    return {
        'rows': [{
            'kind': str(row['kind']),
            'title': str(row['title']),
            'path': str(row['path']),
            'bytes': int(row['bytes']),
            'size': format_size(row['bytes']),
            'protected': str(row.get('protected', '')),
        } for row in rows],
        'free': free,
        'free_label': format_size(free) if free is not None else tr('输出盘不可用'),
    }


def dedupe_storage_paths(paths) -> list[str]:
    selected: list[str] = []
    seen: set[str] = set()
    for value in list(paths or []):
        text = str(value).strip()
        if text and text not in seen:
            seen.add(text)
            selected.append(text)
    return selected


def build_storage_scanned_update(value: dict, *, generation: int) -> dict:
    rows = [dict(row) for row in value['rows']]
    protected_count = sum(bool(row.get('protected')) for row in rows)
    return {
        'busy': False,
        'scanned': True,
        'rows': rows,
        'free': value.get('free'),
        'free_label': str(value.get('free_label', '')),
        'message': f'扫描完成：{len(rows)} 项；其中 {protected_count} 项正在使用，不能清理。',
        'error': '',
        'generation': generation + 1,
    }


def build_storage_cleaned_update(value, *, generation: int) -> dict:
    if isinstance(value, dict):
        freed = int(value.get('freed') or 0)
        skipped_locked = int(value.get('skipped_locked') or 0)
    else:
        freed = int(value or 0)
        skipped_locked = 0
    message = f'清理完成，释放 {format_size(freed)}。可再次扫描核对剩余占用。'
    if skipped_locked > 0:
        message = f'清理完成，释放 {format_size(freed)}（已跳过 {skipped_locked} 项正在使用中的缓存）。'
    return {
        'busy': False,
        'scanned': False,
        'rows': [],
        'free': None,
        'free_label': '',
        'freed': freed,
        'freed_label': format_size(freed),
        'message': message,
        'error': '',
        'generation': generation + 1,
    }


def preset_preview(path, library=None) -> dict:
    """Validate one selected preset without writing to the user library."""
    from vwa.tuning.preset_documents import decode_document, document_digest, read_regular_bytes

    source = Path(path)
    raw = read_regular_bytes(source)
    document = decode_document(raw, allow_builtin=True)
    metadata = document.get('metadata') if isinstance(document.get('metadata'), dict) else {}
    name = metadata.get('name')
    if not isinstance(name, str) or not name.strip():
        name = document['id']
    copy_required = document['id'].startswith('builtin.')
    comparison = tr('这是库中没有的版本，导入后会加入现有列表。')
    importable = True
    if copy_required:
        comparison = tr('这是内置预设。可以另存一份，原来的预设会保留。')
    elif library is not None:
        existing = next(
            (row for row in library.snapshot()['entries']
             if (row['id'], row['version']) == (document['id'], document['version'])),
            None,
        )
        if existing is not None:
            old = library.get_document(document['id'], document['version'])
            affected = []
            if old.get('metadata') != document.get('metadata'):
                affected.append(tr('名称或标签'))
            if old.get('payload') != document.get('payload'):
                affected.append(tr('声音或处理设置'))
            if old.get('binding_slots') != document.get('binding_slots') or old.get('requires') != document.get('requires'):
                affected.append(tr('适用条件'))
            if affected:
                copy_required = True
                comparison = tr('本机已有同名同版本。差异：{0}。可另存一份，保留原预设。', '、'.join(affected))
            else:
                importable = False
                comparison = tr('本机已有相同内容。')
    return {
        'comparison': comparison,
        'importable': importable,
        'path': str(source),
        'source_name': source.name,
        'sha256': document_digest(raw),
        'id': document['id'],
        'version': document['version'],
        'type': document['type'],
        'name': name,
        'builtin': document['id'].startswith('builtin.'),
        'copy_required': copy_required,
        'bytes': len(raw),
    }


def preset_entry_key(entry) -> str:
    if not isinstance(entry, dict):
        return ''
    return f"{entry.get('id', '')}|{entry.get('version', '')}"


def preset_error_code(error) -> str:
    return str(getattr(error, 'code', '') or '')


def preset_error_parts(error) -> tuple[str, str]:
    code = preset_error_code(error)
    text = str(error)[:1600] or '预设库操作未完成。'
    if code:
        text += f' · {code}'
    if code == 'preset_version_conflict':
        text += '\n同一 ID 与版本已有不同内容；本机已有预设和导入文件均未覆盖。可关闭，或明确创建独立副本后重试。'
    elif code in ('library_stale', 'library_busy'):
        text += '\n预设库状态已变化或正被占用；列表需要刷新后再决定。'
    elif code == 'file_changed':
        text += '\n预览后文件内容发生变化；请重新选择并预览。'
    return code, text


def read_preset_inspect_payload(library, identifier: str, version: str, key: str) -> dict:
    snapshot = library.get_snapshot(identifier, version)
    raw = snapshot.get('raw')
    if not isinstance(raw, bytes):
        raise ValueError('预设文档内容不可用。')
    text = raw.decode('utf-8-sig')
    return {
        'key': key,
        'text': text[:MAX_PRESET_INSPECT_CHARS],
        'truncated': len(text) > MAX_PRESET_INSPECT_CHARS,
        'bytes': len(raw),
    }


def format_preset_finished_message(kind: str, default_success: str, result: dict, entry: dict) -> str:
    name = str(entry.get('name', '') or '')
    if kind == 'import':
        if result.get('copied'):
            return f'已作为独立本机副本附加：{name}'
        if result.get('already_present'):
            return f'同一预设版本已存在，未重复写入：{name}'
        return f'已附加到本机预设库：{name}'
    if kind == 'copy':
        return f'已复制为本机预设：{name}'
    if kind == 'rename':
        return f'本机别名已更新：{name}'
    if kind == 'favorite':
        return ('已收藏：' if entry.get('favorite') else '已取消收藏：') + name
    return default_success


class QuickSupportPresetsMixin:
    """Storage cache management and preset library QML slot slice for QuickSupport."""

    def _storage_failed(self, error, prefix):
        self._storage_view.update(busy=False, message='', error=prefix + str(error)[:1600])
        self.storageChanged.emit()

    @Slot()
    def refreshStorage(self):
        if self.storage_lane.kind:
            return
        self._storage_view.update(
            busy=True, message='正在扫描磁盘和可清理缓存…', error='', freed=0, freed_label='',
        )
        self.storageChanged.emit()
        output_path = str(self.state.values.get('output_directory', '') or '')

        def work(stop, _send):
            value = scan_storage(output_path, check=stop.is_set)
            if stop.is_set():
                raise InterruptedError
            return value

        if not self.storage_lane.start('storage-scan', work, self._storage_scanned):
            self._storage_failed(ValueError('缓存扫描已在运行。'), '扫描未开始：')

    def _storage_scanned(self, value, error):
        if isinstance(error, InterruptedError):
            self._storage_view.update(busy=False, message='扫描已取消。')
            self.storageChanged.emit()
            return
        if error is not None:
            self._storage_failed(error, '扫描未完成：')
            return
        try:
            update = build_storage_scanned_update(value, generation=int(self._storage_view.get('generation', 0)))
            self._storage_view.update(update)
        except (KeyError, TypeError, ValueError) as exc:
            self._storage_failed(exc, '缓存列表无效：')
            return
        self.storageChanged.emit()

    @Slot('QVariantList')
    def cleanStorage(self, paths):
        if self.storage_lane.kind:
            return
        if self.worker.kind:
            self._storage_failed(ValueError('请等待当前工作区任务完成。'), '清理未开始：')
            return
        selected = dedupe_storage_paths(paths)
        if not selected:
            self._storage_view.update(error='请先选择可清理缓存。')
            self.storageChanged.emit()
            return
        self._storage_view.update(
            busy=True,
            message=f'正在清理 {len(selected)} 项；会再次核验引用与运行状态…',
            error='',
            freed=0,
            freed_label='',
        )
        self.storageChanged.emit()

        def work(stop, _send):
            if stop.is_set():
                raise InterruptedError
            report = {}
            freed = storage.clean(selected, report=report)
            return {'freed': freed, 'skipped_locked': int(report.get('skipped_locked', 0))}

        if not self.worker.start('storage-clean', work, self._storage_cleaned):
            self._storage_failed(ValueError('缓存清理已在运行。'), '清理未开始：')

    def _storage_cleaned(self, value, error):
        if isinstance(error, InterruptedError):
            self._storage_view.update(busy=False, message='清理已取消。')
            self.storageChanged.emit()
            return
        if error is not None:
            self._storage_failed(error, '清理未完成：')
            return
        update = build_storage_cleaned_update(value, generation=int(self._storage_view.get('generation', 0)))
        self._storage_view.update(update)
        self.storageChanged.emit()

    @staticmethod
    def _entry_key(entry):
        return preset_entry_key(entry)

    @staticmethod
    def _error_code(error):
        return preset_error_code(error)

    def _preset_error_parts(self, error):
        return preset_error_parts(error)

    def _set_preset_error(self, error):
        code, text = preset_error_parts(error)
        self._preset_view.update(
            busy=False, error=text, error_code=code, conflict=code == 'preset_version_conflict',
        )
        self.presetLibraryChanged.emit()

    @Slot()
    def refreshPresetLibrary(self):
        if self.preset_lane.kind:
            return
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return
        self._preset_view.update(
            busy=True, message='正在读取本机预设库…', error='', error_code='', conflict=False,
            inspect_busy=False, inspect_key='', inspect_text='', inspect_error='',
        )
        self.presetLibraryChanged.emit()
        if not self.preset_lane.start(
                'preset-refresh', lambda _stop, _send: library.snapshot(), self._preset_refreshed,
                route=self._preset_route()):
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))

    @Slot(str, str, result=bool)
    def inspectPreset(self, identifier, version):
        if self.inspect_lane.kind:
            return False
        if not self._preset_view.get('loaded'):
            self._set_preset_error(ValueError('请先载入预设库。'))
            return False
        key = f'{identifier}|{version}'
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        self._preset_view.update(inspect_busy=True, inspect_key=key, inspect_text='', inspect_error='')
        self.presetLibraryChanged.emit()

        def finish(value, error):
            if error is not None:
                self._preset_view.update(inspect_busy=False, inspect_error='无法读取预设内容：' + str(error)[:1600])
            else:
                self._preset_view.update(
                    inspect_busy=False,
                    inspect_key=str(value.get('key') or key),
                    inspect_text=str(value.get('text') or ''),
                    inspect_error=('内容超过查看上限，仅显示前 256 KiB 字符。' if value.get('truncated') else ''),
                )
            self.presetLibraryChanged.emit()

        if not self.inspect_lane.start(
            'preset-inspect',
            lambda _stop, _send: read_preset_inspect_payload(library, identifier, version, key),
            finish,
            route=self._preset_route(),
        ):
            self._preset_view.update(inspect_busy=False, inspect_error='预设查看已在运行。')
            self.presetLibraryChanged.emit()
            return False
        return True

    def _preset_route(self):
        return 'tuning' if getattr(self.parent(), 'route', '') == 'tuning' else ''

    def _preset_refreshed(self, snapshot, error):
        if error is not None:
            self._set_preset_error(error)
            return
        try:
            entries = [dict(entry) for entry in snapshot.get('entries', [])]
            revision = snapshot.get('revision')
        except (AttributeError, TypeError, ValueError) as exc:
            self._set_preset_error(exc)
            return
        self._preset_view.update(
            busy=False, loaded=True, revision=revision, entries=entries,
            message=tr('已载入 {0} 个预设。', len(entries)),
            error='', error_code='', conflict=False,
            inspect_busy=False, inspect_key='', inspect_text='', inspect_error='',
        )
        self.presetLibraryChanged.emit()

    def _start_preset(self, kind, operation, success):
        if self.preset_lane.kind:
            return False
        if not self._preset_view.get('loaded'):
            self._set_preset_error(ValueError('请先载入预设库。'))
            return False
        revision = self._preset_view.get('revision')
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        self._preset_request = {'kind': kind, 'success': success}
        self._preset_view.update(busy=True, message='正在执行预设库操作…', error='', error_code='', conflict=False)
        self.presetLibraryChanged.emit()

        def work(_stop, _send):
            result = operation(library, revision)
            return {'result': result, 'snapshot': library.snapshot()}

        if not self.preset_lane.start(kind, work, self._preset_finished, route=self._preset_route()):
            self._preset_request = None
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))
            return False
        return True

    def _preset_finished(self, value, error):
        request = self._preset_request or {}
        self._preset_request = None
        if error is not None:
            code = preset_error_code(error)
            keep_import = (
                request.get('kind') == 'import'
                and code in ('preset_version_conflict', 'library_stale', 'library_busy')
            )
            if not keep_import:
                self._preset_pending_import = None
                self._preset_view['import_preview'] = {}
            self._set_preset_error(error)
            return
        try:
            result = value.get('result') if isinstance(value, dict) else {}
            snapshot = value['snapshot']
            entries = [dict(entry) for entry in snapshot.get('entries', [])]
            revision = snapshot.get('revision')
            result = result if isinstance(result, dict) else {}
            entry = result.get('entry') if isinstance(result.get('entry'), dict) else {}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            self._set_preset_error(exc)
            return
        success = format_preset_finished_message(
            request.get('kind', ''), str(request.get('success', '预设库已更新。')), result, entry,
        )
        self._preset_pending_import = None
        self._preset_view.update(
            busy=False, loaded=True, revision=revision, entries=entries, message=success,
            error='', error_code='', conflict=False, import_preview={},
            last_entry_key=preset_entry_key(entry),
            inspect_busy=False, inspect_key='', inspect_text='', inspect_error='',
        )
        self.presetLibraryChanged.emit()

    @Slot(QUrl, result=bool)
    def previewPresetImport(self, url):
        if self.preset_lane.kind:
            self._set_preset_error(ValueError('请等待当前预设库操作结束。'))
            return False
        if not url.isLocalFile():
            self._set_preset_error(ValueError('请选择本机预设文件。'))
            return False
        try:
            preview = preset_preview(url.toLocalFile(), self._library())
        except Exception as exc:
            self._preset_pending_import = None
            self._preset_view['import_preview'] = {}
            self._set_preset_error(exc)
            return False
        self._preset_pending_import = {'path': preview['path'], 'sha256': preview['sha256']}
        self._preset_view.update(
            import_preview=preview, message='导入预览已通过校验；尚未写入本机库。',
            error='', error_code='', conflict=False,
        )
        self.presetLibraryChanged.emit()
        return True

    @Slot()
    def cancelPresetImport(self):
        self._preset_pending_import = None
        self._preset_view['import_preview'] = {}
        self.presetLibraryChanged.emit()

    @Slot(bool, result=bool)
    def importPreset(self, asCopy=False):
        pending = self._preset_pending_import
        if not isinstance(pending, dict):
            self._set_preset_error(ValueError('没有待导入的预设预览。'))
            return False
        return self._start_preset(
            'import',
            lambda library, revision: library.import_file(
                pending['path'], expected_revision=revision,
                expected_sha256=pending['sha256'], as_copy=bool(asCopy),
            ),
            '已附加到本机预设库。',
        )

    @Slot(str, str, str, result=bool)
    def copyPreset(self, identifier, version, name):
        label = str(name).strip()
        if not label:
            self._set_preset_error(ValueError('副本名称不能为空。'))
            return False
        return self._start_preset(
            'copy',
            lambda library, revision: library.copy(
                identifier, version, name=label, expected_revision=revision),
            '已复制内置预设。',
        )

    @Slot(str, str, str, result=bool)
    def renamePreset(self, identifier, version, alias):
        label = str(alias).strip()
        return self._start_preset(
            'rename',
            lambda library, revision: library.rename(
                identifier, version, alias=label, expected_revision=revision),
            '本机别名已更新。',
        )

    @Slot(str, str, bool, result=bool)
    def setPresetFavorite(self, identifier, version, favorite):
        return self._start_preset(
            'favorite',
            lambda library, revision: library.set_favorite(
                identifier, version, favorite=bool(favorite), expected_revision=revision),
            '收藏状态已更新。',
        )

    @Slot(str, str, result=bool)
    def removePreset(self, identifier, version):
        return self._start_preset(
            'remove',
            lambda library, revision: library.delete(
                identifier, version, expected_revision=revision),
            '已从本机活动列表移除；不可变文件与上一索引仍保留。',
        )

    @Slot(str, str, QUrl, result=bool)
    def exportPreset(self, identifier, version, url):
        if self.preset_lane.kind:
            return False
        if not url.isLocalFile():
            self._set_preset_error(ValueError('请选择本机导出位置。'))
            return False
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        destination = url.toLocalFile()
        self._preset_request = {'kind': 'export', 'success': '预设已导出。'}
        self._preset_view.update(
            busy=True, message='正在导出原始预设文件；不会覆盖已有文件…',
            error='', error_code='', conflict=False,
        )
        self.presetLibraryChanged.emit()
        if not self.preset_lane.start(
                'preset-export',
                lambda _stop, _send: library.export_file(identifier, version, destination),
                self._preset_exported):
            self._preset_request = None
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))
            return False
        return True

    def _preset_exported(self, destination, error):
        self._preset_request = None
        if error is not None:
            self._set_preset_error(error)
            return
        self._preset_view.update(
            busy=False, message=f'已导出原始预设文件：{destination}',
            error='', error_code='', conflict=False,
        )
        self.presetLibraryChanged.emit()

    @Slot(result=bool)
    def recoverPresetLibrary(self):
        if self.preset_lane.kind:
            return False
        try:
            library = self._library()
        except Exception as exc:
            self._set_preset_error(exc)
            return False
        self._preset_request = {
            'kind': 'recover',
            'success': '已恢复上一份有效索引；预设未自动应用。',
        }
        self._preset_view.update(
            busy=True, message='正在恢复并重新核验上一索引…',
            error='', error_code='', conflict=False,
        )
        self.presetLibraryChanged.emit()
        if not self.preset_lane.start(
            'preset-recover',
            lambda _stop, _send: {'result': library.recover_previous(), 'snapshot': library.snapshot()},
            self._preset_finished,
        ):
            self._preset_request = None
            self._set_preset_error(ValueError('预设库正在执行其他操作。'))
            return False
        return True
