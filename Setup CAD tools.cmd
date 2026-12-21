@echo off
setlocal
cd /d "%~dp0"
title Sitefile - Drawing reader and Civil 3D add-in
dotnet restore cad\Reader --locked-mode
if errorlevel 1 goto failed
dotnet publish cad\Reader -c Release --no-restore -o cad\bin\Reader
if errorlevel 1 goto failed
dotnet restore cad\Palette --locked-mode
if errorlevel 1 goto failed
dotnet build cad\Palette -c Release --no-restore -o cad\bin\Palette
if errorlevel 1 goto failed
echo Drawing tools built. See CAD.md for the optional NETLOAD instructions.
pause
exit /b 0
:failed
echo Check the .NET 8 SDK, NuGet access and CAD.md.
pause
exit /b 1
