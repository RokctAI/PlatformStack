#!/usr/bin/env bash
# Archive sweep survey (read-only, temporary; removed before the sweep PR merges).
# Lists what the VPS holds outside the system folders and how old it is, so the year-old sweep can be sized.
# Changes nothing: only df, du, find, stat and docker inspect/ls. Every line goes through redact().
set +e
export LC_ALL=C
D="sudo docker"
LOW="nice -n 19 ionice -c3 timeout 300"
redact() {
  sed -E \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/<addr>/g' \
    -e 's/((pass(word)?|secret|token|key)[=:])[^ ]+/\1***/Ig' \
    -e 's/[A-Za-z0-9_+\/=-]{40,}/<long>/g' \
    -e 's/\b([0-9]{1,3}\.){3}[0-9]{1,3}\b/<ip>/g'
}
main() {
echo "== archive survey $(date -u +%FT%TZ) =="
echo "-- host age: root filesystem created, uptime"
sudo tune2fs -l "$(findmnt -no SOURCE /)" 2>/dev/null | grep -i 'created' ; uptime -s
ls -ld --time-style=+%F /etc/hostname /root /var/lib/docker 2>/dev/null | awk '{print $6, $7}'
echo "-- disk"
df -h -x tmpfs -x devtmpfs -x overlay 2>/dev/null
echo "-- biggest top-level folders (GB-ish, du -sh), system folders included for scale"
sudo $LOW du -xsh /root /home /srv /opt /var/backups /var/tmp /var/log /var/lib/docker /var/lib/docker/volumes /tmp /mnt /data /backup /backups 2>/dev/null | sort -rh
echo "-- second level under data-like folders"
for d in /root /home /srv /opt /var/backups /var/tmp /mnt /data /backups; do
  [ -d "$d" ] || continue
  sudo $LOW du -xsh "$d"/* "$d"/.[!.]* 2>/dev/null | sort -rh | head -12 | sed "s#^#  #"
done
echo "-- files by age in data-like folders (count and size): over 365, 180, 90, 30 days, all"
age() { sudo $LOW find "$1" -xdev -type f $2 -printf '%s\n' 2>/dev/null | awk -v l="$3" '{n++; s+=$1} END{printf "    %-6s %7d files %10.1f MB\n", l, n, s/1e6}'; }
for d in /root /home /srv /opt /var/backups /var/tmp /var/log /tmp /mnt /data /backups /var/lib/docker/volumes; do
  [ -d "$d" ] || continue
  echo "  $d"
  age "$d" "-mtime +365" ">365d"; age "$d" "-mtime +180" ">180d"; age "$d" "-mtime +90" ">90d"; age "$d" "-mtime +30" ">30d"; age "$d" "" "all"
done
echo "-- oldest 25 files in data-like folders (date, size, path) outside docker internals"
sudo $LOW find /root /home /srv /opt /var/backups /var/tmp /mnt /data /backups -xdev -type f -printf '%TY-%Tm-%Td %10s %p\n' 2>/dev/null | sort | head -25
echo "-- largest 25 files in data-like folders (size MB, date, path)"
sudo $LOW find /root /home /srv /opt /var/backups /var/tmp /mnt /data /backups -xdev -type f -size +20M -printf '%s %TY-%Tm-%Td %p\n' 2>/dev/null | sort -rn | head -25 | awk '{printf "%9.1f MB  %s  %s\n", $1/1e6, $2, $3}'
echo "-- /var/backups in full (date, size MB, path)"
sudo $LOW find /var/backups -xdev -type f -printf '%TY-%Tm-%Td %s %p\n' 2>/dev/null | sort | awk '{printf "%s %9.1f MB  %s\n", $1, $2/1e6, $3}' | head -60
echo "-- docker volumes: name, size, newest and oldest file date"
for v in $($D volume ls -q); do
  m=$($D volume inspect -f '{{.Mountpoint}}' "$v")
  s=$(sudo $LOW du -sh "$m" 2>/dev/null | cut -f1)
  o=$(sudo $LOW find "$m" -type f -printf '%TY-%Tm-%Td\n' 2>/dev/null | sort | sed -n '1p;$p' | tr '\n' ' ')
  u=$($D ps -a --filter volume="$v" --format '{{.Names}}' | tr '\n' ',')
  echo "  $v  $s  oldest/newest: $o used by: ${u:-nothing}"
done
echo "-- docker disk use"
$D system df 2>/dev/null
echo "-- stopped containers (name, image, status)"
$D ps -a --filter status=exited --format '{{.Names}}\t{{.Image}}\t{{.Status}}'
echo "-- cron and timers that write files"
ls /etc/cron.daily /etc/cron.weekly /etc/cron.d 2>/dev/null | tr '\n' ' '; echo
systemctl list-timers --all --no-pager 2>/dev/null | head -25
echo "== end =="
}
main 2>&1 | redact
