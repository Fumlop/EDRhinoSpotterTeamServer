"""Admin web UI: commanders and keys, status, backups, find and delete deposits.

Runs in the server process (deposits_server lifespan) on ADMIN_HOST:ADMIN_PORT,
default 127.0.0.1:9001, only when ADMIN_PASSWORD (12+ characters) is set. HTTP Basic auth,
any user name. Plain http: keep the port off the https proxy and the internet (127.0.0.1,
a LAN address, or an SSH tunnel).
"""
import base64
import binascii
import collections
import datetime
import html
import ipaddress
import logging
import math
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

# Characters.
MIN_PASSWORD = 12

# Wrong passwords per client address within FAIL_WINDOW_S; then 429.
FAILS_ALLOWED = 10
FAIL_WINDOW_S = 600

# Deposits on the Deposits page, newest uploads first; then grouped by system.
LIST_MAX = 2000

# As deposits_server.MAX_NAME.
MAX_NAME = 64

# Choices for "Team download" when adding a commander, d.
TRIAL_DAYS = (3, 7, 14, 30, 90)

logger = logging.getLogger('deposits_server')
app = fastapi.FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# Client address -> monotonic times of wrong passwords.
_fails = collections.defaultdict(collections.deque)
_fails_lock = threading.Lock()

# Referrer-Policy: no-referrer makes browsers send Origin: null on POST.
HEADERS = {
    'X-Frame-Options': 'DENY',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'same-origin',
    'Content-Security-Policy': ("default-src 'none'; style-src 'unsafe-inline'; "
                                "form-action 'self'; frame-ancestors 'none'"),
}

