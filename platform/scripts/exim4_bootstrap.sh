#!/bin/bash
# =============================================================================
# RokctAI - Exim4 Bootstrap Configuration
# Safe fresh-VPS bootstrap for Exim4
# =============================================================================

set -Eeuo pipefail

# Restrict permissions on files this script creates (DKIM keys, passwd, log).
umask 077

# Ensure the split-config directories exist before writing into them. On a fresh
# Docker VOLUME the package dirs are masked, so writes would fail under set -e.
mkdir -p /etc/exim4/conf.d/main /etc/exim4/conf.d/acl /etc/exim4/conf.d/auth \
  /etc/exim4/conf.d/transport /etc/exim4/conf.d/router /etc/exim4/conf.d/retry

# =============================================================================
# COLORS
# =============================================================================

GREEN='\033[0;32m'
BLUE='\033[0;34m'
RED='\033[0;31m'
YELLOW='\033[0;33m'
NC='\033[0m'

step() { printf "${BLUE}  - %s... ${NC}" "$1"; }
done_ok() { echo -e "${GREEN}✓ DONE${NC}"; }
fail() {
  echo -e "${RED}✗ FAILED: $1${NC}"
  exit 1
}

# =============================================================================
# ENVIRONMENT VARIABLES
# =============================================================================

PRIMARY_HOSTNAME="${PRIMARY_HOSTNAME:-mail.juvo.app}"
FORCE_REGEN_DKIM="${FORCE_REGEN_DKIM:-0}"

MAIL_DOMAINS="${MAIL_DOMAINS:-juvo.app rokct.ai supacharge.school usesticks.com cortexagency.co}"

FORWARD_TO="${FORWARD_TO:-sinyage@gmail.com}"

TLS_CERT="${TLS_CERT:-/etc/letsencrypt/live/${PRIMARY_HOSTNAME}/fullchain.pem}"
TLS_KEY="${TLS_KEY:-/etc/letsencrypt/live/${PRIMARY_HOSTNAME}/privkey.pem}"

DKIM_BASE="${DKIM_BASE:-/etc/exim4/dkim}"
DKIM_SELECTOR="${DKIM_SELECTOR:-dkim}"

SMTP_AUTH_USER="${SMTP_AUTH_USER:-hello@juvo.app}"
SMTP_AUTH_PASS="${SMTP_AUTH_PASS:-}"

EXIM_USER="${EXIM_USER:-Debian-exim}"

SKIP_EXIM="${SKIP_EXIM:-0}"

# Logging setup
LOG_FILE="/var/log/exim4_bootstrap.log"
touch "${LOG_FILE}" && chmod 600 "${LOG_FILE}"
exec > >(tee -a "${LOG_FILE}") 2>&1 || true

# =============================================================================
# 1. LOCAL MACROS
# =============================================================================

step "Writing local macros"

cat >/etc/exim4/conf.d/main/00_local_macros <<EOF
primary_hostname = ${PRIMARY_HOSTNAME}
daemon_smtp_ports = 25 : 587
DKIM_SELECTOR = ${DKIM_SELECTOR}
# Cipher selection left to Exim/GnuTLS defaults: exim4-daemon-heavy links GnuTLS,
# which expects a priority string, not an OpenSSL cipher list.
acl_smtp_auth = acl_check_auth
CHECK_RCPT_LOCAL_ACL_FILE = /etc/exim4/acl_rcpt_local
# Debian's selection without retry_defer: the queue is looked at every minute (entrypoint.sh), and each look would
# otherwise write a "retry time not reached" line for every waiting mail.
MAIN_LOG_SELECTOR = +smtp_protocol_error +smtp_syntax_error +tls_certificate_verified +tls_peerdn -retry_defer
EOF

# Catch-all stays (Ray 2026-12-07), but mail from known spam senders is refused before it is
# accepted, so it is never forwarded to Gmail. Debian's check_rcpt ACL includes this file.
# Only real listing codes count: 127.255.255.x means the lookup was refused (e.g. a public
# resolver), and must never reject mail.
cat >/etc/exim4/acl_rcpt_local <<'EOF'
deny
  !authenticated = *
  !hosts = +relay_from_hosts
  dnslists = zen.spamhaus.org=127.0.0.2,127.0.0.3,127.0.0.4,127.0.0.9,127.0.0.10,127.0.0.11 : bl.spamcop.net=127.0.0.2
  message = Rejected: $sender_host_address is listed as a spam source at $dnslist_domain
