"""Seen materials: upload, store, download (2.5.0). Premise: e2e/seen_server.md

    py -3.13 e2e/seen_server_e2e.py      the plugin's Python (3.13, requests); .venv here; ~30 s
    git tag v2.4.2 here

Writes e2e/out/seen_server_e2e/report.txt; exit 0 when every check passes. All names are made up.
"""
import io
import os
import re
import pathlib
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
OLD_SERVER = OUT / 'server_2.4.2'
SYSTEM, ADDRESS = 'E2E Seenvale', 4711
BODY = f'{SYSTEM} 2 a'
PAGE = 5                    # server PAGE for this run: paging shows with a few rows
SEEN_PER_DAY = 60

PASSWORD = 'e2e-Seen-' + 'q7Lm3Xc9Tb'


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
            'TEAMSERVER_RELEASES': 'http://127.0.0.1:9',
            'PAGE': str(PAGE), 'SEEN_PER_DAY': str(SEEN_PER_DAY), 'RATE_PER_MIN': '10000'}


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


def seen_set(location, materials, saved_at, body=BODY, **over):
    return {'system': SYSTEM, 'system_address': ADDRESS, 'body': body, 'body_id': 14,
            'location': location, 'materials': materials, 'saved_at': saved_at, **over}


def stored(name, location, body=BODY):
    """{material: (rev, deleted)} of `name`'s rows at `location` on `body`."""
    statement = ('SELECT m.name, s.rev, s.deleted_time IS NOT NULL FROM seen s '
                 'JOIN material m ON m.id = s.material_id JOIN body b ON b.id = s.body_id '
                 'JOIN commander c ON c.id = s.commander_id '
                 'WHERE c.name = ? AND b.name = ? AND s.location = ?')
    return {m: (rev, bool(gone)) for m, rev, gone in query(statement, name, body, location)}


def deposit(body, lat):
    return {'system': SYSTEM, 'system_address': ADDRESS, 'body': body, 'location': 1,
            'material': 'Monazite', 'rigs': 3, 'latitude': lat, 'longitude': 20.0,
            'planet_radius': 2_000_000.0, 'amount': 'High', 'density': 'Medium',
            'depleted': False, 'depleted_at': None, 'marked_at': '2026-12-13T10:00:00Z'}


def download(name, after=0):
    """Every seen page from `after` -> (entries, last seen_rev, pages)."""
    entries, pages = [], 0
    while True:
        status, answer = post(name, seen_after=after)
        pages += 1
        if status != 200:
            return entries, after, f'status {status}'
        entries += answer.get('seen', [])
        after = answer.get('seen_rev', after)
        if not answer.get('seen_more') or pages > 50:
            return entries, after, pages


def upgrade():
    unpack(REPO, 'v2.4.2', OLD_SERVER)
    cli(OLD_SERVER, 'init')
    for name in ('Ada', 'Bob', 'Cleo'):
        cli(OLD_SERVER, 'add', name)
    URL['now'] = start(OLD_SERVER)
    status, _ = post('Ada', deposits=[deposit(BODY, 10.0)])
    stop()
    before = query('SELECT count(*) FROM deposit')[0][0]

    command = [VPY, '-m', 'uvicorn', 'deposits_server:app', '--port', '1']
    try:
        refused = subprocess.run(command, cwd=REPO, env=settings(), capture_output=True,
                                 text=True, timeout=30)
        said = refused.stdout + refused.stderr
        ok = refused.returncode != 0 and 'create seen' in said and 'upgrade' in said
    except subprocess.TimeoutExpired:
        ok, said = False, 'server kept running'
    check('1 2.5.0 refuses the 2.4.2 db, names "create seen" and upgrade', ok and status == 200,
          said.strip().splitlines()[-1] if said.strip() else '')

    first = cli(REPO, 'upgrade')
    tables = {row[0] for row in query("SELECT name FROM sqlite_master WHERE type = 'table'")}
    version = query("SELECT value FROM setting WHERE name = 'db_version'")[0][0]
    check('2 upgrade: table seen, db_version 2.6.0, deposits kept',
          'seen' in tables and version == '2.6.0'
          and query('SELECT count(*) FROM deposit')[0][0] == before == 1,
          f'{version}, {before} deposits, {first.strip().splitlines()[-1]!r}')
    second = cli(REPO, 'upgrade')
    check('3 a second upgrade changes nothing', 'db_version' not in second
          and query('SELECT count(*) FROM seen')[0][0] == 0, second.strip().splitlines()[-1])


