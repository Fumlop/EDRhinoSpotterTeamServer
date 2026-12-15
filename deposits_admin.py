"""Admin web UI: commanders and keys, status, backups, find and delete deposits.

Runs in the server process (deposits_server lifespan) on ADMIN_HOST:ADMIN_PORT,
default 127.0.0.1:9001, only when ADMIN_PASSWORD (12+ characters) is set. Login and sessions:
deposits_login. Plain http: 127.0.0.1, a LAN address or an SSH tunnel; on the internet only behind
an https proxy named in ADMIN_PROXY, with ADMIN_TOTP.
"""
import asyncio
import contextvars
import datetime
import html
import ipaddress
import logging
import math
import os
import socket
import threading
import unicodedata
import urllib.parse

import fastapi
import fastapi.responses
import sqlalchemy
import sqlalchemy as sa
import sqlalchemy.orm
import uvicorn

import deposits_config
import deposits_login
import deposits_migration
import deposits_orm
import deposits_update
import deposits_util

# Read by install.sh / install.bat.
PASSWORD = deposits_login.PASSWORD
HOST = deposits_config.get('ADMIN_HOST', '127.0.0.1')
PORT = deposits_config.get('ADMIN_PORT', 9001)

# Bytes of a form; the longest is a commander name.
MAX_FORM = 16 * 1024

# Deposits on the Deposits page, newest uploads first; then grouped by system.
LIST_MAX = 2000

# As deposits_server.MAX_NAME.
MAX_NAME = 64

# Choices for "Team download" when adding a commander, d.
TRIAL_DAYS = (3, 7, 14, 30, 90)

logger = logging.getLogger('deposits_server')
app = fastapi.FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# Who sends the request, set by guard: '' main login, else the commander's name.
_admin = contextvars.ContextVar('admin')

# One database upload at a time: each may take MAX_FILE in /tmp (memory on some systems) and on disk.
_upload_slot = asyncio.Lock()