EOF
# Junk sent in our own name: our domains send only through this server, signed in (their SPF records end in -all).
cat >>/etc/exim4/acl_rcpt_local <<EOF
deny
  !authenticated = *
  !hosts = +relay_from_hosts
  sender_domains = $(echo "${MAIL_DOMAINS}" | tr ' ' ':')
  message = Rejected: mail from \$sender_address_domain is only taken here after signing in
EOF
# Mail that proves its sender by neither SPF nor DKIM is refused at the door (queue item 542). Gmail asks the same of
# every sender (https://support.google.com/a/answer/81126), and each such mail we passed on counted against this
# server, so Gmail put off our own mail with it (4.7.28). The sender is told why. Not judged: bounces (no sender), a
# lookup that failed (temperror), and private addresses, which hide the real sender's address behind Docker's proxy.
rm -f /etc/exim4/acl_data_local
if exim -bV 2>/dev/null | grep -qw SPF; then
  cat >>/etc/exim4/acl_rcpt_local <<'EOF'
warn
  !authenticated = *
  spf = pass:temperror
  set acl_m_spf = ok
EOF
  cat >/etc/exim4/acl_data_local <<'EOF'
deny
  !authenticated = *
  !hosts = +relay_from_hosts : 10.0.0.0/8 : 172.16.0.0/12 : 192.168.0.0/16
  !senders = :
  condition = ${if and{{!eq{$acl_m_spf}{ok}}{!eq{$acl_m_dkim}{ok}}}}
  message = Rejected: this mail passes neither SPF nor DKIM, so we can't tell who sent it
EOF
  chmod 644 /etc/exim4/acl_data_local
  cat >>/etc/exim4/conf.d/main/00_local_macros <<'EOF'
CHECK_DATA_LOCAL_ACL_FILE = /etc/exim4/acl_data_local
acl_smtp_dkim = acl_check_dkim
EOF
  cat >/etc/exim4/conf.d/acl/35_exim4-config_dkim <<'EOF'
acl_check_dkim:
  warn
    dkim_status = pass
    set acl_m_dkim = ok
  accept
EOF
else
  echo "exim has no SPF: mail without SPF or DKIM is not refused"
  rm -f /etc/exim4/conf.d/acl/35_exim4-config_dkim
fi
# umask 077 above would leave it root-only; Exim (Debian-exim) must read it when validating the config.
chmod 644 /etc/exim4/acl_rcpt_local

done_ok

# =============================================================================
# 2. SET SYSTEM HOSTNAME
# =============================================================================

step "Setting system hostname"

# hostnamectl needs systemd/dbus, absent in a container; skip it there.
if command -v hostnamectl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  hostnamectl set-hostname "${PRIMARY_HOSTNAME}" || true
fi

if grep -q "^127\.0\.1\.1" /etc/hosts; then
  sed -i "s/^127\.0\.1\.1.*$/127\.0\.1\.1 ${PRIMARY_HOSTNAME}/" /etc/hosts
else
  echo "127.0.1.1 ${PRIMARY_HOSTNAME}" >>/etc/hosts
fi

echo "${PRIMARY_HOSTNAME}" >/etc/mailname

done_ok

# =============================================================================
# 3. TLS OPTIONS
# =============================================================================

step "Configuring TLS"

mkdir -p /etc/exim4/conf.d/main

# Verify TLS cert files exist
if [ ! -f "${TLS_CERT}" ]; then
  echo -e "${YELLOW}  TLS cert not found at ${TLS_CERT} - run certbot first${NC}"
  TLS_CERT_EXISTS=0
else
  TLS_CERT_EXISTS=1
fi

