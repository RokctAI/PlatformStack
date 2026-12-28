#!/usr/bin/env python3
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
"""Read-only: what each container on this server uses (.github/workflows/server-usage-look.yml).

Prints our own service names, as in the compose files of this public repo, and numbers. Nothing else by name.
"""

import json
import os
import re
import subprocess
import time

READINGS, GAP = 6, 15
MB = 1024 * 1024
OURS = re.compile(
    r"^(site-(supacharge|juvo-platforms|hosting|telephony|sticks|polaris|southriver|rokctai)|db|postgres|redis|app|ocr"
    r"|app-worker|app-scheduler|ingress|hub-cert|hub-mail|juvo-shell|sticks-engine|search|model-gateway|audit-log-shipper"
    r"|(pulsar-hub|sticks-engine|control-db|control-redis|postgres|hub|sticks-engine-db)(-data)?|control-[a-z0-9-]+)$"
)
HOST_WORDS = re.compile(r"^(node|postgres|python3?|java|redis-server|nginx|exim4|firecracker|dockerd|containerd|next-server.*)$")


def out(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def pairs(text):
    return {p[0].rstrip(":"): int(p[1]) for p in (line.split() for line in text.splitlines()) if len(p) > 1 and p[1].isdigit()}


def num(text):
    return int(text) if text.strip().isdigit() else None


def host_cpu():
    v = [int(x) for x in read("/proc/stat").split("\n")[0].split()[1:9]]
    return sum(v), v[3] + v[4], v[7]


def containers():
    ids = out("docker", "ps", "-q", "--no-trunc").split()
    found, others = [], 0
    for c in json.loads(out("docker", "inspect", *ids) or "[]"):
        labels = c["Config"].get("Labels") or {}
        name = labels.get("com.docker.compose.service", "")
        if not OURS.match(name):
            others += 1
            name = f"other-{others}"
        m = re.search(r"^0::(.+)$", read(f"/proc/{c['State']['Pid']}/cgroup"), re.M)
        if not m:
            print(f"{name}: no counters to read")
            continue
        found.append({
            "name": name, "cg": "/sys/fs/cgroup" + m[1], "limit": c["HostConfig"]["Memory"], "image": c["Image"],
            "restarts": c["RestartCount"], "oom": c["State"]["OOMKilled"], "since": c["State"]["StartedAt"][:16],
            "id": c["Id"], "mem": [], "cpu": [], "pid": c["State"]["Pid"],
        })
    return found


def usage(c):
    stat = pairs(read(c["cg"] + "/memory.stat"))
    now = num(read(c["cg"] + "/memory.current")) or 0
    return (max(0, now - stat.get("inactive_file", 0)), stat.get("anon", 0),
            pairs(read(c["cg"] + "/cpu.stat")).get("usage_usec", 0))


def net(c):
    rx = tx = 0
    for line in read(f"/proc/{c['pid']}/net/dev").splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip() != "lo":
            v = rest.split()
            rx, tx = rx + int(v[0]), tx + int(v[8])
    return rx, tx


def main():
    cores = os.cpu_count()
    cs = containers()
    start, t0 = host_cpu(), time.time()
    for c in cs:
        c["u0"], c["n0"] = usage(c)[2], net(c)
    print(f"cores {cores}; containers {len(cs)}")
    last = start
    for i in range(READINGS):
        time.sleep(GAP)
        m = pairs(read("/proc/meminfo"))
        h = host_cpu()
        busy = 100 * (1 - (h[1] - last[1]) / max(1, h[0] - last[0]))
        last = h
        print(f"reading {i + 1} {time.strftime('%H:%M:%S', time.gmtime())}Z: memory total {m['MemTotal'] // 1024} MB, "
              f"available {m['MemAvailable'] // 1024} MB, swap used {(m['SwapTotal'] - m['SwapFree']) // 1024} of "
              f"{m['SwapTotal'] // 1024} MB, processor busy {busy:.0f}%, load {read('/proc/loadavg')[:14]}")
        for c in cs:
            c["mem"].append(usage(c))
    took = time.time() - t0
    h = host_cpu()
    print(f"stolen by the host machine: {100 * (h[2] - start[2]) / max(1, h[0] - start[0]):.1f}%")
    for what in ("memory", "cpu", "io"):
        print(f"waiting for {what}: " + (read(f"/proc/pressure/{what}").split("\n")[0] or "not known"))

    sizes = {}
    for line in out("docker", "ps", "-s", "--no-trunc", "--format", "{{.ID}}\t{{.Size}}").splitlines():
        k, _, v = line.partition("\t")
        sizes[k] = v
    print("\nservice | memory now avg MB | highest reading MB | own data MB | peak since start MB | limit MB | swap MB | "
          "processor % of one core, now | since start | network in/out MB while looking | since start | processes | "
          "restarts | stopped for memory | hit own limit | running since (UTC) | disk: own (with image)")
    total = 0
    for c in sorted(cs, key=lambda c: -sum(x[0] for x in c["mem"])):
        now = [x[0] / MB for x in c["mem"]]
        total += sum(now) / len(now)
        up = time.time() - time.mktime(time.strptime(c["since"], "%Y-%m-%dT%H:%M")) + time.timezone
        n = net(c)
        ev = pairs(read(c["cg"] + "/memory.events"))
        peak = num(read(c["cg"] + "/memory.peak"))
        print(" | ".join(str(x) for x in (
            c["name"], round(sum(now) / len(now)), round(max(now)), round(c["mem"][-1][1] / MB),
            round(peak / MB) if peak else "?", c["limit"] // MB or "none",
            round((num(read(c["cg"] + "/memory.swap.current")) or 0) / MB),
            f"{(c['mem'][-1][2] - c['u0']) / took / 10000:.1f}", f"{c['mem'][-1][2] / max(1, up) / 10000:.1f}",
            f"{(n[0] - c['n0'][0]) / MB:.1f}/{(n[1] - c['n0'][1]) / MB:.1f}", f"{n[0] / MB:.0f}/{n[1] / MB:.0f}",
            (num(read(c["cg"] + "/pids.current")) or 0), c["restarts"], c["oom"],
            f"{ev.get('max', 0)} times, killed {ev.get('oom_kill', 0)}", c["since"], sizes.get(c["id"], "?"))))
    print(f"all containers together: {total:.0f} MB")

    print("\nbiggest programs outside containers, MB")
    ps = [line.split(None, 2) for line in out("ps", "-eo", "rss=,cgroup=,comm=").splitlines()]
    host = {}
    for p in ps:
        if len(p) == 3 and not re.search(r"docker[-/]", p[1]):
            k = p[2] if HOST_WORDS.match(p[2]) else "everything else"
            host[k] = host.get(k, 0) + int(p[0]) / 1024
    for k, v in sorted(host.items(), key=lambda kv: -kv[1]):
        print(f"{k}: {v:.0f}")

    st = os.statvfs("/")
    print(f"\ndisk: {(st.f_blocks - st.f_bfree) * st.f_frsize / 1e9:.1f} GB used of {st.f_blocks * st.f_frsize / 1e9:.1f} GB")
    print(out("docker", "system", "df", "--format", "{{.Type}}: {{.TotalCount}}, {{.Size}}, not in use {{.Reclaimable}}"))
    part = out("docker", "system", "df", "-v").partition("VOLUME NAME")[2].partition("Build cache")[0]
    n = 0
    for line in part.splitlines()[1:]:
        p = line.split()
        if len(p) == 3:
            short = p[0].split("_")[-1]
            if not OURS.match(short):
                n += 1
                short = f"other volume {n}"
            print(f"{short}: {p[2]}")

    kills = re.findall(r"Killed process \d+ \(([^)]*)\)", out("journalctl", "-k", "--since", "-14 days", "--no-pager", "-o", "cat"))
    print(f"\nstopped by the kernel for memory in 14 days: {len(kills)}"
          + "".join(f"; {k if HOST_WORDS.match(k) else 'other'} {kills.count(k)}" for k in sorted(set(kills))))


main()
