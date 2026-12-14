"""Find objects in camera clips with YOLO.

By default this runs forever: it works through every clip that hasn't been analyzed yet
(newest first, so fresh uploads aren't stuck behind an old backlog), then keeps checking
for new uploads every SCAN_EVERY seconds.

    python detect.py          # watch mode (what the systemd service runs)
    python detect.py --once   # analyze whatever is waiting right now, then exit
"""
import argparse
import csv
import re
import subprocess
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import cv2
from ultralytics import YOLO

CAMERAS = {"camera1": Path("/home/camera1"), "camera2": Path("/home/camera2")}
RESULTS = Path("/srv/cameras/results")
SUMMARY = RESULTS / "detections.csv"
RUNS_LOG = RESULTS / "runs.csv"
MODEL = "/opt/dashboard/vision/yolo26n_ncnn_model"
STRIDE = 5                          # check every 5th frame
MIN_AGE = 120                       # skip files modified in the last 2 minutes (still uploading)
CONF = 0.5                          # minimum confidence to keep a detection
CLASSES = [0, 1, 2, 3, 7, 15, 16]   # person, bicycle, car, motorcycle, truck, cat, dog (None = all)
SAVE_VIDEO = True                   # save annotated videos with bounding boxes
VIDEO_WIDTH = 1280                  # max width of annotated videos (keeps files small)
SCAN_EVERY = 30                     # seconds between checks for new clips

time_pattern = re.compile(r"_(\d{14})\.mp4$")


def log(msg):
    print(msg, flush=True)


def clip_time(path):
    m = time_pattern.search(path.name)
    return datetime.strptime(m.group(1), "%Y%m%d%H%M%S") if m else ""


