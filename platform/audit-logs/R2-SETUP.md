# Off-server audit logs on Cloudflare R2 (setup)

Decision (2026-12-15): Cloudflare R2, locked with a bucket lock rule, because Ray already uses Cloudflare.
R2 is S3-compatible, so the Vector sink in `vector.toml` works unchanged.

## Steps (Cloudflare dashboard, about 10 minutes)
1. R2 > Create bucket: name `rokct-audit-logs`, location automatic.
2. Bucket > Settings > Bucket Lock > Add rule: prefix `audit/`, retention **365 days**, lock now.
   Objects cannot be deleted or overwritten until they age out.
3. R2 > Manage API tokens > Create token: permission **Object Write** only, scope bucket `rokct-audit-logs`.
   Keep the Access Key ID and Secret. The token cannot read or delete.
4. Account ID is in the R2 overview. Endpoint: `https://<account-id>.r2.cloudflarestorage.com`.
5. On each host, in production.env (never in git):
   - `AUDIT_LOG_BUCKET=rokct-audit-logs`
   - `AUDIT_LOG_REGION=auto`
   - `AUDIT_LOG_ENDPOINT=https://<account-id>.r2.cloudflarestorage.com`
   - `AUDIT_LOG_KEY_ID=<access key id>`
   - `AUDIT_LOG_SECRET=<secret>`
6. Install the journald drop-in: copy `journald-audit.conf` to `/etc/systemd/journald.conf.d/`, then `systemctl restart systemd-journald`.
7. Deploy `docker-compose.audit-logs.yml` with the env above. The shipper is idle until the bucket exists.

Check: `docker logs audit-log-shipper` shows no errors, and a test `kind:access` line appears under `audit/<host>/` in the bucket.
