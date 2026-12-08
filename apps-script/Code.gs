/**
 * 2027 Goals: dashboard + Telegram bot บน Google Apps Script
 * ข้อมูลทั้งหมดอยู่ใน Google Sheet (Drive ของคุณ). ดู README.md สำหรับขั้นตอนติดตั้ง
 */
var GOAL_COLS = ['id','cat','title','type','target','unit','period','due','parent','active','note','keystone','role'];
var REVIEW_COLS = ['ts','wins','failure','lesson','issue','next3'];
var DECISION_COLS = ['ts','title','optA','optB','optC','choice','why','review_date','outcome'];
var PM_COLS = ['id','ts','goal_id','risk','response'];
var ALERT_COLS = ['id','name','type','time','days','goal_id','param','text','enabled','last_sent'];
var ALERT_TYPES = { brief:'สรุปเช้า', evening:'เช็กก่อนนอน', weekly:'สรุปสัปดาห์', monthly:'ทบทวนรายเดือน', goal:'เตือนเป้าหมาย', behind:'เป้าที่ตามหลัง', deadline:'กำหนดใกล้ถึง', custom:'ข้อความกำหนดเอง' };
var MAX_KEYSTONE = 3;
var LOG_COLS = ['ts','goal_id','value','note','source'];
var CATS = { health:'สุขภาพ', life:'ชีวิต/เวลา', money:'การเงิน', work:'งาน' };
var YEAR = 2027;

// ---------- setup ----------
function ensureSheet_(ss, name, cols) {
  var sh = ss.getSheetByName(name) || ss.insertSheet(name);
  if (sh.getLastRow() === 0) { sh.appendRow(cols); sh.setFrozenRows(1); return sh; }
  var have = sh.getRange(1, 1, 1, Math.max(1, sh.getLastColumn())).getValues()[0];
  cols.forEach(function (c, i) { if (have.indexOf(c) < 0) sh.getRange(1, sh.getLastColumn() + 1).setValue(c); });
  return sh;
}

// รันซ้ำได้อย่างปลอดภัย (ใช้อัปเกรด sheet เมื่อมีฟีเจอร์ใหม่)
function setup() {
  var props = PropertiesService.getScriptProperties();
  var ss, id = props.getProperty('SHEET_ID');
  if (id) ss = SpreadsheetApp.openById(id);
  else { ss = SpreadsheetApp.create('2027 Goals'); props.setProperty('SHEET_ID', ss.getId()); }
  var fresh = !ss.getSheetByName('Goals');
  var g = ensureSheet_(ss, 'Goals', GOAL_COLS);
  ensureSheet_(ss, 'Log', LOG_COLS);
  ensureSheet_(ss, 'Reviews', REVIEW_COLS);
  ensureSheet_(ss, 'Decisions', DECISION_COLS);
  ensureSheet_(ss, 'Premortems', PM_COLS);
  var al = ensureSheet_(ss, 'Alerts', ALERT_COLS);
  if (al.getLastRow() <= 1) {
    var ar = SEED_ALERTS.map(function (r) { return r.concat(['']); });
    al.getRange(2, 1, ar.length, ALERT_COLS.length).setValues(ar);
  }
  if (g.getLastRow() <= 1) {
    var rows = SEED_GOALS.map(function (r) {
      return r.slice(0, 9).concat([true, r[9], KEYSTONE_IDS.indexOf(r[0]) >= 0, LEAD_IDS.indexOf(r[0]) >= 0 ? 'lead' : '']);
    });
    g.getRange(2, 1, rows.length, GOAL_COLS.length).setValues(rows);
  }
  var def = ss.getSheetByName('Sheet1'); if (def && ss.getSheets().length > 1) ss.deleteSheet(def);
  if (!props.getProperty('DASH_KEY')) props.setProperty('DASH_KEY', Utilities.getUuid().replace(/-/g, ''));
  if (!props.getProperty('WEBHOOK_KEY')) props.setProperty('WEBHOOK_KEY', Utilities.getUuid().replace(/-/g, ''));
  Logger.log('Sheet: ' + ss.getUrl());
  Logger.log('DASH_KEY: ' + props.getProperty('DASH_KEY'));
}

function setupTelegram() {
  // รันหลัง Deploy แล้วใส่ BOT_TOKEN, OWNER_CHAT_ID, WEBAPP_URL ใน Script Properties
  var p = PropertiesService.getScriptProperties();
  var url = p.getProperty('WEBAPP_URL'), token = p.getProperty('BOT_TOKEN');
  if (!url || !token) throw new Error('ตั้ง WEBAPP_URL และ BOT_TOKEN ใน Script Properties ก่อน');
  if (!/\/exec$/.test(url)) throw new Error('WEBAPP_URL ต้องลงท้ายด้วย /exec');
  if (!p.getProperty('WEBHOOK_KEY')) p.setProperty('WEBHOOK_KEY', Utilities.getUuid().replace(/-/g, ''));
  var hook = url + '?hook=' + p.getProperty('WEBHOOK_KEY');
  var res = UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/setWebhook?url=' + encodeURIComponent(hook));
  Logger.log(res.getContentText());
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('tick').timeBased().everyMinutes(15).create(); // ตรวจกติกาแจ้งเตือนทุก 15 นาที
}

function ss_() { return SpreadsheetApp.openById(PropertiesService.getScriptProperties().getProperty('SHEET_ID')); }

