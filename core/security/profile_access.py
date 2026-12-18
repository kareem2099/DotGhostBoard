"""Coordinate profile key changes with in-flight encrypted writes."""
import fcntl
import os
import threading
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from core import crypto

_local = threading.local()


def journal():
    return Path(crypto._CFG_DIR, "credential-change.pending")


def _lease(mode):
    directory = Path(crypto._CFG_DIR)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / ".credential.lock", os.O_CREAT | os.O_RDWR, 0o600)
    stream = os.fdopen(fd, "rb")
    try:
        fcntl.flock(fd, mode)
        if mode == fcntl.LOCK_SH and journal().exists():
            raise RuntimeError("Restart to recover the credential change.")
        return stream
    except BaseException:
        stream.close()
        raise


def capture_lease():
    """Reserve a queued screenshot before returning to the GUI event loop."""
    return _lease(fcntl.LOCK_SH)


@contextmanager
def profile_access(*, exclusive=False, wait=True):
    held = getattr(_local, "mode", None)
    if held is not None:
        if exclusive and held != fcntl.LOCK_EX:
            raise RuntimeError("Cannot change credentials during capture.")
        yield
        return
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    with _lease(mode if wait else mode | fcntl.LOCK_NB):
        _local.mode = mode
        try:
            yield
        finally:
            _local.mode = None


def guarded(function):
    @wraps(function)
    def call(*args, **kwargs):
        with profile_access():
            return function(*args, **kwargs)
    return call