# In the hub-mail container /etc/letsencrypt is mounted read-only, so the group change below cannot
# run there. Copy the certificate and key into /etc/exim4/tls (a volume) for Exim to read instead.
# Each start (and so each restart after a renewal) copies them again.
CERTS_READONLY=0
if [ "${TLS_CERT_EXISTS}" = "1" ] && [ ! -w "$(dirname "$(readlink -f "${TLS_CERT}")")" ]; then
  CERTS_READONLY=1
  mkdir -p /etc/exim4/tls
  cp -L "${TLS_CERT}" /etc/exim4/tls/fullchain.pem
  cp -L "${TLS_KEY}" /etc/exim4/tls/privkey.pem
  chgrp "${EXIM_USER}" /etc/exim4/tls /etc/exim4/tls/fullchain.pem /etc/exim4/tls/privkey.pem
  chmod 750 /etc/exim4/tls
  chmod 644 /etc/exim4/tls/fullchain.pem
  chmod 640 /etc/exim4/tls/privkey.pem
  TLS_CERT=/etc/exim4/tls/fullchain.pem
  TLS_KEY=/etc/exim4/tls/privkey.pem
fi

# Per-domain certificates (SNI): a client that connects as mail.<domain> (e.g. Gmail "Send mail as"
# set to mail.juvo.app) gets that host's certificate instead of the primary one. Copied like above.
SNI_DIR=/etc/exim4/tls/sni
rm -rf "${SNI_DIR}"
mkdir -p "${SNI_DIR}"
for d in /etc/letsencrypt/live/mail.*; do
  [ -f "$d/fullchain.pem" ] && [ -f "$d/privkey.pem" ] || continue
  h=$(basename "$d")
  [ "$h" = "${PRIMARY_HOSTNAME}" ] && continue
  mkdir -p "${SNI_DIR}/$h"
  cp -L "$d/fullchain.pem" "$d/privkey.pem" "${SNI_DIR}/$h/"
  chgrp -R "${EXIM_USER}" "${SNI_DIR}/$h"
  chmod 750 "${SNI_DIR}/$h"
  chmod 640 "${SNI_DIR}/$h/fullchain.pem" "${SNI_DIR}/$h/privkey.pem"
done
chgrp "${EXIM_USER}" "${SNI_DIR}"
chmod 750 "${SNI_DIR}"

# Only advertise STARTTLS when the certificate actually exists; otherwise the
# handshake fails and AUTH (gated on tls_in_cipher) never becomes available.
if [ "${TLS_CERT_EXISTS}" = "1" ]; then
  cat >/etc/exim4/conf.d/main/01_tls_paths <<EOF
tls_certificate = \${if exists{${SNI_DIR}/\${sg{\${lc:\$tls_in_sni}}{[^a-z0-9.-]|[.][.]}{}}/fullchain.pem}{${SNI_DIR}/\${sg{\${lc:\$tls_in_sni}}{[^a-z0-9.-]|[.][.]}{}}/fullchain.pem}{${TLS_CERT}}}
tls_privatekey = \${if exists{${SNI_DIR}/\${sg{\${lc:\$tls_in_sni}}{[^a-z0-9.-]|[.][.]}{}}/privkey.pem}{${SNI_DIR}/\${sg{\${lc:\$tls_in_sni}}{[^a-z0-9.-]|[.][.]}{}}/privkey.pem}{${TLS_KEY}}}
tls_advertise_hosts = *
EOF
else
  : >/etc/exim4/conf.d/main/01_tls_paths
fi

sed -i 's/^tls_certificate = MAIN_TLS_CERT/#tls_certificate = MAIN_TLS_CERT/' /etc/exim4/conf.d/main/03_exim4-config_tlsoptions

done_ok

# =============================================================================
# 4. LETSENCRYPT PERMISSIONS
# =============================================================================

step "Fixing certificate permissions"

# Scope group ownership to the mail host's own certificate only (not every
# cert on the box), and guard against a fresh VPS where the dirs don't exist yet.
if [ "${CERTS_READONLY}" = "0" ] && [ -d "/etc/letsencrypt/live/${PRIMARY_HOSTNAME}" ]; then
  chgrp -R "${EXIM_USER}" \
    "/etc/letsencrypt/live/${PRIMARY_HOSTNAME}" \
    "/etc/letsencrypt/archive/${PRIMARY_HOSTNAME}"
  chmod 750 \
    "/etc/letsencrypt/live/${PRIMARY_HOSTNAME}" \
    "/etc/letsencrypt/archive/${PRIMARY_HOSTNAME}"
  # Ensure Exim can read the private key(s) it needs.
  chmod 640 "/etc/letsencrypt/archive/${PRIMARY_HOSTNAME}"/privkey*.pem 2>/dev/null || true