// ---------- data ----------
function readGoals_() {
  var v = ss_().getSheetByName('Goals').getDataRange().getValues(); v.shift();
  return v.filter(function (r) { return r[0] !== ''; }).map(function (r) {
    var o = {}; GOAL_COLS.forEach(function (c, i) { o[c] = r[i]; });
    o.due = fmtDate_(o.due); o.target = Number(o.target) || 0;
    o.active = !(o.active === false || String(o.active).toUpperCase() === 'FALSE');
    o.parent = o.parent || '';
    o.keystone = o.keystone === true || String(o.keystone).toUpperCase() === 'TRUE';
    o.role = o.role || '';
    return o;
  });
}
function readLog_() {
  var v = ss_().getSheetByName('Log').getDataRange().getValues(); v.shift();
  return v.filter(function (r) { return r[0] !== ''; }).map(function (r) {
    return { ts: new Date(r[0]).getTime(), goal_id: String(r[1]), value: Number(r[2]), note: r[3], source: r[4] };
  });
}
function readTable_(name, cols) {
  var sh = ss_().getSheetByName(name);
  if (!sh) return [];
  var v = sh.getDataRange().getValues();
  var head = v.shift();
  return v.filter(function (r) { return r[0] !== ''; }).map(function (r) {
    var o = {}; cols.forEach(function (c) { var i = head.indexOf(c); var x = i >= 0 ? r[i] : ''; o[c] = Object.prototype.toString.call(x) === '[object Date]' ? x.getTime() : x; });
    return o;
  });
}
function appendRow_(name, cols, obj) {
  var sh = ss_().getSheetByName(name), head = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  sh.appendRow(head.map(function (h) { return obj[h] === undefined ? '' : obj[h]; }));
}
function fmtDate_(d) {
  if (!d) return '';
  if (Object.prototype.toString.call(d) === '[object Date]') return Utilities.formatDate(d, 'Asia/Bangkok', 'yyyy-MM-dd');
  return String(d).slice(0, 10);
}
function now_() { return new Date(); }

// ---------- progress ----------
function periodStart_(period, d) {
  var x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  if (period === 'day') return x;
  if (period === 'week') { var wd = (x.getDay() + 6) % 7; x.setDate(x.getDate() - wd); return x; }
  if (period === 'month') return new Date(x.getFullYear(), x.getMonth(), 1);
  if (period === 'quarter') return new Date(x.getFullYear(), Math.floor(x.getMonth() / 3) * 3, 1);
  return new Date(x.getFullYear(), 0, 1); // year, once
}
var PER_YEAR = { day: 365, week: 52, month: 12, quarter: 4, year: 1, once: 1 };

function compute_(goals, log, at) {
  var byId = {}, kids = {};
  goals.forEach(function (g) { byId[g.id] = g; if (g.parent && g.role !== 'lead') (kids[g.parent] = kids[g.parent] || []).push(g); });
  var yStart = new Date(YEAR, 0, 1).getTime(), yEnd = new Date(YEAR + 1, 0, 1).getTime();
  var dayOfYear = Math.max(1, Math.min(365, Math.floor((at.getTime() - yStart) / 86400000) + 1));
  var logsBy = {};
  log.forEach(function (e) { (logsBy[e.goal_id] = logsBy[e.goal_id] || []).push(e); });

  function calc(g) {
    var k = kids[g.id];
    var logs = (logsBy[g.id] || []).filter(function (e) { return e.ts >= yStart && e.ts < yEnd; });
    var r = { id: g.id, pct: 0, done: false, cur: 0, ytd: 0, ytdTarget: 0, status: 'none' };
    if (k && k.length) {
      var rs = k.filter(function (c) { return c.active; }).map(calc);
      r.pct = rs.length ? Math.round(rs.reduce(function (a, c) { return a + Math.min(100, c.pct); }, 0) / rs.length) : 0;
      r.done = rs.length > 0 && rs.every(function (c) { return c.done; });
      r.kids = rs.length; r.kidsDone = rs.filter(function (c) { return c.done; }).length;
    } else if (g.type === 'binary') {
      r.done = logs.some(function (e) { return e.value > 0; });
      r.pct = r.done ? 100 : 0;
    } else {
      var ps = periodStart_(g.period, at).getTime();
      var inP = logs.filter(function (e) { return e.ts >= ps; });
      if (g.type === 'level') {
        var last = inP.length ? inP.sort(function (a, b) { return b.ts - a.ts; })[0].value : 0;
        r.cur = last; r.pct = g.target ? Math.round(100 * last / g.target) : 0;
        var okDays = {}; logs.forEach(function (e) { if (e.value >= g.target) okDays[new Date(e.ts).toDateString()] = 1; });
        r.ytd = Object.keys(okDays).length; r.ytdTarget = 365;
      } else {
        r.cur = inP.reduce(function (a, e) { return a + e.value; }, 0);
        r.pct = g.target ? Math.round(100 * r.cur / g.target) : 0;
        r.ytd = logs.reduce(function (a, e) { return a + e.value; }, 0);
        r.ytdTarget = g.target * (PER_YEAR[g.period] || 1);
      }
      r.periodDone = r.pct >= 100;
    }
    // pace status
    var due = g.due ? new Date(g.due + 'T23:59:59').getTime() : null;
    if (r.done) r.status = 'done';
    else if (r.ytdTarget) {
      var expected = r.ytdTarget * dayOfYear / 365;
      r.expected = Math.round(expected);
      r.status = r.ytd >= expected * 0.95 ? 'ahead' : (r.ytd >= expected * 0.7 ? 'ontrack' : 'behind');
    } else if (due) {
      var daysLeft = Math.ceil((due - at.getTime()) / 86400000);
      r.daysLeft = daysLeft;
      r.status = daysLeft < 0 ? 'behind' : (daysLeft <= 30 ? 'soon' : 'ontrack');
    }
    return r;
  }
  var out = {};
  goals.forEach(function (g) { if (g.active) out[g.id] = calc(g); });
  return out;
}

