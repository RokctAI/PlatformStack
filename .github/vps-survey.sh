#!/usr/bin/env bash
C='n=0; for f in $(grep -rl "^KEY: https.*usesticks.com" /var/cache/nginx/sites 2>/dev/null); do rm -f "$f"; n=$((n+1)); done; echo removed=$n'
sudo docker exec rokct-ingress sh -c "$C"
sleep 2
for u in / /blog; do curl -s -o /dev/null -w "$u %{http_code}\n" https://usesticks.com$u; done
sudo docker inspect platform-site-sticks-1 --format '{{.Config.Image}} {{.Created}}'
