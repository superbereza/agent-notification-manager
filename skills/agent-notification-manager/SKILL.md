---
name: agent-notification-manager
description: 'Use when you need to come back to something later, or be woken when something happens: "remind me", "check again in an hour", "wake up at 18:00", "do not forget", "follow up tomorrow", "keep an eye on it", "напомни", "проверь через час", "проснись в 18:00", "не забудь вернуться", "проследи". Use it on your own whenever you tell the user "I will check later". Records a promise with the `notify` command; a local service without an LLM wakes this session (bb thread, herdr or tmux session, remote A2A agent) at that time and reminds until you close the promise. Also: quiet windows, and your own script that says what is due, instead of a scheduled prompt that starts an LLM every time.'
---

# notify — keep your promises

You don't exist between messages. If you say "I'll check the deploy at 18:00", record it:

```bash
notify add --at 18:00 "Check the deploy of api: https://ci.example.com/42. If it is red, roll back and tell the user."
```

At 18:00 this session gets a message with the id and your text. No answer: a reminder every 15 minutes, 3 times; then
the promise is **overdue** and stays in `notify list`.

If `notify` is not found, call `"${CLAUDE_PLUGIN_ROOT}/bin/notify"`.

## Rules

1. **Said "later" → record it in the same turn.** Tell the user the time that `add` printed.
2. **Write the text for someone who remembers nothing**: what to do, where to look, what to do with the result.
3. **When woken: do it, then close it.** `notify done ID "result"`, or `notify snooze ID --in 1h`, or `notify cancel ID`.
   Never leave it open: you will be woken again.
4. **Don't promise what already wakes you**: a background command, a subagent, a CI watcher.
5. A `WARNING` that the service is not running means **nobody will wake you**. Tell the user.

## Commands

| | |
|---|---|
| `notify add --at 18:00 "…"` / `--in 30m` | a promise. `--at` takes `HH:MM` (the next one) or `2030-01-31T18:00` |
| `notify add … --once "…"` | one message, nothing to close |
| `notify done ID ["note"]` · `snooze ID --in 1h` · `cancel ID` | close or move |
| `notify list [--all] [--json]` | open promises and quiet windows of this session, or of all |
| `notify quiet --from 18:00 --until 22:00 "meeting"` | hold reminders and source events; they come together when it ends |
| `notify status` | is the service alive, what is next, what is broken |

The time a promise was set for always rings, even in a quiet window: you chose it. Only its reminders wait.

The address is the current session. Another one: `--to bb:<thread id>`, `herdr:<agent name>`, `tmux:<full session name>`,
`a2a:<name from config.toml>`. A remote A2A agent gets one message and no reminders.

Times are in the timezone from `~/.config/agent-notification-manager/config.toml`, which may differ from the machine's.
`add` always prints the full date and timezone: read it.

## Something regular, or "tell me when X happens"

Don't schedule a prompt that wakes an LLM to find out there is nothing to say. Write a small script that answers
"what is due now?" and subscribe with `~/.config/agent-notification-manager/subs/<name>.toml`:

```toml
to = "bb:thr_abc123"
# timezone = "Europe/Berlin"   # active = "09:00-23:00"
shadow = true                  # first look at shadow.log instead of being woken

[source]
command = ["python3", "/home/me/project/due.py"]
every = "5m"
timeout = "60s"
```

The script prints one JSON object per line, or nothing:

```json
{"key": "deploy-42-failed", "text": "Deploy 42 failed: https://…", "urgent": false, "promise": false}
```

- `key`: the same key is delivered once. Put what makes the event new into it (id, date).
- `urgent`: ignores quiet windows. `promise`: reminds until closed.
- `NOTIFY_NOW` (ISO time) and `NOTIFY_SUB` are in its environment.
- A non-zero exit, a timeout or bad JSON: nothing is used. After 3 failures in a row you get one message.

Try it with `notify source test <name>`, then set `shadow = false`. Keys seen in shadow mode count as sent.
The service notices new and changed files by itself.

## Setting up the service

Once per machine, **after asking the user**: it is a background service that starts with the machine.

```bash
notify service install --timezone Europe/Berlin    # the user's timezone, not the server's
```

systemd user service on Linux, LaunchAgent on macOS; Python 3.11+. After a plugin update the service keeps
its old version until you run the command that `notify status` prints: `<new plugin folder>/bin/notify service install`. `notify service uninstall` keeps the data.
