# syntax=docker/dockerfile:1.7
# Copyright (c) 2026 ROKCT INTELLIGENCE (PTY) LTD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, version 3.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

# Pulsar-engine image: the Pulsar framework (RokctAI/core pulsar/) and the SDK packages (<repo>/<pkg>/pulsar) on
# Python, nothing else. No bench, no Frappe, no node, no nginx: a site is a Postgres database made by
# `python -m pulsar.ignition new-site --engine pulsar`, served by `serve --engine pulsar`.
#
# The build context is a staged folder (platform/scripts/build_ecosystem.sh makes it):
#   framework/          RokctAI/core pulsar/ (the pulsar package, services/), no tests
#   sdk/<repo>/<pkg>/pulsar   every SDK package of every repo, no tests
#   plugins/plugins/<id>/pulsar   every RokctAI/plugins plugin (PULSAR_PLUGINS_ROOT), no tests
#
#   platform/scripts/build_ecosystem.sh                # builds every image
#
# Targets (also pulsar-supacharge, pulsar-tenant-composed, pulsar-drone below): pulsar-hub (PULSAR_ROLE=hub: makes its control site on first start) and pulsar-tenant (PULSAR_ROLE=tenant:
# a tenant docker; the server agent adds sites to it with create_site engine "pulsar").

# Sticks engine (Rakazo): only the shared engine docker carries it, one per server (Ray 2026-12-07: "All Dockers
# including tenants will stop bundling them"). CI passes the built `engine` target of RokctAI/sticks-server (pinned)
# as the named context `sticks-engine`; without it this empty stage stands in.
FROM busybox:1.37 AS sticks-engine
RUN mkdir -p /opt/sticks

FROM python:3.13-slim AS pulsar-base
# The upgrade test refuses any hub/tenant image without this label (a bench image never has it).
LABEL rokct.engine=pulsar
# Every recorded error names the version and core commit it ran (pulsar.error_capture); CI passes both.
ARG PULSAR_VERSION=""
ARG PULSAR_COMMIT=""
ENV PULSAR_VERSION=${PULSAR_VERSION} PULSAR_COMMIT=${PULSAR_COMMIT}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PULSAR_HOME=/opt/pulsar IGNITION_ROOT=/srv/pulsar PULSAR_SDK_ROOT=/opt/pulsar/sdk PULSAR_PLUGINS_ROOT=/opt/pulsar/plugins \
    PYTHONPATH=/opt/pulsar/framework
