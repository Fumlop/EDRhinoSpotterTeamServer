"""Team maps: upload, store, download (2.6.0, admin delete 3.0.0). Premise: e2e/map_server.md

    py -3.13 e2e/map_server_e2e.py       the plugin's Python (3.13, requests); .venv here; ~30 s
    git tag v2.5.2 here

Writes e2e/out/map_server_e2e/report.txt; exit 0 when every check passes. All names are made up.
"""
import io
import json
import os
import pathlib
import re
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
import zipfile

import requests

import e2eout

REPO = pathlib.Path(__file__).resolve().parent.parent
OUT = pathlib.Path(e2eout.fresh(__file__))
DB = OUT / 'server' / 'ed_deposits.db'
VPY = REPO / '.venv' / 'Scripts' / 'python.exe'
OLD_SERVER = OUT / 'server_2.5.2'
SYSTEM, ADDRESS = 'E2E Mapvale', 4712
BODY = f'{SYSTEM} 2 a'
OTHER = f'{SYSTEM} 3 b'
MAP_PAGE = 2                # sets a download page, for this run
MAP_PAGE_CHARS = 1500       # characters of points a page, for this run: about 60 points
MAX_POINTS = 300
MAP_SETS_PER_DAY = 12

PASSWORD = 'e2e-Maps-' + 'r8Kn4Yd2Wc'


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


ADMIN = f'http://127.0.0.1:{free_port()}'
lines = []
running = []
URL = {}