fi

done_ok

# =============================================================================
# 5. STARTTLS ACL
# =============================================================================

step "Configuring STARTTLS ACL"

cat >/etc/exim4/conf.d/main/01_starttls_acl <<'EOF'
acl_smtp_starttls = acl_check_starttls
EOF

cat >/etc/exim4/conf.d/acl/30_exim4-config_starttls <<'EOF'
acl_check_starttls:
  accept
EOF

done_ok

# =============================================================================
# 6. SMTP AUTH
# =============================================================================

step "Configuring SMTP AUTH"

cat >/etc/exim4/conf.d/auth/10_server_auth <<'EOF'
plain_server:
  driver = plaintext
  public_name = PLAIN
  server_prompts = :
  server_condition = ${if crypteq{$auth3}{${extract{1}{:}{${lookup{$auth2}lsearch{/etc/exim4/passwd}{$value}fail}}}}{yes}{no}}
  server_set_id = $auth2
  server_advertise_condition = ${if def:tls_in_cipher}

login_server:
  driver = plaintext
  public_name = LOGIN
  server_prompts = Username:: : Password::
  server_condition = ${if crypteq{$auth2}{${extract{1}{:}{${lookup{$auth1}lsearch{/etc/exim4/passwd}{$value}fail}}}}{yes}{no}}
  server_set_id = $auth1
  server_advertise_condition = ${if def:tls_in_cipher}
EOF

done_ok

# =============================================================================
# 7. SMTP AUTH PASSWORD FILE
# =============================================================================

step "Creating SMTP password file"

if [ -n "${SMTP_AUTH_PASS}" ]; then
  # Feed the plaintext via stdin so it never lands on the process argv (ps-visible).
  HASHED_PASS=$(printf '%s' "${SMTP_AUTH_PASS}" | openssl passwd -6 -stdin)
  # Update in place rather than truncate: /etc/exim4 is a persistent VOLUME, so a
  # re-run must not wipe any other accounts already present.
  touch /etc/exim4/passwd
  sed -i "\|^${SMTP_AUTH_USER}:|d" /etc/exim4/passwd
  printf '%s:%s\n' "${SMTP_AUTH_USER}" "${HASHED_PASS}" >>/etc/exim4/passwd
else
  echo -e "${YELLOW}  SMTP_AUTH_PASS unset - no SMTP account created; authenticated submission will not work${NC}"
fi

if [ -f /etc/exim4/passwd ]; then
  chown root:"${EXIM_USER}" /etc/exim4/passwd
  chmod 640 /etc/exim4/passwd
fi

done_ok

# =============================================================================
# 8. CHECK DEPENDENCIES
# =============================================================================

step "Checking system dependencies"

for cmd in curl dig nc; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    NEED_INSTALL=1
    break
  fi
done

if [ "${NEED_INSTALL:-0}" = "1" ]; then
  apt-get update && apt-get install -y curl dnsutils netcat-openbsd
  apt-get clean
fi

done_ok

# =============================================================================
# 9. RATE LIMITING FOR AUTH
# =============================================================================

step "Configuring rate limiting for auth"

cat >/etc/exim4/conf.d/acl/50_exim4-config_rate_limit <<'EOF'
# Rate limit authentication attempts from outside addresses only. The hub (and
# anything on a private Docker network) opens a new session per mail, so counting
# it would refuse its AUTH after 10 mails an hour. Tenant containers cannot reach
# this server at all (server agent's block_tenant_mail.sh).
acl_check_auth:
  accept
    hosts = 127.0.0.0/8 : 10.0.0.0/8 : 172.16.0.0/12 : 192.168.0.0/16
  deny
    ratelimit = 10 / 1h / strict / $sender_host_address
    log_message = AUTH rate limit exceeded
  accept
EOF

grep -q "hosts = 127.0.0.0/8 : 10.0.0.0/8 : 172.16.0.0/12 : 192.168.0.0/16" /etc/exim4/conf.d/acl/50_exim4-config_rate_limit ||
  fail "AUTH ratelimit must exempt private addresses (hub mail)"

done_ok

# =============================================================================
# 10. DKIM KEYS
# =============================================================================

step "Generating DKIM keys"

