import hashlib
import json
import math
import subprocess
import threading
from pathlib import Path

import cv2
import pandas as pd
import streamlit as st
from ultralytics import YOLO

from cameras import CAMERAS, clips_for_day, clock, day_picker, display_name

st.set_page_config(page_title="Detect", page_icon="🔍", layout="wide")
st.title("🔍 Run detection")

VISION = Path("/opt/dashboard/vision")          # where the YOLO models live
OUT_DIR = Path("/srv/cameras/results/custom")   # kept apart from the background results
KEEP_RUNS = 20                                  # older custom runs are deleted
VIDEO_WIDTH = 1280
DEFAULT_CLASSES = ["person", "bicycle", "car", "motorcycle", "truck", "cat", "dog"]


@st.cache_resource
def load_model(path):
    return YOLO(path, task="detect")


@st.cache_resource
def run_lock():
    """Only one detection at a time (shared model, and the Pi only has so much CPU)."""
    return threading.Lock()


def available_models():
    return sorted(VISION.glob("*_ncnn_model")) + sorted(VISION.glob("*.pt"))


def video_info(clip):
    cap = cv2.VideoCapture(str(clip))
    fps = cap.get(cv2.CAP_PROP_FPS) or 15
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    cap.release()
    return fps, frames


def mmss(seconds):
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def start_video_writer(path, width, height, fps):
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}", "-r", f"{fps:.3f}",
        "-i", "-",
        "-vf", f"scale='min({VIDEO_WIDTH},iw)':-2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(path),
    ]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


