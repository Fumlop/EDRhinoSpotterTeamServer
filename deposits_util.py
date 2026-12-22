"""
Lookups, deposit matching and the rev counter for deposits_server. Every function takes the
caller's session; nothing is cached between sessions.
"""

# Python std lib
import base64
import contextlib
import hashlib
import hmac
import importlib.util
import json
import datetime
import math
import os
import secrets
import sqlite3
import sys
import threading
import time

import sqlalchemy as sa

import deposits_config
import deposits_orm

# Same body + material within this distance is the same deposit. m; the plugin's bookmark radius
# (rs_core/cards.SAME_SPOT_M) is 100 m up to 8.2.2.
MATCH_DISTANCE_M = 120.0

# Without a planet radius on either side: same deposit only at the same lat/lon
# to this many decimals (the plugin sends 6).
MATCH_DECIMALS = 4


# Serialises writes (uploads, admin UI): next_rev() reads max(rev),
# two writers must not both get the same one.
WRITE_LOCK = threading.Lock()

# /robots.txt of both apps (2.4.2): no crawler on any path.
ROBOTS = 'User-agent: *\nDisallow: /\n'

# This server's own additions, kept outside the repo (2.4.2): deposits_local.py in LOCAL_DIR,
# default local/ beside the db. Optional names in it: router (both apps), OPEN (admin paths
# without a login), headers(path) (on those), ROBOTS and LOGIN (text added to robots.txt and
# the login page). Loaded at the end of this module; it may import the others, and use them
# inside its functions. An error in it stops both apps and the CLI.
LOCAL_DIR = deposits_config.get(
    'LOCAL_DIR', os.path.join(os.path.dirname(os.path.abspath(deposits_orm.DB_FILEPATH)), 'local'))


