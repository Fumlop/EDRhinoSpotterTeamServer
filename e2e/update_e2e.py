"""Update of a released server to this checkout, with its own deposits_update.py and install script.

    python e2e/update_e2e.py        Windows, Python 3.13+, git tags v1.5.0, v1.6.2, v2.0.1, v2.1.2, PyPI; about 3 min

How it can fail: the install script calls an older database current and the new server does not start;
the upgrade loses a commander, a key or a role; it makes up an added date or ticks
Blacklist-System for commanders from before, or a new one gets no date; .env replaced; a second run upgrades again; install.sh
differs from install.bat. install.sh runs in Git Bash, .venv/bin/python handing over to the Windows
venv: real Linux (python3-venv, chmod, pid handling) is not covered.
Writes e2e/out/update_e2e/report.txt.
"""
import http.server
import io
import os
import pathlib
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

REPO = pathlib.Path(__file__).resolve().parent.parent
OUT = REPO / 'e2e' / 'out' / 'update_e2e'
SH = shutil.which('sh') or r'C:\Program Files\Git\bin\sh.exe'
GIT = ['git', '-c', 'core.autocrlf=false', '-C', str(REPO)]
# deposits_orm.DB_VERSION of this checkout: what install.bat / install.sh upgrade to (was '2.2.0'
# written in, so the check failed from 2.5.0 on).
DB_VERSION = re.search(r"^DB_VERSION = '([^']+)'",
                       (REPO / 'deposits_orm.py').read_text(encoding='utf-8'), re.M)[1]
lines = []


