@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title Bambu LAN Panel

rem This file is intentionally ASCII-only.
rem All Chinese messages live in start_panel.ps1 (UTF-8 with BOM),
rem because cmd.exe mis-parses UTF-8 Chinese batch files.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_panel.ps1"
if errorlevel 1 pause