def _local():
    """deposits_local from LOCAL_DIR, None without one."""
    path = os.path.join(LOCAL_DIR, 'deposits_local.py')
    if not os.path.isfile(path):
        return None

    spec = importlib.util.spec_from_file_location('deposits_local', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules['deposits_local'] = module
    spec.loader.exec_module(module)

    return module

# Newest copies kept in backups/ beside the db; 14 d at one a day.
BACKUPS_KEPT = deposits_config.get('BACKUPS_KEPT', 14)

# Time between two copies, h.
BACKUP_HOURS = deposits_config.get('BACKUP_HOURS', 24)


### FUNCTIONS ###

def _copies():
    """Paths of the db's copies in backups/ beside it, oldest first; [] without the folder."""
    source = os.path.abspath(deposits_orm.DB_FILEPATH)
    folder = os.path.join(os.path.dirname(source), 'backups')
    stem = os.path.splitext(os.path.basename(source))[0]
    if not os.path.isdir(folder):
        return []

    names = sorted(n for n in os.listdir(folder) if n.startswith(stem + '-') and n.endswith('.db'))

    return [os.path.join(folder, name) for name in names]


def backup_age():
    """Seconds since the newest copy was written (file time), below 0 when that lies in the
    future; None without a copy."""
    copies = _copies()
    if not copies:
        return None

    return time.time() - os.path.getmtime(copies[-1])


def backup(keep=BACKUPS_KEPT):
    """Copy the db into backups/ beside it with the sqlite3 backup API (consistent while the
    server writes); the newest `keep` copies stay. Returns the copy's path.
    Details: docs/code.md#deposits_util
    """
    source = deposits_orm.DB_FILEPATH
    folder = os.path.join(os.path.dirname(os.path.abspath(source)), 'backups')
    stem = os.path.splitext(os.path.basename(source))[0]

    # Copies hold every access key; mode ignored on Windows.
    os.makedirs(folder, mode=0o700, exist_ok=True)

    # UTC: sorts by time across DST.
    stamp = f'{datetime.datetime.now(datetime.timezone.utc):%Y%m%d-%H%M%S-%f}'
    target = os.path.join(folder, f'{stem}-{stamp}.db')

    try:
        with contextlib.closing(sqlite3.connect(source)) as src, \
                contextlib.closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
    except sqlite3.Error:
        # An incomplete copy would count as the newest one in backup_age().
        with contextlib.suppress(OSError):
            os.remove(target)
        raise

    os.chmod(target, 0o600)

    for path in _copies()[:-keep]:
        try:
            os.remove(path)
        except OSError as exc:
            # Locked on Windows: the new copy is made, the old one stays.
            print(f'backup: {os.path.basename(path)} not removed: {exc}', file=sys.stderr)

    return target


def get_or_add(session, model, name):
    """The `model` row named `name`, added to the session when missing."""
    obj = lookup(session, model, name)

    if obj is None:
        obj = model(name=name)
        session.add(obj)
        session.flush()
        session.info['lookup'][(model, name)] = obj

    return obj


def lookup(session, model, name):
    """The `model` row named `name`, or None (also for name None). Cached in session.info for
    the session's life: a 50-entry batch asks the same few names 300 times."""
    if name is None:
        return None

    cache = session.info.setdefault('lookup', {})

    if (model, name) not in cache:
        statement = sa.select(model).where(model.name == name)
        cache[(model, name)] = session.scalars(statement).one_or_none()

    return cache[(model, name)]


def get_system(session, name, address):
    """The System row for an upload of `name` with journal SystemAddress `address` (None: not
    sent), added when missing. By address when sent, else the oldest row of that name; with an
    address not stored yet, the oldest row of that name without one (the caller fills it), else a
    new row: same-named systems get one row each."""
    System = deposits_orm.System
    cache = session.info.setdefault('lookup', {})
    key = (System, name, address)

    if key in cache:
        return cache[key]

    system = None
    if address is not None:
        statement = sa.select(System).where(System.address == address)
        system = session.scalars(statement).first()

    if system is None:
        statement = sa.select(System).where(System.name == name).order_by(System.id)
        if address is not None:
            statement = statement.where(System.address.is_(None))
        system = session.scalars(statement).first()

    if system is None:
        system = System(name=name)
        session.add(system)

    session.flush()
    cache[key] = system

    return system


def get_body(session, system, name, journal_id):
    """The Body row of `system` for an upload of `name` with journal BodyID `journal_id` (None:
    not sent), added when missing. By journal_id when sent, else the oldest row of that name in
    `system` (with a journal_id sent: one without a journal_id; the caller fills it); then a row
    of that name without a system (upgrade left it unused), which joins `system`."""
    Body = deposits_orm.Body
    cache = session.info.setdefault('lookup', {})
    key = (Body, system.id, name, journal_id)

    if key in cache:
        return cache[key]

    body = None
    if journal_id is not None:
        statement = sa.select(Body).where(Body.system_id == system.id,
                                          Body.journal_id == journal_id)
        body = session.scalars(statement).first()

    unkeyed = Body.journal_id.is_(None) if journal_id is not None else sa.true()
    if body is None:
        statement = (sa.select(Body).where(Body.name == name, Body.system_id == system.id, unkeyed)
                     .order_by(Body.id))
        body = session.scalars(statement).first()

    if body is None:
        statement = (sa.select(Body).where(Body.name == name, Body.system_id.is_(None), unkeyed)
                     .order_by(Body.id))
        body = session.scalars(statement).first()

    if body is None:
        body = Body(name=name)
        session.add(body)

    body.system = system
    session.flush()
    cache[key] = body

    return body


def add_commander(session, name, role='user', trial_until=None):
    """New active commander with a fresh 64-hex (256-bit) access key, `role` (deposits_orm.ROLES)
    and `trial_until` (naive UTC, deposits_orm.TRIAL_OPEN or None). A deleted commander of that
    name comes back with a new key and their deposits, without blacklisted systems.
    Raises ValueError when the name exists and is not deleted, or `role` is not in ROLES."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    old = lookup(session, deposits_orm.Commander, name)
    role = lookup(session, deposits_orm.Role, role)

    if role is None:
        raise ValueError(f'role not one of {", ".join(deposits_orm.ROLES)}')

    if old is not None and old.deleted_time is None:
        raise ValueError(f'commander "{name}" exists')

    if old is not None:
        old.access_key = secrets.token_hex(32)
        old.active = True
        old.role = role
        old.deleted_time = None
        old.trial_until = trial_until
        old.added_time = now
        old.gets_blacklisted = False
        return old

    commander = deposits_orm.Commander(name=name, access_key=secrets.token_hex(32), active=True,
                                       role=role, trial_until=trial_until,
                                       added_time=now)
    session.add(commander)
    session.flush()

    # lookup() above cached None.
    session.info['lookup'][(deposits_orm.Commander, name)] = commander

    return commander


def on_trial(commander, now):
    """Whether `commander` uploads only (no "rev", no download) at `now`, naive UTC."""
    return commander.trial_until is not None and now < commander.trial_until


def trial_end(until):
    """When the team download opens for a trial ending `until` (naive UTC, not None):
    'when you allow it' or 'from <date> UTC'."""
    if until == deposits_orm.TRIAL_OPEN:
        return 'when you allow it'

    return f'from {until:%Y-%m-%d %H:%M} UTC'


# Upload token lifetime, d; then the plugin sends the access key once for a new one.
TOKEN_DAYS = deposits_config.get('TOKEN_DAYS', 42)


# setting '<KEY_LINK><commander id>': '<sha256 of the token> <valid until, naive UTC ISO>'.
KEY_LINK = 'key_link_'
KEY_LINK_H = 24


def new_key(session, commander):
    """Replace the access key; the old key, the upload token made with it and an unused key link
    end at once."""
    commander.access_key = secrets.token_hex(32)

    UploadToken = deposits_orm.UploadToken
    statement = sa.delete(UploadToken).where(UploadToken.commander_id == commander.id)
    session.execute(statement)

    drop_key_link(session, commander)


def drop_key_link(session, commander):
    """End the key link of `commander` nobody opened yet."""
    Setting = deposits_orm.Setting
    statement = sa.delete(Setting).where(Setting.name == f'{KEY_LINK}{commander.id}')
    session.execute(statement)


def unopened_links(session):
    """{commander id: end (naive UTC)} of the key links nobody opened, those past their end too."""
    Setting = deposits_orm.Setting
    statement = sa.select(Setting).where(Setting.name.startswith(KEY_LINK, autoescape=True))

    return {int(row.name.removeprefix(KEY_LINK)):
            datetime.datetime.fromisoformat(row.value.split()[1])
            for row in session.scalars(statement)}


def make_key_link(session, commander, now):
    """Token of a one-time link to the access key of `commander`; an older one ends."""
    token = secrets.token_urlsafe(32)
    until = now + datetime.timedelta(hours=KEY_LINK_H)
    value = f'{hashlib.sha256(token.encode()).hexdigest()} {until.isoformat(timespec="seconds")}'
    session.merge(deposits_orm.Setting(name=f'{KEY_LINK}{commander.id}', value=value))

    return token


def key_link(session, token, now):
    """(setting row, commander) the key link `token` opens; (None, None) when used, too old,
    replaced, or the commander is disabled or deleted."""
    Setting = deposits_orm.Setting
    given = hashlib.sha256(token.encode()).hexdigest()
    statement = sa.select(Setting).where(Setting.name.startswith(KEY_LINK, autoescape=True),
                                         Setting.value.startswith(given + ' '))
    row = session.scalars(statement).one_or_none()
    if row is None or now.isoformat() > row.value.split()[1]:
        return None, None

    commander = session.get(deposits_orm.Commander, int(row.name.removeprefix(KEY_LINK)))
    if commander is None or not commander.active or commander.deleted_time is not None:
        return None, None

    return row, commander


def delete_commander(session, commander, now):
    """Admin delete: key replaced by one never shown, tokens and admin login removed, inactive,
    hidden.
    The row stays: its deposits keep `spotted_by` / `depleted_by`."""
    new_key(session, commander)
    commander.active = False
    commander.deleted_time = now

    AdminLogin = deposits_orm.AdminLogin
    statement = sa.delete(AdminLogin).where(AdminLogin.commander_id == commander.id)
    session.execute(statement)


def authenticate(session, key, now):
    """(commander, token row or None) for an active commander's upload token or access key;
    (None, None) otherwise. The access key keeps working: plugins before 8.0.0 send nothing
    else.
    Details: docs/code.md#deposits_util
    """
    UploadToken = deposits_orm.UploadToken
    Commander = deposits_orm.Commander

    statement = sa.select(UploadToken).where(UploadToken.token == key)
    token = session.scalars(statement).one_or_none()

    if token is not None and token.expires > now and token.commander.active:
        return token.commander, token

    statement = sa.select(Commander).where(Commander.access_key == key)
    commander = session.scalars(statement).one_or_none()

    if commander is not None and commander.active:
        return commander, None

    return None, None


def _secret(session):
    """HMAC key for tokens: setting 'token_secret', 32 random bytes made on first use."""
    row = session.get(deposits_orm.Setting, 'token_secret')

    if row is None:
        row = deposits_orm.Setting(name='token_secret', value=secrets.token_hex(32))
        session.add(row)
        session.flush()

    return bytes.fromhex(row.value)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _signature(session, payload):
    """base64url HMAC-SHA256 of `payload` (str) with _secret()."""
    digest = hmac.new(_secret(session), payload.encode(), hashlib.sha256).digest()
    return _b64(digest)


def sign_token(session, name, role, expires):
    """'<payload>.<signature>': base64url JSON {"name", "role", "exp" (unix s), "n" (nonce)}
    and its HMAC-SHA256 with _secret(), both base64url without padding."""
    exp = int(expires.replace(tzinfo=datetime.timezone.utc).timestamp())
    data = {'name': name, 'role': role, 'exp': exp, 'n': secrets.token_hex(8)}
    payload = _b64(json.dumps(data, separators=(',', ':')).encode())

    return f'{payload}.{_signature(session, payload)}'


def read_token(session, token, now):
    """The payload dict of a token sign_token() made, signature right and not expired; else None.
    Name and role are those at issue time: check the commander row for the current ones."""
    payload, _, signature = (token or '').partition('.')
    expected = _signature(session, payload)

    if not payload or not hmac.compare_digest(signature.encode(), expected.encode()):
        return None

    try:
        data = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
    except ValueError:
        return None

    if not isinstance(data, dict) or not isinstance(data.get('exp'), int):
        return None

    if data['exp'] <= now.replace(tzinfo=datetime.timezone.utc).timestamp():
        return None

    return data


def issue_token(session, commander, now):
    """New upload token for `commander`, valid TOKEN_DAYS, signed with name and role (sign_token);
    the commander's other tokens are deleted (1 row per commander, also for plugins before 8.0.0
    that send the access key every time). Uploads look the token up in its row; the signature is
    for an admin login.
    Details: docs/code.md#deposits_util
    """
    UploadToken = deposits_orm.UploadToken
    statement = sa.delete(UploadToken).where(UploadToken.commander_id == commander.id)
    session.execute(statement)

    expires = now + datetime.timedelta(days=TOKEN_DAYS)
    signed = sign_token(session, commander.name, commander.role.name, expires)
    token = UploadToken(commander_id=commander.id, expires=expires, token=signed)
    session.add(token)

    return token


def surface_distance(radius, lat1, lon1, lat2, lon2):
    """Great-circle distance in m over a sphere of `radius` m; lat/lon in degrees."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2

    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def same_spot(radius, lat1, lon1, lat2, lon2):
    """Within MATCH_DISTANCE_M; without a radius, the same lat/lon to MATCH_DECIMALS."""
    if radius:
        return surface_distance(radius, lat1, lon1, lat2, lon2) <= MATCH_DISTANCE_M

    first = (round(lat1, MATCH_DECIMALS), round(lon1, MATCH_DECIMALS))
    second = (round(lat2, MATCH_DECIMALS), round(lon2, MATCH_DECIMALS))

    return first == second


