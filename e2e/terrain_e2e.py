"""Terrain words from the plugin to the server and to the teammates. Premise: e2e/terrain.md

    python e2e/terrain_e2e.py        the plugin's Python (3.13, requests); .venv here; about 1 min
    git tags v2.1.1 here and v8.2.2 in PLUGIN_DIR (default: EDMC's plugins folder)

Writes e2e/out/terrain_e2e/report.txt; exit 0 when every check passes.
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
OLD_PLUGIN = OUT / 'plugin_8.2.2'
OLD_SERVER = OUT / 'server_2.1.1'

JUNK = ('Rough', 'so rough', '<b>', 'rоugh', 'roughgroundx', '', 7, ['rough'], {'a': 1}, True)

lines = []
running = []


def check(name, ok, detail=''):
    lines.append(f"{'PASS' if ok else 'FAIL'} {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


### CHILD: one commander's plugin ###

def child(plugin, url, key, changes):
    """One round of the plugin's upload worker. `changes`: {body: fields}, a new own bookmark or
    an edit of a stored one. Prints rs_api.bookmarks() as {body: terrain, team} and the status."""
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

    marks = {b['body']: {'terrain': b['terrain'], 'team': b['team']} for b in rs_api.bookmarks()}
    print(json.dumps({'marks': marks, 'status': status}))


def save(database, rs_api, spotcard, body, fields):
    """`fields` on the stored bookmark of `body`, else a new one."""
    stored = next((b for b in rs_api.bookmarks() if b['body'] == body), None)
    if stored is None:
        spotcard.save({'system': 'E2E Terrain', 'planet_name': body, 'commodity': 'Monazite',
                       'latitude': 10.0, 'longitude': 20.0, 'planet_radius': 2_000_000.0,
                       'rigs': 2, 'amount': 'High', 'density': 'High', 'location_index': 1,
                       'marked_at': '2026-12-13T10:00:00+00:00', 'commander': 'x', **fields})
        return

    conn = sqlite3.connect(database.PATH)
    statement = 'SELECT data FROM bookmarks WHERE id = ?'
    data = json.loads(conn.execute(statement, (stored['id'],)).fetchone()[0])
    data.update(fields)
    conn.execute('UPDATE bookmarks SET data = ? WHERE id = ?', (json.dumps(data), stored['id']))
    conn.commit()
    conn.close()


### PARENT ###

def access_key(name):
    statement = 'SELECT access_key FROM commander WHERE name = ?'
    with sqlite3.connect(DB) as conn:
        return conn.execute(statement, (name,)).fetchone()[0]


def plugin_round(name, url, changes=None, plugin=PLUGIN):
    """`name`'s plugin for one round; {'marks', 'status'} of child()."""
    folder = OUT / name
    folder.mkdir(exist_ok=True)
    env = {**os.environ, 'LOCALAPPDATA': str(folder), 'PYTHONDONTWRITEBYTECODE': '1'}
    command = [sys.executable, __file__, '--child', str(plugin), url,
               access_key(name), json.dumps(changes or {})]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(done.stderr[-1500:])

    return json.loads(done.stdout.splitlines()[-1])


def settings():
    return {**os.environ, 'DEPOSITS_DB': str(DB), 'DEPOSITS_ENV': str(OUT / 'none.env'),
            'LOG_DIR': str(OUT / 'logs'), 'PID_FILE': str(OUT / 'server.pid'),
            'ADMIN_PASSWORD': '', 'TEAMSERVER_RELEASES': 'http://127.0.0.1:9'}


def cli(*args):
    command = [VPY, 'deposits_cli.py', *args]
    subprocess.run(command, cwd=OLD_SERVER, env=settings(), check=True, capture_output=True)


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
    """Terrain name of the deposit on `body` in the server's db; 'no deposit' without one."""
    statement = ('SELECT t.name FROM deposit d JOIN body b ON b.id = d.body_id '
                 'LEFT JOIN terrain t ON t.id = d.terrain_id WHERE b.name = ?')
    with sqlite3.connect(DB) as conn:
        row = conn.execute(statement, (body,)).fetchone()

    return row[0] if row else 'no deposit'


def post(name, body, terrain):
    """A deposit as JSON, for words no plugin sends."""
    entry = {'system': 'E2E Terrain', 'body': body, 'location': 1, 'material': 'Monazite',
             'rigs': 3, 'latitude': 10.0, 'longitude': 20.0, 'planet_radius': 2_000_000.0,
             'amount': 'High', 'density': 'Medium', 'depleted': False, 'depleted_at': None,
             'marked_at': '2026-12-13T10:00:00Z', 'commander': 'x', 'terrain': terrain}

    return requests.post(URL['now'], json={'access_key': access_key(name), 'deposits': [entry]},
                         timeout=10)


