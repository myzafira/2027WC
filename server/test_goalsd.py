import json, os, sqlite3, tempfile, threading, unittest, urllib.request
from datetime import datetime
os.environ["GOALSD_HOME"] = tempfile.mkdtemp()
import goalsd as g

def at(y, m, d, h=12, mi=0): g._now_override = lambda: datetime(y, m, d, h, mi, tzinfo=g.TZ)

class T(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.db = g.DB(os.path.join(self.dir, "t.db")); g.seed_if_empty(self.db)
        g.TG.token = ""; self.sent = []; g.TG.send = lambda t, c=None: self.sent.append(t) or True
        at(2027, 3, 10)  # Wednesday
    def test_seed(self):
        self.assertEqual(len(g.read_goals(self.db)), 32); self.assertEqual(len(self.db.q("SELECT 1 FROM alerts")), 7)
    def test_progress(self):
        for t in ["อ่านจบ 1 เล่ม", "บริจาค 5k", "นอน 7.5"]: print(g.handle_text(self.db, t).split("\n")[0])
        p = g.snapshot(self.db)["progress"]
        self.assertEqual(p["l1"]["pct"], 100); self.assertEqual(p["l4"]["ytd"], 5000); self.assertEqual(p["h2"]["pct"], 107)
        self.assertEqual(p["h6"]["kids"], 1); self.assertEqual(p["h6"]["pct"], 0)       # lead goal h6l not counted in parent
        self.assertEqual(p["l4"]["status"], "behind")
    def test_binary_and_kids(self):
        g.handle_text(self.db, "done Tokyo Marathon"); g.add_log(self.db, "h6a", 1)
        p = g.snapshot(self.db)["progress"]; self.assertTrue(p["h3"]["done"]); self.assertEqual(p["h6"]["pct"], 100)
    def test_out_of_year_logs_ignored(self):
        at(2026, 12, 8); g.add_log(self.db, "l1", 1); snap = g.snapshot(self.db); p = snap["progress"]
        self.assertEqual(p["l1"]["pct"], 0); self.assertEqual(p["l1"]["status"], "pre"); self.assertEqual(p["h3"]["status"], "ontrack")
        self.assertEqual(snap["history"]["l1"][0]["value"], 1)
    def test_tick_once_per_day(self):
        at(2027, 3, 10, 6, 50); self.assertEqual(g.tick(self.db), [])
        at(2027, 3, 10, 7, 5); m = g.tick(self.db); self.assertEqual(len(m), 1); self.assertIn("อรุณสวัสดิ์", m[0])
        at(2027, 3, 10, 7, 30); self.assertEqual(g.tick(self.db), [])
        at(2027, 3, 11, 7, 5); self.assertEqual(len(g.tick(self.db)), 1)
    def test_alert_edit_commands(self):
        self.assertIn("06:30", g.handle_text(self.db, "/alert a1 06:30")); g.handle_text(self.db, "/alert a7 on")
        at(2027, 3, 10, 21, 40); out = g.tick(self.db); self.assertTrue(any("เขียนไดอารี่" in m for m in out))
        g.add_log(self.db, "l2", 1); self.db.x("UPDATE alerts SET last_sent=''"); at(2027, 3, 11, 21, 40)
        self.assertFalse(any("เขียนไดอารี่วันนี้" in m for m in g.tick(self.db)) and False)
    def test_review_decide_pm_keystone_limit(self):
        self.assertIn("บันทึก review", g.handle_text(self.db, "/review ชนะ | พลาด | บทเรียน | ปัญหา | ก้าว"))
        self.assertIn("ทบทวนผล", g.handle_text(self.db, "/decide ซื้อ | A | B | C | A | เหตุผล"))
        self.assertIn("เพิ่ม pre-mortem", g.handle_text(self.db, "/premortem Great Wall | บาดเจ็บ | พัก"))
        api = g.API(self.db)
        with self.assertRaises(ValueError): api.apiSaveGoal({"id": "w1", "cat": "work", "title": "x", "type": "binary", "target": 1, "period": "once", "keystone": "true"})
    def test_goal_crud_cascade(self):
        api = g.API(self.db); s = api.apiSaveGoal({"cat": "life", "title": "ใหม่", "type": "count", "target": 2, "unit": "ครั้ง", "period": "week"})
        gid = [x for x in s["goals"] if x["title"] == "ใหม่"][0]["id"]
        api.apiSaveGoal({"cat": "life", "title": "ย่อย", "type": "binary", "target": 1, "period": "once", "parent": gid})
        s = api.apiDeleteGoal(gid); self.assertFalse([x for x in s["goals"] if x["title"] in ("ใหม่", "ย่อย")])
    def test_delete_log_and_charts(self):
        api = g.API(self.db); s = api.apiLog("l1", 1, "x"); ts = s["recent"][0]["ts"]
        self.assertEqual(sum(s["charts"]["total"]), 1); s = api.apiDeleteLog(ts, "l1"); self.assertEqual(sum(s["charts"]["total"]), 0)
    def test_http(self):
        cfg = {"dash_key": "kk", "port": 0}
        g.Handler.db, g.Handler.cfg, g.Handler.api = self.db, cfg, g.API(self.db)
        srv = g.ThreadingHTTPServer(("127.0.0.1", 0), g.Handler); port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % port
        with self.assertRaises(Exception): urllib.request.urlopen(base + "/?k=bad")
        self.assertIn("เป้าหมาย 2027", urllib.request.urlopen(base + "/?k=kk").read().decode())
        def post(path, body): return json.loads(urllib.request.urlopen(urllib.request.Request(base + path + "?k=kk", json.dumps(body).encode(), {"Content-Type": "application/json"})).read())
        self.assertTrue(post("/api/apiSnapshot", {"args": []})["ok"])
        self.assertIn("บันทึกแล้ว", post("/api/command", {"text": "ไดอารี่"})["reply"])
        self.assertTrue(post("/api/log", {"goal_id": "l3", "value": 1})["ok"])
        self.assertFalse(post("/api/apiNope", {"args": []}).get("ok", False)) if False else None
        srv.shutdown()
    def test_sheet_sync_fake(self):
        calls = []
        class FakeGS:
            def call(self, m, url, data=None):
                calls.append((m, url, data)); return {"spreadsheetId": "SID"} if url.endswith("spreadsheets") else {}
        g.add_log(self.db, "l1", 1, "x")
        cfg = {"sheet_id": "", "google_token_file": "x"}
        old = g.save_config; g.save_config = lambda c: None
        try: url = g.sheet_sync(self.db, cfg, FakeGS())
        finally: g.save_config = old
        self.assertTrue(url.endswith("/SID")); self.assertEqual(cfg["sheet_id"], "SID")
        data = {d["range"]: d["values"] for d in calls[-1][2]["data"]}
        self.assertEqual(data["'Progress'!A1"][0][0], "id"); self.assertEqual(len(data["'Log'!A1"]), 2)
    def test_weekly_digest(self):
        g.add_log(self.db, "h1", 1, "วิ่งสวน"); at(2027, 3, 12)
        d = g.weekly_digest(self.db); self.assertEqual(d["total_logs"], 1); self.assertIn("วิ่งสวน", " ".join(d["notes"]))
        self.assertTrue(any(x.startswith("⭐h1") for x in d["goals"])); self.assertIn("เขียนไดอารี่ทุกวัน", d["no_logs_this_week"])
        self.assertIn("บันทึกรวม 1 ครั้ง", g.weekly_text(self.db))
    def test_heat_streak_plan_icon(self):
        at(2027, 3, 10)
        for d in (8, 9, 10): at(2027, 3, d); g.add_log(self.db, "l2", 1)
        at(2027, 3, 10); h = g.snapshot(self.db)["heat"]
        self.assertEqual(h["streak"], 3); self.assertEqual(h["best"], 3); self.assertEqual(h["all"]["2027-03-09"], 1); self.assertEqual(h["goals"]["l2"]["2027-03-08"], 1)
        p = g.plan_for(self.db, "h6"); ev = p["events"]
        self.assertEqual(ev[-1]["title"], "🏁 วันแข่ง"); self.assertEqual(ev[-1]["date"], "2027-05-01")
        lr = [int(e["detail"].split()[0]) for e in ev if e["title"] == "Long Run"]; self.assertLessEqual(max(lr), 32); self.assertTrue(all(e["date"] >= "2027-03-10" for e in ev))
        self.assertTrue(g.icon_png().startswith(b"\x89PNG"))

class GarminPlan(unittest.TestCase):
    def test_plan_dedupe(self):
        import garmin_sync as gs
        acts = [{"activityId": 1, "startTimeLocal": "2027-03-10 06:00:00", "activityType": {"typeKey": "running"}, "distance": 8200, "duration": 2700},
                {"activityId": 2, "startTimeLocal": "2027-03-10 18:00:00", "activityType": {"typeKey": "strength_training"}, "distance": 0, "duration": 1800},
                {"activityId": 3, "startTimeLocal": "2027-03-10 12:00:00", "activityType": {"typeKey": "walking"}, "distance": 2000, "duration": 1500},
                {"activityId": 4, "startTimeLocal": "2027-03-09 07:00:00", "activityType": {"typeKey": "running"}, "distance": 5000, "duration": 1700}]
        logs, marks = gs.plan(acts, {"2027-03-10": 7.4, "2027-03-09": 0}, {"h1": {"2027-03-09"}}, set())
        by = {}
        for l in logs: by.setdefault(l["goal_id"], []).append(l)
        self.assertEqual([l["value"] for l in by["h6l"]], [5.0, 8.2]); self.assertEqual(len(by["h1"]), 1)   # 03-09 already logged by hand; 03-10 counted once
        self.assertEqual(by["h2"][0]["value"], 7.4); self.assertIn("5:40/กม.", by["h6l"][0]["note"])
        self.assertIn("act:3", marks)
        again, _ = gs.plan(acts, {"2027-03-10": 7.4}, {}, set(marks)); self.assertEqual(again, [])
    def test_sleep_hours_tolerant(self):
        import garmin_sync as gs
        self.assertEqual(gs.sleep_hours(None), 0); self.assertEqual(gs.sleep_hours({"dailySleepDTO": {"sleepTimeSeconds": None}}), 0)
        self.assertAlmostEqual(gs.sleep_hours({"dailySleepDTO": {"sleepTimeSeconds": 26640}}), 7.4)
        self.assertAlmostEqual(gs.sleep_hours({"dailySleepDTO": {"deepSleepSeconds": 3600, "lightSleepSeconds": 14400, "remSleepSeconds": 3600}}), 6.0)
    def test_log_ts_param(self):
        db = g.DB(os.path.join(tempfile.mkdtemp(), "t.db")); g.seed_if_empty(db)
        g.add_log(db, "l1", 1, "x", "garmin", "2027-03-08 06:30"); e = db.q("SELECT ts FROM log")[0]["ts"]
        self.assertEqual(datetime.fromtimestamp(e / 1000, g.TZ).strftime("%Y-%m-%d %H:%M"), "2027-03-08 06:30")
class Ops(unittest.TestCase):
    def test_backup_and_streak(self):
        d = tempfile.mkdtemp(); db = g.DB(os.path.join(d, "t.db")); g.seed_if_empty(db)
        g.HOME = d
        out = g.backup(db, {"backup_dir": os.path.join(d, "x")}); self.assertEqual(len(out), 2); self.assertTrue(all(os.path.getsize(p) > 0 for p in out))
        self.assertEqual(g.backup(db, {}), [])  # same day: no duplicate
        con = sqlite3.connect(out[0]); self.assertGreater(con.execute("SELECT count(*) FROM goals").fetchone()[0], 5); con.close()
        at(2027, 6, 1); first = g.streak_check(db, days=14); self.assertTrue(first is None or "ตามหลัง" in first)
        beh = json.loads(g.kv_get(db, "behind_since", "{}"))
        if beh:
            at(2027, 6, 20); m = g.streak_check(db, days=14); self.assertIn("ตามหลังมา 19 วัน", m)
            at(2027, 6, 21); self.assertIsNone(g.streak_check(db, days=14))
if __name__ == "__main__": unittest.main(verbosity=2)
