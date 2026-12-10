#!/usr/bin/env bash
# Nightly backup of what can't be recreated: the Signal account keys (signal-data/), chat memory
# (memory/), config.yaml, and the SQLite database (copied with SQLite's online-backup API, so a running
# bot can't leave a half-written copy), plus data/archive when present. .env is NOT included — keep your
# API keys in a password manager. The database does hold keys saved from the console (web search keys,
# and the model key when `sigbot setup` saved it), so the archive is as secret as signal-data/ makes it.
# Needs python3 on the host.
# Writes sigbot-<date>-<time>.tar.gz into $BACKUP_DIR (default ~/sigbot-backups) and keeps the newest
# $BACKUP_KEEP (default 14). Run it from the sigbot folder or anywhere: it finds its own way there.
# Cron example (nightly; pick your own time and path):
#   30 3 * * * /path/to/sigbot/scripts/backup.sh >> /path/to/sigbot-backup.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."

DEST="${BACKUP_DIR:-$HOME/sigbot-backups}"
KEEP="${BACKUP_KEEP:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT

mkdir -p "$DEST"
python3 - "$WORK/sigbot.db" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect("data/sigbot.db"), sqlite3.connect(sys.argv[1])
src.backup(dst)
dst.close(); src.close()
PY

ARCHIVE="$DEST/sigbot-$STAMP.tar.gz"
# data/archive holds removal archives — the cold copies that are the whole point of archiving.
# Included when present; --ignore-failed-read keeps deployments without it working.
tar -czf "$ARCHIVE" --ignore-failed-read signal-data memory config.yaml data/archive -C "$WORK" sigbot.db
chmod 600 "$ARCHIVE"

# Prune: only files matching our own naming pattern in $DEST, oldest beyond $KEEP.
find "$DEST" -maxdepth 1 -type f -name 'sigbot-*.tar.gz' -printf '%T@ %p\n' \
  | sort -rn | tail -n +$((KEEP + 1)) | cut -d' ' -f2- \
  | while IFS= read -r old; do rm -f -- "$old"; done

echo "$(date '+%F %T') backup ok: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"
