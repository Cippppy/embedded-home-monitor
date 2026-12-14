"""
teensy_routes.py -- Flask blueprint that exposes the Teensy node's data to your dashboard.

In your existing Flask app:
    from teensy_routes import teensy_bp
    app.register_blueprint(teensy_bp)

Endpoints:
    GET /api/teensy/latest                -> current motion state, sound level, online flag
    GET /api/teensy/history?minutes=60    -> status samples + motion events for charts
"""
import os
import sqlite3
import time

from flask import Blueprint, jsonify, request

DB_PATH = os.path.expanduser(os.environ.get("TEENSY_DB", "/opt/dashboard/nodes/teensy.db"))
OFFLINE_AFTER_S = 10      # node reports every 2 s

teensy_bp = Blueprint("teensy", __name__)


def _db():
    con = sqlite3.connect(DB_PATH, timeout=5)
    con.row_factory = sqlite3.Row
    return con


@teensy_bp.get("/api/teensy/latest")
def teensy_latest():
    with _db() as con:
        st = con.execute("SELECT * FROM status ORDER BY ts DESC LIMIT 1").fetchone()
        last_motion = con.execute(
            "SELECT ts FROM motion_events WHERE state=1 ORDER BY ts DESC LIMIT 1").fetchone()
    now = time.time()
    return jsonify({
        "online": bool(st) and now - st["ts"] < OFFLINE_AFTER_S,
        "last_seen": st["ts"] if st else None,
        "motion": st["motion"] if st else None,
        "sound_pp": st["sound_pp"] if st else None,
        "sound_rms": st["sound_rms"] if st else None,
        "uptime_s": st["uptime_s"] if st else None,
        "last_motion": last_motion["ts"] if last_motion else None,
    })


@teensy_bp.get("/api/teensy/history")
def teensy_history():
    minutes = min(max(request.args.get("minutes", 60, type=int), 1), 7 * 24 * 60)
    since = time.time() - minutes * 60
    with _db() as con:
        status = con.execute(
            "SELECT ts, motion, sound_pp, sound_rms FROM status WHERE ts >= ? ORDER BY ts",
            (since,)).fetchall()
        motion = con.execute(
            "SELECT ts, state FROM motion_events WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
    return jsonify({
        "status": [dict(r) for r in status],
        "motion_events": [dict(r) for r in motion],
    })
    