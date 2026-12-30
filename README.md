# agent-notification-manager

Coding agents don't exist between messages. "I'll check the deploy at 18:00" is forgotten the moment it is said.

This is a small local service that remembers such promises and wakes the session when it is time. There is no LLM in it:
an agent starts only when there is something to say.

```bash
notify add --at 18:00 "check the deploy"     # said by the agent, for itself
```

```text
[notify 18:00] Due now:
- a3f9c1 "check the deploy" (promised 14:20)
Finished: notify done a3f9c1 · later: notify snooze a3f9c1 --in 1h · not needed: notify cancel a3f9c1
```

- **Promises, not just timers.** No answer means a reminder every 15 minutes, 3 times, and then the promise is marked overdue.
- **Nothing gets lost.** Promises survive restarts, and a failed delivery is retried for a day.
- **Your own events.** Any script that prints "what is due now?" can wake an agent.
- **Quiet windows and active hours.** What was held comes as one message afterwards.
- **Sessions in** [bb](https://getbb.app), herdr and tmux (through [agent-sessions](https://github.com/superbereza/agent-sessions)),
  and remote agents over [A2A](https://a2a-protocol.org) 1.x.

## How it works

```mermaid
flowchart LR
  agent["Agent session"] -- "notify add / done / snooze" --> cli["notify command"]
  cli --> db[("SQLite<br/>promises, quiet windows,<br/>keys already seen")]
  scripts["Your scripts<br/>what is due now?"] -- "JSON lines" --> svc
  db <--> svc["Service, no LLM<br/>looks once a second:<br/>due? quiet? repeat?"]
  svc -- "message, retried for a day" --> out["bb · herdr · tmux · A2A"]
  out -- "wakes" --> agent
```

## Install

```text
/plugin marketplace add superbereza/agent-notification-manager
/plugin install agent-notification-manager@agent-notification-manager
```

Cursor, Codex and Gemini read their own manifests from this repo; OpenCode: [.opencode/INSTALL.md](.opencode/INSTALL.md).

Then set up the service, once per machine. Give **your** timezone: a server often runs in another one.

```bash
git clone https://github.com/superbereza/agent-notification-manager
agent-notification-manager/bin/notify service install --timezone Europe/Berlin
```

Linux (systemd) or macOS (launchd), Python 3.11+, no other packages. Update: pull and run the same command
from the new copy (`notify status` shows its path).
Remove: `notify service uninstall`; promises and settings stay.

Usage: [the skill](skills/agent-notification-manager/SKILL.md), or `notify --help`.

## Settings

`~/.config/agent-notification-manager/config.toml`:

```toml
timezone = "Europe/Berlin"
active = "09:00-23:00"      # reminders and source events wait outside these hours; default: always
repeat_every = "15m"
repeats = 3

[a2a.helper]                # notify add --to a2a:helper …
url = "https://agent.example.com"         # or the full address of its card, ….json
token_file = "~/.secrets/helper-token"   # sent as a Bearer token, only to this host
context = "my-conversation"              # optional A2A contextId
```

Subscriptions with scripts: `subs/<name>.toml` next to it, see the skill.

## Good to know

- **Delivery is "at least once".** If the machine dies in the middle of a delivery, the message may come twice.
- **tmux** needs agent-sessions 1.12.0+, and works for Claude Code and Codex sessions it started. It refuses to type into a dialog.
- **A2A** is send-only. A remote agent can't run `notify done` here, so it gets one message without reminders.
- **Everything runs as you.** A subscription runs its command with your rights: treat `subs/` like your crontab.
- **All data** is in `~/.local/state/agent-notification-manager/`. Backups are up to you: copy `state.db` with
  `sqlite3 state.db ".backup copy.db"`, not with `cp`, while the service is running.

## Development

`scripts/test.sh` runs all tests. Why it is built this way: [docs/design](docs/design/2026-12-30-design.md). MIT.