def check(name, ok, detail=''):
    lines.append(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


def git(*args):
    return subprocess.run([*GIT, *args], check=True, capture_output=True).stdout


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def release_server(archive):
    """Answers like GitHub: /releases/latest redirects to the tag, the zip holds this checkout."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/releases/latest':
                self.send_response(302)
                self.send_header('Location', '/releases/tag/v2.2.0')
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            if self.path.endswith('.zip'):
                self.wfile.write(archive)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f'http://127.0.0.1:{server.server_port}'


def state(db):
    with sqlite3.connect(db) as conn:
        version = conn.execute("SELECT value FROM setting WHERE name = 'db_version'").fetchone()
        statement = ('SELECT c.name, c.access_key, r.name FROM commander c '
                     'JOIN role r ON r.id = c.role_id ORDER BY c.id')
        people = conn.execute(statement).fetchall()
    conn.close()
    return version and version[0], people


def starts(folder, env, port):
    """Whether the server in `folder` answers /health, and its last line if not."""
    process = subprocess.Popen(
        [folder / '.venv/Scripts/python.exe', '-m', 'uvicorn', 'deposits_server:app',
         '--host', '127.0.0.1', '--port', str(port)],
        cwd=folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(60):
            if process.poll() is not None:
                return False, process.stdout.read().strip().splitlines()[-1].split(' is from ')[-1]
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=2) as answer:
                    return answer.status == 200, ''
            except OSError:
                time.sleep(0.5)
        return False, 'no answer in 30 s'
    finally:
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)], capture_output=True)


def old_server(tag, name, env):
    """A folder with release `tag`, its venv, .env and a database with two commanders."""
    folder = OUT / name
    with zipfile.ZipFile(io.BytesIO(git('archive', '--format=zip', tag))) as archive:
        archive.extractall(folder)
    subprocess.run([sys.executable, '-m', 'venv', '.venv'], cwd=folder, check=True)
    python = folder / '.venv/Scripts/python.exe'
    subprocess.run([python, '-m', 'pip', 'install', '-q', '-r', 'requirements.txt'], cwd=folder, check=True)
    port = free_port()
    (folder / '.env').write_text(f'PORT={port}\nADMIN_PORT={free_port()}\nADMIN_PASSWORD=e2e-Update-x5Kq8\n')
    for args in (['init'], ['add', 'E2E One', '--admin'], ['add', 'E2E Two']):
        subprocess.run([python, 'deposits_cli.py', *args], cwd=folder, env=env, check=True, capture_output=True)
    return folder, python, port


def shim(folder):
    """.venv/bin/python for install.sh."""
    (folder / '.venv/bin').mkdir()
    (folder / '.venv/bin/python').write_text(
        '#!/bin/sh\nexec "$(dirname "$0")/../Scripts/python.exe" "$@"\n', newline='\n')


def update(tag, script, env, archive):
    folder, python, port = old_server(tag, f'{tag}-{script}', env)
    db, settings = folder / 'ed_deposits.db', (folder / '.env').read_bytes()
    before = state(db)

    if script == 'install.bat':
        command = [python, 'deposits_update.py', 'apply']
    else:
        with zipfile.ZipFile(io.BytesIO(archive)) as new:
            new.extractall(OUT / 'new')
        shutil.copytree(OUT / 'new' / 'repo', folder, dirs_exist_ok=True)
        shim(folder)
        command = [SH, 'install.sh']
    env = env | {'PYTHON': pathlib.Path(sys.executable).as_posix()}

    run = subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True, errors='replace')
    after = state(db)
    ok, why = starts(folder, env, port)
    label = f'{tag} -> {DB_VERSION}, {script}'
    check(f'{label}: exit 0, database upgraded, the new server starts',
          run.returncode == 0 and before[0] != DB_VERSION and after[0] == DB_VERSION and ok,
          f'[exit {run.returncode}, {before[0]} -> {after[0]}] {why}')
    check(f'{label}: both commanders with their keys and roles, .env unchanged',
          [p[2] for p in before[1]] == ['admin', 'user'] and after[1] == before[1] and (folder / '.env').read_bytes() == settings)

    with sqlite3.connect(db) as conn:
        fresh = conn.execute('SELECT DISTINCT added_time, gets_blacklisted FROM commander').fetchall()
    conn.close()
    check(f'{label}: no made-up added date, Blacklist-System off', fresh == [(None, 0)], fresh)

    subprocess.run([python, 'deposits_cli.py', 'add', 'E2E Three'], cwd=folder, env=env, check=True,
                   capture_output=True)
    with sqlite3.connect(db) as conn:
        statement = ("SELECT added_time > datetime('now', '-5 minutes'), gets_blacklisted "
                     "FROM commander WHERE name = 'E2E Three'")
        new = conn.execute(statement).fetchall()
    conn.close()
    check(f'{label}: a commander added now has the date', new == [(1, 0)], new)

    again = subprocess.run(['cmd', '/c', str(folder / 'install.bat')] if script == 'install.bat' else command,
                           cwd=folder, env=env, capture_output=True, text=True, errors='replace')
    check(f'{label}: run again: up to date, no second upgrade',
          again.returncode == 0 and 'Database up to date.' in again.stdout and 'Backup:' not in again.stdout)


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    tree = git('stash', 'create').decode().strip() or 'HEAD'    # with uncommitted changes
    archive = git('archive', '--format=zip', '--prefix=repo/', tree)
    env = {k: v for k, v in os.environ.items() if k not in ('DEPOSITS_ENV', 'DEPOSITS_DB', 'PID_FILE')}
    env |= {'TEAMSERVER_RELEASES': release_server(archive), 'PYTHONUTF8': '1'}

    for tag, script in (('v2.1.2', 'install.bat'), ('v2.0.1', 'install.bat'), ('v2.0.1', 'install.sh'),
                        ('v1.6.2', 'install.bat'), ('v1.5.0', 'install.bat'),
                        ('v1.6.2', 'install.sh'), ('v1.5.0', 'install.sh')):
        update(tag, script, env, archive)

    passed = sum(line.startswith('PASS') for line in lines)
    lines.append(f'{passed}/{len(lines)} passed')
    print(lines[-1])
    (OUT / 'report.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return passed != len(lines) - 1


if __name__ == '__main__':
    sys.exit(main())
