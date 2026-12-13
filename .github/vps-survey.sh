echo "== engine logs 04:05-04:20 UTC (errors/warn/ask/answer) =="
sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "2026-12-13 04:05" --until "2026-12-13 04:20" -o cat --no-pager 2>/dev/null \
 | grep -iE 'error|warn|fail|answer|ask|resume|choice|refus|invalid|denied|empty' \
 | sed -E 's/(sk-[A-Za-z0-9_-]+|Bearer [A-Za-z0-9._-]+|"(token|key|secret|password|authorization)"[^,}]*)/<REDACTED>/Ig' \
 | cut -c1-600 | tail -150
echo "== line count in window =="
sudo journalctl CONTAINER_NAME=rokct-sticks-engine --since "2026-12-13 04:05" --until "2026-12-13 04:20" -o cat --no-pager | wc -l
