#!/usr/bin/env python3
"""
pi_listener.py - Receive sensor readings from the NUCLEO over UDP.

Prints each reading and appends it to a CSV file.

    python3 pi_listener.py                 # port 5005, writes sensor_log.csv
    python3 pi_listener.py --port 6000 --csv /home/pi/data/env.csv
"""
import argparse
import csv
import json
import socket
from datetime import datetime
from pathlib import Path

FIELDS = ["rx_time", "src", "id", "seq", "temp_c", "press_hpa", "rh", "die_c"]


def main():
    ap = argparse.ArgumentParser(description="NUCLEO UDP sensor listener")
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--csv", default="sensor_log.csv")
    args = ap.parse_args()

    csv_path = Path(args.csv)
    new_file = not csv_path.exists()
    f = csv_path.open("a", newline="")
    writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore", restval="")
    if new_file:
        writer.writeheader()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", args.port))      # listen on every interface
    print(f"Listening on UDP port {args.port}, logging to {csv_path.resolve()}")

    last_seq = {}                           # per-device, to spot dropped packets
    try:
        while True:
            data, (ip, _port) = sock.recvfrom(1024)
            try:
                rec = json.loads(data.decode())
            except (UnicodeDecodeError, json.JSONDecodeError):
                print(f"[{ip}] bad packet: {data!r}")
                continue

            rec["rx_time"] = datetime.now().isoformat(timespec="seconds")
            rec["src"] = ip

            dev, seq = rec.get("id", ip), rec.get("seq")
            if isinstance(seq, int) and dev in last_seq and seq != last_seq[dev] + 1:
                if seq > last_seq[dev]:
                    print(f"  ! {seq - last_seq[dev] - 1} packet(s) lost from {dev}")
                else:
                    print(f"  ! {dev} restarted (seq {last_seq[dev]} -> {seq})")
            if isinstance(seq, int):
                last_seq[dev] = seq

            parts = [f"{rec['rx_time']}  {dev}  #{seq}"]
            if "temp_c" in rec:
                parts.append(f"{rec['temp_c']:.2f} C  {rec['press_hpa']:.2f} hPa  {rec['rh']:.2f} %RH")
            if "die_c" in rec:
                parts.append(f"(die {rec['die_c']:.1f} C)")
            print("  ".join(parts))

            writer.writerow(rec)
            f.flush()                       # so the file is current if the Pi loses power
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        f.close()
        sock.close()


if __name__ == "__main__":
    main()
