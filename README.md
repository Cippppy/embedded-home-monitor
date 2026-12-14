# Embedded Home Monitor

A self-hosted home monitoring system built around a Raspberry Pi 5, made for EN.525.743 Embedded Systems Development Lab (Fall 2026).

- **Cameras:** two Wi-Fi cameras upload clips and snapshots to the Pi over FTPS.
- **Detection:** YOLO26n (exported to NCNN) runs on every new clip and saves annotated copies.
- **Ethernet sensor node:** a NUCLEO-F756ZG reads a BME280 (temperature, humidity, pressure) and its own die temperature. It sends a reading every second over UDP and over USB serial.
- **Wi-Fi sensor node:** a Teensy 4.1 with a PIR sensor sends motion events and status over TCP through an ESP-01S.
- **Dashboard:** a Streamlit app on port 8050, reachable remotely only through WireGuard.

The full design, assembly instructions and test results are in the final report (`docs/`).

## Layout

| Path | What it is |
|---|---|
| `app/` | Streamlit dashboard: `app.py` (home) and `pages/` (Videos, System, Detect, Nucleo, Teensy) |
| `app/cameras.py` | Camera folders, clip lookup, video players |
| `app/fan.py` | Pi 5 fan control through sysfs (used by the System page) |
| `vision/detect.py` | Background detection service |
| `vision/model_export.py` | Downloads YOLO26n and exports it to NCNN |
| `nodes/nucleo_collector.py` | NUCLEO receiver (UDP 5005 + ST-LINK serial, 115200 baud) |
| `nodes/pi_teensy_receiver.py` | Teensy receiver (TCP 5005, JSON lines, SQLite) |
| `services/` | systemd units: `camera-detect`, `dashboard`, `nucleo-collector`, `teensy-receiver` |
| `tools/` | `collect_results.sh` (gathers test evidence), `yolo_benchmark.py` |
| `app/teensy_routes.py`, `nodes/pi_listener.py` | Earlier versions, not used by the running system |

## Where the data lives on the Pi

| Data | Location |
|---|---|
| Camera uploads | `/home/camera1/YYYY/MM/DD/`, `/home/camera2/YYYY/MM/DD/` |
| Detection results | `/srv/cameras/results/<camera>/...` (per-clip CSV and annotated MP4) |
| Detection summary | `/srv/cameras/results/detections.csv` |
| Detection timing per batch | `/srv/cameras/results/runs.csv` |
| NUCLEO live state | `/run/nucleo/state.json` |
| NUCLEO daily logs (kept 30 days) | `/var/lib/nucleo/YYYY-MM-DD.csv` |
| Teensy data (status kept 7 days) | `/opt/dashboard/nodes/teensy.db` (SQLite) |

## Quick start (Pi)

```bash
sudo apt install -y git python3-venv ffmpeg wireguard vsftpd
sudo useradd --system --home-dir /var/lib/dashboard --shell /usr/sbin/nologin dashboard
sudo git clone https://github.com/Cippppy/embedded-home-monitor.git /opt/dashboard
sudo python3 -m venv /opt/dashboard/venv
sudo /opt/dashboard/venv/bin/pip install -r /opt/dashboard/requirements.txt
cd /opt/dashboard/vision && sudo /opt/dashboard/venv/bin/python model_export.py
sudo mkdir -p /srv/cameras/results && sudo chown -R dashboard:dashboard /srv/cameras
# edit services/teensy-receiver.service: set User= and TEENSY_TOKEN (must match the Teensy sketch)
sudo cp /opt/dashboard/services/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now camera-detect dashboard nucleo-collector teensy-receiver
```

Open `http://<pi-ip>:8050` on the home network, or `http://<pi-wireguard-ip>:8050` through the VPN.

The FTPS server, WireGuard, the camera accounts, the watchdog, the fan threshold and both sensor nodes are covered step by step in Section 7 of the report.

## Never commit

Wi-Fi passwords, `TEENSY_TOKEN` values, WireGuard private keys, the FTPS private key or camera passwords. Commit `*.example` versions with placeholders instead.