# Fixed ids: the shared Sticks engine hands its secrets folder to group 999 (sticks-engine-entrypoint.sh HUB_GID).
RUN groupadd --system --gid 999 pulsar && useradd --system --uid 999 --gid 999 --home-dir /srv/pulsar --shell /usr/sbin/nologin pulsar
# sdk-requirements.txt: what the SDKs ask for, put together by build_ecosystem.sh
COPY framework/pulsar/requirements.txt framework/pulsar/requirements-extras.txt sdk-requirements.tx[t] /tmp/req/
# wheels/ is empty unless the build script was given PULSAR_WHEELS (an offline or air-gapped build)
COPY wheels/ /tmp/wheels/
RUN if ls /tmp/wheels/*.whl >/dev/null 2>&1; then src="--no-index --find-links /tmp/wheels"; else src=""; fi; \
    if [ -f /tmp/req/sdk-requirements.txt ]; then more="-r /tmp/req/sdk-requirements.txt"; else more=""; fi; \
    pip install -q --no-cache-dir $src -r /tmp/req/requirements.txt -r /tmp/req/requirements-extras.txt $more && rm -rf /tmp/req /tmp/wheels
COPY --chown=root:root framework/ /opt/pulsar/framework/
COPY --chown=root:root sdk/ /opt/pulsar/sdk/
COPY --chown=root:root plugins/ /opt/pulsar/plugins/
# what each update brings people, as the apps show it (core pulsar/server_whats_new.py)
COPY --chown=root:root whats_new.json /opt/pulsar/whats_new.json
ENV PULSAR_WHATS_NEW_FILE=/opt/pulsar/whats_new.json
COPY --chmod=0755 entrypoint.sh /usr/local/bin/pulsar-entrypoint
RUN mkdir -p /srv/pulsar && chown pulsar:pulsar /srv/pulsar \
    && python -c "import pulsar.ignition.cli, pulsar.http_api" \
    && if [ -d /home/frappe/frappe-bench ] || command -v bench >/dev/null 2>&1 || python -c "import frappe" 2>/dev/null; then \
         echo "image carries Frappe/bench: refusing" >&2; exit 1; fi
# The container starts as root only so the entrypoint can hand /srv/pulsar to pulsar (a volume made by an older
# image is root-owned), then runs every Pulsar process as pulsar (setpriv in pulsar-entrypoint). Nothing runs as root after that.
# hadolint ignore=DL3002
USER root
WORKDIR /srv/pulsar
VOLUME ["/srv/pulsar"]
EXPOSE 8000
# Asked by the site's own name when there is one: on the one site for every business (PULSAR_MULTI_TENANT) 127.0.0.1 is
# nobody's address and answers 404, which would mark a good hub unhealthy.
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD ["python", "-c", "import os,sys,urllib.request as u; h=os.environ.get('PULSAR_SITE'); sys.exit(0 if u.urlopen(u.Request('http://127.0.0.1:8000/api/method/ping', headers={'Host': h} if h else {}), timeout=4).status == 200 else 1)"]
ENTRYPOINT ["pulsar-entrypoint"]
CMD ["serve"]

FROM pulsar-base AS pulsar-hub
ENV PULSAR_ROLE=hub
# No Sticks engine here: the server's shared engine docker (target sticks-engine-docker) serves the hub too.
# Headless Chromium prints the PDFs of the print path (pulsar/print_pdf.py, Ray 29 Nov). Hub only.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
ENV PULSAR_CHROMIUM=/usr/bin/chromium

# Tenant dockers carry Pulsar only; the server's shared Sticks engine docker serves their Sticks. Postgres stays outside.
FROM pulsar-base AS pulsar-tenant-base
# no Frappe in any tenant image either (the hub image is checked in pulsar-base; the upgrade test checks again)
RUN if [ -d /home/frappe/frappe-bench ] || command -v bench >/dev/null 2>&1 || python -c "import frappe" 2>/dev/null; then \
      echo "tenant image carries Frappe/bench: refusing" >&2; exit 1; fi
# The shared engine calls this docker's Pulsar on the docker network (core engine_socket STICKS_PULSAR_LISTEN).
EXPOSE 8001

FROM pulsar-tenant-base AS pulsar-tenant
ENV PULSAR_ROLE=tenant

# Supacharge tenant docker: product recorded for the hub. (lms has no Pulsar port yet.)
FROM pulsar-tenant-base AS pulsar-supacharge
ENV PULSAR_ROLE=tenant PULSAR_PRODUCT=supacharge

# Per-product tenant (build.yml docker-composed, workflow_dispatch composed-product=<name>).
FROM pulsar-tenant-base AS pulsar-tenant-composed
ARG PULSAR_PRODUCT=rokctapp
ENV PULSAR_ROLE=tenant PULSAR_PRODUCT=${PULSAR_PRODUCT}

# Drone brain (platform/docker-compose.iot.yml, image drone-brain): a single-site tenant on a low-RAM edge device.
FROM pulsar-base AS pulsar-drone
ENV PULSAR_ROLE=tenant PULSAR_PRODUCT=drone

# Stick job microVMs (Ray 2026-12-12: tenant Sticks' code and file jobs each run in a throwaway Firecracker VM; sticks-server
# sandbox/microvm.ts). The guest root is a small Debian with the same Stick tools as the engine image and NO package
# managers' network: the VM has no network device, so heavy installs (Android SDK, Docker, torch, model weights, DB
# servers, ...) cannot happen there. It is read-only and shared by every VM; each job gets its own job drive.
FROM debian:bookworm-slim AS sticks-vm-rootfs
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends \
      bash ca-certificates coreutils curl file git jq poppler-utils procps python3 python3-openpyxl python3-pip ripgrep sqlite3 unzip util-linux \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man \
    && useradd -l -u 1000 -M -d /mnt/job/work stick \
    && mkdir -p /mnt/job /proc /sys /dev /tmp
COPY --chmod=0755 sticks-init /sbin/sticks-init

FROM debian:bookworm-slim AS sticks-vm
ARG FIRECRACKER_VERSION=v1.10.1
ARG VM_KERNEL_URL=https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci/v1.10/x86_64/vmlinux-6.1.102
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl e2fsprogs && rm -rf /var/lib/apt/lists/*
COPY --from=sticks-vm-rootfs / /rootfs
# The guest has no DNS: names are resolved by the per-job proxy (HTTPS_PROXY). Point the resolver at a closed local
# port with a 1 s, 1 try limit, so a direct lookup (getent, ping, dig) fails at once instead of hanging the job.
RUN printf 'nameserver 127.0.0.1\noptions timeout:1 attempts:1\n' > /rootfs/etc/resolv.conf \
    && printf '127.0.0.1 localhost\n' > /rootfs/etc/hosts \
    && mkdir -p /opt/sticks-vm \
    && curl -fsSL "https://github.com/firecracker-microvm/firecracker/releases/download/${FIRECRACKER_VERSION}/firecracker-${FIRECRACKER_VERSION}-x86_64.tgz" \
       | tar -xz -C /tmp \
    && install -m 0755 "/tmp/release-${FIRECRACKER_VERSION}-x86_64/firecracker-${FIRECRACKER_VERSION}-x86_64" /opt/sticks-vm/firecracker \
    && curl -fsSL -o /opt/sticks-vm/vmlinux "$VM_KERNEL_URL" \
    && mkfs.ext4 -q -d /rootfs -L sticks-vm /opt/sticks-vm/rootfs.ext4 1G \
    && { e2fsck -fy /opt/sticks-vm/rootfs.ext4 >/dev/null || [ $? -le 1 ]; } \
    && resize2fs -M /opt/sticks-vm/rootfs.ext4 \
    && rm -rf /rootfs /tmp/release-*

# The shared Sticks engine docker, one per server (Ray 2026-12-07: "Let platformstack now build sticks docker
# seperately"). One engine serves every tenant on the server as its own organization; Pulsar dockers point their
# sites' /sticks-engine/ at it. Postgres stays outside (STICKS_DB_*). No other image carries the engine.
FROM node:24-bookworm-slim AS sticks-engine-docker
# The Stick computer tools (sticks-server docker/Dockerfile base stage, no browser yet). No sandbox user is created:
# the helper runs as root and each Stick's commands run under a uid of their own (sticks-server sandbox/uids.ts).
# iptables carries the rules that keep Stick commands off the private networks.
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client \
      bash ca-certificates curl e2fsprogs file git iproute2 iptables jq poppler-utils procps python3 python3-openpyxl ripgrep sqlite3 unzip \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /data && chown node:node /data \
    && groupadd -f -g 990 kvm && useradd -l -u 199999 -g kvm -M -s /usr/sbin/nologin sticksvm
COPY --from=sticks-engine --chown=root:root /opt/sticks /opt/sticks
COPY --from=sticks-vm --chown=root:root /opt/sticks-vm /opt/sticks-vm
COPY --chmod=0755 sticks-engine-entrypoint.sh /usr/local/bin/sticks-engine-entrypoint
ENV STICKS_ENGINE=/opt/sticks/build/up/apps/sticks-engine/dist/sticks-engine.mjs API_PORT=3100 STICKS_DATA=/data
# Starts as root to launch the sandbox helper; the entrypoint then runs the engine as node.
VOLUME ["/data"]
EXPOSE 3100
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:'+(process.env.API_PORT||3100)+'/health').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
ENTRYPOINT ["sticks-engine-entrypoint"]
