"""Bounded edit history and a shared 1.5-second autosave policy."""
from __future__ import annotations


class UndoStack:
    def __init__(self, limit=64):
        if limit < 1:
            raise ValueError('Undo history requires a positive limit')
        self.limit = limit
        self._undo = []
        self._redo = []

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def clear(self):
        self._undo.clear()
        self._redo.clear()

    def record(self, before):
        self._undo.append(before)
        del self._undo[:-self.limit]
        self._redo.clear()

    def undo(self, current, restore):
        if not self._undo:
            return False
        restore(self._undo[-1])
        self._undo.pop()
        self._redo.append(current)
        return True

    def redo(self, current, restore):
        if not self._redo:
            return False
        restore(self._redo[-1])
        self._redo.pop()
        self._undo.append(current)
        return True


class AutoSave:
    def __init__(self, timer, save, *, delay_ms=1500):
        self.timer = timer
        self.save = save
        self.pending = False
        timer.setSingleShot(True)
        timer.setInterval(delay_ms)
        timer.timeout.connect(self.flush)

    def schedule(self):
        self.pending = True
        self.timer.start()

    def cancel(self):
        self.pending = False
        self.timer.stop()

    def flush(self):
        if not self.pending:
            return True
        self.timer.stop()
        if self.save() is False:
            return False
        self.pending = False
        return True
