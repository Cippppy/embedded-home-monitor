#!/usr/bin/env bash
# Collect evidence for report Section 8 from the Pi.
# Usage:  sudo bash collect_results.sh > results.txt
SERVICES="camera-detect dashboard nucleo-collector teensy-receiver wg-quick@wg0 vsftpd"
RESULTS=/srv/cameras/results
TEENSY_DB=/opt/dashboard/nodes/teensy.db

echo "===== Date";   date
echo "===== Uptime"; uptime -p; echo "up since: $(uptime -s)"
echo "===== CPU temperature / throttling"
vcgencmd measure_temp; vcgencmd get_throttled; echo "(throttled=0x0 means never throttled since boot)"
echo "===== Disk";   df -h / /home /srv 2>/dev/null | sort -u
echo "===== Hub services"
for s in $SERVICES; do
  printf '%-22s active=%-9s enabled=%-9s since=%s\n' "$s" "$(systemctl is-active "$s" 2>/dev/null)" \
    "$(systemctl is-enabled "$s" 2>/dev/null)" "$(systemctl show -p ActiveEnterTimestamp --value "$s" 2>/dev/null)"
done
echo "===== Failed units"; systemctl --failed --no-pager
echo "===== Boot history (watchdog resets show up as extra boots)"; journalctl --list-boots --no-pager | tail -n 15
echo "===== WireGuard peers"; wg show 2>/dev/null | grep -E "peer|latest handshake|transfer"
echo "===== Camera clips per camera per day (last 7 days)"
for cam in /home/camera1 /home/camera2; do
  find "$cam" -type f -iname '*.mp4' -mtime -7 -printf "$cam  %TY-%Tm-%Td\n" 2>/dev/null | sort | uniq -c
done
du -sh /home/camera1 /home/camera2 "$RESULTS" 2>/dev/null
echo "===== Detection timing (runs.csv, last 10 batches)"
tail -n 10 "$RESULTS/runs.csv" 2>/dev/null | column -s, -t
echo "===== Detection timing averages over all batches"
python3 - "$RESULTS/runs.csv" <<'PY'
import csv, sys
rows = [r for r in csv.DictReader(open(sys.argv[1])) if int(r["frames"] or 0) > 0]
f = sum(int(r["frames"]) for r in rows); t = sum(float(r["total_secs"]) for r in rows)
inf = sum(float(r["avg_infer_ms"]) * int(r["frames"]) for r in rows) / f
print(f"batches={len(rows)} clips={sum(int(r['clips']) for r in rows)} frames={f}")
print(f"mean total {t / f * 1000:.0f} ms/frame, mean inference {inf:.0f} ms/frame, {f / t:.2f} analyzed frames/s")
PY
echo "===== Clips analyzed / failed"
echo "analyzed: $(find "$RESULTS" -path "$RESULTS/custom" -prune -o -name '*.csv' ! -name 'detections.csv' ! -name 'runs.csv' -print | wc -l)"
echo "failed:   $(find "$RESULTS" -name '*.failed' | wc -l)"
echo "===== Objects found (all clips)"
python3 - "$RESULTS/detections.csv" <<'PY'
import csv, sys, collections
c, clips = collections.Counter(), collections.defaultdict(set)
for r in csv.DictReader(open(sys.argv[1])):
    c[r["object"]] += int(r["detections"]); clips[r["object"]].add(r["clip"])
for k, v in c.most_common():
    print(f"{k:12s} detections={v:6d} clips={len(clips[k])}")
PY
echo "===== NUCLEO collector state"
python3 - <<'PY'
import json, time
s = json.load(open("/run/nucleo/state.json")); l = s.get("latest") or {}
print("latest:", {k: l.get(k) for k in ("seq", "temp_c", "rh", "press_hpa", "die_c", "via")})
print("eth lost packets since collector start:", s["eth"]["lost"], "| latest seq:", l.get("seq"))
print("uart last rx", round(time.time() - (s["uart"]["last_rx"] or 0)), "s ago; eth last rx",
      round(time.time() - (s["eth"]["last_rx"] or 0)), "s ago")
PY
echo "===== Teensy node (last 24 h)"
python3 - "$TEENSY_DB" <<'PY'
import sqlite3, sys, time
con = sqlite3.connect(sys.argv[1]); since = time.time() - 86400
q = lambda sql: con.execute(sql, (since,)).fetchall()
print("motion starts:", q("SELECT COUNT(*) FROM motion_events WHERE state=1 AND ts>=?")[0][0])
print("status msgs:  ", q("SELECT COUNT(*) FROM status WHERE ts>=?")[0][0], "(expected ~43200 at one per 2 s)")
print("log events:   ", q("SELECT event, COUNT(*) FROM node_log WHERE ts>=? GROUP BY event"))
print("latest status:", con.execute("SELECT uptime_s, queued, dropped FROM status ORDER BY ts DESC LIMIT 1").fetchone(),
      "(uptime_s, queued, dropped)")
PY
