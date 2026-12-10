#!/bin/sh
# receive-watchdog: restart sigbot's containers when the receive pipeline proves dead.
#
# The bot rewrites <data>/heartbeat on every received websocket frame (sigbot/heartbeat.py).
# Silence is ambiguous — quiet chats and a hung signal-api look identical from inside — but the
# costs are lopsided: an unneeded restart costs ~10 s, a missed one leaves the bot deaf for hours.
#
# Install on the host (not in a container), as a user that can run `docker compose`, e.g. cron
# every 15 min:
#   */15 * * * * /path/to/sigbot/scripts/receive-watchdog.sh >> /path/to/sigbot/data/watchdog.log 2>&1
#
# Env overrides: SIGBOT_DIR (default: script's parent dir), STALE_AFTER (default 10800 = 3 h),
# RESTART_EVERY (default 7200 = 2 h backstop against restart loops while Signal itself is down).
# It reads $SIGBOT_DIR/data/heartbeat (the watchdog_heartbeat default); no file = it does nothing.

set -eu

SIGBOT_DIR="${SIGBOT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
STALE_AFTER="${STALE_AFTER:-10800}"
RESTART_EVERY="${RESTART_EVERY:-7200}"
HEARTBEAT="$SIGBOT_DIR/data/heartbeat"
LAST_RESTART="$SIGBOT_DIR/data/watchdog-last-restart"

now=$(date +%s)

if [ ! -f "$HEARTBEAT" ]; then
    # No heartbeat at all: either the feature is off or the bot never started. Don't guess.
    exit 0
fi

last=$(cat "$HEARTBEAT" 2>/dev/null || echo 0)
case "$last" in ''|*[!0-9]*) last=0 ;; esac
age=$((now - last))

if [ "$age" -lt "$STALE_AFTER" ]; then
    exit 0
fi

if [ -f "$LAST_RESTART" ]; then
    since_restart=$((now - $(cat "$LAST_RESTART")))
    if [ "$since_restart" -lt "$RESTART_EVERY" ]; then
        echo "$(date -u '+%Y-%m-%d %H:%M:%S')Z heartbeat ${age}s stale but restarted ${since_restart}s ago; waiting" 
        exit 0
    fi
fi

echo "$(date -u '+%Y-%m-%d %H:%M:%S')Z heartbeat ${age}s stale (>${STALE_AFTER}s); restarting signal-api + bot"
echo "$now" > "$LAST_RESTART"
cd "$SIGBOT_DIR"
docker compose --profile bot restart signal-api bot