def duration(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s" if h else f"{m}m {s}s"


def source_fps(clip):
    cap = cv2.VideoCapture(str(clip))
    fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    return fps if fps and fps > 0 else 15


def start_video_writer(path, width, height, fps):
    """Pipe raw frames into ffmpeg to produce a browser-playable H.264 MP4."""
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


def clean_leftovers():
    """Remove half-written files from a run that was stopped mid-clip (reboot, restart)."""
    if not RESULTS.exists():
        return
    for pattern in ("*.tmp", "*.part.mp4"):
        for p in RESULTS.rglob(pattern):
            p.unlink(missing_ok=True)


def pending_clips():
    """Clips that are fully uploaded but not analyzed yet, newest first."""
    now = time.time()
    found = []
    for cam, root in CAMERAS.items():
        for clip in root.rglob("*.mp4"):
            out = RESULTS / cam / clip.relative_to(root).with_suffix(".csv")
            if out.exists() or out.with_suffix(".failed").exists():
                continue
            try:
                mtime = clip.stat().st_mtime
            except FileNotFoundError:
                continue
            if now - mtime >= MIN_AGE:
                found.append((mtime, cam, clip, out))
    found.sort(key=lambda item: item[0], reverse=True)
    return [(cam, clip, out) for _, cam, clip, out in found]


def analyze(model, clip, out):
    """Run detection on one clip. Returns (frames, inference ms, {object: [count, max conf]})."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    video_out = out.with_suffix(".mp4")
    video_tmp = out.with_suffix(".part.mp4")

    frames = 0
    infer_ms = 0.0
    seen = defaultdict(lambda: [0, 0.0])
    writer_proc = None
    out_fps = max(source_fps(clip) / STRIDE, 1)  # keeps the annotated video at real-time speed

    try:
        with open(tmp, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["frame", "object", "confidence"])
            results = model.predict(str(clip), stream=True, vid_stride=STRIDE, verbose=False,
                                    conf=CONF, classes=CLASSES)
            for i, r in enumerate(results):
                frames += 1
                infer_ms += r.speed["inference"]
                for box in r.boxes:
                    name, conf = r.names[int(box.cls)], float(box.conf)
                    writer.writerow([i * STRIDE, name, round(conf, 2)])
                    seen[name][0] += 1
                    seen[name][1] = max(seen[name][1], conf)

                if SAVE_VIDEO:
                    frame = r.plot(line_width=2)  # frame with boxes and labels drawn
                    if writer_proc is None:
                        h, w = frame.shape[:2]
                        writer_proc = start_video_writer(video_tmp, w, h, out_fps)
                    writer_proc.stdin.write(frame.tobytes())

        if writer_proc is not None:
            writer_proc.stdin.close()
            ok = writer_proc.wait() == 0
            writer_proc = None
            if ok:
                video_tmp.rename(video_out)
            else:
                log(f"  ffmpeg failed for {clip.name}")
                video_tmp.unlink(missing_ok=True)

        tmp.rename(out)  # only marked "done" once fully processed
    except BaseException:
        if writer_proc is not None:
            writer_proc.kill()
            writer_proc.wait()
        tmp.unlink(missing_ok=True)
        video_tmp.unlink(missing_ok=True)
        raise

    return frames, infer_ms, seen


def append_summary(cam, clip, seen):
    new = not SUMMARY.exists() or SUMMARY.stat().st_size == 0
    with open(SUMMARY, "a", newline="") as f:
        summary = csv.writer(f)
        if new:
            summary.writerow(["camera", "clip", "time", "object", "detections", "max_confidence"])
        for name, (count, conf) in seen.items():
            summary.writerow([cam, str(clip), clip_time(clip), name, count, round(conf, 2)])


class Batch:
    """Stats for one stretch of work (from finding new clips until the queue is empty)."""

    def __init__(self):
        self.started = datetime.now()
        self.t0 = time.perf_counter()
        self.clips = self.frames = self.failed = 0
        self.infer_ms = 0.0

    def finish(self):
        secs = time.perf_counter() - self.t0
        avg_total_ms = secs / self.frames * 1000 if self.frames else 0
        avg_infer_ms = self.infer_ms / self.frames if self.frames else 0

        log("--- Batch summary ---")
        log(f"Clips processed:   {self.clips}" + (f" ({self.failed} failed)" if self.failed else ""))
        log(f"Frames analyzed:   {self.frames}")
        log(f"Run time:          {duration(secs)}")
        if self.frames:
            log(f"Avg per frame:     {avg_total_ms:.0f} ms total, {avg_infer_ms:.0f} ms inference only")
            log(f"Avg per clip:      {secs / self.clips:.1f}s")

        new_log = not RUNS_LOG.exists()
        with open(RUNS_LOG, "a", newline="") as f:
            w = csv.writer(f)
            if new_log:
                w.writerow(["started", "model", "stride", "clips", "frames",
                            "total_secs", "avg_total_ms", "avg_infer_ms"])
            w.writerow([self.started.isoformat(timespec="seconds"), Path(MODEL).name, STRIDE,
                        self.clips, self.frames, round(secs, 1),
                        round(avg_total_ms), round(avg_infer_ms)])


def run_clip(model, cam, clip, out, batch):
    if out.exists() or not clip.exists():
        return
    start = time.perf_counter()
    try:
        frames, infer_ms, seen = analyze(model, clip, out)
    except Exception as e:
        # Mark it so a broken clip isn't retried forever. Delete the .failed file to retry.
        log(f"  FAILED {cam} {clip.name}: {e!r}")
        try:
            out.with_suffix(".failed").write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S} {e!r}\n")
        except OSError:
            pass
        batch.failed += 1
        return

    secs = time.perf_counter() - start
    append_summary(cam, clip, seen)

    batch.clips += 1
    batch.frames += frames
    batch.infer_ms += infer_ms
    ms_per_frame = secs / frames * 1000 if frames else 0
    found = {k: v[0] for k, v in seen.items()} or "nothing"
    log(f"[{batch.clips}] {cam} {clip.name}: {frames} frames in {secs:.1f}s "
        f"({ms_per_frame:.0f} ms/frame) -> {found}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="analyze waiting clips, then exit")
    args = parser.parse_args()

    RESULTS.mkdir(parents=True, exist_ok=True)
    clean_leftovers()

    t = time.perf_counter()
    model = YOLO(MODEL)
    log(f"Model loaded in {time.perf_counter() - t:.1f}s ({MODEL})")

    if args.once:
        batch = Batch()
        for cam, clip, out in pending_clips():
            run_clip(model, cam, clip, out, batch)
        batch.finish()
        return

    log(f"Watching {', '.join(str(p) for p in CAMERAS.values())} (checking every {SCAN_EVERY}s)")
    queue, last_scan, batch = [], 0.0, None
    while True:
        # Re-scan when the queue is empty, and also every SCAN_EVERY seconds while working
        # through a backlog, so a fresh upload jumps ahead of older clips.
        if not queue or time.monotonic() - last_scan >= SCAN_EVERY:
            queue = pending_clips()
            last_scan = time.monotonic()
            if queue and batch is None:
                log(f"{len(queue)} clip(s) waiting")
                batch = Batch()

        if not queue:
            if batch is not None:
                batch.finish()
                batch = None
            time.sleep(SCAN_EVERY)
            continue

        cam, clip, out = queue.pop(0)
        run_clip(model, cam, clip, out, batch)


if __name__ == "__main__":
    main()