STYLE = """
:root { color-scheme: dark; --bg: #0e1114; --panel: #161b21; --side: #12161b;
  --line: #232a33; --edge: #3a4654;
  --text: #e8e6e1; --soft: #c9ced6; --dim: #8c96a3; --accent: #f0a43a; --ok: #7fd9a0;
  --okbg: #1e3a2a; --warnbg: #3e2a1a; --bad: #ff8a7a; --badedge: #6b2f28;
  --mono: Consolas, "Cascadia Mono", monospace; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.45 "Segoe UI", system-ui, sans-serif; }
a { color: var(--accent); } a:hover { color: #ffc777; }
.shell { display: flex; flex-wrap: wrap; min-height: 100vh; }
.side { flex: 1 1 200px; max-width: 100%; background: var(--side);
  border-right: 1px solid var(--line); padding: 24px 16px;
  display: flex; flex-direction: column; gap: 24px; }
.brand { display: flex; align-items: center; gap: 10px; } .brand b { letter-spacing: .08em; }
.brand span { display: block; font: 11px var(--mono); color: var(--dim); }
nav { display: flex; flex-direction: column; gap: 4px; }
nav a { display: flex; align-items: center; min-height: 40px; padding: 0 12px;
  color: var(--soft); text-decoration: none; }
nav a:hover { color: var(--text); background: var(--panel); }
nav a.on { background: var(--accent); color: var(--bg); font-weight: 600; }
main { flex: 999 1 560px; min-width: 0; padding: 24px 32px;
  display: flex; flex-direction: column; gap: 24px; }
h1, h2 { margin: 0; letter-spacing: .08em; text-transform: uppercase; }
h1 { font-size: 20px; } h2 { font-size: 16px; }
section { display: flex; flex-direction: column; gap: 12px; }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.bar form { margin-left: auto; }
.banner { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 10px 16px;
  border: 1px solid var(--edge); background: var(--panel); }
.lamp { width: 10px; height: 10px; border-radius: 50%; background: #5bc17f; }
.lamp.warn { background: var(--accent); } .lamp.off { background: var(--dim); }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; }
.card { background: var(--panel); border: 1px solid var(--line); padding: 16px;
  display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.stat { border-top: 3px solid var(--edge); } .stat:first-child { border-top-color: var(--accent); }
.label { font-size: 12px; letter-spacing: .12em; text-transform: uppercase; color: var(--dim); }
.big { font: 600 32px/1.1 var(--mono); } .mono, code { font-family: var(--mono); }
.dim { color: var(--dim); }
.bad { color: var(--bad); font-weight: 600; } .warn { color: var(--accent); font-weight: 600; }
.clip { overflow-wrap: anywhere; }
.crew { grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); }
.crew .head { display: flex; align-items: center; gap: 8px; }
.crew .head b { font-size: 16px; overflow-wrap: anywhere; }
.badge { margin-left: auto; font-size: 11px; font-weight: 600; padding: 2px 8px;
  letter-spacing: .06em; background: var(--okbg); color: var(--ok); }
.badge.off { background: var(--warnbg); color: var(--accent); }
.badge.trial { background: #1d3340; color: #7fc8e0; }
.acts { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; } .acts form { margin: 0; }
button { font: 500 13px "Segoe UI", system-ui, sans-serif; min-height: 36px; padding: 0 12px;
  cursor: pointer; background: var(--bg); color: var(--soft); border: 1px solid var(--edge); }
button:hover { border-color: var(--soft); color: var(--text); }
button.primary { background: var(--accent); color: var(--bg); border-color: var(--accent);
  font-weight: 600; }
button.ghost { color: var(--accent); border-color: var(--accent); }
button.danger { color: var(--bad); border-color: var(--badedge); }
input, select { font: 14px "Segoe UI", system-ui, sans-serif; min-height: 36px; padding: 0 10px;
  background: var(--bg); color: var(--text); border: 1px solid var(--edge); max-width: 100%; }
input:focus, select:focus, button:focus-visible, summary:focus-visible {
  outline: 2px solid var(--accent); outline-offset: 1px; }
details.del summary { list-style: none; display: inline-flex; align-items: center;
  min-height: 36px; padding: 0 12px;
  color: var(--bad); border: 1px solid var(--badedge); cursor: pointer; }
details.del summary::-webkit-details-marker { display: none; }
details.del[open] { flex-basis: 100%; }
details.del form { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.panel { background: var(--panel); border: 1px solid var(--line); }
.sys summary { display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px;
  padding: 10px 16px; cursor: pointer;
  border-top: 1px solid var(--line); list-style: none; }
.sys:first-child summary { border-top: 0; }
.sys summary::-webkit-details-marker { display: none; }
.sys summary::before { content: "\\25B8"; font-family: var(--mono); color: var(--dim); }
.sys[open] summary { border-left: 3px solid var(--accent); }
.sys[open] summary::before { content: "\\25BE"; color: var(--accent); }
.scroll { overflow-x: auto; padding: 0 16px 12px 36px; }
table { border-collapse: collapse; width: 100%; }
th, td { padding: 6px 12px 6px 0; text-align: left; border-bottom: 1px solid var(--line); }
th { font-size: 11px; font-weight: 600; letter-spacing: .1em; text-transform: uppercase;
  color: var(--dim); }
tr.dim td { color: var(--dim); } td form { margin: 0; }
.key code { display: block; padding: 12px 16px; background: var(--panel);
  border: 1px solid var(--accent); font-size: 15px; overflow-wrap: anywhere; }
p { margin: 0; }
"""

LOGO = ('<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#f0a43a" '
        'stroke-width="1.8" stroke-linejoin="round" '
        'aria-hidden="true"><path d="M12 2l8 5v10l-8 5-8-5V7z"/>'
        '<path d="M12 2v20M4 7l16 10M20 7L4 17"/></svg>')

NAV = (('/', 'Control room'), ('/#commanders', 'Commanders'), ('/deposits', 'Deposits'),
       ('/#backups', 'Backups'))


def _local(host):
    """Whether `host` is a loopback or private (LAN) address; names other than localhost count
    as not."""
    if host == 'localhost':
        return True

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False

    # 0.0.0.0 / :: = every interface.
    return not address.is_unspecified and (address.is_loopback or address.is_private)