def _metres_to(row, latitude, longitude, planet_radius):
    """Distance in m from lat/lon to a stored deposit row when it matches, else None.
    Radius: the upload's, else the row's; without either, 0.0 at the same lat/lon to
    MATCH_DECIMALS."""
    if row.latitude is None or row.longitude is None:
        return None

    radius = planet_radius or row.planet_radius

    if radius:
        metres = surface_distance(radius, latitude, longitude, row.latitude, row.longitude)
        return metres if metres <= MATCH_DISTANCE_M else None

    if same_spot(None, latitude, longitude, row.latitude, row.longitude):
        return 0.0

    return None


def same_named_bodies(session, system_name, body_name):
    """Body rows named `body_name` in every system row named `system_name`: an upload without
    system_address may be any of same-named systems."""
    System, Body = deposits_orm.System, deposits_orm.Body
    systems = sa.select(System.id).where(System.name == system_name)
    statement = sa.select(Body).where(Body.name == body_name, Body.system_id.in_(systems))

    return session.scalars(statement).all()


def find_deposit(session, bodies, material, latitude, longitude, planet_radius):
    """The stored deposit on one of `bodies` with `material` nearest to lat/lon within
    MATCH_DISTANCE_M, or None. Radius: the upload's, else the body's (body_radii). Same-named
    systems have their own body rows (get_body), so they never match. A live row wins over a
    deleted one at any distance; a deleted one only when no live row matches.
    Details: docs/code.md#deposits_util
    """
    if material.id is None or not bodies:
        return None

    Deposit = deposits_orm.Deposit
    statement = sa.select(Deposit).where(Deposit.body_id.in_([body.id for body in bodies]),
                                         Deposit.material_id == material.id)
    rows = session.scalars(statement).all()
    radii = body_radii(session, bodies)

    best, best_m = None, None
    for row in rows:
        metres = _metres_to(row, latitude, longitude, planet_radius or radii.get(row.body_id))
        if metres is None:
            continue

        rank = (row.deleted_time is not None, metres)
        if best is None or rank < best_m:
            best, best_m = row, rank

    return best


