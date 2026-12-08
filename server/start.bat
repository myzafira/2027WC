@echo off
REM Start goalsd on Windows. Double-click, or run at logon via Task Scheduler (see README).
cd /d "%~dp0"
python goalsd.py serve
pause