def start():
    """Admin UI in a daemon thread. Off, with an ERROR line, when ADMIN_PASSWORD is under
    12 characters, ADMIN_HOST is not a loopback/LAN address, or ADMIN_PORT is taken;
    the upload server runs on.
    Details: docs/code.md#deposits_admin
    """
    if not PASSWORD:
        logger.info('admin UI off: ADMIN_PASSWORD not set in .env')
        return

    if len(PASSWORD) < MIN_PASSWORD:
        logger.error(f'admin UI off: ADMIN_PASSWORD in .env needs {MIN_PASSWORD} characters '
                     f'or more')
        return

    if not _local(HOST):
        logger.error(f'admin UI off: ADMIN_HOST={HOST} is not 127.0.0.1 or a LAN address '
                     f'(plain http, no internet)')
        return

    try:
        with socket.create_server((HOST, PORT)):
            pass
    except OSError:
        logger.error(f'admin UI off: port {PORT} on {HOST} is taken; set ADMIN_PORT in .env')
        return

    # log_config None: the default one would reset the handlers of deposits_log.start().
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level='warning',
                                           log_config=None))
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
        decoded = base64.b64decode(encoded, validate=True).decode('utf-8')
    except (binascii.Error, UnicodeDecodeError):
        return False

    _, _, given = decoded.partition(':')

    return secrets.compare_digest(given.encode(), PASSWORD.encode())


def _locked(client, failed=False):
    """True when `client` had FAILS_ALLOWED wrong passwords in FAIL_WINDOW_S;
    with `failed` counts one more."""
    now = time.monotonic()

    with _fails_lock:
        times = _fails[client]
        while times and now - times[0] > FAIL_WINDOW_S:
            times.popleft()

        if failed:
            times.append(now)

        return len(times) >= FAILS_ALLOWED


def _same_origin(request):
    """POST from a page of this UI: Sec-Fetch-Site same-origin (browsers set it, pages cannot),
    else Origin host:port equal to Host. Blocks forms posted from other sites (Basic auth is sent
    along)."""
    site = request.headers.get('sec-fetch-site')
    if site is not None:
        return site == 'same-origin'

    origin = request.headers.get('origin')

    return bool(origin) and urllib.parse.urlsplit(origin).netloc == request.headers.get('host')


def _text(message, status, headers=HEADERS):
    return fastapi.responses.PlainTextResponse(message, status, headers=headers)


@app.middleware('http')
async def guard(request, call_next):
    """Password, guess limit, same-origin POSTs, security headers on every answer.
    Details: docs/code.md#deposits_admin
    """
    client = request.client.host if request.client else '?'
    if _locked(client):
        return _text('Too many wrong passwords: wait 10 minutes.', 429)

    header = request.headers.get('authorization')
    if not _password_ok(header):
        if header:
            _locked(client, failed=True)

        challenge = 'Basic realm="RhinoSpotter team server", charset="UTF-8"'
        return _text('Password required (ADMIN_PASSWORD in .env).', 401,
                     headers={**HEADERS, 'WWW-Authenticate': challenge})

    if request.method == 'POST' and not _same_origin(request):
        return _text('Refused: form not sent from this admin page.', 403)

    response = await call_next(request)
    response.headers.update(HEADERS)

    return response


def _e(value):
    return html.escape('' if value is None else str(value))


def _when(moment):
    return '' if moment is None else f'{moment:%Y-%m-%d %H:%M} UTC'


def _plural(count, word):
    """'1 deposit', '2 deposits'."""
    return f'{count} {word}{"s" if count != 1 else ""}'


def _page(title, body, here=''):
    """Whole page: side bar with NAV (`here` = the href marked current), `title` as h1,
    then `body`."""
    links = ''.join(f'<a href="{href}"{" class=on" if href == here else ""}>{label}</a>'
                    for href, label in NAV)

    return fastapi.responses.HTMLResponse(
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{_e(title)} · RhinoSpotter team server</title><style>{STYLE}</style>'
        f'</head><body><div class="shell"><aside class="side"><div class="brand">{LOGO}'
        f'<div><b>RHINOSPOTTER</b>'
        f'<span>team server {_e(deposits_update.VERSION)}</span></div></div>'
        f'<nav aria-label="Sections">{links}</nav></aside>'
        f'<main><h1>{_e(title)}</h1>{body}</main></div></body></html>')


def _back(to='/'):
    return fastapi.responses.RedirectResponse(to, status_code=303)


def _name_ok(name):
    if not 0 < len(name) <= MAX_NAME or name in ('.', '..'):
        return False

    return not any(unicodedata.category(c) in ('Cc', 'Cf') for c in name)


