"""Admin web UI: commanders and keys, status, backups, find and delete deposits.

Runs in the server process (deposits_server lifespan) on ADMIN_HOST:ADMIN_PORT, default 127.0.0.1:9001,
only when ADMIN_PASSWORD (12+ characters) is set. HTTP Basic auth, any user name. Plain http: keep the
port off the https proxy and the internet (127.0.0.1, a LAN address, or an SSH tunnel).
"""
import base64
import binascii
import collections
import datetime
import html
import ipaddress
import logging
import os
import secrets
import socket
import threading
import time
import unicodedata
import urllib.parse

import fastapi
import fastapi.responses
import sqlalchemy
import sqlalchemy as sa
import sqlalchemy.orm
import uvicorn

import deposits_config
import deposits_orm
import deposits_update
import deposits_util

PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')
HOST = deposits_config.get('ADMIN_HOST', '127.0.0.1')
PORT = deposits_config.get('ADMIN_PORT', 9001)
MIN_PASSWORD = 12               # characters
FAILS_ALLOWED = 10              # wrong passwords per client address within FAIL_WINDOW_S; then 429
FAIL_WINDOW_S = 600
LIST_MAX = 2000                 # deposits on the Deposits page, newest uploads first; then grouped by system
MAX_NAME = 64                   # as deposits_server.MAX_NAME

logger = logging.getLogger('deposits_server')
app = fastapi.FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_fails = collections.defaultdict(collections.deque)        # client address -> monotonic times of wrong passwords
_fails_lock = threading.Lock()

HEADERS = {'X-Frame-Options': 'DENY', 'Cache-Control': 'no-store', 'Referrer-Policy': 'same-origin',      # no-referrer makes browsers send Origin: null on POST
           'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"}
STYLE = """
:root { color-scheme: light dark; --line: #d1d5db; --head: #f3f4f6; --dim: #6b7280; --bad: #dc2626; }
@media (prefers-color-scheme: dark) { :root { --line: #374151; --head: #1f2937; --dim: #9ca3af; --bad: #f87171; } }
body { font: 14px/1.4 system-ui, "Segoe UI", sans-serif; margin: 24px; max-width: 1100px; }
h1 { font-size: 18px; } h2 { font-size: 15px; margin-top: 24px; }
table { border-collapse: collapse; width: 100%; } th, td { border: 1px solid var(--line); padding: 4px 8px; text-align: left; }
th { background: var(--head); } .dim { color: var(--dim); } .bad { color: var(--bad); font-weight: 600; }
details { margin: 4px 0; } summary { cursor: pointer; padding: 4px 0; } details table { margin: 4px 0 12px; }
form.inline { display: inline; } code { font: 13px Consolas, monospace; } nav a { margin-right: 16px; }
"""


def _local(host):
    """Whether `host` is a loopback or private (LAN) address; names other than localhost count as not."""
    if host == 'localhost':
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not address.is_unspecified and (address.is_loopback or address.is_private)     # 0.0.0.0 / :: = every interface


def start():
    """Admin UI in a daemon thread. Off, with an ERROR line, when ADMIN_PASSWORD is under 12 characters,
    ADMIN_HOST is not a loopback/LAN address, or ADMIN_PORT is taken; the upload server runs on."""
    if not PASSWORD:
        logger.info('admin UI off: ADMIN_PASSWORD not set in .env')
        return
    if len(PASSWORD) < MIN_PASSWORD:
        logger.error(f'admin UI off: ADMIN_PASSWORD in .env needs {MIN_PASSWORD} characters or more')
        return
    if not _local(HOST):
        logger.error(f'admin UI off: ADMIN_HOST={HOST} is not 127.0.0.1 or a LAN address (plain http, no internet)')
        return
    try:
        with socket.create_server((HOST, PORT)):
            pass
    except OSError:
        logger.error(f'admin UI off: port {PORT} on {HOST} is taken; set ADMIN_PORT in .env')
        return
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level='warning'))
    threading.Thread(target=server.run, name='admin', daemon=True).start()
    logger.info(f'admin UI on http://{HOST}:{PORT}/ (password: ADMIN_PASSWORD in .env)')


