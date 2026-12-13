@echo off
rem Stop the server, install the newest release over this folder (keeps .env, db, backups), start it again.
cd /d "%~dp0"
.venv\Scripts\python.exe deposits_update.py apply