def store():
    URL['now'] = start(REPO)
    rev_before = post('Ada')[1].get('rev')

    status, answer = post('Ada', deposits=[deposit(BODY, 11.0)])
    check('4 a request without "seen" (plugin before 8.7.3): as before, plus features '
          '["seen", "seen_owner", "maps"] (2.6.0), seen_rev 0',
          status == 200 and answer.get('new') == 1 and 'seen_counts' not in answer
          and answer.get('features') == ['seen', 'seen_owner', 'maps']
          and answer.get('seen_rev') == 0,
          str(answer))
    rev_deposits = answer.get('rev')

    first = seen_set(22, ['Platinum', 'Osmium'], '2026-12-21T16:40:00Z')
    status, answer = post('Ada', seen=[first])
    rows = stored('Ada', 22)
    check('5 a set of 2: 2 rows, revs 1 and 2, answer seen_counts new 1',
          status == 200 and answer.get('seen_counts', {}).get('new') == 1
          and sorted(r for r, _ in rows.values()) == [1, 2]
          and not any(g for _, g in rows.values()), f'{answer.get("seen_counts")} {rows}')

    status, answer = post('Ada', seen=[first])
    check('6 the same set again: same, revs unchanged',
          answer.get('seen_counts', {}).get('same') == 1 and stored('Ada', 22) == rows,
          f'{answer.get("seen_counts")} {stored("Ada", 22)}')

    post('Ada', seen=[seen_set(22, ['Platinum', 'Gold'], '2026-12-21T16:45:00Z')])
    after = stored('Ada', 22)
    changes, _, _ = download('Bob', 2)
    sent = {(e['material'], bool(e.get('deleted'))) for e in changes if e['location'] == 22}
    check('7 Osmium dropped, Gold added: Osmium deleted with a new rev, Gold new, Platinum live '
          'with a new rev (2.5.2: the download after rev 2 carries the whole set)',
          after.get('Osmium', (0, False))[1] and after['Osmium'][0] > 2
          and after.get('Gold', (0, True)) == (after['Gold'][0], False) and after['Gold'][0] > 2
          and after.get('Platinum', (0, True))[1] is False and after['Platinum'][0] > 2
          and sent == {('Osmium', True), ('Gold', False), ('Platinum', False)},
          f'{after} download {sorted(sent)}')

    post('Ada', seen=[seen_set(22, ['Osmium', 'Platinum', 'Gold'], '2026-12-21T16:50:00Z')])
    back = stored('Ada', 22)
    post('Ada', seen=[seen_set(22, ['Silver'], '2026-12-21T16:30:00Z')])
    check('8 Osmium sent again: back on its row with a new rev; an older set (16:30) ignored',
          back.get('Osmium', (0, True))[1] is False and back['Osmium'][0] > after['Osmium'][0]
          and stored('Ada', 22) == back and 'Silver' not in stored('Ada', 22),
          f'{back} -> {stored("Ada", 22)}')

    status, answer = post('Bob', seen=[seen_set(22, ['Ruby'], '2026-12-21T17:00:00Z')])
    check("9a Bob's set at Ada's location 22 (2.5.2: first uploader owns it): skipped, nothing "
          "stored, Ada's rows untouched",
          status == 200 and answer.get('seen_counts', {}).get('skipped') == 1
          and stored('Bob', 22) == {} and stored('Ada', 22) == back,
          f'{answer.get("seen_counts")} {stored("Bob", 22)}')

    post('Ada', seen=[seen_set(22, [], '2026-12-21T17:05:00Z')])
    status, answer = post('Bob', seen=[seen_set(22, ['Ruby'], '2026-12-21T17:06:00Z')])
    check("9 [] deletes Ada's three; location 22 free again: Bob's Ruby stored, Bob owns it",
          all(gone for _, gone in stored('Ada', 22).values()) and len(stored('Ada', 22)) == 3
          and answer.get('seen_counts', {}).get('new') == 1
          and stored('Bob', 22) == {'Ruby': (stored('Bob', 22)['Ruby'][0], False)},
          f'{stored("Ada", 22)} {stored("Bob", 22)}')

    status, answer = post('Ada', seen=[seen_set(22, ['Gold'], '2026-12-21T17:10:00Z')])
    check("9b Ada's newer set at 22 now: skipped, Bob's Ruby only live row",
          answer.get('seen_counts', {}).get('skipped') == 1
          and not any(not gone for _, gone in stored('Ada', 22).values()),
          f'{answer.get("seen_counts")} {stored("Ada", 22)}')

    n = query('SELECT count(*) FROM seen')[0][0]
    bad = [seen_set(0, ['Gold'], '2026-12-21T17:00:00Z'),
           seen_set(1000, ['Gold'], '2026-12-21T17:00:00Z'),
           seen_set(3, ['Painite'], '2026-12-21T17:00:00Z'),
           seen_set(3, ['Bromellite'], '2026-12-21T17:00:00Z'),
           seen_set(3, ['Gold', 'gold'], '2026-12-21T17:00:00Z'),
           seen_set(3, 'Gold', '2026-12-21T17:00:00Z'),
           seen_set(3, ['Gold'], '2013-01-01T00:00:00Z'),
           seen_set(3, ['Gold'], None),
           seen_set(3, ['Gold'], '2026-12-21T17:00:00Z', body=''),
           'junk']
    good = seen_set(4, ['Gold'], '2026-12-21T17:00:00Z', note='north rim', colour='red')
    # Each bad set alone: a bad one stored while a good one is skipped cannot even out.
    alone = [post('Cleo', seen=[one]) for one in bad]
    stored_bad = query('SELECT count(*) FROM seen')[0][0] - n
    status, answer = post('Cleo', seen=bad + [good])
    check('10 each of 10 bad sets alone (Bromellite one since 2.5.1): 200, skipped 1, nothing '
          'stored; in one batch with a good '
          'one (unknown keys note, colour): skipped 10, the good one stored',
          all(code == 200 and got.get('seen_counts', {}).get('skipped') == 1 for code, got in alone)
          and stored_bad == 0 and status == 200
          and answer.get('seen_counts') == {'new': 1, 'changed': 0, 'same': 0, 'skipped': 10}
          and query('SELECT count(*) FROM seen')[0][0] == n + 1,
          f'{[got.get("seen_counts", got) for _, got in alone]} '
          f'{stored_bad} stored, {answer.get("seen_counts")}')

    codes = [post('Cleo', seen=value)[0] for value in ('x', 5, {'a': 1}, None)]
    codes += [post('Cleo', seen_after=value)[0] for value in ('x', -1, 2 ** 70, 1.5)]
    over = post('Cleo', seen=[seen_set(i, ['Gold'], '2026-12-21T17:00:00Z')
                              for i in range(1, 52)])[0]
    check('11 "seen" not a list, "seen_after" not an integer: 200 each, ignored; 51 seen sets '
          '(MAX_BATCH 50): 413', codes == [200] * 8 and over == 413, f'{codes} {over}')

    status, answer = post('Ada')
    check('12 deposit rev not moved by seen rows (plugins before 8.7.3 poll nothing)',
          answer.get('rev') == rev_deposits and rev_deposits == rev_before + 1, str(answer))


