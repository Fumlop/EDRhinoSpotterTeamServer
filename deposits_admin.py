"""Admin web UI: commanders and keys, status, backups, find and delete deposits.

Runs in the server process (deposits_server lifespan) on ADMIN_HOST:ADMIN_PORT,
default 127.0.0.1:9001, only when ADMIN_PASSWORD (12+ characters) is set. Login and sessions:
deposits_login. Plain http: 127.0.0.1, a LAN address or an SSH tunnel; on the internet only behind
an https proxy named in ADMIN_PROXY, with ADMIN_TOTP.
"""
import base64
import bisect
import contextvars
import datetime
import hashlib
import html
import ipaddress
import json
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
import deposits_log
import deposits_login
import deposits_orm
import deposits_stats
import deposits_update
import deposits_util

# Read by install.sh / install.bat.
PASSWORD = deposits_login.PASSWORD
HOST = deposits_config.get('ADMIN_HOST', '127.0.0.1')
PORT = deposits_config.get('ADMIN_PORT', 9001)

# What commanders enter as Server URL; shown behind a key link.
TEAM_URL = deposits_config.get('TEAM_URL', '')

# Key links open at the team server, never at the address of the admin page. '': no links.
KEY_LINK_BASE = ''
if TEAM_URL.startswith(('https://', 'http://')):
    KEY_LINK_BASE = TEAM_URL.rstrip('/').removesuffix('/submit')

# Bytes of a form; the longest is a commander name.
MAX_FORM = 16 * 1024

# Deposits on the Deposits page and map sets on the Maps page, newest uploads first; then grouped
# by system. NEWEST without a filter, LIST_MAX with one.
LIST_MAX = 2000
NEWEST = 20

# As deposits_server.MAX_NAME.
MAX_NAME = 64

# As deposits_server.MAX_ADDRESS.
MAX_ADDRESS = 2 ** 62

# Rig count -> medal, more than the last: the last. As the plugin's rs_core/medal (4, 5, 6-7) with
# its colours (rs_core/palette) in STYLE.
MEDALS = {4: 'bronze', 5: 'silver', 6: 'gold'}

# Choices for "Team download" when adding a commander, d.
TRIAL_DAYS = (3, 7, 14, 30, 90)

# Age, s, from which the newest backup counts as missing: 1 h for a slow one.
BACKUP_LATE_S = (deposits_util.BACKUP_HOURS + 1) * 3600

# Statistics page: materials with fewer spots get no bar, shares of 4 spots say nothing.
BAR_MIN = 5

# Statistics page: what the parts of a bar stand for, by rig count - 1.
RIG_PARTS = ('1 rig', '2 rigs', '3 rigs', '4 rigs, bronze', '5 rigs, silver', '6+ rigs, gold')

# Ranges of the chart on the control room: (bars, width of one; None: calendar months, text).
SPOT_SPANS = {'12m': (12, None, '12 months'),
              '6m': (26, datetime.timedelta(days=7), '6 months'),
              '3m': (13, datetime.timedelta(days=7), '3 months'),
              '1m': (30, datetime.timedelta(days=1), '30 days'),
              '1d': (24, datetime.timedelta(hours=1), '24 hours')}

logger = logging.getLogger('deposits_server')
app = fastapi.FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
if hasattr(deposits_util.LOCAL, 'router'):
    app.include_router(deposits_util.LOCAL.router)

# Paths of deposits_util.LOCAL open without a login.
LOCAL_OPEN = tuple(getattr(deposits_util.LOCAL, 'OPEN', ()))

# Served by deposits_server: the pages behind a key link.
key_pages = fastapi.APIRouter()

# Who sends the request, set by guard: '' main login, else the commander's name.
_admin = contextvars.ContextVar('admin')

# Copy button of _copy. execCommand: navigator.clipboard is missing on plain http (LAN address).
COPY_JS = """
document.currentScript.previousElementSibling.querySelector('.copy').addEventListener('click',
  event => {
    getSelection().selectAllChildren(event.target.previousElementSibling);
    if (document.execCommand('copy')) event.target.textContent = 'Copied';
  });
"""

# Key link: a browser uses it up on opening; the preview of a chat runs no script and does not.
OPEN_JS = 'document.forms[0].submit();'


def _script_hash(script):
    """CSP source of an inline script."""
    return f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'"


# Commanders page: the role and the Blacklist-System box are sent as soon as they change.
CREW_JS = """
document.currentScript.previousElementSibling.addEventListener('change', event => {
  if (event.target.matches('.auto')) event.target.form.submit();
});
"""

# Referrer-Policy: no-referrer makes browsers send Origin: null on POST.
HEADERS = {
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'same-origin',
    'Content-Security-Policy': ("default-src 'none'; style-src 'unsafe-inline'; "
                                f"script-src {_script_hash(COPY_JS)} {_script_hash(OPEN_JS)} "
                                f"{_script_hash(CREW_JS)}; "
                                "form-action 'self'; frame-ancestors 'none'"),
}

