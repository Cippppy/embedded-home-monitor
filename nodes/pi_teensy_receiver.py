#!/usr/bin/env python3
"""
pi_teensy_receiver.py -- receives JSON lines from the Teensy 4.1 sensor node
(via its ESP-01 Wi-Fi module) over TCP and stores them in SQLite for the dashboard.

Standard library only, so it runs with the system python3 or your venv.

Settings (environment variables, all optional):
  TEENSY_PORT   TCP port to listen on            (default 5005)
  TEENSY_TOKEN  shared token, must match sketch  (default "change-me")
  TEENSY_DB     SQLite file                      (default ~/sensor_data/teensy.db)
  KEEP_DAYS     days of status rows to keep      (default 7)

Quick test without the Teensy (from any machine on the LAN):
  echo '{"node":"test","token":"change-me","type":"motion","seq":1,"state":1,"age_ms":0}' | nc <pi-ip> 5005
"""
import asyncio
import json
import logging
import os
import sqlite3
import time

HOST = os.environ.get("TEENSY_HOST", "0.0.0.0")
PORT = int(os.environ.get("TEENSY_PORT", "5005"))
TOKEN = os.environ.get("TEENSY_TOKEN", "change-me")
DB_PATH = os.path.expanduser(os.environ.get("TEENSY_DB", "/opt/dashboard/nodes/teensy.db"))
KEEP_DAYS = float(os.environ.get("KEEP_DAYS", "7"))
IDLE_TIMEOUT_S = 30          # node sends status every 2 s; 30 s of silence = dead link
MAX_LINE = 2048

SCHEMA = """
CREATE TABLE IF NOT EXISTS motion_events (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, node TEXT, state INTEGER, seq INTEGER);
CREATE TABLE IF NOT EXISTS status (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, node TEXT, motion INTEGER,
    motion_count INTEGER, sound_pp INTEGER, sound_rms INTEGER,
    uptime_s INTEGER, seq INTEGER, queued INTEGER, dropped INTEGER);
CREATE TABLE IF NOT EXISTS node_log (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, node TEXT, event TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_motion_ts ON motion_events(ts);
CREATE INDEX IF NOT EXISTS ix_status_ts ON status(ts);
"""

log = logging.getLogger("teensy-rx")


def open_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")   # lets Flask read while we write
    db.executescript(SCHEMA)
    db.commit()
    return db


def store(db, msg, now):
    node = str(msg.get("node", "?"))
    kind = msg.get("type")
    if kind == "motion":
        # age_ms = how long the event sat in the Teensy's queue (e.g. during a Wi-Fi drop)
        ts = now - max(0, int(msg.get("age_ms", 0))) / 1000.0
        db.execute("INSERT INTO motion_events(ts,node,state,seq) VALUES (?,?,?,?)",
                   (ts, node, int(msg.get("state", 0)), msg.get("seq")))
        log.info("%s motion %s", node, "ACTIVE" if msg.get("state") else "idle")
    elif kind == "status":
        db.execute(
            "INSERT INTO status(ts,node,motion,motion_count,sound_pp,sound_rms,uptime_s,seq,queued,dropped)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (now, node, msg.get("motion"), msg.get("motion_count"), msg.get("sound_pp"),
             msg.get("sound_rms"), msg.get("uptime_s"), msg.get("seq"),
             msg.get("queued"), msg.get("dropped")))
    elif kind == "hello":
        db.execute("INSERT INTO node_log(ts,node,event,detail) VALUES (?,?,?,?)",
                   (now, node, "hello", "fw " + str(msg.get("fw"))))
        log.info("%s says hello (fw %s)", node, msg.get("fw"))
    else:
        log.warning("unknown message type: %r", kind)
        return
    db.commit()


async def handle_client(reader, writer, db):
    peer = writer.get_extra_info("peername")
    log.info("connection from %s", peer)
    db.execute("INSERT INTO node_log(ts,node,event,detail) VALUES (?,?,?,?)",
               (time.time(), None, "connect", str(peer)))
    db.commit()
    try:
        while True:
            try:
                raw = await asyncio.wait_for(reader.readline(), IDLE_TIMEOUT_S)
            except asyncio.TimeoutError:
                log.warning("%s silent for %d s, closing", peer, IDLE_TIMEOUT_S)
                break
            if not raw:
                break
            if len(raw) > MAX_LINE:
                continue
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                log.warning("bad JSON from %s: %r", peer, raw[:120])
                continue
            if not isinstance(msg, dict) or msg.get("token") != TOKEN:
                log.warning("rejected message from %s (bad token %s)", peer, TOKEN)
                continue
            store(db, msg, time.time())
    except (ConnectionError, asyncio.LimitOverrunError, ValueError) as e:
        log.warning("%s: %s", peer, e)
    finally:
        db.execute("INSERT INTO node_log(ts,node,event,detail) VALUES (?,?,?,?)",
                   (time.time(), None, "disconnect", str(peer)))
        db.commit()
        writer.close()
        log.info("%s disconnected", peer)


async def prune_loop(db):
    while True:
        cutoff = time.time() - KEEP_DAYS * 86400
        n = db.execute("DELETE FROM status WHERE ts < ?", (cutoff,)).rowcount
        db.commit()
        if n:
            log.info("pruned %d old status rows", n)
        await asyncio.sleep(3600)


async def main():
    db = open_db()
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, db), HOST, PORT, limit=MAX_LINE * 2)
    log.info("listening on %s:%d, db=%s", HOST, PORT, DB_PATH)
    asyncio.create_task(prune_loop(db))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main())
    