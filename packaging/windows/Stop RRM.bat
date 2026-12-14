@echo off
rem Opreste baza de date daca a ramas pornita (de exemplu dupa o oprire fortata a calculatorului).
setlocal
title Research Resource Manager - oprire
"%~dp0python\python.exe" "%~dp0launcher\launcher.py" --stop
pause
