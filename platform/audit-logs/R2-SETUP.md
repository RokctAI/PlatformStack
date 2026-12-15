# Off-server audit log copy (setup, free)

Decision (2026-12-15, Ray: "I don't want to pay right now"): a private git repo, not paid storage.
Logs stay on each server for a year (journald drop-in). The git copy is the second place.

## One-time, by Ray (needs the org's account; about 5 minutes)
1. Create a private repo `RokctAI/audit-logs` (empty, no README).
2. Settings > Branches > add a rule for `main`: block force pushes, block deletions, include administrators.
3. Create a fine-grained token: repository access only `RokctAI/audit-logs`, permission **Contents: read and write**, nothing else.
   Copy the token. It goes into production.env as `AUDIT_REPO_TOKEN` (never in git).

## On each host (production.env)
- `AUDIT_REPO_URL=https://x-access-token:${AUDIT_REPO_TOKEN}@github.com/RokctAI/audit-logs.git`
- Install the journald drop-in: copy `journald-audit.conf` to `/etc/systemd/journald.conf.d/`, then `systemctl restart systemd-journald`.
- Deploy `docker-compose.audit-logs.yml` (runs `ship-to-git.sh` every 5 minutes).

Check: `audit/<host>/<date>.jsonl` appears in the repo within 10 minutes, with `kind` access or pii_read lines.