def _confirm(action, summary, name, button):
    """Folded delete form: POST `action` with `confirm` = `name` typed. `summary` is HTML,
    escaped by the caller."""
    return (f'<details class="del"><summary>{summary}</summary>'
            f'<form method="post" action="{action}">'
            f'<input name="confirm" placeholder="type the name to delete" '
            f'aria-label="Type {_e(name)} to confirm" required>'
            f'<button class="danger">{button}</button></form></details>')


def _backups():
    """(name, bytes) of the copies in backups/ beside the db, newest first."""
    folder = os.path.join(os.path.dirname(os.path.abspath(deposits_orm.DB_FILEPATH)), 'backups')
    if not os.path.isdir(folder):
        return []

    names = sorted((n for n in os.listdir(folder) if n.endswith('.db')), reverse=True)

    return [(n, os.path.getsize(os.path.join(folder, n))) for n in names]


def _release_line():
    """(lamp class, HTML line) of the release check for the banner."""
    found = deposits_update.found

    if found and deposits_update.newer(found):
        return 'warn', (f'<span class="warn">Release {_e(found)} available</span>: '
                        f'run update.sh / update.bat')

    if found:
        return '', 'Server running · release current'

    return 'off', 'Server running · release not checked yet, or no network'


def _commander_card(c, spotted, now):
    """One commander card on the control room: badge, key start, role, actions."""
    on = c.active
    trial = deposits_util.on_trial(c, now)

    if not on:
        badge = ('DISABLED', ' off')
    elif trial:
        badge = ('TRIAL', ' trial')
    else:
        badge = ('ACTIVE', '')

    until = ''
    allow = ''
    if trial:
        left = ''
        if c.trial_until != deposits_orm.TRIAL_OPEN:
            days = math.ceil((c.trial_until - now).total_seconds() / 86400)
            left = f' ({days} d left)'

        until = (f'<div class="warn">Upload only; team download '
                 f'{deposits_util.trial_end(c.trial_until)}{left}</div>')
        allow = (f'<form method="post" action="/commanders/{c.id}/trial">'
                 f'<button class="ghost">Allow download now</button></form>')

    other_role = 'user' if c.role.name == 'admin' else 'admin'
    role_button = 'Make user' if c.role.name == 'admin' else 'Make admin'
    deposits_link = f'/deposits?commander={urllib.parse.quote(c.name)}'

    return (f'<div class="card"><div class="head"><b>{_e(c.name)}</b>'
            f'<span class="badge{badge[1]}">{badge[0]}</span></div>'
            f'<div class="mono dim">key <code>{_e(c.access_key[:4])}...</code> · '
            f'{_e(c.role.name)} · '
            f'<a href="{deposits_link}">{spotted.get(c.id, 0)} spotted</a></div>{until}'
            f'<div class="acts">{allow}<form method="post" action="/commanders/{c.id}/active">'
            f'<input type="hidden" name="active" value="{0 if on else 1}">'
            f'<button>{"Disable" if on else "Enable"}</button></form>'
            f'<form method="post" action="/commanders/{c.id}/role">'
            f'<input type="hidden" name="role" value="{other_role}">'
            f'<button>{role_button}</button></form>'
            + _confirm(f'/commanders/{c.id}/delete', 'Delete...', c.name, 'Delete')
            + '</div></div>')


def _home_counts(session):
    """(live, deleted, newest upload time, {commander id: live deposits spotted}, commanders
    not deleted, deleted commanders) for the control room."""
    Deposit = deposits_orm.Deposit
    Commander = deposits_orm.Commander
    count = sa.func.count(Deposit.id)

    statement = sa.select(count).where(Deposit.deleted_time.is_(None))
    live = session.scalar(statement)

    statement = sa.select(count).where(Deposit.deleted_time.is_not(None))
    deleted = session.scalar(statement)

    statement = sa.select(sa.func.max(Deposit.uploaded_time))
    newest = session.scalar(statement)

    statement = (sa.select(Deposit.commander_id, count)
                 .where(Deposit.deleted_time.is_(None))
                 .group_by(Deposit.commander_id))
    spotted = dict(session.execute(statement).all())

    statement = (sa.select(Commander)
                 .where(Commander.deleted_time.is_(None))
                 .order_by(Commander.name))
    commanders = session.scalars(statement).all()

    statement = sa.select(sa.func.count(Commander.id)).where(Commander.deleted_time.is_not(None))
    gone = session.scalar(statement)

    return live, deleted, newest, spotted, commanders, gone


