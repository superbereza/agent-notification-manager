"""The `notify` command."""
import argparse
import json
import os
import shutil
import sys
import time

from . import __version__, service, targets
from .config import ConfigError, check_target, load_config, load_subs, state_dir
from .daemon import is_running, main as run_service
from .sources import MAX_TEXT, run_source
from .store import Store
from .timeparse import TimeError, clean, fmt, iso, parse_at, parse_duration, span

HELP = """Wakes a coding-agent session when something is due.

  notify add --at 18:00 "check the deploy"     a promise: reminds until you close it
  notify add --in 30m "look at the logs"
  notify add --at 18:00 --once "the call"      one message, no reminders
  notify done ID ["how it went"]
  notify snooze ID --in 1h                     (or --at)
  notify cancel ID                             a promise or a quiet window
  notify list [--all] [--json]
  notify quiet --from 18:00 --until 22:00 "meeting"
  notify status
  notify source test NAME
  notify service install --timezone Europe/Berlin | uninstall

The address is the current session; another one: --to bb:<thread id> | herdr:<name> | tmux:<name> | a2a:<name>
"""


class Fail(Exception):
    pass


def when(a, now, tz):
    return now + parse_duration(a.in_) if a.in_ else parse_at(a.at, now, tz)


def text_of(words, what="text"):
    t = clean(" ".join(words)).strip()
    if not t:
        raise Fail(f"{what} is empty")
    if len(t) > MAX_TEXT:
        raise Fail(f"{what} is longer than {MAX_TEXT} characters")
    return t


def address(a, cfg, check=True):
    if a.to:
        check_target(a.to, cfg, "--to")
        why = targets.problem(a.to, cfg) if check else ""
    else:
        a.to = targets.current()
        if not a.to:
            raise Fail("not inside a bb, herdr or tmux session: say whom to wake with --to")
        why = targets.problem(a.to, cfg) if check and a.to.startswith("tmux:") else ""
    if why:
        raise Fail(f"can't wake {a.to}: {why}")
    return a.to


def warn_if_down():
    if not is_running():
        print("WARNING: saved, but the notify service is not running, so nobody will wake you. "
              "See `notify status`; to set it up: notify service install", file=sys.stderr)


def cmd_add(a, store, cfg, now):
    text, due, to = text_of(a.text), when(a, now, cfg.timezone), address(a, cfg)
    once = a.once or to.startswith("a2a:")      # a remote agent can't run `notify done` here
    i = store.add(to, text, due, now, kind="once" if once else "promise")
    print(f"{i}: {fmt(due, cfg.timezone)} → {to}" + (" (one message, no reminders)" if once else ""))
    warn_if_down()


def closed(store, item_id):
    r = store.get(item_id)
    raise Fail(f"{item_id} is already closed: {r['state']}" if r else f"no such id: {item_id}")


def cmd_done(a, store, cfg, now):
    if store.close_item(a.id, "done", now, clean(" ".join(a.note))):
        print(f"{a.id}: done")
    elif (r := store.get(a.id)) and r["state"] == "done":
        print(f"{a.id}: was done already")
    else:
        closed(store, a.id)


def cmd_cancel(a, store, cfg, now):
    if not store.close_item(a.id, "cancelled", now) and not store.cancel_quiet(a.id):
        closed(store, a.id)
    print(f"{a.id}: cancelled")


def cmd_snooze(a, store, cfg, now):
    due = when(a, now, cfg.timezone)
    if not store.snooze(a.id, due, now):
        closed(store, a.id)
    print(f"{a.id}: moved to {fmt(due, cfg.timezone)}")
    warn_if_down()


def cmd_quiet(a, store, cfg, now):
    tz = cfg.timezone
    start = parse_at(a.from_, now, tz) if a.from_ else now
    end = start + parse_duration(a.for_) if a.for_ else parse_at(a.until, now, tz, after=start)
    if end <= start:
        raise Fail("the window ends before it starts")
    to = address(a, cfg)
    i = store.add_quiet(to, start, end, clean(" ".join(a.text)), now)
    print(f"{i}: quiet from {fmt(start, tz)} until {fmt(end, tz)} → {to}")


def cmd_list(a, store, cfg, now):
    tz = cfg.timezone
    to = None if a.all else a.to or targets.current()
    items, quiets = store.open_items(to), store.quiets(now, to)
    if a.json:
        def item(r):
            d = {k: r[k] for k in ("id", "target", "text", "kind", "state", "wakes", "note", "last_error")}
            return d | {"source": r["sub"], "due": iso(r["due_at"], tz), "created": iso(r["created_at"], tz),
                        "next": iso(r["next_at"], tz) if r["state"] in ("waiting", "awaiting") else None}
        print(json.dumps({"items": [item(r) for r in items], "quiet": [
            {"id": q["id"], "target": q["target"], "text": q["text"], "from": iso(q["from_at"], tz),
             "until": iso(q["until_at"], tz), "active": q["from_at"] <= now} for q in quiets]}, ensure_ascii=False, indent=1))
        return
    for r in items:
        state = {"waiting": "", "awaiting": "  WAITING FOR YOUR ANSWER", "overdue": "  OVERDUE", "undelivered": "  NOT DELIVERED"}[r["state"]]
        print(f"{r['id']}  {fmt(r['due_at'], tz)}{state}  {r['text']}" + ("" if to else f"  → {r['target']}")
              + (f"\n        last delivery failed: {r['last_error']}" if r["last_error"] else ""))
    for q in quiets:
        print(f"{q['id']}  quiet {fmt(q['from_at'], tz)} – {fmt(q['until_at'], tz)}  {q['text']}" + ("" if to else f"  → {q['target']}"))
    if not items and not quiets:
        print("nothing planned")


