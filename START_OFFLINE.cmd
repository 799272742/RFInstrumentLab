@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto fallback
py -3.9 -I -S "01_QuickStart\lab.py" offline
if not errorlevel 1 goto done
:fallback
python -I -S "01_QuickStart\lab.py" offline
if errorlevel 1 echo Check Python 3.9 x64 and README.md
:done
pause