def _now():
    """Naive UTC, as the server stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _password_ok(header):
    """Whether an `Authorization: Basic` header carries PASSWORD (any user name)."""
    scheme, _, encoded = (header or '').partition(' ')
    if scheme.lower() != 'basic':
        return False
    try:
        _, _, given = base64.b64decode(encoded, validate=True).decode('utf-8').partition(':')
    except (binascii.Error, UnicodeDecodeError):
        return False
    return secrets.compare_digest(given.encode(), PASSWORD.encode())


def _locked(client, failed=False):
    """True when `client` had FAILS_ALLOWED wrong passwords in FAIL_WINDOW_S; with `failed` counts one more."""
    now = time.monotonic()
    with _fails_lock:
        times = _fails[client]
        while times and now - times[0] > FAIL_WINDOW_S:
            times.popleft()
        if failed:
            times.append(now)
        return len(times) >= FAILS_ALLOWED


def _same_origin(request):
    """POST from a page of this UI: Sec-Fetch-Site same-origin (browsers set it, pages cannot), else Origin
    host:port equal to Host. Blocks forms posted from other sites (Basic auth is sent along)."""
    site = request.headers.get('sec-fetch-site')
    if site is not None:
        return site == 'same-origin'
    origin = request.headers.get('origin')
    return bool(origin) and urllib.parse.urlsplit(origin).netloc == request.headers.get('host')


@app.middleware('http')
async def guard(request, call_next):
    """Password, guess limit, same-origin POSTs, security headers on every answer."""
    client = request.client.host if request.client else '?'
    if _locked(client):
        return fastapi.responses.PlainTextResponse('Too many wrong passwords: wait 10 minutes.', 429, headers=HEADERS)
    header = request.headers.get('authorization')
    if not _password_ok(header):
        if header:
            _locked(client, failed=True)
        return fastapi.responses.PlainTextResponse(
            'Password required (ADMIN_PASSWORD in .env).', 401,
            headers={**HEADERS, 'WWW-Authenticate': 'Basic realm="RhinoSpotter team server", charset="UTF-8"'})
    if request.method == 'POST' and not _same_origin(request):
        return fastapi.responses.PlainTextResponse('Refused: form not sent from this admin page.', 403, headers=HEADERS)
    response = await call_next(request)
    response.headers.update(HEADERS)
    return response


def _e(value):
    return html.escape('' if value is None else str(value))


def _when(moment):
    return '' if moment is None else f'{moment:%Y-%m-%d %H:%M} UTC'


def _page(title, body):
    return fastapi.responses.HTMLResponse(
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_e(title)}</title><style>{STYLE}</style>'
        f'</head><body><nav><a href="/">Status and commanders</a><a href="/deposits">Deposits</a></nav>'
        f'<h1>{_e(title)}</h1>{body}</body></html>')


def _back(to='/'):
    return fastapi.responses.RedirectResponse(to, status_code=303)


def _name_ok(name):
    return (0 < len(name) <= MAX_NAME and name not in ('.', '..')
            and not any(unicodedata.category(c) in ('Cc', 'Cf') for c in name))


def _backups():
    """(name, bytes) of the copies in backups/ beside the db, newest first."""
    folder = os.path.join(os.path.dirname(os.path.abspath(deposits_orm.DB_FILEPATH)), 'backups')
    if not os.path.isdir(folder):
        return []
    names = sorted((n for n in os.listdir(folder) if n.endswith('.db')), reverse=True)
    return [(n, os.path.getsize(os.path.join(folder, n))) for n in names]


@app.get('/')
def home():
    Deposit, Commander = deposits_orm.Deposit, deposits_orm.Commander
    with deposits_orm.SessionFactory() as session:
        live = session.scalar(sa.select(sa.func.count(Deposit.id)).where(Deposit.deleted_time.is_(None)))
        deleted = session.scalar(sa.select(sa.func.count(Deposit.id)).where(Deposit.deleted_time.is_not(None)))
        newest = session.scalar(sa.select(sa.func.max(Deposit.uploaded_time)))
        spotted = dict(session.execute(sa.select(Deposit.commander_id, sa.func.count(Deposit.id))
                                       .where(Deposit.deleted_time.is_(None)).group_by(Deposit.commander_id)).all())
        commanders = session.scalars(sa.select(Commander).where(Commander.deleted_time.is_(None))
                                     .order_by(Commander.name)).all()
        gone = session.scalar(sa.select(sa.func.count(Commander.id)).where(Commander.deleted_time.is_not(None)))
    size_mb = os.path.getsize(deposits_orm.DB_FILEPATH) / 1e6
    copies = _backups()
    if deposits_update.found and deposits_update.newer(deposits_update.found):
        release = f'<span class="bad">{_e(deposits_update.found)} available</span>: run update.sh / update.bat'
    else:
        release = 'current' if deposits_update.found else 'not checked yet, or no network'
    rows = ''.join(
        f'<tr><td>{_e(c.name)}</td><td><code>{_e(c.access_key[:4])}...</code></td>'
        f'<td>{"active" if c.active else "<span class=bad>disabled</span>"}</td><td>{_e(c.role)}</td>'
        f'<td><a href="/deposits?commander={urllib.parse.quote(c.name)}">{spotted.get(c.id, 0)}</a></td>'
        f'<td><form class="inline" method="post" action="/commanders/{c.id}/active">'
        f'<input type="hidden" name="active" value="{0 if c.active else 1}">'
        f'<button>{"Disable" if c.active else "Enable"}</button></form> '
        f'<form class="inline" method="post" action="/commanders/{c.id}/role">'
        f'<input type="hidden" name="role" value="{"user" if c.role == "admin" else "admin"}">'
        f'<button>{"Make user" if c.role == "admin" else "Make admin"}</button></form> '
        f'<form class="inline" method="post" action="/commanders/{c.id}/delete">'
        f'<input name="confirm" placeholder="type the name to delete" size="18" required> '
        f'<button>Delete</button></form></td></tr>' for c in commanders)
    backup_rows = ''.join(f'<tr><td>{_e(n)}</td><td>{b / 1e6:.1f} MB</td></tr>' for n, b in copies)
    return _page('RhinoSpotter team server', f"""
