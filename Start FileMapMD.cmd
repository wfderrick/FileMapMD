@echo off
setlocal
cd /d "%~dp0"
title FileMapMD - Local document library
python -B app.py --open
if errorlevel 1 pause