URL = {}


def unpack(repo, tag, folder):
    command = ['git', '-C', str(repo), 'archive', '--format=zip', tag]
    archive = subprocess.run(command, check=True, capture_output=True).stdout
    zipfile.ZipFile(io.BytesIO(archive)).extractall(folder)


def on_old_server():
    URL['now'] = start(OLD_SERVER)
    plugin_round('Ada', URL['now'], {'E2E Early': {'terrain': 'rough'},
                                     'E2E Flat': {'terrain': 'flat'},
                                     'E2E Hills': {'terrain': 'hills'}})
    check('1 control, server 2.1.1: rough from the plugin stored as none',
          stored('E2E Early') is None and stored('E2E Flat') == 'flat', repr(stored('E2E Early')))
    stop()


def spotter():
    URL['now'] = start(REPO)
    ada = plugin_round('Ada', URL['now'], {'E2E Rough': {'terrain': 'rough'}})
    check('2 server of this checkout on the 2.1.1 db, no upgrade: rough stored',
          stored('E2E Rough') == 'rough', f"{stored('E2E Rough')!r}, {ada['status']!r}")

    before = stored('E2E Early')
    plugin_round('Ada', URL['now'], {'E2E Early': {'rigs': 5}})
    check('3 sent as rough to 2.1.1: none until the spotter edits it, then rough',
          before is None and stored('E2E Early') == 'rough',
          f"{before!r} -> {stored('E2E Early')!r}")

    kept = stored('E2E Flat'), stored('E2E Hills')
    plugin_round('Ada', URL['now'], {'E2E Flat': {'terrain': 'rough'},
                                     'E2E Hills': {'terrain': None}})
    changed = stored('E2E Flat'), stored('E2E Hills')
    check('4 flat and hills kept; flat changed to rough, hills cleared by the spotter',
          kept == ('flat', 'hills') and changed == ('rough', None), f'{kept} -> {changed}')


def teammates():
    bob = plugin_round('Bob', URL['now'])
    got = {body: mark['terrain'] for body, mark in bob['marks'].items()}
    check("5 teammate's plugin, this checkout: rough downloaded",
          got == {'E2E Early': 'rough', 'E2E Rough': 'rough', 'E2E Flat': 'rough',
                  'E2E Hills': None}, str(got))

    cid = plugin_round('Cid', URL['now'], {'E2E Cid': {'terrain': 'flat'}}, OLD_PLUGIN)
    got = {body: mark['terrain'] for body, mark in cid['marks'].items()}
    check('6 teammate on 8.2.2: every bookmark arrives, rough as not set, own upload stored',
          len(got) == 5 and got['E2E Rough'] is None and stored('E2E Cid') == 'flat', str(got))


def other_words():
    answer = post('Ada', 'E2E Lava', 'lava')
    bob = plugin_round('Bob', URL['now'])['marks']
    check('7 a word no plugin knows: stored; the plugin takes the bookmark, terrain not set',
          answer.status_code == 200 and stored('E2E Lava') == 'lava'
          and 'E2E Lava' in bob and bob['E2E Lava']['terrain'] is None, f"{bob.get('E2E Lava')}")

    wrong = []
    for number, word in enumerate(JUNK):
        code = post('Ada', f'E2E Junk {number}', word).status_code
        if code != 200 or stored(f'E2E Junk {number}') is not None:
            wrong.append((word, code, stored(f'E2E Junk {number}')))
    with sqlite3.connect(DB) as conn:
        words = [name for name, in conn.execute('SELECT name FROM terrain ORDER BY id')]
    check(f'8 {len(JUNK)} junk values: bookmark stored, terrain none, no row in terrain',
          not wrong and words == ['flat', 'hills', 'rough', 'lava'], f'{wrong} {words}')

    post('Bob', 'E2E Rough', 'flat')
    check("9 a teammate sends flat for Ada's rough: rough stays", stored('E2E Rough') == 'rough',
          repr(stored('E2E Rough')))


def back_to_old():
    stop()
    URL['now'] = start(OLD_SERVER)
    dan = plugin_round('Dan', URL['now'])['marks']
    check('10 back to 2.1.1 on the same db: starts, hands out rough',
          dan.get('E2E Rough', {}).get('terrain') == 'rough', str(dan.get('E2E Rough')))


def main():
    DB.parent.mkdir()
    unpack(REPO, 'v2.1.1', OLD_SERVER)
    unpack(PLUGIN, 'v8.2.2', OLD_PLUGIN)
    cli('init')
    for name in ('Ada', 'Bob', 'Cid', 'Dan'):
        cli('add', name)

    for step in (on_old_server, spotter, teammates, other_words, back_to_old):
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
