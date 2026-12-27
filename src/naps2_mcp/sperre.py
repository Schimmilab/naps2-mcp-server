"""Ein Scan zur Zeit, auch zwischen MCP-Server und App (zwei Prozesse, ein Gerät)."""
from __future__ import annotations

import threading
from contextlib import contextmanager

from naps2_mcp.vorgang import arbeit

try:
    import fcntl
except ImportError:          # Windows: dort gilt die Sperre nur innerhalb eines Prozesses
    fcntl = None

_im_prozess = threading.Lock()


class Belegt(RuntimeError):
    pass


@contextmanager
def scanner_sperre():
    if not _im_prozess.acquire(blocking=False):
        raise Belegt("Es läuft gerade ein anderer Scan. Bitte warten, bis er fertig ist.")
    try:
        with open(arbeit() / "scanner.lock", "w") as f:
            if fcntl:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Belegt("Es läuft gerade ein anderer Scan. Bitte warten, bis er fertig ist.") from None
            yield
    finally:
        _im_prozess.release()
