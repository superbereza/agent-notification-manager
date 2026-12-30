#!/usr/bin/env bash
# Installs the REAL service for this user with a fake `bb`, checks it, removes it. CI or a throwaway machine only.
set -euo pipefail
[ -n "${CI:-}${SMOKE_OK:-}" ] || { echo "this installs a real service; set SMOKE_OK=1 on a throwaway machine" >&2; exit 2; }
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
t=$(mktemp -d); mkdir "$t/bin"
[ ! -e "$HOME/.local/share/agent-notification-manager" ] || { echo "already installed here, not touching it" >&2; exit 2; }
export NOTIFY_STATE_DIR="$t/state" NOTIFY_CONFIG_DIR="$t/config" PATH="$t/bin:$PATH" BB_THREAD_ID=thr_smoke
printf '#!/bin/sh\n{ echo "TO $3"; cat; } >> "%s/log"\n' "$t" > "$t/bin/bb"; chmod +x "$t/bin/bb"; touch "$t/log"
finish() { rc=$?; [ $rc = 0 ] || { echo "--- log"; cat "$t/log" "$t/state/service.log" 2>/dev/null || true
           journalctl --user -u agent-notification-manager -n 30 --no-pager 2>/dev/null || true; }
           "$root/bin/notify" service uninstall || true; rm -rf "$t"; exit $rc; }
trap finish EXIT
until_log() { for _ in $(seq 100); do grep -q "$1" "$t/log" && return 0; sleep 0.2; done; echo "no '$1' in the log"; return 1; }

"$root/bin/notify" service install --timezone Europe/Berlin
n="$HOME/.local/bin/notify"
"$n" status; "$n" add --in 1s "one"; until_log '"one"'
echo "== killed: the system must start it again"
pkill -9 -f 'agent_notification_manager service run'; "$n" add --in 1s "two"; until_log '"two"'
echo "== installed again over itself"
"$root/bin/notify" service install; "$n" status; "$n" add --in 1s "three"; until_log '"three"'
ps -axo rss,command | grep '[a]gent_notification_manager service run'
"$root/bin/notify" service uninstall
! pgrep -f 'agent_notification_manager service run'
[ ! -e "$n" ] && [ -f "$t/state/state.db" ] && echo "smoke passed"
