@echo off
rem Stop the server, install the newest release over this folder (keeps .env, db, backups), start it again.
cd /d "%~dp0"
rem One line: cmd reads this file again after python returns, and apply may have replaced it.
.venv\Scripts\python.exe deposits_update.py apply && exit /b 0 || exit /b 1