def cmd_status(a, store, cfg, now):
    up, tz = is_running(), cfg.timezone
    running = store.meta("version")
    print(f"service: {'running, version ' + running if up else 'NOT RUNNING'}")
    newest = os.environ.get("NOTIFY_PLUGIN_VERSION") or __version__
    if up and newest != running:
        root = os.environ.get("NOTIFY_PLUGIN_ROOT")
        print(f"version {newest} is available. To update: {root + '/bin/notify' if root else 'notify'} service install")
    lost = [t for t in ("bb", "agent-sessions") if up and shutil.which(t) and not shutil.which(t, path=store.meta("path"))]
    if lost:
        print(f"PROBLEM: the service can't find {', '.join(lost)}; run `notify service install` again from this session")
    print(f"timezone: {tz}" + (f", active hours {cfg.active}" if cfg.active else ""))
    items = store.open_items()
    count = {s: sum(r["state"] == s for r in items) for s in ("waiting", "awaiting", "overdue", "undelivered")}
    print("open: " + ", ".join(f"{n} {s}" for s, n in count.items()))
    nxt = min((r["next_at"] for r in items if r["state"] in ("waiting", "awaiting")), default=None)
    if nxt:
        print(f"next: {fmt(nxt, tz)}" + (f" (in {span(nxt - now)})" if nxt > now else " (now)"))
    for r in items:
        if r["last_error"]:
            print(f"delivery problem: {r['id']} → {r['target']}: {r['last_error']}")
    subs, errors = load_subs(None, cfg)
    known = {r["sub"]: r for r in store.db.execute("SELECT * FROM sources")}
    for name, s in subs.items():
        r = known.get(name)
        what = "not run yet" if not r or not r["last_run"] else f"last run {fmt(r['last_run'], tz)}"
        print(f"source {name} → {s.to}: {what}" + (" [shadow]" if s.shadow else "")
              + (f"; FAILED {r['fails']} times in a row: {r['last_error']}" if r and r["fails"] else ""))
    for why in errors.values():
        print(f"BROKEN subscription {why}")
    print(f"database: {state_dir() / 'state.db'}")
    return 0 if up else 1


def cmd_source(a, store, cfg, now):
    subs, errors = load_subs(None, cfg)
    if a.name not in subs:
        raise Fail(errors.get(a.name) or f"no subscription '{a.name}'")
    events, err = run_source(subs[a.name], now, store.meta("path"))     # what the service has
    if err:
        raise Fail(f"the script failed: {err}")
    for e in events:
        old = store.db.execute("SELECT 1 FROM seen WHERE sub=? AND key=?", (a.name, e["key"])).fetchone()
        print(("already sent  " if old else "would be sent ") + json.dumps(e, ensure_ascii=False))
    if not events:
        print("nothing is due")


def parser():
    p = argparse.ArgumentParser(prog="notify", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter, usage="notify COMMAND …")
    p.add_argument("--version", action="version", version=f"notify {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def time_args(q):
        g = q.add_mutually_exclusive_group(required=True)
        g.add_argument("--at", help="HH:MM or 2030-01-31T18:00")
        g.add_argument("--in", dest="in_", help="30m, 2h, 1d")

    q = sub.add_parser("add", help="wake a session later")
    time_args(q)
    q.add_argument("--once", action="store_true", help="one message, no reminders")
    q.add_argument("--to", help="bb:… herdr:… tmux:… a2a:… (default: this session)")
    q.add_argument("text", nargs="+")
    q.set_defaults(run=cmd_add)
    q = sub.add_parser("done", help="the promise is kept")
    q.add_argument("id"), q.add_argument("note", nargs="*")
    q.set_defaults(run=cmd_done)
    q = sub.add_parser("snooze", help="move it to another time")
    q.add_argument("id"), time_args(q)
    q.set_defaults(run=cmd_snooze)
    q = sub.add_parser("cancel", help="no longer needed (promise or quiet window)")
    q.add_argument("id")
    q.set_defaults(run=cmd_cancel)
    q = sub.add_parser("list", help="open promises and quiet windows")
    q.add_argument("--all", action="store_true"), q.add_argument("--json", action="store_true"), q.add_argument("--to")
    q.set_defaults(run=cmd_list)
    q = sub.add_parser("quiet", help="hold reminders and source events for a while")
    q.add_argument("--from", dest="from_", help="default: now")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--until"), g.add_argument("--for", dest="for_")
    q.add_argument("--to"), q.add_argument("text", nargs="*")
    q.set_defaults(run=cmd_quiet)
    sub.add_parser("status", help="is the service alive, what is next, what is broken").set_defaults(run=cmd_status)
    q = sub.add_parser("source", help="try a subscription's script")
    q.add_argument("action", choices=["test"]), q.add_argument("name")
    q.set_defaults(run=cmd_source)
    q = sub.add_parser("service", help="install, uninstall or run the background service")
    q.add_argument("action", choices=["install", "uninstall", "run"])
    q.add_argument("--timezone", help="your timezone, needed the first time")
    q.set_defaults(run=None)
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    store = None
    try:
        if a.cmd == "service":
            if a.action == "run":
                return run_service()
            return service.install(a.timezone) if a.action == "install" else service.uninstall()
        cfg = load_config()
        store = Store(state_dir() / "state.db")
        return a.run(a, store, cfg, int(time.time())) or 0
    except (Fail, ConfigError, TimeError, service.ServiceError, RuntimeError, OSError, ValueError) as e:
        print(f"notify: {e}", file=sys.stderr)
        return 1
    finally:
        if store:
            store.close()
