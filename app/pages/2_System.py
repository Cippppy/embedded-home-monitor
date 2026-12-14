from datetime import datetime

import pandas as pd
import streamlit as st

import fan

st.set_page_config(page_title="System", page_icon="🖥️", layout="wide")
st.title("🖥️ System")

SAFETY_TEMP = 80  # °C; a manual fan setting is cancelled (back to Auto) above this
HISTORY = 60  # samples kept for the charts (5 minutes at one every 5 s)


def cpu_temp_c():
    with open("/sys/class/thermal/thermal_zone0/temp") as f:
        return int(f.read()) / 1000


def uptime_text():
    with open("/proc/uptime") as f:
        seconds = int(float(f.read().split()[0]))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    return f"{days}d {hours}h {rem // 60}m"


if "system_history" not in st.session_state:
    st.session_state.system_history = []


@st.fragment(run_every="5s")
def live_stats():
    temp = cpu_temp_c()
    has_fan = fan.available()

    if has_fan and temp >= SAFETY_TEMP and not fan.is_auto():
        try:
            fan.set_auto()
            st.toast(f"CPU reached {temp:.0f} °C, so the fan was switched back to Auto.", icon="🔥")
        except fan.FanError:
            pass

    rpm = fan.rpm() if has_fan else None
    st.session_state.system_history = (
        st.session_state.system_history
        + [{"Time": datetime.now(), "CPU °C": temp, "Fan RPM": rpm}]
    )[-HISTORY:]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("CPU temperature", f"{temp:.1f} °C")
    c2.metric("Uptime", uptime_text())
    c3.metric("Fan speed", f"{rpm:,} RPM" if rpm is not None else "—")
    power = fan.power_pct() if has_fan else None
    c4.metric("Fan power", f"{power}%" if power is not None else "—")

    if has_fan:
        options = ["Auto"] + fan.levels()
        current = 0 if fan.is_auto() else fan.level() + 1
        choice = st.radio("Fan", options, index=current, horizontal=True)
        if choice != options[current]:
            try:
                if choice == "Auto":
                    fan.set_auto()
                else:
                    fan.set_level(options.index(choice) - 1)
            except fan.FanError as e:
                st.error(str(e))
            else:
                st.rerun(scope="fragment")
        st.caption(
            "Auto lets the Pi choose the speed from the temperature. A manual speed stays set "
            f"until you change it or the Pi reboots, and drops back to Auto above {SAFETY_TEMP} °C "
            "while this page is open."
        )
    else:
        st.info("No controllable fan found (expects a Raspberry Pi 5 fan on the FAN header).")

    df = pd.DataFrame(st.session_state.system_history)
    left, right = st.columns(2)
    left.line_chart(df, x="Time", y="CPU °C", height=220)
    if has_fan:
        right.line_chart(df, x="Time", y="Fan RPM", height=220)
    st.caption(f"Updated {datetime.now():%H:%M:%S}")


live_stats()