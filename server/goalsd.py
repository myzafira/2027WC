#!/usr/bin/env python3
"""goalsd: 2027 Goals engine for a home PC (Windows/Linux). Python 3.9+, no third-party packages.

Runs: SQLite storage, progress engine, alert scheduler, Telegram sender (optional poller),
mobile dashboard, JSON API for Hermes, one-way sync to a Google Sheet (via Apps Script sink).
Usage:  python goalsd.py serve | cmd "/status" | init
"""
import hashlib, hmac, json, os, re, sqlite3, sys, threading, time, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("GOALSD_HOME", os.path.join(HERE, "data"))
TZ = timezone(timedelta(hours=7))            # Asia/Bangkok (no DST)
YEAR = 2027
CATS = {"health": "สุขภาพ", "life": "ชีวิต/เวลา", "money": "การเงิน", "work": "งาน"}
PER_YEAR = {"day": 365, "week": 52, "month": 12, "quarter": 4, "year": 1, "once": 1}
MAX_KEYSTONE = 3
COACH = ["แบ่งเป้าใหญ่เป็นก้าวเล็ก แล้วทำก้าวถัดไปวันนี้เลย",
         "ปัญหาคือโอกาส มองหาทรัพยากรที่ยังไม่ได้ใช้ (Tina Seelig)",
         "วางแผน 5 ก้าวข้างหน้า ไม่ใช่แค่ก้าวเดียว (Your Next Five Moves)",
         "ทำ failure résumé: จดสิ่งที่พลาดสัปดาห์นี้และสิ่งที่เรียนรู้"]
ALIASES = {"อ่าน": "l1", "หนังสือ": "l1", "ไดอารี่": "l2", "diary": "l2", "english": "l3", "อังกฤษ": "l3",
           "ออกกำลัง": "h1", "วิ่ง": "h1", "นอน": "h2", "บริจาค": "l4", "ปันผล": "m1", "rmf": "m2", "esg": "m3", "app": "m6"}
GOAL_COLS = ["id", "cat", "title", "type", "target", "unit", "period", "due", "parent", "active", "note", "keystone", "role"]
ALERT_COLS = ["id", "name", "type", "time", "days", "goal_id", "param", "text", "enabled", "last_sent"]

_now_override = None
def now():
    return _now_override() if _now_override else datetime.now(TZ)
def ms(dt): return int(dt.timestamp() * 1000)
def rnd(x): return int(x + 0.5) if x >= 0 else -int(-x + 0.5)
def today_str(): return now().strftime("%Y-%m-%d")
def fnum(n):
    n = float(n); return str(int(n)) if n == int(n) else ("%.1f" % n)

# ---------------- config & db ----------------
def load_config():
    os.makedirs(HOME, exist_ok=True)
    p = os.path.join(HOME, "config.json")
    cfg = {"port": 8765, "host": "0.0.0.0", "dash_key": "", "bot_token": "", "owner_chat_id": "", "telegram_poll": False,
           "sheet_sink_url": "", "sheet_sink_key": "", "sync_minutes": 10,
           "google_token_file": "", "sheet_id": ""}
    if os.path.exists(p):
        cfg.update(json.load(open(p, encoding="utf-8-sig")))
    for k in list(cfg):
        v = os.environ.get("GOALSD_" + k.upper())
        if v is not None: cfg[k] = (v.lower() in ("1", "true", "yes")) if isinstance(cfg[k], bool) else (int(v) if isinstance(cfg[k], int) else v)
    if not cfg["dash_key"]:
        cfg["dash_key"] = uuid.uuid4().hex
    save_config(cfg)
    return cfg

