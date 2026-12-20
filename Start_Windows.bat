@echo off
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
 python Open_Clinic.py
) else (
 py -3 Open_Clinic.py
)
if errorlevel 1 pause
