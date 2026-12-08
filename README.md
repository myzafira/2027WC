# 2027 Goals: dashboard + Telegram bot

Dashboard เป้าหมายปี 2027 ที่เก็บข้อมูลใน Google Sheet (Drive ของเจ้าของ) และคุยผ่าน Telegram
รันบน Google Apps Script จึงฟรี ไม่ต้องมีเซิร์ฟเวอร์

## ทำอะไรได้
- เพิ่ม / แก้ / ลบเป้าหมาย และเป้าย่อย ได้ในหน้า dashboard (ลบเป้าหลักจะลบเป้าย่อยด้วย)
- ชนิดเป้า: `count` (นับครั้ง), `sum` (ผลรวม เช่น บาท), `level` (ระดับต่อวัน เช่น ชม.นอน), `binary` (สำเร็จ/ไม่สำเร็จ)
- แสดงความคืบหน้ารอบนี้ เทียบกับ pace ของทั้งปี (นำ / ตามแผน / ตามหลัง) และนับถอยหลังวันแข่ง
- Telegram: พิมพ์บันทึกได้ เช่น `อ่านจบ 1 เล่ม`, `นอน 7.5`, `บริจาค 5k`, `done Tokyo Marathon`; คำสั่ง `/status` `/today` `/goals`
- แจ้งเตือนอัตโนมัติ: เช้า 07:00, เย็น 21:00 (เฉพาะถ้ายังไม่ทำเป้ารายวัน), สรุปวันอาทิตย์ 18:00, ทบทวนวันที่ 1 ของเดือน

## ติดตั้ง (ประมาณ 10 นาที)
1. สร้าง bot ที่ @BotFather ใน Telegram แล้วเก็บ token
2. ไปที่ https://script.google.com สร้างโปรเจกต์ใหม่ แล้ววางไฟล์จากโฟลเดอร์ `apps-script/` (`Code.gs`, `Seed.gs`, `Index.html`, และเปิด Show appsscript.json ใน Project Settings เพื่อวาง `appsscript.json`)
3. รันฟังก์ชัน `setup` หนึ่งครั้ง (อนุญาตสิทธิ์) จะสร้าง Sheet ชื่อ "2027 Goals" ใน Drive พร้อมเป้าหมายตั้งต้น ดู `DASH_KEY` ใน Execution log
4. Deploy > New deployment > Web app: Execute as **Me**, Who has access **Anyone** แล้วคัดลอก URL
5. Project Settings > Script properties เพิ่ม `BOT_TOKEN` และ `WEBAPP_URL` (URL จากข้อ 4)
6. รัน `setupTelegram` หนึ่งครั้ง (ตั้ง webhook และตัวตั้งเวลา)
7. ส่งข้อความอะไรก็ได้ให้ bot มันจะตอบ chat id กลับมา ให้ใส่เป็น `OWNER_CHAT_ID` ใน Script properties
8. เปิด dashboard ที่ `WEBAPP_URL?k=<DASH_KEY>` (บันทึกเป็น bookmark)

## ความปลอดภัย
- Web app เปิดให้เรียกได้ แต่ dashboard และ API ต้องมี `DASH_KEY`, webhook ต้องมี `WEBHOOK_KEY`, และ bot ตอบเฉพาะ `OWNER_CHAT_ID`
- token/คีย์เก็บใน Script properties ไม่อยู่ใน repo ห้าม commit ค่าเหล่านี้
- ผู้ที่รู้ลิงก์ที่มี `?k=` จะแก้ข้อมูลได้ จึงไม่ควรแชร์ลิงก์

## หมายเหตุ
- ความคืบหน้านับเฉพาะบันทึกที่ลงวันที่ในปี 2027 (ตัวแปร `YEAR` ใน `Code.gs`) ถ้าอยากทดลองก่อนปีใหม่ ให้ลบแถวทดสอบใน sheet `Log` ตอนเริ่มจริง
- วันแข่งในเป้าหมายบางรายการเป็นวันที่ประมาณ (Tokyo, Bangkok, Chiang Mai) แก้ได้ใน dashboard