function charts_(goals, log, at) {
  var W = 7 * 86400000, N = 12, ws = periodStart_('week', at).getTime(), first = ws - (N - 1) * W;
  var catOf = {}; goals.forEach(function (g) { catOf[g.id] = g.cat; });
  var weeks = [], total = [], byCat = {}, sums = {}, cnt = {};
  for (var i = 0; i < N; i++) { weeks.push(fmtDate_(new Date(first + i * W))); total.push(0); }
  Object.keys(CATS).forEach(function (c) { byCat[c] = total.slice(); });
  goals.forEach(function (g) { sums[g.id] = total.slice(); cnt[g.id] = total.slice(); });
  log.forEach(function (e) {
    var idx = Math.floor((e.ts - first) / W); if (idx < 0 || idx >= N) return;
    total[idx]++; var c = catOf[e.goal_id]; if (c) byCat[c][idx]++;
    if (sums[e.goal_id]) { sums[e.goal_id][idx] += e.value; cnt[e.goal_id][idx]++; }
  });
  var series = {};
  goals.forEach(function (g) {
    series[g.id] = sums[g.id].map(function (v, i) { return g.type === 'level' && cnt[g.id][i] ? Math.round(10 * v / cnt[g.id][i]) / 10 : v; });
  });
  return { weeks: weeks, total: total, byCat: byCat, series: series };
}
function snapshot_() {
  var goals = readGoals_(), log = readLog_();
  return { year: YEAR, cats: CATS, goals: goals, progress: compute_(goals, log, now_()),
           recent: log.sort(function (a, b) { return b.ts - a.ts; }).slice(0, 30),
           charts: charts_(goals, log, now_()),
           alerts: readTable_('Alerts', ALERT_COLS).map(function (a) { a.last_sent = String(a.last_sent || '').replace(/^d/, ''); return a; }),
           reviews: readTable_('Reviews', REVIEW_COLS).sort(function (a, b) { return b.ts - a.ts; }).slice(0, 12),
           decisions: readTable_('Decisions', DECISION_COLS).sort(function (a, b) { return b.ts - a.ts; }).slice(0, 20),
           premortems: readTable_('Premortems', PM_COLS) };
}

// ---------- API (เรียกจากหน้า dashboard) ----------
function authed_(key) { return key && key === PropertiesService.getScriptProperties().getProperty('DASH_KEY'); }
function api_(key, fn) { if (!authed_(key)) throw new Error('unauthorized'); return fn(); }

function apiSnapshot(key) { return api_(key, snapshot_); }
function apiLog(key, goalId, value, note) {
  return api_(key, function () {
    ss_().getSheetByName('Log').appendRow([new Date(), goalId, Number(value), note || '', 'web']);
    return snapshot_();
  });
}
function apiSaveGoal(key, g) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Goals');
    var v = sh.getDataRange().getValues();
    g.keystone = g.keystone === true || g.keystone === 'true';
    if (g.keystone) {
      var others = readGoals_().filter(function (x) { return x.keystone && x.active && x.id !== g.id; });
      if (others.length >= MAX_KEYSTONE) throw new Error('keystone ได้สูงสุด ' + MAX_KEYSTONE + ' เป้า (Rule of Three) เอาของเดิมออกก่อน');
    }
    var row = GOAL_COLS.map(function (c) { return g[c] === undefined ? '' : g[c]; });
    if (!g.id) { g.id = 'g' + Date.now().toString(36); row[0] = g.id; row[9] = true; }
    for (var i = 1; i < v.length; i++) if (String(v[i][0]) === String(g.id)) { sh.getRange(i + 1, 1, 1, row.length).setValues([row]); return snapshot_(); }
    sh.appendRow(row);
    return snapshot_();
  });
}
function apiDeleteGoal(key, id) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Goals'), v = sh.getDataRange().getValues();
    var ids = {}; ids[id] = 1; // ลบเป้าย่อยด้วย
    var changed = true;
    while (changed) { changed = false; for (var i = 1; i < v.length; i++) if (ids[v[i][8]] && !ids[v[i][0]]) { ids[v[i][0]] = 1; changed = true; } }
    for (var j = v.length - 1; j >= 1; j--) if (ids[v[j][0]]) sh.deleteRow(j + 1);
    return snapshot_();
  });
}

function apiDeleteLog(key, ts, goalId) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Log'), v = sh.getDataRange().getValues();
    for (var i = v.length - 1; i >= 1; i--)
      if (String(v[i][1]) === String(goalId) && new Date(v[i][0]).getTime() === Number(ts)) { sh.deleteRow(i + 1); break; }
    return snapshot_();
  });
}
function apiSaveAlert(key, a) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Alerts'), v = sh.getDataRange().getValues(), head = v[0];
    if (!a.id) a.id = 'a' + Date.now().toString(36);
    a.enabled = a.enabled === true || a.enabled === 'true';
    a.time = Number(a.time) || 0;
    for (var i = 1; i < v.length; i++) if (String(v[i][0]) === String(a.id)) {
      a.last_sent = v[i][head.indexOf('last_sent')];
      sh.getRange(i + 1, 1, 1, ALERT_COLS.length).setValues([ALERT_COLS.map(function (c) { return a[c] === undefined ? '' : a[c]; })]);
      return snapshot_();
    }
    a.last_sent = '';
    sh.appendRow(ALERT_COLS.map(function (c) { return a[c] === undefined ? '' : a[c]; }));
    return snapshot_();
  });
}
function apiDeleteAlert(key, id) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Alerts'), v = sh.getDataRange().getValues();
    for (var i = v.length - 1; i >= 1; i--) if (String(v[i][0]) === String(id)) sh.deleteRow(i + 1);
    return snapshot_();
  });
}
function apiTestAlert(key, id) {
  return api_(key, function () {
    var r = readTable_('Alerts', ALERT_COLS).filter(function (a) { return String(a.id) === String(id); })[0];
    if (!r) throw new Error('ไม่พบกติกานี้');
    fireAlert_(r, true);
    return 'ok';
  });
}
function apiSaveReview(key, r) {
  return api_(key, function () {
    r.ts = new Date();
    appendRow_('Reviews', REVIEW_COLS, r);
    ss_().getSheetByName('Log').appendRow([new Date(), 'r1', 1, 'weekly review', 'web']);
    return snapshot_();
  });
}
function apiSaveDecision(key, d) {
  return api_(key, function () { d.ts = new Date(); appendRow_('Decisions', DECISION_COLS, d); return snapshot_(); });
}
function apiSetDecisionOutcome(key, ts, outcome) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Decisions'), v = sh.getDataRange().getValues(), col = v[0].indexOf('outcome') + 1;
    for (var i = 1; i < v.length; i++) if (new Date(v[i][0]).getTime() === Number(ts)) sh.getRange(i + 1, col).setValue(outcome);
    return snapshot_();
  });
}
function apiSavePremortem(key, goalId, risk, response) {
  return api_(key, function () {
    appendRow_('Premortems', PM_COLS, { id: 'p' + Date.now().toString(36), ts: new Date(), goal_id: goalId, risk: risk, response: response });
    return snapshot_();
  });
}
function apiDeletePremortem(key, id) {
  return api_(key, function () {
    var sh = ss_().getSheetByName('Premortems'), v = sh.getDataRange().getValues();
    for (var i = v.length - 1; i >= 1; i--) if (String(v[i][0]) === String(id)) sh.deleteRow(i + 1);
    return snapshot_();
  });
}