mkdir -p "${DKIM_BASE}"
# umask 077 above makes this folder root's alone, and Exim, which signs as ${EXIM_USER}, then can't reach the keys in it:
# it sends the mail unsigned and only notes it in its log (found by platform/mail/tests, queue item 542).
chown root:"${EXIM_USER}" "${DKIM_BASE}"
chmod 750 "${DKIM_BASE}"

for domain in ${MAIL_DOMAINS}; do
  DOMAIN_DIR="${DKIM_BASE}/${domain}"
  mkdir -p "${DOMAIN_DIR}"

  PRIVATE_KEY="${DOMAIN_DIR}/mail.private"
  PUBLIC_KEY="${DOMAIN_DIR}/mail.public"

  if [ ! -f "${PRIVATE_KEY}" ] || [ "${FORCE_REGEN_DKIM}" = "1" ]; then
    openssl genrsa -out "${PRIVATE_KEY}" 2048 >/dev/null 2>&1
    openssl rsa -in "${PRIVATE_KEY}" -pubout -out "${PUBLIC_KEY}" >/dev/null 2>&1
  fi

  PUBKEY=$(openssl rsa -in "${PRIVATE_KEY}" -pubout 2>/dev/null | grep -v "\-----" | tr -d '\n')

  cat >"${DOMAIN_DIR}/dns_record.txt" <<EOF
${DKIM_SELECTOR}._domainkey.${domain}. TXT "v=DKIM1; k=rsa; p=${PUBKEY}"
EOF

  chown -R "${EXIM_USER}" "${DOMAIN_DIR}"
  # Root owns the signing key; Exim only reads it (group-read).
  chown root:"${EXIM_USER}" "${PRIVATE_KEY}"
  chmod 640 "${PRIVATE_KEY}"
  chmod 644 "${PUBLIC_KEY}"
done

done_ok

# =============================================================================
# 11. DKIM LOOKUP FILE
# =============================================================================

step "Writing DKIM lookup file"

: >/etc/exim4/dkim_keys
for domain in ${MAIL_DOMAINS}; do
  echo "${domain}: ${DKIM_BASE}/${domain}/mail.private" >>/etc/exim4/dkim_keys
done

chown root:"${EXIM_USER}" /etc/exim4/dkim_keys
chmod 640 /etc/exim4/dkim_keys

done_ok

# =============================================================================
# 12. DKIM TRANSPORT
# =============================================================================

step "Creating DKIM transport"

cat >/etc/exim4/conf.d/transport/32_dkim_transport <<EOF
remote_smtp_dkim:
  driver = smtp
  dkim_domain = \${lookup{\$sender_address_domain}lsearch{/etc/exim4/dkim_keys}{\$sender_address_domain}{}}
  dkim_selector = DKIM_SELECTOR
  dkim_private_key = \${lookup{\$sender_address_domain}lsearch{/etc/exim4/dkim_keys}{\$value}{0}}
  dkim_canon = relaxed
  # Paces outbound (Ray 2026-12-15): Gmail defers with 4.7.28 when many messages go in one connection.
  max_rcpt = 1
  connection_max_messages = 5

# Mail that is only passed on (the catch-all) and bounces. A transport of its own, because Exim keeps the list of
# mails waiting for a host per transport: after each mail it delivers, it sends the others that wait there over the
# same connection. With one shared transport every sign-up code took waiting junk along to Gmail (queue item 542).
remote_smtp_forward:
  driver = smtp
  max_rcpt = 1
  connection_max_messages = 1
EOF

done_ok

# =============================================================================
# 13. ROUTER PATCH
# =============================================================================

step "Patching primary router"

ROUTER_FILE="/etc/exim4/conf.d/router/200_exim4-config_primary"

# Our own mail is what came in signed in, with a sender (the hub, or Ray's "Send mail as"); the rest is passed on.
# The file sits in a volume, so it may hold Debian's line or the one an earlier version wrote.
# shellcheck disable=SC2016 # Exim expansion, expanded by Exim not bash
OWN_OR_FORWARD='${if and{{def:authenticated_id}{def:sender_address}}{remote_smtp_dkim}{remote_smtp_forward}}'
sed -i -E 's/^(\s*)transport = remote_smtp(_dkim)?$/\1transport = '"${OWN_OR_FORWARD}"'/' "${ROUTER_FILE}"
grep -qF "transport = ${OWN_OR_FORWARD}" "${ROUTER_FILE}" || fail "router patch: own and forwarded mail not told apart"