def delete_old_runs():
    runs = sorted(OUT_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in runs[KEEP_RUNS:]:
        for suffix in (".json", ".csv", ".mp4"):
            old.with_suffix(suffix).unlink(missing_ok=True)


def run_detection(model, clip, settings, base):
    """Analyze one clip, writing base.csv (+ base.mp4) and base.json. Shows a progress bar."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fps, total = video_info(clip)
    stride = settings["stride"]
    expected = max(math.ceil(total / stride), 1)
    video_tmp = base.with_suffix(".part.mp4")
    writer_proc = None
    rows = []

    progress = st.progress(0.0, text="Starting…")
    st.button("⏹ Stop")  # any click reruns the page, which stops this run
    try:
        results = model.predict(
            str(clip), stream=True, verbose=False, vid_stride=stride,
            conf=settings["conf"], iou=settings["iou"], classes=settings["classes"],
        )
        for i, r in enumerate(results):
            frame_no = i * stride
            for box in r.boxes:
                rows.append({
                    "frame": frame_no,
                    "time": round(frame_no / fps, 2),
                    "object": r.names[int(box.cls)],
                    "confidence": round(float(box.conf), 3),
                })
            if settings["save_video"]:
                frame = r.plot(line_width=2)
                if writer_proc is None:
                    h, w = frame.shape[:2]
                    writer_proc = start_video_writer(video_tmp, w, h, max(fps / stride, 1))
                writer_proc.stdin.write(frame.tobytes())
            done = min((i + 1) / expected, 1.0)
            progress.progress(done, text=f"Frame {frame_no} of {total} · {len(rows)} detections")

        if writer_proc is not None:
            writer_proc.stdin.close()
            ok = writer_proc.wait() == 0
            writer_proc = None
            if ok:
                video_tmp.rename(base.with_suffix(".mp4"))
            else:
                st.warning("Couldn't save the annotated video (ffmpeg failed).")
                video_tmp.unlink(missing_ok=True)

        pd.DataFrame(rows, columns=["frame", "time", "object", "confidence"]).to_csv(
            base.with_suffix(".csv"), index=False)
        base.with_suffix(".json").write_text(json.dumps({"clip": str(clip), **settings}))
    except BaseException:
        if writer_proc is not None:
            writer_proc.kill()
            writer_proc.wait()
        video_tmp.unlink(missing_ok=True)
        raise
    finally:
        progress.empty()
    delete_old_runs()


# ---------- Choose a clip ----------
cams = list(CAMERAS)
default_cam = st.session_state.get("selected_camera", cams[0])

c1, c2, c3 = st.columns(3)
cam = c1.selectbox("Camera", cams, index=cams.index(default_cam), format_func=display_name)
day = day_picker(c2, cam)
if day is None:
    st.info("No videos for this camera yet.")
    st.stop()
st.session_state.selected_camera = cam
st.session_state.selected_day = day

clips, _ = clips_for_day(cam, day)
if not clips:
    st.info("No videos for this camera on this day.")
    st.stop()

preselected = st.session_state.get("detect_clip")  # set by the Videos page
index = clips.index(Path(preselected)) if preselected and Path(preselected) in clips else 0
clip = c3.selectbox("Clip", clips, index=index, format_func=clock)
st.session_state.detect_clip = str(clip)

# ---------- Settings ----------
models = available_models()
if not models:
    st.error(f"No YOLO models found in {VISION}.")
    st.stop()

with st.form("settings"):
    m1, m2 = st.columns(2)
    model_path = m1.selectbox("Model", models, format_func=lambda p: p.name)
    model = load_model(str(model_path))
    names = model.names  # {id: name}
    classes = m2.multiselect(
        "Objects to look for (leave empty for all)",
        list(names.values()),
        default=[n for n in DEFAULT_CLASSES if n in names.values()],
    )

    s1, s2, s3 = st.columns(3)
    conf = s1.slider("Minimum confidence", 0.05, 0.95, 0.5, 0.05,
                     help="Lower finds more objects but also more false alarms.")
    stride = s2.slider("Check every Nth frame", 1, 30, 5,
                       help="1 checks every frame (slowest, most thorough).")
    iou = s3.slider("Overlap threshold (IoU)", 0.1, 0.9, 0.7, 0.05,
                    help="Lower merges overlapping boxes more aggressively.")
    save_video = st.checkbox("Save annotated video", value=True)
    submitted = st.form_submit_button("▶️ Run detection", type="primary")

name_to_id = {v: k for k, v in names.items()}
settings = {
    "model": model_path.name,
    "conf": conf,
    "stride": stride,
    "iou": iou,
    "classes": sorted(name_to_id[n] for n in classes) or None,
    "save_video": save_video,
}
tag = hashlib.sha1(json.dumps([str(clip), settings], sort_keys=True).encode()).hexdigest()[:10]
base = OUT_DIR / f"{cam}_{clip.stem}_{tag}"

if submitted:
    if not base.with_suffix(".csv").exists():  # same clip + same settings: reuse the earlier result
        lock = run_lock()
        if not lock.acquire(blocking=False):
            with st.spinner("Waiting for another detection to finish…"):
                lock.acquire()
        try:
            run_detection(model, clip, settings, base)
        finally:
            lock.release()
    st.session_state.detect_result = str(base)

# ---------- Results ----------
result = st.session_state.get("detect_result")
if not result or not Path(result).with_suffix(".csv").exists():
    st.stop()

result = Path(result)
info = json.loads(result.with_suffix(".json").read_text())
rows = pd.read_csv(result.with_suffix(".csv"))

st.divider()
st.subheader(f"Results · {clock(Path(info['clip']))}")
st.caption(
    f"{info['model']} · confidence ≥ {info['conf']} · every {info['stride']} frame(s) · "
    f"IoU {info['iou']}"
)
if result != base:
    st.caption("ℹ️ Showing an earlier run. Press **Run detection** to apply the current settings.")

video = result.with_suffix(".mp4")
player, table = st.columns([3, 2])
with player:
    st.video(str(video) if video.exists() else info["clip"])
with table:
    if rows.empty:
        st.info("Nothing detected with these settings.")
    else:
        summary = (
            rows.groupby("object")
            .agg(detections=("confidence", "size"), max_confidence=("confidence", "max"),
                 first_seen=("time", "min"), last_seen=("time", "max"))
            .sort_values("detections", ascending=False)
            .reset_index()
        )
        summary["first_seen"] = summary["first_seen"].map(mmss)
        summary["last_seen"] = summary["last_seen"].map(mmss)
        st.dataframe(summary, hide_index=True, use_container_width=True)
        with st.expander(f"All detections ({len(rows)})"):
            st.dataframe(rows, hide_index=True, use_container_width=True)
        st.download_button("⬇️ Download CSV", rows.to_csv(index=False),
                           file_name=f"{result.name}.csv", mime="text/csv")