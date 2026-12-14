import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

st.set_page_config(page_title="Teensy", page_icon="📡", layout="wide")
st.title("📡 Teensy 4.1 · Motion node")

# Written by teensy-receiver.service (pi_teensy_receiver.py)
DB = Path(os.environ.get("TEENSY_DB", "/opt/dashboard/nodes/teensy.db"))
LIVE = 6  # seconds: the Teensy sends a status line every 2 s, so this allows two misses
RANGES = {  # label: (seconds of history, chart bucket)
    "15 min": (15 * 60, "10s"),
    "1 hour": (3600, "30s"),
    "6 hours": (6 * 3600, "2min"),
    "24 hours": (24 * 3600, "5min"),
}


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


def duration(seconds):
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60} s"
    return f"{s // 3600} h {(s % 3600) // 60} min"


def query(sql, args=()):
    with sqlite3.connect(DB, timeout=5) as con:
        return pd.read_sql_query(sql, con, params=args)


def local_times(ts):
    return [datetime.fromtimestamp(t) for t in ts]


def motion_periods(since):
    """Pair each 'motion started' event with the next 'motion ended' event."""
    ev = query("SELECT ts, state FROM motion_events WHERE ts >= ? ORDER BY ts", (since - 3600,))
    periods, start = [], None
    for ts, state in ev.itertuples(index=False):
        if state == 1 and start is None:
            start = ts
        elif state == 0 and start is not None:
            periods.append((start, ts))
            start = None
    if start is not None:
        periods.append((start, None))  # still going
    return [(a, b) for a, b in periods if (b or time.time()) >= since]


window = st.radio("History", list(RANGES), index=1, horizontal=True)


@st.fragment(run_every="2s")
def live_view(window):
    if not DB.exists():
        st.error(f"No database at `{DB}` yet. Is the receiver running? "
                 "Check with `systemctl status teensy-receiver`.")
        return

    now = time.time()
    try:
        last = query("SELECT * FROM status ORDER BY ts DESC LIMIT 1")
        last_on = query("SELECT ts FROM motion_events WHERE state = 1 ORDER BY ts DESC LIMIT 1")
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        today = int(query("SELECT COUNT(*) AS n FROM motion_events WHERE state = 1 AND ts >= ?",
                          (midnight,))["n"][0])
        hello = query("SELECT ts, detail FROM node_log WHERE event = 'hello' ORDER BY ts DESC LIMIT 1")
    except (sqlite3.Error, pd.errors.DatabaseError) as e:
        st.error(f"Couldn't read `{DB}`: {e}")
        return

    s = last.iloc[0] if not last.empty else None
    online = s is not None and now - s["ts"] < LIVE
    has_mic = s is not None and pd.notna(s["sound_rms"])

    # ---------- Readings ----------
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Connection", "Wi-Fi (ESP-01S)" if online else "Offline")
    if s is None:
        c2.metric("Motion", "—")
    else:
        c2.metric("Motion", "🚶 Detected" if s["motion"] else "Clear",
                  help=None if online else "Last known state; the node is offline.")
    c3.metric("Last motion", ago(last_on["ts"][0]) if not last_on.empty else "never")
    c4.metric("Motion events today", today)
    if has_mic:
        c5.metric("Sound level", f"{int(s['sound_rms'])}",
                  help="RMS of the microphone signal in ADC counts (0–4095) over the last 2 s.")
    else:
        c5.metric("Sound level", "—", help="Microphone not enabled (USE_MIC 0 in the sketch).")

    if s is None:
        st.info("No data received yet. Once the Teensy connects, readings show up here.")
    elif not online:
        st.warning(f"⏸ No data from the Teensy since {ago(s['ts'])}. Showing the last reading.")

    # ---------- Link + node health ----------
    left, right = st.columns(2)
    with left, st.container(border=True):
        if online:
            st.markdown("**✅ Wi-Fi link**")
            st.write(f"Receiving a status update every 2 s · last {ago(s['ts'])}")
        else:
            st.markdown("**❌ Wi-Fi link**")
            st.write("No status updates. Check the Teensy's Serial Monitor for "
                     "`[NET]` messages, and `systemctl status teensy-receiver` on the Pi.")
        if not hello.empty:
            st.caption(f"Connected {ago(hello['ts'][0])} · {hello['detail'][0]}")
    with right, st.container(border=True):
        st.markdown("**🛠 Node health**")
        if s is None:
            st.write("—")
        else:
            st.write(f"Uptime {duration(s['uptime_s'])} · status #{int(s['seq'])}")
            notes = []
            if s["queued"]:
                notes.append(f"{int(s['queued'])} event(s) waiting to send")
            if s["dropped"]:
                notes.append(f"{int(s['dropped'])} event(s) lost while offline (queue full)")
            st.caption(" · ".join(notes) if notes else "No queued or lost events.")

    # ---------- History ----------
    span, bucket = RANGES[window]
    since = now - span
    hist = query("SELECT ts, motion, sound_rms FROM status WHERE ts >= ? ORDER BY ts", (since,))
    if not hist.empty:
        hist.index = pd.DatetimeIndex(local_times(hist["ts"]))
        agg = hist.resample(bucket).agg({"motion": "mean", "sound_rms": "max"})
        agg["Motion (% of time)"] = (agg["motion"] * 100).round(1)
        agg = agg.rename(columns={"sound_rms": "Sound (RMS)"}).rename_axis("Time").reset_index()

        st.subheader("Motion")
        st.area_chart(agg, x="Time", y="Motion (% of time)", height=220)
        if has_mic or agg["Sound (RMS)"].notna().any():
            st.subheader("Sound")
            st.line_chart(agg, x="Time", y="Sound (RMS)", height=220)

    # ---------- Motion events ----------
    periods = motion_periods(since)
    with st.expander(f"Motion events in the last {window} ({len(periods)})", expanded=True):
        if periods:
            today_date = datetime.now().date()
            rows = []
            for start, end in reversed(periods[-100:]):
                t = datetime.fromtimestamp(start)
                rows.append({
                    "Started": f"{t:%H:%M:%S}" if t.date() == today_date else f"{t:%b %d %H:%M:%S}",
                    "Duration": duration(end - start) if end else "ongoing",
                })
            st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        else:
            st.caption("No motion in this period.")

    # ---------- Connection log ----------
    log = query("SELECT ts, event, detail FROM node_log ORDER BY ts DESC LIMIT 20")
    with st.expander(f"Connection log ({len(log)})"):
        if log.empty:
            st.caption("Connects, disconnects and hellos from the Teensy show here.")
        for ts, event, detail in log.itertuples(index=False):
            st.text(f"{datetime.fromtimestamp(ts):%m-%d %H:%M:%S}  {event:<10} {detail or ''}")

    st.caption(f"Updated {datetime.now():%H:%M:%S}")


live_view(window)
