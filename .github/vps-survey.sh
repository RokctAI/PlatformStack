echo "== containers =="; sudo docker ps --format '{{.Names}} {{.Image}} {{.CreatedAt}}' | head -20
echo "== hub pulsar has /sticks/directors? =="
for c in $(sudo docker ps --format '{{.Names}}' | grep -iE 'hub|pulsar|app' ); do echo "$c: $(sudo docker exec $c sh -c 'grep -rl "sticks/directors" / --include=engine_socket.py 2>/dev/null | head -1')"; done
echo "== recent directors logs =="; sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "-4h" -o cat --no-pager | grep -i "directors" | cut -c1-200 | tail -5