def body_radii(session, bodies):
    """{body row id: planet_radius, m}: MAX over the deposits of each of `bodies` that have one."""
    Deposit = deposits_orm.Deposit
    statement = (sa.select(Deposit.body_id, sa.func.max(Deposit.planet_radius))
                 .where(Deposit.body_id.in_([body.id for body in bodies if body is not None]),
                        Deposit.planet_radius.is_not(None))
                 .group_by(Deposit.body_id))

    return dict(session.execute(statement).all())


def fill_body_radius(session, body, radius):
    """planet_radius = `radius` on every deposit of `body` without one, each with a new rev
    (downloaded again). Returns the count."""
    Deposit = deposits_orm.Deposit
    statement = sa.select(Deposit).where(Deposit.body_id == body.id,
                                         Deposit.planet_radius.is_(None))
    rows = session.scalars(statement).all()
    rev = top_rev(session)
    for row in rows:
        rev += 1
        row.planet_radius, row.rev = radius, rev

    return len(rows)


def fill_body_radii(conn):
    """fill_body_radius for every body. Raw SQL: runs in deposits_cli._migrate, whose connection
    holds the schema change before the ORM's view of it is valid. A row without rev (before 1.0.0)
    keeps none: upgrade's merge takes only those. Returns the count."""
    statement = ('SELECT body_id, MAX(planet_radius) FROM deposit '
                 'WHERE planet_radius IS NOT NULL GROUP BY body_id')
    radii = conn.exec_driver_sql(statement).all()
    rev = conn.exec_driver_sql('SELECT COALESCE(MAX(rev), 0) FROM deposit').scalar()
    count = 0
    for body_id, radius in radii:
        statement = ('SELECT id, rev FROM deposit WHERE body_id = ? AND planet_radius IS NULL '
                     'ORDER BY id')
        for deposit_id, old in conn.exec_driver_sql(statement, (body_id,)).all():
            rev += old is not None
            new = rev if old is not None else None
            conn.exec_driver_sql('UPDATE deposit SET planet_radius = ?, rev = ? WHERE id = ?',
                                 (radius, new, deposit_id))
            count += 1

    return count


