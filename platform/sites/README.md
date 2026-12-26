# Sites runner: Next.js sites on the Master VPS

Hosts our Next.js sites on the VPS with no hand-written reverse proxy and no pm2.

## Add a site
1. Add an entry to `sites.json`:
   ```json
   {"name": "polaris", "repo": "https://github.com/RokctAI/polaris-web", "ref": "main",
    "domains": ["polaris.example.co.za"], "memory": "512m"}
   ```
2. Run `python3 platform/scripts/sites.py` and commit `sites.json`, `routes/routes.list` and
   `docker-compose.sites.yml` (CI fails if they are out of step).
3. Merge. deploy-master copies the files, builds the site image and starts it.
4. Point the domain's DNS (A record) at the VPS. The certificate is issued on its own
   within about 10 minutes of DNS pointing here; HTTP works before that, HTTPS after.

## What runs it
- Image: `platform/juvo-shell/Dockerfile`, the same build Vercel ran
  (`npm ci && bash scripts/compose.sh && npm run build`, then `next start`).
- Container `site-<name>` on `rokct_tenants`, memory capped, `restart: unless-stopped`.
- `rokct-ingress` writes `/etc/nginx/conf.d/10-sites.conf` from `routes/routes.list`
  (HTTP + ACME until the cert exists, then HTTPS redirect) and reloads itself.
- `hub-cert` issues and renews each domain's Let's Encrypt certificate.

## Rollback
Set the site's `ref` back to the previous commit SHA, regenerate, merge. Each ref is its own
image tag (`rokct/site-<name>:<ref>`), so an earlier image is reused without a rebuild.

## Secrets
Runtime env per site: `platform/sites/<name>.env` on the VPS (gitignored). Private repos need
`SITES_GIT_TOKEN` in Occultation `production.env`; deploy-master writes it to
`platform/sites/.git_token` (gitignored), used only for the fetch.

## Mail from a website
Set `"mail": true` on a site whose forms send mail (Cortex's order form first). The next hub deploy gives it a login of
its own on our mail server, made and kept on the VPS (`sites/.mail_login_<name>`), as `SMTP_HOST`, `SMTP_PORT`,
`SMTP_USER` and `SMTP_PASS`. "Mail check" (diag) says per website whether it can send; it sends nothing itself.

## A website that leaves enquiries in its own business
`STUDIO_BACKEND_URL` in a site's `env` names its business's address in Sticks: Cortex's briefs and orders are kept there as
enquiries, beside the emails (Ray 2026-12-23). Set it only when that business is there and has hosting unlocked, which switches
its enquiries on; until then every email to the team says that the enquiry may not be in Sticks. No key goes with it.

## Not done yet
Sites run all the time; there is no stop-when-idle. At about 150-250 MB per site, 9 sites
fit on an 8 GB VPS beside the hub. Start-on-demand is the next step if many more sites come.

## Static sites (no Node server)
Set `"static": true` on a site whose repo has `scripts/static-build.sh` (South River first).
deploy-master builds it on the GitHub runner (never on the VPS) into one copy per language,
ships the files to `platform/sites/static/<name>/{en,af}`, and rokct-ingress serves them from
disk, picking the copy from the `rk-lang` cookie (English when unset). No container runs for
it; the previous copy is kept as `.old-<name>`. Measured: nginx serving the site uses about 5 MB.