STYLE = """
:root { color-scheme: dark; --bg: #0e1114; --panel: #161b21; --side: #12161b;
  --line: #232a33; --edge: #768394;
  --text: #e8e6e1; --soft: #c9ced6; --dim: #8c96a3; --accent: #f0a43a; --ok: #7fd9a0;
  --okbg: #1e3a2a; --warnbg: #3e2a1a; --bad: #ff8a7a; --badedge: #b5574c;
  --mono: Consolas, "Cascadia Mono", monospace; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.45 "Segoe UI", system-ui, sans-serif; }
a { color: var(--accent); } a:hover { color: #ffc777; }
:focus-visible { outline: 3px solid #8fd3ff; outline-offset: 2px; }
.skip { position: absolute; left: 8px; top: -80px; z-index: 2; padding: 10px 16px;
  background: var(--text); color: var(--bg); } .skip:focus { top: 8px; }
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
.crew { overflow-x: auto; padding: 8px 16px; }
.crew input[type=checkbox] { display: block; width: 24px; height: 24px; min-height: 0; margin: 0;
  accent-color: var(--accent); }
.who { min-width: 200px; } .who b { overflow-wrap: anywhere; }
.who summary { display: flex; align-items: center; gap: 8px; min-height: 36px; cursor: pointer;
  list-style: none; }
.who summary::-webkit-details-marker { display: none; }
.who summary::before { content: "\\25B8"; font-family: var(--mono); color: var(--dim); }
.who[open] summary::before { content: "\\25BE"; color: var(--accent); }
.who .badge { margin: 0; white-space: nowrap; }
.fold { display: none; } tr:has(.who[open]) + .fold { display: table-row; }
tr:has(.who[open]) td { border-bottom: 0; }
.fold td { padding: 0 0 16px 18px; } .fold td > * + * { margin-top: 8px; }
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
details.del summary { list-style: none; display: inline-flex; align-items: center;
  min-height: 36px; padding: 0 12px;
  color: var(--bad); border: 1px solid var(--badedge); cursor: pointer; }
details.del summary::-webkit-details-marker { display: none; }
details.del[open] { flex-basis: 100%; }
details.del form { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
details.del form p { flex-basis: 100%; }
.panel { background: var(--panel); border: 1px solid var(--line); }
.sys summary { display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px;
  padding: 10px 16px; cursor: pointer;
  border-top: 1px solid var(--line); list-style: none; }
.sys:first-child summary { border-top: 0; }
.sys summary::-webkit-details-marker { display: none; }
.medal { display: inline-block; width: 20px; height: 20px; border-radius: 50%; text-align: center;
  font: 700 12px/20px var(--mono); color: var(--bg); }
.medal.gold { background: #f5c542; } .medal.silver { background: #c4ccd6; }
.medal.bronze { background: #cd7f32; }
b.gold { color: #f5c542; } b.silver { color: #c4ccd6; } b.bronze { color: #cd7f32; }
.sys summary::before { content: "\\25B8"; font-family: var(--mono); color: var(--dim); }
.sys[open] summary { border-left: 3px solid var(--accent); }
.sys[open] summary::before { content: "\\25BE"; color: var(--accent); }
.sys summary > b { flex: 0 0 240px; overflow-wrap: anywhere; }
/* No medal: its 20px and the gap stay free. */
.sys summary > b + .mono { margin-left: 32px; }
.scroll { overflow-x: auto; padding: 0 16px 12px 36px; }
/* SPOT_WIDTHS and 82px for Delete: no sideways scrolling in a window of 1440px. */
.spots { table-layout: fixed; min-width: 1105px; font-size: 13px; } .spots td { overflow-wrap: anywhere; }
.spots th, .spots td { padding-right: 10px; }
.spots .mono, .spots button { white-space: nowrap; }
table { border-collapse: collapse; width: 100%; }
th, td { padding: 6px 12px 6px 0; text-align: left; border-bottom: 1px solid var(--line); }
th { font-size: 11px; font-weight: 600; letter-spacing: .1em; text-transform: uppercase;
  color: var(--dim); }
tr.dim td { color: var(--dim); } td form { margin: 0; }
.key code { display: block; padding: 12px 16px; background: var(--panel);
  border: 1px solid var(--accent); font-size: 15px; overflow-wrap: anywhere; }
.copy { margin-top: 8px; }
.box { display: flex; flex-direction: column; gap: 16px; padding: 20px 24px;
  background: var(--panel); border: 1px solid var(--line); }
.box.hot { border-color: var(--accent); } .box > button { align-self: flex-start; }
.box .key { display: flex; flex-wrap: wrap; gap: 8px; } .box .copy { margin: 0; }
.box .key code { flex: 1 1 300px; min-width: 0; padding: 8px 12px; background: var(--bg); }
.box label > b, legend { display: block; margin-bottom: 6px; font-weight: 600; }
.box input[name=name] { width: 340px; }
.choice { display: grid; gap: 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr));
  margin: 0; padding: 0; border: 0; }
.choice label { display: grid; grid-template-columns: 20px 1fr; gap: 0 10px; padding: 12px 14px;
  border: 1px solid var(--edge); background: var(--bg); cursor: pointer; }
.choice label:has(> input:checked) { border-color: var(--accent); }
.choice label:not(:has(> input:checked)) select { visibility: hidden; }
.choice input { min-height: 0; margin: 3px 0 0; align-self: start; accent-color: var(--accent); }
.choice span { grid-column: 2; color: var(--dim); }
.choice select { min-height: 30px; padding: 0 6px; }
.once { padding: 12px 16px; border: 1px solid var(--accent); background: var(--warnbg);
  color: var(--accent); font-size: 16px; font-weight: 600; }
p { margin: 0; }
.login { max-width: 360px; margin: 12vh auto; padding: 24px; }
.login.wide { max-width: 520px; margin-top: 4vh; display: block; }
.login.wide > * { margin-bottom: 16px; } .qr svg { display: block; max-width: 100%; }
.filter { display: flex; gap: 8px; margin: 0 0 16px; }
.filter a { padding: 6px 12px; border: 1px solid var(--edge); color: var(--soft);
  text-decoration: none; }
.filter a.on { background: var(--accent); border-color: var(--accent); color: #14181d; }
.bar .filter { margin: 0 0 0 auto; }
/* Reversed: a chart wider than the window opens at its newest bar. */
.chart { display: flex; flex-direction: row-reverse; overflow-x: auto; padding: 40px 16px 8px; }
.plot { position: relative; flex: 1 0 auto; display: flex; height: 160px; margin-bottom: 28px;
  border-bottom: 1px solid var(--edge); }
.plot.many { min-width: 900px; }
.col { position: relative; flex: 1 1 0; display: flex; align-items: flex-end; padding: 0 1px; }
.col b { flex: 1; max-width: 48px; margin: 0 auto; min-height: 2px; background: var(--accent);
  border-radius: 3px 3px 0 0; }
.col:hover b { background: #ffc777; }
.col span { position: absolute; left: 50%; transform: translate(-50%, -3px);
  font: 600 13px/1 "Segoe UI", system-ui, sans-serif; }
.col small { position: absolute; top: calc(100% + 8px); left: 50%; transform: translateX(-50%);
  font: 11px/1 var(--mono); color: var(--dim); white-space: nowrap; }
.col:hover::after { content: attr(data-tip); position: absolute; z-index: 1;
  bottom: calc(100% + 8px); left: 0; padding: 4px 8px; background: var(--bg);
  border: 1px solid var(--edge); font-size: 12px; white-space: nowrap; pointer-events: none; }
.col.late::after { left: auto; right: 0; }
.fod { padding: 1px 8px; background: var(--accent); color: #14181d; font-weight: 700;
  letter-spacing: 0; }
.stat.day { border-color: var(--accent); } .day b { font-size: 22px; line-height: 1.2; }
.alarm { border: 2px solid var(--bad); } .alarm form { margin-left: auto; }
.alarm .lamp { background: var(--bad); border-radius: 0; }
.stack { display: grid; gap: 12px; justify-items: start; padding: 12px 16px 16px;
  overflow-x: auto; }
.finds { list-style: none; margin: 0; padding: 4px 16px; }
.finds li { display: flex; flex-wrap: wrap; gap: 2px 16px; padding: 9px 0;
  border-top: 1px solid var(--line); overflow-wrap: anywhere; } .finds li:first-child { border: 0; }
.finds li > :first-child { flex: 2 1 250px; } .finds li > :nth-child(2) { flex: 2 1 220px; }
.finds li > :nth-child(3) { flex: 0 0 120px; } .finds li > :last-child { flex: 0 0 84px; }
/* 1 to 3 rigs: steps of one blue. 4, 5, 6 and more: bronze, silver, gold. */
.r1 { background: #31588f; color: #fff; } .r2 { background: #4a8ad0; color: var(--bg); }
.r3 { background: #8abff5; color: var(--bg); } .r4 { background: #d9722c; color: var(--bg); }
.r5 { background: #f4f4f2; color: var(--bg); } .r6 { background: #ffc61a; color: var(--bg); }
.dot { display: inline-block; width: 12px; height: 12px; margin-right: 8px; border-radius: 50%; }
.stats { gap: 24px; padding: 24px; font-size: 15px; }
.heads { display: flex; flex-wrap: wrap; gap: 12px 48px; } .heads p { display: grid; }
.heads b { font: 600 32px/1.1 var(--mono); }
.rigkey { display: flex; flex-wrap: wrap; gap: 6px 20px; color: var(--soft); font-size: 14px; }
.share { display: grid; gap: 10px; list-style: none; margin: 0; padding: 0; }
.share li { display: grid; grid-template-columns: 170px 48px minmax(0, 1fr); gap: 12px;
  align-items: center; }
.share li > b { text-align: right; } .parts { display: flex; gap: 2px; height: 28px; }
.parts i { position: relative; min-width: 24px; display: grid; place-items: center;
  font: 600 14px/1 "Segoe UI", system-ui, sans-serif; border-radius: 3px; }
.parts i:hover::after { content: attr(data-tip); position: absolute; z-index: 1;
  bottom: calc(100% + 6px); left: 0; padding: 4px 8px; background: var(--bg); color: var(--text);
  border: 1px solid var(--edge); font-size: 12px; white-space: nowrap; pointer-events: none; }
.parts i:nth-last-child(-n+2):not(:first-child):hover::after { left: auto; right: 0; }
@media (max-width: 600px) {
  main { padding: 24px 16px; } .stats { padding: 16px; } .heads { gap: 12px 28px; }
  .col small { display: none; } .many .col small,
  .col:nth-last-child(4n+1) small { display: block; }
  .share li { grid-template-columns: minmax(0, 1fr) auto; } .parts { grid-column: 1 / 3; }
  .parts i { min-width: 20px; } }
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
       ('/maps', 'Maps'), ('/statistics', 'Statistics'), ('/blacklist', 'Blacklist'),
       ('/backups', 'Backups'), ('/log', 'Log'))

# Main login only: the log holds every admin's changes, commander names and login addresses.
MAIN_ONLY = ('/log',)

# Log page: lines shown, and bytes read for them from the end of the newest log file.
LOG_LINES = 500
LOG_TAIL_BYTES = 256 * 1024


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


def _refusal(request):
    """(message, status) for a request that gets no page, None when it may go on."""
    error = deposits_login.proxy_error(request)
    if error:
        return f'Refused: {error}', 403

    if request.method != 'POST':
        return None

    length = request.headers.get('content-length', '')
    if not (length.isascii() and length.isdigit()) or 'transfer-encoding' in request.headers:
        return 'Content-Length required', 411

    if int(length) > MAX_FORM:
        return f'Form over {MAX_FORM} bytes', 413

    if not _same_origin(request):
        return 'Refused: form not sent from this admin page.', 403

    return None


@app.middleware('http')
async def guard(request, call_next):
    """Proxy rules, form size, same-origin POSTs, session, security headers on every answer.
    Without a session only /login and one-time login links.
    Details: docs/code.md#deposits_admin
    """
    refused = _refusal(request)

    # Not request.url.path: that one is parsed from the Host header, too.
    path = request.scope['path']
    is_open = (path in ('/login', '/login/code', '/robots.txt') or path in LOCAL_OPEN
               or path.startswith('/invite/'))
    who = None

    if not refused and not is_open:
        who = deposits_login.logged_in(request)
        _admin.set(who)

    if refused:
        response = _text(*refused)
    elif is_open or who is not None:
        response = await call_next(request)
    else:
        response = _back('/login')

    response.headers.update(HEADERS)
    if path in LOCAL_OPEN:
        response.headers.update(deposits_util.LOCAL.headers(path))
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


def _heads(*names):
    """Head row of a table."""
    return '<tr>' + ''.join(f'<th scope="col">{name}</th>' for name in names) + '</tr>'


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
    current = ' class="on" aria-current="page"'
    main = _admin.get() == ''
    links = ''.join(f'<a href="{href}"{current if href == here else ""}>{label}</a>'
                    for href, label in NAV if main or href not in MAIN_ONLY)

    return _html(title, (
        f'<a class="skip" href="#main">Skip to content</a>'
        f'<div class="shell"><aside class="side"><div class="brand">{LOGO}'
        f'<div><b>RHINOSPOTTER</b>'
        f'<span>team server {_e(deposits_update.VERSION)}</span></div></div>'
        f'<nav aria-label="Sections">{links}</nav>'
        f'<form class="out" method="post" action="/logout"><button>Log out</button></form></aside>'
        f'<main id="main"><h1>{_e(title)}</h1>{body}</main></div>'))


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


def _badge(c, link_end, now):
    """State beside the name; '' for a commander who is simply active."""
    if not c.active:
        text, look = 'DISABLED', 'off'
    elif link_end:
        text, look = ('LINK NOT OPENED' if now <= link_end else 'LINK EXPIRED'), 'off'
    elif deposits_util.on_trial(c, now):
        text, look = 'TRIAL', 'trial'
    else:
        return ''

    return f'<span class="badge {look}">{text}</span>'


def _commander_row(c, spotted, now, login, link_end):
    """Two table rows of one commander on the commanders page: the columns, and the details that
    show while the name is unfolded (STYLE .fold). `link_end`: end of a key link nobody opened
    yet, or None."""
    name = _e(c.name)
    main = _admin.get() == ''

    # Only the main login changes admins and roles.
    may_change = main or c.role.name != 'admin'

    role = _e(c.role.name)
    if main:
        options = _options(c.role.name, [(r, r) for r in deposits_orm.ROLES])
        role = (f'<form method="post" action="/commanders/{c.id}/role">'
                f'<select class="auto" name="role" autocomplete="off" aria-label="Role of {name}">'
                f'{options}</select></form>')

    ticked = ' checked' if c.gets_blacklisted else ''
    box = (f'<input type="checkbox" class="auto" name="on" value="1" autocomplete="off" '
           f'aria-label="Blacklisted systems for {name}"{ticked}')
    blacklist = f'{box} disabled>'
    if may_change:
        blacklist = (f'<form method="post" action="/commanders/{c.id}/blacklist">{box}>'
                     f'</form>')

    key = ''
    if may_change and c.active:
        key = (f'<form method="post" action="/commanders/{c.id}/key">'
               f'<button>New key</button></form>')

    added = f'{c.added_time:%Y-%m-%d}' if c.added_time else '-'
    details = _commander_details(c, spotted, now, login, link_end)

    return (f'<tr><td><details class="who"><summary><b>{name}</b>{_badge(c, link_end, now)}'
            f'</summary></details></td><td class="mono">{added}</td><td>{role}</td>'
            f'<td>{blacklist}</td><td>{key}</td></tr>'
            f'<tr class="fold"><td colspan="5">{details}</td></tr>')


def _commander_details(c, spotted, now, login, link_end):
    """What the unfolded name shows: deposits spotted, trial, key link, admin login, buttons."""
    main = _admin.get() == ''
    is_admin = c.role.name == 'admin'
    lines = []
    buttons = []

    if link_end and now <= link_end:
        hours = math.ceil((link_end - now).total_seconds() / 3600)
        lines.append(f'<div class="dim">one-time link valid for {hours} h</div>')

    if deposits_util.on_trial(c, now):
        left = ''
        if c.trial_until != deposits_orm.TRIAL_OPEN:
            days = math.ceil((c.trial_until - now).total_seconds() / 86400)
            left = f' ({days} d left)'

        lines.append(f'<div class="warn">Upload only; team download '
                     f'{deposits_util.trial_end(c.trial_until)}{left}</div>')
        buttons.append(f'<form method="post" action="/commanders/{c.id}/trial">'
                       f'<button class="ghost">Allow download now</button></form>')

    if is_admin:
        lines.append(f'<div class="dim">{_login_state(login, now)}</div>')

    if main and is_admin and c.active:
        buttons.append(f'<form method="post" action="/commanders/{c.id}/invite">'
                       f'<button class="ghost">{"New login link" if login else "Login link"}'
                       f'</button></form>')

    if main or not is_admin:
        if link_end and c.active and KEY_LINK_BASE:
            buttons.append(f'<form method="post" action="/commanders/{c.id}/link">'
                           f'<button class="ghost">New link</button></form>')

        buttons.append(f'<form method="post" action="/commanders/{c.id}/active">'
                       f'<input type="hidden" name="active" value="{0 if c.active else 1}">'
                       f'<button>{"Disable" if c.active else "Enable"}</button></form>')
        buttons.append(_confirm(f'/commanders/{c.id}/delete', 'Delete...', c.name, 'Delete'))

    deposits_link = f'/deposits?commander={urllib.parse.quote(c.name)}'

    return (f'<div class="mono dim">{"active" if c.active else "disabled"} · '
            f'<a href="{deposits_link}">{spotted.get(c.id, 0)} spotted</a></div>'
            f'{"".join(lines)}<div class="acts">{"".join(buttons)}</div>')


def _home_counts(session):
    """(live deposits, deleted ones, newest upload time, bodies with a live deposit, live map
    sets) for the control room."""
    Deposit = deposits_orm.Deposit
    count = sa.func.count(Deposit.id)

    statement = sa.select(count).where(Deposit.deleted_time.is_(None))
    live = session.scalar(statement)

    statement = sa.select(count).where(Deposit.deleted_time.is_not(None))
    deleted = session.scalar(statement)

    statement = sa.select(sa.func.max(Deposit.uploaded_time))
    newest = session.scalar(statement)

    statement = (sa.select(sa.func.count(sa.distinct(Deposit.body_id)))
                 .where(Deposit.deleted_time.is_(None)))
    bodies = session.scalar(statement)

    MapSet = deposits_orm.MapSet
    statement = sa.select(sa.func.count(MapSet.id)).where(MapSet.deleted_time.is_(None))
    maps = session.scalar(statement)

    return live, deleted, newest, bodies, maps


def _spot_edges(span, now):
    """Start of every bar of a SPOT_SPANS range, oldest first, then the end of the newest (UTC).
    The newest bar holds `now`."""
    bars, width, _ = SPOT_SPANS[span]
    if width is None:
        month = now.year * 12 + now.month
        return [datetime.datetime((m - 1) // 12, (m - 1) % 12 + 1, 1)
                for m in range(month - bars + 1, month + 2)]

    hour = now.replace(minute=0, second=0, microsecond=0)
    if width < datetime.timedelta(days=1):
        end = hour + width
    else:
        end = hour.replace(hour=0) + datetime.timedelta(days=1)

    return [end - width * n for n in range(bars, -1, -1)]


def _spot_counts(session, edges):
    """Live deposits per bar, by the time they were marked (None: uploaded)."""
    Deposit = deposits_orm.Deposit
    scouted = sa.func.coalesce(Deposit.marked_time, Deposit.uploaded_time)
    statement = (sa.select(scouted)
                 .where(Deposit.deleted_time.is_(None))
                 .where(scouted >= edges[0])
                 .where(scouted < edges[-1]))

    counts = [0] * (len(edges) - 1)
    for moment in session.scalars(statement):
        counts[bisect.bisect_right(edges, moment) - 1] += 1

    return counts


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
        f'device. New admin: ask the main admin for a login link.</p>'
        f'{getattr(deposits_util.LOCAL, "LOGIN", "")}</main>'), status)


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


def _spots_section(span, edges, counts):
    """Control room: bars of the spots scouted, each with its number, and filter links."""
    width = SPOT_SPANS[span][1]
    names, ticks = [], []
    for start, end in zip(edges, edges[1:]):
        if width is None:
            names.append(f'{start:%Y-%m}')
            ticks.append(f'{start:%Y-%m}')
        elif width < datetime.timedelta(days=1):
            names.append(f'{start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC')
            ticks.append(f'{start:%H:%M}')
        else:
            last = end - datetime.timedelta(days=1)
            names.append(f'{start:%Y-%m-%d}' + (f' to {last:%Y-%m-%d}' if last > start else ''))
            ticks.append(f'{start:%m-%d}')

    # 86 %: the rest is for the number above the highest bar.
    scale = 86 / max(1, *counts)
    every = math.ceil(len(counts) / 12)
    columns = ''
    for n, count in enumerate(counts):
        height = f'{count * scale:.1f}%'
        bar = f'<b style="height:{height}"></b>' if count else ''
        tick = f'<small>{ticks[n]}</small>' if (len(counts) - 1 - n) % every == 0 else ''
        late = ' late' if n >= len(counts) / 2 else ''
        tip = f'{_plural(count, "spot")} · {names[n]}'
        columns += (f'<div class="col{late}" role="img" aria-label="{tip}" data-tip="{tip}">{bar}'
                    f'<span style="bottom:{height}">{count}</span>{tick}</div>')

    links = ''
    for value in SPOT_SPANS:
        here = ' class="on" aria-current="true"' if value == span else ''
        links += f'<a href="/?spots={value}#spots"{here}>{value}</a>'

    many = ' many' if len(counts) > 13 else ''

    return f"""<section id="spots"><div class="bar"><h2>Spots scouted</h2>
