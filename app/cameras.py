import re
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import streamlit as st

CAMERAS = {"camera1": Path("/home/camera1"), "camera2": Path("/home/camera2")}
DETECTIONS = Path("/srv/cameras/results/detections.csv")
MIN_AGE = 30  # seconds; skip clips that may still be uploading

_time_re = re.compile(r"_(\d{14})$")


def clip_time(path):
    m = _time_re.search(path.stem)
    return datetime.strptime(m.group(1), "%Y%m%d%H%M%S") if m else None


def clock(path):
    t = clip_time(path)
    return f"{t:%I:%M:%S %p}" if t else path.name


def _dated_dirs(folder):
    return sorted((p for p in folder.iterdir() if p.is_dir() and p.name.isdigit()), reverse=True)


def latest_clip(cam):
    """Newest finished clip, checking the newest year/month/day folders first."""
    now = time.time()
    for year in _dated_dirs(CAMERAS[cam]):
        for month in _dated_dirs(year):
            for day in _dated_dirs(month):
                for clip in sorted(day.glob("*.mp4"), reverse=True):
                    if now - clip.stat().st_mtime >= MIN_AGE:
                        return clip
    return None


@st.cache_data(ttl=3600)
def display_name(cam):
    """Camera name from its filenames, e.g. 'Front Door'."""
    clip = latest_clip(cam)
    return clip.stem.rsplit("_", 2)[0] if clip else cam


@st.cache_data(ttl=60)
def days_with_clips(cam):
    """{date: number of clips} for every day folder that has videos, newest first."""
    days = {}
    for year in _dated_dirs(CAMERAS[cam]):
        for month in _dated_dirs(year):
            for day in _dated_dirs(month):
                count = sum(1 for _ in day.glob("*.mp4"))
                if count:
                    try:
                        days[date(int(year.name), int(month.name), int(day.name))] = count
                    except ValueError:  # not a real date, e.g. a stray folder
                        continue
    return days


def day_picker(container, cam):
    """Dropdown of days that have videos for this camera. Returns the chosen date (or None)."""
    days = days_with_clips(cam)
    if not days:
        container.selectbox("Date", ["No videos yet"], disabled=True)
        return None
    options = list(days)
    wanted = st.session_state.get("selected_day")
    index = options.index(wanted) if wanted in days else 0
    return container.selectbox(
        "Date", options, index=index,
        format_func=lambda d: f"{d:%a, %b %d %Y} · {days[d]} clip{'s' if days[d] != 1 else ''}",
    )


def clips_for_day(cam, day):
    folder = CAMERAS[cam] / f"{day:%Y/%m/%d}"
    if not folder.is_dir():
        return [], []
    return sorted(folder.glob("*.mp4"), reverse=True), sorted(folder.glob("*.jpg"), reverse=True)


def annotated_clip(clip):
    """The copy of a clip with bounding boxes drawn on it (made by detect.py), if it exists yet."""
    for cam, root in CAMERAS.items():
        try:
            rel = clip.relative_to(root)
        except ValueError:
            continue
        boxed = DETECTIONS.parent / cam / rel.with_suffix(".mp4")
        return boxed if boxed.exists() else None
    return None


def detections_toggle(container=st):
    """'Show detections' switch; the choice is remembered across pages."""
    show = container.toggle(
        "Show detections", value=st.session_state.get("show_detections", True),
        help="Play the copy with bounding boxes drawn on it, when it's been analyzed.",
    )
    st.session_state.show_detections = show
    return show


def play_clip(clip, show_detections):
    """Video player that shows the annotated copy when asked for and available."""
    boxed = annotated_clip(clip) if show_detections else None
    st.video(str(boxed or clip))
    if show_detections and boxed is None:
        st.caption("Detection video not ready yet, so this is the original clip.")


@st.cache_data(ttl=60)
def load_detections():
    if not DETECTIONS.exists():
        return pd.DataFrame(columns=["camera", "clip", "time", "object", "detections", "max_confidence"])
    return pd.read_csv(DETECTIONS)


def detections_for(clip):
    df = load_detections()
    return df[df["clip"] == str(clip)]


def detection_summary(clip):
    det = detections_for(clip)
    if det.empty:
        return "No detections (or not analyzed yet)"
    counts = det.groupby("object")["detections"].sum().sort_values(ascending=False)
    return " · ".join(f"{obj} ({n})" for obj, n in counts.items())