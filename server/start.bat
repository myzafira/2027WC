@echo off
REM Start goalsd on Windows (normally the scheduled task "goalsd-2027" from install.ps1 does this).
cd /d "%~dp0"
where python >nul 2>nul && (python goalsd.py serve) || (for /r "%LOCALAPPDATA%\hermes\tools" %%p in (python.exe) do if exist "%%p" ("%%p" goalsd.py serve & goto :done))
:done
pause