<span class="dim"><b id="spots-total">{sum(counts)}</b> in the last {SPOT_SPANS[span][2]},
by the time they were marked (UTC)</span>
<div class="filter" aria-label="Range">{links}</div></div>
<div class="panel chart"><div class="plot{many}">{columns}</div></div></section>"""


def _day(moment, now):
    """Day of `moment` (UTC): Today, Yesterday or the date."""
    days = (now.date() - moment.date()).days

    return {0: 'Today', 1: 'Yesterday'}.get(days, f'{moment:%Y-%m-%d}')


def _rigs_text(rigs):
    """'3 rigs'; from 4 on with the medal as a dot and a word."""
    if not rigs:
        return 'rigs unknown'

    medal = _medal(rigs)
    if not medal:
        return _plural(rigs, 'rig')

    return f'<i class="dot r{min(rigs, 6)}" aria-hidden="true"></i>{rigs} rigs, {medal}'


def _find_card(find, now):
    """Status card of the find of the day; `find` None: no find yet."""
    head = ('<div class="card stat day" id="fod"><span class="label">Find of the day '
            '<span class="fod">FOD</span></span>')
    if find is None:
        return f'{head}<b>-</b><span class="dim">none yet</span></div>'

    worth = f'{deposits_stats.WORTH[find.material]:,}'

    return (f'{head}<b>{_e(find.material)}</b>'
            f'<span class="dim">{_plural(find.rigs, "rig")} × {worth} Cr/t<br>'
            f'<span class="clip">{_e(find.commander or "?")}, {_e(find.body or "?")}</span><br>'
            f'{_day(find.found, now)}</span></div>')


def _latest_section(finds, best, now):
    """Control room: the newest finds; `best`, the find of the day, with its badge."""
    if not finds:
        return ''

    rows = ''
    for find in finds:
        badge = ' <span class="fod">FOD</span>' if best and find.id == best.id else ''
        rows += (f'<li><span><b>{_e(find.commander or "?")}</b> spotted '
                 f'<b>{_e(find.material or "?")}</b>{badge}</span>'
                 f'<span class="dim">{_e(find.body or "?")}</span>'
                 f'<span>{_rigs_text(find.rigs)}</span>'
                 f'<span class="dim">{_day(find.found, now)}</span></li>')

    return ('<section id="latest"><h2>Latest finds</h2>'
            f'<ul class="panel finds">{rows}</ul></section>')


def _age(seconds):
    """'less than an hour', '5 hours', from 48 h on '3 days'."""
    hours = int(seconds // 3600)
    if hours < 1:
        return 'less than an hour'

    return _plural(hours, 'hour') if hours < 48 else _plural(hours // 24, 'day')


def _backup_parts():
    """(banner when the newest backup is missing or late, else ''; panel with the list of the
    backups)."""
    age = deposits_util.backup_age()
    copies = _backups()
    button, advice = '', 'Tell the main admin.'
    if _admin.get() == '':
        advice = 'The server log says why.'
        button = ('<form method="post" action="/backup">'
                  '<button class="ghost">Back up now</button></form>')

    state = f'newest {_age(age)} ago' if age is not None else ''
    alarm = ''
    if age is None:
        alarm = 'There is no backup.'
    elif age > BACKUP_LATE_S:
        alarm = (f'The newest backup is {_age(age)} old; one every '
                 f'{deposits_util.BACKUP_HOURS} h is expected.')

    if alarm:
        state = '<span class="bad">missing</span>'
        alarm = ('<div class="banner alarm" id="backup-alarm" role="alert">'
                 '<span class="lamp" aria-hidden="true"></span>'
                 '<span class="bad">Backup missing</span>'
                 f'<span>{alarm} {advice}</span>{button}</div>')

    rows = ''.join(f'<tr><td class="mono clip">{_e(n)}</td><td class="mono">{b / 1e6:.1f} MB</td>'
                   f'</tr>' for n, b in copies)

    return alarm, (f'<div class="panel stack" id="backups">'
                   f'<p class="dim" style="margin:0">{state}, {len(copies)} kept. The server backs '
                   f'up at start and every {deposits_util.BACKUP_HOURS} h; '
                   f'{deposits_util.BACKUPS_KEPT} are kept. Undo a delete: restore one.</p>'
                   f'{button}<table>{_heads("File", "Size")}{rows}</table></div>')


@app.get('/')
def home(spots: str = '3m'):
    span = spots if spots in SPOT_SPANS else '3m'
    now = _now()
    edges = _spot_edges(span, now)

    with deposits_orm.SessionFactory() as session:
        live, deleted, newest, bodies, maps = _home_counts(session)
        spot_counts = _spot_counts(session, edges)
        commanders, _, _ = _crew(session)
        finds = deposits_stats.latest(session, now)
        best = deposits_stats.find_of_the_day(session, now)

    size_mb = os.path.getsize(deposits_orm.DB_FILEPATH) / 1e6
    lamp, release = _release_line()
    active = sum(1 for c in commanders if c.active)
    alarm, _ = _backup_parts()

    if newest:
        when = (f'<span class="big">{newest:%H:%M}</span>'
                f'<span class="dim">{newest:%Y-%m-%d} UTC</span>')
    else:
        when = '<span class="big">-</span><span class="dim">none yet</span>'

    deposit_counts = (f'<span class="big" id="live">{live}</span>'
                      f'<span class="dim" id="deleted">{deleted} deleted</span>')

    return _page('Control room', f"""{alarm}