@app.get('/')
def home():
    with deposits_orm.SessionFactory() as session:
        live, deleted, newest, spotted, commanders, gone = _home_counts(session)

    size_mb = os.path.getsize(deposits_orm.DB_FILEPATH) / 1e6
    copies = _backups()
    lamp, release = _release_line()
    active = sum(1 for c in commanders if c.active)
    now = _now()

    backup_rows = ''.join(f'<tr><td class="mono">{_e(n)}</td><td class="mono">{b / 1e6:.1f} MB'
                          f'</td></tr>' for n, b in copies)

    if newest:
        when = (f'<span class="big">{newest:%H:%M}</span>'
                f'<span class="dim">{newest:%Y-%m-%d} UTC</span>')
    else:
        when = '<span class="big">-</span><span class="dim">none yet</span>'

    if copies:
        last = f'<span class="mono clip">{_e(copies[0][0])}</span>'
    else:
        last = '<span class="bad">none yet</span>'

    cards = ''.join(_commander_card(c, spotted, now) for c in commanders)
    cards = cards or '<p class="dim">No commanders yet: add one above.</p>'
    trial_options = ''.join(f'<option value="{d}">after {d} days</option>' for d in TRIAL_DAYS)
    gone_text = f' · {gone} deleted' if gone else ''
    deposit_counts = (f'<span class="big" id="live">{live}</span>'
                      f'<span class="dim" id="deleted">{deleted} deleted</span>')

    return _page('Control room', f"""
<div class="banner"><span class="lamp {lamp}" aria-hidden="true"></span><span>{release}</span>
<span class="mono dim" style="margin-left:auto">version {_e(deposits_update.VERSION)}</span></div>
<div class="cards" aria-label="Status">
<div class="card stat"><span class="label">Deposits</span>
{deposit_counts}</div>
<div class="card stat"><span class="label">Newest upload</span>{when}</div>
<div class="card stat"><span class="label">Database</span>
<span class="big">{size_mb:.1f}<small class="dim"> MB</small></span>
<span class="dim">{len(copies)} backups kept</span></div>
<div class="card stat"><span class="label">Last backup</span><span id="last-backup">{last}</span>
<form method="post" action="/backup"><button class="ghost">Back up now</button></form></div>
</div>
<section id="commanders"><div class="bar"><h2>Commanders</h2>
<span class="dim">{active} active · {len(commanders) - active} disabled{gone_text}</span>
<form method="post" action="/commanders" class="acts">
<label for="new-name" class="dim">New commander</label>
<input id="new-name" name="name" maxlength="{MAX_NAME}" placeholder="CMDR name" required>
<label for="trial" class="dim">Team download</label>
<select id="trial" name="trial"><option value="">now</option>
{trial_options}<option value="open">when I allow it</option></select>
<button class="primary">Add and show key</button></form></div>
<div class="cards crew">{cards}</div>
<p class="dim">Disable: key and uploads stop until Enable; their deposits stay in the team download.
Delete: the key stops for good and the commander leaves this list; their deposits stay, with their
name. Adding the name again brings them back with a new key. Trial: uploads count, the team download
waits until the date or Allow download now; then RhinoSpotter downloads every deposit at its next
EDMC start or upload. Role admin: kept for a later admin login; uploads and downloads are the same.
</p>
</section>
<section id="backups"><div class="bar"><h2>Backups</h2>
<span class="dim">The server backs up at start and every 24 h; 14 are kept.
Undo a delete: restore one.</span></div>
<div class="panel scroll" style="padding:8px 16px"><table><tr><th>File</th><th>Size</th></tr>
{backup_rows}</table></div>
</section>""", '/')


def _trial_until(trial):
    """`trial` form value -> Commander.trial_until. Raises HTTPException 400."""
    if trial == 'open':
        return deposits_orm.TRIAL_OPEN

    if trial in [str(d) for d in TRIAL_DAYS]:
        return _now() + datetime.timedelta(days=int(trial))

    if trial == '':
        return None

    raise fastapi.HTTPException(400)