def save_config(cfg):
    p = os.path.join(HOME, "config.json")
    try: disk = json.load(open(p, encoding="utf-8-sig"))
    except Exception: disk = {}
    disk.update({k: v for k, v in cfg.items() if os.environ.get("GOALSD_" + k.upper()) is None})
    json.dump(disk, open(p, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

SCHEMA = """
CREATE TABLE IF NOT EXISTS goals(id TEXT PRIMARY KEY, cat TEXT, title TEXT, type TEXT, target REAL, unit TEXT, period TEXT, due TEXT,
  parent TEXT, active INTEGER, note TEXT, keystone INTEGER DEFAULT 0, role TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS log(rid INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, goal_id TEXT, value REAL, note TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS reviews(rid INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, wins TEXT, failure TEXT, lesson TEXT, issue TEXT, next3 TEXT);
CREATE TABLE IF NOT EXISTS decisions(rid INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, title TEXT, optA TEXT, optB TEXT, optC TEXT,
  choice TEXT, why TEXT, review_date TEXT, outcome TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS premortems(id TEXT PRIMARY KEY, ts INTEGER, goal_id TEXT, risk TEXT, response TEXT);
CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY, name TEXT, type TEXT, time INTEGER, days TEXT, goal_id TEXT, param TEXT, text TEXT,
  enabled INTEGER, last_sent TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""

class DB:
    def __init__(self, path):
        self.path, self.lock = path, threading.RLock()
        c = self.c(); c.executescript(SCHEMA); c.close()
    def c(self):
        con = sqlite3.connect(self.path, timeout=30); con.row_factory = sqlite3.Row; return con
    def q(self, sql, args=()):
        with self.lock:
            c = self.c()
            try: return [dict(r) for r in c.execute(sql, args).fetchall()]
            finally: c.close()
    def x(self, sql, args=()):
        with self.lock:
            c = self.c()
            try: c.execute(sql, args); c.commit()
            finally: c.close()

def seed_if_empty(db):
    if db.q("SELECT 1 FROM goals LIMIT 1"): return
    s = json.load(open(os.path.join(HERE, "seed.json"), encoding="utf-8"))
    for r in s["goals"]:
        gid, cat, title, typ, target, unit, period, due, parent, note = r
        db.x("INSERT INTO goals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (gid, cat, title, typ, target, unit, period, due, parent, 1, note,
             1 if gid in s["keystone"] else 0, "lead" if gid in s["lead"] else ""))
    for a in s["alerts"]:
        db.x("INSERT INTO alerts VALUES(?,?,?,?,?,?,?,?,?,?)", (a[0], a[1], a[2], a[3], str(a[4]), a[5], str(a[6]), a[7], 1 if a[8] else 0, ""))

# ---------------- progress engine (port of Code.gs compute_) ----------------
def period_start(period, d):
    x = d.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "day": return x
    if period == "week": return x - timedelta(days=x.weekday())
    if period == "month": return x.replace(day=1)
    if period == "quarter": return x.replace(month=((x.month - 1) // 3) * 3 + 1, day=1)
    return x.replace(month=1, day=1)

def read_goals(db):
    out = []
    for g in db.q("SELECT * FROM goals"):
        g["active"] = bool(g["active"]); g["keystone"] = bool(g["keystone"]); g["role"] = g["role"] or ""
        g["parent"] = g["parent"] or ""; g["due"] = g["due"] or ""; g["target"] = g["target"] or 0
        g["unit"] = g["unit"] or ""; g["note"] = g["note"] or ""
        out.append(g)
    return out

def compute(goals, logs, at):
    kids = {}
    for g in goals:
        if g["parent"] and g["role"] != "lead": kids.setdefault(g["parent"], []).append(g)
    ys = datetime(YEAR, 1, 1, tzinfo=TZ); ye = datetime(YEAR + 1, 1, 1, tzinfo=TZ)
    ysm, yem = ms(ys), ms(ye)
    doy = max(1, min(365, int((at - ys).total_seconds() // 86400) + 1))
    by = {}
    for e in logs: by.setdefault(e["goal_id"], []).append(e)

    def calc(g):
        ls = [e for e in by.get(g["id"], []) if ysm <= e["ts"] < yem]
        r = {"id": g["id"], "pct": 0, "done": False, "cur": 0, "ytd": 0, "ytdTarget": 0, "status": "none"}
        k = kids.get(g["id"])
        if k:
            rs = [calc(c) for c in k if c["active"]]
            r["pct"] = rnd(sum(min(100, c["pct"]) for c in rs) / len(rs)) if rs else 0
            r["done"] = bool(rs) and all(c["done"] for c in rs)
            r["kids"] = len(rs); r["kidsDone"] = sum(1 for c in rs if c["done"])
        elif g["type"] == "binary":
            r["done"] = any(e["value"] > 0 for e in ls); r["pct"] = 100 if r["done"] else 0
        else:
            ps = ms(period_start(g["period"], at)); inp = [e for e in ls if e["ts"] >= ps]
            if g["type"] == "level":
                last = sorted(inp, key=lambda e: -e["ts"])[0]["value"] if inp else 0
                r["cur"] = last; r["pct"] = rnd(100 * last / g["target"]) if g["target"] else 0
                days = {datetime.fromtimestamp(e["ts"] / 1000, TZ).date() for e in ls if e["value"] >= g["target"]}
                r["ytd"] = len(days); r["ytdTarget"] = 365
            else:
                r["cur"] = sum(e["value"] for e in inp); r["pct"] = rnd(100 * r["cur"] / g["target"]) if g["target"] else 0
                r["ytd"] = sum(e["value"] for e in ls); r["ytdTarget"] = g["target"] * PER_YEAR.get(g["period"], 1)
            r["periodDone"] = r["pct"] >= 100
        due = datetime.strptime(g["due"], "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=TZ) if g["due"] else None
        if r["done"]: r["status"] = "done"
        elif at < ys and (r["ytdTarget"] or not due): r["status"] = "pre"   # the year has not started yet
        elif r["ytdTarget"]:
            exp = r["ytdTarget"] * doy / 365; r["expected"] = rnd(exp)
            r["status"] = "ahead" if r["ytd"] >= exp * 0.95 else ("ontrack" if r["ytd"] >= exp * 0.7 else "behind")
        elif due:
            dl = -int(-(due - at).total_seconds() // 86400); r["daysLeft"] = dl
            r["status"] = "behind" if dl < 0 else ("soon" if dl <= 30 else "ontrack")
        return r
    return {g["id"]: calc(g) for g in goals if g["active"]}

def charts(goals, logs, at):
    W, N = 7 * 86400000, 12
    ws = ms(period_start("week", at)); first = ws - (N - 1) * W
    cat_of = {g["id"]: g["cat"] for g in goals}
    weeks = [datetime.fromtimestamp((first + i * W) / 1000, TZ).strftime("%Y-%m-%d") for i in range(N)]
    total = [0] * N; by_cat = {c: [0] * N for c in CATS}
    sums = {g["id"]: [0.0] * N for g in goals}; cnt = {g["id"]: [0] * N for g in goals}
    for e in logs:
        i = (e["ts"] - first) // W
        if i < 0 or i >= N: continue
        total[i] += 1
        c = cat_of.get(e["goal_id"])
        if c: by_cat[c][i] += 1
        if e["goal_id"] in sums: sums[e["goal_id"]][i] += e["value"]; cnt[e["goal_id"]][i] += 1
    series = {}
    for g in goals:
        s = sums[g["id"]]; n = cnt[g["id"]]
        series[g["id"]] = [round(10 * v / n[i]) / 10 if g["type"] == "level" and n[i] else v for i, v in enumerate(s)]
    return {"weeks": weeks, "total": total, "byCat": by_cat, "series": series}

def history(logs, n=15):
    h = {}
    for e in reversed(logs):
        lst = h.setdefault(e["goal_id"], [])
        if len(lst) < n: lst.append(e)
    return h

def heat_data(logs, at, weeks=17):
    """Per-day log counts (overall and per goal) for the last `weeks` weeks, plus streaks."""
    first = period_start("week", at) - timedelta(weeks=weeks - 1); fm = ms(first)
    allc, per, days = {}, {}, set()
    for e in logs:
        d = datetime.fromtimestamp(e["ts"] / 1000, TZ).date(); days.add(d)
        if e["ts"] < fm: continue
        k = d.isoformat(); allc[k] = allc.get(k, 0) + 1
        gd = per.setdefault(e["goal_id"], {}); gd[k] = gd.get(k, 0) + 1
    today = at.date(); cur = 0; d = today if today in days else today - timedelta(days=1)
    while d in days: cur += 1; d -= timedelta(days=1)
    best = run = 0; prev = None
    for d in sorted(days):
        run = run + 1 if prev and (d - prev).days == 1 else 1; best = max(best, run); prev = d
    return {"start": first.date().isoformat(), "weeks": weeks, "all": allc, "goals": per, "streak": cur, "best": best, "activeDays": len(days)}

# ---------- training plan generator (template; goal must be a race with a due date) ----------
def race_plan(race_date, race_km, start, long_start=None, peak_km=None):
    """Weekly template counting back from race day. Mon rest, Tue easy, Wed quality, Thu easy, Fri shakeout/strength, Sat easy, Sun long run.
    Long run grows by at most 2 km a week with a cut-back week every 4th week, then tapers. A generic template, not coaching advice."""
    race_km = float(race_km); full = race_km >= 40; half = 20 <= race_km < 40
    peak = peak_km or (32 if full else 18 if half else 10)
    weeks = max(1, (race_date - start).days // 7 + 1)
    long0 = long_start or round(peak * 0.55)
    taper = [0.8, 0.65, 0.5] if full else [0.7, 0.5] if half else [0.6]      # earliest -> latest
    longs = {}; cur = long0; k = 0
    build_weeks = [w for w in range(weeks) if (weeks - 1 - w) > len(taper)]
    for n, w in enumerate(build_weeks):
        if n % 4 == 3 and len(build_weeks) > 4: longs[w] = (round(cur * 0.7), "สัปดาห์พัก (ลดระยะ)"); continue
        longs[w] = (min(peak, round(cur)), "สะสมระยะ"); cur = min(peak, cur + 2)
    top = max([v[0] for v in longs.values()] or [long0])
    for w in range(weeks):
        left = weeks - 1 - w
        if 1 <= left <= len(taper): longs[w] = (round(top * taper[len(taper) - left]), "ลดโหลด (taper)")
        elif left == 0: longs[w] = (None, "สัปดาห์แข่ง")
    plan = []
    for w in range(weeks):
        mon = race_date - timedelta(days=race_date.weekday()) - timedelta(weeks=weeks - 1 - w)
        lr, label = longs[w]; left = weeks - 1 - w
        base = max(4, round(top * 0.2)); qual = max(5, round(top * 0.25))
        days = {1: ("พักเต็มที่", ""), 2: ("วิ่งเบา", "%d กม. เร็วสบาย คุยได้" % base), 3: ("วิ่งคุณภาพ", "%d กม. มีช่วงเร็ว/เทมโป" % qual),
                4: ("วิ่งเบา", "%d กม." % base), 5: ("เวท/ยืดเหยียด", "30 นาที"), 6: ("วิ่งเบา", "%d กม. หรือ 20 นาที" % max(3, base // 2)),
                7: ("Long Run", "%d กม. ช้ากว่า pace แข่ง" % lr if lr else "")}
        for dow in range(1, 8):
            d = mon + timedelta(days=dow - 1)
            if d < start or d > race_date: continue
            t, det = days[dow]
            if d == race_date: t, det = "🏁 วันแข่ง", "%s กม." % fnum(race_km)
            elif left == 0 and dow in (2, 3, 4): t, det = "วิ่งเบา", "3 กม. + 4 ช่วงเร่งสั้น" if dow == 3 else "3-5 กม. + ยืดเหยียด"
            elif left == 0 and dow >= 5: continue
            elif dow == 7 and not lr: continue
            plan.append({"date": d.isoformat(), "week": w + 1, "phase": label, "title": t, "detail": det})
    return plan

def snapshot(db):
    goals = read_goals(db); logs = db.q("SELECT ts,goal_id,value,note,source FROM log ORDER BY ts")
    alerts = db.q("SELECT * FROM alerts")
    for a in alerts: a["enabled"] = bool(a["enabled"]); a["last_sent"] = (a["last_sent"] or "").lstrip("d")
    return {"year": YEAR, "cats": CATS, "goals": goals, "progress": compute(goals, logs, now()),
            "recent": list(reversed(logs))[:30], "history": history(logs), "heat": heat_data(logs, now()), "doy": max(0, int((now() - datetime(YEAR, 1, 1, tzinfo=TZ)).total_seconds() // 86400) + 1) if now() >= datetime(YEAR, 1, 1, tzinfo=TZ) else 0, "charts": charts(goals, logs, now()), "alerts": alerts,
            "reviews": db.q("SELECT ts,wins,failure,lesson,issue,next3 FROM reviews ORDER BY ts DESC LIMIT 12"),
            "decisions": db.q("SELECT ts,title,optA,optB,optC,choice,why,review_date,outcome FROM decisions ORDER BY ts DESC LIMIT 20"),
            "premortems": db.q("SELECT id,ts,goal_id,risk,response FROM premortems")}

# ---------------- text builders ----------------
def icon(s): return {"done": "✅", "ahead": "🟢", "ontrack": "🟡", "soon": "🟠", "behind": "🔴", "pre": "⏳", "none": "⚪"}.get(s, "⚪")

def keystone_text(snap):
    ks = [g for g in snap["goals"] if g["active"] and g["keystone"]]
    if not ks: return "ยังไม่ได้เลือก keystone (สูงสุด 3 เป้า) ตั้งได้ใน dashboard"
    return "Keystone สัปดาห์นี้ (Rule of Three)\n" + "\n".join(
        "%s %s %d%%" % (icon(snap["progress"].get(g["id"], {}).get("status")), g["title"], min(snap["progress"].get(g["id"], {}).get("pct", 0), 999)) for g in ks)

def summary(snap, title):
    lines = ["%s %s" % (title, today_str()), "", keystone_text(snap)]
    for c, name in CATS.items():
        gs = [g for g in snap["goals"] if g["cat"] == c and g["active"] and not g["parent"]]
        if not gs: continue
        lines.append("\n" + name)
        for g in gs:
            p = snap["progress"][g["id"]]; lines.append("%s %s %d%%" % (icon(p["status"]), g["title"], min(p["pct"], 999)))
    behind = [g for g in snap["goals"] if g["active"] and snap["progress"].get(g["id"], {}).get("status") == "behind"]
    if behind: lines.append("\nต้องเร่ง: " + ", ".join(g["title"] for g in behind[:5]))
    return "\n".join(lines)

def today_text(snap):
    out = ["วันนี้ต้องทำ"]
    for g in snap["goals"]:
        p = snap["progress"].get(g["id"])
        if g["active"] and not g["parent"] and g["period"] == "day" and p and p["pct"] < 100: out.append("• " + g["title"])
        if g["active"] and g["period"] == "week" and p and p["pct"] < 100: out.append("• (สัปดาห์นี้) %s %s/%s" % (g["title"], fnum(p["cur"]), fnum(g["target"])))
    return "\n".join(out)

def coach(g, p):
    if p["status"] == "done": return "ครบแล้ว เยี่ยมมาก! 🎉"
    if p["status"] == "behind": return "ตามอยู่เล็กน้อย: ลองแตกเป็นเป้าย่อยรายสัปดาห์ แล้วทำก้าวแรกวันนี้"
    if p["status"] == "ahead": return "นำแผนอยู่ รักษาจังหวะไว้ 🔥"
    return COACH[now().day % len(COACH)]

def morning_brief(db):
    snap = snapshot(db); soon = []
    for g in snap["goals"]:
        p = snap["progress"].get(g["id"])
        if g["active"] and g["due"] and p and not p["done"] and "daysLeft" in p and 0 <= p["daysLeft"] <= 30:
            soon.append("⏰ %s อีก %d วัน" % (g["title"], p["daysLeft"]))
    nopm = ["⚠️ ยังไม่มี pre-mortem: %s (/premortem %s | ความเสี่ยง | แผนรับมือ)" % (g["title"], g["title"]) for g in snap["goals"]
            if g["active"] and g["due"] and snap["progress"].get(g["id"]) and not snap["progress"][g["id"]]["done"]
            and 0 <= snap["progress"][g["id"]].get("daysLeft", -1) <= 45 and not any(m["goal_id"] == g["id"] for m in snap["premortems"])]
    due_dec = ["🔁 ทบทวนผลการตัดสินใจ: " + d["title"] for d in snap["decisions"] if d["review_date"] and not d["outcome"] and d["review_date"][:10] <= today_str()]
    parts = ["อรุณสวัสดิ์ 🌅\n" + keystone_text(snap), today_text(snap)] + (["\n".join(soon)] if soon else []) + (["\n".join(nopm)] if nopm else []) + (["\n".join(due_dec)] if due_dec else []) + [COACH[now().day % len(COACH)]]
    return "\n\n".join(parts)

def evening_check(db, force=False):
    t = today_text(snapshot(db))
    if len(t.split("\n")) > 1 or force: return "ก่อนนอนเช็คหน่อย 🌙\n" + t + '\nพิมพ์บันทึกได้เลย เช่น "ไดอารี่"'

def behind_alert(db, force=False):
    snap = snapshot(db)
    l = [g for g in snap["goals"] if g["active"] and not g["parent"] and snap["progress"].get(g["id"], {}).get("status") == "behind"]
    if not l: return "ตอนนี้ไม่มีเป้าที่ตามหลัง 🎉" if force else None
    return "🔴 เป้าที่ตามหลัง (%d)\n%s\nเลือกมา 1 เรื่องแล้วทำก้าวแรกวันนี้" % (len(l), "\n".join("• %s %d%%" % (g["title"], snap["progress"][g["id"]]["pct"]) for g in l[:8]))

def deadline_alert(db, days, force=False):
    snap = snapshot(db)
    l = sorted([g for g in snap["goals"] if g["active"] and g["due"] and not snap["progress"].get(g["id"], {}).get("done", True)
                and 0 <= snap["progress"][g["id"]].get("daysLeft", -1) <= days], key=lambda g: snap["progress"][g["id"]]["daysLeft"])
    if not l: return "ไม่มีกำหนดที่ใกล้ถึงใน %d วัน" % days if force else None
    return "⏰ กำหนดใน %d วัน\n%s" % (days, "\n".join("• %s อีก %d วัน" % (g["title"], snap["progress"][g["id"]]["daysLeft"]) for g in l))

def goal_alert(db, goal_id, text, force=False):
    snap = snapshot(db); g = next((x for x in snap["goals"] if x["id"] == goal_id), None)
    if not g: return None
    p = snap["progress"].get(g["id"], {})
    if (p.get("done") or p.get("periodDone")) and not force: return None
    extra = "\nรอบนี้ %s/%s %s" % (fnum(p.get("cur", 0)), fnum(g["target"]), g["unit"]) if g["type"] != "binary" and g["target"] else ""
    return "🔔 " + (text or "อย่าลืม: " + g["title"]) + extra

def fire_alert(db, a, force=False):
    t = a["type"]
    if t == "brief": return morning_brief(db)
    if t == "evening": return evening_check(db, force)
    if t == "weekly": return summary(snapshot(db), "สรุปสัปดาห์") + "\n\nถึงเวลา Sunday review (failure résumé) ตอบด้วย:\n/review ชนะ | พลาด | บทเรียน | ปัญหาที่ต้อง Solve for X | 3 ก้าวถัดไป"
    if t == "monthly": return summary(snapshot(db), "ทบทวนรายเดือน") + "\n\nทบทวน: อะไรได้ผล อะไรต้องปรับ เป้าไหนควรเพิ่ม/ลด/ลบ แก้ได้ที่ dashboard"
    if t == "behind": return behind_alert(db, force)
    if t == "deadline": return deadline_alert(db, int(a.get("param") or 30), force)
    if t == "goal": return goal_alert(db, a.get("goal_id"), a.get("text"), force)
    if t == "custom": return str(a.get("text") or "🔔")

def tick(db):
    """Return list of messages that are due now; marks alerts as sent."""
    n = now(); today = n.strftime("%Y-%m-%d"); wd = n.isoweekday(); minute = n.hour * 60 + n.minute; out = []
    for a in db.q("SELECT * FROM alerts WHERE enabled=1"):
        if str(wd) not in str(a["days"] or "1234567"): continue
        if a["type"] == "monthly" and n.day != 1: continue
        tm = int(a["time"] or 0); tmin = (tm // 100) * 60 + tm % 100
        if minute < tmin or minute > tmin + 180 or a["last_sent"] == "d" + today: continue
        db.x("UPDATE alerts SET last_sent=? WHERE id=?", ("d" + today, a["id"]))
        try:
            m = fire_alert(db, a)
            if m: out.append(m)
        except Exception as e: print("alert", a["id"], e, file=sys.stderr)
    return out

def alerts_text(db):
    D = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]; rows = db.q("SELECT * FROM alerts")
    if not rows: return "ยังไม่มีการแจ้งเตือน"
    def line(a):
        tm = int(a["time"] or 0); ds = str(a["days"] or "1234567")
        return "%s %s %s %02d:%02d (%s)" % ("🟢" if a["enabled"] else "⚪", a["id"], a["name"], tm // 100, tm % 100,
                                           "ทุกวัน" if len(ds) == 7 else " ".join(D[int(d) - 1] for d in ds))
    return "\n".join(line(a) for a in rows) + "\n\nแก้: /alert <id> on|off|HH:mm เช่น /alert a1 06:30"

# ---------------- actions ----------------
def norm(s): return re.sub(r"\s+", "", str(s).lower())

def find_goal(goals, q):
    q = norm(q)
    if not q: return None
    best, bs = None, 0
    for g in goals:
        if not g["active"]: continue
        t = norm(g["title"]); s = 0
        if g["id"] == q: s = 100
        elif q in t: s = 50 + len(q)
        elif t in q: s = 40
        elif g["note"] and q in norm(g["note"]): s = 10
        if s > bs: bs, best = s, g
    return best

def parse_ts(v):
    """None -> now; int/float ms; or 'YYYY-MM-DD[ T]HH:MM[:SS]' / 'YYYY-MM-DD' in local (UTC+7) time."""
    if v in (None, ""): return ms(now())
    if isinstance(v, (int, float)) or str(v).isdigit(): return int(v)
    t = str(v).replace("T", " ")[:19]
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try: return ms(datetime.strptime(t, f).replace(tzinfo=TZ))
        except ValueError: pass
    raise ValueError("bad ts: %s" % v)

def add_log(db, goal_id, value, note="", source="web", ts=None):
    db.x("INSERT INTO log(ts,goal_id,value,note,source) VALUES(?,?,?,?,?)", (parse_ts(ts), goal_id, float(value), note or "", source))

def handle_text(db, text):
    """Rule-based command handler. Returns reply text. Hermes can call this via /api/command or use its own AI and call add_log."""
    text = text.strip(); goals = read_goals(db)
    if re.match(r"^/(start|help)", text):
        return ('คำสั่ง:\n/status ภาพรวม\n/today เป้าวันนี้\n/keystone 3 เป้าหลักของสัปดาห์\n/alerts ดู/ตั้งการแจ้งเตือน\n/goals รายการเป้าหมาย\n'
                '/log <ชื่อเป้า> [ตัวเลข] [โน้ต]\n/luck ask|thank|help <รายละเอียด>\n/review ชนะ | พลาด | บทเรียน | ปัญหา | 3 ก้าวถัดไป\n'
                '/decide เรื่อง | A | B | C | ที่เลือก | เหตุผล\n/premortem <ชื่อเป้า> | ความเสี่ยง | แผนรับมือ\nหรือพิมพ์ธรรมดา เช่น "อ่านจบ 1 เล่ม", "นอน 7.5", "บริจาค 5k"')
    if text.startswith("/status"): return summary(snapshot(db), "ภาพรวม")
    if text.startswith("/today"): return today_text(snapshot(db))
    if text.startswith("/keystone"): return keystone_text(snapshot(db))
    if text.startswith("/goals"): return "\n".join("%s %s" % (g["id"], g["title"]) for g in goals if g["active"])
    if text.startswith("/alerts"): return alerts_text(db)
    m = re.match(r"^/alert\s+(\S+)\s+(\S+)", text)
    if m:
        aid, v = m.group(1), m.group(2).lower()
        if not db.q("SELECT 1 FROM alerts WHERE id=?", (aid,)): return "ไม่พบ id นี้ ดู /alerts"
        if v in ("on", "off"): db.x("UPDATE alerts SET enabled=? WHERE id=?", (1 if v == "on" else 0, aid))
        elif re.match(r"^\d{1,2}:\d{2}$", v): db.x("UPDATE alerts SET time=? WHERE id=?", (int(v.replace(":", "")), aid))
        else: return "ใช้: /alert %s on|off|HH:mm" % aid
        return "อัปเดตแล้ว\n" + alerts_text(db)
    if text.startswith("/luck"):
        lt = re.sub(r"^/luck\s*", "", text); kind = (re.match(r"^(ask|thank|help)", lt, re.I) or [""])[0].lower()
        if not kind: return "ใช้: /luck ask|thank|help <รายละเอียด>"
        add_log(db, "x1", 1, lt, "command"); p = snapshot(db)["progress"].get("x1", {})
        return "บันทึก luck action (%s) แล้ว สัปดาห์นี้ %s/3" % (kind, fnum(p.get("cur", 0)))
    if text.startswith("/review"):
        f = [x.strip() for x in re.sub(r"^/review\s*", "", text).split("|")]
        if len(f) < 3: return "ใช้: /review ชนะ | พลาด | บทเรียน | ปัญหา | 3 ก้าวถัดไป (อย่างน้อย 3 ช่องแรก)"
        db.x("INSERT INTO reviews(ts,wins,failure,lesson,issue,next3) VALUES(?,?,?,?,?,?)", (ms(now()), f[0], f[1], f[2], f[3] if len(f) > 3 else "", f[4] if len(f) > 4 else ""))
        add_log(db, "r1", 1, "weekly review", "command")
        return "บันทึก review แล้ว ✅ บทเรียน: %s%s" % (f[2], "\n3 ก้าวถัดไป: " + f[4] if len(f) > 4 else "")
    if text.startswith("/decide"):
        d = [x.strip() for x in re.sub(r"^/decide\s*", "", text).split("|")]
        if len(d) < 5: return "ใช้: /decide เรื่อง | ตัวเลือก A | B | C | ที่เลือก | เหตุผล"
        rd = (now() + timedelta(days=91)).strftime("%Y-%m-%d")
        db.x("INSERT INTO decisions(ts,title,optA,optB,optC,choice,why,review_date) VALUES(?,?,?,?,?,?,?,?)", (ms(now()), d[0], d[1], d[2], d[3], d[4], d[5] if len(d) > 5 else "", rd))
        return "บันทึกการตัดสินใจแล้ว จะเตือนทบทวนผลวันที่ " + rd
    if text.startswith("/premortem"):
        pm = [x.strip() for x in re.sub(r"^/premortem\s*", "", text).split("|")]
        g = find_goal(goals, pm[0] if pm else "")
        if not g or len(pm) < 3: return "ใช้: /premortem <ชื่อเป้า> | อะไรอาจพัง | แผนรับมือ"
        db.x("INSERT INTO premortems VALUES(?,?,?,?,?)", ("p" + uuid.uuid4().hex[:8], ms(now()), g["id"], pm[1], pm[2]))
        return 'เพิ่ม pre-mortem ให้ "%s" แล้ว' % g["title"]
    t = re.sub(r"^/log\s*", "", text, flags=re.I); t = re.sub(r"^(done|เสร็จ|จบ)\s+", "DONE ", t)
    is_done = t.startswith("DONE "); q = t[5:] if is_done else t; value = 1.0
    m = re.search(r"(-?\d[\d,]*\.?\d*)\s*(k|พัน)?", t, re.I)
    if m and not is_done:
        value = float(m.group(1).replace(",", ""))
        if m.group(2): value *= 1000
        q = t.replace(m.group(0), " ", 1)
    g = None
    for k, gid in ALIASES.items():
        if not g and k in norm(q): g = next((x for x in goals if x["id"] == gid and x["active"]), None)
    g = g or find_goal(goals, re.sub(r"(อ่านจบ|จบ|ทำ|เสร็จ)", "", q))
    if not g: return "หาเป้าหมายไม่เจอ ลอง /goals เพื่อดูชื่อ"
    add_log(db, g["id"], value, text, "command"); p = snapshot(db)["progress"][g["id"]]
    return "บันทึกแล้ว: %s +%s%s\nตอนนี้ %d%%%s\n%s" % (g["title"], fnum(value), " " + g["unit"] if g["unit"] else "", p["pct"],
        " (ควรอยู่ที่ %s %s ต่อปี สะสมแล้ว %s)" % (p["expected"], g["unit"], fnum(p["ytd"])) if p.get("expected") else "", coach(g, p))

def ai_context(db):
    """Compact goal list for an LLM prompt (Hermes). id|title|type(unit)|target/period|progress."""
    snap = snapshot(db)
    return "\n".join("%s|%s|%s%s|เป้า %s/%s|ตอนนี้ %d%%%s" % (g["id"], g["title"], g["type"], "(" + g["unit"] + ")" if g["unit"] else "", fnum(g["target"]), g["period"],
        snap["progress"][g["id"]]["pct"], " รอบนี้=" + fnum(snap["progress"][g["id"]]["cur"]) if snap["progress"][g["id"]].get("cur") else "")
        for g in snap["goals"] if g["active"])

def weekly_digest(db, days=7):
    """Facts for the weekly AI coach (Hermes/Gemini): what happened in the last `days` days, per goal, plus gaps."""
    snap = snapshot(db); at = now(); since = ms(at - timedelta(days=days))
    logs = [e for e in db.q("SELECT ts,goal_id,value,note FROM log ORDER BY ts") if e["ts"] >= since]
    by = {}
    for e in logs: by.setdefault(e["goal_id"], []).append(e)
    byid = {g["id"]: g for g in snap["goals"]}; lines = []; behind = []; quiet = []
    for g in snap["goals"]:
        if not g["active"] or g["parent"]: continue
        p = snap["progress"][g["id"]]; ls = by.get(g["id"], [])
        row = "%s%s|%s|สถานะ=%s|ความคืบหน้า %d%%|บันทึก %d ครั้งใน %d วัน" % ("⭐" if g["keystone"] else "", g["id"], g["title"], p["status"], p["pct"], len(ls), days)
        if g["type"] == "sum" and ls: row += "|รวม %s %s" % (fnum(sum(e["value"] for e in ls)), g["unit"])
        if p.get("daysLeft") is not None and not p.get("done"): row += "|เหลือ %d วันถึงกำหนด" % p["daysLeft"]
        lines.append(row)
        if p["status"] == "behind": behind.append(g["title"])
        if not ls and g["period"] in ("day", "week") and p["status"] != "pre": quiet.append(g["title"])
    notes = ["%s %s: %s" % (datetime.fromtimestamp(e["ts"] / 1000, TZ).strftime("%d/%m"), byid[e["goal_id"]]["title"] if e["goal_id"] in byid else e["goal_id"], e["note"]) for e in logs if e["note"]][-15:]
    rv = snap["reviews"][0] if snap["reviews"] else None
    return {"asOf": at.strftime("%Y-%m-%d %H:%M"), "year": YEAR, "doy": snap.get("doy", 0), "days": days, "total_logs": len(logs),
            "goals": lines, "behind": behind, "no_logs_this_week": quiet, "notes": notes,
            "last_review": rv, "keystone": [g["title"] for g in snap["goals"] if g["active"] and g["keystone"]]}

def plan_for(db, goal_id, km=None, peak=None, start=None, long0=None):
    g = next((x for x in read_goals(db) if x["id"] == goal_id), None)
    if not g or not g["due"]: raise ValueError("เป้าหมายนี้ไม่มีวันกำหนด")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:k|กม)", g["note"] or "", re.I)
    km = float(km) if km else (float(m.group(1)) if m else 42.195)
    race = datetime.strptime(g["due"], "%Y-%m-%d").date()
    start = datetime.strptime(start, "%Y-%m-%d").date() if start else max(now().date(), race - timedelta(weeks=20))
    return {"goal": g["title"], "race": race.isoformat(), "km": km, "start": start.isoformat(),
            "events": race_plan(race, km, start, long_start=float(long0) if long0 else None, peak_km=float(peak) if peak else None)}

def weekly_text(db, days=7):
    d = weekly_digest(db, days)
    out = ["ข้อมูลสรุป %d วันล่าสุด (ณ %s) บันทึกรวม %d ครั้ง" % (days, d["asOf"], d["total_logs"]), "", "รายเป้าหมาย (⭐=Keystone)"] + d["goals"]
    if d["behind"]: out += ["", "ตามหลังแผน: " + ", ".join(d["behind"])]
    if d["no_logs_this_week"]: out += ["ไม่มีบันทึกเลยใน %d วัน: %s" % (days, ", ".join(d["no_logs_this_week"]))]
    if d["notes"]: out += ["", "โน้ตที่เขียนไว้"] + d["notes"]
    if d["last_review"]: out += ["", "ทบทวนครั้งล่าสุด: ชนะ=%s | พลาด=%s | บทเรียน=%s" % (d["last_review"]["wins"], d["last_review"]["failure"], d["last_review"]["lesson"])]
    return "\n".join(out)

# ---------------- API used by the dashboard (same names as Apps Script) ----------------
class API:
    def __init__(self, db): self.db = db
    def apiSnapshot(self): return snapshot(self.db)
    def apiLog(self, goal_id, value, note=""):
        add_log(self.db, goal_id, value, note, "web"); return snapshot(self.db)
    def apiDeleteLog(self, ts, goal_id):
        self.db.x("DELETE FROM log WHERE rid=(SELECT rid FROM log WHERE ts=? AND goal_id=? ORDER BY rid DESC LIMIT 1)", (int(ts), goal_id)); return snapshot(self.db)
    def apiSaveGoal(self, g):
        keystone = g.get("keystone") in (True, "true", 1)
        if keystone and len(self.db.q("SELECT 1 FROM goals WHERE keystone=1 AND active=1 AND id<>?", (g.get("id") or "",))) >= MAX_KEYSTONE:
            raise ValueError("keystone ได้สูงสุด %d เป้า (Rule of Three) เอาของเดิมออกก่อน" % MAX_KEYSTONE)
        gid = g.get("id") or "g" + uuid.uuid4().hex[:8]
        vals = (gid, g.get("cat", "life"), g.get("title", ""), g.get("type", "count"), float(g.get("target") or 0), g.get("unit", ""), g.get("period", "week"),
                g.get("due", ""), g.get("parent", ""), 1 if g.get("active", True) in (True, "true", 1) else 0, g.get("note", ""), 1 if keystone else 0, g.get("role", ""))
        self.db.x("INSERT OR REPLACE INTO goals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", vals); return snapshot(self.db)
    def apiDeleteGoal(self, gid):
        ids = {gid}; ch = True
        while ch:
            ch = False
            for r in self.db.q("SELECT id,parent FROM goals"):
                if r["parent"] in ids and r["id"] not in ids: ids.add(r["id"]); ch = True
        for i in ids: self.db.x("DELETE FROM goals WHERE id=?", (i,))
        return snapshot(self.db)
    def apiSaveReview(self, r):
        self.db.x("INSERT INTO reviews(ts,wins,failure,lesson,issue,next3) VALUES(?,?,?,?,?,?)", (ms(now()), r.get("wins", ""), r.get("failure", ""), r.get("lesson", ""), r.get("issue", ""), r.get("next3", "")))
        add_log(self.db, "r1", 1, "weekly review", "web"); return snapshot(self.db)
    def apiSaveDecision(self, d):
        self.db.x("INSERT INTO decisions(ts,title,optA,optB,optC,choice,why,review_date) VALUES(?,?,?,?,?,?,?,?)", (ms(now()), d.get("title", ""), d.get("optA", ""), d.get("optB", ""), d.get("optC", ""), d.get("choice", ""), d.get("why", ""), d.get("review_date", "")))
        return snapshot(self.db)
    def apiSetDecisionOutcome(self, ts, outcome):
        self.db.x("UPDATE decisions SET outcome=? WHERE ts=?", (outcome, int(ts))); return snapshot(self.db)
    def apiSavePremortem(self, goal_id, risk, response):
        self.db.x("INSERT INTO premortems VALUES(?,?,?,?,?)", ("p" + uuid.uuid4().hex[:8], ms(now()), goal_id, risk, response)); return snapshot(self.db)
    def apiDeletePremortem(self, pid):
        self.db.x("DELETE FROM premortems WHERE id=?", (pid,)); return snapshot(self.db)
    def apiSaveAlert(self, a):
        aid = a.get("id") or "a" + uuid.uuid4().hex[:6]
        old = self.db.q("SELECT last_sent FROM alerts WHERE id=?", (aid,))
        self.db.x("INSERT OR REPLACE INTO alerts VALUES(?,?,?,?,?,?,?,?,?,?)", (aid, a.get("name", ""), a.get("type", "brief"), int(a.get("time") or 0), str(a.get("days") or "1234567"),
            a.get("goal_id", ""), str(a.get("param", "") or ""), a.get("text", ""), 1 if a.get("enabled") in (True, "true", 1) else 0, old[0]["last_sent"] if old else ""))
        return snapshot(self.db)
    def apiDeleteAlert(self, aid):
        self.db.x("DELETE FROM alerts WHERE id=?", (aid,)); return snapshot(self.db)
    def apiTestAlert(self, aid):
        rows = self.db.q("SELECT * FROM alerts WHERE id=?", (aid,))
        if not rows: raise ValueError("ไม่พบกติกานี้")
        m = fire_alert(self.db, rows[0], True)
        if m: TG.send(m)
        return "ok"

# ---------------- Telegram & sync ----------------
class Telegram:
    def __init__(self): self.token = ""; self.owner = ""
    def configure(self, cfg): self.token, self.owner = cfg["bot_token"], str(cfg["owner_chat_id"])
    def call(self, method, payload):
        req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (self.token, method), json.dumps(payload).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read())
    def send(self, text, chat=None):
        chat = chat or self.owner
        if not self.token or not chat: print("[telegram disabled] " + text[:80]); return False
        for i in range(0, len(text), 4000):
            try: self.call("sendMessage", {"chat_id": chat, "text": text[i:i + 4000]})
            except Exception as e: print("telegram send failed:", e, file=sys.stderr); return False
        return True
    def poll_loop(self, db):
        off = 0
        try: self.call("deleteWebhook", {})
        except Exception as e: print("deleteWebhook:", e, file=sys.stderr)
        while True:
            try:
                for u in self.call("getUpdates", {"offset": off, "timeout": 25}).get("result", []):
                    off = u["update_id"] + 1; m = u.get("message") or {}
                    if not m.get("text"): continue
                    cid = str(m["chat"]["id"])
                    if not self.owner: self.send("chat id ของคุณคือ %s\nใส่เป็น owner_chat_id ใน config.json แล้วรีสตาร์ท" % cid, cid)
                    elif cid == self.owner: self.send(handle_text(db, m["text"]))
            except Exception as e: print("poll error:", e, file=sys.stderr); time.sleep(5)
TG = Telegram()

def sync_payload(db):
    s = {"goals": db.q("SELECT * FROM goals"), "log": db.q("SELECT ts,goal_id,value,note,source FROM log ORDER BY ts"),
         "reviews": db.q("SELECT ts,wins,failure,lesson,issue,next3 FROM reviews"), "decisions": db.q("SELECT ts,title,optA,optB,optC,choice,why,review_date,outcome FROM decisions"),
         "premortems": db.q("SELECT id,ts,goal_id,risk,response FROM premortems"), "alerts": db.q("SELECT * FROM alerts")}
    return s

# ---- Google Sheets API (uses an existing OAuth token file, e.g. Hermes's google_token.json; never written back) ----
class GSheet:
    def __init__(self, token_file): self.f = token_file; self.at = ""; self.exp = 0
    def _token(self):
        if self.at and time.time() < self.exp - 60: return self.at
        t = json.load(open(self.f, encoding="utf-8-sig"))
        body = urllib.parse.urlencode({"client_id": t["client_id"], "client_secret": t["client_secret"],
                                       "refresh_token": t["refresh_token"], "grant_type": "refresh_token"}).encode()
        r = json.loads(urllib.request.urlopen(t.get("token_uri", "https://oauth2.googleapis.com/token"), body, timeout=30).read())
        self.at, self.exp = r["access_token"], time.time() + int(r.get("expires_in", 3600)); return self.at
    def call(self, method, url, data=None):
        req = urllib.request.Request(url, json.dumps(data).encode() if data is not None else None, method=method,
                                     headers={"Authorization": "Bearer " + self._token(), "Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=60).read() or b"{}")

SHEET_TABS = ["Progress", "Goals", "Log", "Reviews", "Decisions", "Premortems", "Alerts"]
def sheet_rows(db):
    s = sync_payload(db); snap = snapshot(db); out = {}
    prog = [["id", "หมวด", "เป้าหมาย", "สถานะ", "%", "ทำได้", "เป้า", "หน่วย", "ทั้งปี", "keystone"]]
    for g in snap["goals"]:
        p = snap["progress"].get(g["id"], {})
        prog.append([g["id"], g.get("cat", ""), g.get("title", ""), p.get("status", ""), round(float(p.get("pct", 0) or 0)),
                     p.get("cur", 0), g.get("target", ""), g.get("unit", ""), p.get("ytd", 0), "⭐" if g.get("keystone") else ""])
    out["Progress"] = prog
    for tab, key in (("Goals", "goals"), ("Log", "log"), ("Reviews", "reviews"), ("Decisions", "decisions"), ("Premortems", "premortems"), ("Alerts", "alerts")):
        rows = s[key]; cols = list(rows[0].keys()) if rows else []
        def cell(k, v):
            if k == "ts" and isinstance(v, (int, float)) and v > 1e11: return datetime.fromtimestamp(v / 1000, TZ).strftime("%Y-%m-%d %H:%M")
            return "" if v is None else v
        out[tab] = [cols] + [[cell(k, r[k]) for k in cols] for r in rows]
    return out

def sheet_sync(db, cfg, gs=None):
    gs = gs or GSheet(cfg["google_token_file"]); base = "https://sheets.googleapis.com/v4/spreadsheets"
    if not cfg.get("sheet_id"):
        r = gs.call("POST", base, {"properties": {"title": "เป้าหมาย 2027 (WcMiniPC)", "timeZone": "Asia/Bangkok"},
                                   "sheets": [{"properties": {"title": t}} for t in SHEET_TABS]})
        cfg["sheet_id"] = r["spreadsheetId"]; save_config(cfg)
    sid = cfg["sheet_id"]; rows = sheet_rows(db)
    gs.call("POST", "%s/%s/values:batchClear" % (base, sid), {"ranges": ["'%s'" % t for t in SHEET_TABS]})
    gs.call("POST", "%s/%s/values:batchUpdate" % (base, sid), {"valueInputOption": "RAW",
            "data": [{"range": "'%s'!A1" % t, "values": rows[t]} for t in SHEET_TABS if rows.get(t)]})
    return "https://docs.google.com/spreadsheets/d/" + sid

def sync_once(db, cfg, last_hash=[""]):
    if cfg.get("google_token_file"):
        h = hashlib.sha1(json.dumps(sync_payload(db), sort_keys=True, default=str).encode()).hexdigest()
        if h == last_hash[0]: return False
        try: sheet_sync(db, cfg); last_hash[0] = h; return True
        except Exception as e: print("sheet sync failed:", e, file=sys.stderr); return False
    if not cfg["sheet_sink_url"]: return False
    body = json.dumps(sync_payload(db), ensure_ascii=False, sort_keys=True)
    h = hashlib.sha1(body.encode()).hexdigest()
    if h == last_hash[0]: return False
    url = cfg["sheet_sink_url"] + ("&" if "?" in cfg["sheet_sink_url"] else "?") + "sink=" + cfg["sheet_sink_key"]
    try:
        urllib.request.urlopen(urllib.request.Request(url, body.encode("utf-8"), {"Content-Type": "text/plain"}), timeout=120).read()
        last_hash[0] = h; return True
    except Exception as e: print("sheet sync failed:", e, file=sys.stderr); return False

_ICON = []
def icon_png(size=192):
    """Tiny pure-python PNG: indigo tile with white target rings (home-screen icon)."""
    import struct, zlib
    if _ICON: return _ICON[0]
    cx = cy = size / 2; rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            r = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 / (size / 2)
            if r < 0.14 or 0.34 < r < 0.5 or 0.68 < r < 0.82: px = (255, 255, 255)
            else: px = (79, 70, 229)
            row += bytes(px)
        rows.append(bytes(row))
    def chunk(t, d): c = struct.pack(">I", len(d)) + t + d; return c + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")
    _ICON.append(png); return png

# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    db = None; cfg = None; api = None
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
    def _auth(self, qs):
        k = (qs.get("k") or [""])[0] or self.headers.get("X-Goals-Key", "")
        return hmac.compare_digest(k.encode(), self.cfg["dash_key"].encode())
    def do_GET(self):
        u = urlparse(self.path); qs = parse_qs(u.query)
        if u.path == "/healthz": return self._send(200, "ok", "text/plain")
        if u.path == "/icon.png": return self._send(200, icon_png(), "image/png")
        if not self._auth(qs): return self._send(401, "ต้องมีลิงก์ที่มี ?k=รหัส", "text/plain; charset=utf-8")
        if u.path in ("/", "/index.html"): return self._send(200, open(os.path.join(HERE, "static", "index.html"), "rb").read(), "text/html; charset=utf-8")
        if u.path == "/api/status": return self._send(200, summary(snapshot(self.db), "ภาพรวม"), "text/plain; charset=utf-8")
        if u.path == "/api/context": return self._send(200, ai_context(self.db), "text/plain; charset=utf-8")
        if u.path == "/api/plan":
            try: return self._send(200, json.dumps(plan_for(self.db, (qs.get("goal") or ["h3"])[0], (qs.get("km") or [None])[0], (qs.get("peak") or [None])[0], (qs.get("start") or [None])[0], (qs.get("long") or [None])[0]), ensure_ascii=False))
            except Exception as e: return self._send(400, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        if u.path == "/api/weekly": return self._send(200, weekly_text(self.db), "text/plain; charset=utf-8")
        if u.path == "/api/weekly.json": return self._send(200, json.dumps(weekly_digest(self.db), ensure_ascii=False))
        if u.path == "/api/snapshot": return self._send(200, json.dumps(snapshot(self.db), ensure_ascii=False))
        self._send(404, "not found", "text/plain")
    def do_POST(self):
        u = urlparse(self.path); qs = parse_qs(u.query)
        if not self._auth(qs): return self._send(401, json.dumps({"ok": False, "error": "unauthorized"}))
        try:
            n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
            if u.path == "/api/command": return self._send(200, json.dumps({"ok": True, "reply": handle_text(self.db, body.get("text", ""))}, ensure_ascii=False))
            if u.path == "/api/log":   # for Hermes: {"goal_id":"l1","value":1,"note":"..."}
                add_log(self.db, body["goal_id"], body.get("value", 1), body.get("note", ""), body.get("source", "hermes"), body.get("ts"))
                p = snapshot(self.db)["progress"].get(body["goal_id"], {}); return self._send(200, json.dumps({"ok": True, "progress": p}, ensure_ascii=False))
            if u.path == "/api/notify": return self._send(200, json.dumps({"ok": TG.send(body.get("text", ""))}))
            name = u.path[len("/api/"):]
            if not name.startswith("api") or not hasattr(self.api, name): return self._send(404, json.dumps({"ok": False, "error": "unknown"}))
            data = getattr(self.api, name)(*body.get("args", []))
            self._send(200, json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        except Exception as e:
            self._send(200, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))

def kv_get(db, k, d=""):
    r = db.q("SELECT v FROM kv WHERE k=?", (k,)); return r[0]["v"] if r else d
def kv_set(db, k, v): db.x("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))

def backup(db, cfg, keep=14):
    """Nightly consistent copy of goals.db (sqlite backup API). Extra copy to cfg['backup_dir'] if set."""
    stamp = now().strftime("%Y%m%d"); name = "goals-%s.db" % stamp
    dirs = [os.path.join(HOME, "backups")] + ([cfg["backup_dir"]] if cfg.get("backup_dir") else [])
    done = []
    for d in dirs:
        try:
            os.makedirs(d, exist_ok=True); dst = os.path.join(d, name)
            if os.path.exists(dst): continue
            with db.lock:
                src = db.c(); out = sqlite3.connect(dst)
                try: src.backup(out)
                finally: out.close(); src.close()
            old = sorted(f for f in os.listdir(d) if re.match(r"^goals-\d{8}\.db$", f))
            for f in old[:-keep]:
                try: os.remove(os.path.join(d, f))
                except OSError: pass
            done.append(dst)
        except Exception as e: print("backup", d, e, file=sys.stderr)
    return done

def streak_check(db, days=14, repeat=7):
    """Message when a top-level goal has been 'behind' continuously for >= days (re-sent every `repeat` days)."""
    snap = snapshot(db); t = today_str(); first = json.loads(kv_get(db, "behind_since", "{}")); last = json.loads(kv_get(db, "behind_sent", "{}"))
    cur = {g["id"]: g for g in snap["goals"] if g["active"] and not g["parent"] and snap["progress"].get(g["id"], {}).get("status") == "behind"}
    first = {k: v for k, v in first.items() if k in cur}
    for k in cur: first.setdefault(k, t)
    out = []
    for k, g in cur.items():
        n = (datetime.strptime(t, "%Y-%m-%d") - datetime.strptime(first[k], "%Y-%m-%d")).days
        if n >= days and (k not in last or (datetime.strptime(t, "%Y-%m-%d") - datetime.strptime(last[k], "%Y-%m-%d")).days >= repeat):
            out.append("• %s ตามหลังมา %d วัน (%d%%)" % (g["title"], n, snap["progress"][k]["pct"])); last[k] = t
    kv_set(db, "behind_since", json.dumps(first)); kv_set(db, "behind_sent", json.dumps(last))
    if out: return "🔴 ตามหลังต่อเนื่องเกิน %d วัน\n%s\nเลือก 1 เรื่อง ทำก้าวเล็กสุดวันนี้ หรือปรับเป้าให้สมจริง (แก้ได้ที่ dashboard)" % (days, "\n".join(out))

def daily_jobs(db, cfg):
    """Run once per day after 02:00 (backup) and 09:00 (streak alert)."""
    n = now(); t = today_str()
    if n.hour >= 2 and kv_get(db, "backup_day") != t: kv_set(db, "backup_day", t); backup(db, cfg)
    if n.hour >= 9 and kv_get(db, "streak_day") != t:
        kv_set(db, "streak_day", t); m = streak_check(db)
        if m: TG.send(m)

def scheduler(db, cfg):
    last_sync = 0
    while True:
        try:
            try:  # pick up config.json edits (bot token, owner, sheet) without a restart
                fresh = load_config(); fresh.pop("port", None); fresh.pop("host", None); cfg.update(fresh); TG.configure(cfg)
            except Exception as e: print("config reload:", e, file=sys.stderr)
            for m in tick(db): TG.send(m)
            daily_jobs(db, cfg)
            if time.time() - last_sync > cfg["sync_minutes"] * 60: last_sync = time.time(); sync_once(db, cfg)
        except Exception as e: print("scheduler:", e, file=sys.stderr)
        time.sleep(30)

def main():
    for st in (sys.stdout, sys.stderr):
        try: st.reconfigure(encoding="utf-8", errors="replace")
        except Exception: pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    cfg = load_config(); db = DB(os.path.join(HOME, "goals.db")); seed_if_empty(db); TG.configure(cfg)
    if cmd == "init":
        print("data dir:", HOME); print("dash key:", cfg["dash_key"]); return
    if cmd == "cmd": print(handle_text(db, " ".join(sys.argv[2:]))); return
    if cmd == "backup": print(backup(db, cfg)); return
    if cmd == "sheet": print(sheet_sync(db, cfg)); return
    if cmd == "notify": print(TG.send(" ".join(sys.argv[2:]))); return
    if sys.stdout is None or os.environ.get("GOALSD_LOGFILE"):  # pythonw / Task Scheduler: log to data/goalsd.log
        f = open(os.path.join(HOME, "goalsd.log"), "a", encoding="utf-8", buffering=1); sys.stdout = sys.stderr = f
    Handler.db, Handler.cfg, Handler.api = db, cfg, API(db)
    threading.Thread(target=scheduler, args=(db, cfg), daemon=True).start()
    if cfg["telegram_poll"] and cfg["bot_token"]: threading.Thread(target=TG.poll_loop, args=(db,), daemon=True).start()
    srv = ThreadingHTTPServer((cfg["host"], cfg["port"]), Handler)
    print("goalsd running on http://localhost:%d/?k=%s" % (cfg["port"], cfg["dash_key"])); srv.serve_forever()

if __name__ == "__main__": main()