<div class="banner"><span class="lamp {lamp}" aria-hidden="true"></span><span>{release}</span>
<span class="mono dim" style="margin-left:auto">version {_e(deposits_update.VERSION)}</span></div>
<div class="cards">
<div class="card stat"><span class="label">Deposits</span>
{deposit_counts}</div>
<div class="card stat" title="Number of bodies we have spots on"><span class="label">Bodies</span>
<span class="big" id="bodies">{bodies}</span></div>
<div class="card stat"><span class="label">PML Maps</span>
<a class="big" id="maps" href="/maps">{maps}</a></div>
<div class="card stat"><span class="label">Commanders</span>
<a class="big" href="/commanders">{active}</a>
<span class="dim">active · {len(commanders) - active} disabled</span></div>
<div class="card stat"><span class="label">Newest upload</span>{when}</div>
<div class="card stat"><span class="label">Database</span>
<span class="big">{size_mb:.1f}<small class="dim"> MB</small></span></div>
{_find_card(best, now)}
</div>
{_latest_section(finds, best, now)}
{_spots_section(span, edges, spot_counts)}""", '/')


@app.get('/backups')
def backups_page():
    alarm, backups = _backup_parts()

    return _page('Backups', f'{alarm}{backups}', '/backups')


def _log_tail():
    """(file name, last LOG_LINES lines newest first) of the newest log file; (None, []) without
    one. Reads at most LOG_TAIL_BYTES from its end."""
    path = deposits_log.newest_file()
    if path is None:
        return None, []

    with open(path, 'rb') as file:
        size = file.seek(0, os.SEEK_END)
        start = max(0, size - LOG_TAIL_BYTES)
        file.seek(start)
        lines = file.read().decode('utf-8', 'replace').splitlines()

    # Started inside a line: drop its end.
    if start:
        lines = lines[1:]

    return os.path.basename(path), lines[-LOG_LINES:][::-1]


@app.get('/log', dependencies=[fastapi.Depends(_main_login)])
def log_page():
    name, lines = _log_tail()
    refresh = ('<form method="get" action="/log" style="margin-left:auto">'
               '<button class="ghost">Refresh</button></form>')

    if name is None:
        folder = os.path.basename(os.path.normpath(deposits_log.LOG_DIR))
        head = f'<span class="dim">No log file in {_e(folder)}/: the log is on the console.</span>'
        text = ''
    else:
        head = (f'<span class="mono">{_e(name)}</span>'
                f'<span class="dim">last {_plural(len(lines), "line")}, newest on top, '
                f'local time</span>')
        text = (f'<div class="panel"><pre class="mono" id="log" style="margin:0;padding:8px 16px;'
                f'white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px">'
                f'{_e(chr(10).join(lines))}</pre></div>')

    return _page('Log', f'<div class="banner">{head}{refresh}</div>{text}', '/log')


def _share_row(spots):
    """Statistics page: one material as a bar, its parts the spots with 1 to 6 and more rigs."""
    parts = ''
    said = []
    for rigs, count in enumerate(spots.rigs):
        if rigs and count:
            text = f'{count} with {RIG_PARTS[rigs - 1]}'
            said.append(text)
            parts += f'<i class="r{rigs}" style="flex:{count}" data-tip="{text}">{count}</i>'

    return (f'<li><span>{_e(spots.material)}</span><b>{sum(spots.rigs[1:])}</b>'
            f'<span class="parts" role="img" aria-label="{", ".join(said)}">{parts}</span></li>')


@app.get('/statistics')
def statistics():
    """Spots found so far: totals, and per material how many have 1 to 6 and more rigs."""
    with deposits_orm.SessionFactory() as session:
        materials, depleted = deposits_stats.by_material(session)

    found = sum(spots.total for spots in materials)
    medals = sum(sum(spots.rigs[min(MEDALS):]) for spots in materials)
    no_rigs = sum(spots.rigs[0] for spots in materials)
    names = {spots.material for spots in materials}
    missing = [name for name in deposits_stats.WORTH if name not in names]
    known = len(deposits_stats.WORTH)

    heads = ((found, 'spots found so far'), (found - depleted, 'not depleted'),
             (medals, f'with {min(MEDALS)} rigs or more'),
             (f'{known - len(missing)} of {known}', 'materials'))
    totals = ''.join(f'<p><b>{number}</b>{text}</p>' for number, text in heads)
    key = ''.join(f'<span><i class="dot r{n}" aria-hidden="true"></i>{text}</span>'
                  for n, text in enumerate(RIG_PARTS, 1))

    rows = ''.join(_share_row(s) for s in materials if sum(s.rigs[1:]) >= BAR_MIN)
    few = ', '.join(f'{_e(s.material)} {sum(s.rigs[1:])}'
                    for s in materials if sum(s.rigs[1:]) < BAR_MIN)
    notes = ''
    if few:
        notes += f'<p class="dim" id="few">Under {BAR_MIN} spots, too few for a bar: {few}.</p>'
    if no_rigs:
        notes += (f'<p class="dim" id="no-rigs">{_plural(no_rigs, "spot")} without a rig count: '
                  f'only in the total.</p>')
    if missing:
        notes += (f'<details class="more" id="missing"><summary>'
                  f'{_plural(len(missing), "material")} not found yet</summary>'
                  f'<p>{", ".join(missing)}</p></details>')

    return _page('Statistics', f"""<section class="panel stats"><div class="heads">{totals}</div>
