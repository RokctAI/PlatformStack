echo "== engine directors since deploy =="; sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "2026-12-13 08:40" -o cat --no-pager | grep -i "directors" | cut -c1-200 | tail -8
for c in platform-app-50; do echo "== $c directors errors =="; sudo docker logs --since 30m $c 2>&1 | grep -iB2 -A20 "directors" | grep -vi "token\|secret\|password" | head -40; done
