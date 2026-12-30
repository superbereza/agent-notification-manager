"""Run a program with a hard time limit. Everything it started dies with it."""
import os
import signal
import subprocess
import tempfile
import threading
import time

_live, _lock, _closing = set(), threading.Lock(), False


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def kill_all():
    global _closing
    with _lock:
        _closing = True
        for pid in _live:
            kill_group(pid)


def run(argv, timeout, text="", cwd=None, env=None, limit=1_000_000):
    """→ (exit code | None on timeout, stdout, stderr). OSError if it can't start.
    Output goes to files: a background child that keeps a pipe open can't hang us.
    stdout longer than `limit` = the program was stopped for talking too much."""
    with tempfile.TemporaryFile() as i, tempfile.TemporaryFile() as o, tempfile.TemporaryFile() as e:
        i.write(text.encode(errors="replace")), i.seek(0)
        # not under the lock: a start can hang on a dead network disk
        p = subprocess.Popen(argv, stdin=i, stdout=o, stderr=e, cwd=cwd, env=env, start_new_session=True)
        with _lock:
            _live.add(p.pid)
            if _closing:
                kill_group(p.pid)
        end, code = time.monotonic() + timeout, None
        try:
            while code is None and time.monotonic() < end:
                try:
                    code = p.wait(min(0.1, max(0.0, end - time.monotonic())))
                except subprocess.TimeoutExpired:
                    if max(os.fstat(o.fileno()).st_size, os.fstat(e.fileno()).st_size) > 10 * limit:
                        break
        finally:
            if code is None:
                kill_group(p.pid)
                p.wait()
            with _lock:
                _live.discard(p.pid)
        if code is None and time.monotonic() < end:
            return -1, "x" * (limit + 1), "too much output"
        o.seek(0), e.seek(0)
        return code, o.read(limit + 1).decode(errors="replace"), e.read(20_000).decode(errors="replace")
