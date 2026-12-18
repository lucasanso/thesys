"""Exclusive file locks on Linux (fcntl) and Windows (msvcrt), so the code and its tests also run outside Docker.

Same contract as fcntl.flock(LOCK_EX[|LOCK_NB]): non-blocking acquisition raises BlockingIOError when the lock
is held; the lock is released when the stream is closed.
"""
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt


def lock(stream, blocking=True):
    if fcntl is not None:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return
    stream.seek(0)
    try:
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
    except OSError:
        raise BlockingIOError("arquivo bloqueado por outro processo") from None
