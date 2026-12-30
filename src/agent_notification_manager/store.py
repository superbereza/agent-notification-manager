"""SQLite storage. The CLI and the service write to the same file; every change is one transaction.

items.state: waiting → awaiting (agent woken, no answer yet) → done | cancelled | overdue
             waiting → delivered (kind 'once') ; undelivered = a day of failed deliveries
`rev` grows on every change by an agent, so a delivery that was in flight can't overwrite it.
"""
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager

SCHEMA = 1
OPEN = ("waiting", "awaiting", "overdue", "undelivered")
KEEP_CLOSED, KEEP_KEYS = 30 * 86400, 90 * 86400
DDL = """
CREATE TABLE items(id TEXT PRIMARY KEY, target TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL,
  state TEXT NOT NULL, created_at INT NOT NULL, due_at INT NOT NULL, next_at INT NOT NULL,
  wakes INT NOT NULL DEFAULT 0, fails INT NOT NULL DEFAULT 0, failing_since INT, last_error TEXT NOT NULL DEFAULT '',
  sub TEXT NOT NULL DEFAULT '', urgent INT NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', closed_at INT,
  rev INT NOT NULL DEFAULT 0);
CREATE INDEX items_next ON items(state, next_at);
CREATE TABLE quiet(id TEXT PRIMARY KEY, target TEXT NOT NULL, from_at INT NOT NULL, until_at INT NOT NULL, text TEXT NOT NULL);
CREATE TABLE seen(sub TEXT, key TEXT, at INT NOT NULL, PRIMARY KEY(sub, key));
CREATE TABLE sources(sub TEXT PRIMARY KEY, last_run INT NOT NULL DEFAULT 0, fails INT NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '');
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, timeout=15, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self._wal()
        with self.tx():
            v = self.db.execute("PRAGMA user_version").fetchone()[0]
            if v > SCHEMA:
                raise RuntimeError(f"{path} was written by a newer version; update notify")
            if v == 0:
                for stmt in DDL.split(";"):
                    if stmt.strip():
                        self.db.execute(stmt)
                self.db.execute(f"PRAGMA user_version={SCHEMA}")

    def _wal(self):
        for attempt in range(50):       # switching to WAL ignores the busy timeout
            try:
                self.db.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError:
                if attempt == 49:
                    raise
                time.sleep(0.1)

    def close(self):
        self.db.close()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def _new_id(self):
        while True:
            i = secrets.token_hex(3)
            if not self.db.execute("SELECT 1 FROM items WHERE id=? UNION SELECT 1 FROM quiet WHERE id=?", (i, i)).fetchone():
                return i

    def _add(self, target, text, due, now, kind="promise", sub="", urgent=False):
        i = self._new_id()
        self.db.execute("INSERT INTO items(id,target,text,kind,state,created_at,due_at,next_at,sub,urgent) "
                        "VALUES(?,?,?,?,'waiting',?,?,?,?,?)", (i, target, text, kind, now, due, due, sub, int(urgent)))
        return i

    def add(self, target, text, due, now, **kw):
        with self.tx():
            return self._add(target, text, due, now, **kw)

    def get(self, item_id):
        return self.db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()

    def open_items(self, target=None):
        q = f"SELECT * FROM items WHERE state IN {OPEN}"
        return self.db.execute(q + (" AND target=?" if target else "") + " ORDER BY next_at, rowid",
                               (target,) if target else ()).fetchall()

    def close_item(self, item_id, state, now, note=""):
        """→ True if it was open"""
        return self.db.execute(f"UPDATE items SET state=?, closed_at=?, note=?, rev=rev+1 WHERE id=? AND state IN {OPEN}",
                               (state, now, note, item_id)).rowcount == 1

    def snooze(self, item_id, due, now):
        return self.db.execute(
            "UPDATE items SET state='waiting', due_at=?, next_at=?, wakes=0, fails=0, failing_since=NULL, last_error='', "
            f"sub='', rev=rev+1 WHERE id=? AND state IN {OPEN}", (due, due, item_id)).rowcount == 1

    # --- quiet windows
    def add_quiet(self, target, start, end, text, now):
        with self.tx():
            i = self._new_id()
            self.db.execute("INSERT INTO quiet VALUES(?,?,?,?,?)", (i, target, start, end, text))
            return i

    def cancel_quiet(self, quiet_id):
        return self.db.execute("DELETE FROM quiet WHERE id=?", (quiet_id,)).rowcount == 1

    def quiets(self, now, target=None):
        """current and future windows"""
        q = "SELECT * FROM quiet WHERE until_at>?" + (" AND target=?" if target else "") + " ORDER BY from_at"
        return self.db.execute(q, (now, target) if target else (now,)).fetchall()

    # --- service bookkeeping
    def set_meta(self, key, value):
        self.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def meta(self, key):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else ""

    def purge(self, now):
        with self.tx():
            self.db.execute("DELETE FROM items WHERE closed_at<?", (now - KEEP_CLOSED,))
            self.db.execute("DELETE FROM quiet WHERE until_at<?", (now - KEEP_CLOSED,))
            self.db.execute("DELETE FROM seen WHERE at<?", (now - KEEP_KEYS,))