done_ok

# =============================================================================
# 13b. RETRY TIMES
# =============================================================================

step "Configuring retry times"

# A sign-up or reset code works for 15 minutes, and Debian's rule tries again after 15 at the earliest, so a code put
# off once always came too late (queue item 542). Our own mail is tried again within 2 minutes, then every 3, then less
# often for four days as before. Mail that is only passed on is tried far less than before: 8,134 tries for 99
# delivered mails is itself what Gmail calls an unusual rate. The first rule that fits is used; Debian's stays last.
OWN_SENDERS="*@$(echo "${MAIL_DOMAINS}" | sed 's/ /:*@/g')"
cat >/etc/exim4/conf.d/retry/10_exim4-config_own_and_forwarded <<EOF
*  *  senders=${OWN_SENDERS}  F,3m,45s; F,24m,3m; F,2h,15m; G,16h,1h,1.5; F,4d,6h
*  *  F,6h,1h; G,2d,2h,1.5; F,4d,8h
EOF

done_ok

# =============================================================================
# 14. CATCHALL FORWARD
# =============================================================================

step "Configuring catchall forwarding"

DOMAIN_LIST=$(echo "${MAIL_DOMAINS}" | tr ' ' ':')

# Matches the live mail host: one router at 150, forwarding only addresses
# without a local mailbox. Drop the old 850 copy so a re-run never leaves two
# routers named catch_all_forward (Exim refuses that config). No no_verify:
# recipient verification at RCPT must see this router, or catch-all addresses
# are rejected as "Unrouteable address".
rm -f /etc/exim4/conf.d/router/850_exim4-config_catch_all_forward
# SRS (Sender Rewriting Scheme): forwarded mail keeps its outside sender (e.g. google.com),
# so Gmail sees our IP sending "as" that domain, SPF fails and the forward is marked as spam.
# With SRS the envelope sender of a forward is rewritten to one of our domains, and bounces to
# it are decoded back (srs_bounce). The secret is kept in /etc/exim4 (a volume), so old
# addresses keep decoding after upgrades. Only where this Exim has native SRS built in.
SRS_RETURN_PATH=""
SRS_BOUNCE_ROUTER=/etc/exim4/conf.d/router/140_exim4-config_srs_bounce
if exim -bV 2>/dev/null | grep -qw SRS; then
  if [ ! -s /etc/exim4/srs_secret ]; then
    openssl rand -hex 24 >/etc/exim4/srs_secret
  fi
  chown root:"${EXIM_USER}" /etc/exim4/srs_secret
  chmod 640 /etc/exim4/srs_secret
  # shellcheck disable=SC2016 # Exim expansion, expanded by Exim not bash
  SRS_SECRET_EXPR='${readfile{/etc/exim4/srs_secret}{}}'
  # return_path is a transport option; on a redirect router the SRS sender goes in errors_to (Exim spec, SRS).
  SRS_RETURN_PATH="  errors_to = \${if def:return_path {\${srs_encode {${SRS_SECRET_EXPR}} {\$return_path} {\$original_domain}}}}"
  cat >"${SRS_BOUNCE_ROUTER}" <<EOF
srs_bounce:
  driver = redirect
  senders = :
  domains = +local_domains
  condition = \${if inbound_srs {\$local_part} {${SRS_SECRET_EXPR}}}
  data = \$srs_recipient
EOF
else
  echo "exim has no native SRS: forwards keep the original sender"
  [ -f "${SRS_BOUNCE_ROUTER}" ] && mv -f "${SRS_BOUNCE_ROUTER}" /tmp/
fi

cat >/etc/exim4/conf.d/router/150_exim4-config_catch_all_forward <<EOF
catch_all_forward:
  driver = redirect
  domains = ${DOMAIN_LIST}
  condition = \${if !exists{/var/mail/\${local_part}}}
  data = ${FORWARD_TO}
${SRS_RETURN_PATH}
EOF

done_ok

# =============================================================================
# 15. POSTMASTER/ABUSE ALIASES
# =============================================================================

step "Creating postmaster/abuse aliases"