<p>Version {_e(deposits_update.VERSION)}, release: {release}<br>
Deposits: {live} ({deleted} deleted). Newest upload: {_e(_when(newest)) or 'none yet'}. Database: {size_mb:.1f} MB.<br>
Last backup: {_e(copies[0][0]) if copies else '<span class=bad>none yet</span>'}</p>
<h2>Commanders</h2>
<table><tr><th>Name</th><th>Key</th><th>State</th><th>Role</th><th>Deposits spotted</th><th></th></tr>{rows}</table>
<p class="dim">Role admin: kept for a later admin login; uploads and downloads are the same for both roles.
Delete: the key stops working and the commander leaves this list; their deposits stay, with their name.
Adding the name again brings them back with a new key.{f' Deleted: {gone}.' if gone else ''}</p>
<form method="post" action="/commanders"><p>New commander: <input name="name" maxlength="{MAX_NAME}" required>
<button>Add and show key</button></p></form>
<h2>Backups</h2>
<form method="post" action="/backup"><p><button>Back up now</button>
<span class="dim">The server also backs up at start and every 24 h; 14 are kept.</span></p></form>
<table><tr><th>File</th><th>Size</th></tr>{backup_rows}</table>""")


@app.post('/commanders')
def add_commander(name: str = fastapi.Form('')):
    name = name.strip()
    if not _name_ok(name):
        return _page('Commander not added', f'<p class="bad">Name: 1 to {MAX_NAME} characters, no control characters.</p>')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        try:
            commander = deposits_util.add_commander(session, name)
        except ValueError:
            return _page('Commander not added', f'<p class="bad">{_e(name)} exists already.</p>')
        session.commit()
    logger.info(f'admin: commander {name!r} added')
    return _page(f'{name} added', f"""
