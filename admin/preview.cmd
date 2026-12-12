@echo off
setlocal
cd /d "%~dp0"
python -B tests\server.py --preview
if errorlevel 1 pause
