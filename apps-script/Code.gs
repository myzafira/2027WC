/**
 * 2027 Goals: dashboard + Telegram bot บน Google Apps Script
 * ข้อมูลทั้งหมดอยู่ใน Google Sheet (Drive ของคุณ). ดู README.md สำหรับขั้นตอนติดตั้ง
 */
var GOAL_COLS = ['id','cat','title','type','target','unit','period','due','parent','active','note'];
var LOG_COLS = ['ts','goal_id','value','note','source'];
var CATS = { health:'สุขภาพ', life:'ชีวิต/เวลา', money:'การเงิน', work:'งาน' };
var YEAR = 2027;

// ---------- setup ----------
function setup() {
  var props = PropertiesService.getScriptProperties();
  var ss;
  var id = props.getProperty('SHEET_ID');
  if (id) ss = SpreadsheetApp.openById(id);
  else { ss = SpreadsheetApp.create('2027 Goals'); props.setProperty('SHEET_ID', ss.getId()); }
  var g = ss.getSheetByName('Goals') || ss.insertSheet('Goals');
  var l = ss.getSheetByName('Log') || ss.insertSheet('Log');
  if (g.getLastRow() === 0) {
    g.appendRow(GOAL_COLS);
    var rows = SEED_GOALS.map(function (r) { return r.slice(0, 9).concat([true, r[9]]); });
    g.getRange(2, 1, rows.length, GOAL_COLS.length).setValues(rows);
    g.setFrozenRows(1);
  }
  if (l.getLastRow() === 0) { l.appendRow(LOG_COLS); l.setFrozenRows(1); }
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
  var hook = url + '?hook=' + p.getProperty('WEBHOOK_KEY');
  var res = UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/setWebhook?url=' + encodeURIComponent(hook));
  Logger.log(res.getContentText());
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('morningBrief').timeBased().everyDays(1).atHour(7).create();
  ScriptApp.newTrigger('eveningCheck').timeBased().everyDays(1).atHour(21).create();
  ScriptApp.newTrigger('weeklyReview').timeBased().onWeekDay(ScriptApp.WeekDay.SUNDAY).atHour(18).create();
  ScriptApp.newTrigger('monthlyReview').timeBased().onMonthDay(1).atHour(8).create();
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
    return o;
  });
}
function readLog_() {
  var v = ss_().getSheetByName('Log').getDataRange().getValues(); v.shift();
  return v.filter(function (r) { return r[0] !== ''; }).map(function (r) {
    return { ts: new Date(r[0]).getTime(), goal_id: String(r[1]), value: Number(r[2]), note: r[3], source: r[4] };
  });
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
  goals.forEach(function (g) { byId[g.id] = g; if (g.parent) (kids[g.parent] = kids[g.parent] || []).push(g); });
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

function snapshot_() {
  var goals = readGoals_(), log = readLog_();
  return { year: YEAR, cats: CATS, goals: goals, progress: compute_(goals, log, now_()),
           recent: log.sort(function (a, b) { return b.ts - a.ts; }).slice(0, 30) };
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

// ---------- web entry ----------
function doGet(e) {
  var key = e && e.parameter && e.parameter.k;
  if (!authed_(key)) return HtmlService.createHtmlOutput('ต้องมีลิงก์ที่มี ?k=รหัส');
  var t = HtmlService.createTemplateFromFile('Index'); t.key = key;
  return t.evaluate().setTitle('2027 Goals').addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

function doPost(e) {
  var p = PropertiesService.getScriptProperties();
  if (!e.parameter || e.parameter.hook !== p.getProperty('WEBHOOK_KEY')) return ContentService.createTextOutput('no');
  try {
    var u = JSON.parse(e.postData.contents), m = u.message;
    if (m && m.text) {
      var owner = p.getProperty('OWNER_CHAT_ID');
      if (!owner) { tg_(m.chat.id, 'chat id ของคุณคือ ' + m.chat.id + '\nใส่ค่านี้เป็น OWNER_CHAT_ID ใน Script Properties แล้วลองใหม่'); }
      else if (String(m.chat.id) === String(owner)) handleText_(m.text.trim());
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
  if (/^\/(start|help)/.test(text)) return notify_('คำสั่ง:\n/status ภาพรวม\n/today เป้าวันนี้\n/goals รายการเป้าหมาย\n/log <ชื่อเป้า> [ตัวเลข] [โน้ต]\nหรือพิมพ์ธรรมดา เช่น "อ่านจบ 1 เล่ม", "นอน 7.5", "บริจาค 5000", "done Tokyo Marathon"');
  if (/^\/status/.test(text)) return notify_(summary_('ภาพรวม'));
  if (/^\/today/.test(text)) return notify_(todayText_());
  if (/^\/goals/.test(text)) return notify_(goals.filter(function (g) { return g.active; }).map(function (g) { return g.id + ' ' + g.title; }).join('\n'));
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
function summary_(title) {
  var snap = snapshot_(), lines = [title + ' ' + fmtDate_(now_())];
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
  notify_('อรุณสวัสดิ์ 🌅\n' + todayText_() + (soon.length ? '\n\n' + soon.join('\n') : '') + '\n\n' + COACH[new Date().getDate() % COACH.length]);
}
function eveningCheck() {
  var t = todayText_();
  if (t.split('\n').length > 1) notify_('ก่อนนอนเช็คหน่อย 🌙\n' + t + '\nพิมพ์บันทึกได้เลย เช่น "ไดอารี่"');
}
function weeklyReview() { notify_(summary_('สรุปสัปดาห์') + '\n\nสิ่งที่ได้เรียนรู้สัปดาห์นี้? ตอบกลับเพื่อจด'); }
function monthlyReview() { notify_(summary_('ทบทวนรายเดือน') + '\n\nทบทวน: อะไรได้ผล อะไรต้องปรับ เป้าไหนควรเพิ่ม/ลด/ลบ แก้ได้ที่ dashboard'); }
