#!/bin/sh
# Breach audit trail, free off-server copy (2026-12-15): reads new journal lines, keeps kind "access" and
# "pii_read", appends them to a per-host, per-day file in a private git repo, and pushes. Push-only token;
# the repo blocks force-push and deletion, so history is kept.
set -eu
REPO_DIR=/var/lib/audit-ship/repo
CURSOR=/var/lib/audit-ship/cursor
HOST=$(cat /etc/hostname)
mkdir -p /var/lib/audit-ship
[ -d "$REPO_DIR/.git" ] || git clone --quiet "$AUDIT_REPO_URL" "$REPO_DIR"
while true; do
  DAY=$(date -u +%Y-%m-%d)
  OUT="$REPO_DIR/audit/$HOST/$DAY.jsonl"
  mkdir -p "$(dirname "$OUT")"
  # --cursor-file moves the journal position past what was read, so each line ships once.
  journalctl --cursor-file="$CURSOR" -o cat --no-pager 2>/dev/null \
    | grep -E '"kind":"(access|pii_read)"' >> "$OUT" || true
  cd "$REPO_DIR"
  if [ -n "$(git status --porcelain)" ]; then
    git add -A
    git -c user.name=audit-ship -c user.email=audit-ship@localhost commit -q -m "audit $HOST $DAY"
    git push -q origin HEAD:main
  fi
  sleep 300
done
