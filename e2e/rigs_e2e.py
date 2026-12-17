"""Rigs over 6 stored as 6, from the plugin, a JSON upload and the import. Premise: e2e/rigs.md

    python e2e/rigs_e2e.py        the plugin's Python (3.13, requests); .venv here; about 1 min
    git tag v2.1.2 here; the plugin checkout in PLUGIN_DIR (default: EDMC's plugins folder)

Writes e2e/out/rigs_e2e/report.txt; exit 0 when every check passes.
"""
import io
import json
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
import types
import zipfile

import requests

import e2eout

REPO = pathlib.Path(__file__).resolve().parent.parent
OUT = pathlib.Path(e2eout.fresh(__file__))
DB = OUT / 'server' / 'ed_deposits.db'
VPY = REPO / '.venv' / 'Scripts' / 'python.exe'
PLUGIN = pathlib.Path(os.environ.get('PLUGIN_DIR') or pathlib.Path(
    os.environ['LOCALAPPDATA'], 'EDMarketConnector', 'plugins', 'RhinoSpotter'))
OLD_SERVER = OUT / 'server_2.1.2'
SYSTEM = 'E2E Rigs'

lines = []
running = []
URL = {}


def check(name, ok, detail=''):
    lines.append(f"{'PASS' if ok else 'FAIL'} {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


### CHILD: one commander's plugin ###

def child(plugin, url, key, changes):
    """One round of the plugin's upload worker. `changes`: {body: fields}, a new own bookmark or
    an edit of a stored one. Prints {body: rigs} of rs_api.bookmarks() and the status."""
    values = {}
    config = types.SimpleNamespace(
        get_str=lambda name, default=None: values.get(name, default),
        get_bool=lambda name, default=False: values.get(name, default),
        set=values.__setitem__)
    sys.modules['config'] = types.SimpleNamespace(config=config)
    sys.path.insert(0, plugin)
    import rs_api
    from rs_core import database, spotcard, upload

    assert database.PATH.startswith(str(OUT)), database.PATH
    for body, fields in json.loads(changes).items():
        save(database, rs_api, spotcard, body, fields)

    values[upload.UPLOAD_URL_KEY], values[upload.UPLOAD_ACCESS_KEY_KEY] = url, key
    upload.NEW_BOOKMARKS_CHECK_INTERVAL = 0.5
    worker = upload.UploadCore()
    worker.update(True)
    # 5 intervals: upload, download, and a second round that must stay quiet.
    time.sleep(2.5)
    status = worker.status_msg
    worker.update(False)

    marks = {b['body']: b['rigs'] for b in rs_api.bookmarks()}
    print(json.dumps({'marks': marks, 'status': status}))


def save(database, rs_api, spotcard, body, fields):
    """`fields` on the stored bookmark of `body` (data and its columns), else a new one."""
    stored = next((b for b in rs_api.bookmarks() if b['body'] == body), None)
    if stored is None:
        spotcard.save({'system': SYSTEM, 'planet_name': body, 'commodity': 'Monazite',
                       'latitude': 10.0, 'longitude': 20.0, 'planet_radius': 2_000_000.0,
                       'rigs': 2, 'amount': 'High', 'density': 'High', 'location_index': 1,
                       'marked_at': '2026-12-13T10:00:00+00:00', 'commander': 'x', **fields})
        return

    conn = sqlite3.connect(database.PATH)
    data = json.loads(conn.execute('SELECT data FROM bookmarks WHERE id = ?',
                                   (stored['id'],)).fetchone()[0])
    data.update(fields)
    conn.execute('UPDATE bookmarks SET data = ?, rigs = ? WHERE id = ?',
                 (json.dumps(data), data.get('rigs'), stored['id']))
    conn.commit()
    conn.close()


### PARENT ###

def access_key(name):
    with sqlite3.connect(DB) as conn:
        return conn.execute('SELECT access_key FROM commander WHERE name = ?',
                            (name,)).fetchone()[0]


def plugin_round(name, changes=None):
    """`name`'s plugin for one round; {'marks', 'status'} of child()."""
    folder = OUT / name
    folder.mkdir(exist_ok=True)
    env = {**os.environ, 'LOCALAPPDATA': str(folder), 'PYTHONDONTWRITEBYTECODE': '1'}
    command = [sys.executable, __file__, '--child', str(PLUGIN), URL['now'],
               access_key(name), json.dumps(changes or {})]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(done.stderr[-1500:])

    return json.loads(done.stdout.splitlines()[-1])


def settings():
    return {**os.environ, 'DEPOSITS_DB': str(DB), 'DEPOSITS_ENV': str(OUT / 'none.env'),
            'LOG_DIR': str(OUT / 'logs'), 'PID_FILE': str(OUT / 'server.pid'),
            'ADMIN_PASSWORD': '', 'TEAMSERVER_RELEASES': 'http://127.0.0.1:9'}


def cli(code, *args):
    command = [VPY, 'deposits_cli.py', *args]

    return subprocess.run(command, cwd=code, env=settings(), check=True, capture_output=True,
                          text=True).stdout


def start(code):
    """The server in `code` on DB; its /submit address."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]

    with open(OUT / f'{code.name}.log', 'ab') as log:
        command = [VPY, '-m', 'uvicorn', 'deposits_server:app', '--port', str(port)]
        running.append(subprocess.Popen(command, cwd=code, env=settings(), stdout=log, stderr=log))

    for _ in range(100):
        try:
            requests.get(f'http://127.0.0.1:{port}/health', timeout=1)
            return f'http://127.0.0.1:{port}/submit'
        except requests.RequestException:
            time.sleep(0.2)

    raise RuntimeError(f'{code.name} does not answer, see {code.name}.log')


def stop():
    running[-1].terminate()
    running[-1].wait(10)


def stored(body):
    """(rigs, rev) of the deposit on `body` in the server's db; None without one."""
    statement = ('SELECT d.rigs, d.rev FROM deposit d JOIN body b ON b.id = d.body_id '
                 'WHERE b.name = ?')
    with sqlite3.connect(DB) as conn:
        return conn.execute(statement, (body,)).fetchone()


def entry(body, rigs, **over):
    return {'system': SYSTEM, 'body': body, 'location': 1, 'material': 'Monazite', 'rigs': rigs,
            'latitude': 30.0, 'longitude': 20.0, 'planet_radius': 2_000_000.0,
            'amount': 'High', 'density': 'Medium', 'depleted': False, 'depleted_at': None,
            'marked_at': '2026-12-13T10:00:00Z', 'commander': 'Ada', **over}


def post(name, entries):
    answer = requests.post(URL['now'], json={'access_key': access_key(name), 'deposits': entries},
                           timeout=10)

    return answer.status_code, answer.json()


def unpack(repo, tag, folder):
    command = ['git', '-C', str(repo), 'archive', '--format=zip', tag]
    archive = subprocess.run(command, check=True, capture_output=True).stdout
    zipfile.ZipFile(io.BytesIO(archive)).extractall(folder)


def control():
    URL['now'] = start(OLD_SERVER)
    plugin_round('Ada', {'E2E Nine': {'rigs': 9}})
    check('1 control, server 2.1.2: 9 rigs from the plugin stored as 9',
          stored('E2E Nine')[0] == 9, str(stored('E2E Nine')))
    stop()


def upgraded():
    """This checkout on the 2.1.2 db that holds 9 rigs: refused until upgrade, which caps once."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    command = [VPY, '-m', 'uvicorn', 'deposits_server:app', '--port', str(port)]
    try:
        refused = subprocess.run(command, cwd=REPO, env=settings(), capture_output=True,
                                 text=True, timeout=30)
        said = refused.stdout + refused.stderr
        ok = refused.returncode != 0 and 'rigs over 6 stored as 6' in said and 'upgrade' in said
    except subprocess.TimeoutExpired:
        ok, said = False, 'server kept running'
    check('2 this checkout refuses the 2.1.2 db with 9 rigs and names upgrade', ok,
          said.strip().splitlines()[-1] if said.strip() else '')

    before = stored('E2E Nine')
    first = cli(REPO, 'upgrade')
    after = stored('E2E Nine')
    second = cli(REPO, 'upgrade')
    again = stored('E2E Nine')
    check('3 upgrade: 9 stored as 6 with a new rev, said in its output; '
          'a second one changes nothing',
          before[0] == 9 and after[0] == 6 and after[1] > before[1] and again == after
          and 'Rigs over 6 stored as 6: 1 deposits' in first and 'Rigs over 6' not in second,
          f'{before} -> {after} -> {again}')


def spotter():
    URL['now'] = start(REPO)
    ada = plugin_round('Ada', {'E2E Twelve': {'rigs': 12}})
    check('4 this checkout: 12 rigs from the plugin stored as 6',
          stored('E2E Twelve')[0] == 6, f"{stored('E2E Twelve')}, {ada['status']!r}")

    before = stored('E2E Nine')
    plugin_round('Ada', {'E2E Nine': {'density': 'Low'}})
    after = stored('E2E Nine')
    plugin_round('Ada')
    quiet = stored('E2E Nine')
    check('5 spotter edits the bookmark that holds 9 locally: rigs stay 6, the edit gets one rev; '
          'a quiet round keeps it',
          before[0] == 6 and after[0] == 6 and after[1] > before[1] and quiet == after,
          f'{before} -> {after} -> {quiet}')

    rev = stored('E2E Twelve')
    # As the plugin sent it (save() defaults), rigs 12 again.
    status, answer = post('Ada', [entry('E2E Twelve', 12, latitude=10.0, density='High')])
    check('6 the same 12 sent again: same, rev unchanged',
          status == 200 and answer.get('same') == 1 and stored('E2E Twelve') == rev,
          f'{status} {answer} {rev} -> {stored("E2E Twelve")}')


def teammate():
    bob = plugin_round('Bob')
    got = {body: rigs for body, rigs in bob['marks'].items()}
    check("7 teammate's plugin: both bookmarks downloaded with 6 rigs",
          got == {'E2E Nine': 6, 'E2E Twelve': 6}, str(got))


def edges():
    sent = {'E2E Seven': 7, 'E2E 99': 99, 'E2E Six': 6, 'E2E Zero': 0, 'E2E None': None,
            'E2E Hundred': 100}
    status, answer = post('Ada', [entry(body, rigs) for body, rigs in sent.items()])
    got = {body: stored(body)[0] if stored(body) else 'no deposit' for body in sent}
    want = {'E2E Seven': 6, 'E2E 99': 6, 'E2E Six': 6, 'E2E Zero': 0, 'E2E None': None,
            'E2E Hundred': 'no deposit'}
    check('8 JSON upload: 7 and 99 stored as 6; 6, 0, none kept; 100 refused, the rest stored',
          status == 200 and got == want and answer.get('new') == 5 and answer.get('skipped') == 1,
          f'{status} {answer} {got}')


def lower():
    plugin_round('Ada', {'E2E Twelve': {'rigs': 5}})
    check('9 spotter lowers 12 to 5: stored 5', stored('E2E Twelve')[0] == 5,
          str(stored('E2E Twelve')))
    stop()


def imported():
    path = OUT / 'import.json'
    path.write_text(json.dumps([entry('E2E Import', 13)]), encoding='utf-8')
    output = cli(REPO, 'import', str(path))
    check('10 deposits_cli.py import: 13 rigs stored as 6', stored('E2E Import')[0] == 6,
          f"{stored('E2E Import')}, {output.strip().splitlines()[-1]!r}")


def main():
    DB.parent.mkdir()
    unpack(REPO, 'v2.1.2', OLD_SERVER)
    cli(OLD_SERVER, 'init')
    for name in ('Ada', 'Bob'):
        cli(OLD_SERVER, 'add', name)

    for step in (control, upgraded, spotter, teammate, edges, lower, imported):
        step()


def report():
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

    return 0 if passed == len(lines) - 1 else 1


if '--child' in sys.argv:
    # e2eout.fresh keeps the parent's folder with --child.
    child(*sys.argv[2:])
else:
    sys.exit(report())
