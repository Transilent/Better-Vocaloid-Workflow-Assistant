"""Serialize UI audio ownership, including asynchronous device release."""

from PySide6.QtCore import QObject, QThread


class AudioFocusCoordinator(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.owner = None
        self._stops = {}
        self._pending = None
        self._releasing = False
        self._closed = False

    def register(self, owner, stop):
        """Register a UI callback. Return False from stop to release asynchronously."""
        self._stops[owner] = stop

    def owns(self, owner):
        return self.owner == owner and not self._releasing

    def claim(self, owner, start=None):
        if QThread.currentThread() != self.thread():
            raise RuntimeError('Audio focus must be claimed on its UI thread')
        if self._closed:
            return False
        if owner not in self._stops:
            raise KeyError(owner)
        if self._releasing:
            self._pending = owner, start
            return False
        if self.owner is not None and self.owner != owner:
            previous = self.owner
            self._pending = owner, start
            self._releasing = True
            try:
                released = self._stops[previous]()
            except Exception:
                self._pending = None
                self._releasing = False
                raise
            if released is not False:
                self.release(previous)
            return self.owns(owner)
        self.owner = owner
        if start is not None:
            start()
        return True

    def cancel_request(self, owner):
        if self._pending is not None and self._pending[0] == owner:
            self._pending = None

    def release(self, owner):
        if self.owner != owner:
            return
        self.owner = None
        self._releasing = False
        pending, self._pending = self._pending, None
        if pending is not None:
            self.claim(*pending)

    def close(self):
        self._closed = True
        self._pending = None
        self._stops.clear()