cat >/etc/exim4/conf.d/router/860_postmaster_abuse <<EOF
postmaster_alias:
  driver = redirect
  local_parts = postmaster
  domains = +local_domains
  data = ${FORWARD_TO}
${SRS_RETURN_PATH}
  file_transport = address_file

abuse_alias:
  driver = redirect
  local_parts = abuse
  domains = +local_domains
  data = ${FORWARD_TO}
${SRS_RETURN_PATH}
EOF

done_ok

# =============================================================================
# 16. UPDATE-EXIM4.CONF.CONF
# =============================================================================

step "Updating update-exim4.conf.conf"

OTHER_HOSTNAMES=$(echo "${MAIL_DOMAINS}" | tr ' ' ':')
OTHER_HOSTNAMES="${PRIMARY_HOSTNAME}:${OTHER_HOSTNAMES}"

cat >/etc/exim4/update-exim4.conf.conf <<EOF
dc_eximconfig_configtype='internet'
dc_other_hostnames='${OTHER_HOSTNAMES}'
dc_local_interfaces='0.0.0.0 ; ::0'
dc_readhost=''
dc_relay_domains=''
dc_minimaldns='false'
dc_relay_nets=''
dc_smarthost=''
CFILEMODE='644'
dc_use_split_config='true'
dc_hide_mailname=''
dc_mailname_in_oh='true'
dc_localdelivery='mail_spool'
EOF

done_ok

# =============================================================================
# 17. REBUILD AND VALIDATE
# =============================================================================

step "Rebuilding and validating Exim configuration"

update-exim4.conf || fail "update-exim4.conf failed"
exim -bV >/dev/null 2>&1 || fail "exim -bV failed"
exim -C /var/lib/exim4/config.autogenerated -bV >/dev/null 2>&1 || fail "exim autogenerated config validation failed"
exim -bP primary_hostname | grep -q "${PRIMARY_HOSTNAME}" || fail "primary_hostname validation failed"
exim -bP authenticators | grep -q "plain_server" || fail "authenticators validation failed"

done_ok

# =============================================================================
# 18. CHECK REVERSE DNS
# =============================================================================

step "Checking reverse DNS"

