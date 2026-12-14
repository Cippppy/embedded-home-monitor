import streamlit as st

from cameras import (CAMERAS, clip_time, detection_summary, detections_toggle, display_name,
                     latest_clip, play_clip)

st.set_page_config(page_title="Pi Dashboard", page_icon="🍓", layout="wide")
st.title("🍓 Pi Dashboard")

# ---------- Latest clip per camera ----------
head, toggle, refresh = st.columns([3, 1, 1], vertical_alignment="center")
head.subheader("Latest clips")
show_detections = detections_toggle(toggle)
refresh.button("🔄 Check for new clips", use_container_width=True)

for col, cam in zip(st.columns(len(CAMERAS)), CAMERAS):
    with col, st.container(border=True):
        st.markdown(f"### {display_name(cam)}")
        clip = latest_clip(cam)
        if clip is None:
            st.info("No clips yet.")
            continue

        t = clip_time(clip)
        st.caption(f"{t:%A, %B %d · %I:%M:%S %p}" if t else clip.name)
        play_clip(clip, show_detections)
        st.write(detection_summary(clip))

        if st.button("📂 Browse history", key=f"history_{cam}", use_container_width=True):
            st.session_state.selected_camera = cam
            st.session_state.selected_day = t.date() if t else None
            st.switch_page("pages/1_Videos.py")

st.page_link("pages/2_System.py", label="CPU temperature, uptime and fan control", icon="🖥️")