def blacklisted_systems(session, entry_id=None):
    """Ids of the systems on the blacklist (only of entry `entry_id` when given): same name (any
    case) or same address. An upload without an address is on the row of its name (get_system)."""
    System, Blacklist = deposits_orm.System, deposits_orm.Blacklist

    names = sa.select(sa.func.lower(Blacklist.name)).where(Blacklist.name.is_not(None))
    addresses = sa.select(Blacklist.address).where(Blacklist.address.is_not(None))
    if entry_id is not None:
        names = names.where(Blacklist.id == entry_id)
        addresses = addresses.where(Blacklist.id == entry_id)

    statement = sa.select(System.id).where(sa.or_(sa.func.lower(System.name).in_(names),
                                                  System.address.in_(addresses)))

    return set(session.scalars(statement))


def top_rev(session):
    """max(deposit.rev), 0 for none."""
    statement = sa.select(sa.func.max(deposits_orm.Deposit.rev))

    return session.scalar(statement) or 0


def top_seen_rev(session):
    """max(seen.rev), 0 for none. Its own counter: deposit downloads never see it."""
    statement = sa.select(sa.func.max(deposits_orm.Seen.rev))

    return session.scalar(statement) or 0


def top_map_rev(session):
    """max(map_set.rev), 0 for none. Its own counter, as seen.rev."""
    statement = sa.select(sa.func.max(deposits_orm.MapSet.rev))

    return session.scalar(statement) or 0


def next_rev(session):
    """top_rev + 1. Callers hold deposits_server.WRITE_LOCK so two requests cannot share one."""
    return top_rev(session) + 1


LOCAL = _local()