<div class="rigkey">{key}</div><ul class="share">{rows}</ul>{notes}</section>""", '/statistics')


def _role_filter(commanders, waiting, role):
    """Links All / Admins / Users with their numbers; `role` ('', 'admin', 'user', 'waiting')
    marked. Link not opened (`waiting`: commander ids) only when there are any."""
    links = []
    for value, label in (('', 'All'), ('admin', 'Admins'), ('user', 'Users')):
        count = sum(1 for c in commanders if value in ('', c.role.name))
        here = ' class="on" aria-current="page"' if value == role else ''
        query = f'?role={value}' if value else ''
        links.append(f'<a href="/commanders{query}"{here}>{label} {count}</a>')

    if waiting or role == 'waiting':
        here = ' class="on" aria-current="page"' if role == 'waiting' else ''
        links.append(f'<a href="/commanders?role=waiting"{here}>Link not opened {len(waiting)}</a>')

    return f'<div class="filter" aria-label="Show">{"".join(links)}</div>'


def _invite_box(name='', error=''):
    """The form for a new commander; `name` and `error` after a refused one."""
    trial_options = ''.join(f'<option value="{d}">after {d} days</option>' for d in TRIAL_DAYS)
    button, hint = 'Create one-time link', ''
    if not KEY_LINK_BASE:
        button = 'Add and show key'
        hint = ('<p class="dim">For one-time links instead of keys set TEAM_URL in .env to the '
                'address your commanders enter.</p>')
    if error:
        error = f'<p class="bad">{_e(error)}</p>'

    return f"""
<form method="post" action="/commanders" class="box"><h2>Invite a commander</h2>{error}
<label><b>CMDR name</b>
<input id="new-name" name="name" maxlength="{MAX_NAME}" value="{_e(name)}" required></label>
<fieldset class="choice"><legend>What may they do?</legend>
<label><input type="radio" name="rights" value="full" checked><b>Full member</b>
<span>Uploads their spots and receives the team's spots.</span></label>
<label><input type="radio" name="rights" value="trial"><b>Trial: upload only</b>
<span>Receives the team's spots later. <select name="trial" aria-label="Team's spots">
{trial_options}<option value="open">when I allow it</option></select></span></label></fieldset>
<button class="primary">{button}</button>{hint}</form>"""


def _crew_page(box, role=''):
    """The commanders page with `box` on top of the list."""
    with deposits_orm.SessionFactory() as session:
        commanders, gone, spotted = _crew(session)
        statement = sa.select(deposits_orm.AdminLogin)
        logins = {row.commander_id: row for row in session.scalars(statement)}
        links = deposits_util.unopened_links(session)

    active = sum(1 for c in commanders if c.active)
    waiting = [c.id for c in commanders if c.active and c.id in links]
    now = _now()

    listed = [c for c in commanders
              if role in ('', c.role.name) or (role == 'waiting' and c.id in waiting)]
    rows = ''.join(_commander_row(c, spotted, now, logins.get(c.id), links.get(c.id))
                   for c in listed)
    table = (f'<div class="panel crew"><table>'
             f'{_heads("Name", "Added", "Role", "Blacklist-System", "Key")}{rows}</table></div>'
             f'<script>{CREW_JS}</script>')
    if not rows:
        none = {'admin': 'No admins yet: set a role in the list.',
                'waiting': 'Every link was opened.'}.get(role, 'None yet: invite one above.')
        table = f'<p class="dim">{none}</p>'
    gone_text = f' · {gone} deleted' if gone else ''

    return _page('Commanders', f"""{box}
<p class="dim">{active} active · {len(commanders) - active} disabled{gone_text}</p>
{_role_filter(commanders, waiting, role)}
{table}""", '/commanders')


@app.get('/commanders')
def commanders_page(role: str = ''):
    role = role if role in ('admin', 'user', 'waiting') else ''

    return _crew_page(_invite_box(), role)


def _hand_over(session, commander, note=''):
    """Box with a new one-time link to the access key, at the team server's address; without
    TEAM_URL that is not known: the key itself. The caller commits."""
    name = _e(commander.name)
    another = '<p><a href="/commanders">Invite another</a></p></section>'

    if not KEY_LINK_BASE:
        deposits_util.drop_key_link(session, commander)
        return f"""<section class="box hot"><h2>Access key of {name}</h2>{note}
<p>Send it to them privately; it goes into RhinoSpotter's Settings, Access Key.</p>
{_copy(commander.access_key)}{another}"""

    token = deposits_util.make_key_link(session, commander, _now())

    return f"""<section class="box hot"><h2>Link for {name}</h2>{note}
<p>Send it to them. It opens a page with their access key and the server URL.</p>
{_copy(f'{KEY_LINK_BASE}/key/{token}')}
{_once(commander.name, f' If you open it, it is used up. Valid for {deposits_util.KEY_LINK_H} '
       'hours, shown only now.')}{another}"""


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
def add_commander(name: str = fastapi.Form(''), trial: str = fastapi.Form(''),
                  rights: str = fastapi.Form('')):
    name = name.strip()
    if not _name_ok(name):
        error = f'Name: 1 to {MAX_NAME} characters, no control characters.'
        return _crew_page(_invite_box(name[:MAX_NAME], error))

    # The form sends the trial's date with Full member, too.
    if rights not in ('', 'full', 'trial') or (rights == 'trial' and not trial):
        raise fastapi.HTTPException(400)

    until = None if rights == 'full' else _trial_until(trial)
    note = ''
    if until:
        note = (f'<p class="warn">Upload only for now; team download '
                f'{deposits_util.trial_end(until)}.</p>')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        try:
            commander = deposits_util.add_commander(session, name, trial_until=until)
        except ValueError:
            error = f'{name} exists already.'
            return _crew_page(_invite_box(name, error))

        box = _hand_over(session, commander, note)
        session.commit()

    _log(f'commander {name!r} added{", upload only for now" if until else ""}')

    return _crew_page(box)


def _copy(text):
    """`text` with a copy button."""
    return (f'<p class="key"><code>{_e(text)}</code>'
            f'<button type="button" class="primary copy">Copy</button></p>'
            f'<script>{COPY_JS}</script>')


def _once(who, more=''):
    """Warning above a new one-time link: `who` is to open it, not the admin."""
    return f'<p class="once">One-time link: only {_e(who)} should open it.{more}</p>'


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


@app.post('/commanders/{commander_id}/key')
def ask_new_key(commander_id: int):
    """The question before new_key; shows no key."""
    with deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

    name = _e(commander.name)

    return _page(f'New key for {commander.name}', f"""