// ---------- web entry ----------
function doGet(e) {
  var key = e && e.parameter && e.parameter.k;
  if (!authed_(key)) return HtmlService.createHtmlOutput('ต้องมีลิงก์ที่มี ?k=รหัส');
  var t = HtmlService.createTemplateFromFile('Index'); t.key = key;
  return t.evaluate().setTitle('2027 Goals').addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

function doPost(e) {
  var p = PropertiesService.getScriptProperties();
  if (e.parameter && e.parameter.sink) return sinkWrite_(e);
  if (!e.parameter || e.parameter.hook !== p.getProperty('WEBHOOK_KEY')) return ContentService.createTextOutput('no');
  try {
    var u = JSON.parse(e.postData.contents), m = u.message;
    if (m && m.text) {
      var owner = p.getProperty('OWNER_CHAT_ID');
      if (!owner) { tg_(m.chat.id, 'chat id ของคุณคือ ' + m.chat.id + '\nใส่ค่านี้เป็น OWNER_CHAT_ID ใน Script Properties แล้วลองใหม่'); }
      else if (String(m.chat.id) === String(owner).trim()) handleText_(m.text.trim());
      else Logger.log('ข้อความจาก chat id ที่ไม่ใช่เจ้าของ: ' + m.chat.id);
    }
  } catch (err) { Logger.log(err); }
  return ContentService.createTextOutput('ok');
}

// ---------- Telegram ----------
function tg_(chat, text) {
  var token = PropertiesService.getScriptProperties().getProperty('BOT_TOKEN');
  UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/sendMessage', {
    method: 'post', contentType: 'application/json', muteHttpExceptions: true,
    payload: JSON.stringify({ chat_id: chat, text: text.slice(0, 4000) })
  });
}
function notify_(text) { tg_(PropertiesService.getScriptProperties().getProperty('OWNER_CHAT_ID'), text); }

function norm_(s) { return String(s).toLowerCase().replace(/\s+/g, ''); }
function findGoal_(goals, q) {
  q = norm_(q); if (!q) return null;
  var best = null, bs = 0;
  goals.forEach(function (g) {
    if (!g.active) return;
    var t = norm_(g.title), s = 0;
    if (g.id === q) s = 100;
    else if (t.indexOf(q) >= 0) s = 50 + q.length;
    else if (q.indexOf(t) >= 0) s = 40;
    else (g.note ? norm_(g.note) : '').indexOf(q) >= 0 && (s = 10);
    if (s > bs) { bs = s; best = g; }
  });
  return best;
}
var ALIASES = { 'อ่าน': 'l1', 'หนังสือ': 'l1', 'ไดอารี่': 'l2', 'diary': 'l2', 'english': 'l3', 'อังกฤษ': 'l3',
  'ออกกำลัง': 'h1', 'วิ่ง': 'h1', 'นอน': 'h2', 'บริจาค': 'l4', 'ปันผล': 'm1', 'rmf': 'm2', 'esg': 'm3', 'app': 'm6' };

