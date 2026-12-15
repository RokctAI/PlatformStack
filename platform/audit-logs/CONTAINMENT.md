# Containing an intrusion without a platform outage (playbook)

Rule (Ray, 2026-12-14): taking the whole platform down after an incident makes no business sense.
Contain the smallest thing that stops the access, and keep every other tenant running.

## Levers, smallest first
1. **Revoke one API key or caller key.** NOT BUILT YET: there is no revoke route for caller keys
   (engine caller-keys.ts has mint and bind only). Build it, then it is the first lever. Only that tenant
   docker's Pulsar loses access.
2. **Revoke one user's sessions.** Pulsar's session store has `drop_session` (http_api.py), but no admin route
   calls it yet. Expose one for hub admins, then this is a one-call lever.
3. **Freeze one tenant read-only.** Set the tenant to drain (the drain route in drain.ts takes a site). Only its writes are
   refused (503 "moving"). Other tenants keep working. Reads stay on, so you can still investigate.
4. **Freeze one feature for one tenant.** Turn off that feature's flag for that tenant only.
5. **Rotate that tenant's keys.** Mint a new caller key, rebind its sites, retire the old key.

Never: stop the whole engine, the hub, or the shared database, unless the intruder is inside the host itself.

## Steps for an alert
1. Read the alert: time, which key or session, which tenant, which records (access log and pii_read lines).
2. Apply lever 1 or 2 for the key or user named.
3. If the alert names a tenant with many reads, apply lever 3 for that tenant only.
4. Pull the access and pii_read lines for that key from journald and the off-server bucket for the window.
5. Tell Ray the list of records and tenants touched, from those lines, not from memory.
6. Lift the freeze once the key is rotated and the access is explained.

## Drill (once, on a test tenant)
Run levers 1 to 3 against a test tenant with a scripted fake key. Confirm the other test tenant keeps serving.
Record the result in this file.

## Status (2026-12-15)
Levers 1 and 2 need admin routes (not built). Levers 3 to 5 depend on the drain route and key rotation (partly built). Drill not run.
