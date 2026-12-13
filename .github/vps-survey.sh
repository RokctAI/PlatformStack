for c in platform-app-50 platform-app-worker-1; do echo "== $c =="; sudo docker logs --since 2h $c 2>&1 | grep -A25 "stick directors failed" | grep -vi "token\|secret\|password" | head -40; done
echo "== engine later =="; sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "-50min" -o cat --no-pager | grep -i "directors" | cut -c1-200 | tail -5
