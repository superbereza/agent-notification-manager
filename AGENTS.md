# agent-notification-manager — agent guide

Wakes a coding-agent session when something is due. How to use it: [`skills/agent-notification-manager/SKILL.md`](skills/agent-notification-manager/SKILL.md).

```bash
notify add --at 18:00 "check the deploy"     # or --in 30m; --once = one message; --to bb:… herdr:… tmux:… a2a:…
notify done ID "result"                      # snooze ID --in 1h · cancel ID
notify list [--all] [--json]
notify quiet --from 18:00 --until 22:00 "meeting"
notify status                                # NOT RUNNING = nobody will wake you
notify source test NAME                      # try a subscription script
notify service install --timezone Europe/Berlin   # ask the user first
```

Said "I'll check later" → `notify add` in the same turn. When woken: do it, then `done`, `snooze` or `cancel`.

## Working on this repo

- `src/agent_notification_manager/`: `engine.py` the rules (no clocks or processes) · `store.py` SQLite · `daemon.py` the loop ·
  `sources.py` subscribers' scripts · `targets.py`, `a2a.py` delivery · `service.py` systemd / launchd · `cli.py`.
- Standard library only, Python 3.11+, Linux and macOS.
- Tests: `scripts/test.sh`. `scripts/smoke-install.sh` installs the real service: CI or a throwaway machine only.
- Message texts never go to the log. No personal data in code, examples or tests.
- Release: `scripts/bump.sh X.Y.Z`, commit, tag, GitHub release.
