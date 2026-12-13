# ติดตั้ง goalsd บน WcMiniPC (รันครั้งเดียว, ไม่ต้องเป็น admin)
#   powershell -ExecutionPolicy Bypass -File "D:\claude code projects\2027wc\install.ps1" [-Tailscale]
param([switch]$Tailscale, [switch]$Funnel)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

# 1) หา Python: ในเครื่อง หรือ Python ที่มากับ Hermes
$py = (Get-Command python.exe -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike '*WindowsApps*' } | Select-Object -First 1).Source
if (-not $py) {
  $py = Get-ChildItem "$env:LOCALAPPDATA\hermes\tools" -Recurse -Filter python.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $py) { throw 'ไม่พบ python.exe' }
# ถ้ารันจากในแอป Claude (MSIX) path ใน AppData\Local ถูก virtualize: Task Scheduler มองไม่เห็น
# จึงแปลงเป็น path จริงใต้ Packages\Claude_*\LocalCache\Local
if ($py -like "$env:LOCALAPPDATA\*") {
  $rel = $py.Substring($env:LOCALAPPDATA.Length + 1)
  $real = Get-ChildItem "$env:LOCALAPPDATA\Packages" -Directory -Filter 'Claude_*' -ErrorAction SilentlyContinue |
    ForEach-Object { Join-Path $_.FullName "LocalCache\Local\$rel" } | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($real) { $py = $real }
}
$pyw = Join-Path (Split-Path $py) 'pythonw.exe'; if (-not (Test-Path $pyw)) { $pyw = $py }
Write-Host "Python: $py"

# 2) สร้างฐานข้อมูลและ config (ไม่ทับของเดิม)
& $py goalsd.py init
$cfgPath = Join-Path $here 'data\config.json'
$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$cfg.host = '127.0.0.1'   # เปิดเฉพาะในเครื่อง ออกนอกบ้านผ่าน Tailscale
[IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))  # no BOM

# 3) ให้รันเองทุกครั้งที่ login และรีสตาร์ทเองถ้าหยุด
$name = 'goalsd-2027'
$act = New-ScheduledTaskAction -Execute $pyw -Argument 'goalsd.py serve' -WorkingDirectory $here
$trg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $name -Action $act -Trigger $trg -Settings $set -Force | Out-Null
Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName $name
Start-Sleep 3
try { $h = Invoke-RestMethod 'http://127.0.0.1:8765/healthz' -TimeoutSec 5; Write-Host "goalsd ทำงานแล้ว: $($h | ConvertTo-Json -Compress)" }
catch { Write-Warning 'goalsd ยังไม่ตอบ ดู data\goalsd.log' }

# 4) เปิดจากมือถือนอกบ้าน
if ($Tailscale -or $Funnel) {
  $ts = "$env:ProgramFiles\Tailscale\tailscale.exe"
  if ($Funnel) { & $ts funnel --bg 8765 } else { & $ts serve --bg 8765 }
  & $ts serve status
}
Write-Host "เปิด dashboard ในเครื่อง: http://127.0.0.1:8765/?k=$($cfg.dash_key)"