PUBLIC_IP=$(curl -fsS --max-time 10 https://api.ipify.org 2>/dev/null || echo "")
if ! echo "${PUBLIC_IP}" | grep -qE '^[0-9]{1,3}(\.[0-9]{1,3}){3}$'; then
  echo -e "${YELLOW}  Could not determine a valid public IP (got '${PUBLIC_IP}')${NC}"
  PUBLIC_IP=""
fi
PTR_RECORD=""
if [ -n "${PUBLIC_IP}" ]; then
  PTR_RECORD=$(dig +short -x "${PUBLIC_IP}" 2>/dev/null | sed 's/\.$//' | tr -d '\n' || true)
fi

if [ "${PTR_RECORD}" = "${PRIMARY_HOSTNAME}" ]; then
  echo -e "${GREEN}✓ PTR: ${PTR_RECORD}${NC}"
  PTR_STATUS="${GREEN}✓ OK${NC}"
else
  echo -e "${YELLOW}⚠ PTR mismatch: expected ${PRIMARY_HOSTNAME}, got '${PTR_RECORD}'${NC}"
  echo -e "${YELLOW}  Set PTR record in VPS provider control panel${NC}"
  PTR_STATUS="${RED}✗ MISMATCH${NC}"
fi

done_ok

# =============================================================================
# 19. CHECK PORT 25
# =============================================================================

step "Checking port 25 connectivity"

if timeout 10 bash -c "echo QUIT | nc -w 5 gmail-smtp-in.l.google.com 25" 2>/dev/null | grep -q "220"; then
  echo -e "${GREEN}✓ Port 25 reachable${NC}"
  PORT25_STATUS="${GREEN}✓ OK${NC}"
else
  echo -e "${YELLOW}⚠ Port 25 may be blocked (common on OVH, requires support ticket)${NC}"
  PORT25_STATUS="${RED}✗ BLOCKED?${NC}"
fi

done_ok

# =============================================================================
# 20. FAIL2BAN SETUP
# =============================================================================

# hub-mail (a container, no init) sets SKIP_FAIL2BAN=1: there Exim's own AUTH ratelimit
# (acl_check_auth: 10 attempts an hour per address) limits password guessing.
if [ "${SKIP_FAIL2BAN:-0}" = "1" ]; then
  echo -e "${BLUE}  - SKIP_FAIL2BAN=1, Exim AUTH ratelimit only${NC}"
else
  step "Installing Fail2ban for Exim"

  if command -v apt-get >/dev/null 2>&1; then
    command -v fail2ban-server >/dev/null 2>&1 || { apt-get update && apt-get install -y fail2ban; }
    apt-get clean
  fi

  cat >/etc/fail2ban/jail.d/exim4.conf <<'EOF'
[exim4-auth]
enabled = true
port = smtp,587
filter = exim4-rokct
logpath = /var/log/exim4/mainlog
maxretry = 5
bantime = 86400
findtime = 3600
ignoreip = 127.0.0.1/8 ::1
EOF

  # Ship as a distinct filter that EXTENDS the distro's exim filter rather than
  # overwriting the package-managed /etc/fail2ban/filter.d/exim.conf.
  cat >/etc/fail2ban/filter.d/exim4-rokct.conf <<'EOF'
[INCLUDES]
before = exim.conf

[Definition]
failregex = %(known/failregex)s
            authenticator failed for .*\[<HOST>\]
ignoreregex =
EOF

  if command -v systemctl >/dev/null 2>&1; then
    systemctl restart fail2ban || true
  fi

  done_ok
fi

# =============================================================================
# 21. START EXIM
# =============================================================================

if [ "${SKIP_EXIM}" = "1" ]; then
  echo -e "${BLUE}  - SKIP_EXIM=1, skipping restart${NC}"
else
  step "Restarting Exim"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl restart exim4 || fail "systemctl restart exim4 failed"
  else
    service exim4 restart || fail "service exim4 restart failed"
  fi
  done_ok
fi

# =============================================================================
# 22. PRINT DNS RECORDS
# =============================================================================

echo ""
echo -e "${GREEN}=== DNS RECORDS TO CONFIGURE ===${NC}"

for domain in ${MAIL_DOMAINS}; do
  if [ -f "${DKIM_BASE}/${domain}/dns_record.txt" ]; then
    echo -e "${BLUE}${domain}:${NC}"
    cat "${DKIM_BASE}/${domain}/dns_record.txt"
    echo ""
  fi
done

# SPF/DMARC are evaluated against the sending (envelope-from / From) domain,
# not the mail host, so emit a record per configured MAIL_DOMAIN.
echo -e "${BLUE}SPF (one per sending domain):${NC}"
for domain in ${MAIL_DOMAINS}; do
  if [ -n "${PUBLIC_IP}" ]; then
    echo -e "  ${domain}. TXT \"v=spf1 a mx ip4:${PUBLIC_IP} ~all\""
  else
    echo -e "  ${domain}. TXT \"v=spf1 a mx ~all\""
  fi
done
echo ""

echo -e "${BLUE}DMARC (one per sending domain):${NC}"
for domain in ${MAIL_DOMAINS}; do
  echo -e "  _dmarc.${domain}. TXT \"v=DMARC1; p=quarantine; rua=mailto:${FORWARD_TO}; fo=1\""
done
echo ""

# =============================================================================
# 23. SUMMARY
# =============================================================================

echo ""
echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}   CONFIGURATION SUMMARY${NC}"
echo -e "${GREEN}========================================${NC}"
if [ "$(hostname -f 2>/dev/null || hostname)" = "${PRIMARY_HOSTNAME}" ]; then
  echo -e "  Hostname:    ${GREEN}✓ ${PRIMARY_HOSTNAME}${NC}"
else
  echo -e "  Hostname:    ${RED}✗ MISMATCH${NC}"
fi
echo -e "  PTR Record:  ${PTR_STATUS}"
if [ "${TLS_CERT_EXISTS}" = "1" ]; then
  echo -e "  TLS Cert:    ${GREEN}✓ ${TLS_CERT}${NC}"
else
  echo -e "  TLS Cert:    ${YELLOW}✗ NOT FOUND${NC}"
fi
echo -e "  DKIM Keys:   ${GREEN}✓ Generated${NC}"
echo -e "  Port 25:     ${PORT25_STATUS}"
echo -e "${GREEN}========================================${NC}"

echo -e "${GREEN}Configuration Complete.${NC}"
