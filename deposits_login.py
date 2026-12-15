"""Login of the admin UI: password, authenticator code (TOTP, RFC 6238), sessions, guess limits.

Main login: ADMIN_PASSWORD and ADMIN_TOTP in .env. Further admins: commanders with role admin,
each with a password and authenticator key of their own (table admin_login), set up through a
one-time link.
Sessions and wrong logins are kept in memory: a restart logs everyone out.
ADMIN_PROXY names the https proxy whose X-Forwarded-For / X-Forwarded-Proto are believed; without
it a request that came through a proxy is refused.
"""
import base64
import binascii
import collections
import datetime
import hashlib
import hmac
import ipaddress
import logging
import secrets
import struct
import threading
import time
import urllib.parse

import sqlalchemy as sa

import deposits_config
import deposits_orm
import deposits_util

PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')
TOTP_KEY = deposits_config.get('ADMIN_TOTP', '').replace(' ', '').upper()
PROXY = deposits_config.get('ADMIN_PROXY', '').replace(' ', '')

# Characters.
MIN_PASSWORD = 12
MAX_PASSWORD = 200

# A one-time link works this long.
INVITE_H = 24

# 16 MB and about 50 ms a try.
SCRYPT = {'n': 2 ** 14, 'r': 8, 'p': 1}

# salt:hash no password has: an unknown name costs one scrypt, as a known one.
NOBODY = f'{"00" * 16}:{"00" * 64}'

# Bytes of the authenticator key; RFC 4226 asks for 16 or more.
TOTP_BYTES = 20
MIN_TOTP_BYTES = 16
TOTP_STEP_S = 30

# Wrong logins within FAIL_WINDOW_S: per address, and of all addresses together; then 429.
FAILS_ALLOWED = 10
FAILS_TOTAL = 100
FAIL_WINDOW_S = 600

# A login lasts this long.
SESSION_S = 12 * 3600

COOKIE = 'rs_admin'
FORWARDED = ('x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host', 'forwarded')

logger = logging.getLogger('deposits_server')

_lock = threading.Lock()

# (monotonic time, address) of wrong logins, oldest first; at most FAILS_TOTAL + FAILS_ALLOWED.
_fails = collections.deque()

# sha256 of the session token -> (start, commander id, authenticator key); start monotonic,
# id None: main login.
_sessions = {}

# Authenticator key -> 30 s step of its last accepted code: a code logs in once.
_used_steps = {}

# Reasons of proxy_error already in the log; each once per start.
_told = set()


def _totp_bytes(text):
    """A base32 key as bytes. Raises ValueError when it is not base32 or too short."""
    try:
        key = base64.b32decode(text + '=' * (-len(text) % 8))
    except binascii.Error as exc:
        raise ValueError('not a base32 key') from exc

    if len(key) < MIN_TOTP_BYTES:
        raise ValueError(f'under {MIN_TOTP_BYTES} bytes')

    return key


def settings_error():
    """What keeps the admin UI off, naming the key in .env; '' when the settings are fine.
    Details: docs/code.md#deposits_login
    """
    if len(PASSWORD) < MIN_PASSWORD:
        return f'ADMIN_PASSWORD in .env needs {MIN_PASSWORD} characters or more'

    if TOTP_KEY:
        try:
            _totp_bytes(TOTP_KEY)
        except ValueError as exc:
            return f'ADMIN_TOTP in .env: {exc}; make one with "deposits_cli.py totp"'

    if not PROXY:
        return ''

    for part in PROXY.split(','):
        try:
            network = ipaddress.ip_network(part)
        except ValueError:
            return f'ADMIN_PROXY={PROXY}: not an address or a list of addresses'

        if network.prefixlen == 0:
            return f'ADMIN_PROXY={PROXY}: trusts every address'

    if not TOTP_KEY:
        return 'ADMIN_PROXY needs ADMIN_TOTP; make one with "deposits_cli.py totp"'

    return ''


def totp_uri(key, name):
    """otpauth:// address of `key` for an authenticator app, listed there as `name`."""
    return f'otpauth://totp/{urllib.parse.quote(name, safe="")}?secret={key}&issuer=RhinoSpotter'


def new_totp():
    """New base32 key."""
    return base64.b32encode(secrets.token_bytes(TOTP_BYTES)).decode('ascii')


