@echo off
rem Porneste Research Resource Manager (baza de date, backend-ul si frontend-ul) si deschide
rem aplicatia in browser. Inchiderea ferestrei opreste aplicatia.
setlocal
title Research Resource Manager
"%~dp0python\python.exe" "%~dp0launcher\launcher.py" %*
if errorlevel 1 pause
