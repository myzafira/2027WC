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
YEAR = 2027                                  # first year of the plan
YEARS = (2027, 2028, 2029, 2030)             # years the dashboard can plan and review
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
CREATE TABLE IF NOT EXISTS check_items(id TEXT PRIMARY KEY, list TEXT, cadence TEXT, sect TEXT, title TEXT, how TEXT, src TEXT, goal_id TEXT DEFAULT '',
  sort INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS vision(year INTEGER PRIMARY KEY, theme TEXT DEFAULT '', north TEXT DEFAULT '', keystones TEXT DEFAULT '',
  moves TEXT DEFAULT '', notdo TEXT DEFAULT '', identity TEXT DEFAULT '', note TEXT DEFAULT '', ts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ai_notes(rid INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, scope TEXT, year INTEGER, provider TEXT, model TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS check_state(period TEXT, item_id TEXT, state TEXT, note TEXT DEFAULT '', ts INTEGER, PRIMARY KEY(period, item_id));
"""

class DB:
    def __init__(self, path):
        self.path, self.lock = path, threading.RLock()
        c = self.c(); c.executescript(SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(goals)")]
        if "year" not in cols: c.execute("ALTER TABLE goals ADD COLUMN year INTEGER DEFAULT %d" % YEAR)
        if "base" not in cols: c.execute("ALTER TABLE goals ADD COLUMN base TEXT DEFAULT ''")
        c.execute("UPDATE goals SET base=id WHERE base IS NULL OR base=''"); c.commit(); c.close()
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
    seed_checks(db); seed_vision(db)
    if db.q("SELECT 1 FROM goals LIMIT 1"): return
    s = json.load(open(os.path.join(HERE, "seed.json"), encoding="utf-8"))
    for r in s["goals"]:
        gid, cat, title, typ, target, unit, period, due, parent, note = r
        db.x("INSERT INTO goals(%s,year,base) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)" % ",".join(GOAL_COLS), (gid, cat, title, typ, target, unit, period, due, parent, 1, note,
             1 if gid in s["keystone"] else 0, "lead" if gid in s["lead"] else "", YEAR, gid))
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

def eff_year(at=None):
    """The plan year that 'now' belongs to (before 2027 -> 2027, after 2030 -> 2030)."""
    y = (at or now()).year; return min(max(y, YEARS[0]), YEARS[-1])

def norm_year(y):
    try: y = int(y)
    except (TypeError, ValueError): return eff_year()
    return y if y in YEARS else eff_year()

def cur_gid(db, base, year=None):
    """Goal id for a base id (e.g. 'r1') in the given/current year; goals copied to a new year keep their base id."""
    r = db.q("SELECT id FROM goals WHERE year=? AND (id=? OR base=?) ORDER BY active DESC, (id=?) DESC LIMIT 1", (year or eff_year(), base, base, base))
    return r[0]["id"] if r else base

def read_goals(db):
    out = []
    for g in db.q("SELECT * FROM goals"):
        g["active"] = bool(g["active"]); g["keystone"] = bool(g["keystone"]); g["role"] = g["role"] or ""
        g["parent"] = g["parent"] or ""; g["due"] = g["due"] or ""; g["target"] = g["target"] or 0
        g["unit"] = g["unit"] or ""; g["note"] = g["note"] or ""; g["year"] = int(g.get("year") or YEAR); g["base"] = g.get("base") or g["id"]
        out.append(g)
    return out

def compute(goals, logs, at, year=YEAR):
    kids = {}
    for g in goals:
        if g["parent"] and g["role"] != "lead": kids.setdefault(g["parent"], []).append(g)
    ys = datetime(year, 1, 1, tzinfo=TZ); ye = datetime(year + 1, 1, 1, tzinfo=TZ)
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

def year_overview(goals, logs, at):
    out = []
    for y in YEARS:
        gs = [g for g in goals if g["year"] == y]; pr = compute(gs, logs, at, y)
        top = [pr[g["id"]] for g in gs if g["active"] and not g["parent"] and g["id"] in pr]
        out.append({"year": y, "goals": len([g for g in gs if g["active"]]), "pct": rnd(sum(min(100, p["pct"]) for p in top) / len(top)) if top else 0,
                    "done": sum(1 for p in top if p["done"]), "top": len(top)})
    return out

def snapshot(db, year=None):
    year = norm_year(year); at = now()
    allg = read_goals(db); goals = [g for g in allg if g["year"] == year]; ids = {g["id"] for g in goals}
    logs = db.q("SELECT ts,goal_id,value,note,source FROM log ORDER BY ts")
    alerts = db.q("SELECT * FROM alerts")
    for a in alerts: a["enabled"] = bool(a["enabled"]); a["last_sent"] = (a["last_sent"] or "").lstrip("d")
    ys = datetime(year, 1, 1, tzinfo=TZ)
    return {"year": year, "years": list(YEARS), "curYear": eff_year(at), "overview": year_overview(allg, logs, at), "vision": vision_rows(db),
            "cats": CATS, "goals": goals, "progress": compute(goals, logs, at, year),
            "recent": [e for e in reversed(logs) if e["goal_id"] in ids][:30], "history": history(logs), "heat": heat_data(logs, at),
            "doy": min(365, int((at - ys).total_seconds() // 86400) + 1) if at >= ys else 0, "charts": charts(goals, logs, at), "alerts": alerts,
            "reviews": db.q("SELECT ts,wins,failure,lesson,issue,next3 FROM reviews ORDER BY ts DESC LIMIT 12"),
            "decisions": db.q("SELECT ts,title,optA,optB,optC,choice,why,review_date,outcome FROM decisions ORDER BY ts DESC LIMIT 20"),
            "premortems": db.q("SELECT id,ts,goal_id,risk,response FROM premortems"), "checks": check_snapshot(db, year), "ai": ai_public(db, year)}

# ---------------- text builders ----------------
def icon(s): return {"done": "✅", "ahead": "🟢", "ontrack": "🟡", "soon": "🟠", "behind": "🔴", "pre": "⏳", "none": "⚪"}.get(s, "⚪")

def keystone_text(snap):
    ks = [g for g in snap["goals"] if g["active"] and g["keystone"]]
    if not ks: return "ยังไม่ได้เลือก keystone (สูงสุด 3 เป้า) ตั้งได้ใน dashboard"
    return "Keystone สัปดาห์นี้ (เป้าสำคัญสุด 3 เรื่อง ตามกฎ Rule of Three)\n" + "\n".join(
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
    snap = snapshot(db); goal_id = cur_gid(db, goal_id); g = next((x for x in snap["goals"] if x["id"] == goal_id), None)
    if not g: return None
    p = snap["progress"].get(g["id"], {})
    if (p.get("done") or p.get("periodDone")) and not force: return None
    extra = "\nรอบนี้ %s/%s %s" % (fnum(p.get("cur", 0)), fnum(g["target"]), g["unit"]) if g["type"] != "binary" and g["target"] else ""
    return "🔔 " + (text or "อย่าลืม: " + g["title"]) + extra

def fire_alert(db, a, force=False):
    t = a["type"]
    if t == "brief": return morning_brief(db)
    if t == "evening": return evening_check(db, force)
    if t == "weekly": return summary(snapshot(db), "สรุปสัปดาห์") + ai_weekly_tip(db) + "\n\nถึงเวลา Sunday review (ทบทวนประจำสัปดาห์ ดูผล เรียนรู้จากพลาด วางแผนสัปดาห์หน้า): เปิด dashboard แท็บเพิ่มเติม เลือกทำแล้ว/ไม่ทำ/ยัง ในเช็กลิสต์ (มาจากหนังสือ Seelig และ Five Moves) หรือตอบสั้น ๆ ด้วย:\n/review ชนะ | พลาด | บทเรียน | ปัญหาที่ต้อง Solve for X | 3 ก้าวถัดไป"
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
    text = text.strip(); yr = eff_year(); goals = [x for x in read_goals(db) if x["year"] == yr]
    if re.match(r"^/(start|help)", text):
        return ('คำสั่ง:\n/ai <คำถาม> ถาม AI โค้ช (หรือ /ai วันนี้ | ตามหลัง | สัปดาห์ | สิ้นปี | วิสัยทัศน์)\n/status ภาพรวม\n/today เป้าวันนี้\n/keystone 3 เป้าหลักของสัปดาห์\n/alerts ดู/ตั้งการแจ้งเตือน\n/goals รายการเป้าหมาย\n'
                '/log <ชื่อเป้า> [ตัวเลข] [โน้ต]\n/luck ask|thank|help <รายละเอียด>\n/review ชนะ | พลาด | บทเรียน | ปัญหา | 3 ก้าวถัดไป\n'
                '/decide เรื่อง | A | B | C | ที่เลือก | เหตุผล\n/premortem <ชื่อเป้า> | ความเสี่ยง | แผนรับมือ\nหรือพิมพ์ธรรมดา เช่น "อ่านจบ 1 เล่ม", "นอน 7.5", "บริจาค 5k"')
    if text.startswith("/status"): return summary(snapshot(db), "ภาพรวม")
    if re.match(r"^/ai\b", text, re.I):
        q = re.sub(r"^/ai\s*", "", text, flags=re.I).strip(); sc = {"today": "today", "วันนี้": "today", "behind": "behind", "ตามหลัง": "behind", "week": "weekly", "สัปดาห์": "weekly",
              "vision": "vision", "วิสัยทัศน์": "vision", "year": "yearend", "สิ้นปี": "yearend"}.get(q.lower())
        try: return "🤖 " + ai_run(db, sc or ("ask" if q else "today"), None, "" if sc else q)
        except Exception as e: return "🤖 ใช้ AI ไม่ได้: %s\nตั้งค่าได้ที่ dashboard แท็บเพิ่มเติม > AI" % e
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
        lt = re.sub(r"^/luck\s*", "", text); kind = (re.match(r"^(ask|thank|help|give)", lt, re.I) or [""])[0].lower()
        if not kind: return "ใช้: /luck ask|thank|help <รายละเอียด>"
        set_check(db, {"ask": "lk_ask", "thank": "lk_thank", "help": "lk_give", "give": "lk_give"}[kind], "done", re.sub(r"^\w+\s*", "", lt)); p = snapshot(db)["progress"].get(cur_gid(db, "x1"), {})
        return "บันทึก luck action (%s) แล้ว สัปดาห์นี้ %s/3" % (kind, fnum(p.get("cur", 0)))
    if text.startswith("/review"):
        f = [x.strip() for x in re.sub(r"^/review\s*", "", text).split("|")]
        if len(f) < 3: return "ใช้: /review ชนะ | พลาด | บทเรียน | ปัญหา | 3 ก้าวถัดไป (อย่างน้อย 3 ช่องแรก)"
        db.x("INSERT INTO reviews(ts,wins,failure,lesson,issue,next3) VALUES(?,?,?,?,?,?)", (ms(now()), f[0], f[1], f[2], f[3] if len(f) > 3 else "", f[4] if len(f) > 4 else ""))
        add_log(db, cur_gid(db, "r1"), 1, "weekly review", "command"); set_check(db, "rv_w_form", "done", f[2])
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
        if not g and k in norm(q): g = next((x for x in goals if x["base"] == gid and x["active"]), None)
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

# ---------------- multi-year vision 2027-2030 (row year=0 is the long-range picture) ----------------
VISION_FIELDS = ["theme", "north", "keystones", "moves", "notdo", "identity", "note"]
D = "✏️ ร่างจาก Claude (อิงเป้าปี 2027 ของคุณ แก้หรือลบได้ทั้งหมด)\n"
VISION_SEED = {
 0: {"theme": D + "ปี 2030 ฉันแข็งแรงระดับวิ่งมาราธอนต่างประเทศได้สบาย มีรายได้จากปันผลและธุรกิจของตัวเองที่เติบโตทุกปี และสร้างผลงานจาก AI ที่ช่วยคนได้จริง",
     "north": "เป้าใหญ่ที่กล้าฝัน 3 ข้อ (ตั้งเลขเอง):\n1) วิ่ง World Marathon Majors ให้ได้มากที่สุด เริ่มจาก Tokyo 2027 (บางรายการต้องจับฉลากหรือมีเวลาคัดเลือก ตรวจเงื่อนไขล่าสุดก่อนสมัคร)\n2) รายได้ที่ไม่ต้องแลกด้วยเวลา (ปันผล + ธุรกิจ) ต่อปี = ______ บาท ภายในปี 2030\n3) ธุรกิจของตัวเอง 1 ตัวที่มีผู้ใช้จ่ายเงินประจำ ______ คน",
     "keystones": "3 นิสัยที่ต้องอยู่ครบทุกปี: ออกกำลัง 3 วัน/สัปดาห์ · นอน 7 ชม. · อ่าน 1 เล่ม/สัปดาห์",
     "moves": "5 หมากสู่ปี 2030 (เรียงตามลำดับที่ต้องมาก่อน):\n1) ร่างกาย: ฐานแข็งแรงและไม่บาดเจ็บ (ทุกอย่างพึ่งข้อนี้)\n2) ระบบเงินอัตโนมัติ: ลงทุนตามแผนทุกเดือน ไม่พึ่งรายได้แหล่งเดียวเกิน 30%\n3) MyGoodDay: หาให้เจอว่าลูกค้ากลุ่มไหนยอมจ่าย แล้วโตจากตรงนั้น\n4) เลือก 1 เกมใหญ่จากที่ศึกษา (AI, Japan, India, Space, Quantum) แล้วลงลึก\n5) สร้างทีม/พันธมิตรที่ไว้ใจได้ เพื่อให้โตเกินแรงคนเดียว",
     "notdo": "ไม่ลงทุนตามกระแสโดยไม่วิเคราะห์ · ไม่ซ้อมหนักจนเจ็บ · ไม่รับงานที่ไม่ตรงดาวเหนือ",
     "identity": "aspirational résumé ปี 2030 (เขียนเหมือนเกิดขึ้นแล้ว):\n- วิ่งมาราธอนต่างประเทศ __ รายการ รวม Tokyo, Great Wall, ...\n- สร้างและดูแลแอป/ธุรกิจที่มีผู้ใช้ __ คน\n- อ่านหนังสือ 200+ เล่มใน 4 ปี พูดภาษาอังกฤษในงานได้คล่อง\n- บริจาครวม __ บาท"},
 2027: {"theme": D + "ปีวางฐาน: ร่างกาย นิสัย และระบบ", "north": "จบปีด้วยร่างกายที่วิ่งมาราธอนได้หลายรายการโดยไม่เจ็บ และนิสัยประจำวันติดจนไม่ต้องใช้แรงใจ",
        "keystones": "ออกกำลัง 3 วัน/สัปดาห์ · นอน 7 ชม. · อ่าน 1 เล่ม/สัปดาห์", "moves": "1) Tokyo Marathon (มี.ค.)\n2) Great Wall Marathon (พ.ค.)\n3) MyGoodDay รายได้ 5,000/เดือน และผู้ใช้ 100/เดือน\n4) ปันผลและลงทุนตามเป้า\n5) ปลายปีเลือก 1 เกมใหญ่จาก 5 เรื่องที่ศึกษา",
        "notdo": "ไม่เพิ่มเป้าใหม่กลางปีถ้าไม่ตัดของเดิมออก", "identity": "คนที่ทำตามที่ตั้งใจได้ทุกสัปดาห์ แม้สัปดาห์ที่แย่"},
 2028: {"theme": D + "ปีเร่งเครื่อง: เปลี่ยนสิ่งที่เรียนเป็นผลงาน", "north": "สิ่งที่ศึกษาในปี 2027 กลายเป็นผลงาน 1 ชิ้นที่มีคนใช้หรือจ่ายเงิน",
        "keystones": "นิสัย 3 ข้อเดิม (คงไว้) + เลือกเพิ่มได้ไม่เกิน 3 เป้าหลักของปี", "moves": "1) สมัครแข่งรายการใหญ่ของปีตั้งแต่ปลาย 2027 (หลายรายการเปิดรับล่วงหน้าหลายเดือน)\n2) MyGoodDay: ตั้งเป้ารายได้/ผู้ใช้ใหม่จากตัวเลขจริงปี 2027\n3) ลงลึก 1 เกมใหญ่ที่เลือก: โปรเจกต์จริง 1 ชิ้น\n4) ยกระดับ English เป็นการใช้งานจริง (นำเสนอ/เขียน)\n5) ทบทวนพอร์ต: ไม่มีแหล่งรายได้ใดเกิน 30%",
        "notdo": "ไม่เริ่มโปรเจกต์ใหม่เกิน 1 ตัวต่อไตรมาส", "identity": "คนที่ปล่อยผลงานให้คนใช้ ไม่ใช่แค่ศึกษา"},
 2029: {"theme": D + "ปีทวีคูณ: ใช้คนและระบบช่วยโต", "north": "งานหลักเดินได้โดยไม่ต้องใช้แรงฉันคนเดียว (มีทีม พันธมิตร หรือระบบอัตโนมัติ)",
        "keystones": "นิสัย 3 ข้อเดิม + 1 เป้าธุรกิจ + 1 เป้าความสัมพันธ์/ทีม", "moves": "1) หาคนที่ไว้ใจได้ 1-2 คนมาร่วมงาน (Trust = Speed)\n2) ตรวจ Strategy Quadrant ให้ครบ 4 ด้าน\n3) มาราธอนต่างประเทศรายการใหม่\n4) เพิ่มรายได้ที่ไม่ต้องแลกด้วยเวลา\n5) เตรียมก้าวใหญ่ของปี 2030",
        "notdo": "ไม่ทำทุกอย่างเอง", "identity": "ผู้นำที่คนอยากร่วมทีมด้วย"},
 2030: {"theme": D + "ปีเก็บเกี่ยวและก้าวกระโดด", "north": "ภาพปี 2030 ด้านบนเป็นจริง และตั้งภาพ 10 ปีถัดไปได้ชัด",
        "keystones": "นิสัย 3 ข้อเดิม + 2 เป้าที่ทำให้ภาพ 2030 ครบ", "moves": "1) ปิดเป้าใหญ่ที่ยังค้าง\n2) ฉลองและขอบคุณทุกคนที่ช่วยตลอด 4 ปี\n3) เขียน failure résumé 4 ปี หาบทเรียนที่ซ้ำ\n4) ตั้งภาพปี 2035\n5) เลือกเกมใหญ่รอบใหม่",
        "notdo": "ไม่หยุดทบทวนแม้ทุกอย่างดูดี", "identity": "คนที่คิดการใหญ่และทำได้จริงตามแผน"},
}

def seed_vision(db):
    for y, v in VISION_SEED.items():
        db.x("INSERT OR IGNORE INTO vision(year,%s,ts) VALUES(?,?,?,?,?,?,?,?,0)" % ",".join(VISION_FIELDS), (y,) + tuple(v.get(f, "") for f in VISION_FIELDS))

def vision_rows(db):
    rows = {r["year"]: r for r in db.q("SELECT * FROM vision")}
    return [rows.get(y) or dict({"year": y, "ts": 0}, **{f: "" for f in VISION_FIELDS}) for y in (0,) + YEARS]

def clone_year(db, src, dst):
    """Copy the active goals of year src into year dst as a draft (new ids, same base ids, due dates moved by the year gap)."""
    if db.q("SELECT 1 FROM goals WHERE year=? LIMIT 1", (dst,)): raise ValueError("ปี %d มีเป้าอยู่แล้ว" % dst)
    gs = [g for g in read_goals(db) if g["year"] == src and g["active"]]
    if not gs: raise ValueError("ปี %d ยังไม่มีเป้าให้คัดลอก" % src)
    ids = {g["id"]: "y%02d_%s" % (dst % 100, g["base"]) for g in gs}
    if len(set(ids.values())) < len(ids) or db.q("SELECT 1 FROM goals WHERE id IN (%s)" % ",".join("?" * len(ids)), tuple(ids.values())):
        ids = {k: "g" + uuid.uuid4().hex[:8] for k in ids}
    for g in gs:
        due = g["due"]
        if due:
            try: d = datetime.strptime(due, "%Y-%m-%d"); due = d.replace(year=d.year + dst - src).strftime("%Y-%m-%d")
            except ValueError: due = "%d-12-31" % dst
        db.x("INSERT INTO goals(%s,year,base) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)" % ",".join(GOAL_COLS),
             (ids[g["id"]], g["cat"], g["title"], g["type"], g["target"], g["unit"], g["period"], due, ids.get(g["parent"], ""), 1, g["note"],
              1 if g["keystone"] else 0, g["role"], dst, g["base"]))
    return len(gs)

def year_jobs(db):
    """Once-a-year nudges: plan next year (1 Oct), year-end review (15 Dec), new year start (1 Jan, copies goals if the year is empty)."""
    n = now(); y = n.year; out = []
    if n.month >= 10 and y >= YEARS[0] and y + 1 in YEARS and kv_get(db, "nudge_plan_%d" % (y + 1)) != "1":
        kv_set(db, "nudge_plan_%d" % (y + 1), "1")
        out.append("🔭 เริ่มวางเป้าปี %d ได้แล้ว: เปิด dashboard แตะปี %d ที่หัวจอ กด 'คัดลอกเป้าจากปี %d' แล้วปรับ และกรอกวิสัยทัศน์ปีในแท็บเพิ่มเติม\n"
                   "เรื่องที่ต้องจองล่วงหน้า (สมัครแข่ง จับฉลาก ตั๋ว) ทำตั้งแต่ตอนนี้ (Next Five Moves: คิดล่วงหน้าหลายก้าว)" % (y + 1, y + 1, y))
    if n.month == 12 and n.day >= 15 and y in YEARS and kv_get(db, "nudge_yearend_%d" % y) != "1":
        kv_set(db, "nudge_yearend_%d" % y, "1")
        out.append("🎯 ถึงเวลาทบทวนสิ้นปี %d: แท็บเพิ่มเติม > 'ทบทวนสิ้นปีและตั้งเป้าปีหน้า' เลือกทำแล้ว/ไม่ทำ/ยัง ทีละข้อ ใช้เวลา 2-3 ชั่วโมงในที่เงียบ ๆ" % y)
    if y in YEARS and y > YEARS[0] and kv_get(db, "nudge_newyear_%d" % y) != "1":
        kv_set(db, "nudge_newyear_%d" % y, "1"); extra = ""
        if not db.q("SELECT 1 FROM goals WHERE year=? LIMIT 1", (y,)):
            try: extra = "\nยังไม่ได้ตั้งเป้าปี %d ผมคัดลอกเป้าจากปี %d มาให้ %d ข้อเป็นแบบร่าง เข้าไปปรับได้เลย" % (y, y - 1, clone_year(db, y - 1, y))
            except ValueError: pass
        out.append("🎉 สวัสดีปี %d dashboard เปลี่ยนมาเป็นปี %d แล้ว ถ้ายังไม่ได้ทบทวนปี %d แตะปี %d ที่หัวจอเพื่อทำเช็กลิสต์สิ้นปี%s" % (y, y, y - 1, y - 1, extra))
    return out

# ---------------- AI monitor & suggestions (user picks provider + model; keys stay in data/ai.json) ----------------
AI_PROVIDERS = {
 "gemini": {"name": "Google Gemini", "needs_key": True, "key_url": "https://aistudio.google.com/apikey"},
 "openai": {"name": "OpenAI", "needs_key": True, "key_url": "https://platform.openai.com/api-keys"},
 "anthropic": {"name": "Anthropic Claude", "needs_key": True, "key_url": "https://platform.claude.com/settings/keys", "default_model": "claude-opus-5-5"},
 "openrouter": {"name": "OpenRouter (หลายเจ้าในที่เดียว)", "needs_key": True, "key_url": "https://openrouter.ai/keys"},
 "ollama": {"name": "Ollama (รันในเครื่อง ไม่มีค่าใช้จ่าย)", "needs_key": False, "base": "http://127.0.0.1:11434"},
 "custom": {"name": "OpenAI-compatible อื่นๆ (ใส่ URL เอง)", "needs_key": False, "base": ""},
}
AI_SCOPES = {
 "today": "สิ่งที่ควรทำวันนี้: เลือก 3 การกระทำที่สำคัญที่สุดของวันนี้จากตัวเลขจริง (เน้น Keystone และเป้ารายวัน/รายสัปดาห์ที่ยังไม่ครบ) บอกเหตุผลสั้นๆ",
 "behind": "เป้าที่ตามหลังหรือเสี่ยงพลาด: เลือกไม่เกิน 3 เป้าที่น่าห่วงที่สุด ทำ Solve for X ทีละเป้า (อาการ / ต้นเหตุที่น่าจะเป็น / สิ่งที่คุมได้) แล้วเสนอก้าวแก้ 1 ข้อที่เล็กพอทำได้ภายใน 48 ชั่วโมง",
 "weekly": "โค้ชทบทวนวันอาทิตย์: สรุปสัปดาห์จากตัวเลข ชี้ 1 ชัยชนะ 1 ความพลาดที่ควรจดใน failure résumé เสนอ 3 ก้าวของสัปดาห์หน้า และบอกว่าข้อใดในเช็กลิสต์ทบทวน/Luck ที่ควรทำก่อน",
 "yearend": "ทบทวนสิ้นปี: ให้คะแนนภาพรวมของปี ชี้ 3 เรื่องที่ทำได้ดี 3 บทเรียน แล้วเสนอเป้าปีถัดไปแบบบันได (คง/เพิ่ม/ลด/ลบ ทีละหมวด) ที่สอดคล้องกับภาพปี 2030",
 "vision": "วิสัยทัศน์ 2027-2030: อ่านภาพปี 2030 และวิสัยทัศน์รายปี แล้วชี้จุดที่ยังไม่ชัดหรือไม่สอดคล้องกับเป้าที่มี เสนอบันไดเป้าของแต่ละปีถึง 2030 และ 1 เป้าที่ควร 'คิดการใหญ่ขึ้น' พร้อมก้าวแรกที่เริ่มได้เดือนนี้",
 "ask": "ตอบคำถามของผู้ใช้โดยอิงข้อมูลเป้าหมายจริง",
}
AI_SYSTEM = """คุณคือโค้ชเป้าหมายส่วนตัวของผู้ใช้ ตอบเป็นภาษาไทยที่อ่านง่าย กระชับ เป็นกันเอง
หลักที่ใช้: หนังสือของ Tina Seelig (What I Wish I Knew When I Was 20, inGenius, Insight Out, What I Wish I Knew About Luck) และ Your Next Five Moves (Patrick Bet-David)
กติกา:
- อิงตัวเลขและข้อมูลที่ให้มาเท่านั้น ถ้าข้อมูลไม่พอให้บอกตรงๆ ว่าขาดอะไร ห้ามแต่งตัวเลข
- ทุกครั้งที่ใช้ศัพท์จากหนังสือ ให้ใส่คำอธิบายภาษาไทยสั้นๆ ในวงเล็บ เช่น Keystone (เป้าหลักที่ดึงเรื่องอื่นตาม)
- คำแนะนำต้องเป็นก้าวที่ทำได้จริง เล็ก และระบุเวลา
- เรื่องการเงิน: ช่วยเรื่องวินัยและการวางเป้าได้ แต่ห้ามแนะนำให้ซื้อหรือขายหลักทรัพย์ตัวใด
- เรื่องสุขภาพ/การซ้อม: แนะนำแบบทั่วไป และเตือนให้ปรึกษาผู้เชี่ยวชาญเมื่อมีอาการบาดเจ็บ
- ความยาวไม่เกินประมาณ 300 คำ ใช้หัวข้อสั้นและรายการ (markdown แบบง่าย)"""

def ai_path(): return os.path.join(HOME, "ai.json")
def ai_cfg():
    c = {"provider": "", "model": "", "keys": {}, "base": {}, "weekly": True, "chain": []}
    try: c.update(json.load(open(ai_path(), encoding="utf-8-sig")))
    except Exception: pass
    return c
def ai_save_cfg(c):
    tmp = ai_path() + ".tmp"; json.dump(c, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1); os.replace(tmp, ai_path())

def ai_usable(c, prov, model):
    return bool(prov in AI_PROVIDERS and model and (c["keys"].get(prov) or not AI_PROVIDERS[prov]["needs_key"]))

def ai_order(c):
    """Primary model first, then the backup chain (used in order when a model fails, e.g. quota used up)."""
    out = []
    for e in [{"provider": c["provider"], "model": c["model"]}] + list(c.get("chain") or []):
        k = (e.get("provider"), e.get("model"))
        if k[0] and k[1] and k not in [(x["provider"], x["model"]) for x in out]: out.append({"provider": k[0], "model": k[1]})
    return out

def ai_call_chain(system, user, timeout=180):
    c = ai_cfg(); order = [e for e in ai_order(c) if ai_usable(c, e["provider"], e["model"])]
    if not order: raise RuntimeError("ยังไม่ได้ตั้งค่า AI (เลือก provider, model และใส่ key ในแท็บเพิ่มเติม)")
    errs = []
    for e in order:
        try:
            t = ai_call(system, user, e["provider"], e["model"], timeout)
            if t: return t, e, errs
            errs.append("%s: ตอบว่างเปล่า" % e["model"])
        except Exception as x: errs.append("%s: %s" % (e["model"], str(x)[:160]))
    raise RuntimeError("ทุก model ใช้ไม่ได้ · " + " | ".join(errs))

def ai_public(db, year=None):
    """Settings for the dashboard: never includes a key, only whether one is saved and its last 4 characters."""
    c = ai_cfg(); notes = {}
    for r in db.q("SELECT scope,ts,provider,model,text,year FROM ai_notes ORDER BY ts"):
        if r["scope"] in ("today", "behind", "weekly", "yearend") and r["year"] != norm_year(year): continue
        notes[r["scope"]] = r
    prov = {k: dict(v, hasKey=bool(c["keys"].get(k)), keyHint=("…" + c["keys"][k][-4:]) if c["keys"].get(k) else "", baseUrl=c["base"].get(k, v.get("base", "")))
            for k, v in AI_PROVIDERS.items()}
    chain = [dict(e, usable=ai_usable(c, e["provider"], e["model"])) for e in ai_order(c)]
    return {"provider": c["provider"], "model": c["model"], "weekly": bool(c.get("weekly", True)), "providers": prov, "notes": notes,
            "chain": chain, "ready": any(e["usable"] for e in chain)}

def _http_json(url, data=None, headers=None, timeout=120, method=None):
    req = urllib.request.Request(url, json.dumps(data).encode() if data is not None else None, method=method or ("POST" if data is not None else "GET"),
                                 headers=dict({"Content-Type": "application/json", "User-Agent": "goalsd"}, **(headers or {})))
    try: return json.loads(urllib.request.urlopen(req, timeout=timeout).read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        try: msg = json.loads(body).get("error", body); msg = msg.get("message", msg) if isinstance(msg, dict) else msg
        except Exception: msg = body
        raise RuntimeError("%s ตอบกลับ %d: %s" % (urllib.parse.urlparse(url).netloc, e.code, msg))
    except urllib.error.URLError as e: raise RuntimeError("เชื่อมต่อ %s ไม่ได้: %s" % (urllib.parse.urlparse(url).netloc, e.reason))

def _oa_base(prov, c):
    if prov == "openai": return "https://api.openai.com/v1"
    if prov == "openrouter": return "https://openrouter.ai/api/v1"
    b = (c["base"].get("custom") or "").rstrip("/")
    if not b: raise RuntimeError("ใส่ URL ของ provider ก่อน (เช่น http://localhost:1234/v1)")
    return b

def ai_call(system, user, prov=None, model=None, timeout=180):
    c = ai_cfg(); prov = prov or c["provider"]; model = model or c["model"]; key = c["keys"].get(prov, "")
    if prov not in AI_PROVIDERS: raise RuntimeError("ยังไม่ได้เลือก AI provider (ตั้งค่าในแท็บเพิ่มเติม)")
    if not model: raise RuntimeError("ยังไม่ได้เลือก model")
    if AI_PROVIDERS[prov]["needs_key"] and not key: raise RuntimeError("ยังไม่ได้ใส่ API key ของ " + AI_PROVIDERS[prov]["name"])
    if prov == "gemini":
        r = _http_json("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % urllib.parse.quote(model, safe=""),
                       {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": user}]}]},
                       {"x-goog-api-key": key}, timeout)
        cands = r.get("candidates") or []
        if not cands: raise RuntimeError("Gemini ไม่ตอบ: %s" % json.dumps(r.get("promptFeedback", r), ensure_ascii=False)[:200])
        return "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []) if not p.get("thought")).strip()
    if prov == "anthropic":
        r = _http_json("https://api.anthropic.com/v1/messages", {"model": model, "max_tokens": 16000, "system": system,
                       "messages": [{"role": "user", "content": user}]}, {"x-api-key": key, "anthropic-version": "2026-10-21"}, timeout)
        if r.get("stop_reason") == "refusal": raise RuntimeError("Claude ปฏิเสธคำขอนี้")
        return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text").strip()
    if prov == "ollama":
        base = (c["base"].get("ollama") or AI_PROVIDERS["ollama"]["base"]).rstrip("/")
        r = _http_json(base + "/api/chat", {"model": model, "stream": False, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, None, timeout)
        return (r.get("message") or {}).get("content", "").strip()
    h = {"Authorization": "Bearer " + key} if key else {}
    if prov == "openrouter": h["X-Title"] = "goalsd"
    r = _http_json(_oa_base(prov, c) + "/chat/completions", {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, h, timeout)
    ch = r.get("choices") or []
    if not ch: raise RuntimeError("ไม่ได้คำตอบ: %s" % json.dumps(r, ensure_ascii=False)[:200])
    return (ch[0].get("message") or {}).get("content", "").strip()

def ai_models(prov):
    c = ai_cfg(); key = c["keys"].get(prov, "")
    if prov == "gemini":
        if not key: raise RuntimeError("ใส่ API key ก่อน")
        r = _http_json("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", None, {"x-goog-api-key": key}, 30)
        return sorted(m["name"].split("/", 1)[-1] for m in r.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", []))
    if prov == "anthropic":
        if not key: raise RuntimeError("ใส่ API key ก่อน")
        r = _http_json("https://api.anthropic.com/v1/models?limit=100", None, {"x-api-key": key, "anthropic-version": "2026-10-21"}, 30)
        return [m["id"] for m in r.get("data", [])]
    if prov == "ollama":
        base = (c["base"].get("ollama") or AI_PROVIDERS["ollama"]["base"]).rstrip("/")
        return sorted(m["name"] for m in _http_json(base + "/api/tags", None, None, 15).get("models", []))
    h = {"Authorization": "Bearer " + key} if key else {}
    if prov == "openai" and not key: raise RuntimeError("ใส่ API key ก่อน")
    ids = sorted(m["id"] for m in _http_json(_oa_base(prov, c) + "/models", None, h, 30).get("data", []))
    if prov == "openai": ids = [i for i in ids if re.match(r"^(gpt|o\d|chatgpt)", i) and not re.search(r"(audio|realtime|transcribe|tts|image|embedding|search)", i)]
    return ids

def ai_facts(db, scope, year=None):
    """Plain-text facts the model works from (numbers only from the app)."""
    snap = snapshot(db, year); at = now(); y = snap["year"]; byid = {g["id"]: g for g in snap["goals"]}
    o = ["วันนี้: %s (ปีที่กำลังดู %d, ปีปัจจุบัน %d, วันที่ %d ของปี)" % (at.strftime("%Y-%m-%d %A"), y, snap["curYear"], snap["doy"])]
    if scope.startswith("goal:"):
        gid = scope[5:]; g = byid.get(gid)
        if not g: raise RuntimeError("ไม่พบเป้านี้ในปี %d" % y)
        gs = [g] + [x for x in snap["goals"] if x["parent"] == gid]
    else: gs = [g for g in snap["goals"] if g["active"]]
    o.append("\n## เป้าหมาย (id | หมวด | ชื่อ | ชนิด | เป้า/รอบ | สถานะ | ความคืบหน้า)")
    for g in gs:
        p = snap["progress"].get(g["id"], {})
        o.append("%s%s | %s | %s | %s | %s %s/%s | %s | %s%%%s%s%s" % ("⭐" if g["keystone"] else "", g["id"], CATS.get(g["cat"], g["cat"]), g["title"], g["type"], fnum(g["target"]), g["unit"], g["period"],
                 p.get("status", ""), p.get("pct", 0), " | รอบนี้ %s" % fnum(p["cur"]) if p.get("cur") else "", " | ทั้งปี %s/%s (ควรได้ %s)" % (fnum(p.get("ytd", 0)), fnum(p.get("ytdTarget", 0)), p.get("expected", "-")) if p.get("ytdTarget") else "",
                 " | เหลือ %d วัน" % p["daysLeft"] if p.get("daysLeft") is not None else "") + (" | โน้ต: " + g["note"] if g["note"] else ""))
    ids = {g["id"] for g in gs}; since = ms(at - timedelta(days=21 if scope != "yearend" else 366))
    logs = [e for e in db.q("SELECT ts,goal_id,value,note FROM log WHERE ts>=? ORDER BY ts", (since,)) if e["goal_id"] in ids]
    o.append("\n## บันทึกผลล่าสุด (%d รายการ)" % len(logs))
    for e in logs[-60:]: o.append("%s %s +%s %s" % (datetime.fromtimestamp(e["ts"] / 1000, TZ).strftime("%m-%d"), byid.get(e["goal_id"], {}).get("title", e["goal_id"]), fnum(e["value"]), (e["note"] or "")[:80]))
    if scope in ("weekly", "yearend", "behind", "ask", "today"):
        o.append("\n## ทบทวนประจำสัปดาห์ล่าสุด")
        for r in snap["reviews"][:4]: o.append("%s ชนะ=%s | พลาด=%s | บทเรียน=%s | ปัญหา=%s | 3 ก้าว=%s" % (fmt_date(r["ts"])[:10], r["wins"], r["failure"], r["lesson"], r["issue"], r["next3"]))
        ds = [d for d in snap["decisions"] if not d["outcome"]][:5]
        if ds: o.append("\n## การตัดสินใจที่ยังไม่ลงผล\n" + "\n".join("- %s (เลือก %s, ทบทวน %s)" % (d["title"], d["choice"], d["review_date"]) for d in ds))
        cs = snap["checks"]; lists = ("review", "luck") if scope != "yearend" else ("yearend",)
        o.append("\n## เช็กลิสต์ (ทำแล้ว/ไม่ทำ/ยัง)")
        for i in cs["items"]:
            if i["list"] in lists and i["cadence"] in ("week", "year"):
                o.append("- [%s] %s" % (cs["state"].get(i["id"], {}).get("state", "pending"), i["title"]))
    if scope in ("vision", "yearend", "ask"):
        o.append("\n## วิสัยทัศน์ (ปี 0 = ภาพปี 2030)")
        for v in snap["vision"]: o.append("### %s\n%s" % (v["year"] or "ภาพปี 2030", "\n".join("%s: %s" % (f, v[f]) for f in VISION_FIELDS if v.get(f))))
        o.append("\n## ภาพรวมแต่ละปี\n" + "\n".join("%d: %d เป้า คืบหน้าเฉลี่ย %d%%" % (x["year"], x["goals"], x["pct"]) for x in snap["overview"]))
    return "\n".join(o)

def ai_weekly_tip(db):
    c = ai_cfg()
    if not c.get("weekly", True) or not ai_public(db)["ready"]: return ""
    try: t = ai_run(db, "weekly"); return "\n\n🤖 คำแนะนำจาก AI (%s)\n%s" % (db.q("SELECT model FROM ai_notes ORDER BY rid DESC LIMIT 1")[0]["model"], t)
    except Exception as e: return "\n\n🤖 AI ใช้งานไม่ได้รอบนี้: %s" % e

def ai_run(db, scope, year=None, question=""):
    if scope not in AI_SCOPES and not scope.startswith("goal:"): raise ValueError("ไม่รู้จักหัวข้อ " + scope)
    task = AI_SCOPES.get(scope) or "วิเคราะห์เป้านี้เป้าเดียว: สถานะจริงเทียบแผน ความเสี่ยง (Pre-mortem = สมมติว่าพลาดแล้วถามว่าเพราะอะไร) และ 3 ก้าวถัดไปที่ทำได้ภายในสัปดาห์นี้"
    if question: task += "\nคำถาม: " + question
    text, used, errs = ai_call_chain(AI_SYSTEM, "งานของคุณ: %s\n\nข้อมูลจากแอป:\n%s" % (task, ai_facts(db, scope, year)))
    label = used["model"] + (" (สำรอง: ตัวก่อนหน้าใช้ไม่ได้)" if errs else "")
    db.x("INSERT INTO ai_notes(ts,scope,year,provider,model,text) VALUES(?,?,?,?,?,?)", (ms(now()), scope, norm_year(year), used["provider"], label, text))
    db.x("DELETE FROM ai_notes WHERE rid NOT IN (SELECT rid FROM ai_notes ORDER BY ts DESC LIMIT 300)")
    return text

# ---------------- checklists: Sunday review + Luck actions (do / don't / not yet), items from the two books ----------------

# book terms -> one-line Thai explanation (shown under checklist items and in the glossary card)
GLOSSARY = [
 ["Keystone", "เป้าหลักที่สำคัญสุด ทำแล้วดึงเรื่องอื่นตามไปด้วย (ในแอปนี้ตั้งได้สูงสุด 3 เป้า)"],
 ["Rule of Three", "กฎ 3 ข้อ (Seelig): โฟกัสแค่ 3 เรื่องสำคัญต่อช่วงเวลา เพราะคนจำและทำได้ดีที่สุดแค่ 3"],
 ["on-base percentage", "ตัวชี้วัดนำ (Moneyball): ตัวเลขเล็กๆ ที่เกิดบ่อยและทำนายผลใหญ่ได้ เช่น จำนวนวันที่ซ้อม แทนที่จะดูแค่ผลสุดท้าย"],
 ["Moneyball", "แนวคิดบริหารด้วยข้อมูลที่วัดได้จริง แทนความรู้สึกหรือความเคยชิน"],
 ["Solve for X", "หาต้นเหตุจริงของปัญหา: แยกอาการกับสาเหตุ แยกสิ่งที่คุมได้/คุมไม่ได้ แล้วตั้งก้าวแก้ 1 ข้อ"],
 ["failure résumé", "เรซูเม่ความล้มเหลว (Seelig): จดสิ่งที่พลาดพร้อมบทเรียน เพื่อมองความพลาดเป็นข้อมูล ไม่ใช่คำตัดสินตัวเอง"],
 ["Rebound", "การตั้งหลักกลับมาหลังพลาด: ล้มแล้วใช้บทเรียนเด้งกลับ เหมือนแทรมโพลีน"],
 ["ITR", "Investment-Time-Return: เทียบ 3 ทางเลือก ด้านเงิน/เวลาที่ลง ผลตอบแทนที่คาด และความเสียหายกรณีเลวร้ายสุด ก่อนตัดสินใจเรื่องใหญ่"],
 ["Anti-Murphy", "คิดล่วงหน้าตามกฎของเมอร์ฟี (อะไรพังได้ก็จะพัง) ว่าอะไรจะพังแล้วเตรียมแผนรับมือไว้"],
 ["Pre-mortem", "สมมติว่าเป้าล้มเหลวไปแล้ว แล้วย้อนถามว่าเพราะอะไร เพื่อกันไว้ก่อน"],
 ["4G", "4 สิ่งที่ทำให้คนพังในหนังสือ Five Moves: Greed โลภ, Gluttony กินเกินพอดี, Girls/Guys ความสัมพันธ์ที่ทำให้เสียงาน, Gambling เสี่ยงแบบพนัน"],
 ["nonnegotiables", "สิ่งที่ไม่ยอมแลกไม่ว่ากรณีใด (ค่านิยมหลักของเรา)"],
 ["ดาวเหนือ", "North Star (Seelig): เป้าหมายชัดๆ 1 ข้อของช่วงนี้ ที่ใช้ตัดสินว่าจะรับหรือปฏิเสธเรื่องอะไร"],
 ["consigliere", "ที่ปรึกษาคู่ใจ (Five Moves): คนที่เห็นตัวเลขจริงของเราและกล้าพูดความจริง"],
 ["Trust = Speed", "ความไว้วางใจทำให้ทุกอย่างเร็วขึ้น (Five Moves): ยิ่งไว้ใจกัน ยิ่งตัดสินใจและร่วมงานเร็ว"],
 ["Strategy Quadrant", "กรอบ 4 ด้านของธุรกิจ (Five Moves): ระบบ / ขายและพันธมิตร / แคมเปญใหม่ / พัฒนาตัวเองและทีม ใช้ดูว่าด้านไหนถูกละเลย"],
 ["Sweet Spot", "จุดที่ทักษะ × ความหลงใหล × ตลาดต้องการ ซ้อนกัน (Seelig)"],
 ["Personal Identity Audit", "แบบตรวจตัวตน (Five Moves): ตอบตรงๆ ว่าคนมองเราอย่างไร เราอิจฉาใคร อยากเป็นใคร เพื่อรู้ว่าเราเป็นใครจริงๆ"],
 ["Game selection", "เลือกเกมที่เราได้เปรียบ (Five Moves): เลือกตลาด/บทบาทที่จุดแข็งเราตรงกับสิ่งที่ตลาดให้ค่า"],
 ["aspirational résumé", "เรซูเม่ในฝัน: เขียนว่าอีก 5 ปีอยากมีประวัติอะไร แล้วย้อนดูว่าต้องเริ่มอะไรตอนนี้"],
 ["5 หมาก", "5 Moves ahead (Five Moves): คิดล่วงหน้าหลายก้าวเหมือนหมากรุก และเรียงลำดับให้ถูกว่าอะไรต้องมาก่อน"],
 ["Risk-o-Meter", "เครื่องวัดความกล้าเสี่ยง (Seelig): ให้คะแนน 0-10 ใน 5 ด้าน แล้วลองทดลองเล็กๆ เพื่อยืดด้านที่ต่ำสุด"],
 ["Ask for Luck", "ขอโชค (Seelig): ส่งคำขอเล็กๆ สั้นๆ 4 ประโยค ให้หลายคน เพราะบางคนก็จะตอบรับ"],
 ["Appreciate Luck", "ขอบคุณให้เจาะจง (Seelig): เขียนโน้ตถึงคนที่เคยช่วย บอกว่าเขาช่วยอะไรและเกิดผลอย่างไร"],
 ["Give Away Luck", "แบ่งโชคให้คนอื่น (Seelig): แนะนำคนให้รู้จักกัน ชมจริงใจ หรือช่วยโดยไม่หวังผล"],
 ["Stir the pot", "คนโชคดีเพิ่มความสุ่มให้ชีวิตโดยตั้งใจ: ไปที่ใหม่ ทักคนใหม่ ลองสิ่งใหม่"],
 ["professional noticing", "ฝึกสังเกตให้คมเหมือนมืออาชีพ (Seelig): จดสิ่งที่เห็นและโอกาสที่เกือบมองข้าม"],
 ["luck surface area", "พื้นที่ที่โชครับได้ (Seelig): ยิ่งแชร์ว่าเราทำอะไรและต้องการอะไรกับคนมาก โอกาสยิ่งเข้าถึง"],
 ["impostor syndrome", "รู้สึกว่าตัวเองไม่เก่งจริง กลัวถูกจับได้ (Seelig มองว่าเป็นสัญญาณให้ฝึกต่อ ไม่ใช่เหตุให้ถอย)"],
 ["Scaffold", "ใช้ชัยชนะเล็กๆ เป็นนั่งร้านก้าวไปเรื่องที่ใหญ่ขึ้น (Seelig)"],
 ["Luck Plan", "แผน 30 วันสร้างโชคจากหนังสือ Seelig วัดที่การกระทำ ไม่ใช่ผลระยะสั้น"],
 ["Ballast", "ถ่วงเรือ = ค่านิยมหลัก (Seelig): สิ่งที่ทำให้เรือนิ่งในพายุ"],
 ["Not-to-do list", "รายการสิ่งที่จะไม่ทำ: ตัดเรื่องที่ไม่ตรงดาวเหนือออก เพื่อเหลือแรงให้เรื่องสำคัญ"],
 ["Decision audit", "ย้อนดูการตัดสินใจทั้งปี ว่าอันไหนถูก/ผิด และ 'สูตร' คิดแบบไหนที่พลาดซ้ำ (Five Moves บท 4)"],
 ["World Marathon Majors", "กลุ่มมาราธอนรายการใหญ่ของโลก เช่น Tokyo, Boston, London, Berlin, Chicago, New York (บางรายการต้องจับฉลากหรือมีเวลาคัดเลือก)"],
 ["ทบทวนสิ้นปี", "Year-end review: ปิดปีด้วยการดูผลจริง เรียนรู้ ขอบคุณคน แล้วตั้งเป้าปีหน้าจากข้อมูล ไม่ใช่จากความรู้สึก"],
 ["บันไดเป้า", "ตั้งเป้าแต่ละปีให้สูงขึ้นทีละขั้นจากผลจริงปีก่อน จนถึงภาพปี 2030"],
 ["Sunday review", "การทบทวนประจำสัปดาห์ ทำวันอาทิตย์: ดูผล เรียนรู้จากความพลาด วางแผนสัปดาห์หน้า"],
]

CHECK_STATES = ("done", "no", "pending")
CHECK_LISTS = {"review": "ทบทวนวันอาทิตย์", "luck": "Luck actions", "yearend": "ทบทวนสิ้นปีและตั้งเป้าปีหน้า"}
CHECK_CADENCES = ("week", "month", "quarter", "year")
CHECK_CADENCE_TH = {"week": "สัปดาห์นี้", "month": "เดือนนี้", "quarter": "ไตรมาสนี้", "year": "ประจำปี"}

def period_key(cadence, d=None, year=None):
    d = d or now()
    if cadence == "year": return str(norm_year(year))      # the year-end review belongs to the year being viewed
    if cadence == "week": y, w, _ = d.isocalendar(); return "%d-W%02d" % (y, w)
    if cadence == "month": return d.strftime("%Y-%m")
    return "%d-Q%d" % (d.year, (d.month - 1) // 3 + 1)

def seed_checks(db):
    """Insert the default checklist items (items already in the table, even hidden ones, are left alone)."""
    path = os.path.join(HERE, "checks_seed.json")
    if not os.path.exists(path): return
    with open(path, encoding="utf-8") as f: items = json.load(f)
    for n, it in enumerate(items):
        db.x("INSERT OR IGNORE INTO check_items(id,list,cadence,sect,title,how,src,goal_id,sort,active) VALUES(?,?,?,?,?,?,?,?,?,1)",
             (it["id"], it["list"], it["cadence"], it["section"], it["title"], it["how"], it["src"], it.get("goal", ""), n))
    if kv_get(db, "checks_notes_v1") != "1":
        db.x("UPDATE goals SET note=? WHERE id='r1'", ("ติ๊กเช็กลิสต์ในแท็บเพิ่มเติมจนครบ (ทำแล้ว/ไม่ทำ) หรือบันทึกฟอร์มทบทวน/ส่ง /review",))
        db.x("UPDATE goals SET note=? WHERE id='x1'", ("ติ๊ก 3 ข้อหลัก ขอ/ขอบคุณ/ให้ ในแท็บเพิ่มเติม หรือส่ง /luck ask|thank|help ใน Telegram",))
        kv_set(db, "checks_notes_v1", "1")

def check_snapshot(db, year=None):
    at = now(); periods = {c: period_key(c, at, year) for c in CHECK_CADENCES}
    items = db.q("SELECT id,list,cadence,sect,title,how,src,goal_id FROM check_items WHERE active=1 ORDER BY sort,rowid")
    st = {(r["period"], r["item_id"]): r for r in db.q("SELECT period,item_id,state,note FROM check_state")}
    state = {}
    for it in items:
        r = st.get((periods[it["cadence"]], it["id"]))
        if r: state[it["id"]] = {"state": r["state"], "note": r["note"] or ""}
    return {"periods": periods, "items": items, "state": state, "glossary": GLOSSARY}

def sync_review_log(db, per):
    """Weekly review checklist fully decided (no item left 'not yet') -> one log on goal r1 (unless r1 was already logged this week)."""
    items = db.q("SELECT id FROM check_items WHERE active=1 AND list='review' AND cadence='week'")
    got = {r["item_id"]: r["state"] for r in db.q("SELECT item_id,state FROM check_state WHERE period=?", (per,))}
    key = "check:%s:review" % per
    db.x("DELETE FROM log WHERE source=?", (key,))
    if items and all(got.get(i["id"], "pending") != "pending" for i in items):
        r1 = cur_gid(db, "r1")
        if not db.q("SELECT 1 FROM log WHERE goal_id=? AND ts>=?", (r1, ms(period_start("week", now())))):
            add_log(db, r1, 1, "เช็กลิสต์ทบทวนครบทุกข้อ", key)

def set_check(db, item_id, state, note="", year=None):
    if state not in CHECK_STATES: raise ValueError("สถานะต้องเป็น done / no / pending")
    rows = db.q("SELECT * FROM check_items WHERE id=?", (item_id,))
    if not rows: raise ValueError("ไม่พบข้อนี้")
    it = rows[0]; per = period_key(it["cadence"], None, year)
    db.x("INSERT OR REPLACE INTO check_state(period,item_id,state,note,ts) VALUES(?,?,?,?,?)", (per, item_id, state, note or "", ms(now())))
    if it["goal_id"] and it["cadence"] == "week":      # items tied to a goal count as exactly one log per week while ticked 'done'
        key = "check:%s:%s" % (per, item_id)
        db.x("DELETE FROM log WHERE source=?", (key,))
        if state == "done": add_log(db, cur_gid(db, it["goal_id"]), 1, it["title"] + (": " + note if note else ""), key)
    if it["list"] == "review" and it["cadence"] == "week": sync_review_log(db, per)

VISION_TH = {"theme": "ธีมของปี", "north": "ดาวเหนือ (North Star: เป้าใหญ่ 1 ข้อที่ใช้ตัดสินว่าจะรับหรือปฏิเสธอะไร)", "keystones": "3 เรื่องหลัก (Rule of Three)",
             "moves": "5 หมาก (Five Moves: ก้าวสำคัญเรียงตามลำดับ)", "notdo": "สิ่งที่จะไม่ทำ (Not-to-do list)", "identity": "อยากเป็นคนแบบไหน / aspirational résumé (เรซูเม่ในฝัน)", "note": "โน้ต"}
def vision_md(snap):
    o = ["## วิสัยทัศน์ 2027-2030", ""]; ov = {x["year"]: x for x in snap["overview"]}
    for v in snap["vision"]:
        y = v["year"]
        o += ["### " + ("ภาพปี 2030 (ระยะยาว)" if y == 0 else "ปี %d · %d เป้า · คืบหน้าเฉลี่ย %d%%" % (y, ov[y]["goals"], ov[y]["pct"])), ""]
        for f in VISION_FIELDS:
            if v.get(f): o += ["**%s**" % VISION_TH[f], "", md_text(v[f]), ""]
    return o

def checks_md(db, year=None):
    cs = check_snapshot(db, year); mark = {"done": "✅", "no": "⛔ (ไม่ทำ)", "pending": "⏳ (ยัง)"}; o = ["## เช็กลิสต์ทบทวนและ Luck actions", ""]
    for l, lname in CHECK_LISTS.items():
        for c in CHECK_CADENCES:
            its = [i for i in cs["items"] if i["list"] == l and i["cadence"] == c]
            if not its: continue
            sts = [cs["state"].get(i["id"], {}).get("state", "pending") for i in its]
            o += ["### %s: %s (%s) · ทำแล้ว %d · ไม่ทำ %d · ยัง %d" % (lname, CHECK_CADENCE_TH[c], cs["periods"][c], sts.count("done"), sts.count("no"), sts.count("pending")), ""]
            last = None
            for i, st in zip(its, sts):
                if i["sect"] != last: o += ["**%s**" % i["sect"], ""]; last = i["sect"]
                note = cs["state"].get(i["id"], {}).get("note", "")
                o.append("- %s %s%s" % (mark[st], i["title"], (" — โน้ต: " + note) if note else ""))
            o.append("")
    return o

# ---------------- Markdown export (dashboard "ส่งออก .md") ----------------
EXPORT_SECTIONS = {"all": "ทั้งหมด", "goals": "เป้าหมายและความคืบหน้า", "logs": "บันทึกผลทั้งหมด", "reviews": "ทบทวนประจำสัปดาห์",
                   "decisions": "การตัดสินใจ", "premortems": "Pre-mortem", "checks": "เช็กลิสต์ทบทวนและ Luck", "vision": "วิสัยทัศน์ 2027-2030", "weekly": "สรุป 7 วันล่าสุด"}
def md_cell(v): return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ").strip()
def md_text(v): return str(v if v is not None else "").strip() or "-"
def fmt_date(ts): return datetime.fromtimestamp(int(ts) / 1000, TZ).strftime("%Y-%m-%d %H:%M")

def export_md(db, section="all", year=None):
    if section not in EXPORT_SECTIONS: raise ValueError("section ไม่ถูกต้อง: " + section)
    snap = snapshot(db, year); at = now(); byid = {g["id"]: g for g in snap["goals"]}
    out = ["# เป้าหมาย %d" % snap["year"], "", "ส่งออกเมื่อ %s" % at.strftime("%Y-%m-%d %H:%M") + (" · วันที่ %d / 365" % snap["doy"] if snap["doy"] else " · ปียังไม่เริ่ม"), ""]
    def goals_md():
        o = ["## เป้าหมายและความคืบหน้า", ""]
        for c, cname in CATS.items():
            tops = [g for g in snap["goals"] if g["active"] and not g["parent"] and g["cat"] == c]
            if not tops: continue
            o += ["### " + cname, "", "| | เป้าหมาย | ชนิด | เป้า | ตอนนี้ | % | หมายเหตุ |", "|---|---|---|---|---|---|---|"]
            def row(g, depth):
                p = snap["progress"].get(g["id"], {})
                tgt = "%s %s/%s" % (fnum(g["target"]), g["unit"], g["period"]) if g["target"] else ("ภายใน " + g["due"] if g["due"] else "-")
                cur = fnum(p.get("cur", 0)) if g["type"] != "binary" and not p.get("kids") else ("%d/%d ข้อย่อย" % (p["kidsDone"], p["kids"]) if p.get("kids") else ("ทำแล้ว" if p.get("done") else "ยังไม่ทำ"))
                o.append("| %s | %s%s%s | %s | %s | %s | %d%% | %s |" % (icon(p.get("status")), "&nbsp;&nbsp;" * depth + ("↳ " if depth else ""), "⭐ " if g["keystone"] else "", md_cell(g["title"]), g["type"], md_cell(tgt), md_cell(cur), p.get("pct", 0), md_cell(g["note"])))
                for k in sorted((x for x in snap["goals"] if x["active"] and x["parent"] == g["id"]), key=lambda x: x["role"] != "lead"): row(k, depth + 1)
            for g in tops: row(g, 0)
            o.append("")
        o += ["สัญลักษณ์: ✅ สำเร็จ · 🟢 นำแผน · 🟡 ตามแผน · 🟠 ใกล้กำหนด · 🔴 ตามหลัง · ⏳ ยังไม่เริ่มปี", ""]; return o
    def logs_md():
        logs = db.q("SELECT ts,goal_id,value,note,source FROM log ORDER BY ts DESC")
        o = ["## บันทึกผลทั้งหมด (%d รายการ)" % len(logs), ""]
        if logs:
            o += ["| เวลา | เป้าหมาย | ค่า | โน้ต | ที่มา |", "|---|---|---|---|---|"]
            o += ["| %s | %s | %s | %s | %s |" % (fmt_date(e["ts"]), md_cell(byid[e["goal_id"]]["title"] if e["goal_id"] in byid else e["goal_id"]), fnum(e["value"]), md_cell(e["note"]), md_cell(e["source"])) for e in logs]
        else: o.append("ยังไม่มีบันทึก")
        return o + [""]
    def reviews_md():
        rs = db.q("SELECT ts,wins,failure,lesson,issue,next3 FROM reviews ORDER BY ts DESC"); o = ["## ทบทวนประจำสัปดาห์", ""]
        for r in rs: o += ["### " + fmt_date(r["ts"])[:10], "", "- **ชนะ:** " + md_text(r["wins"]), "- **พลาด:** " + md_text(r["failure"]), "- **บทเรียน:** " + md_text(r["lesson"]), "- **ปัญหา:** " + md_text(r["issue"]), "- **3 ก้าวถัดไป:** " + md_text(r["next3"]), ""]
        return o + ([] if rs else ["ยังไม่มี", ""])
    def decisions_md():
        ds = db.q("SELECT ts,title,optA,optB,optC,choice,why,review_date,outcome FROM decisions ORDER BY ts DESC"); o = ["## การตัดสินใจ", ""]
        for d in ds: o += ["### %s (%s)" % (md_text(d["title"]), fmt_date(d["ts"])[:10]), "", "- **ตัวเลือก A:** " + md_text(d["optA"]), "- **ตัวเลือก B:** " + md_text(d["optB"]), "- **ตัวเลือก C:** " + md_text(d["optC"]), "- **เลือก:** %s (เพราะ %s)" % (md_text(d["choice"]), md_text(d["why"])), "- **วันทบทวน:** " + md_text(str(d["review_date"] or "")[:10]), "- **ผลลัพธ์:** " + md_text(d["outcome"]), ""]
        return o + ([] if ds else ["ยังไม่มี", ""])
    def pre_md():
        ps = db.q("SELECT ts,goal_id,risk,response FROM premortems ORDER BY ts DESC"); o = ["## Pre-mortem: ถ้าล้มเหลว จะเป็นเพราะอะไร", ""]
        for p in ps: o += ["- **%s:** %s → แผนรับมือ: %s" % (md_cell(byid[p["goal_id"]]["title"] if p["goal_id"] in byid else p["goal_id"]), md_text(p["risk"]), md_text(p["response"]))]
        return o + ([""] if ps else ["ยังไม่มี", ""])
    def weekly_md(): return ["## สรุป 7 วันล่าสุด", "", "```", weekly_text(db), "```", ""]
    parts = {"goals": goals_md, "logs": logs_md, "reviews": reviews_md, "decisions": decisions_md, "premortems": pre_md, "checks": lambda: checks_md(db, snap["year"]), "vision": lambda: vision_md(snap), "weekly": weekly_md}
    for k, f in parts.items():
        if section in ("all", k): out += f()
    return "\n".join(out).rstrip() + "\n"

# ---------------- API used by the dashboard (same names as Apps Script) ----------------
class API:
    def __init__(self, db, year=None): self.db = db; self.year = norm_year(year)
    def snap(self): return snapshot(self.db, self.year)
    def apiSnapshot(self, year=None):
        if year: self.year = norm_year(year)
        return self.snap()
    def apiAiSave(self, a):
        c = ai_cfg(); prov = a.get("provider", c["provider"])
        if prov and prov not in AI_PROVIDERS: raise ValueError("provider ไม่ถูกต้อง")
        c["provider"] = prov; c["model"] = (a.get("model") or "").strip()
        k = (a.get("key") or "").strip()
        if k == "-": c["keys"].pop(prov, None)
        elif k: c["keys"][prov] = k
        if "base" in a: c["base"][prov] = (a.get("base") or "").strip()
        if "weekly" in a: c["weekly"] = a.get("weekly") in (True, "true", 1)
        if "chain" in a:
            c["chain"] = [{"provider": e["provider"], "model": str(e["model"]).strip()} for e in (a.get("chain") or [])
                          if e.get("provider") in AI_PROVIDERS and str(e.get("model") or "").strip()][:8]
        ai_save_cfg(c); return self.snap()
    def apiAiModels(self, prov):
        return {"models": ai_models(prov)}
    def apiAiTest(self):
        c = ai_cfg(); out = []
        for e in ai_order(c):
            try: out.append(dict(e, ok=True, reply=ai_call("ตอบสั้นที่สุด", "ตอบคำว่า OK", e["provider"], e["model"], 60)[:80]))
            except Exception as x: out.append(dict(e, ok=False, error=str(x)[:160]))
        return {"results": out, "reply": "; ".join("%s %s" % ("✓" if r["ok"] else "✗", r["model"]) for r in out)}
    def apiAiRun(self, scope, question=""):
        ai_run(self.db, scope, self.year, question); return self.snap()
    def apiCloneYear(self, src, dst):
        clone_year(self.db, int(src), norm_year(dst)); self.year = norm_year(dst); return self.snap()
    def apiSaveVision(self, v):
        y = int(v.get("year", 0)); assert y == 0 or y in YEARS, "ปีไม่ถูกต้อง"
        self.db.x("INSERT OR REPLACE INTO vision(year,%s,ts) VALUES(?,?,?,?,?,?,?,?,?)" % ",".join(VISION_FIELDS), (y,) + tuple(str(v.get(f, "")) for f in VISION_FIELDS) + (ms(now()),))
        return self.snap()
    def apiLog(self, goal_id, value, note=""):
        add_log(self.db, goal_id, value, note, "web"); return self.snap()
    def apiDeleteLog(self, ts, goal_id):
        self.db.x("DELETE FROM log WHERE rid=(SELECT rid FROM log WHERE ts=? AND goal_id=? ORDER BY rid DESC LIMIT 1)", (int(ts), goal_id)); return self.snap()
    def apiSaveGoal(self, g):
        keystone = g.get("keystone") in (True, "true", 1)
        old = self.db.q("SELECT year,base FROM goals WHERE id=?", (g.get("id") or "",)); gy = old[0]["year"] if old else self.year
        if keystone and len(self.db.q("SELECT 1 FROM goals WHERE keystone=1 AND active=1 AND year=? AND id<>?", (gy, g.get("id") or ""))) >= MAX_KEYSTONE:
            raise ValueError("keystone ได้สูงสุด %d เป้า (Rule of Three) เอาของเดิมออกก่อน" % MAX_KEYSTONE)
        gid = g.get("id") or "g" + uuid.uuid4().hex[:8]
        vals = (gid, g.get("cat", "life"), g.get("title", ""), g.get("type", "count"), float(g.get("target") or 0), g.get("unit", ""), g.get("period", "week"),
                g.get("due", ""), g.get("parent", ""), 1 if g.get("active", True) in (True, "true", 1) else 0, g.get("note", ""), 1 if keystone else 0, g.get("role", ""))
        self.db.x("INSERT OR REPLACE INTO goals(%s,year,base) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)" % ",".join(GOAL_COLS), vals + (gy, old[0]["base"] if old else gid)); return self.snap()
    def apiDeleteGoal(self, gid):
        ids = {gid}; ch = True
        while ch:
            ch = False
            for r in self.db.q("SELECT id,parent FROM goals"):
                if r["parent"] in ids and r["id"] not in ids: ids.add(r["id"]); ch = True
        for i in ids: self.db.x("DELETE FROM goals WHERE id=?", (i,))
        return self.snap()
    def apiSaveReview(self, r):
        self.db.x("INSERT INTO reviews(ts,wins,failure,lesson,issue,next3) VALUES(?,?,?,?,?,?)", (ms(now()), r.get("wins", ""), r.get("failure", ""), r.get("lesson", ""), r.get("issue", ""), r.get("next3", "")))
        add_log(self.db, cur_gid(self.db, "r1"), 1, "weekly review", "web"); set_check(self.db, "rv_w_form", "done", r.get("lesson", "")); return self.snap()
    def apiSaveDecision(self, d):
        self.db.x("INSERT INTO decisions(ts,title,optA,optB,optC,choice,why,review_date) VALUES(?,?,?,?,?,?,?,?)", (ms(now()), d.get("title", ""), d.get("optA", ""), d.get("optB", ""), d.get("optC", ""), d.get("choice", ""), d.get("why", ""), d.get("review_date", "")))
        return self.snap()
    def apiSetDecisionOutcome(self, ts, outcome):
        self.db.x("UPDATE decisions SET outcome=? WHERE ts=?", (outcome, int(ts))); return self.snap()
    def apiSavePremortem(self, goal_id, risk, response):
        self.db.x("INSERT INTO premortems VALUES(?,?,?,?,?)", ("p" + uuid.uuid4().hex[:8], ms(now()), goal_id, risk, response)); return self.snap()
    def apiDeletePremortem(self, pid):
        self.db.x("DELETE FROM premortems WHERE id=?", (pid,)); return self.snap()
    def apiCheckSet(self, item_id, state, note=""):
        set_check(self.db, item_id, state, note, self.year); return self.snap()
    def apiSaveCheckItem(self, it):
        lst = it.get("list") if it.get("list") in CHECK_LISTS else "review"; cad = it.get("cadence") if it.get("cadence") in CHECK_CADENCES else "week"
        title = (it.get("title") or "").strip()
        if not title: raise ValueError("ใส่ชื่อข้อก่อน")
        iid = it.get("id") or "c" + uuid.uuid4().hex[:8]
        n = (self.db.q("SELECT MAX(sort) m FROM check_items")[0]["m"] or 0) + 1
        old = self.db.q("SELECT sort,goal_id FROM check_items WHERE id=?", (iid,))
        self.db.x("INSERT OR REPLACE INTO check_items(id,list,cadence,sect,title,how,src,goal_id,sort,active) VALUES(?,?,?,?,?,?,?,?,?,1)",
                  (iid, lst, cad, it.get("section") or "ของฉันเอง", title, it.get("how", ""), it.get("src") or "เพิ่มเอง", old[0]["goal_id"] if old else "", old[0]["sort"] if old else n))
        return self.snap()
    def apiDeleteCheckItem(self, iid):
        self.db.x("UPDATE check_items SET active=0 WHERE id=?", (iid,)); return self.snap()
    def apiSaveAlert(self, a):
        aid = a.get("id") or "a" + uuid.uuid4().hex[:6]
        old = self.db.q("SELECT last_sent FROM alerts WHERE id=?", (aid,))
        self.db.x("INSERT OR REPLACE INTO alerts VALUES(?,?,?,?,?,?,?,?,?,?)", (aid, a.get("name", ""), a.get("type", "brief"), int(a.get("time") or 0), str(a.get("days") or "1234567"),
            a.get("goal_id", ""), str(a.get("param", "") or ""), a.get("text", ""), 1 if a.get("enabled") in (True, "true", 1) else 0, old[0]["last_sent"] if old else ""))
        return self.snap()
    def apiDeleteAlert(self, aid):
        self.db.x("DELETE FROM alerts WHERE id=?", (aid,)); return self.snap()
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
    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        for hk, hv in (headers or {}).items(): self.send_header(hk, hv)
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
        if u.path == "/api/snapshot": return self._send(200, json.dumps(snapshot(self.db, (qs.get("year") or [None])[0]), ensure_ascii=False))
        if u.path == "/api/export.md":
            sec = (qs.get("section") or ["all"])[0]
            yr = norm_year((qs.get("year") or [None])[0])
            try: body = export_md(self.db, sec, yr)
            except ValueError as e: return self._send(400, str(e), "text/plain; charset=utf-8")
            fname = "goals-%d-%s-%s.md" % (yr, sec, today_str())
            return self._send(200, body, "text/markdown; charset=utf-8", {"Content-Disposition": 'attachment; filename="%s"' % fname} if (qs.get("download") or ["1"])[0] != "0" else None)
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
            data = getattr(API(self.db, body.get("year")), name)(*body.get("args", []))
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
        for m in year_jobs(db): TG.send(m)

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