<form method="post" action="/commanders/{commander_id}/new-key" class="box">
<input type="hidden" name="old" value="{commander.access_key[:8]}">
<p class="warn">The key {name} has now stops working at once. They upload and receive nothing
until the new one is in their RhinoSpotter.</p>
<button class="danger">Replace the key</button></form>
<p><a href="/commanders">Back to the commanders</a></p>""", '/commanders')


@app.post('/commanders/{commander_id}/blacklist')
def set_blacklisted(commander_id: int, on: int = fastapi.Form(0)):
    """Whether this commander downloads deposits in blacklisted systems, too. Ticked: those get a
    new rev each, a plugin past the old one would never ask for them. Not ticked any more: their
    plugin keeps what it has."""
    count = seen = 0
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

        if on and not commander.gets_blacklisted:
            count, seen = _send_again(session, deposits_util.blacklisted_systems(session))
        commander.gets_blacklisted = bool(on)
        session.commit()

    _log(f'commander {commander.name!r} blacklisted systems '
         f'{f"on, {count} deposits, {seen} seen materials" if on else "off"}')

    return _back('/commanders')


# Same key: nobody has seen it yet.
@app.post('/commanders/{commander_id}/link')
def new_link(commander_id: int):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

        if not commander.active or commander.id not in deposits_util.unopened_links(session):
            error = f'No new link: {commander.name} opened the last one, or is disabled.'
            return _crew_page(f'<p class="bad">{_e(error)}</p>')

        note = '<p class="dim">The link from before no longer works.</p>'
        box = _hand_over(session, commander, note)
        session.commit()

    _log(f'new one-time link to the access key of commander {commander.name!r}')

    return _crew_page(box)


# `old`: start of the key to replace. A double click or a reload of the answer page changes nothing.
@app.post('/commanders/{commander_id}/new-key')
def new_key(commander_id: int, old: str = fastapi.Form(...)):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

        if commander.access_key[:8] != old:
            return _page('No new key made', """
<p>This key was replaced already. The list of commanders has a button for another one.</p>
<p><a href="/commanders">Back to the commanders</a></p>""", '/commanders')

        deposits_util.new_key(session, commander)
        box = _hand_over(session, commander, '<p>The old key no longer works.</p>')
        session.commit()

    how = 'with a one-time link' if KEY_LINK_BASE else 'shown'
    _log(f'new access key for commander {commander.name!r}, {how}')

    return _crew_page(box)


def _key_html(title, inner, status=200):
    """Page behind a key link; guard, which sets HEADERS, runs only on the admin page."""
    response = _html(title, inner, status)
    response.headers.update(HEADERS)

    return response


def _key_link_ended():
    return _key_html('Link not valid', (
        '<main class="panel login"><h1>Link not valid</h1><p>It was opened already, is older '
        f'than {deposits_util.KEY_LINK_H} hours, or there is a newer one. Ask for a new '
        'link.</p></main>'), 404)


@key_pages.get('/key/{token}')
def key_page(token: str):
    with deposits_orm.SessionFactory() as session:
        if deposits_util.key_link(session, token, _now())[0] is None:
            return _key_link_ended()

    # No action: TEAM_URL may have a path in front of /key/.
    return _key_html('Your access key', f"""
<main class="panel login"><h1>Your access key</h1>
<form method="post">
<button class="primary">Show it, once</button></form></main><script>{OPEN_JS}</script>""")


@key_pages.post('/key/{token}')
def use_key_link(request: fastapi.Request, token: str):
    if not _same_origin(request):
        return _text('Refused: form not sent from this page.', 403)

    # A made-up link never waits for, or holds up, an upload (WRITE_LOCK).
    with deposits_orm.SessionFactory() as session:
        if deposits_util.key_link(session, token, _now())[0] is None:
            return _key_link_ended()

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row, commander = deposits_util.key_link(session, token, _now())
        if row is None:
            return _key_link_ended()

        session.delete(row)
        session.commit()

    logger.info(f'access key of commander {commander.name!r} opened by its one-time link '
                f'from {deposits_login.address(request)}')

    return _key_html('Your access key', f"""
<main class="panel login wide"><h1>Access key of {_e(commander.name)}</h1>
<p class="warn">Shown only now: copy it into RhinoSpotter's Settings before you close this page.
Do not pass it on.</p>
<p>Server URL:</p>
{_copy(TEAM_URL)}
<p>Access Key:</p>
{_copy(commander.access_key)}</main>""")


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


def _here_only(request):
    """Whether the admin page is open under an address of this PC: a link made there opens for
    nobody else."""
    return request.url.hostname in ('127.0.0.1', 'localhost', '::1')


def _link(request, path):
    """(whole address of `path` as this admin page is open, HTML warning when that address works
    only on this PC)."""
    here_only = ''
    if _here_only(request):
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
{_once(commander.name)}
<p>Shown only now. Send it to {_e(commander.name)} privately; it works once, for
{deposits_login.INVITE_H} hours. An older link or login of theirs no longer works.</p>
{_copy(address)}
{here_only}
<p><a href="/commanders">Back to the commanders</a></p>""")


# Main login only: each copy pushes the oldest of 14 out, 14 clicks would end every undo.
@app.post('/backup', dependencies=[fastapi.Depends(_main_login)])
def backup_now():
    _log(f'backup {os.path.basename(deposits_util.backup())}')

    return _back('/backups')


def _delete(session, deposits):
    """Mark `deposits` deleted with a new rev each; caller holds WRITE_LOCK and commits."""
    now = _now()
    rev = deposits_util.next_rev(session)

    for deposit in deposits:
        deposit.deleted_time = now
        deposit.rev = rev
        rev += 1


def _medal(rigs):
    """Medal name of a rig count, '' under 4 or unknown."""
    return MEDALS.get(min(rigs or 0, max(MEDALS)), '')


def _best_rigs(session):
    """{(system id, body id, location): most rigs of a deposit not depleted and not deleted}. From
    the whole db: a filter or LIST_MAX does not change a medal."""
    Deposit = deposits_orm.Deposit
    place = (Deposit.system_id, Deposit.body_id, Deposit.location)
    statement = (sa.select(*place, sa.func.max(Deposit.rigs))
                 .where(Deposit.deleted_time.is_(None), Deposit.depleted.is_not(True))
                 .group_by(*place))

    return {(system, body, location): rigs or 0
            for system, body, location, rigs in session.execute(statement)}


def _rigs(rigs):
    """The rig count, in a medal from 4 on."""
    medal = _medal(rigs)

    return f'<span class="medal {medal}" title="{rigs} rigs">{rigs}</span>' if medal else _e(rigs)


def _deposit_row(d, back, place, amount):
    """One table row of the Deposits page; a Delete form unless already deleted. `place`: most
    rigs at its location (_best_rigs). `amount`: with the column Amount."""
    if d.deleted_time:
        action = f'deleted {_e(_when(d.deleted_time))}'
    else:
        action = (f'<form method="post" action="/deposits/{d.id}/delete">'
                  f'<input type="hidden" name="back" value="{_e(back)}">'
                  f'<button class="danger">Delete</button></form>')

    depleted = ''
    if d.depleted:
        since = f'{d.depleted_time:%Y-%m-%d}' if d.depleted_time else 'yes'
        depleted = f'<span class=warn>{since}</span>'
    spotter = d.commander.name if d.commander else ''
    where = ''
    if d.latitude is not None and d.longitude is not None:
        where = f'{d.latitude:.4f}, {d.longitude:.4f}'
    level = f'<td>{_e(d.amount.name if d.amount else "")}</td>' if amount else ''

    return (f'<tr{" class=dim" if d.deleted_time else ""}>'
            f'<td>{_e(d.body.name)}</td><td>{_e(d.material.name)}</td>'
            f'<td class="mono"><b class="{_medal(place)}">{_e(d.location)}</b></td>'
            f'<td class="mono">{_e(d.rigs) if d.depleted or d.deleted_time else _rigs(d.rigs)}</td>'
            f'{level}<td class="mono">{where}</td><td>{_e(spotter)}</td>'
            f'<td class="mono">{_e(_when(d.uploaded_time))}</td><td>{depleted}</td>'
            f'<td>{action}</td></tr>')


# Widths in px, the same in every system's table: body (29 characters), material, location, rigs,
# amount (a filtered list only), lat/lon, spotter (16 characters), uploaded, depleted; the last
# column takes the rest. Longer names wrap.
SPOT_WIDTHS = (196, 140, 38, 42, 64, 158, 138, 165, 82)


def _spot_columns(amount):
    """<colgroup> of SPOT_WIDTHS, without the amount's unless `amount`."""
    widths = SPOT_WIDTHS if amount else SPOT_WIDTHS[:4] + SPOT_WIDTHS[5:]
    cols = ''.join(f'<col style="width:{width}px">' for width in widths)

    return f'<colgroup>{cols}<col></colgroup>'


