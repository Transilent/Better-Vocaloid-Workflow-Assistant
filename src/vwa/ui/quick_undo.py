"""Unified Qt QUndoStack / QUndoCommand history wrapper for Quick controllers."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QUndoCommand, QUndoStack


class CallbackUndoCommand(QUndoCommand):
    """Explicit command executing redo/undo callables inside Qt's QUndoStack."""

    def __init__(
        self,
        text: str,
        undo_fn: Callable[[], None],
        redo_fn: Callable[[], None],
        *,
        skip_initial_redo: bool = False,
        parent: QUndoCommand | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._undo_fn = undo_fn
        self._redo_fn = redo_fn
        self._skip_initial_redo = skip_initial_redo

    def undo(self) -> None:
        self._undo_fn()

    def redo(self) -> None:
        if self._skip_initial_redo:
            self._skip_initial_redo = False
            return
        self._redo_fn()


class _SnapshotUndoCommand(QUndoCommand):
    """QUndoCommand bridging snapshot-before recording with lazy redo capture."""

    def __init__(self, owner: QtUndoHistory, before: Any, text: str = '') -> None:
        super().__init__(text)
        self._owner = owner
        self._before = before
        self._after: Any = None
        self._has_after = False
        self._initial_push = True

    def undo(self) -> None:
        restore, current = self._owner._active_restore, self._owner._active_current
        self._after = current
        self._has_after = True
        if restore is not None:
            restore(self._before)

    def redo(self) -> None:
        if self._initial_push:
            self._initial_push = False
            return
        restore = self._owner._active_restore
        if restore is not None and self._has_after:
            restore(self._after)


class QtUndoHistory(QObject):
    """Bounded edit history backed by PySide6.QtGui.QUndoStack.

    Supports both classic QUndoCommand pushing (`push`, `push_command`) and
    snapshot-based `record(before)` / `undo(current, restore)` / `redo(current, restore)`
    semantics used across Mixdown, Tuning, and Chorus controllers.
    """

    canUndoChanged = Signal(bool)
    canRedoChanged = Signal(bool)
    indexChanged = Signal(int)

    def __init__(self, limit: int = 64, parent: QObject | None = None) -> None:
        super().__init__(parent)
        if limit < 1:
            raise ValueError('Undo history requires a positive limit')
        self.limit = int(limit)
        self._stack = QUndoStack(self)
        self._stack.setUndoLimit(self.limit)
        self._active_restore: Callable[[Any], Any] | None = None
        self._active_current: Any = None
        self._stack.canUndoChanged.connect(self.canUndoChanged)
        self._stack.canRedoChanged.connect(self.canRedoChanged)
        self._stack.indexChanged.connect(self.indexChanged)

    @property
    def stack(self) -> QUndoStack:
        return self._stack

    @property
    def can_undo(self) -> bool:
        return bool(self._stack.canUndo())

    @property
    def can_redo(self) -> bool:
        return bool(self._stack.canRedo())

    @property
    def count(self) -> int:
        return int(self._stack.count())

    @property
    def index(self) -> int:
        return int(self._stack.index())

    @property
    def undo_text(self) -> str:
        return str(self._stack.undoText())

    @property
    def redo_text(self) -> str:
        return str(self._stack.redoText())

    @property
    def is_clean(self) -> bool:
        return bool(self._stack.isClean())

    def set_clean(self) -> None:
        self._stack.setClean()

    def clear(self) -> None:
        self._active_restore = None
        self._active_current = None
        self._stack.clear()

    def push(self, command: QUndoCommand) -> None:
        self._stack.push(command)

    def push_command(
        self,
        text: str,
        undo_fn: Callable[[], None],
        redo_fn: Callable[[], None],
        *,
        skip_initial_redo: bool = False,
    ) -> CallbackUndoCommand:
        cmd = CallbackUndoCommand(text, undo_fn, redo_fn, skip_initial_redo=skip_initial_redo)
        self._stack.push(cmd)
        return cmd

    def record(self, before: Any, label: str = '') -> None:
        self._stack.push(_SnapshotUndoCommand(self, before, label))

    def undo(self, current: Any = None, restore: Callable[[Any], Any] | None = None) -> bool:
        if not self._stack.canUndo():
            return False
        prev_restore, prev_current = self._active_restore, self._active_current
        self._active_restore = restore
        self._active_current = current
        try:
            self._stack.undo()
        finally:
            self._active_restore = prev_restore
            self._active_current = prev_current
        return True

    def redo(self, current: Any = None, restore: Callable[[Any], Any] | None = None) -> bool:
        if not self._stack.canRedo():
            return False
        prev_restore, prev_current = self._active_restore, self._active_current
        self._active_restore = restore
        self._active_current = current
        try:
            self._stack.redo()
        finally:
            self._active_restore = prev_restore
            self._active_current = prev_current
        return True


__all__ = ('CallbackUndoCommand', 'QtUndoHistory')
