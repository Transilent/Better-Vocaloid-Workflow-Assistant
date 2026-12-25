"""Qt bridge for debounced crash-safe autosave recovery and global toast events."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot

from vwa.state import draft_recovery
from vwa.state.project_state import update_project
from vwa.state.undo_stack import AutoSave
from vwa.app.i18n import tr
from vwa.app.vwa_paths import ROOT

_LOG = logging.getLogger(__name__)


class QuickRecoveryBridge(QObject):
    changed = Signal()
    toastRequested = Signal(str, str)

    def __init__(self, parent, chorus, mixdown, *, root: Path = ROOT, check_existing: bool | None = None):
        super().__init__(parent)
        self._root = Path(root).resolve()
        self._chorus = chorus
        self._mixdown = mixdown
        self._closed = False
        self._chorus_meta = None
        self._mixdown_meta = None

        should_check = (os.environ.get('VWA_TESTING') != '1') if check_existing is None else bool(check_existing)
        if should_check:
            self._refresh_existing()

        self._chorus_timer = AutoSave(QTimer(self), self._flush_chorus_draft)
        self._mixdown_timer = AutoSave(QTimer(self), self._flush_mixdown_draft)

        if chorus is not None:
            self.attach_chorus(chorus)
        if mixdown is not None:
            self.attach_mixdown(mixdown)

    def attach_chorus(self, panel):
        self._chorus = panel
        panel.changed.connect(self._on_chorus_changed)

    def attach_mixdown(self, panel):
        self._mixdown = panel
        panel.viewChanged.connect(self._on_mixdown_changed)
        panel.tracksChanged.connect(self._on_mixdown_changed)

    def _refresh_existing(self):
        self._chorus_meta = draft_recovery.read_draft_meta('chorus', self._root)
        self._mixdown_meta = draft_recovery.read_draft_meta('mixdown', self._root)

    @Property(bool, notify=changed)
    def hasChorusDraft(self) -> bool:
        return self._chorus_meta is not None

    @Property(str, notify=changed)
    def chorusDraftLabel(self) -> str:
        return str((self._chorus_meta or {}).get('label') or '')

    @Property(bool, notify=changed)
    def hasMixdownDraft(self) -> bool:
        return self._mixdown_meta is not None

    @Property(str, notify=changed)
    def mixdownDraftLabel(self) -> str:
        return str((self._mixdown_meta or {}).get('label') or '')

    def _on_chorus_changed(self):
        if self._closed or self._chorus is None:
            return
        if self._chorus.dirty and len(getattr(self._chorus.project, 'tracks', ())) > 0:
            self._chorus_timer.schedule()
        elif not self._chorus.dirty:
            self._chorus_timer.cancel()

    def _on_mixdown_changed(self):
        if self._closed or self._mixdown is None:
            return
        state = getattr(self._mixdown, '_state', None)
        if state is not None and state.has_media():
            self._mixdown_timer.schedule()

    @staticmethod
    def _existing_song_dir(source, *, job=''):
        from vwa.state.project_state import PROJECT_FILE
        candidates = []
        if job:
            try:
                candidates.append(Path(job).resolve())
            except (OSError, TypeError, ValueError):
                pass
        if source:
            try:
                resolved = Path(source).resolve()
                candidates.append(resolved if resolved.is_dir() else resolved.parent)
                candidates.extend(resolved.parents)
            except (OSError, TypeError, ValueError):
                pass
        for directory in candidates:
            if directory.is_dir() and ((directory / PROJECT_FILE).is_file() or (directory / 'request.json').is_file()):
                return directory
        return None

    def _flush_chorus_draft(self):
        if self._closed or self._chorus is None:
            return
        if not self._chorus.dirty or not getattr(self._chorus.project, 'tracks', ()):
            return
        try:
            project = self._chorus.project
            source = getattr(self._chorus, '_path', None) or project.tracks[0].path
            job = self._existing_song_dir(source)
            if job is not None:
                document = project.to_document()
                update_project(job, {'chorus': {'tracks': document['tracks'],
                                               'midi_ref_path': project.score.path if project.score else '',
                                               'source_path': str(source), 'editor': document}})
            else:
                draft_recovery.write_chorus_draft(project, source_path=str(source), root=self._root)
            return True
        except (OSError, ValueError) as exc:
            _LOG.debug('Chorus autosave failed: %s', exc)
            return False

    def _flush_mixdown_draft(self):
        if self._closed or self._mixdown is None:
            return True
        state = getattr(self._mixdown, '_state', None)
        if state is None or not state.has_media():
            return True
        try:
            payload = draft_recovery.mixdown_state_to_draft(state)
            source = next(track['path'] for track in payload['tracks'] if track.get('path'))
            job = self._existing_song_dir(source, job=state.job)
            if job is not None:
                update_project(job, {'mixdown': {**payload, 'last_export_path': state.result or ''}})
            else:
                draft_recovery.save_draft('mixdown', payload, label=Path(source).stem,
                                          source_path=str(source), root=self._root)
            return True
        except (OSError, ValueError, StopIteration) as exc:
            _LOG.debug('Mixdown autosave failed: %s', exc)
            return False

    def _navigate_without_song_apply(self, route: str) -> None:
        bridge = self.parent()
        if bridge is not None and hasattr(bridge, 'navigate'):
            bridge.navigate(route, skip_song_apply=True)

    @Slot()
    def restoreChorusDraft(self):
        if self._chorus is None:
            bridge = self.parent()
            if bridge is not None:
                _ = getattr(bridge, 'chorus', None)
        if self._chorus is None:
            return
        if getattr(self._chorus, 'worker', None) is not None and getattr(self._chorus.worker, 'kind', ''):
            self.toastRequested.emit(tr('当前正在处理修音任务，请等待完成后再恢复草稿。'), 'warning')
            return
        project_file = draft_recovery.chorus_draft_project_path(self._root)
        if not project_file.is_file():
            self.discardChorusDraft()
            return
        self._navigate_without_song_apply('chorus')
        source_path = str((self._chorus_meta or {}).get('source_path') or '')

        def _done(ok: bool, err_msg: str):
            if ok:
                draft_recovery.clear_draft('chorus', self._root)
                self._chorus_meta = None
                self.changed.emit()
                self.toastRequested.emit(tr('已恢复上次未保存的修音草稿'), 'success')
            else:
                detail = f'：{err_msg}' if err_msg else ''
                self.toastRequested.emit(tr('修音草稿恢复失败') + detail, 'error')

        if hasattr(self._chorus, 'openRecoveredDraft'):
            self._chorus.openRecoveredDraft(project_file, source_path=source_path, on_finished=_done)
        else:
            self._chorus_meta = None
            from vwa.app.vwa_paths import strip_extended_prefix
            self.changed.emit()
            self._chorus.openProject(QUrl.fromLocalFile(strip_extended_prefix(project_file)), True)
            self.toastRequested.emit(tr('已恢复上次未保存的修音草稿'), 'success')

    @Slot()
    def discardChorusDraft(self):
        draft_recovery.clear_draft('chorus', self._root)
        self._chorus_meta = None
        self.changed.emit()
        self.toastRequested.emit(tr('已丢弃修音恢复草稿'), 'info')

    @Slot()
    def restoreMixdownDraft(self):
        if self._mixdown is None:
            bridge = self.parent()
            if bridge is not None:
                _ = getattr(bridge, 'mixdown', None)
        if self._mixdown is None:
            return
        if isinstance(getattr(self._mixdown, 'view', None), dict) and self._mixdown.view.get('busy'):
            self.toastRequested.emit(tr('当前正在处理混音任务，请等待完成后再恢复草稿。'), 'warning')
            return
        draft = draft_recovery.load_draft('mixdown', self._root)
        if draft is None:
            self.discardMixdownDraft()
            return
        state = getattr(self._mixdown, '_state', None)
        if state is None:
            return
        self._navigate_without_song_apply('audio_mixdown')
        restored = draft_recovery.apply_mixdown_draft(state, draft['payload'])
        draft_recovery.clear_draft('mixdown', self._root)
        self._mixdown_meta = None
        self.changed.emit()
        if hasattr(self._mixdown, '_recompute_and_emit'):
            self._mixdown._recompute_and_emit()
        if restored > 0 and hasattr(self._mixdown, '_schedule_preview'):
            self._mixdown._schedule_preview(0)
        self.toastRequested.emit(tr('已恢复上次未保存的混音草稿'), 'success')

    @Slot()
    def discardMixdownDraft(self):
        draft_recovery.clear_draft('mixdown', self._root)
        self._mixdown_meta = None
        self.changed.emit()
        self.toastRequested.emit(tr('已丢弃混音恢复草稿'), 'info')

    def flush_all(self):
        """Immediately persist any pending Chorus and Mixdown drafts to disk."""
        if self._closed:
            return True
        self._chorus_timer.cancel()
        self._mixdown_timer.cancel()
        chorus_ok = self._flush_chorus_draft()
        mixdown_ok = self._flush_mixdown_draft()
        return (chorus_ok is not False) and (mixdown_ok is not False)

    def close(self):
        if self._closed:
            return
        self._chorus_timer.flush()
        self._mixdown_timer.flush()
        self._chorus_timer.cancel()
        self._mixdown_timer.cancel()
        self._closed = True
