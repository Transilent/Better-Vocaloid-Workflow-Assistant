"""Best-effort, one-way startup updates to the native Windows launcher."""
import json
import os
import re

_PIPE = 'VWA_SPLASH_PIPE'
_fd: int | None = None


def splash_active() -> bool:
    """Only accept local launcher pipes, never an arbitrary output path."""
    return _fd is not None or bool(re.fullmatch(
        r'\\\\\.\\pipe\\vwa-splash-[0-9]+-[0-9a-f]{8}', os.environ.get(_PIPE, '')))


def _disconnect():
    global _fd
    if _fd is not None:
        try:
            os.close(_fd)
        except OSError:
            pass
        _fd = None


def _send(cmd: str, pct: int, text: str) -> bool:
    global _fd
    if not splash_active():
        return False
    try:
        if _fd is None:
            # Consume once so workers cannot inherit this session. Open an
            # existing pipe without creating, truncating or waiting for one.
            path = os.environ.pop(_PIPE)
            _fd = os.open(path, os.O_WRONLY | getattr(os, 'O_BINARY', 0))
        message = {'cmd': cmd, 'pct': max(0, min(100, pct)), 'text': text[:160]}
        line = (json.dumps(message, ensure_ascii=False) + '\n').encode('utf-8')
        if os.write(_fd, line) == len(line):
            return True
    except (OSError, UnicodeError):
        pass
    _disconnect()
    return False


def report_splash(pct: int, text: str) -> bool:
    return _send('progress', pct, text)


def close_splash() -> bool:
    try:
        return _send('ready', 100, '')
    finally:
        _disconnect()