@app.post('/commanders')
def add_commander(name: str = fastapi.Form(''), trial: str = fastapi.Form('')):
    name = name.strip()
    if not _name_ok(name):
        return _page('Commander not added',
                     f'<p class="bad">Name: 1 to {MAX_NAME} characters, no control characters.</p>')

    until = _trial_until(trial)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        try:
            commander = deposits_util.add_commander(session, name, trial_until=until)
        except ValueError:
            return _page('Commander not added', f'<p class="bad">{_e(name)} exists already.</p>')

        session.commit()

    logger.info(f'admin: commander {name!r} added{", upload only for now" if until else ""}')

    trial_note = ''
    if until:
        trial_note = (f'<p class="warn">Upload only for now; team download '
                      f'{deposits_util.trial_end(until)}.</p>')

    return _page(f'{name} added', f"""
<p>Access key, shown only now. Send it to {_e(name)} privately; it goes into RhinoSpotter's
Settings, Access Key:</p>
<p class="key"><code>{_e(commander.access_key)}</code></p>
{trial_note}
<p><a href="/#commanders">Back to the commanders</a></p>""")


def _live_commander(session, commander_id):
    """The commander row, not deleted. Raises HTTPException 404."""
    commander = session.get(deposits_orm.Commander, commander_id)
    if commander is None or commander.deleted_time is not None:
        raise fastapi.HTTPException(404)

    return commander


@app.post('/commanders/{commander_id}/active')
def set_active(commander_id: int, active: int = fastapi.Form(...)):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.active = bool(active)
        session.commit()

    logger.info(f'admin: commander {commander.name!r} {"enabled" if active else "disabled"}')

    return _back()


@app.post('/commanders/{commander_id}/delete')
def delete_commander(commander_id: int, confirm: str = fastapi.Form('')):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)

        if confirm.strip() != commander.name:
            message = f'Type the name {_e(commander.name)} exactly to delete.'
            return _page('Commander not deleted', f'<p class="bad">{message}</p>')

        deposits_util.delete_commander(session, commander, _now())
        session.commit()

    logger.info(f'admin: commander {commander.name!r} deleted')

    return _back()


@app.post('/commanders/{commander_id}/trial')
def end_trial(commander_id: int):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.trial_until = None
        session.commit()

    logger.info(f'admin: commander {commander.name!r} team download allowed')

    return _back('/#commanders')


@app.post('/commanders/{commander_id}/role')
def set_role(commander_id: int, role: str = fastapi.Form(...)):
    if role not in deposits_orm.ROLES:
        raise fastapi.HTTPException(400)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.role = deposits_util.lookup(session, deposits_orm.Role, role)
        session.commit()

    logger.info(f'admin: commander {commander.name!r} role {role}')

    return _back()


@app.post('/backup')
def backup_now():
    logger.info(f'admin: backup {os.path.basename(deposits_util.backup())}')

    return _back()


def _delete(session, deposits):
    """Mark `deposits` deleted with a new rev each; caller holds WRITE_LOCK and commits."""
    now = _now()
    rev = deposits_util.next_rev(session)

    for deposit in deposits:
        deposit.deleted_time = now
        deposit.rev = rev
        rev += 1


def _deposit_row(d, back):
    """One table row of the Deposits page; a Delete form unless already deleted."""
    if d.deleted_time:
        action = f'deleted {_e(_when(d.deleted_time))}'
    else:
        action = (f'<form method="post" action="/deposits/{d.id}/delete">'
                  f'<input type="hidden" name="back" value="{_e(back)}">'
                  f'<button class="danger">Delete</button></form>')

    depleted = '<span class=warn>depleted</span>' if d.depleted else ''
    spotter = d.commander.name if d.commander else ''

    return (f'<tr{" class=dim" if d.deleted_time else ""}>'
            f'<td>{_e(d.body.name)}</td><td>{_e(d.material.name)}</td>'
            f'<td class="mono">{_e(d.location)}</td><td>{_e(spotter)}</td>'
            f'<td class="mono">{_e(_when(d.uploaded_time))}</td><td>{depleted}</td>'
            f'<td>{action}</td></tr>')


