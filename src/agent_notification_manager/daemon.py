"""The service: one loop, one database connection; programs and deliveries run in threads.

It looks at the database once a second instead of waiting on a socket: a new promise is seen at once,
clock changes and machine sleep need no special care, and there is nothing to connect to.
"""
import fcntl
import logging
import os
import queue
import shutil
import signal
import sqlite3
import threading
import time
import uuid

from . import __version__, proc, sources, targets
from .config import Config, config_dir, load_config, load_subs, state_dir
from .engine import Engine
from .store import Store

RELOAD, PURGE, HUNG = 5, 3600, 180
log = logging.getLogger("notify")


def lock_service():
    """The lock file while this process is the service, else None. Held until exit."""
    f = open(state_dir() / "service.lock", "w")
    for _ in range(20):                 # `notify status` holds it for an instant
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except BlockingIOError:
            time.sleep(0.1)
    f.close()
    return None


def is_running():
    try:
        with open(state_dir() / "service.lock") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True


class Service:
    def __init__(self):
        self.store = Store(state_dir() / "state.db")
        self.engine = Engine(self.store, self.first_config(), {})
        self.store.set_meta("path", os.environ.get("PATH", ""))
        self.done = queue.Queue()       # finished work: callables run by the main loop
        self.pending = []
        self.busy, self.running, self.stop = set(), set(), False
        self.reload_at = self.purge_at = 0
        self.beat = time.monotonic()
        self.problems = {}

    def first_config(self):
        """A typo in config.toml must not keep the service down after a reboot."""
        for base in (None, state_dir() / "last-good"):
            try:
                return load_config(base)
            except Exception as e:
                log.error("%s", e)
        return Config()

    def shadow(self, line):
        path = state_dir() / "shadow.log"
        with os.fdopen(os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600), "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")

    def reload(self):
        problems = {}
        try:
            cfg = load_config()
            if cfg != self.engine.cfg or not self.reload_at:
                self.engine.cfg = cfg
                self.save_good()
        except Exception as e:
            problems["config"] = str(e)     # keep the last good settings
        self.engine.subs, bad = load_subs(None, self.engine.cfg)
        problems |= bad
        for name, why in problems.items():
            if self.problems.get(name) != why:
                log.error("%s", why)
        self.problems = problems

    def save_good(self):
        src, dest = config_dir() / "config.toml", state_dir() / "last-good"
        if src.exists():
            dest.mkdir(exist_ok=True, mode=0o700)
            shutil.copyfile(src, dest / "config.toml")

    def work(self, marks, mark, do, then):
        """do() in a thread, then(result) in the main loop; `mark` stays in `marks` until that is saved."""
        def body():
            try:
                r = do()
            except Exception as e:
                log.exception("unexpected error")
                r = e
            self.done.put(finish(r))

        def finish(r):
            def call():
                try:
                    then(r)
                except sqlite3.OperationalError:
                    raise               # locked or full disk: collect() tries again
                except Exception as e:
                    log.exception("could not save a result")
                    then(RuntimeError(f"internal error: {type(e).__name__}"))
                marks.discard(mark)
            return call
        marks.add(mark)
        try:
            threading.Thread(target=body, daemon=True).start()
        except BaseException:
            marks.discard(mark)
            raise

    def deliver(self, batch):
        cfg = self.engine.cfg
        # the same for a retry of the same wake-up
        message_id = str(uuid.uuid5(uuid.NAMESPACE_OID, ",".join(f"{r['id']}:{r['rev']}:{r['wakes']}" for r in batch.items)))
        ids = " ".join(r["id"] for r in batch.items)

        def then(err):
            err = f"{type(err).__name__}: {err}" if isinstance(err, Exception) else err
            self.engine.finish(batch, not err, err, int(time.time()))
            log.info("%s %s: %s", "NOT delivered to" if err else "woke", batch.target, ids)
        self.work(self.busy, batch.target, lambda: targets.deliver(batch.target, batch.message, message_id, cfg), then)

    def run_source(self, sub, now):
        sources.source_started(self.store, sub, now)

        def then(r):
            events, err = r if isinstance(r, tuple) else ([], f"{type(r).__name__}: {r}")
            t = int(time.time())
            if err:
                sources.source_failed(self.store, sub, err, t, self.shadow)
                log.warning("source %s failed", sub.name)
            else:
                sources.ingest(self.store, sub, events, t, self.shadow)
                sources.source_ok(self.store, sub)
        self.work(self.running, sub.name, lambda: sources.run_source(sub, now), then)

    def step(self):
        now = int(time.time())
        if time.monotonic() >= self.reload_at:
            self.reload()
            self.reload_at = time.monotonic() + RELOAD
        if time.monotonic() >= self.purge_at:
            self.store.purge(now)
            self.purge_at = time.monotonic() + PURGE
        last = dict(self.store.db.execute("SELECT sub, last_run FROM sources").fetchall())
        for sub in self.engine.subs.values():
            t = last.get(sub.name, 0)
            if sub.name not in self.running and not t <= now < t + sub.every:
                self.run_source(sub, now)
        for batch in self.engine.due(now, self.busy):
            self.deliver(batch)

    def watchdog(self):
        """launchd has no watchdog of its own; exit and let the system start us again."""
        while True:
            time.sleep(10)
            if time.monotonic() - self.beat > HUNG:
                log.critical("the main loop hangs, exiting")
                proc.kill_all()
                os._exit(70)

    def collect(self):
        """Save finished work. A result that can't be saved now stays first in line."""
        while True:
            while self.pending:
                try:
                    self.pending[0]()
                except sqlite3.OperationalError:
                    log.exception("the database is not available, trying again")
                    return
                except Exception:
                    log.exception("a result is dropped")
                self.pending.pop(0)
            try:
                self.pending.append(self.done.get_nowait())
            except queue.Empty:
                return

    def loop(self):
        threading.Thread(target=self.watchdog, daemon=True).start()
        self.store.set_meta("version", __version__)
        while not self.stop:
            self.beat = time.monotonic()
            try:
                self.collect()
                self.step()
            except Exception:
                log.exception("step failed, trying again")
            try:                        # a second of rest, or until something is finished
                self.pending.append(self.done.get(timeout=1))
            except queue.Empty:
                pass
        proc.kill_all()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = lock_service()
    if not lock:
        log.error("the service is already running")
        return 1
    s = Service()

    def quit_(*_):
        s.stop = True
    signal.signal(signal.SIGTERM, quit_)
    signal.signal(signal.SIGINT, quit_)
    log.info("started, version %s", __version__)
    s.loop()
    return 0
