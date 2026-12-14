#!/usr/bin/env python3
"""
nucleo_collector.py - Collect readings from the NUCLEO over UART (USB) and Ethernet (UDP).

Runs as a service (nucleo-collector.service). The NUCLEO sends the same JSON line over
both links, so this keeps track of which links are alive, the latest reading, a short
history for the dashboard, and a daily CSV log.

  /run/nucleo/state.json          live state for the dashboard (in RAM, rewritten every second)
  /var/lib/nucleo/YYYY-MM-DD.csv  one row per reading, kept for KEEP_DAYS days

Replaces pi_listener.py: only one program can listen on the UDP port, and only one
should read the serial port (two readers would each get half the lines).
"""
import csv
import glob
import json
import os
import re
import socket
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path

import serial  # pip install pyserial

UDP_PORT = int(os.environ.get("NUCLEO_UDP_PORT", "5005"))
BAUD = 115200
# The ST-LINK's serial port has a stable name under by-id; fall back to ttyACM0.
SERIAL_GLOB = "/dev/serial/by-id/usb-STMicroelectronics_STM32_STLink_*"
SERIAL_FALLBACK = "/dev/ttyACM0"
STATE_FILE = Path(os.environ.get("NUCLEO_STATE", "/run/nucleo/state.json"))
LOG_DIR = Path(os.environ.get("NUCLEO_LOG_DIR", "/var/lib/nucleo"))
HISTORY = 900       # readings kept for the dashboard chart (15 min at one per second)
MESSAGES = 30       # recent non-JSON UART lines kept (startup messages, errors)
KEEP_DAYS = 30      # daily CSV logs older than this are deleted
FIELDS = ["time", "via", "seq", "temp_c", "press_hpa", "rh", "die_c"]

_ip_re = re.compile(r"Network up, IP (\S+)")

lock = threading.Lock()
state = {
    "uart": {"port": None, "open": False, "last_rx": None, "error": None},
    "eth": {"port": UDP_PORT, "last_rx": None, "src": None, "lost": 0, "error": None},
    "nucleo_ip": None,      # as reported by the NUCLEO itself over the UART
    "latest": None,         # newest reading
    "messages": [],         # [{"time": ..., "text": ...}]
}
history = deque(maxlen=HISTORY)
_last_seq = {"any": None, "eth": None}


# ---------- Incoming data ----------

def handle_reading(rec, via):
    now = time.time()
    seq = rec.get("seq")
    with lock:
        state[via]["last_rx"] = now
        if via == "eth" and isinstance(seq, int):
            prev = _last_seq["eth"]
            if prev is not None and seq > prev + 1:
                state["eth"]["lost"] += seq - prev - 1
            _last_seq["eth"] = seq
        if isinstance(seq, int) and seq == _last_seq["any"]:
            return  # same reading already arrived over the other link
        _last_seq["any"] = seq
        row = {"time": now, "via": via, **{k: rec.get(k) for k in FIELDS[2:]}}
        state["latest"] = row
        history.append(row)
        write_log(row)


def handle_text(text):
    with lock:
        state["messages"] = (state["messages"] + [{"time": time.time(), "text": text}])[-MESSAGES:]
        m = _ip_re.search(text)
        if m:
            state["nucleo_ip"] = m.group(1)


def handle_line(text, via):
    if not text:
        return
    if text.startswith("{"):
        try:
            rec = json.loads(text)
        except json.JSONDecodeError:
            rec = None
        if isinstance(rec, dict):
            handle_reading(rec, via)
            return
    if via == "uart":
        handle_text(text)  # startup messages, "BME280 NOT found", cut-off lines


# ---------- CSV log ----------

def write_log(row):
    """Append one reading to today's CSV (caller holds the lock)."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(row["time"])
        path = LOG_DIR / f"{stamp:%Y-%m-%d}.csv"
        new = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, restval="")
            if new:
                w.writeheader()
            w.writerow({**row, "time": stamp.isoformat(timespec="seconds")})
        if new:
            prune_logs()
    except OSError as e:
        print(f"Couldn't write log: {e}", flush=True)


def prune_logs():
    cutoff = date.today() - timedelta(days=KEEP_DAYS)
    for p in LOG_DIR.glob("*.csv"):
        try:
            if date.fromisoformat(p.stem) < cutoff:
                p.unlink()
        except ValueError:
            pass  # not one of ours


# ---------- Links ----------

def find_port():
    forced = os.environ.get("NUCLEO_SERIAL")  # e.g. NUCLEO_SERIAL=/dev/ttyACM1
    if forced:
        return forced if os.path.exists(forced) else None
    ports = sorted(glob.glob(SERIAL_GLOB))
    if ports:
        return ports[0]
    return SERIAL_FALLBACK if os.path.exists(SERIAL_FALLBACK) else None


def serial_loop():
    """Read lines from the ST-LINK serial port; reconnect when it's unplugged and back."""
    while True:
        port = find_port()
        shown = os.path.realpath(port) if port else None
        with lock:
            state["uart"].update(port=shown, open=False)
        if port is None:
            time.sleep(2)
            continue
        try:
            with serial.Serial(port, BAUD, timeout=1) as ser:
                with lock:
                    state["uart"].update(open=True, error=None)
                buf = b""
                while True:
                    buf += ser.read(ser.in_waiting or 1)
                    *lines, buf = buf.split(b"\n")
                    for raw in lines:
                        handle_line(raw.decode(errors="replace").strip(), "uart")
                    if len(buf) > 4096:  # no newline for a long time: garbage
                        buf = b""
        except (serial.SerialException, OSError) as e:
            with lock:
                state["uart"].update(open=False, error=str(e))
            time.sleep(2)


def udp_loop():
    """Receive the NUCLEO's UDP packets."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    while True:
        try:
            sock.bind(("0.0.0.0", UDP_PORT))
            break
        except OSError as e:
            with lock:
                state["eth"]["error"] = (f"Can't listen on UDP {UDP_PORT}: {e.strerror}. "
                                         "Is pi_listener.py still running?")
            time.sleep(5)
    with lock:
        state["eth"]["error"] = None
    while True:
        data, (ip, _port) = sock.recvfrom(2048)
        with lock:
            state["eth"]["src"] = ip
        for line in data.decode(errors="replace").splitlines():
            handle_line(line.strip(), "eth")


# ---------- Output ----------

def write_state():
    with lock:
        text = json.dumps({**state, "updated": time.time(), "history": list(history)})
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, STATE_FILE)  # atomic: the dashboard never sees a half-written file


def main():
    print(f"NUCLEO collector: UDP {UDP_PORT}, serial {SERIAL_GLOB} or {SERIAL_FALLBACK}, "
          f"state {STATE_FILE}, logs {LOG_DIR}", flush=True)
    for target in (serial_loop, udp_loop):
        threading.Thread(target=target, daemon=True).start()
    while True:
        write_state()
        time.sleep(1)


if __name__ == "__main__":
    main()
