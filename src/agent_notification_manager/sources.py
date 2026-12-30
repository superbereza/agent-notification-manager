"""A subscriber's own "what is due?" program: run it, read its answer, file the events."""
import json
import os

from . import proc
from .timeparse import clean, iso

MAX_OUTPUT, MAX_TEXT = 1_000_000, 8000
FIELDS = {"key": str, "text": str, "urgent": bool, "promise": bool}


def _event(line, n):
    try:
        d = json.loads(line)
    except ValueError:
        raise ValueError(f"line {n} of its output is not JSON") from None
    if not isinstance(d, dict):
        raise ValueError(f"line {n} of its output is not a JSON object")
    for k, v in d.items():
        if k not in FIELDS:
            raise ValueError(f"line {n}: unknown field '{k}' (known: {', '.join(FIELDS)})")
        if not isinstance(v, FIELDS[k]):
            raise ValueError(f"line {n}: '{k}' has the wrong type")
    for k in ("key", "text"):
        d[k] = clean(d.get(k, ""))
        if not d[k].strip():
            raise ValueError(f"line {n}: '{k}' is required")
    if len(d["text"]) > MAX_TEXT:
        raise ValueError(f"line {n}: 'text' is longer than {MAX_TEXT}")
    return {"key": d["key"], "text": d["text"].strip(), "urgent": d.get("urgent", False), "promise": d.get("promise", False)}


def run_source(sub, now, path=""):
    """→ (events, error). On any error nothing from the output is used."""
    env = {**os.environ, "NOTIFY_NOW": iso(now, sub.timezone), "NOTIFY_SUB": sub.name}
    env.pop("PYTHONPATH", None)         # ours
    if path:
        env["PATH"] = path
    try:
        code, out, err = proc.run(sub.command, sub.timeout, cwd=sub.cwd, env=env, limit=MAX_OUTPUT)
    except OSError as e:
        return [], clean(e)
    if code is None:
        return [], f"did not finish in {sub.timeout}s"
    if len(out) > MAX_OUTPUT:
        return [], "too much output"
    if code != 0:
        return [], clean(f"exit code {code}: {err.strip()[-300:]}")
    try:
        return [_event(line, n) for n, line in enumerate(out.splitlines(), 1) if line.strip()], ""
    except ValueError as e:
        return [], str(e)


def ingest(store, sub, events, now, shadow):
    with store.tx():
        for e in events:
            new = not store.db.execute("SELECT 1 FROM seen WHERE sub=? AND key=?", (sub.name, e["key"])).fetchone()
            store.db.execute("INSERT INTO seen VALUES(?,?,?) ON CONFLICT DO UPDATE SET at=excluded.at", (sub.name, e["key"], now))
            if new and sub.shadow:
                shadow(f"{sub.name} → {sub.to}: {e['text']}")
            elif new:
                kind = "promise" if e["promise"] and not sub.to.startswith("a2a:") else "once"
                store._add(sub.to, e["text"], now, now, kind=kind, sub=sub.name, urgent=e["urgent"])


def source_started(store, sub, now):
    store.db.execute("INSERT INTO sources(sub,last_run) VALUES(?,?) ON CONFLICT DO UPDATE SET last_run=excluded.last_run", (sub.name, now))


def source_ok(store, sub):
    store.db.execute("UPDATE sources SET fails=0, last_error='' WHERE sub=?", (sub.name,))


def source_failed(store, sub, error, now, shadow):
    """The third failure in a row tells the subscriber, once until it works again."""
    with store.tx():
        store.db.execute("INSERT INTO sources(sub,fails,last_error) VALUES(?,1,?) ON CONFLICT DO UPDATE SET "
                         "fails=fails+1, last_error=excluded.last_error", (sub.name, error))
        if store.db.execute("SELECT fails FROM sources WHERE sub=?", (sub.name,)).fetchone()[0] == 3:
            text = f"Your source script failed 3 times in a row, its events are not coming: {error}"
            if sub.shadow:
                shadow(f"{sub.name} → {sub.to}: {text}")
            else:
                store._add(sub.to, text, now, now, kind="once", sub=sub.name)