function handleText_(text) {
  var owner = PropertiesService.getScriptProperties().getProperty('OWNER_CHAT_ID');
  var goals = readGoals_();
  if (/^\/(start|help)/.test(text)) return notify_('คำสั่ง:\n/status ภาพรวม\n/today เป้าวันนี้\n/keystone 3 เป้าหลักของสัปดาห์\n/alerts ดู/ตั้งการแจ้งเตือน\n/goals รายการเป้าหมาย\n/log <ชื่อเป้า> [ตัวเลข] [โน้ต]\n/luck ask|thank|help <รายละเอียด>\n/review ชนะ | พลาด | บทเรียน | ปัญหาที่ต้อง Solve for X | 3 ก้าวถัดไป\n/decide เรื่อง | ตัวเลือก A | B | C | ที่เลือก | เหตุผล\n/premortem <ชื่อเป้า> | ความเสี่ยง | แผนรับมือ\nหรือพิมพ์ธรรมดา เช่น "อ่านจบ 1 เล่ม", "นอน 7.5", "บริจาค 5k", "done Tokyo Marathon"');
  if (/^\/keystone/.test(text)) return notify_(keystoneText_());
  if (/^\/alerts/.test(text)) return notify_(alertsText_());
  if (/^\/alert\s/.test(text)) {
    var am = text.split(/\s+/), aid = am[1], av = (am[2] || '').toLowerCase();
    var sh2 = ss_().getSheetByName('Alerts'), v2 = sh2.getDataRange().getValues(), h2 = v2[0];
    for (var q = 1; q < v2.length; q++) if (String(v2[q][0]) === aid) {
      if (av === 'on' || av === 'off') sh2.getRange(q + 1, h2.indexOf('enabled') + 1).setValue(av === 'on');
      else if (/^\d{1,2}:\d{2}$/.test(av)) sh2.getRange(q + 1, h2.indexOf('time') + 1).setValue(Number(av.replace(':', '')));
      else return notify_('ใช้: /alert ' + aid + ' on|off|HH:mm');
      return notify_('อัปเดตแล้ว\n' + alertsText_());
    }
    return notify_('ไม่พบ id นี้ ดู /alerts');
  }
  if (/^\/luck/.test(text)) {
    var lt = text.replace(/^\/luck\s*/, ''), kind = (lt.match(/^(ask|thank|help)/i) || [''])[0].toLowerCase();
    if (!kind) return notify_('ใช้: /luck ask|thank|help <รายละเอียด> เช่น /luck thank ขอบคุณพี่ A ที่แนะนำ');
    ss_().getSheetByName('Log').appendRow([new Date(), 'x1', 1, lt, 'telegram']);
    var xp = compute_(readGoals_(), readLog_(), now_())['x1'];
    return notify_('บันทึก luck action (' + kind + ') แล้ว สัปดาห์นี้ ' + (xp ? xp.cur : '?') + '/3');
  }
  if (/^\/review/.test(text)) {
    var f = text.replace(/^\/review\s*/, '').split('|').map(function (x) { return x.trim(); });
    if (f.length < 3) return notify_('ใช้: /review ชนะ | พลาด | บทเรียน | ปัญหาที่ต้อง Solve for X | 3 ก้าวถัดไป (ใส่ได้อย่างน้อย 3 ช่องแรก)');
    appendRow_('Reviews', REVIEW_COLS, { ts: new Date(), wins: f[0], failure: f[1], lesson: f[2], issue: f[3] || '', next3: f[4] || '' });
    ss_().getSheetByName('Log').appendRow([new Date(), 'r1', 1, 'weekly review', 'telegram']);
    return notify_('บันทึก review แล้ว ✅ บทเรียน: ' + f[2] + (f[4] ? '\n3 ก้าวถัดไป: ' + f[4] : ''));
  }
  if (/^\/decide/.test(text)) {
    var d = text.replace(/^\/decide\s*/, '').split('|').map(function (x) { return x.trim(); });
    if (d.length < 5) return notify_('ใช้: /decide เรื่อง | ตัวเลือก A | B | C | ที่เลือก | เหตุผล\nแต่ละตัวเลือกควรบอก ราคา/เวลา/ผลตอบแทน/กรณีแย่สุด');
    var rd = new Date(); rd.setMonth(rd.getMonth() + 3);
    appendRow_('Decisions', DECISION_COLS, { ts: new Date(), title: d[0], optA: d[1], optB: d[2], optC: d[3], choice: d[4], why: d[5] || '', review_date: fmtDate_(rd) });
    return notify_('บันทึกการตัดสินใจแล้ว จะเตือนทบทวนผลวันที่ ' + fmtDate_(rd));
  }
  if (/^\/premortem/.test(text)) {
    var pm = text.replace(/^\/premortem\s*/, '').split('|').map(function (x) { return x.trim(); });
    var pg = findGoal_(goals, pm[0] || '');
    if (!pg || pm.length < 3) return notify_('ใช้: /premortem <ชื่อเป้า> | อะไรอาจพัง | แผนรับมือ');
    appendRow_('Premortems', PM_COLS, { id: 'p' + Date.now().toString(36), ts: new Date(), goal_id: pg.id, risk: pm[1], response: pm[2] });
    return notify_('เพิ่ม pre-mortem ให้ "' + pg.title + '" แล้ว');
  }
  if (/^\/status/.test(text)) return notify_(summary_('ภาพรวม'));
  if (/^\/today/.test(text)) return notify_(todayText_());
  if (/^\/goals/.test(text)) return notify_(goals.filter(function (g) { return g.active; }).map(function (g) { return g.id + ' ' + g.title; }).join('\n'));
  if (!/^\//.test(text) && PropertiesService.getScriptProperties().getProperty('ANTHROPIC_API_KEY')) {
    try { if (aiHandle_(text, goals)) return; } catch (err) { Logger.log('AI fallback: ' + err); }
  }
  var t = text.replace(/^\/log\s*/i, '').replace(/^(done|เสร็จ|จบ)\s+/i, 'DONE ');
  var num = t.match(/(-?\d[\d,]*\.?\d*)\s*(k|พัน)?/i), value = 1, q = t;
  var isDone = /^DONE /.test(t);
  if (isDone) q = t.slice(5);
  if (num && !isDone) { value = parseFloat(num[1].replace(/,/g, '')); if (num[2]) value *= 1000; q = t.replace(num[0], ' '); }
  var g = null;
  Object.keys(ALIASES).forEach(function (k) { if (!g && norm_(q).indexOf(k) >= 0) g = goals.filter(function (x) { return x.id === ALIASES[k] && x.active; })[0]; });
  g = g || findGoal_(goals, q.replace(/(อ่านจบ|จบ|ทำ|เสร็จ)/g, ''));
  if (!g) return notify_('หาเป้าหมายไม่เจอ ลอง /goals เพื่อดูชื่อ');
  ss_().getSheetByName('Log').appendRow([new Date(), g.id, value, text, 'telegram']);
  var pr = compute_(goals, readLog_(), now_())[g.id];
  notify_('บันทึกแล้ว: ' + g.title + ' +' + value + (g.unit ? ' ' + g.unit : '') + '\nตอนนี้ ' + pr.pct + '%' + (pr.expected ? ' (ควรอยู่ที่ ' + pr.expected + ' ' + g.unit + ' ต่อปี สะสมแล้ว ' + pr.ytd + ')' : '') + '\n' + coach_(g, pr));
}

