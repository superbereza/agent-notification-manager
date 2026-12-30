"""Where a message goes: bb thread, herdr / tmux session, remote A2A agent."""
import json
import os
import re

from . import a2a, proc
from .timeparse import clean

TIMEOUT = 60
TMUX_AGENTS = ("cc—", "cx—")            # agent-sessions' prefixes for Claude Code and Codex: the screens it can check
MIN_AGENT_SESSIONS = (1, 12, 0)         # first version that refuses to type into a dialog or a bare shell


def _run(argv, text="", timeout=TIMEOUT):
    """→ (output, error)"""
    try:
        code, out, err = proc.run(argv, timeout, text)
    except OSError as e:
        return "", f"{argv[0]}: {e.strerror or e}"
    if code is None:
        return "", f"{argv[0]} did not finish in {timeout}s"
    if code:
        return out, clean(err.strip() or out.strip() or f"exit code {code}")[-400:]
    return out, ""


def _herdr_agents():
    out, err = _run(["herdr", "agent", "list"], timeout=15)
    if err:
        return [], err
    try:
        return json.loads(out)["result"]["agents"], ""
    except (ValueError, KeyError, TypeError):
        return [], "herdr: unexpected answer"


def _tmux_problem(name):
    if not name.startswith(TMUX_AGENTS):
        return f"tmux session '{name}' was not started by agent-sessions with Claude Code or Codex: can't check its screen safely"
    out, err = _run(["agent-sessions", "version"], timeout=15)
    v = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if err or not v:
        return err or "agent-sessions: unknown version"
    if tuple(map(int, v.groups())) < MIN_AGENT_SESSIONS:
        return "tmux needs agent-sessions 1.12.0 or newer"
    return ""


def problem(to, cfg):
    """Why this address can't work right now, '' if it looks fine. Sends nothing."""
    how, name = to.split(":", 1)
    if how == "bb":
        return _run(["bb", "thread", "show", name], timeout=30)[1]
    if how == "herdr":
        agents, err = _herdr_agents()
        return err or ("" if any(a.get("name") == name for a in agents) else f"no herdr agent named '{name}'")
    if how == "tmux":
        return _tmux_problem(name) or _run(["tmux", "has-session", "-t", f"={name}"], timeout=15)[1]
    return "" if name in cfg.a2a else f"no [a2a.{name}] in config.toml"


def deliver(to, text, message_id, cfg):
    """→ '' when delivered, else the error."""
    how, name = to.split(":", 1)
    if how == "bb":
        for mode in ("steer-if-supported", "auto"):     # the first doesn't interrupt running work; bb before 0.52 lacks it
            err = _run(["bb", "thread", "tell", name, "--mode", mode, "--message-file", "-"], text)[1]
            if "Invalid message mode" not in err:
                break
        return err
    if how == "a2a":
        return a2a.send(cfg.a2a[name], text, message_id) if name in cfg.a2a else problem(to, cfg)
    # herdr: only an agent herdr knows by name — text for any other pane would be typed blindly
    why = problem(to, cfg) if how == "herdr" else _tmux_problem(name)
    return why or _run(["agent-sessions", "send", "--raw", "--backend", how, "--file", "-", name], text)[1]


def current():
    """Address of the session this process runs in; None if there is none; ValueError if it can't be named."""
    if os.environ.get("BB_THREAD_ID"):
        return "bb:" + os.environ["BB_THREAD_ID"]
    pane = os.environ.get("HERDR_PANE_ID")
    if pane:
        agents, err = _herdr_agents()
        name = next((a.get("name") for a in agents if a.get("pane_id") == pane), None)
        if not name:
            raise ValueError(f"can't tell the name of this herdr session ({err or 'the agent has no name'}); pass --to herdr:<name>")
        return "herdr:" + name
    if os.environ.get("TMUX"):
        where = ["-t", os.environ["TMUX_PANE"]] if os.environ.get("TMUX_PANE") else []
        out, err = _run(["tmux", "display-message", "-p", *where, "#{session_name}"], timeout=15)
        if err:
            raise ValueError(f"can't tell the name of this tmux session ({err}); pass --to")
        return "tmux:" + out.strip()
    return None
