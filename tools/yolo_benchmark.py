#!/usr/bin/env python3
"""Measure YOLO speed and person detection on recorded camera clips (for report Section 8).

Run on the Pi inside the project's virtual environment, e.g.:
    /opt/dashboard/venv/bin/python yolo_benchmark.py /home/camera1/2026/12/10/*.mp4

For the "AI detection" test, pass ~20 clips that you know contain a person
and count how many lines say person=YES.
"""
import argparse
import statistics
import subprocess
import time

from ultralytics import YOLO


def cpu_temp():
    try:
        out = subprocess.run(["vcgencmd", "measure_temp"], capture_output=True, text=True).stdout
        return float(out.split("=")[1].split("'")[0])
    except Exception:
        try:
            return int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000
        except Exception:
            return float("nan")


def throttled():
    try:
        return subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True).stdout.strip()
    except Exception:
        return "unknown"


ap = argparse.ArgumentParser()
ap.add_argument("clips", nargs="+")
ap.add_argument("--model", default="/opt/dashboard/vision/yolo26n_ncnn_model", help="same model the service uses")
ap.add_argument("--frames", type=int, default=0, help="max analyzed frames per clip (0 = whole clip)")
ap.add_argument("--stride", type=int, default=5, help="analyze every Nth frame, like detect.py")
ap.add_argument("--imgsz", type=int, default=640)
ap.add_argument("--conf", type=float, default=0.5)
args = ap.parse_args()

model = YOLO(args.model, task="detect")
all_ms, total_frames, total_wall, hits = [], 0, 0.0, 0
print(f"model={args.model} imgsz={args.imgsz} conf={args.conf}  start temp={cpu_temp():.1f} C")
for clip in args.clips:
    t_start, n, person_frames, ms = time.time(), 0, 0, []
    temp0 = cpu_temp()
    for r in model.predict(source=clip, stream=True, verbose=False, imgsz=args.imgsz, conf=args.conf,
                               vid_stride=args.stride):
        n += 1
        ms.append(r.speed["inference"])
        if any(int(c) == 0 for c in r.boxes.cls.tolist()):  # class 0 = person (COCO)
            person_frames += 1
        if args.frames and n >= args.frames:
            break
    wall = time.time() - t_start
    hits += person_frames > 0
    all_ms += ms
    total_frames += n
    total_wall += wall
    print(f"{clip}: frames={n} wall={wall:.1f}s fps={n / wall:.2f} "
          f"infer={statistics.mean(ms):.0f}ms/frame person_frames={person_frames} "
          f"person={'YES' if person_frames else 'no'} temp {temp0:.1f}->{cpu_temp():.1f} C")

print("\n=== SUMMARY ===")
print(f"clips={len(args.clips)}  clips with a person detected={hits}/{len(args.clips)} "
      f"({100 * hits / len(args.clips):.0f}%)")
print(f"frames={total_frames}  mean inference={statistics.mean(all_ms):.0f} ms/frame  "
      f"overall fps={total_frames / total_wall:.2f}")
print(f"end temp={cpu_temp():.1f} C  {throttled()}   (throttled=0x0 means no throttling)")