function icon_(s) { return { done: '✅', ahead: '🟢', ontrack: '🟡', soon: '🟠', behind: '🔴', none: '⚪' }[s] || '⚪'; }
function dstr_(x) { return typeof x === 'number' ? fmtDate_(new Date(x)) : String(x).slice(0, 10); }
function keystoneText_() {
  var snap = snapshot_(), ks = snap.goals.filter(function (g) { return g.active && g.keystone; });
  if (!ks.length) return 'ยังไม่ได้เลือก keystone (สูงสุด 3 เป้า) ตั้งได้ใน dashboard';
  return 'Keystone สัปดาห์นี้ (Rule of Three)\n' + ks.map(function (g) { var p = snap.progress[g.id] || {}; return icon_(p.status) + ' ' + g.title + ' ' + Math.min(p.pct || 0, 999) + '%'; }).join('\n');
}
function summary_(title) {
  var snap = snapshot_(), lines = [title + ' ' + fmtDate_(now_()), '', keystoneText_()];
  Object.keys(CATS).forEach(function (c) {
    var gs = snap.goals.filter(function (g) { return g.cat === c && g.active && !g.parent; });
    if (!gs.length) return;
    lines.push('\n' + CATS[c]);
    gs.forEach(function (g) { var p = snap.progress[g.id]; lines.push(icon_(p.status) + ' ' + g.title + ' ' + Math.min(p.pct, 999) + '%'); });
  });
  var behind = snap.goals.filter(function (g) { var p = snap.progress[g.id]; return g.active && p && p.status === 'behind'; });
  if (behind.length) lines.push('\nต้องเร่ง: ' + behind.slice(0, 5).map(function (g) { return g.title; }).join(', '));
  return lines.join('\n');
}
function todayText_() {
  var snap = snapshot_(), out = ['วันนี้ต้องทำ'];
  snap.goals.forEach(function (g) {
    var p = snap.progress[g.id];
    if (g.active && !g.parent && g.period === 'day' && p && p.pct < 100) out.push('• ' + g.title);
    if (g.active && g.period === 'week' && p && p.pct < 100) out.push('• (สัปดาห์นี้) ' + g.title + ' ' + p.cur + '/' + g.target);
  });
  return out.join('\n');
}
var COACH = [
  'แบ่งเป้าใหญ่เป็นก้าวเล็ก แล้วทำก้าวถัดไปวันนี้เลย',
  'ปัญหาคือโอกาส มองหาทรัพยากรที่ยังไม่ได้ใช้ (Tina Seelig)',
  'วางแผน 5 ก้าวข้างหน้า ไม่ใช่แค่ก้าวเดียว (Your Next Five Moves)',
  'ทำ failure résumé: จดสิ่งที่พลาดสัปดาห์นี้และสิ่งที่เรียนรู้'
];
function coach_(g, pr) {
  if (pr.status === 'done') return 'ครบแล้ว เยี่ยมมาก! 🎉';
  if (pr.status === 'behind') return 'ตามอยู่เล็กน้อย: ลองแตกเป็นเป้าย่อยรายสัปดาห์ แล้วทำก้าวแรกวันนี้';
  if (pr.status === 'ahead') return 'นำแผนอยู่ รักษาจังหวะไว้ 🔥';
  return COACH[Math.floor(Math.random() * COACH.length)];
}

// ---------- scheduled alerts ----------
function morningBrief() {
  var snap = snapshot_(), soon = [];
  snap.goals.forEach(function (g) { var p = snap.progress[g.id]; if (g.active && g.due && p && !p.done && p.daysLeft !== undefined && p.daysLeft <= 30 && p.daysLeft >= 0) soon.push('⏰ ' + g.title + ' อีก ' + p.daysLeft + ' วัน'); });
  var nopm = snap.goals.filter(function (g) {
    var p = snap.progress[g.id];
    return g.active && g.due && p && !p.done && p.daysLeft !== undefined && p.daysLeft <= 45 && p.daysLeft >= 0 &&
      !snap.premortems.some(function (m) { return m.goal_id === g.id; });
  }).map(function (g) { return '⚠️ ยังไม่มี pre-mortem: ' + g.title + ' (/premortem ' + g.title + ' | ความเสี่ยง | แผนรับมือ)'; });
  var dueDec = snap.decisions.filter(function (d) { return d.review_date && !d.outcome && dstr_(d.review_date) <= fmtDate_(now_()); })
    .map(function (d) { return '🔁 ทบทวนผลการตัดสินใจ: ' + d.title; });
  notify_('อรุณสวัสดิ์ 🌅\n' + keystoneText_() + '\n\n' + todayText_() + (soon.length ? '\n\n' + soon.join('\n') : '') + (nopm.length ? '\n\n' + nopm.join('\n') : '') + (dueDec.length ? '\n\n' + dueDec.join('\n') : '') + '\n\n' + COACH[new Date().getDate() % COACH.length]);
}
function eveningCheck() {
  var t = todayText_();
  if (t.split('\n').length > 1) notify_('ก่อนนอนเช็คหน่อย 🌙\n' + t + '\nพิมพ์บันทึกได้เลย เช่น "ไดอารี่"');
}
function weeklyReview() { notify_(summary_('สรุปสัปดาห์') + '\n\nถึงเวลา Sunday review (failure résumé) ตอบด้วย:\n/review ชนะ | พลาด | บทเรียน | ปัญหาที่ต้อง Solve for X | 3 ก้าวถัดไป'); }
function monthlyReview() { notify_(summary_('ทบทวนรายเดือน') + '\n\nทบทวน: อะไรได้ผล อะไรต้องปรับ เป้าไหนควรเพิ่ม/ลด/ลบ แก้ได้ที่ dashboard'); }

// ---------- ตรวจปัญหา: เลือก diagnose แล้วกด Run แล้วดู Execution log ----------
function diagnose() {
  var p = PropertiesService.getScriptProperties();
  ['SHEET_ID', 'DASH_KEY', 'WEBHOOK_KEY', 'BOT_TOKEN', 'WEBAPP_URL', 'OWNER_CHAT_ID'].forEach(function (k) {
    var v = p.getProperty(k);
    Logger.log(k + ': ' + (v ? 'มี' + (v !== v.trim() ? ' (มีเว้นวรรคหน้า/หลัง! ลบออก)' : '') : 'ไม่มี'));
  });
  var token = (p.getProperty('BOT_TOKEN') || '').trim();
  var info = JSON.parse(UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/getWebhookInfo', { muteHttpExceptions: true }).getContentText());
  var r = info.result || {};
  Logger.log('webhook ok: ' + info.ok + ', url ตรงกับ WEBAPP_URL: ' + (String(r.url || '').indexOf(p.getProperty('WEBAPP_URL')) === 0) +
             ', hook ตรงกับ WEBHOOK_KEY: ' + (String(r.url || '').split('hook=')[1] === p.getProperty('WEBHOOK_KEY')));
  Logger.log('pending: ' + r.pending_update_count + ', last error: ' + (r.last_error_message || 'ไม่มี'));
  var owner = (p.getProperty('OWNER_CHAT_ID') || '').trim();
  if (owner) {
    var res = UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/sendMessage', {
      method: 'post', contentType: 'application/json', muteHttpExceptions: true,
      payload: JSON.stringify({ chat_id: owner, text: 'ทดสอบจาก diagnose ✅ ถ้าเห็นข้อความนี้ แปลว่า token และ OWNER_CHAT_ID ถูกต้อง' })
    });
    Logger.log('ส่งข้อความทดสอบ: ' + res.getResponseCode() + ' ' + res.getContentText().slice(0, 120));
  }
}