def _code_step(text, code):
    """The 30 s step `code` of key `text` belongs to (now, one before or after), None when
    wrong or used."""
    code = code.replace(' ', '')
    key = _totp_bytes(text)
    used = _used_steps.get(text, 0)
    now = int(time.time()) // TOTP_STEP_S

    for step in (now - 1, now, now + 1):
        digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
        offset = digest[-1] & 15
        number = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7fffffff
        right = f'{number % 1_000_000:06d}'

        if step > used and secrets.compare_digest(code.encode(), right.encode()):
            return step

    return None


def _loopback(request):
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except (AttributeError, ValueError):
        return False


def address(request):
    """The visitor's address for the guess limit and the log: IPv4, or the /64 of an IPv6
    address (one connection has a whole /64); '?' when unknown."""
    try:
        ip = ipaddress.ip_address(request.client.host)
    except (AttributeError, ValueError):
        return '?'

    if ip.version == 4:
        return str(ip)

    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)

    return str(ipaddress.ip_network((ip, 64), strict=False))


def proxy_error(request):
    """Why a request is refused for how it came here, '' when it may go on; logged once each.
    Details: docs/code.md#deposits_login
    """
    error = _proxy_error(request)
    if error and error not in _told:
        _told.add(error)
        logger.warning(f'admin: request from {address(request)} refused: {error}')

    return error


def _proxy_error(request):
    forwarded = [name for name in FORWARDED if name in request.headers]

    if not PROXY:
        return 'Came through a proxy: set ADMIN_PROXY in .env, see README.md.' if forwarded else ''

    if forwarded and 'x-forwarded-for' not in forwarded:
        return 'The proxy does not send X-Forwarded-For, see README.md.'

    # An SSH tunnel is plain http from this machine, without proxy headers.
    if request.url.scheme != 'https' and (forwarded or not _loopback(request)):
        return 'Only over https.'

    return ''


def _forget_old(now):
    """Drop wrong logins and sessions past their time; caller holds _lock."""
    while _fails and now - _fails[0][0] > FAIL_WINDOW_S:
        _fails.popleft()

    for key, (start, _, _) in list(_sessions.items()):
        if now - start > SESSION_S:
            del _sessions[key]


def _sha(text):
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass'))


def _now():
    """Naive UTC, as the server stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def hash_password(password, salt=None):
    """'salt:hash', hex, scrypt."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8', 'surrogatepass'), salt=salt, **SCRYPT)

    return f'{salt.hex()}:{digest.hex()}'


def _is_admin(commander):
    return commander.active and commander.deleted_time is None and commander.role.name == 'admin'


def _live(login):
    """Whether an admin_login row lets its commander in."""
    return login is not None and login.password is not None and _is_admin(login.commander)


def has_named():
    """Whether any commander has an admin login, so the login page asks for a name."""
    statement = sa.select(deposits_orm.AdminLogin.commander_id).limit(1)
    with deposits_orm.SessionFactory() as session:
        return session.scalar(statement) is not None


def _named(name):
    """The live admin_login row of commander `name`, or None."""
    statement = (sa.select(deposits_orm.AdminLogin)
                 .join(deposits_orm.AdminLogin.commander)
                 .where(deposits_orm.Commander.name == name))
    with deposits_orm.SessionFactory() as session:
        login = session.scalars(statement).one_or_none()

    return login if _live(login) else None


def _password_ok(login, name, password):
    """`password` is the main one (`name` empty), or that of the row `login`."""
    if not name:
        return secrets.compare_digest(password.encode('utf-8', 'surrogatepass'), PASSWORD.encode())

    stored = login.password if login else NOBODY
    given = hash_password(password[:MAX_PASSWORD + 1], bytes.fromhex(stored.split(':')[0]))

    return secrets.compare_digest(given, stored) and login is not None


def _open(now, commander_id, key):
    """New session, its token; caller holds _lock."""
    token = secrets.token_urlsafe(32)
    _sessions[_sha(token).digest()] = (now, commander_id, key)

    return token


