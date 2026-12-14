import json
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

st.set_page_config(page_title="NUCLEO", page_icon="🔌", layout="wide")
st.title("🔌 NUCLEO-F756ZG")

STATE = Path("/run/nucleo/state.json")   # written every second by nucleo-collector.service
LIVE = 5     # seconds: a link counts as connected if data arrived this recently
STALE = 10   # seconds: the collector counts as stopped if the file is older than this


def ago(ts):
    if ts is None:
        return "never"
    s = max(int(time.time() - ts), 0)
    if s < 60:
        return f"{s} s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return None


def uart_status(uart, live):
    if live:
        return "✅", f"Receiving on `{uart['port']}`"
    if uart["open"]:
        return "⚠️", f"Plugged in (`{uart['port']}`) but no data · last line {ago(uart['last_rx'])}"
    if uart["port"]:
        return "⚠️", f"Found `{uart['port']}` but can't open it: {uart['error']}"
    return "❌", "Not plugged into the Pi's USB"


def eth_status(eth, live, nucleo_ip):
    if live:
        return "✅", f"Receiving from `{eth['src']}` on UDP {eth['port']}"
    if eth["error"]:
        return "❌", eth["error"]
    text = f"No packets · last one {ago(eth['last_rx'])}"
    if nucleo_ip:
        text += (f". The NUCLEO says it's on the network as `{nucleo_ip}`, "
                 "so check `PI_IP` in its firmware.")
    return "❌", text


@st.fragment(run_every="2s")
def live_view():
    s = load_state()
    if s is None:
        st.error("No data from the collector. Is it running? "
                 "Check with `systemctl status nucleo-collector`.")
        return

    now = time.time()
    if now - s["updated"] > STALE:
        st.warning(f"The collector stopped updating {ago(s['updated'])}. "
                   "Check `systemctl status nucleo-collector`.")

    uart, eth = s["uart"], s["eth"]
    uart_live = uart["last_rx"] is not None and now - uart["last_rx"] < LIVE
    eth_live = eth["last_rx"] is not None and now - eth["last_rx"] < LIVE
    connection = {
        (True, True): "UART + Ethernet",
        (True, False): "UART only",
        (False, True): "Ethernet only",
        (False, False): "Offline",
    }[(uart_live, eth_live)]

    # ---------- Readings ----------
    latest = s.get("latest") or {}
    has_bme = latest.get("temp_c") is not None

    def val(key, fmt, unit):
        v = latest.get(key)
        return f"{v:{fmt}} {unit}" if v is not None else "—"

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Connection", connection)
    c2.metric("Chip temperature", val("die_c", ".1f", "°C"),
              help="The STM32's own sensor: runs a few degrees above room temperature.")
    if has_bme:
        c3.metric("BME280 temperature", val("temp_c", ".1f", "°C"))
        c4.metric("Humidity", val("rh", ".1f", "%"))
        c5.metric("Pressure", val("press_hpa", ".1f", "hPa"))
    else:
        c3.metric("BME280 temperature", "—", help="BME280 not connected!")
        
    if latest:
        if now - latest["time"] > LIVE:
            st.caption(f"⏸ Showing the last reading, from {ago(latest['time'])}.")
        else:
            st.caption(f"Reading #{latest.get('seq')} · arrived via "
                       f"{'UART' if latest['via'] == 'uart' else 'Ethernet'}")
    else:
        st.info("No readings received yet.")

    # ---------- Links ----------
    left, right = st.columns(2)
    with left, st.container(border=True):
        icon, text = uart_status(uart, uart_live)
        st.markdown(f"**{icon} UART (USB)**")
        st.write(text)
    with right, st.container(border=True):
        icon, text = eth_status(eth, eth_live, s.get("nucleo_ip"))
        st.markdown(f"**{icon} Ethernet**")
        st.write(text)
        if eth["lost"]:
            st.caption(f"{eth['lost']} packet(s) lost since the collector started.")

    # ---------- History ----------
    hist = pd.DataFrame(s.get("history") or [])
    if not hist.empty:
        hist["Time"] = [datetime.fromtimestamp(t) for t in hist["time"]]
        hist = hist.rename(columns={"die_c": "Chip °C", "temp_c": "BME280 °C"})
        series = [c for c in ("Chip °C", "BME280 °C") if c in hist and hist[c].notna().any()]
        st.subheader("Temperature")
        st.line_chart(hist, x="Time", y=series, height=260)

    # ---------- UART messages ----------
    messages = s.get("messages") or []
    with st.expander(f"Messages from the NUCLEO ({len(messages)})"):
        if messages:
            for m in reversed(messages):
                st.text(f"{datetime.fromtimestamp(m['time']):%H:%M:%S}  {m['text']}")
        else:
            st.caption("Startup messages (I²C scan, BME280 found, Network up) show here "
                       "after the board resets.")

    st.caption(f"Updated {datetime.now():%H:%M:%S}")


live_view()
