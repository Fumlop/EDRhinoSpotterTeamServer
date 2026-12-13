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
if [ ! -f .env ]; then
    cp example.env .env; chmod 600 .env
    echo "ADMIN_PASSWORD=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(18))')" >> .env
    echo "Created .env from example.env with an admin password - change port or limits there if needed."
fi
chmod +x run_server.sh
if .venv/bin/python -c 'import deposits_orm, sys; sys.exit(0 if deposits_orm.missing_columns() == [] else 1)' 2>/dev/null; then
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
