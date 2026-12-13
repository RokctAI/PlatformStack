echo "== engine pass ran since deploy? =="; sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "2026-12-13 08:40" -o cat --no-pager | grep -ciE "stick account|boot pass|ensure"
echo "== Market watch directors (count, domains only) =="
sudo docker exec platform-app-50 sh -c 'cd /opt/pulsar/framework && grep -rn "directors" pulsar/engine_socket.py | head -2' 2>&1 | head -3
sudo docker exec platform-app-50 sh -lc 'ls /opt/pulsar/framework/pulsar | grep -c . ; which python3' 2>&1 | head
