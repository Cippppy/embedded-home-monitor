#!/usr/bin/env python3
"""Measure YOLO speed and person detection on recorded camera clips (report Section 8).

Give it clip files and/or folders; folders are searched recursively for *.mp4.
Uses the same model and settings as vision/detect.py by default.

    sudo /opt/dashboard/venv/bin/python yolo_benchmark.py /home/camera1 /home/camera2
    sudo /opt/dashboard/venv/bin/python yolo_benchmark.py /home/camera2 --newest 20
    sudo /opt/dashboard/venv/bin/python yolo_benchmark.py /home/camera1/2026/12/12/*.mp4

sudo is needed because the camera folders belong to the camera accounts.
Writes one row per clip to yolo_benchmark.csv (change with --csv).
"""
import argparse
import csv
import statistics
import subprocess
import sys
import time
from pathlib import Path

from ultralytics import YOLO

# Same defaults as vision/detect.py
MODEL = "/opt/dashboard/vision/yolo26n_ncnn_model"
CLASSES = [0, 1, 2, 3, 7, 15, 16]   # person, bicycle, car, motorcycle, truck, cat, dog


def cpu_temp():
    try:
        return int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000
    except Exception:
        return float("nan")


def throttled():
    try:
        return subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True).stdout.strip()
    except Exception:
        return "throttled=unknown"


def find_clips(paths, newest):
    clips = []
    for p in map(Path, paths):
        if p.is_dir():
            found = sorted(p.rglob("*.mp4"), key=lambda c: c.stat().st_mtime, reverse=True)
            if not found:
                print(f"(no .mp4 files under {p})")
            clips += found[:newest] if newest else found
        elif p.suffix.lower() == ".mp4" and p.exists():
            clips.append(p)
        else:
            print(f"(skipping {p}: not a folder or an existing .mp4)")
    cutoff = time.time() - 120          # skip clips that may still be uploading
    return [c for c in dict.fromkeys(clips) if c.stat().st_mtime < cutoff]


def camera_of(clip):
    for part in clip.parts:
        if part.startswith("camera"):
            return part
    return clip.parent.name


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("paths", nargs="+", help="clip files and/or folders (searched recursively)")
ap.add_argument("--newest", type=int, default=0, help="only the newest N clips from each folder given (0 = all)")
ap.add_argument("--model", default=MODEL)
ap.add_argument("--stride", type=int, default=5, help="analyze every Nth frame (detect.py uses 5)")
ap.add_argument("--conf", type=float, default=0.5, help="minimum confidence (detect.py uses 0.5)")
ap.add_argument("--all-classes", action="store_true", help="look for all 80 COCO classes, not just detect.py's 7")
ap.add_argument("--csv", default="yolo_benchmark.csv", help="per-clip results file")
args = ap.parse_args()

clips = find_clips(args.paths, args.newest)
if not clips:
    sys.exit("No clips found. Check the paths (and use sudo for /home/camera1, /home/camera2).")

model = YOLO(args.model, task="detect")
classes = None if args.all_classes else CLASSES
print(f"{len(clips)} clips | model={Path(args.model).name} stride={args.stride} conf={args.conf} "
      f"| start temp {cpu_temp():.1f} C\n")

rows, all_ms, total_frames, total_wall = [], [], 0, 0.0
with open(args.csv, "w", newline="") as f:
    out = csv.writer(f)
    out.writerow(["camera", "clip", "analyzed_frames", "seconds", "ms_per_frame", "infer_ms",
                  "person_frames", "person_detected", "objects"])
    for i, clip in enumerate(clips, 1):
        t0, n, person_frames, ms, objects = time.time(), 0, 0, [], {}
        try:
            for r in model.predict(source=str(clip), stream=True, verbose=False, conf=args.conf,
                                   vid_stride=args.stride, classes=classes):
                n += 1
                ms.append(r.speed["inference"])
                names = [r.names[int(c)] for c in r.boxes.cls.tolist()]
                for name in names:
                    objects[name] = objects.get(name, 0) + 1
                person_frames += "person" in names
        except Exception as e:  # a broken clip shouldn't stop the run
            print(f"[{i}/{len(clips)}] {clip}: FAILED {e!r}")
            continue
        if n == 0:
            print(f"[{i}/{len(clips)}] {clip}: no frames read")
            continue
        wall = time.time() - t0
        all_ms += ms
        total_frames += n
        total_wall += wall
        cam = camera_of(clip)
        row = [cam, str(clip), n, round(wall, 1), round(wall / n * 1000), round(statistics.mean(ms)),
               person_frames, "YES" if person_frames else "no",
               " ".join(f"{k}:{v}" for k, v in sorted(objects.items(), key=lambda kv: -kv[1]))]
        out.writerow(row)
        f.flush()
        rows.append(row)
        print(f"[{i}/{len(clips)}] {cam} {clip.name}: {n} frames, {row[4]} ms/frame, "
              f"person={row[7]}  {row[8] or '-'}")

print("\n=== SUMMARY ===")
for cam in sorted({r[0] for r in rows}):
    rs = [r for r in rows if r[0] == cam]
    yes = sum(r[7] == "YES" for r in rs)
    print(f"{cam}: {len(rs)} clips, person detected in {yes} ({100 * yes / len(rs):.0f}%)")
if total_frames:
    print(f"all: {len(rows)} clips, {total_frames} analyzed frames, "
          f"mean inference {statistics.mean(all_ms):.0f} ms/frame, "
          f"mean total {total_wall / total_frames * 1000:.0f} ms/frame, "
          f"{total_frames / total_wall:.2f} analyzed frames/s")
print(f"end temp {cpu_temp():.1f} C, {throttled()} (0x0 = never throttled)")
print(f"per-clip results: {Path(args.csv).resolve()}")