def _system_block(name, deposits, back, open_all, best, hidden, amount):
    """A folded system on the Deposits page: medal of its best spot (`best`: _best_rigs),
    count, first 4 materials, table of its deposits. `hidden`: ids of blacklisted systems.
    `amount`: with the column Amount."""
    deposits.sort(key=lambda d: (d.body.name, d.location or 0, d.material.name))

    gone = sum(1 for d in deposits if d.deleted_time)
    materials = sorted({d.material.name for d in deposits if not d.deleted_time})

    summary = _plural(len(deposits) - gone, 'deposit')
    if gone:
        summary += f' · {gone} deleted'
    summary += ''.join(f' · {_e(m)}' for m in materials[:4])
    if len(materials) > 4:
        summary += ' · ...'

    heads = ['Body', 'Material', 'Loc', 'Rigs', 'Lat, Lon', 'Spotted by', 'Uploaded', 'Depleted',
             '']
    if amount:
        heads.insert(4, 'Amount')
    header = _spot_columns(amount) + _heads(*heads)
    rows = ''.join(_deposit_row(d, back, best.get((d.system_id, d.body_id, d.location), 0), amount)
                   for d in deposits)

    ids = {d.system_id for d in deposits}
    most = max((rigs for place, rigs in best.items() if place[0] in ids), default=0)
    medal = _rigs(most) if _medal(most) else ''
    badge = '<span class="badge off">BLACKLISTED</span>' if ids & hidden else ''

    return (f'<details class="sys"{" open" if open_all else ""}>'
            f'<summary><b>{_e(name)}</b>{medal}'
            f'<span class="mono dim">{summary}</span>{badge}</summary>'
            f'<div class="scroll"><table class="spots">{header}{rows}</table></div></details>')


def _find_statement(q, commander, state, since, medal, limit):
    """Deposits matching `q` (system, body or material name), spotter `commander` and `state`
    ('active', 'depleted': without deleted ones; 'deleted'; '': all), from the day `since` on (date
    or None: of the Depleted mark, the delete, else the upload), newest upload first,
    at most `limit`. `medal`: a name of MEDALS, or ''."""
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

    day = Deposit.uploaded_time
    if state == 'active':
        statement = statement.where(Deposit.deleted_time.is_(None), Deposit.depleted.is_not(True))
    elif state == 'depleted':
        statement = statement.where(Deposit.deleted_time.is_(None), Deposit.depleted.is_(True))
        day = sa.func.coalesce(Deposit.depleted_time, Deposit.marked_time)
    elif state == 'deleted':
        statement = statement.where(Deposit.deleted_time.is_not(None))
        day = Deposit.deleted_time

    if medal == MEDALS[max(MEDALS)]:
        statement = statement.where(Deposit.rigs >= max(MEDALS))
    elif medal:
        rigs = next(count for count, name in MEDALS.items() if name == medal)
        statement = statement.where(Deposit.rigs == rigs)

    if since:
        statement = statement.where(day >= datetime.datetime.combine(since, datetime.time()))

    relations = (Deposit.system, Deposit.body, Deposit.material, Deposit.commander, Deposit.amount)
    load = [sqlalchemy.orm.selectinload(r) for r in relations]

    return statement.options(*load).order_by(Deposit.uploaded_time.desc()).limit(limit)


def _options(chosen, choices):
    """<option>s of (value, label), `chosen` selected."""
    return ''.join(f'<option value="{value}"{" selected" if value == chosen else ""}>'
                   f'{label}</option>' for value, label in choices)


@app.get('/robots.txt')
def robots():
    """No crawler anywhere: deposits_util.ROBOTS and ROBOTS of deposits_util.LOCAL. Open without
    a login (guard)."""
    body = deposits_util.ROBOTS + getattr(deposits_util.LOCAL, 'ROBOTS', '')

    return _text(body, 200)


