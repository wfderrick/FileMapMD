@echo off
setlocal
cd /d "%~dp0"
title Sitefile - Link project folder
python -B link_folder.py
pause