def _system_block(name, deposits, back, open_all):
    """A folded system on the Deposits page: count, first 4 materials, table of its deposits."""
    deposits.sort(key=lambda d: (d.body.name, d.location or 0, d.material.name))

    gone = sum(1 for d in deposits if d.deleted_time)
    materials = sorted({d.material.name for d in deposits if not d.deleted_time})

    summary = _plural(len(deposits) - gone, 'deposit')
    if gone:
        summary += f' · {gone} deleted'
    summary += ''.join(f' · {_e(m)}' for m in materials[:4])
    if len(materials) > 4:
        summary += ' · ...'

    header = ('<tr><th>Body</th><th>Material</th><th>Loc</th><th>Spotted by</th>'
              '<th>Uploaded</th><th></th><th></th></tr>')
    rows = ''.join(_deposit_row(d, back) for d in deposits)

    return (f'<details class="sys"{" open" if open_all else ""}><summary><b>{_e(name)}</b>'
            f'<span class="mono dim">{summary}</span></summary>'
            f'<div class="scroll"><table>{header}{rows}</table></div></details>')


def _find_statement(q, commander):
    """Deposits matching `q` (system, body or material name) and spotter `commander`,
    newest upload first, at most LIST_MAX."""
    Deposit = deposits_orm.Deposit

    statement = (sa.select(Deposit)
                 .join(Deposit.body)
                 .join(Deposit.material)
                 .outerjoin(Deposit.system)
                 .outerjoin(Deposit.commander))

    if q:
        like = f'%{q}%'
        statement = statement.where(sa.or_(deposits_orm.System.name.ilike(like),
                                           deposits_orm.Body.name.ilike(like),
                                           deposits_orm.Material.name.ilike(like)))

    if commander:
        statement = statement.where(deposits_orm.Commander.name == commander)

    relations = (Deposit.system, Deposit.body, Deposit.material, Deposit.commander)
    load = [sqlalchemy.orm.selectinload(r) for r in relations]

    return statement.options(*load).order_by(Deposit.uploaded_time.desc()).limit(LIST_MAX)


@app.get('/deposits')
def find(q: str = '', commander: str = ''):
    with deposits_orm.SessionFactory() as session:
        rows = session.scalars(_find_statement(q, commander)).all()

        owner = None
        if commander:
            owner = deposits_util.lookup(session, deposits_orm.Commander, commander)

    back = '/deposits?' + urllib.parse.urlencode({'q': q, 'commander': commander})

    systems = {}
    for d in rows:
        systems.setdefault(d.system.name if d.system else '(no system)', []).append(d)

    open_all = bool(q or commander)
    lines = ''.join(_system_block(name, systems[name], back, open_all)
                    for name in sorted(systems, key=str.lower))
    lines = lines or '<p class="dim" style="padding:12px 16px">Nothing found.</p>'

    capped = ''
    if len(rows) == LIST_MAX:
        capped = f'<p class="bad">Only the newest {LIST_MAX} shown: narrow the search.</p>'

    bulk = ''
    if owner is not None:
        bulk = _confirm(f'/commanders/{owner.id}/delete-deposits',
                        f'Delete every deposit {_e(owner.name)} spotted...',
                        owner.name, 'Delete all')

    counts = f'{_plural(len(systems), "system")}, {_plural(len(rows), "deposit")}'

    return _page('Deposits', f"""
<form method="get" action="/deposits" class="acts">
<label for="q" class="dim">System, body or material</label>
<input id="q" name="q" value="{_e(q)}"><label for="by" class="dim">Spotted by</label>
<input id="by" name="commander" value="{_e(commander)}"><button class="primary">Find</button></form>
<p class="dim">{counts}. Click a system to open it; a search opens them all.
A deleted deposit leaves the team download and a resend does not bring it back; teammates who have
it keep it. Undo: restore a backup.</p>{capped}{bulk}<div class="panel">{lines}</div>""",
                 '/deposits')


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
            return _page('Nothing deleted',
                         f'<p class="bad">Type the name exactly: {_e(commander.name)}</p>')

        statement = (sa.select(Deposit)
                     .where(Deposit.commander_id == commander.id, Deposit.deleted_time.is_(None))
                     .order_by(Deposit.id))
        rows = session.scalars(statement).all()

        _delete(session, rows)
        session.commit()

    logger.info(f'admin: {len(rows)} deposits of {commander.name!r} deleted')

    return _back('/deposits?' + urllib.parse.urlencode({'commander': commander.name}))