@app.get('/deposits')
def find(q: str = '', commander: str = '', state: str = '', since: str = '',
         medal: str = ''):
    state = state if state in ('active', 'depleted', 'deleted') else ''
    medal = medal if medal in MEDALS.values() else ''
    try:
        since = datetime.date.fromisoformat(since)
    except ValueError:
        since = None

    # Filtered: every match, with the amount. Else the NEWEST uploads only.
    filtered = bool(q or commander or state or since or medal)
    limit = LIST_MAX if filtered else NEWEST

    with deposits_orm.SessionFactory() as session:
        statement = _find_statement(q, commander, state, since, medal, limit)
        rows = session.scalars(statement).all()
        best = _best_rigs(session)
        hidden = deposits_util.blacklisted_systems(session)

        owner = None
        if commander:
            owner = deposits_util.lookup(session, deposits_orm.Commander, commander)

    back = '/deposits?' + urllib.parse.urlencode({'q': q, 'commander': commander,
                                                  'state': state, 'since': since or '',
                                                  'medal': medal})

    systems = {}
    for d in rows:
        systems.setdefault(d.system.name if d.system else '(no system)', []).append(d)

    open_all = bool(q or commander or since or medal or state in ('depleted', 'deleted'))
    lines = ''.join(_system_block(name, systems[name], back, open_all, best, hidden, filtered)
                    for name in sorted(systems, key=str.lower))
    lines = lines or '<p class="dim" style="padding:12px 16px">Nothing found.</p>'

    capped = ''
    if filtered and len(rows) == LIST_MAX:
        capped = f'<p class="bad">Only the newest {LIST_MAX} shown: narrow the search.</p>'

    # Deletes every deposit of theirs: not offered beside a filtered list.
    bulk = ''
    if owner is not None and not (state or since or medal):
        bulk = _confirm(f'/commanders/{owner.id}/delete-deposits',
                        f'Delete every deposit {_e(owner.name)} spotted...',
                        owner.name, 'Delete all')

    counts = f'{_plural(len(systems), "system")}, {_plural(len(rows), "deposit")}'
    if not filtered:
        counts = (f'The newest {_plural(len(rows), "upload")}: {counts}; '
                  f'a search shows all, with the amount')
    states = _options(state, (('', 'All'), ('active', 'Active'), ('depleted', 'Depleted'),
                              ('deleted', 'Deleted')))
    medals = _options(medal, (('', 'Any rigs'), ('gold', 'Gold (6+ rigs)'),
                              ('silver', 'Silver (5 rigs)'), ('bronze', 'Bronze (4 rigs)')))

    return _page('Deposits', f"""
<form method="get" action="/deposits" class="acts">
<label for="q" class="dim">System, body or material</label>
<input id="q" name="q" value="{_e(q)}"><label for="by" class="dim">Spotted by</label>
<input id="by" name="commander" value="{_e(commander)}">
<select name="state" aria-label="State">{states}</select>
<select name="medal" aria-label="Medal">{medals}</select>
<label for="since" class="dim" title="Upload day; with Depleted or Deleted: that day">From</label>
<input id="since" name="since" type="date" value="{since or ''}">
<button class="primary">Find</button></form>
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


def _send_again(session, systems):
    """A new rev for every deposit in `systems` (ids), and a new seen rev for every live seen row
    there, so that plugins past the old one download them. Returns (deposits, seen rows). The
    caller holds WRITE_LOCK and commits."""
    Deposit = deposits_orm.Deposit

    # Deleted ones first, as dedupe: the plugin's bookmark follows the last one it gets.
    statement = (sa.select(Deposit).where(Deposit.system_id.in_(systems))
                 .order_by(Deposit.deleted_time.is_(None), Deposit.id))
    rows = session.scalars(statement).all()
    for rev, deposit in enumerate(rows, deposits_util.next_rev(session)):
        deposit.rev = rev

    # Deleted seen rows stay: a plugin that never got the row needs no deletion of it.
    Seen = deposits_orm.Seen
    statement = (sa.select(Seen).where(Seen.system_id.in_(systems), Seen.deleted_time.is_(None))
                 .order_by(Seen.id))
    seen = session.scalars(statement).all()
    for rev, row in enumerate(seen, deposits_util.top_seen_rev(session) + 1):
        row.rev = rev

    # Live map sets too (2.6.0), on their own counter; not counted in the return.
    MapSet = deposits_orm.MapSet
    statement = (sa.select(MapSet)
                 .where(MapSet.system_id.in_(systems), MapSet.deleted_time.is_(None))
                 .order_by(MapSet.id))
    for rev, row in enumerate(session.scalars(statement).all(),
                              deposits_util.top_map_rev(session) + 1):
        row.rev = rev

    return len(rows), len(seen)


def _blacklist_row(session, entry):
    """One table row of the Blacklist page: what the entry hides, and its Remove form."""
    Deposit, System = deposits_orm.Deposit, deposits_orm.System
    systems = deposits_util.blacklisted_systems(session, entry.id)

    statement = sa.select(System.name).where(System.id.in_(systems)).order_by(System.id)
    known = session.scalars(statement).first()

    statement = (sa.select(sa.func.count(Deposit.id))
                 .where(Deposit.system_id.in_(systems), Deposit.deleted_time.is_(None)))
    count = session.scalar(statement)

    name = _e(entry.name) if entry.name else f'<span class="dim">{_e(known)}</span>'
    spots = '<span class="dim">none yet</span>'
    if count:
        link = '/deposits?' + urllib.parse.urlencode({'q': known})
        spots = f'<a href="{_e(link)}">{_plural(count, "deposit")}</a>'

    return (f'<tr><td>{name}</td><td class="mono">{_e(entry.address)}</td><td>{spots}</td>'
            f'<td class="mono">{_e(_when(entry.added_time))}</td>'
            f'<td><details class="del"><summary>Remove...</summary>'
            f'<form method="post" action="/blacklist/{entry.id}/remove">'
            f'<p>Every player gets its deposits ({count}) with their next download.</p>'
            f'<button class="danger">Remove and share</button></form></details></td></tr>')


def _blacklist_page(name='', address='', error=''):
    """The list and the form on top of it, filled with `name` and `address` after an `error`."""
    Blacklist = deposits_orm.Blacklist
    statement = sa.select(Blacklist).order_by(sa.func.lower(Blacklist.name), Blacklist.address)

    with deposits_orm.SessionFactory() as session:
        rows = ''.join(_blacklist_row(session, entry) for entry in session.scalars(statement))

    table = '<p class="dim" style="padding:12px 16px">No system on the list.</p>'
    if rows:
        table = ('<div class="scroll" style="padding:8px 16px"><table>'
                 f'{_heads("System", "System address", "Hidden", "Added", "")}'
                 f'{rows}</table></div>')
    problem = f'<p class="bad">{_e(error)}</p>' if error else ''

    return _page('Blacklist', f"""
<form method="post" action="/blacklist" class="acts">
<label for="name" class="dim">System name</label>
<input id="name" name="name" maxlength="{MAX_NAME}" value="{_e(name)}">
<label for="address" class="dim">and/or system address</label>
<input id="address" name="address" inputmode="numeric" maxlength="19" value="{_e(address)}">
<button class="primary">Add</button></form>{problem}
<p class="dim">Only commanders with <a href="/commanders">Blacklist-System</a> ticked get
deposits in these systems; uploads are kept. Who already downloaded one keeps it.</p>
<div class="panel">{table}</div>""", '/blacklist')


def _map_row(row, back):
    """One table row of the Maps page; a Delete form unless already deleted."""
    if row.deleted_time:
        action = f'deleted {_e(_when(row.deleted_time))}'
    else:
        action = (f'<form method="post" action="/maps/{row.id}/delete">'
                  f'<input type="hidden" name="back" value="{_e(back)}">'
                  f'<button class="danger">Delete</button></form>')

    points = len(json.loads(row.points))

    return (f'<tr{" class=dim" if row.deleted_time else ""}>'
            f'<td>{_e(_name_of(row.body))}</td><td>{_e(_name_of(row.commander))}</td>'
            f'<td class="mono">{points}</td>'
            f'<td class="mono">{_e(_when(row.saved_time))}</td>'
            f'<td class="mono">{_e(_when(row.uploaded_time))}</td><td>{action}</td></tr>')


def _name_of(row):
    return row.name if row is not None else ''


def _map_block(name, rows, back, open_all):
    """A folded system on the Maps page: count of live sets and drive points, their table."""
    rows.sort(key=lambda r: (_name_of(r.body), _name_of(r.commander)))
    live = [r for r in rows if r.deleted_time is None]
    summary = (f'{_plural(len(live), "map")} · '
               f'{_plural(sum(len(json.loads(r.points)) for r in live), "point")}')
    if len(rows) > len(live):
        summary += f' · {len(rows) - len(live)} deleted'
    header = _heads('Body', 'Shared by', 'Points', 'Saved', 'Uploaded', '')
    lines = ''.join(_map_row(r, back) for r in rows)

    return (f'<details class="sys"{" open" if open_all else ""}>'
            f'<summary><b>{_e(name)}</b><span class="mono dim">{summary}</span></summary>'
            f'<div class="scroll"><table class="spots">{header}{lines}</table></div></details>')


def _maps_statement(q, commander, limit):
    """Map sets whose system or body name holds `q`, shared by `commander` (name part), newest
    upload first, at most `limit`."""
    MapSet, Body = deposits_orm.MapSet, deposits_orm.Body
    statement = (sa.select(MapSet).join(MapSet.body).outerjoin(MapSet.system)
                 .outerjoin(MapSet.commander).order_by(MapSet.uploaded_time.desc())
                 .limit(limit))
    if q:
        like = f'%{q}%'
        statement = statement.where(sa.or_(Body.name.ilike(like),
                                           deposits_orm.System.name.ilike(like)))
    if commander:
        statement = statement.where(deposits_orm.Commander.name.ilike(f'%{commander}%'))

    return statement


@app.get('/maps')
def maps_page(q: str = '', commander: str = ''):
    with deposits_orm.SessionFactory() as session:
        limit = LIST_MAX if q or commander else NEWEST
        statement = _maps_statement(q, commander, limit)
        rows = session.scalars(statement).all()
        systems = {}
        for row in rows:
            systems.setdefault(_name_of(row.system) or '(no system)', []).append(row)
        back = '/maps?' + urllib.parse.urlencode({'q': q, 'commander': commander})
        blocks = ''.join(_map_block(name, systems[name], back, bool(q or commander))
                         for name in sorted(systems, key=str.lower))

    blocks = blocks or '<p class="dim" style="padding:12px 16px">Nothing found.</p>'
    capped = ''
    if len(rows) == limit == NEWEST:
        capped = (f'<p class="dim" id="capped">The newest {NEWEST} shown: search by system, '
                  f'body or commander for the rest.</p>')
    elif len(rows) == limit:
        capped = f'<p class="bad">Only the newest {LIST_MAX} shown: narrow the search.</p>'

    return _page('Maps', f"""
<form method="get" action="/maps" class="acts">
<label for="q" class="dim">System or body</label><input id="q" name="q" value="{_e(q)}">
<label for="by" class="dim">Shared by</label>
<input id="by" name="commander" value="{_e(commander)}"><button class="primary">Find</button>
</form>
<p class="dim">{_plural(len(systems), "system")}, {_plural(len(rows), "map")}: the driven ground
each commander shares per body (plugin 9.0.0). A deleted map leaves every teammate's next download
and a resend from that commander does not bring it back. Undo: restore a backup.</p>{capped}
<div class="panel">{blocks}</div>""", '/maps')


@app.post('/maps/{map_id}/delete')
def delete_map(map_id: int, back: str = fastapi.Form('/maps')):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.get(deposits_orm.MapSet, map_id)
        if row is None:
            raise fastapi.HTTPException(404)

        if row.deleted_time is None:
            row.deleted_time = _now()
            row.points = row.centres = '[]'
            row.rev = deposits_util.top_map_rev(session) + 1
            session.commit()
            _log(f'map {map_id} deleted')

    return _back(back if back.startswith('/maps') else '/maps')


@app.get('/blacklist')
def blacklist():
    return _blacklist_page()


@app.post('/blacklist')
def blacklist_add(name: str = fastapi.Form(''), address: str = fastapi.Form('')):
    name, address = name.strip(), address.strip()
    Blacklist = deposits_orm.Blacklist

    if not name and not address:
        return _blacklist_page(error='Enter a system name, a system address, or both.')

    if name and not _name_ok(name):
        error = f'System name: 1 to {MAX_NAME} characters, no control characters.'
        return _blacklist_page(name[:MAX_NAME], address, error)

    digits = address.isascii() and address.isdigit()
    if address and not (digits and len(address) <= 19 and int(address) <= MAX_ADDRESS):
        return _blacklist_page(name, address, 'System address: the number from the journal.')

    number = int(address) if address else None
    statement = sa.select(Blacklist.id).where(
        sa.func.lower(Blacklist.name).is_not_distinct_from(sa.func.lower(name or None)),
        Blacklist.address.is_not_distinct_from(number))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if session.scalars(statement).first() is not None:
            return _blacklist_page(name, address, 'Already on the list.')

        session.add(Blacklist(name=name or None, address=number, added_time=_now()))
        session.commit()

    _log(f'blacklist: {name!r}, address {number} added')

    return _back('/blacklist')


@app.post('/blacklist/{entry_id}/remove')
def blacklist_remove(entry_id: int):
    """Off the list; deposits no other entry hides get a new rev each: the team downloads them."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        entry = session.get(deposits_orm.Blacklist, entry_id)
        if entry is None:
            return _back('/blacklist')

        before = deposits_util.blacklisted_systems(session)
        session.delete(entry)
        session.flush()
        shared = before - deposits_util.blacklisted_systems(session)

        count, seen = _send_again(session, shared)
        session.commit()

    _log(f'blacklist: {entry.name!r}, address {entry.address} removed, '
         f'{count} deposits, {seen} seen materials shared again')

    return _back('/blacklist')
