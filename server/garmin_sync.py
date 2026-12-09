#!/usr/bin/env python3
"""Import Garmin Connect data into goalsd (runs on the same PC).

  python garmin_sync.py login            one-time: asks for Garmin e-mail/password (typed by YOU, never stored) and saves a login token
  python garmin_sync.py sync [--days 3]  import recent workouts + sleep into goalsd (safe to run repeatedly; skips what was imported)

Uses the unofficial `garminconnect` package (pip install garminconnect). Mapping (goal ids from the seed; change MAP to fit):
  h1  ออกกำลังกาย 3 วัน/สัปดาห์    +1 for each day that has a workout of 20+ minutes (walks excluded)
  h6l (นำ) วิ่งสะสม กม./สัปดาห์    +km for each run
  h2  นอนให้พอ (ชม./คืน)           hours slept last night
"""
import getpass, json, os, sys, urllib.request
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("GOALSD_HOME", os.path.join(HERE, "data"))
STORE = os.path.join(DATA, "garmin_tokens"); SEEN = os.path.join(DATA, "garmin_seen.json")
MAP = {"exercise": "h1", "run_km": "h6l", "sleep": "h2"}
RUN_TYPES = {"running", "trail_running", "treadmill_running", "track_running", "virtual_run", "street_running"}
SKIP_TYPES = {"walking", "casual_walking", "speed_walking", "hiking", "yoga_breathing"}
MIN_EXERCISE_SEC = 20 * 60

def cfg():
    c = json.load(open(os.path.join(DATA, "config.json"), encoding="utf-8-sig"))
    return "http://127.0.0.1:%s" % c.get("port", 8765), c["dash_key"]

def call(method, path, body=None):
    base, key = cfg()
    req = urllib.request.Request(base + path, json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None, method=method,
                                 headers={"X-Goals-Key": key, "Content-Type": "application/json; charset=utf-8"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())

def pace(dist_m, sec):
    if not dist_m or not sec: return ""
    p = sec / (dist_m / 1000.0); return "%d:%02d/กม." % (p // 60, round(p % 60) % 60)

def plan(activities, sleep_by_date, history_days, seen):
    """Pure function -> (logs to post, keys to mark as seen). history_days = {goal_id: set of 'YYYY-MM-DD' already logged}."""
    logs, marks, ex_days = [], [], set()
    for a in sorted(activities, key=lambda x: str(x.get("startTimeLocal", ""))):
        aid = "act:%s" % a.get("activityId"); st = str(a.get("startTimeLocal", ""))[:19]
        if not st or aid in seen: continue
        t = (a.get("activityType") or {}).get("typeKey", ""); km = (a.get("distance") or 0) / 1000.0; dur = a.get("duration") or 0; d = st[:10]
        marks.append(aid)
        if t in RUN_TYPES and km > 0:
            logs.append({"goal_id": MAP["run_km"], "value": round(km, 2), "ts": st, "note": "Garmin: วิ่ง %.1f กม. %s" % (km, pace(km * 1000, dur))})
        if dur >= MIN_EXERCISE_SEC and t not in SKIP_TYPES and d not in ex_days and "ex:" + d not in seen:
            ex_days.add(d); marks.append("ex:" + d)
            if d not in history_days.get(MAP["exercise"], set()):
                logs.append({"goal_id": MAP["exercise"], "value": 1, "ts": st, "note": "Garmin: %s %d นาที" % (t or "ออกกำลังกาย", round(dur / 60))})
    for d, hrs in sorted(sleep_by_date.items()):
        if hrs and hrs >= 1 and "sl:" + d not in seen:
            marks.append("sl:" + d)
            if d not in history_days.get(MAP["sleep"], set()):
                logs.append({"goal_id": MAP["sleep"], "value": round(hrs, 1), "ts": d + " 07:00", "note": "Garmin: นอน %.1f ชม." % hrs})
    return logs, marks

def client(login_with_password=False):
    try: from garminconnect import Garmin
    except ImportError: sys.exit("ยังไม่ได้ติดตั้ง: python -m pip install garminconnect")
    if login_with_password:
        email = input("Garmin e-mail: ").strip(); pw = getpass.getpass("Garmin password (พิมพ์แล้วไม่แสดงตัวอักษร): ")
        g = Garmin(email, pw, prompt_mfa=lambda: input("รหัส MFA จาก Garmin (ถ้ามี): ").strip())
    else: g = Garmin()
    os.makedirs(STORE, exist_ok=True); g.login(STORE); return g

def sleep_hours(data):
    """Hours slept from Garmin's sleep payload; tolerant of missing/None fields."""
    dto = (data or {}).get("dailySleepDTO") or {}
    sec = dto.get("sleepTimeSeconds") or sum((dto.get(k) or 0) for k in ("deepSleepSeconds", "lightSleepSeconds", "remSleepSeconds"))
    return (sec or 0) / 3600.0

def fetch(g, days):
    end = date.today(); start = end - timedelta(days=days)
    acts = g.get_activities_by_date(start.isoformat(), end.isoformat()) or []
    sleep = {}; err = None
    for i in range(days + 1):
        d = (end - timedelta(days=i)).isoformat()
        try: sleep[d] = sleep_hours(g.get_sleep_data(d))
        except Exception as e: err = err or "%s: %s" % (type(e).__name__, e)
    print("กิจกรรมที่พบ %d รายการ | ข้อมูลนอนที่พบ %d จาก %d วัน%s" % (len(acts), sum(1 for v in sleep.values() if v), days + 1, (" | error: " + err) if err else ""))
    return acts, sleep

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    if cmd == "login":
        client(True); print("เข้าสู่ระบบ Garmin สำเร็จ เก็บเฉพาะโทเค็นไว้ที่", STORE, "(ไม่เก็บรหัสผ่าน)"); return
    days = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 3
    seen = set(json.load(open(SEEN)) if os.path.exists(SEEN) else [])
    snap = call("GET", "/api/snapshot"); hist = {}
    for gid, lst in (snap.get("history") or {}).items(): hist[gid] = {datetime.fromtimestamp(e["ts"] / 1000).strftime("%Y-%m-%d") for e in lst}
    acts, sleep = fetch(client(), days); logs, marks = plan(acts, sleep, hist, seen)
    for it in logs:
        call("POST", "/api/log", {"goal_id": it["goal_id"], "value": it["value"], "ts": it["ts"], "note": it["note"], "source": "garmin"}); print("+", it["note"])
    seen.update(marks); json.dump(sorted(seen), open(SEEN, "w")); print("นำเข้า %d รายการ" % len(logs))

if __name__ == "__main__": main()
