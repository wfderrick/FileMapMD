@echo off
setlocal
cd /d "%~dp0"
title Sitefile - Local PDF tools
if not exist ".pdf-venv\Scripts\python.exe" (
    python -m venv .pdf-venv
    if errorlevel 1 goto failed
)
".pdf-venv\Scripts\python.exe" -m pip install --only-binary=:all: -r requirements-pdf.txt
if errorlevel 1 goto failed
".pdf-venv\Scripts\python.exe" -B -c "from pdf_task import probe; p=probe(); print('PDF text:', 'ready' if p['pdf'] else 'unavailable'); print('Local OCR:', p['ocr'] or 'unavailable - see PDF.md'); raise SystemExit(int(not p['pdf']))"
if errorlevel 1 goto failed
echo Restart Sitefile and any external worker to use the new tools.
pause
exit /b 0
:failed
echo Setup failed. See PDF.md for requirements.
pause
exit /b 1