def check(name, ok, detail=''):
    lines.append(f"{'PASS' if ok else 'FAIL'} {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


def settings():
    return {**os.environ, 'DEPOSITS_DB': str(DB), 'DEPOSITS_ENV': str(OUT / 'none.env'),
            'LOG_DIR': str(OUT / 'logs'), 'PID_FILE': str(OUT / 'server.pid'),
            'ADMIN_PASSWORD': PASSWORD, 'ADMIN_PORT': ADMIN.rsplit(':', 1)[1],
            'TEAMSERVER_RELEASES': 'http://127.0.0.1:9', 'RATE_PER_MIN': '10000',
            'MAP_PAGE': str(MAP_PAGE), 'MAP_PAGE_CHARS': str(MAP_PAGE_CHARS),
            'MAX_POINTS': str(MAX_POINTS), 'MAP_SETS_PER_DAY': str(MAP_SETS_PER_DAY)}


def cli(code, *args):
    command = [VPY, 'deposits_cli.py', *args]
    return subprocess.run(command, cwd=code, env=settings(), check=True, capture_output=True,
                          text=True).stdout


def start(code):
    """The server in `code` on DB; its /submit address."""
    port = free_port()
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


def unpack(repo, tag, folder):
    command = ['git', '-C', str(repo), 'archive', '--format=zip', tag]
    archive = subprocess.run(command, check=True, capture_output=True).stdout
    zipfile.ZipFile(io.BytesIO(archive)).extractall(folder)


def query(sql, *args):
    with sqlite3.connect(DB) as conn:
        return conn.execute(sql, args).fetchall()


def key(name):
    return query('SELECT access_key FROM commander WHERE name = ?', name)[0][0]


def post(name, **body):
    answer = requests.post(URL['now'], json={'access_key': key(name), 'deposits': [], **body},
                           timeout=10)
    try:
        return answer.status_code, answer.json()
    except ValueError:
        return answer.status_code, {'text': answer.text[:200]}


def points(n, lat=-12.0, lon=33.0):
    """`n` made-up drive points 300 m apart, 7 decimals (the server keeps 6)."""
    return [[lat + i * 0.0027123456, lon + i * 0.0011987654] for i in range(n)]


def centre(location, lat=-12.0, lon=33.0, border_m=1800):
    return {'location': location, 'center': [lat, lon], 'border_m': border_m}


BODY_IDS = {}


def map_set(drive, saved_at, centres=(), body=BODY, **over):
    # One journal BodyID per body name: get_body matches on it before the name.
    body_id = BODY_IDS.setdefault(body, 15 + len(BODY_IDS))
    return {'system': SYSTEM, 'system_address': ADDRESS, 'body': body, 'body_id': body_id,
            'points': drive, 'centres': list(centres), 'saved_at': saved_at, **over}


def stored(name, body=BODY):
    """(points, centres, first_rev, rev, deleted) of `name`'s set on `body`, or None."""
    statement = ('SELECT m.points, m.centres, m.first_rev, m.rev, m.deleted_time IS NOT NULL '
                 'FROM map_set m JOIN body b ON b.id = m.body_id '
                 'JOIN commander c ON c.id = m.commander_id WHERE c.name = ? AND b.name = ?')
    rows = query(statement, name, body)
    if not rows:
        return None
    drive, centres, first, rev, gone = rows[0]
    return json.loads(drive), json.loads(centres), first, rev, bool(gone)


def deposit(lat):
    return {'system': SYSTEM, 'system_address': ADDRESS, 'body': BODY, 'location': 1,
            'material': 'Monazite', 'rigs': 3, 'latitude': lat, 'longitude': 20.0,
            'planet_radius': 2_000_000.0, 'amount': 'High', 'density': 'Medium',
            'depleted': False, 'depleted_at': None, 'marked_at': '2026-12-13T10:00:00Z'}


SHAPES = []                 # per page of the last download: (sets, characters of points, more)


def download(name, after=0):
    """Every map page from `after` -> (entries, last map_rev, pages); SHAPES per page."""
    entries, pages = [], 0
    SHAPES.clear()
    while True:
        status, answer = post(name, maps_after=after)
        pages += 1
        if status != 200:
            return entries, after, f'status {status}'
        page = answer.get('maps', [])
        SHAPES.append((len(page), [len(json.dumps(e['points'], separators=(',', ':')))
                                   for e in page], answer.get('maps_more')))
        entries += page
        after = answer.get('map_rev', after)
        if not answer.get('maps_more') or pages > 50:
            return entries, after, pages


def upgrade():
    unpack(REPO, 'v2.5.2', OLD_SERVER)
    cli(OLD_SERVER, 'init')
    for name in ('Ada', 'Bob', 'Cleo'):
        cli(OLD_SERVER, 'add', name)
    URL['now'] = start(OLD_SERVER)
    status, _ = post('Ada', deposits=[deposit(10.0)])
    seen = {'system': SYSTEM, 'body': BODY, 'location': 3, 'materials': ['Gold'],
            'saved_at': '2026-12-22T09:00:00Z'}
    post('Ada', seen=[seen])
    stop()
    before = (query('SELECT count(*) FROM deposit')[0][0], query('SELECT count(*) FROM seen')[0][0])

    command = [VPY, '-m', 'uvicorn', 'deposits_server:app', '--port', '1']
    try:
        refused = subprocess.run(command, cwd=REPO, env=settings(), capture_output=True,
                                 text=True, timeout=30)
        said = refused.stdout + refused.stderr
        ok = refused.returncode != 0 and 'create map_set' in said and 'upgrade' in said
    except subprocess.TimeoutExpired:
        ok, said = False, 'server kept running'
    check('1 2.6.0 refuses the 2.5.2 db, names "create map_set" and upgrade', ok and status == 200,
          said.strip().splitlines()[-1] if said.strip() else '')

    first = cli(REPO, 'upgrade')
    tables = {row[0] for row in query("SELECT name FROM sqlite_master WHERE type = 'table'")}
    version = query("SELECT value FROM setting WHERE name = 'db_version'")[0][0]
    after = (query('SELECT count(*) FROM deposit')[0][0], query('SELECT count(*) FROM seen')[0][0])
    check('2 upgrade: table map_set, db_version 2.6.0, deposits and seen rows kept',
          'map_set' in tables and version == '2.6.0' and after == before == (1, 1),
          f'{version}, before {before} after {after}, {first.strip().splitlines()[-1]!r}')
    second = cli(REPO, 'upgrade')
    check('3 a second upgrade changes nothing', 'db_version' not in second
          and query('SELECT count(*) FROM map_set')[0][0] == 0, second.strip().splitlines()[-1])


def store():
    URL['now'] = start(REPO)
    status, answer = post('Ada', deposits=[deposit(11.0)])
    check('4 a request without "maps" (plugin 8.7.3 and before): as before, features '
          '["seen", "seen_owner", "maps"], map_rev 0, no map_counts',
          status == 200 and answer.get('new') == 1 and 'map_counts' not in answer
          and answer.get('features') == ['seen', 'seen_owner', 'maps']
          and answer.get('map_rev') == 0 and 'maps' not in answer, str(answer))
    revs = (answer.get('rev'), answer.get('seen_rev'))

    drive = points(40)
    status, answer = post('Ada', maps=[map_set(drive, '2026-12-22T10:00:00Z', [centre(4)])])
    got = stored('Ada')
    rounded = [[round(lat, 6), round(lon, 6)] for lat, lon in drive]
    check('5 a set of 40 points, centre at loc 4: new, first_rev = rev = 1, points to 6 decimals',
          status == 200 and answer.get('map_counts', {}).get('new') == 1 and got is not None
          and got[0] == rounded and got[1] == [centre(4)] and got[2:] == (1, 1, False),
          f'{answer.get("map_counts")} {got and got[2:]}')

    status, answer = post('Ada', maps=[map_set(drive, '2026-12-22T10:05:00Z', [centre(4)])])
    check('6 the same set again: same, rev unchanged',
          answer.get('map_counts', {}).get('same') == 1 and stored('Ada')[2:] == (1, 1, False),
          f'{answer.get("map_counts")} {stored("Ada")[2:]}')

    status, answer = post('Ada', maps=[map_set(points(50), '2026-12-22T10:10:00Z', [centre(4)])])
    changed = stored('Ada')
    post('Ada', maps=[map_set(points(5), '2026-12-22T09:00:00Z', [centre(4)])])
    check('7 10 more points: changed, rev 2, first_rev 1 kept; an older set (09:00) ignored',
          answer.get('map_counts', {}).get('changed') == 1 and len(changed[0]) == 50
          and changed[2:] == (1, 2, False) and stored('Ada') == changed,
          f'{answer.get("map_counts")} {changed[2:]}, after old {len(stored("Ada")[0])} points')

    post('Bob', maps=[map_set(points(10, lon=34.0), '2026-12-22T10:00:00Z', body=OTHER)])
    check("8 Bob's set on another body: Ada's untouched",
          stored('Ada') == changed and stored('Bob', OTHER)[2:] == (3, 3, False),
          f'{stored("Bob", OTHER)[2:]}')

    status, answer = post('Bob', maps=[map_set(points(30, lat=-12.05), '2026-12-22T10:20:00Z',
                                               [centre(4, -12.06), centre(7, -12.2)])])
    bob = stored('Bob')
    check("9 Bob's set with centres at loc 4 (Ada's) and 7: points stored, loc 4 dropped, loc 7 "
          "kept, centres_skipped 1; Ada's centre unchanged",
          answer.get('map_counts', {}).get('new') == 1
          and answer.get('map_counts', {}).get('centres_skipped') == 1
          and len(bob[0]) == 30 and [c['location'] for c in bob[1]] == [7]
          and stored('Ada')[1] == [centre(4)],
          f'{answer.get("map_counts")} Bob centres {bob[1]}')

    status, answer = post('Ada', maps=[map_set([], '2026-12-22T10:30:00Z', [centre(4)])])
    check("10 Ada's [] (3.0.0: only the admin deletes): skipped 1, her set unchanged",
          status == 200 and answer.get('map_counts', {}).get('skipped') == 1
          and stored('Ada') == changed, f'{answer.get("map_counts")} {stored("Ada")[2:]}')

    post('Ada', maps=[map_set(points(20), '2026-12-22T10:32:00Z')])
    status, answer = post('Bob', maps=[map_set(points(30, lat=-12.05), '2026-12-22T10:35:00Z',
                                               [centre(4, -12.06), centre(7, -12.2)])])
    bob_centres = [c['location'] for c in stored('Bob')[1]]
    status, answer = post('Ada', maps=[map_set(points(20), '2026-12-22T10:40:00Z', [centre(4)])])
    back = stored('Ada')
    check("11 Ada drops her centre: loc 4 free, Bob's stored on his next upload; Ada's centre "
          "there again: dropped, first_rev 1 kept (paint order)",
          bob_centres == [4, 7] and back[4] is False and back[2] == 1 and back[1] == []
          and answer.get('map_counts', {}).get('centres_skipped') == 1,
          f'Bob {bob_centres}, Ada {back[2:]} {back[1]}')

    with sqlite3.connect(DB) as conn:
        conn.execute("UPDATE commander SET active = 0 WHERE name = 'Bob'")
    status, answer = post('Ada', maps=[map_set(points(20), '2026-12-22T10:45:00Z', [centre(4)])])
    taken = stored('Ada')[1]
    with sqlite3.connect(DB) as conn:
        conn.execute("UPDATE commander SET active = 1 WHERE name = 'Bob'")
    post('Ada', maps=[map_set(points(20), '2026-12-22T10:50:00Z')])
    check("11b Bob disabled: his centre at loc 4 blocks nobody, Ada's stored; Ada drops it again",
          taken == [centre(4)] and answer.get('map_counts', {}).get('centres_skipped') == 0
          and stored('Ada')[1] == [], f'{taken} {answer.get("map_counts")}')

    with sqlite3.connect(DB) as conn:
        conn.execute("UPDATE commander SET deleted_time = '2026-12-22 10:00:00' WHERE name = 'Bob'")
    status, answer = post('Ada', maps=[map_set(points(20), '2026-12-22T10:52:00Z', [centre(4)])])
    taken = stored('Ada')[1]
    with sqlite3.connect(DB) as conn:
        conn.execute("UPDATE commander SET deleted_time = NULL WHERE name = 'Bob'")
    post('Ada', maps=[map_set(points(20), '2026-12-22T10:54:00Z')])
    check("11c Bob deleted (still active): his centre at loc 4 blocks nobody; Ada drops it again",
          taken == [centre(4)] and answer.get('map_counts', {}).get('centres_skipped') == 0
          and stored('Ada')[1] == [], f'{taken} {answer.get("map_counts")}')

    n = query('SELECT count(*) FROM map_set')[0][0]
    bad = [map_set(points(MAX_POINTS + 1), '2026-12-22T11:00:00Z'),
           map_set([], '2026-12-22T11:00:00Z', [centre(5)]),
           map_set([[91.0, 0.0]], '2026-12-22T11:00:00Z'),
           map_set([[0.0, 181.0]], '2026-12-22T11:00:00Z'),
           map_set([[0.0]], '2026-12-22T11:00:00Z'),
           map_set([['1', 2]], '2026-12-22T11:00:00Z'),
           map_set('x', '2026-12-22T11:00:00Z'),
           map_set(points(3), '2026-12-22T11:00:00Z', [centre(0)]),
           map_set(points(3), '2026-12-22T11:00:00Z', [centre(5), centre(5)]),
           map_set(points(3), '2026-12-22T11:00:00Z', [centre(5, border_m=0)]),
           map_set(points(3), '2026-12-22T11:00:00Z', [centre(5, border_m=20001)]),
           map_set([[10 ** 400, 0.0]], '2026-12-22T11:00:00Z'),
           map_set(points(3), '2026-12-22T11:00:00Z', [centre(5, border_m=10 ** 400)]),
           map_set(points(3), '2013-01-01T00:00:00Z'),
           map_set(points(3), None),
           map_set(points(3), '2026-12-22T11:00:00Z', body=''),
           'junk']
    good = map_set(points(MAX_POINTS, lat=-30.0), '2026-12-22T11:00:00Z',
                   [centre(5, border_m=None)], body=f'{SYSTEM} 4 c', note='x', colour='red')
    alone = [post('Cleo', maps=[one]) for one in bad]
    stored_bad = query('SELECT count(*) FROM map_set')[0][0] - n
    status, answer = post('Cleo', maps=bad + [good])
    check(f'12 each of {len(bad)} bad sets alone: 200, skipped 1, nothing stored; in one batch '
          f'with a good one ({MAX_POINTS} points, no border, unknown keys note, colour): '
          f'skipped {len(bad)}, the good one stored',
          all(code == 200 and got.get('map_counts', {}).get('skipped') == 1
              for code, got in alone) and stored_bad == 0 and status == 200
          and answer.get('map_counts') == {'new': 1, 'changed': 0, 'same': 0,
                                           'skipped': len(bad), 'centres_skipped': 0}
          and query('SELECT count(*) FROM map_set')[0][0] == n + 1,
          f'{[got.get("map_counts", got) for _, got in alone]} {stored_bad} stored, '
          f'{answer.get("map_counts")}')

    codes = [post('Cleo', maps=value)[0] for value in ('x', 5, {'a': 1}, None)]
    codes += [post('Cleo', maps_after=value)[0] for value in ('x', -1, 2 ** 70, 1.5)]
    over = post('Cleo', maps=[map_set(points(1), '2026-12-22T11:00:00Z', body=f'{SYSTEM} {i}')
                              for i in range(51)])[0]
    check('12b "maps" not a list, "maps_after" not an integer: 200 each, ignored; 51 map sets '
          '(MAX_BATCH 50): 413', codes == [200] * 8 and over == 413, f'{codes} {over}')

    status, answer = post('Ada')
    check('13 deposit rev and seen rev not moved by map sets (older plugins poll nothing new)',
          (answer.get('rev'), answer.get('seen_rev')) == revs, f'{revs} -> {answer}')


def admin_login():
    """press(path, **form) -> status code, as the logged-in main admin."""
    login = requests.post(ADMIN + '/login', data={'name': '', 'password': PASSWORD}, timeout=10,
                          headers={'Sec-Fetch-Site': 'same-origin'}, allow_redirects=False)
    cookie = {'Cookie': login.headers.get('Set-Cookie', '').split(';')[0],
              'Sec-Fetch-Site': 'same-origin'}

    def press(path, **data):
        return requests.post(ADMIN + path, data=data, headers=cookie, timeout=10,
                             allow_redirects=False).status_code

    def page(path, **params):
        return requests.get(ADMIN + path, params=params, headers=cookie, timeout=10).text

    return press, page


def set_id(name, body):
    statement = ('SELECT m.id FROM map_set m JOIN body b ON b.id = m.body_id '
                 'JOIN commander c ON c.id = m.commander_id WHERE c.name = ? AND b.name = ?')

    return query(statement, name, body)[0][0]


def admin_delete(press, page):
    gone_body = f'{SYSTEM} 5 d'
    post('Cleo', maps=[map_set(points(4, lat=-40.0), '2026-12-22T11:30:00Z', body=gone_body)])
    before = stored('Cleo', gone_body)
    listed = page('/maps')
    count = 'SELECT count(*) FROM map_set'
    sets = query(count)[0][0]
    pressed = press(f'/maps/{set_id("Cleo", gone_body)}/delete', back='/maps')
    gone = stored('Cleo', gone_body)
    check('20 admin Maps page lists every set with points and Delete; Delete marks the set deleted '
          'with a new map rev, points and centres []',
          '>Maps<' in listed and gone_body in listed and 'Cleo' in listed
          and listed.count('/delete"') == sets
          and pressed == 303 and gone[:2] == ([], []) and gone[4] and gone[3] > before[3]
          and gone[2] == before[2], f'{pressed} {before[2:]} -> {gone[2:]}')

    status, answer = post('Cleo', maps=[map_set(points(6, lat=-40.0), '2026-12-22T11:40:00Z',
                                                [centre(9, -40.0)], body=gone_body)])
    shown = page('/maps', commander='Cleo')
    check('21 Cleo sends that body again (newer, changed): skipped, stays deleted, rev kept; the '
          'list filtered by commander shows Cleo only, the deleted set greyed "deleted"',
          answer.get('map_counts', {}).get('skipped') == 1 and stored('Cleo', gone_body) == gone
          and 'deleted 2026' in shown and 'Ada' not in shown and 'Bob' not in shown,
          f'{answer.get("map_counts")} {stored("Cleo", gone_body)[2:]}')


def teammates():
    press, page = admin_login()
    admin_delete(press, page)
    entries, top, pages = download('Bob')
    shapes = list(SHAPES)
    live = {(e['commander'], e['body']) for e in entries}
    want = {('Ada', BODY), ('Bob', BODY), ('Bob', OTHER), ('Cleo', f'{SYSTEM} 4 c')}
    mine = {(e['commander'], e['body']) for e in entries if e.get('mine')}
    ada = next((e for e in entries if e['commander'] == 'Ada'), {})
    bob = next((e for e in entries if e['commander'] == 'Bob' and e['body'] == BODY), {})
    bob_row = stored('Bob')
    check('14 full download (maps_after 0): live sets of everyone with points, centres, '
          "first_rev, rev, saved_at; Cleo's deleted 5 d left out; \"mine\" only on Bob's",
          live == want and not any(e.get('deleted') for e in entries)
          and query('SELECT count(*) FROM map_set WHERE deleted_time IS NOT NULL')[0][0] == 1
          and bob.get('centres') == bob_row[1] and [c['location'] for c in bob_row[1]] == [4, 7]
          and bob.get('rev') == bob_row[3]
          and bob.get('saved_at', '').startswith('2026-12-22T10:35')
          and mine == {('Bob', BODY), ('Bob', OTHER)} and ada.get('first_rev') == 1
          and len(ada.get('points', [])) == 20 and ada.get('system_address') == ADDRESS
          and ada.get('body_id') == 15 and top == query('SELECT max(rev) FROM map_set')[0][0],
          f'{sorted(live)} in {pages} pages, map_rev {top}, mine {sorted(mine)}')

    fits = all(count <= MAP_PAGE and (sum(sizes) <= MAP_PAGE_CHARS or count == 1)
               for count, sizes, _ in shapes)
    big = [sizes for _, sizes, _ in shapes if sizes and max(sizes) > MAP_PAGE_CHARS]
    more = [flag for _, _, flag in shapes]
    check(f'15 pages: at most {MAP_PAGE} sets and {MAP_PAGE_CHARS} characters of points each; a '
          'set over that sent alone on its page; every set arrives; maps_more true but on the '
          'last page',
          fits and big and all(len(sizes) == 1 for sizes in big) and len(entries) == len(want)
          and more == [True] * (len(more) - 1) + [False],
          f'pages (sets, chars): {shapes}')

    press(f'/maps/{set_id("Cleo", f"{SYSTEM} 4 c")}/delete', back='/maps')
    post('Ada', maps=[map_set(points(25), '2026-12-22T12:05:00Z')])
    more, last, _ = download('Bob', top)
    seen = {(e['commander'], bool(e.get('deleted'))) for e in more}
    check(f"16 after map_rev {top}: Cleo's set deleted (deleted: true), Ada's changed set",
          seen == {('Cleo', True), ('Ada', False)} and last > top, f'{sorted(seen)} rev {last}')

    with sqlite3.connect(DB) as conn:
        conn.execute("INSERT INTO blacklist (name, address, added_time) VALUES (?, NULL, ?)",
                     (SYSTEM, '2026-12-22 12:00:00'))
    hidden, _, _ = download('Bob')
    with sqlite3.connect(DB) as conn:
        conn.execute("UPDATE commander SET gets_blacklisted = 1 WHERE name = 'Cleo'")
    shown, _, _ = download('Cleo')
    check("17 blacklisted system: none to Bob; Cleo (gets_blacklisted) gets the 3 live sets",
          hidden == [] and len(shown) == 3, f'{len(hidden)} / {len(shown)}')
    with sqlite3.connect(DB) as conn:
        conn.execute('DELETE FROM blacklist')
        conn.execute("UPDATE commander SET gets_blacklisted = 0 WHERE name = 'Cleo'")

    _, bob_rev, _ = download('Bob', last)
    added = press('/blacklist', name=SYSTEM)
    entry_id = query('SELECT id FROM blacklist')[0][0]
    removed = press(f'/blacklist/{entry_id}/remove')
    again, newest, _ = download('Bob', bob_rev)
    check('17b system off the blacklist (admin UI): its 3 live map sets sent again with new map '
          'revs, no deleted one',
          (added, removed) == (303, 303) and len(again) == 3 and newest > bob_rev
          and not any(e.get('deleted') for e in again),
          f'{added} {removed}, {len(again)} sets, rev {bob_rev} -> {newest}')


def limit():
    n = query('SELECT count(*) FROM map_set')[0][0]
    status, answer = post('Bob', maps=[map_set(points(2), '2026-12-22T13:00:00Z',
                                               body=f'{SYSTEM} {i} z') for i in range(15)])
    check(f'18 15 new sets in one batch (limit {MAP_SETS_PER_DAY} a day with 2 already): 429, '
          'nothing stored',
          status == 429 and query('SELECT count(*) FROM map_set')[0][0] == n, f'{status} {answer}')
    log = ''.join(p.read_text(encoding='utf-8') for p in (OUT / 'logs').glob('*'))
    check('19 log: the skipped centre named with its owner, the admin delete, the skipped resend '
          'of a deleted set; no home path',
          re.search(r"map centre skipped .* loc 4, CMDR 'Bob': centre set by 'Ada'", log)
          and re.search(r'admin: map \d+ deleted', log)
          and "deleted by the admin" in log and os.path.expanduser('~') not in log, '')
    admin_list()
    stop()


def admin_list():
    """Maps page default NEWEST (20), all on a search; control room Bodies and PML
    Maps cards. 25 sets of Ada written into the db (MAP_SETS_PER_DAY 12 stops them by upload)."""
    ada_set = ("SELECT m.system_id, m.commander_id FROM map_set m JOIN commander c "
               "ON c.id = m.commander_id WHERE c.name = 'Ada'")
    add_body = 'INSERT INTO body (name, system_id, journal_id) VALUES (?, ?, ?)'
    add_set = ('INSERT INTO map_set (system_id, body_id, commander_id, points, centres, '
               'saved_time, uploaded_time, first_rev, rev) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)')
    with sqlite3.connect(DB) as conn:
        system_id, ada = conn.execute(ada_set).fetchone()
        for i in range(25):
            body = conn.execute(add_body, (f'{SYSTEM} {i} list', system_id, 500 + i)).lastrowid
            conn.execute(add_set, (system_id, body, ada, '[[1.0, 2.0]]', '[]',
                                   '2026-12-22 14:00:00', f'2027-01-01 00:{i:02d}:00'))

    _, page = admin_login()
    plain, found, home = page('/maps'), page('/maps', commander='Ada'), page('/')
    searched = page('/maps', q='list')

    newest = [f'{SYSTEM} {i} list<' for i in range(5, 25)]
    older = [f'{SYSTEM} {i} list<' for i in range(5)]
    ada_count = ("SELECT count(*) FROM map_set m JOIN commander c ON c.id = m.commander_id "
                 "WHERE c.name = 'Ada'")
    body_count = 'SELECT count(DISTINCT body_id) FROM deposit WHERE deleted_time IS NULL'
    deposit_count = 'SELECT count(*) FROM deposit WHERE deleted_time IS NULL'
    live_count = 'SELECT count(*) FROM map_set WHERE deleted_time IS NULL'
    ada_sets, bodies = query(ada_count)[0][0], query(body_count)[0][0]
    deposits, live = query(deposit_count)[0][0], query(live_count)[0][0]

    check('22 Maps page without a search: the 20 newest uploads and the "search for the rest" '
          'note, no Centres column; Shared by Ada and a body search list all; control room Bodies '
          '(bodies with a live deposit) and PML Maps (live sets) cards',
          plain.count('/delete"') == 20
          and all(n in plain for n in newest) and not any(n in plain for n in older)
          and 'id="capped"' in plain and 'Centres' not in plain
          and found.count('/delete"') == ada_sets and 'id="capped"' not in found
          and all(n in searched for n in newest + older) and searched.count('/delete"') == 25
          and f'id="bodies">{bodies}<' in home and f'id="maps" href="/maps">{live}<' in home
          and 'title="Number of bodies we have spots on"' in home and live > 25
          and bodies == 1 and deposits >= 2,
          f'Ada {ada_sets}, bodies {bodies}, deposits {deposits}, live {live}, '
          f'{sum(n in plain for n in newest)}/20 newest, {sum(n in plain for n in older)} older')


def main():
    DB.parent.mkdir()
    for step in (upgrade, store, teammates, limit):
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
    (OUT / 'report.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(lines[-1])
    sys.exit(0 if passed == len(lines) - 1 else 1)


if __name__ == '__main__':
    report()
