@echo off
setlocal
cd /d "%~dp0"
title Sitefile - Local document library
python -B app.py --open
if errorlevel 1 pause
