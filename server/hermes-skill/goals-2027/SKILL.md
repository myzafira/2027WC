---
name: goals-2027
description: 'ติดตามเป้าหมายปี 2027 ของเจ้าของ: บันทึกผล ตอบสถานะ ทบทวน และสร้างหน้ารายงาน โดยใช้ goalsd บนเครื่องนี้'
---

# Goals 2027 (goalsd)

ใช้เมื่อเจ้าของพูดถึงเป้าหมายปี 2027, รายงานสิ่งที่ทำ (วิ่ง อ่านหนังสือ ออมเงิน นอน ฯลฯ), ถามความคืบหน้า,
ขอทบทวนรายสัปดาห์ หรือพิมพ์คำสั่งที่ขึ้นต้นด้วย /status /today /keystone /alerts /goals /luck /review /decide /premortem

goalsd รันอยู่ที่ `http://127.0.0.1:8765` (โฟลเดอร์ `D:\claude code projects\2027wc`)
รหัสอยู่ใน `D:\claude code projects\2027wc\data\config.json` ช่อง `dash_key` ส่งเป็น header `X-Goals-Key`
ห้ามพิมพ์รหัสหรือ token ใด ๆ ลงในข้อความตอบ

## เรียก API (PowerShell)
```powershell
$k = (Get-Content 'D:\claude code projects\2027wc\data\config.json' -Raw | ConvertFrom-Json).dash_key
$H = @{ 'X-Goals-Key' = $k }
Invoke-RestMethod http://127.0.0.1:8765/api/context -Headers $H            # รายการเป้า id|ชื่อ|ชนิด|เป้า|คืบหน้า
Invoke-RestMethod http://127.0.0.1:8765/api/status  -Headers $H            # สรุปเป็นข้อความ
Invoke-RestMethod http://127.0.0.1:8765/api/snapshot -Headers $H           # JSON ทั้งหมด (charts, reviews ...)
Invoke-RestMethod http://127.0.0.1:8765/api/command -Method Post -Headers $H -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes((@{text='/status'} | ConvertTo-Json)))
Invoke-RestMethod http://127.0.0.1:8765/api/log -Method Post -Headers $H -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes((@{goal_id='l1';value=1;note='อ่านจบ'} | ConvertTo-Json)))
```

## ขั้นตอน
1. ข้อความขึ้นต้นด้วย `/` → POST `/api/command` แล้วตอบด้วยค่า `reply` ตามนั้น
2. ภาษาทั่วไปที่รายงานว่าทำอะไรแล้ว → อ่าน `/api/context` เลือก `goal_id` และ `value` ที่เจ้าของบอกชัด ๆ เท่านั้น
   (หน่วยเงินเป็นบาท, ระยะวิ่งเป็น กม., นอนเป็นชั่วโมง) ไม่ชัดให้ถามกลับ ห้ามเดา
   แล้ว POST `/api/log` ทีละรายการ ตอบสั้น ๆ ว่าบันทึกอะไร และความคืบหน้าตอนนี้เท่าไร
3. คำถามเรื่องสถานะ/คำแนะนำ → ใช้ `/api/status` หรือ `/api/snapshot` เป็นข้อมูล ตอบเป็นภาษาไทย สั้น และชี้ 1–3 สิ่งที่ควรทำต่อ
   (เน้นเป้า keystone และเป้าที่สถานะ behind)
4. ขอหน้ารายงาน/กราฟ → ดึง `/api/snapshot` แล้วสร้างหน้า HTML หรือส่งลิงก์ dashboard ที่เจ้าของบันทึกไว้

## ถ้า goalsd ไม่ตอบ
รัน `Start-ScheduledTask -TaskName goalsd-2027` แล้วลองใหม่ ถ้ายังไม่ได้ ดู `D:\claude code projects\2027wc\data\goalsd.log`