// ---------- ระบบแจ้งเตือนที่ตั้งค่าได้ (แท็บ Alerts) ----------
// time = HHMM (เช่น 700 = 07:00), days = เลขวัน 1=จันทร์ ... 7=อาทิตย์ เขียนติดกัน เช่น 12345
function tick() {
  var sh = ss_().getSheetByName('Alerts'); if (!sh) return;
  var v = sh.getDataRange().getValues(), head = v[0];
  var n = now_(), today = fmtDate_(n), wd = ((n.getDay() + 6) % 7) + 1, minNow = n.getHours() * 60 + n.getMinutes();
  var col = function (name) { return head.indexOf(name); };
  for (var i = 1; i < v.length; i++) {
    var row = v[i], r = {};
    head.forEach(function (c, k) { r[c] = row[k]; });
    if (!r.id || !(r.enabled === true || String(r.enabled).toUpperCase() === 'TRUE')) continue;
    if (String(r.days || '1234567').indexOf(String(wd)) < 0) continue;
    if (r.type === 'monthly' && n.getDate() !== 1) continue;
    var tm = Number(r.time) || 0, tmin = Math.floor(tm / 100) * 60 + (tm % 100);
    if (minNow < tmin || minNow > tmin + 180) continue;       // ส่งภายใน 3 ชม. หลังเวลาที่ตั้ง (กันพลาดรอบ)
    if (String(r.last_sent) === 'd' + today) continue;
    sh.getRange(i + 1, col('last_sent') + 1).setValue('d' + today);
    try { fireAlert_(r, false); } catch (err) { Logger.log('alert ' + r.id + ': ' + err); }
  }
}
function fireAlert_(r, force) {
  var t = r.type;
  if (t === 'brief') return morningBrief();
  if (t === 'evening') { if (force) { var x = todayText_(); return notify_('ก่อนนอนเช็คหน่อย 🌙\n' + x); } return eveningCheck(); }
  if (t === 'weekly') return weeklyReview();
  if (t === 'monthly') return monthlyReview();
  if (t === 'behind') return behindAlert_(force);
  if (t === 'deadline') return deadlineAlert_(Number(r.param) || 30, force);
  if (t === 'goal') return goalAlert_(r.goal_id, r.text, force);
  if (t === 'custom') return notify_(String(r.text || '🔔'));
}
function behindAlert_(force) {
  var snap = snapshot_(), l = snap.goals.filter(function (g) { var p = snap.progress[g.id]; return g.active && !g.parent && p && p.status === 'behind'; });
  if (!l.length) return force ? notify_('ตอนนี้ไม่มีเป้าที่ตามหลัง 🎉') : null;
  notify_('🔴 เป้าที่ตามหลัง (' + l.length + ')\n' + l.slice(0, 8).map(function (g) { return '• ' + g.title + ' ' + Math.round(snap.progress[g.id].pct) + '%'; }).join('\n') + '\nเลือกมา 1 เรื่องแล้วทำก้าวแรกวันนี้');
}
function deadlineAlert_(days, force) {
  var snap = snapshot_(), l = snap.goals.filter(function (g) { var p = snap.progress[g.id]; return g.active && g.due && p && !p.done && p.daysLeft !== undefined && p.daysLeft >= 0 && p.daysLeft <= days; })
    .sort(function (a, b) { return snap.progress[a.id].daysLeft - snap.progress[b.id].daysLeft; });
  if (!l.length) return force ? notify_('ไม่มีกำหนดที่ใกล้ถึงใน ' + days + ' วัน') : null;
  notify_('⏰ กำหนดใน ' + days + ' วัน\n' + l.map(function (g) { return '• ' + g.title + ' อีก ' + snap.progress[g.id].daysLeft + ' วัน'; }).join('\n'));
}
function goalAlert_(goalId, text, force) {
  var snap = snapshot_(), g = snap.goals.filter(function (x) { return x.id === goalId; })[0];
  if (!g) return;
  var p = snap.progress[g.id] || {};
  if ((p.done || p.periodDone) && !force) return;               // ทำครบรอบนี้แล้ว ไม่ต้องรบกวน
  notify_('🔔 ' + (text || 'อย่าลืม: ' + g.title) + (g.type !== 'binary' && g.target ? '\nรอบนี้ ' + (p.cur || 0) + '/' + g.target + ' ' + (g.unit || '') : ''));
}
function alertsText_() {
  var l = readTable_('Alerts', ALERT_COLS);
  if (!l.length) return 'ยังไม่มีการแจ้งเตือน';
  var D = ['จ', 'อ', 'พ', 'พฤ', 'ศ', 'ส', 'อา'];
  return l.map(function (a) {
    var tm = Number(a.time) || 0, hh = ('0' + Math.floor(tm / 100)).slice(-2) + ':' + ('0' + (tm % 100)).slice(-2);
    var ds = String(a.days || '1234567'), days = ds.length === 7 ? 'ทุกวัน' : ds.split('').map(function (d) { return D[Number(d) - 1]; }).join(' ');
    return (a.enabled === true || String(a.enabled).toUpperCase() === 'TRUE' ? '🟢 ' : '⚪ ') + a.id + ' ' + a.name + ' ' + hh + ' (' + days + ')';
  }).join('\n') + '\n\nแก้: /alert <id> on|off|HH:mm เช่น /alert a1 06:30';
}