<p>Access key, shown only now. Send it to {_e(name)} privately; it goes into RhinoSpotter's Settings, Access Key:</p>
<p><code>{_e(commander.access_key)}</code></p>""")


@app.post('/commanders/{commander_id}/active')
def set_active(commander_id: int, active: int = fastapi.Form(...)):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = session.get(deposits_orm.Commander, commander_id)
        if commander is None or commander.deleted_time is not None:
            raise fastapi.HTTPException(404)
        commander.active = bool(active)
        session.commit()
    logger.info(f'admin: commander {commander.name!r} {"enabled" if active else "disabled"}')
    return _back()


@app.post('/commanders/{commander_id}/delete')
def delete_commander(commander_id: int, confirm: str = fastapi.Form('')):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = session.get(deposits_orm.Commander, commander_id)
        if commander is None or commander.deleted_time is not None:
            raise fastapi.HTTPException(404)
        if confirm.strip() != commander.name:
            return _page('Commander not deleted', f'<p class="bad">Type the name {_e(commander.name)} exactly to delete.</p>')
        deposits_util.delete_commander(session, commander, _now())
        session.commit()
    logger.info(f'admin: commander {commander.name!r} deleted')
    return _back()


@app.post('/commanders/{commander_id}/role')
def set_role(commander_id: int, role: str = fastapi.Form(...)):
    if role not in deposits_orm.ROLES:
        raise fastapi.HTTPException(400)
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = session.get(deposits_orm.Commander, commander_id)
        if commander is None or commander.deleted_time is not None:
            raise fastapi.HTTPException(404)
        commander.role = role
        session.commit()
    logger.info(f'admin: commander {commander.name!r} role {role}')
    return _back()


@app.post('/backup')
def backup_now():
    logger.info(f'admin: backup {os.path.basename(deposits_util.backup())}')
    return _back()


def _delete(session, deposits):
    """Mark `deposits` deleted with a new rev each; caller holds WRITE_LOCK and commits."""
    now, rev = _now(), deposits_util.next_rev(session)
    for deposit in deposits:
        deposit.deleted_time, deposit.rev, rev = now, rev, rev + 1


@app.get('/deposits')
def find(q: str = '', commander: str = ''):
    Deposit = deposits_orm.Deposit
    query = (sa.select(Deposit).join(Deposit.body).join(Deposit.material)
             .outerjoin(Deposit.system).outerjoin(Deposit.commander))
    if q:
        like = f'%{q}%'
        query = query.where(sa.or_(deposits_orm.System.name.ilike(like), deposits_orm.Body.name.ilike(like),
                                   deposits_orm.Material.name.ilike(like)))
    if commander:
        query = query.where(deposits_orm.Commander.name == commander)
    load = [sqlalchemy.orm.selectinload(r) for r in (Deposit.system, Deposit.body, Deposit.material, Deposit.commander)]
    with deposits_orm.SessionFactory() as session:
        rows = session.scalars(query.options(*load).order_by(Deposit.uploaded_time.desc()).limit(LIST_MAX)).all()
        owner = deposits_util.lookup(session, deposits_orm.Commander, commander) if commander else None
    back = '/deposits?' + urllib.parse.urlencode({'q': q, 'commander': commander})
    systems = {}
    for d in rows:
        systems.setdefault(d.system.name if d.system else '(no system)', []).append(d)

    def line(d):
        return (f'<tr{" class=dim" if d.deleted_time else ""}><td>{_e(d.body.name)}</td><td>{_e(d.material.name)}</td>'
                f'<td>{_e(d.location)}</td><td>{_e(d.commander.name if d.commander else "")}</td>'
                f'<td>{_e(_when(d.uploaded_time))}</td><td>{"depleted" if d.depleted else ""}</td><td>'
                + (f'deleted {_e(_when(d.deleted_time))}' if d.deleted_time else
                   f'<form class="inline" method="post" action="/deposits/{d.id}/delete">'
                   f'<input type="hidden" name="back" value="{_e(back)}"><button>Delete</button></form>')
                + '</td></tr>')

    def system_block(name, deposits):
        deposits.sort(key=lambda d: (d.body.name, d.location or 0, d.material.name))
        gone = sum(1 for d in deposits if d.deleted_time)
        return (f'<details{" open" if q or commander else ""}><summary><b>{_e(name)}</b> &middot; '
                f'{len(deposits) - gone} deposit{"s" if len(deposits) - gone != 1 else ""}'
                + (f' <span class="dim">({gone} deleted)</span>' if gone else '') + '</summary>'
                '<table><tr><th>Body</th><th>Material</th><th>Loc</th><th>Spotted by</th><th>Uploaded</th><th></th><th></th></tr>'
                + ''.join(line(d) for d in deposits) + '</table></details>')
    lines = ''.join(system_block(name, systems[name]) for name in sorted(systems, key=str.lower))
    capped = f'<p class="bad">Only the newest {LIST_MAX} shown: narrow the search.</p>' if len(rows) == LIST_MAX else ''
    bulk = ''
    if owner is not None:
        bulk = (f'<form method="post" action="/commanders/{owner.id}/delete-deposits"><p>Delete every deposit '
                f'{_e(owner.name)} spotted: type the name <input name="confirm" required> '
                f'<button>Delete all</button></p></form>')
    return _page('Deposits', f"""
<form method="get" action="/deposits"><p>System, body or material: <input name="q" value="{_e(q)}">
Spotted by: <input name="commander" value="{_e(commander)}"> <button>Find</button></p></form>
<p class="dim">{len(systems)} systems, {len(rows)} deposits. Click a system to unfold it; a search opens them all.
A deleted deposit leaves the team download and a resend does not bring it back; teammates who have it keep it.
Undo: restore a backup.</p>{capped}{bulk}{lines}""")


@app.post('/deposits/{deposit_id}/delete')
def delete_one(deposit_id: int, back: str = fastapi.Form('/deposits')):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        deposit = session.get(deposits_orm.Deposit, deposit_id)
        if deposit is None:
            raise fastapi.HTTPException(404)
        if deposit.deleted_time is None:
            _delete(session, [deposit])
            session.commit()
            logger.info(f'admin: deposit {deposit_id} deleted')
    return _back(back if back.startswith('/deposits') else '/deposits')


@app.post('/commanders/{commander_id}/delete-deposits')
def delete_all(commander_id: int, confirm: str = fastapi.Form('')):
    Deposit = deposits_orm.Deposit
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = session.get(deposits_orm.Commander, commander_id)
        if commander is None:
            raise fastapi.HTTPException(404)
        if confirm.strip() != commander.name:
            return _page('Nothing deleted', f'<p class="bad">Type the name exactly: {_e(commander.name)}</p>')
        rows = session.scalars(sa.select(Deposit).where(Deposit.commander_id == commander.id,
                                                        Deposit.deleted_time.is_(None)).order_by(Deposit.id)).all()
        _delete(session, rows)
        session.commit()
    logger.info(f'admin: {len(rows)} deposits of {commander.name!r} deleted')
    return _back('/deposits?' + urllib.parse.urlencode({'commander': commander.name}))
