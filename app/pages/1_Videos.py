import streamlit as st

from cameras import (CAMERAS, clips_for_day, clock, day_picker, detections_for,
                     detections_toggle, display_name, play_clip)

st.set_page_config(page_title="Video history", page_icon="🎞️", layout="wide")
st.title("🎞️ Video history")

cams = list(CAMERAS)
default_cam = st.session_state.get("selected_camera", cams[0])

c1, c2, c3 = st.columns([2, 2, 1], vertical_alignment="bottom")
cam = c1.selectbox("Camera", cams, index=cams.index(default_cam), format_func=display_name)
day = day_picker(c2, cam)
show_detections = detections_toggle(c3)
if day is None:
    st.info("No videos for this camera yet.")
    st.stop()

# remember choices when moving between pages
st.session_state.selected_camera = cam
st.session_state.selected_day = day

clips, snaps = clips_for_day(cam, day)
if not clips:
    st.info("No videos for this camera on this day.")
    st.stop()

player, picker = st.columns([3, 1])

with picker:
    st.caption(f"{len(clips)} clips")
    with st.container(height=450):
        clip = st.radio("Clip", clips, format_func=clock, label_visibility="collapsed")

with player:
    play_clip(clip, show_detections)
    det = detections_for(clip)
    if det.empty:
        st.caption("No detections (or not analyzed yet).")
    else:
        st.dataframe(
            det[["object", "detections", "max_confidence"]]
            .sort_values("detections", ascending=False),
            hide_index=True, use_container_width=True,
        )
    if st.button("🔍 Run custom detection on this clip"):
        st.session_state.detect_clip = str(clip)
        st.switch_page("pages/3_Detect.py")

with st.expander(f"📷 Snapshots ({len(snaps)})"):
    cols = st.columns(4)
    for i, snap in enumerate(snaps):
        cols[i % 4].image(str(snap), caption=clock(snap), use_container_width=True)