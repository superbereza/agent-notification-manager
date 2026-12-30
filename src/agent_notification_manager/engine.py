"""The rules: what is due, what waits, what happens after a delivery. No clocks, threads or processes here."""
from dataclasses import dataclass

from .timeparse import clean, in_hours, local, span

BACKOFF = (60, 120, 300, 600, 1800)     # then every 30 minutes
GIVE_UP, GIVE_UP_TRIES = 86400, 50      # a day of real attempts: a sleeping laptop doesn't use them up
MAX_ITEMS, MAX_CHARS = 20, 20_000       # of one message; the rest follows in the next one
LATE = 120


@dataclass
class Batch:
    target: str
    items: list
    message: str


class Engine:
    def __init__(self, store, cfg, subs):
        self.store, self.cfg, self.subs = store, cfg, subs

    def _held(self, item, now, quiet_targets):
        if item["urgent"]:
            return False
        if item["state"] == "waiting" and not item["sub"]:
            return False                # the agent named this time itself
        sub = self.subs.get(item["sub"]) or self.cfg
        return item["target"] in quiet_targets or not in_hours(sub.active, now, sub.timezone)

    def due(self, now, busy):
        """Batches to deliver now, one per target. `busy` = targets with a delivery in flight."""
        db = self.store.db
        rows = []
        for r in db.execute("SELECT * FROM items WHERE state IN ('waiting','awaiting') AND next_at<=? ORDER BY due_at, rowid",
                            (now,)).fetchall():
            if r["state"] == "awaiting" and r["wakes"] > self.cfg.repeats:
                db.execute("UPDATE items SET state='overdue' WHERE id=? AND rev=?", (r["id"], r["rev"]))
            else:
                rows.append(r)
        if not rows:
            return []
        quiet = {q["target"] for q in self.store.quiets(now) if q["from_at"] <= now}
        groups = {}
        for r in rows:
            if r["target"] not in busy and not self._held(r, now, quiet):
                groups.setdefault(r["target"], []).append(r)
        return [Batch(t, items, self.render(items, now)) for t, items in ((t, self._fit(t, g)) for t, g in groups.items())]

    @staticmethod
    def _fit(target, items):
        """What goes into one message: the agent's own promises first, then events."""
        items = sorted(items, key=lambda r: bool(r["sub"]))
        # one by one to a remote agent: a retry must be the same message, or it can't drop the duplicate
        n, size = 0, 0
        for r in items[:1 if target.startswith("a2a:") else MAX_ITEMS]:
            size += len(r["text"])
            if n and size > MAX_CHARS:
                break
            n += 1
        return items[:n]

    def render(self, items, now):
        tz = self.cfg.timezone
        lines, ids = [f"[notify {local(now, tz):%H:%M}] Due now:"], []
        for r in items:
            text = r["text"].replace("\n", "\n    ")
            if r["sub"]:
                line = f"- {r['id']} \"{text}\" (from source {r['sub']}"
            else:
                made = local(r["created_at"], tz)
                same = made.date() == local(now, tz).date()
                line = f"- {r['id']} \"{text}\" ({'promised' if r['kind'] == 'promise' else 'set'} {made:{'%H:%M' if same else '%Y-%m-%d %H:%M'}}"
                if not r["wakes"] and now - r["due_at"] >= LATE:
                    line += f", late by {span(now - r['due_at'])}"
            if r["wakes"]:
                line += f", reminder {r['wakes']} of {self.cfg.repeats}"
            lines.append(line + ")")
            if r["kind"] == "promise":
                ids.append(r["id"])
        if ids:
            i = ids[0] if len(ids) == 1 else "<id>"
            lines.append(f"Finished: notify done {i} · later: notify snooze {i} --in 1h · not needed: notify cancel {i}")
        return "\n".join(lines)

    def finish(self, batch, ok, error, now):
        with self.store.tx():
            for r in batch.items:
                if ok and r["kind"] == "once":
                    new = dict(state="delivered", closed_at=now, wakes=r["wakes"] + 1)
                elif ok:
                    new = dict(state="awaiting", wakes=r["wakes"] + 1, next_at=now + self.cfg.repeat_every)
                else:
                    since = r["failing_since"] or now
                    new = dict(fails=r["fails"] + 1, failing_since=since, last_error=clean(error)[:500],
                               next_at=now + BACKOFF[min(r["fails"], len(BACKOFF) - 1)])
                    if now - since >= GIVE_UP and new["fails"] >= GIVE_UP_TRIES:
                        new["state"] = "undelivered"
                if ok:
                    new |= dict(fails=0, failing_since=None, last_error="")
                self.store.db.execute(f"UPDATE items SET {','.join(k + '=?' for k in new)} WHERE id=? AND rev=?",
                                      (*new.values(), r["id"], r["rev"]))
