"""Backups at server start: one per BACKUP_HOURS, not one per start. Premise: e2e/backup.md

    .venv/Scripts/python.exe e2e/backup_e2e.py        git tag v2.1.0; about 1 min

Writes e2e/out/backup_e2e/report.txt; exit 0 when every check passes.
"""
import io
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.request
import zipfile

import e2eout

REPO = pathlib.Path(__file__).resolve().parent.parent
OUT = pathlib.Path(e2eout.fresh(__file__))
OLD = OUT / 'v2.1.0'
HOUR_S = 3600

# Server start to the copy it makes at once: under 1 s. A copy not made after this is not coming.
SETTLE_S = 3

lines = []
running = []


def check(name, ok, detail=''):
    lines.append(f"{'PASS' if ok else 'FAIL'} {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def settings(folder):
    """Environment of a server whose db, logs and pid file lie in `folder`."""
    folder.mkdir(exist_ok=True)

    return {**os.environ, 'DEPOSITS_DB': str(folder / 'ed_deposits.db'),
            'DEPOSITS_ENV': str(folder / 'none.env'), 'LOG_DIR': str(folder / 'logs'),
            'PID_FILE': str(folder / 'server.pid'), 'ADMIN_PASSWORD': '', 'BACKUP_HOURS': '24',
            'BACKUPS_KEPT': '14', 'TEAMSERVER_RELEASES': 'http://127.0.0.1:9'}


def cli(folder, *args, code=REPO):
    return subprocess.run([sys.executable, 'deposits_cli.py', *args], cwd=code,
                          env=settings(folder), capture_output=True, text=True)


def start(folder, code=REPO):
    """A server on the db in `folder`, answering /health."""
    port = free_port()
    command = [sys.executable, '-m', 'uvicorn', 'deposits_server:app', '--port', str(port)]
    with open(folder / 'console.log', 'ab') as log:
        server = subprocess.Popen(command, cwd=code, env=settings(folder), stdout=log, stderr=log)
    running.append(server)

    for _ in range(100):
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=1).close()
            return server
        except OSError:
            time.sleep(0.2)

    raise RuntimeError(f'no /health, see {folder.name}/console.log')


def kill(server):
    """As a crash: no shutdown code runs."""
    server.kill()
    server.wait(10)


def run_once(folder, code=REPO):
    """Start, wait for a copy made at start, kill."""
    server = start(folder, code)
    time.sleep(SETTLE_S)
    kill(server)


def copies(folder):
    return sorted((folder / 'backups').glob('*.db'))


def names(folder):
    return [path.name for path in copies(folder)]


def commanders(path):
    """Commander names in a db file; also proves the copy is a whole db."""
    conn = sqlite3.connect(path)
    try:
        return [name for name, in conn.execute('SELECT name FROM commander')]
    finally:
        conn.close()


def age(path, seconds):
    """Set the file time of `path` to `seconds` ago."""
    then = time.time() - seconds
    os.utime(path, (then, then))


def new_db(name):
    """A folder with a db holding one commander and no copy."""
    folder = OUT / name
    cli(folder, 'init').check_returncode()
    cli(folder, 'add', 'E2E One').check_returncode()

    return folder


def first_start():
    folder = new_db('first')
    run_once(folder)
    made = copies(folder)
    check('1 no copy yet: the start makes one, holding the commander',
          len(made) == 1 and commanders(made[0]) == ['E2E One'], str(names(folder)))


def update_order():
    """install_aws.sh: server stopped, `upgrade`, server started."""
    for name, code, expected in (('update', REPO, 1), ('update_v2.1.0', OLD, 2)):
        folder = new_db(name)
        said = cli(folder, 'upgrade', code=code)
        before = names(folder)
        run_once(folder, code)
        label = 'one copy' if code is REPO else 'control, 2.1.0: two copies'
        check(f'2 upgrade, then start: {label}',
              said.returncode == 0 and len(before) == 1 and len(names(folder)) == expected,
              str(names(folder)))


def crash_loop():
    folder = new_db('crash')
    for _ in range(14):
        cli(folder, 'backup').check_returncode()
    for days, path in enumerate(reversed(copies(folder))):
        age(path, days * 24 * HOUR_S + HOUR_S)
    before = names(folder)

    for _ in range(4):
        kill(start(folder))
    run_once(folder)
    check('3 five starts, four killed at once: the 14 older copies are all still there',
          len(before) == 14 and names(folder) == before, f'{len(names(folder))} copies')


def old_copy():
    folder = new_db('old')
    cli(folder, 'backup').check_returncode()
    age(copies(folder)[-1], 25 * HOUR_S)
    run_once(folder)
    check('4 newest copy 25 h old: the start makes one', len(copies(folder)) == 2,
          str(names(folder)))


def due_while_running():
    folder = new_db('due')
    cli(folder, 'backup').check_returncode()
    due = time.time() + 12
    age(copies(folder)[-1], 24 * HOUR_S - 12)
    server = start(folder)
    time.sleep(SETTLE_S)
    early = len(copies(folder)) if time.time() < due else None

    while len(copies(folder)) < 2 and time.time() < due + 10:
        time.sleep(0.2)
    late = time.time() - due
    count = len(copies(folder))
    kill(server)
    check('5 newest copy 24 h old in 12 s: none before, one when due',
          early == 1 and count == 2 and -0.5 < late < 5, f'{late:+.1f} s from due')


def future_copy():
    folder = new_db('future')
    cli(folder, 'backup').check_returncode()
    age(copies(folder)[-1], -48 * HOUR_S)
    run_once(folder)
    check('6 newest copy dated 48 h ahead: the start makes one', len(copies(folder)) == 2,
          str(names(folder)))


def failed_copy():
    folder = new_db('failed')
    db = folder / 'ed_deposits.db'
    good = db.read_bytes()
    db.write_bytes(b'not a database, ' * 512)
    said = cli(folder, 'backup')
    left = names(folder)

    db.write_bytes(good)
    run_once(folder)
    made = copies(folder)
    check('7 failed backup: exit 1, no file left; the next start makes a whole one',
          said.returncode != 0 and 'DatabaseError' in said.stderr and not left
          and len(made) == 1 and commanders(made[0]) == ['E2E One'],
          f'left {left}, then {names(folder)}')


def main():
    archive = subprocess.run(['git', '-C', str(REPO), 'archive', '--format=zip', 'v2.1.0'],
                             check=True, capture_output=True).stdout
    zipfile.ZipFile(io.BytesIO(archive)).extractall(OLD)

    for step in (first_start, update_order, crash_loop, old_copy, due_while_running,
                 future_copy, failed_copy):
        step()


try:
    main()
except Exception:
    check('harness ran without an exception', False, traceback.format_exc())
finally:
    for process in running:
        if process.poll() is None:
            process.kill()

passed = sum(line.startswith('PASS') for line in lines)
lines.append(f'{passed}/{len(lines)} passed')
print(lines[-1])
(OUT / 'report.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
sys.exit(0 if passed == len(lines) - 1 else 1)