def log_in(request, name, password, code):
    """(session token, '', 303) or (None, message for the login page, HTTP status). `name`:
    commander with an admin login, '' for the main login.
    Details: docs/code.md#deposits_login
    """
    visitor = address(request)
    now = time.monotonic()
    name = name.strip()
    login = _named(name) if name else None

    # An unknown name is checked against a key nobody has.
    key = (login.totp_key if login else new_totp()) if name else TOTP_KEY

    with _lock:
        _forget_old(now)
        wrong = sum(1 for _, who in _fails if who == visitor)

        # The SSH tunnel stays open while strangers use up the limit for all addresses.
        full = len(_fails) >= FAILS_TOTAL and not _loopback(request)
        if wrong >= FAILS_ALLOWED or full:
            return None, 'Too many wrong logins: wait 10 minutes.', 429

        step = _code_step(key, code) if key else 0

        # scrypt under _lock: several at once take 16 MB each.
        if not _password_ok(login, name, password) or step is None:
            _fails.append((now, visitor))
            logger.warning(f'admin: wrong login from {visitor}, {wrong + 1} in 10 min')
            if wrong + 1 == FAILS_ALLOWED:
                logger.warning(f'admin: logins from {visitor} refused for 10 min')
            if len(_fails) == FAILS_TOTAL:
                logger.warning(f'admin: {FAILS_TOTAL} wrong logins in 10 min, new logins refused')
            return None, 'Wrong password or code.' if key else 'Wrong password.', 401

        _used_steps[key] = step
        token = _open(now, login.commander_id if login else None, key)

    logger.info(f'admin{f" {name!r}" if name else ""}: login from {visitor}')

    return token, '', 303


def logged_in(request):
    """Who sends the request: '' main login, a commander's name, None without a live session.
    Asks the db each time: disable (also by deposits_cli.py), delete, make user and a new link
    end a session at its next request. Enabled again before one: it lives on."""
    key = _sha(request.cookies.get(COOKIE, '')).digest()

    with _lock:
        _forget_old(time.monotonic())
        session = _sessions.get(key)
        if session is None:
            return None

        _, commander_id, totp_key = session

    if commander_id is None:
        return ''

    with deposits_orm.SessionFactory() as db:
        login = db.get(deposits_orm.AdminLogin, commander_id)

    if _live(login) and login.totp_key == totp_key:
        return login.commander.name

    with _lock:
        _sessions.pop(key, None)

    return None


def invite(session, commander):
    """Token of a new one-time link for `commander`; their old login and link end. Caller holds
    WRITE_LOCK and commits."""
    token = secrets.token_urlsafe(32)
    session.merge(deposits_orm.AdminLogin(
        commander_id=commander.id, password=None, totp_key=new_totp(),
        invite=_sha(token).hexdigest(),
        invite_until=_now() + datetime.timedelta(hours=INVITE_H)))

    return token


def invited(session, token):
    """The admin_login row a link's `token` opens, None when used, too old, replaced, or the
    commander is no active admin."""
    AdminLogin = deposits_orm.AdminLogin
    statement = sa.select(AdminLogin).where(AdminLogin.invite == _sha(token).hexdigest())
    login = session.scalars(statement).one_or_none()

    if login is None or login.invite_until < _now() or not _is_admin(login.commander):
        return None

    return login


def accept(request, token, password, repeat, code):
    """Set the password of an invited admin and log them in: (session token, ''), or (None, what
    to correct). (None, '') when the link is not valid. The link is used up only by success."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        login = invited(session, token)
        if login is None:
            return None, ''

        if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
            return None, f'Password: {MIN_PASSWORD} to {MAX_PASSWORD} characters.'

        if password != repeat:
            return None, 'The two passwords differ.'

        with _lock:
            step = _code_step(login.totp_key, code)
        if step is None:
            return None, 'Wrong code: scan the QR code and type the 6 digits the app shows now.'

        login.password = hash_password(password)
        login.invite = None
        login.invite_until = None
        session.commit()

    with _lock:
        _used_steps[login.totp_key] = step
        opened = _open(time.monotonic(), login.commander_id, login.totp_key)

    logger.info(f'admin {login.commander.name!r}: one-time link used from {address(request)}')

    return opened, ''


def log_out(request):
    """End the session of this request."""
    key = _sha(request.cookies.get(COOKIE, '')).digest()

    with _lock:
        _sessions.pop(key, None)

    logger.info(f'admin: logout from {address(request)}')
