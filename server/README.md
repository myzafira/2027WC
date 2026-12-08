# goalsd: เป้าหมาย 2027 บน WcMiniPC

โปรแกรม Python ตัวเดียว (Python 3.9 ขึ้นไป ไม่ต้องติดตั้งไลบรารีเพิ่ม) ที่ทำแทน Google Apps Script:
เก็บข้อมูลใน SQLite, เสิร์ฟ dashboard มือถือหน้าเดิม, ส่งแจ้งเตือนตามเวลา, ให้ Hermes เรียกใช้ผ่าน API และซิงก์ข้อมูลขึ้น Google Sheet ใน Drive

## ติดตั้ง
1. คัดลอกโฟลเดอร์ `server/` ไปไว้บน WcMiniPC เช่น `D:\claude code projects\goals2027\`
2. รัน `python goalsd.py init` จะสร้าง `data\config.json` (มี `dash_key` สร้างให้เอง) และฐานข้อมูล พร้อมเป้าหมายตั้งต้น
3. แก้ `data\config.json`:
   - `bot_token`: token ของบอทเดิม (ห้ามส่งในแชท ใส่ในไฟล์นี้เท่านั้น)
   - `owner_chat_id`: chat id ของคุณ (ตัวเลขเดิมที่ใช้ใน Apps Script)
   - `telegram_poll`: `false` ถ้า Hermes เป็นคนรับข้อความ Telegram (ดู HERMES.md) หรือ `true` ถ้าให้ goalsd รับเอง
4. **ปิด webhook เดิมของ Apps Script** ก่อน (ไม่งั้นรับข้อความแบบ polling ไม่ได้): เปิดในเบราว์เซอร์ `https://api.telegram.org/bot<TOKEN>/deleteWebhook`
5. รัน `start.bat` (หรือ `python goalsd.py serve`) จะแสดงลิงก์ `http://localhost:8765/?k=...`
6. อยากให้เปิดอัตโนมัติ: Task Scheduler, Create Task, Trigger "At log on", Action เรียก `start.bat` (หรือให้ Hermes เป็นผู้สั่งรัน)

## เปิดจากมือถือนอกบ้าน
ใช้ทางเดียวกับที่ artifact ของ Hermes ใช้อยู่ (เช่น Cloudflare Tunnel หรือ Tailscale) ชี้ไปที่พอร์ต 8765 ของเครื่อง เมื่อผ่านอินเทอร์เน็ตควรเป็น HTTPS เสมอ และอย่าแชร์ลิงก์ที่มี `?k=` ให้ใคร

## ซิงก์ขึ้น Google Sheet
โปรแกรมส่งข้อมูลทั้งหมด (ทางเดียว SQLite ไป Sheet) ทุก `sync_minutes` นาที เมื่อมีการเปลี่ยนแปลง โดยใช้ Apps Script เดิมเป็นตัวรับ:
1. วาง `apps-script/Code.gs` ล่าสุด แล้ว Deploy เวอร์ชันใหม่ (URL เดิม)
2. ใน Script Properties เพิ่ม `SINK_KEY` เป็นรหัสยาวๆ
3. ใน `config.json` ใส่ `sheet_sink_url` (Web app URL ที่ลงท้ายด้วย /exec) และ `sheet_sink_key` (ค่าเดียวกับ SINK_KEY)
Sheet จึงเป็นสำเนาไว้ดูและสำรอง แก้ใน Sheet จะถูกเขียนทับ ให้แก้ผ่าน dashboard หรือ Telegram

## คำสั่ง
- `python goalsd.py serve` รันเซิร์ฟเวอร์
- `python goalsd.py cmd "/status"` ลองคำสั่งแบบเดียวกับ Telegram
- `python test_goalsd.py` รันชุดทดสอบ
- `python build_static.py` สร้าง `static/index.html` ใหม่จาก `apps-script/Index.html` (หน้าตาใช้ร่วมกัน)
