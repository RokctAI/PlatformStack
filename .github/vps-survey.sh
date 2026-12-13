echo "== tool errors for run =="
sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "2026-12-13 03:30" --until "2026-12-13 04:20" -o cat --no-pager \
 | grep -E 'tool.outcome=error|run.finished|run.failed|model' | grep -v http.request | sed -E 's/.*(tool=[a-z_]+).*(tool.error=.*)/\1 \2/; s/.*(run\.[a-z_]+ ).*(run.outcome=[^ ]*).*/\1\2/' | cut -c1-500 | tail -60
