#!/bin/sh
# Stop the server, install the newest release over this folder (keeps .env, db, backups), start it again.
# Under systemd or another service manager: stop the service first, run this, start the service.
cd "$(dirname "$0")"
exec .venv/bin/python deposits_update.py apply
