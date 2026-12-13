@echo off
cd /d "%~dp0"
title Holographic Card Workshop - Keep this window open
python -X utf8 -B app.py --open
if errorlevel 1 pause