# Referrer-Policy: no-referrer makes browsers send Origin: null on POST.
HEADERS = {
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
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
input[type=file] { padding: 6px 10px; }
.inline { display: inline; }
button.link { padding: 0; border: 0; background: none; color: var(--accent); font: inherit;
  text-decoration: underline; }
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
.login { max-width: 360px; margin: 12vh auto; padding: 24px; }
.login.wide { max-width: 520px; margin-top: 4vh; display: block; }
.login.wide > * { margin-bottom: 16px; } .qr svg { display: block; max-width: 100%; }
.filter { display: flex; gap: 8px; margin: 0 0 16px; }
.filter a { padding: 6px 12px; border: 1px solid var(--edge); color: var(--soft);
  text-decoration: none; }
.filter a.on { background: var(--accent); border-color: var(--accent); color: #14181d; }
.more summary { cursor: pointer; color: var(--accent); padding: 8px 0; }
.more > * { margin-bottom: 12px; } .more input { width: 100%; }
.login > p { margin-top: 12px; } .login form { display: flex; flex-direction: column; gap: 8px; }
.side .out { margin-top: auto; }
"""

LOGO = ('<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#f0a43a" '
        'stroke-width="1.8" stroke-linejoin="round" '
        'aria-hidden="true"><path d="M12 2l8 5v10l-8 5-8-5V7z"/>'
        '<path d="M12 2v20M4 7l16 10M20 7L4 17"/></svg>')

NAV = (('/', 'Control room'), ('/commanders', 'Commanders'), ('/deposits', 'Deposits'),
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
    """Admin UI in a daemon thread. Off, with an ERROR line, on a setting deposits_login
    refuses, when ADMIN_HOST is not a loopback/LAN address, or ADMIN_PORT is taken;
    the upload server runs on.
    Details: docs/code.md#deposits_admin
    """
    if not PASSWORD:
        logger.info('admin UI off: ADMIN_PASSWORD not set in .env')
        return

    error = deposits_login.settings_error()
    if error:
        logger.error(f'admin UI off: {error}')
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
                                           log_config=None,
                                           proxy_headers=bool(deposits_login.PROXY),
                                           forwarded_allow_ips=deposits_login.PROXY))
    threading.Thread(target=server.run, name='admin', daemon=True).start()
    code = 'on' if deposits_login.TOTP_KEY else 'off'
    logger.info(f'admin UI on http://{HOST}:{PORT}/ (password: ADMIN_PASSWORD in .env, '
                f'authenticator code {code})')


def _now():
    """Naive UTC, as the server stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _same_origin(request):
    """POST from a page of this UI: Sec-Fetch-Site same-origin (browsers set it, pages cannot),
    else Origin host:port equal to Host. Blocks forms posted from other sites."""
    site = request.headers.get('sec-fetch-site')
    if site is not None:
        return site == 'same-origin'

    try:
        origin = urllib.parse.urlsplit(request.headers.get('origin', '')).netloc
    except ValueError:
        return False

    return bool(origin) and origin == request.headers.get('host')


def _text(message, status):
    return fastapi.responses.PlainTextResponse(message, status)


def _is_upload(request):
    """Whether the request sends a file to a valid upload link: only then a large body is read,
    and the link alone is enough (curl sends no Origin)."""
    path = request.scope['path']

    return (request.method == 'POST' and path.startswith('/migrate/')
            and deposits_migration.is_open(path[len('/migrate/'):]))


def _refusal(request, upload):
    """(message, status) for a request that gets no page, None when it may go on."""
    error = deposits_login.proxy_error(request)
    if error:
        return f'Refused: {error}', 403

    if request.method != 'POST':
        return None

    length = request.headers.get('content-length', '')
    if not (length.isascii() and length.isdigit()) or 'transfer-encoding' in request.headers:
        return 'Content-Length required', 411

    if upload and _upload_slot.locked():
        return 'Another upload is running: try again in a minute.', 409

    most = deposits_migration.MAX_FILE if upload else MAX_FORM
    if int(length) > most:
        return f'Form over {most} bytes', 413

    if not upload and not _same_origin(request):
        return 'Refused: form not sent from this admin page.', 403

    return None


@app.middleware('http')
async def guard(request, call_next):
    """Proxy rules, form size, same-origin POSTs, session, security headers on every answer.
    Without a session only /login and one-time links (login, database upload).
    Details: docs/code.md#deposits_admin
    """
    upload = _is_upload(request)
    refused = _refusal(request, upload)

    # Not request.url.path: that one is parsed from the Host header, too.
    path = request.scope['path']
    is_open = path in ('/login', '/login/code') or path.startswith(('/invite/', '/migrate/'))
    who = None

    if not refused and not is_open:
        who = deposits_login.logged_in(request)
        _admin.set(who)

    if refused:
        response = _text(*refused)
    elif upload:
        async with _upload_slot:
            response = await call_next(request)
    elif is_open or who is not None:
        response = await call_next(request)
    else:
        response = _back('/login')

    response.headers.update(HEADERS)
    if request.url.scheme == 'https':
        response.headers['Strict-Transport-Security'] = 'max-age=31536000'

    return response


def _log(message):
    """INFO line of a change, with the name of the admin unless it is the main login."""
    who = _admin.get()
    logger.info(f'admin{f" {who!r}" if who else ""}: {message}')


def _main_login():
    """Dependency: 403 unless the main login sends the request."""
    if _admin.get() != '':
        raise fastapi.HTTPException(403, 'Only the main login (ADMIN_PASSWORD) can do this.')


def _may_change(commander):
    """403 when an invited admin changes another admin, or themselves."""
    if commander.role.name == 'admin':
        _main_login()


def _e(value):
    return html.escape('' if value is None else str(value))


def _when(moment):
    return '' if moment is None else f'{moment:%Y-%m-%d %H:%M} UTC'


def _plural(count, word):
    """'1 deposit', '2 deposits'."""
    return f'{count} {word}{"s" if count != 1 else ""}'


def _html(title, inner, status=200):
    """Whole HTML document around `inner`."""
    return fastapi.responses.HTMLResponse(
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{_e(title)} · RhinoSpotter team server</title><style>{STYLE}</style>'
        f'</head><body>{inner}</body></html>', status)


def _page(title, body, here=''):
    """Whole page: side bar with NAV (`here` = the href marked current), `title` as h1,
    then `body`."""
    links = ''.join(f'<a href="{href}"{" class=on" if href == here else ""}>{label}</a>'
                    for href, label in NAV)

    return _html(title, (
        f'<div class="shell"><aside class="side"><div class="brand">{LOGO}'
        f'<div><b>RHINOSPOTTER</b>'
        f'<span>team server {_e(deposits_update.VERSION)}</span></div></div>'
        f'<nav aria-label="Sections">{links}</nav>'
        f'<form class="out" method="post" action="/logout"><button>Log out</button></form></aside>'
        f'<main><h1>{_e(title)}</h1>{body}</main></div>'))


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


def _login_state(login, now):
    """What the card of a commander with role admin says about their admin login."""
    if login is None:
        return 'no admin login yet'

    if login.password is not None:
        return f'admin login set up, {"password and code" if login.totp_key else "password only"}'

    if login.invite_until < now:
        return 'one-time link too old, not used'

    return f'one-time link open until {_when(login.invite_until)}'


def _commander_card(c, spotted, now, login=None):
    """One commander card on the commanders page: badge, key start, role, actions."""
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

    is_admin = c.role.name == 'admin'
    other_role = 'user' if is_admin else 'admin'
    role_button = 'Make user' if is_admin else 'Make admin'
    main = _admin.get() == ''
    state = f'<div class="dim">{_login_state(login, now)}</div>' if is_admin else ''

    link = ''
    if main and is_admin and on:
        link = (f'<form method="post" action="/commanders/{c.id}/invite"><button class="ghost">'
                f'{"New login link" if login else "Login link"}</button></form>')

    role = (f'<form method="post" action="/commanders/{c.id}/role">'
            f'<input type="hidden" name="role" value="{other_role}">'
            f'<button>{role_button}</button></form>')

    # Only the main login changes admins and roles, and sees admins' keys.
    change = ''
    show = ''
    if main or not is_admin:
        show = (f' <form class="inline" method="post" action="/commanders/{c.id}/key">'
                f'<button class="link">show</button></form>')
        change = (f'<form method="post" action="/commanders/{c.id}/active">'
                  f'<input type="hidden" name="active" value="{0 if on else 1}">'
                  f'<button>{"Disable" if on else "Enable"}</button></form>'
                  f'{role if main else ""}'
                  + _confirm(f'/commanders/{c.id}/delete', 'Delete...', c.name, 'Delete'))
    deposits_link = f'/deposits?commander={urllib.parse.quote(c.name)}'

    return (f'<div class="card"><div class="head"><b>{_e(c.name)}</b>'
            f'<span class="badge{badge[1]}">{badge[0]}</span></div>'
            f'<div class="mono dim">key <code>{_e(c.access_key[:4])}...</code>{show} · '
            f'{_e(c.role.name)} · '
            f'<a href="{deposits_link}">{spotted.get(c.id, 0)} spotted</a></div>{until}'
            f'{state}<div class="acts">{allow}{link}{change}</div></div>')


def _home_counts(session):
    """(live deposits, deleted ones, newest upload time) for the control room."""
    Deposit = deposits_orm.Deposit
    count = sa.func.count(Deposit.id)

    statement = sa.select(count).where(Deposit.deleted_time.is_(None))
    live = session.scalar(statement)

    statement = sa.select(count).where(Deposit.deleted_time.is_not(None))
    deleted = session.scalar(statement)

    statement = sa.select(sa.func.max(Deposit.uploaded_time))
    newest = session.scalar(statement)

    return live, deleted, newest


def _crew(session):
    """(commanders not deleted, by name; deleted commanders; {commander id: live deposits
    spotted})."""
    Deposit = deposits_orm.Deposit
    Commander = deposits_orm.Commander

    statement = (sa.select(Deposit.commander_id, sa.func.count(Deposit.id))
                 .where(Deposit.deleted_time.is_(None))
                 .group_by(Deposit.commander_id))
    spotted = dict(session.execute(statement).all())

    statement = (sa.select(Commander)
                 .where(Commander.deleted_time.is_(None))
                 .order_by(Commander.name))
    commanders = session.scalars(statement).all()

    statement = sa.select(sa.func.count(Commander.id)).where(Commander.deleted_time.is_not(None))
    gone = session.scalar(statement)

    return commanders, gone, spotted


def _login_page(message='', status=200):
    named = deposits_login.has_named()
    name = ''
    if named:
        name = ('<label for="name">Commander name</label>'
                '<input id="name" name="name" autocomplete="username" autofocus>'
                '<p class="dim">Main admin: leave this empty.</p>')

    whose = '' if named else '<p class="dim">ADMIN_PASSWORD in .env on the server.</p>'

    return _html('Admin login', (
        f'<main class="panel login"><h1>Admin login</h1>'
        f'<p><b>Players need no login.</b> They only enter their access key in EDMC, in the '
        f'RhinoSpotter settings.</p><p class="bad">{_e(message)}</p>'
        f'<form method="post" action="/login">{name}<label for="password">Password</label>'
        f'<input id="password" name="password" type="password" '
        f'autocomplete="current-password" required{"" if named else " autofocus"}>{whose}'
        f'<button class="primary">Log in</button></form>'
        f'<p class="dim">You stay logged in for {deposits_login.SESSION_S // 3600} hours on this '
        f'device. New admin: ask the main admin for a login link.</p></main>'), status)


def _code_page(message='', status=200):
    """Second page, after the right password of a login with an authenticator key."""
    return _html('Code', (
        f'<main class="panel login"><h1>Code</h1>'
        f'<p>The 6 digits your authenticator app shows now.</p><p class="bad">{_e(message)}</p>'
        f'<form method="post" action="/login/code">'
        f'<input name="code" inputmode="numeric" maxlength="7" autocomplete="one-time-code" '
        f'aria-label="Code" required autofocus><button class="primary">Log in</button></form>'
        f'<p class="dim"><a href="/login">Back</a></p></main>'), status)


def _with_cookie(request, response, name, token, seconds):
    response.set_cookie(name, token, max_age=seconds, httponly=True, samesite='strict',
                        secure=request.url.scheme == 'https')

    return response


def _logged_in(request, token):
    """To the control room, with the session cookie."""
    response = _with_cookie(request, _back(), deposits_login.COOKIE, token,
                            deposits_login.SESSION_S)
    response.delete_cookie(deposits_login.CODE_COOKIE)

    return response


@app.get('/login')
def login_page():
    return _login_page()


@app.post('/login')
def login(request: fastapi.Request, name: str = fastapi.Form(''),
          password: str = fastapi.Form('')):
    try:
        cookie, token = deposits_login.log_in(request, name, password)
    except deposits_login.Refused as exc:
        return _login_page(*exc.args)

    if cookie == deposits_login.CODE_COOKIE:
        return _with_cookie(request, _code_page(), cookie, token, deposits_login.CODE_S)

    return _logged_in(request, token)


@app.post('/login/code')
def login_code(request: fastapi.Request, code: str = fastapi.Form('')):
    try:
        token = deposits_login.enter_code(request, code)
    except deposits_login.Refused as exc:
        return _code_page(*exc.args)

    if token is None:
        return _login_page('Please enter the password again.', 401)

    return _logged_in(request, token)


@app.get('/login/code')
def code_page_again():
    return _back('/login')


def _invite_page(token, message='', status=200):
    """Page behind a one-time link: password, and folded the QR code. 404 when not valid."""
    # Here, so that without the package only this page fails, not the upload server.
    import segno

    with deposits_orm.SessionFactory() as session:
        login = deposits_login.invited(session, token)

    if login is None:
        return _html('Link not valid', (
            '<main class="panel login"><h1>Link not valid</h1><p>It was used already, is older '
            f'than {deposits_login.INVITE_H} hours, or there is a newer one. Ask for a new '
            'link.</p></main>'), 404)

    name = login.commander.name
    uri = deposits_login.totp_uri(login.totp_key, f'RhinoSpotter {name}')
    picture = segno.make(uri, micro=False).svg_inline(scale=5, dark='#000', light='#fff')

    return _html('Admin login', f"""
<main class="panel login wide"><h1>Admin login for {_e(name)}</h1>
<p>Choose a password, {deposits_login.MIN_PASSWORD} characters or more. From then on you log in with
your commander name and this password.</p><p class="bad">{_e(message)}</p>
<form method="post" action="/invite/{urllib.parse.quote(token)}">
<input name="name" value="{_e(name)}" autocomplete="username" readonly aria-label="Commander name">
<label for="password">New password</label><input id="password" name="password" type="password"
minlength="{deposits_login.MIN_PASSWORD}" maxlength="{deposits_login.MAX_PASSWORD}"
autocomplete="new-password" required autofocus>
<label for="repeat">The same again</label><input id="repeat" name="repeat" type="password"
autocomplete="new-password" required>
<details class="more"{" open" if message else ""}><summary>Optional: also ask for a code from my
phone</summary>
<p>Safer: a stolen password alone is then not enough. Scan this with an authenticator app (Google
Authenticator, Aegis, ...). On the phone itself: <a href="{_e(uri)}">open it in the app</a>. Or type
the key in: <code class="clip">{_e(login.totp_key)}</code></p>
<div class="qr">{picture}</div>
<label for="code">Code the app shows now; empty: no code at your logins</label>
<input id="code" name="code" inputmode="numeric" maxlength="7" autocomplete="one-time-code">
</details>
<button class="primary">Save and log in</button></form>
<p class="dim">The link works once, until {_when(login.invite_until)}. Do not pass it on.</p>
</main>""", status)


@app.get('/invite/{token}')
def invite_page(token: str):
    return _invite_page(token)


@app.post('/invite/{token}')
def use_invite(request: fastapi.Request, token: str, password: str = fastapi.Form(''),
               repeat: str = fastapi.Form(''), code: str = fastapi.Form('')):
    # A made-up link never waits for, or holds up, an upload (WRITE_LOCK).
    with deposits_orm.SessionFactory() as session:
        if deposits_login.invited(session, token) is None:
            return _invite_page(token)

    opened, message = deposits_login.accept(request, token, password, repeat, code)
    if opened is None:
        return _invite_page(token, message, 400)

    return _logged_in(request, opened)


@app.post('/logout')
def logout(request: fastapi.Request):
    deposits_login.log_out(request)

    response = _back('/login')
    response.delete_cookie(deposits_login.COOKIE)

    return response


def _migration_section():
    """Control room, main login: button for an upload link, databases received."""
    rows = ''.join(f'<tr><td class="mono">{_e(n)}</td><td class="mono">{b / 1e6:.1f} MB</td></tr>'
                   for n, b in deposits_migration.files())
    table = ''
    if rows:
        table = ('<div class="panel scroll" style="padding:8px 16px"><table>'
                 f'<tr><th>File</th><th>Size</th></tr>{rows}</table></div>')

    return ('<section id="migration"><div class="bar"><h2>Migration</h2>'
            '<span class="dim">Someone sends you their database by a one-time link.</span>'
            '<form method="post" action="/migration"><button class="ghost">Upload link</button>'
            f'</form></div>{table}</section>')


@app.get('/')
def home():
    with deposits_orm.SessionFactory() as session:
        live, deleted, newest = _home_counts(session)
        commanders, _, _ = _crew(session)

    size_mb = os.path.getsize(deposits_orm.DB_FILEPATH) / 1e6
    copies = _backups()
    lamp, release = _release_line()
    active = sum(1 for c in commanders if c.active)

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

    backup_now = ''
    if _admin.get() == '':
        backup_now = ('<form method="post" action="/backup">'
                      '<button class="ghost">Back up now</button></form>')

    migration = _migration_section() if _admin.get() == '' else ''
    deposit_counts = (f'<span class="big" id="live">{live}</span>'
                      f'<span class="dim" id="deleted">{deleted} deleted</span>')

    return _page('Control room', f"""
<div class="banner"><span class="lamp {lamp}" aria-hidden="true"></span><span>{release}</span>
<span class="mono dim" style="margin-left:auto">version {_e(deposits_update.VERSION)}</span></div>
<div class="cards" aria-label="Status">
<div class="card stat"><span class="label">Deposits</span>
{deposit_counts}</div>
<div class="card stat"><span class="label">Commanders</span>
<a class="big" href="/commanders">{active}</a>
<span class="dim">active · {len(commanders) - active} disabled</span></div>
<div class="card stat"><span class="label">Newest upload</span>{when}</div>
<div class="card stat"><span class="label">Database</span>
<span class="big">{size_mb:.1f}<small class="dim"> MB</small></span>
<span class="dim">{len(copies)} backups kept</span></div>
<div class="card stat"><span class="label">Last backup</span><span id="last-backup">{last}</span>
{backup_now}</div>
</div>
<section id="backups"><div class="bar"><h2>Backups</h2>
<span class="dim">The server backs up at start and every 24 h; 14 are kept.
Undo a delete: restore one.</span></div>
<div class="panel scroll" style="padding:8px 16px"><table><tr><th>File</th><th>Size</th></tr>
{backup_rows}</table></div>
</section>
{migration}""", '/')


def _role_filter(commanders, role):
    """Links All / Admins / Users with their numbers; `role` ('', 'admin', 'user') marked."""
    links = []
    for value, label in (('', 'All'), ('admin', 'Admins'), ('user', 'Users')):
        count = sum(1 for c in commanders if value in ('', c.role.name))
        here = ' class="on" aria-current="page"' if value == role else ''
        query = f'?role={value}' if value else ''
        links.append(f'<a href="/commanders{query}"{here}>{label} {count}</a>')

    return f'<div class="filter" aria-label="Show">{"".join(links)}</div>'


@app.get('/commanders')
def commanders_page(role: str = ''):
    role = role if role in ('admin', 'user') else ''
    with deposits_orm.SessionFactory() as session:
        commanders, gone, spotted = _crew(session)
        statement = sa.select(deposits_orm.AdminLogin)
        logins = {row.commander_id: row for row in session.scalars(statement)}

    active = sum(1 for c in commanders if c.active)
    now = _now()

    cards = ''.join(_commander_card(c, spotted, now, logins.get(c.id))
                    for c in commanders if role in ('', c.role.name))
    if not cards:
        none = 'None yet: add one above.'
        if role == 'admin':
            none = 'No admins yet: Make admin on a card.'
        cards = f'<p class="dim">{none}</p>'
    trial_options = ''.join(f'<option value="{d}">after {d} days</option>' for d in TRIAL_DAYS)
    gone_text = f' · {gone} deleted' if gone else ''

    return _page('Commanders', f"""
<div class="bar">
<span class="dim">{active} active · {len(commanders) - active} disabled{gone_text}</span>
<form method="post" action="/commanders" class="acts">
<label for="new-name" class="dim">New commander</label>
<input id="new-name" name="name" maxlength="{MAX_NAME}" placeholder="CMDR name" required>
<label for="trial" class="dim">Team download</label>
<select id="trial" name="trial"><option value="">now</option>
{trial_options}<option value="open">when I allow it</option></select>
<button class="primary">Add and show key</button></form></div>
{_role_filter(commanders, role)}
<div class="cards crew">{cards}</div>""", '/commanders')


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

    _log(f'commander {name!r} added{", upload only for now" if until else ""}')

    trial_note = ''
    if until:
        trial_note = (f'<p class="warn">Upload only for now; team download '
                      f'{deposits_util.trial_end(until)}.</p>')

    return _page(f'{name} added', f"""
<p>Access key. Send it to {_e(name)} privately; it goes into RhinoSpotter's
Settings, Access Key:</p>
<p class="key"><code>{_e(commander.access_key)}</code></p>
{trial_note}
<p><a href="/commanders">Back to the commanders</a></p>""")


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
        _may_change(commander)
        commander.active = bool(active)
        session.commit()

    _log(f'commander {commander.name!r} {"enabled" if active else "disabled"}')

    return _back('/commanders')


# POST: the key stays out of the browser history and of links from other sites.
@app.post('/commanders/{commander_id}/key')
def show_key(commander_id: int):
    with deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

    _log(f'access key of commander {commander.name!r} shown')

    return _page(f'Key of {commander.name}', f"""
<p>Send it to {_e(commander.name)} privately; it goes into RhinoSpotter's Settings, Access Key:</p>
<p class="key"><code>{_e(commander.access_key)}</code></p>
<p><a href="/commanders">Back to the commanders</a></p>""")


@app.post('/commanders/{commander_id}/delete')
def delete_commander(commander_id: int, confirm: str = fastapi.Form('')):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

        if confirm.strip() != commander.name:
            message = f'Type the name {_e(commander.name)} exactly to delete.'
            return _page('Commander not deleted', f'<p class="bad">{message}</p>')

        deposits_util.delete_commander(session, commander, _now())
        session.commit()

    _log(f'commander {commander.name!r} deleted')

    return _back('/commanders')


@app.post('/commanders/{commander_id}/trial')
def end_trial(commander_id: int):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.trial_until = None
        session.commit()

    _log(f'commander {commander.name!r} team download allowed')

    return _back('/commanders')


@app.post('/commanders/{commander_id}/role', dependencies=[fastapi.Depends(_main_login)])
def set_role(commander_id: int, role: str = fastapi.Form(...)):
    if role not in deposits_orm.ROLES:
        raise fastapi.HTTPException(400)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.role = deposits_util.lookup(session, deposits_orm.Role, role)

        # Admin again later: with a new link.
        login = session.get(deposits_orm.AdminLogin, commander_id)
        if role != 'admin' and login is not None:
            session.delete(login)

        session.commit()

    _log(f'commander {commander.name!r} role {role}')

    return _back('/commanders')


def _link(request, path):
    """(whole address of `path` as this admin page is open, HTML warning when that address works
    only on this PC)."""
    here_only = ''
    if request.url.hostname in ('127.0.0.1', 'localhost', '::1'):
        here_only = ('<p class="warn">This address works only on this PC. For someone else: '
                     'open the admin page at its own address and make the link there.</p>')

    return f'{request.url.scheme}://{request.headers.get("host")}{path}', here_only


@app.post('/commanders/{commander_id}/invite', dependencies=[fastapi.Depends(_main_login)])
def make_invite(request: fastapi.Request, commander_id: int):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        if commander.role.name != 'admin' or not commander.active:
            raise fastapi.HTTPException(400, 'Not an active commander with role admin.')

        token = deposits_login.invite(session, commander)
        session.commit()

    _log(f'one-time link for the admin login of {commander.name!r} made')

    address, here_only = _link(request, f'/invite/{token}')

    return _page(f'Login link for {commander.name}', f"""
<p>Shown only now. Send it to {_e(commander.name)} privately; it works once, for
{deposits_login.INVITE_H} hours. An older link or login of theirs no longer works.</p>
<p class="key"><code>{_e(address)}</code></p>
{here_only}
<p><a href="/commanders">Back to the commanders</a></p>""")


# Main login only: each copy pushes the oldest of 14 out, 14 clicks would end every undo.
@app.post('/backup', dependencies=[fastapi.Depends(_main_login)])
def backup_now():
    _log(f'backup {os.path.basename(deposits_util.backup())}')

    return _back()


@app.post('/migration', dependencies=[fastapi.Depends(_main_login)])
def make_upload_link(request: fastapi.Request):
    token = deposits_migration.make_link()
    _log('one-time link for a database upload made')
    address, here_only = _link(request, f'/migrate/{token}')

    return _page('Upload link', f"""
<p>Shown only now. Send it privately; it works once, for {deposits_migration.LINK_H} hours.</p>
<p class="key"><code>{_e(address)}</code></p>
{here_only}
<p><a href="/#migration">Back</a></p>""")


def _upload_page(token, message='', status=200):
    """Page behind an upload link. 404 when not valid."""
    if not deposits_migration.is_open(token):
        return _html('Link not valid', (
            '<main class="panel login"><h1>Link not valid</h1><p>It was used already, is older '
            f'than {deposits_migration.LINK_H} hours, or there is a newer one. Ask for a new '
            'link.</p></main>'), 404)

    return _html('Send the database', f"""
<main class="panel login wide"><h1>Send the team database</h1>
<p>Stop your team server first. Then choose its file <code>ed_deposits.db</code>.</p>
<p class="bad">{_e(message)}</p>
<form method="post" enctype="multipart/form-data" action="/migrate/{urllib.parse.quote(token)}">
<input name="file" type="file" aria-label="Database file" required>
<button class="primary">Send</button></form></main>""", status)


@app.get('/migrate/{token}')
def upload_page(token: str):
    return _upload_page(token)


@app.post('/migrate/{token}')
def upload(request: fastapi.Request, token: str, file: fastapi.UploadFile | None = None):
    if file is None or not deposits_migration.is_open(token):
        return _upload_page(token, 'Choose the file first.', 400)

    visitor = deposits_login.address(request)
    try:
        received = deposits_migration.receive(token, file.file)
    except ValueError as exc:
        logger.warning(f'migration: file from {visitor} refused: {exc}')
        return _upload_page(token, 'This is not a team server database, or it is damaged. '
                                   'Choose ed_deposits.db.', 400)
    except OSError as exc:
        logger.error(f'migration: file from {visitor} not stored: {exc.strerror}')
        return _upload_page(token, 'The server could not store the file. Tell its admin.', 500)

    if received is None:
        return _upload_page(token)

    name, commanders, deposits = received
    logger.info(f'migration: {name} received from {visitor}: {commanders} commanders, '
                f'{deposits} deposits')

    return _html('Received', (
        f'<main class="panel login"><h1>Received, thank you</h1><p>'
        f'{_plural(commanders, "commander")}, {_plural(deposits, "deposit")}.</p></main>'))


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
            _log(f'deposit {deposit_id} deleted')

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

    _log(f'{len(rows)} deposits of {commander.name!r} deleted')

    return _back('/deposits?' + urllib.parse.urlencode({'commander': commander.name}))
