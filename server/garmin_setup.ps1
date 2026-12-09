# ตั้งค่าดึงข้อมูล Garmin เข้า goalsd (รันเองใน PowerShell ครั้งเดียว: พิมพ์รหัสผ่าน Garmin ที่นี่เท่านั้น ห้ามพิมพ์ในแชท)
#   powershell -ExecutionPolicy Bypass -File "D:\claude code projects\2027wc\garmin_setup.ps1"
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path; Set-Location $here
$py = (Get-Command python.exe -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike '*WindowsApps*' } | Select-Object -First 1).Source
if (-not $py) { $py = Get-ChildItem "$env:LOCALAPPDATA\hermes" -Recurse -Filter python.exe -ErrorAction SilentlyContinue | Where-Object { $_.FullName -like '*venv*Scripts*' } | Select-Object -First 1 -ExpandProperty FullName }
if (-not $py) { throw 'ไม่พบ python.exe' }
Write-Host "Python: $py"
& $py -m pip install --quiet --upgrade garminconnect
if ($LASTEXITCODE -ne 0) { throw 'ติดตั้ง garminconnect ไม่สำเร็จ' }
& $py garmin_sync.py login
if ($LASTEXITCODE -ne 0) { throw 'เข้าสู่ระบบ Garmin ไม่สำเร็จ' }
& $py garmin_sync.py sync --days 14
$name = 'goalsd-garmin'
$act = New-ScheduledTaskAction -Execute $py -Argument 'garmin_sync.py sync --days 3' -WorkingDirectory $here
$trg = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Hours 3)
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName $name -Action $act -Trigger $trg -Settings $set -Force | Out-Null
Write-Host "ตั้งให้ดึงข้อมูลทุก 3 ชั่วโมงแล้ว (งาน $name)"
