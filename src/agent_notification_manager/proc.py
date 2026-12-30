"""Run a program with a hard time limit. Everything it started dies with it."""
import os
import signal
import subprocess
import tempfile
import threading

_live, _lock = set(), threading.Lock()


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def kill_all():
    with _lock:
        for pid in _live:
            kill_group(pid)


def run(argv, timeout, text="", cwd=None, env=None, limit=1_000_000):
    """→ (exit code | None on timeout, stdout, stderr). OSError if it can't start.
    Output goes to files: a background child that keeps a pipe open can't hang us."""
    with tempfile.TemporaryFile() as i, tempfile.TemporaryFile() as o, tempfile.TemporaryFile() as e:
        i.write(text.encode()), i.seek(0)
        with _lock:
            p = subprocess.Popen(argv, stdin=i, stdout=o, stderr=e, cwd=cwd, env=env, start_new_session=True)
            _live.add(p.pid)
        try:
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
            kill_group(p.pid)
            p.wait()
        finally:
            with _lock:
                _live.discard(p.pid)
        o.seek(0), e.seek(0)
        return code, o.read(limit + 1).decode(errors="replace"), e.read(20_000).decode(errors="replace")
