#!/bin/sh
# First setup or update: .venv with requirements.txt, .env from example.env, database created or upgraded.
# Run again after an update; it keeps .env, the database and the keys.
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null || { echo "Python 3.13 or newer not found. Install it (apt install python3 python3-venv) and run again."; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 13))' || { echo "$("$PY" --version) is too old: Python 3.13 or newer is needed."; exit 1; }
[ -x .venv/bin/python ] || "$PY" -m venv .venv || { echo "Could not create .venv. On Debian / Pi OS: apt install python3-venv, then run again."; exit 1; }
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt
NEW_PASSWORD=""
if [ ! -f .env ]; then
    NEW_PASSWORD="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(18))')"
    cp example.env .env; chmod 600 .env
    echo "ADMIN_PASSWORD=$NEW_PASSWORD" >> .env
    echo "Created .env from example.env with an admin password - change port or limits there if needed."
fi
chmod +x run_server.sh
if .venv/bin/python -c 'import deposits_orm, sys; sys.exit(0 if deposits_orm.pending_upgrade() == [] else 1)' 2>/dev/null; then
    echo "Database up to date."
elif .venv/bin/python -c 'import deposits_orm, sqlalchemy, sys; sys.exit(0 if sqlalchemy.inspect(deposits_orm.engine).get_table_names() else 1)' 2>/dev/null; then
    .venv/bin/python deposits_cli.py upgrade
else
    .venv/bin/python deposits_cli.py init
fi
echo
.venv/bin/python -c 'import deposits_admin as a; print(f"Admin UI: http://{a.HOST}:{a.PORT}/ once the server runs, password: ADMIN_PASSWORD in .env" if a.PASSWORD else "Admin UI off: set ADMIN_PASSWORD in .env (12+ characters) and restart the server.")'
echo "Next:"
echo "  ./run_server.sh                                   (start; put an https proxy in front, see README.md)"
echo "  add commanders in the admin UI, or: .venv/bin/python deposits_cli.py add \"CMDR Name\""
if [ -n "$NEW_PASSWORD" ] && [ -n "$SSH_CONNECTION" ]; then
    echo
    echo "You are logged in over SSH: 127.0.0.1 is this machine, not your PC. To open the admin page, run on your PC"
    echo "  ssh -L 9001:127.0.0.1:9001 $(id -un)@SERVER       (SERVER, and -i KEY if you use one, as in your ssh login)"
    echo "keep it open, and go to http://127.0.0.1:9001/ in the browser of your PC."
fi
# First setup only. Not into a log file (cloud-init): there it says where to look.
if [ -n "$NEW_PASSWORD" ]; then
    [ -t 1 ] || NEW_PASSWORD="see ADMIN_PASSWORD in $(pwd)/.env"
    echo
    echo "=================================================================="
    echo
    echo "   YOUR ADMIN PASSWORD:   $NEW_PASSWORD"
    echo
    echo "   SAVE IT NOW, for example in your password manager."
    echo "   You need it to log in to the admin page. It is not shown again;"
    echo "   if you lose it: ADMIN_PASSWORD in the file .env in this folder."
    echo
    echo "=================================================================="
fi