// ---------- ให้ Claude ช่วยตีความข้อความทั่วไป (ต้องมี ANTHROPIC_API_KEY ใน Script Properties; ไม่ใส่ = ใช้แบบจับคำสำคัญ) ----------
var AI_MODEL = 'claude-haiku-5-5';
function aiHandle_(text, goals) {
  var p = PropertiesService.getScriptProperties(), key = (p.getProperty('ANTHROPIC_API_KEY') || '').trim();
  var snap = snapshot_(), at = now_();
  var list = goals.filter(function (g) { return g.active; }).map(function (g) {
    var pr = snap.progress[g.id] || {};
    return g.id + '|' + g.title + '|' + g.type + (g.unit ? '(' + g.unit + ')' : '') + '|เป้า ' + g.target + '/' + g.period + '|ตอนนี้ ' + Math.round(pr.pct || 0) + '%' + (pr.cur !== undefined ? ' รอบนี้=' + pr.cur : '');
  }).join('\n');
  var system = 'คุณคือผู้ช่วยในบอท Telegram ติดตามเป้าหมายปี 2027 ของเจ้าของ วันนี้ ' + fmtDate_(at) + ' ตอบเป็นภาษาไทยสั้นๆ เป็นกันเอง\n' +
    'หน้าที่: อ่านข้อความของเจ้าของ แล้วตอบเป็น JSON เท่านั้น (ไม่มีข้อความอื่น) รูปแบบ {"reply":"ข้อความตอบ","actions":[{"goal_id":"id","value":ตัวเลข,"note":"โน้ตสั้นๆ"}]}\n' +
    'กฎ: actions ใส่เฉพาะเมื่อเจ้าของรายงานว่า "ทำแล้ว" และตรงกับเป้าใดเป้าหนึ่งในรายการด้านล่างชัดเจน (เลือก goal_id จากรายการเท่านั้น) ชนิด binary ให้ value=1 ชนิด count ใช้จำนวนครั้ง ชนิด sum ใช้จำนวนรวม (5k=5000) ชนิด level ใช้ค่าที่บอก ' +
    'ถ้าเป็นคำถามหรือขอสรุป/คำแนะนำ ให้ตอบใน reply จากข้อมูลในรายการ และ actions เป็น [] ห้ามเดาตัวเลขที่ไม่มีในรายการ ถ้าไม่แน่ใจเป้าไหนให้ถามกลับใน reply และ actions เป็น []\n' +
    'รายการเป้าหมาย (id|ชื่อ|ชนิด|เป้า|ความคืบหน้า):\n' + list;
  var res = UrlFetchApp.fetch('https://api.anthropic.com/v1/messages', {
    method: 'post', contentType: 'application/json', muteHttpExceptions: true,
    headers: { 'x-api-key': key, 'anthropic-version': '2023-06-01' },
    payload: JSON.stringify({ model: AI_MODEL, max_tokens: 700, system: system, messages: [{ role: 'user', content: text }] })
  });
  if (res.getResponseCode() !== 200) throw new Error('AI HTTP ' + res.getResponseCode() + ' ' + res.getContentText().slice(0, 200));
  var raw = JSON.parse(res.getContentText()).content[0].text, m = raw.match(/\{[\s\S]*\}/);
  if (!m) throw new Error('AI no JSON');
  var out = JSON.parse(m[0]), valid = {}, lines = [];
  goals.forEach(function (g) { if (g.active) valid[g.id] = g; });
  (out.actions || []).slice(0, 10).forEach(function (a) {
    var g = valid[a.goal_id], v = Number(a.value);
    if (!g || !isFinite(v) || v === 0) return;
    ss_().getSheetByName('Log').appendRow([new Date(), g.id, v, a.note || text, 'telegram-ai']);
    lines.push('✅ ' + g.title + ' +' + v + (g.unit ? ' ' + g.unit : ''));
  });
  notify_(String(out.reply || 'รับทราบ') + (lines.length ? '\n\n' + lines.join('\n') : ''));
  return true;
}


// ---------- รับข้อมูลซิงก์จากโปรแกรมบน WcMiniPC (goalsd) แล้วเขียนทับแท็บใน Sheet ----------
// ตั้ง Script Property ชื่อ SINK_KEY เป็นรหัสยาวๆ แล้วนำไปใส่ sheet_sink_key ใน config.json ของ goalsd
function sinkWrite_(e) {
  var key = (PropertiesService.getScriptProperties().getProperty('SINK_KEY') || '').trim();
  if (!key || e.parameter.sink !== key) return ContentService.createTextOutput('no');
  var data = JSON.parse(e.postData.contents), ss = ss_();
  var tables = { goals: ['Goals', GOAL_COLS], log: ['Log', LOG_COLS], reviews: ['Reviews', REVIEW_COLS], decisions: ['Decisions', DECISION_COLS], premortems: ['Premortems', PM_COLS], alerts: ['Alerts', ALERT_COLS] };
  Object.keys(tables).forEach(function (k) {
    var name = tables[k][0], cols = tables[k][1], sh = ensureSheet_(ss, name, cols), rows = data[k] || [];
    var out = rows.map(function (r) {
      return cols.map(function (c) {
        var v = r[c]; if (v === undefined || v === null) return '';
        if (c === 'ts' && typeof v === 'number') return new Date(v);
        if ((c === 'active' || c === 'keystone' || c === 'enabled')) return !!v;
        return v;
      });
    });
    if (sh.getLastRow() > 1) sh.getRange(2, 1, sh.getLastRow() - 1, Math.max(sh.getLastColumn(), cols.length)).clearContent();
    if (out.length) sh.getRange(2, 1, out.length, cols.length).setValues(out);
  });
  return ContentService.createTextOutput('ok');
}