def teammates():
    entries, top, pages = download('Bob')
    keyed = {(e['seen_by'], e['location'], e['material']) for e in entries}
    want = {('Bob', 22, 'Ruby'), ('Cleo', 4, 'Gold')}
    mine = {(e['seen_by'], e['material']) for e in entries if e.get('mine')}
    check('13 full download (seen_after 0): live rows of everyone, deleted ones left out, '
          'body and address sent; "mine" only on Bob\'s own row (2.5.2)',
          keyed == want and all(not e.get('deleted') for e in entries)
          and all(e['system_address'] == ADDRESS and e['body'] == BODY and e['body_id'] == 14
                  for e in entries) and mine == {('Bob', 'Ruby')},
          f'{sorted(keyed)} in {pages} pages, seen_rev {top}, mine {sorted(mine)}')

    post('Ada', seen=[seen_set(30 + i, ['Gold', 'Silver'], '2026-12-21T18:00:00Z')
                      for i in range(4)])
    post('Cleo', seen=[seen_set(4, [], '2026-12-21T18:05:00Z')])
    more, last, pages = download('Bob', top)
    new = {(e['seen_by'], e['location'], e['material']) for e in more if not e.get('deleted')}
    gone = {(e['seen_by'], e['location'], e['material']) for e in more if e.get('deleted')}
    check(f"14 after seen_rev {top}: 8 new rows in pages of {PAGE} (seen_more), "
          "Cleo's Gold deleted",
          len(new) == 8 and gone == {('Cleo', 4, 'Gold')} and pages == -(-9 // PAGE)
          and last == query('SELECT max(rev) FROM seen')[0][0],
          f'{len(new)} new, {sorted(gone)}, {pages} pages, last {last}')

    with sqlite3.connect(DB) as conn:
        conn.execute("INSERT INTO blacklist (name, address, added_time) VALUES (?, NULL, ?)",
                     (SYSTEM, '2026-12-21 18:00:00'))
    hidden, _, _ = download('Bob')
    with sqlite3.connect(DB) as conn:
        conn.execute("UPDATE commander SET gets_blacklisted = 1 WHERE name = 'Cleo'")
    shown, _, pages = download('Cleo')
    total = query('SELECT count(*) FROM seen')[0][0]
    check("15 blacklisted system: none to Bob; Cleo (gets_blacklisted) gets the 9 live rows in a "
          f"full download over every row ({PAGE} a page), deleted ones left out on later pages too",
          hidden == [] and len(shown) == 9 and pages == -(-total // PAGE) > 1
          and not any(e.get('deleted') for e in shown),
          f'{len(hidden)} / {len(shown)} in {pages} pages of {total} rows')
    with sqlite3.connect(DB) as conn:
        conn.execute('DELETE FROM blacklist')
        conn.execute("UPDATE commander SET gets_blacklisted = 0 WHERE name = 'Cleo'")

    # Admin UI: on the list, off again. Bob's plugin is past every seen rev by then.
    login = requests.post(ADMIN + '/login', data={'name': '', 'password': PASSWORD}, timeout=10,
                          headers={'Sec-Fetch-Site': 'same-origin'}, allow_redirects=False)
    cookie = {'Cookie': login.headers.get('Set-Cookie', '').split(';')[0],
              'Sec-Fetch-Site': 'same-origin'}

    def press(path, **data):
        return requests.post(ADMIN + path, data=data, headers=cookie, timeout=10,
                             allow_redirects=False).status_code

    _, bob_rev, _ = download('Bob', top)
    added = press('/blacklist', name=SYSTEM)
    entry_id = query('SELECT id FROM blacklist')[0][0]
    removed = press(f'/blacklist/{entry_id}/remove')
    again, last, _ = download('Bob', bob_rev)
    live = {(e['seen_by'], e['location'], e['material']) for e in shown}
    log = ''.join(p.read_text(encoding='utf-8') for p in (OUT / 'logs').glob('*'))
    said = re.search(r'removed, \d+ deposits, (\d+) seen materials shared again', log)
    check('15b system off the blacklist (admin UI): the 9 live seen rows sent again with new '
          'seen revs, no deleted one; the log names the count',
          (added, removed) == (303, 303) and len(again) == 9 and last > bob_rev
          and {(e['seen_by'], e['location'], e['material']) for e in again} == live
          and not any(e.get('deleted') for e in again) and said and said[1] == '9',
          f'{added} {removed}, {len(again)} rows, rev {bob_rev} -> {last}, '
          f'{said[0] if said else "no log line"}')


def limit():
    n = query('SELECT count(*) FROM seen')[0][0]
    status, answer = post('Bob', seen=[seen_set(i, ['Gold', 'Silver', 'Ruby'],
                                                '2026-12-21T19:00:00Z') for i in range(1, 31)])
    check(f'16 90 new rows in one batch (limit {SEEN_PER_DAY} a day): 429, nothing stored',
          status == 429 and query('SELECT count(*) FROM seen')[0][0] == n, f'{status} {answer}')
    stop()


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
