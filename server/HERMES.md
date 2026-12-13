# เชื่อม Hermes กับ goalsd

แนวคิด: Hermes เป็นตัวหลักที่คุยกับคุณทาง Telegram (บอทตัวเดิม) และใช้ AI ของ Hermes ตีความข้อความ ส่วน goalsd เป็น "เครื่องมือ" ที่เก็บข้อมูล คำนวณ แจ้งเตือนตามเวลา และเสิร์ฟ dashboard
ตั้ง `telegram_poll` เป็น `false` ใน config.json เพื่อไม่ให้ goalsd กับ Hermes แย่งรับข้อความจากบอทตัวเดียวกัน (goalsd ยังส่งแจ้งเตือนออกได้ตามปกติ)

ทุกคำขอต้องแนบรหัส `dash_key` เป็น `?k=<key>` หรือ header `X-Goals-Key` ฐานคือ `http://localhost:8765`

| ทำอะไร | เรียกอย่างไร |
|---|---|
| ส่งข้อความของคุณเข้าไปให้ goalsd ตอบ (คำสั่ง `/status`, `/today`, `/review ...`, `/alerts` ฯลฯ และประโยคสั้นๆ เช่น "อ่านจบ 1 เล่ม") | `POST /api/command` body `{"text":"..."}` ได้ `{"reply":"..."}` ส่ง reply กลับให้คุณ |
| บันทึกผลหลังที่ AI ของ Hermes ตีความแล้ว | `POST /api/log` body `{"goal_id":"l1","value":1,"note":"อ่านจบ"}` ได้ความคืบหน้าล่าสุด |
| รายการเป้าหมายสำหรับใส่ในพรอมต์ของ AI | `GET /api/context` (บรรทัดละเป้า `id|ชื่อ|ชนิด(หน่วย)|เป้า|ความคืบหน้า`) |
| สรุปภาพรวมเป็นข้อความ | `GET /api/status` |
| เช็กลิสต์ทบทวนวันอาทิตย์/Luck (ทำแล้ว/ไม่ทำ/ยัง) | ดูใน `GET /api/snapshot` ที่ `checks` หรือ `GET /api/export.md?section=checks` ตั้งสถานะด้วย `POST /api/apiCheckSet` body `{"args":["lk_ask","done","โน้ต"]}` (state = done / no / pending) หรือ Telegram `/luck ask|thank|help|give <รายละเอียด>` |
| เป้าหลายปี 2027-2030 | `GET /api/snapshot?year=2028` ดูเป้าของปีนั้น (ไม่ใส่ = ปีปัจจุบัน) · `POST /api/apiCloneYear` body `{"args":[2027,2028]}` คัดลอกเป้าเป็นแบบร่าง · วิสัยทัศน์อยู่ที่ `vision` ใน snapshot · `GET /api/export.md?year=2028&section=vision` |
| AI โค้ช | Telegram `/ai <คำถาม>` หรือ `/ai วันนี้|ตามหลัง|สัปดาห์|สิ้นปี|วิสัยทัศน์` · `POST /api/apiAiRun` body `{"args":["today"]}` (today, behind, weekly, yearend, vision, goal:<id>) · ตั้งค่า provider/model ในแท็บเพิ่มเติม (key เก็บใน data/ai.json) |
| ข้อมูลทั้งหมดแบบ JSON (ใช้ทำกราฟ/รายงานใน artifact) | `GET /api/snapshot` |
| ส่งออกเป็น Markdown (ใส่ไฟล์หรือพรอมต์) | `GET /api/export.md?section=all` (`goals`, `logs`, `reviews`, `decisions`, `premortems`, `weekly`; เติม `&download=0` ถ้าไม่ต้องการให้เป็นไฟล์ดาวน์โหลด) |
| ให้ goalsd ส่งข้อความหาคุณใน Telegram | `POST /api/notify` body `{"text":"..."}` |

## ลำดับที่แนะนำเมื่อมีข้อความเข้ามาที่ Hermes (จากเจ้าของ)
1. ถ้าขึ้นต้นด้วย `/` ส่งต่อไป `POST /api/command` แล้วตอบด้วย `reply`
2. ถ้าเป็นภาษาทั่วไป ให้ AI ของ Hermes อ่านรายการจาก `/api/context` แล้วสรุปเป็น `goal_id` + `value` ที่เจ้าของรายงานว่าทำแล้วเท่านั้น (ถ้าไม่ชัดเจนให้ถามกลับ ห้ามเดา) จากนั้นเรียก `POST /api/log` ทีละรายการ และตอบสั้นๆ ว่าบันทึกอะไร ความคืบหน้าเท่าไร
3. ถ้าเป็นคำถาม ให้ใช้ `/api/status` หรือ `/api/snapshot` เป็นข้อมูลตอบ

## ตัวอย่างสกิลสำหรับ Hermes (ปรับรูปแบบให้ตรงกับที่ Hermes ใช้)
- ชื่อ: goals2027
- ใช้เมื่อ: เจ้าของพิมพ์ถึงเป้าหมายปี 2027 รายงานความคืบหน้า ถามสถานะ หรือขอทบทวน
- ขั้นตอน: ทำตามลำดับด้านบน อ่านรหัสจาก `data\config.json` ห้ามพิมพ์รหัสหรือ token ในข้อความตอบ

## Artifact ของ Hermes
หน้า dashboard ที่ goalsd เสิร์ฟอยู่ที่ `/?k=<key>` ใช้ได้ทั้งบนมือถือและคอม หาก Hermes ต้องการ artifact แบบของตัวเอง (เช่น รายงานรายสัปดาห์) ให้ดึง `/api/snapshot` ไปสร้างหน้า ได้ทั้งความคืบหน้า ข้อมูลกราฟ (`charts`) และบันทึกทบทวน
