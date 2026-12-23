"""
Simple server for collecting Elite Dangerous surface mining deposits data,
storing it in a SQLite database. Run with one uvicorn worker (WRITE_LOCK is per process).
"""
import collections
import contextlib
import datetime
import json
import logging
import math
import os
import re
import unicodedata
import threading
import time

import fastapi
import fastapi.middleware.gzip
import fastapi.responses
import sqlalchemy
import sqlalchemy.orm

import deposits_admin
import deposits_config
import deposits_log
import deposits_orm
import deposits_update
import deposits_util


logging.basicConfig(level=logging.INFO, format=deposits_log.FORMAT)
logger = logging.getLogger('deposits_server')

if deposits_orm.create_if_empty():
    logger.info(f'new database {os.path.basename(deposits_orm.DB_FILEPATH)} created; '
                f'add commanders in the admin UI or with deposits_cli.py add')

_PENDING = deposits_orm.pending_upgrade()
if _PENDING:
    raise SystemExit(f'{deposits_orm.DB_FILEPATH} is from an older release '
                     f'({", ".join(_PENDING)}): run "python deposits_cli.py upgrade" first')

# New tables only (upload_token).
deposits_orm.Declarative_Base.metadata.create_all(deposits_orm.engine)

BACKUP_HOURS = deposits_util.BACKUP_HOURS


def _first_backup_s():
    """Seconds from the server start to its first backup: until the newest copy is
    BACKUP_HOURS h old. 0 without a copy, or with one dated in the future."""
    age = deposits_util.backup_age()
    if age is None or age < 0:
        return 0

    return max(0, BACKUP_HOURS * 3600 - age)


def _backups():
    """deposits_util.backup() once the newest copy is BACKUP_HOURS h old, then every
    BACKUP_HOURS h; after a failure the next try is in 1 h."""
    try:
        time.sleep(_first_backup_s())
    except OSError:
        logger.exception('age of the newest backup not read, backup now')

    while True:
        try:
            logger.info(f'backup: {os.path.basename(deposits_util.backup())}')
            time.sleep(BACKUP_HOURS * 3600)
        except Exception:
            logger.exception('backup failed')
            time.sleep(3600)


# A Depleted mark this old is taken off: active again for everyone. As the plugin's
# rs_core/yields.RETURN_DAYS.
RETURN_DAYS = 40


def _returns():
    """lift_old_marks() at start and every hour."""
    while True:
        try:
            count = lift_old_marks(_utc(datetime.datetime.now(datetime.timezone.utc)))
            if count:
                logger.info(f'{count} deposits depleted {RETURN_DAYS} d ago or more: active again')
        except Exception:
            logger.exception('old Depleted marks not taken off')

        time.sleep(3600)


UPDATE_CHECK_DAYS = deposits_config.get('UPDATE_CHECK_DAYS', 1)


def _update_check():
    """deposits_update.latest() at start and every UPDATE_CHECK_DAYS d into deposits_update.found;
    a newer release is logged as a WARNING."""
    while True:
        try:
            tag = deposits_update.found = deposits_update.latest()

            if tag and deposits_update.newer(tag):
                logger.warning(f'update available: {tag} (running {deposits_update.VERSION}); '
                               f'run update.sh / update.bat')
            elif tag:
                logger.info(f'update check: {deposits_update.VERSION} is current')
            else:
                logger.info('update check: no release found')
        except Exception:
            logger.exception('update check failed')

        time.sleep(UPDATE_CHECK_DAYS * 86400)


@contextlib.asynccontextmanager
async def _lifespan(_app):
    """uvicorn start: log files, server.pid (read by deposits_update.py apply), backups, update
    check, admin UI when ADMIN_PASSWORD is set. Not on import: deposits_cli import and tests
    import this module."""
    deposits_log.start()

    with open(deposits_update.PID_FILE, 'w', encoding='utf-8') as pid:
        pid.write(str(os.getpid()))

    threading.Thread(target=_backups, name='backup', daemon=True).start()
    threading.Thread(target=_returns, name='returns', daemon=True).start()
    threading.Thread(target=_update_check, name='update-check', daemon=True).start()
    deposits_admin.start()

    yield

    with contextlib.suppress(OSError):
        os.remove(deposits_update.PID_FILE)


app = fastapi.FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
app.add_middleware(fastapi.middleware.gzip.GZipMiddleware, minimum_size=1000)
app.include_router(deposits_admin.key_pages)
if hasattr(deposits_util.LOCAL, 'router'):
    app.include_router(deposits_util.LOCAL.router)

WRITE_LOCK = deposits_util.WRITE_LOCK

# Rudimentary flood limits; volume attacks are left to the https proxy in front.

# Entries per request; the plugin sends UPLOAD_BATCH = 50.
MAX_BATCH = deposits_config.get('MAX_BATCH', 50)

# Bytes per request; 50 bookmarks are about 20 KB.
MAX_BODY = deposits_config.get('MAX_BODY', 256 * 1024)

# Requests per key per 60 s; the plugin sends 9 for 448 bookmarks every 30 min.
RATE_PER_MIN = deposits_config.get('RATE_PER_MIN', 120)

# Commander id -> monotonic times of the last 60 s.
_recent = collections.defaultdict(collections.deque)
_recent_lock = threading.Lock()

# Deposits per download answer; 200 are about 60 KB JSON, 10 KB gzip.
PAGE = deposits_config.get('PAGE', 200)

# Characters of a system/body/material name; the plugin's rs_core/share.MAX_TEXT (EDRhinoSpotter).
MAX_NAME = 64

# Largest "after"; SQLite INTEGER is 64-bit signed.
MAX_REV = 2 ** 62

# Largest system_address kept, as the plugin's rs_core/share.RANGES; else stored as None.
MAX_ADDRESS = 2 ** 62

# Largest body_id kept, as the plugin's rs_core/share.RANGES; else stored as None.
MAX_BODY_ID = 10_000

# Terrain words stored, known to this release or not (the plugin skips ones it does not know);
# anything else is stored as None. 10: the column's length.
TERRAIN_WORD = re.compile('[a-z]{1,10}')

# Fresh new deposits per commander per 24 h; a batch with a fresh new one over it: 429.
NEW_PER_DAY = deposits_config.get('NEW_PER_DAY', 250)

# New seen rows (one per material) per commander per 24 h; over it the batch gets 429.
# 50 locations x 38 materials = 1,900, one full batch.
SEEN_PER_DAY = deposits_config.get('SEEN_PER_DAY', 2000)

# Highest seen location number; the plugin uses 1..50 (spotmark.MAX_LOCATION). Headroom: a later
# plugin with more locations is not refused by a server that is not updated yet.
MAX_LOCATION = 999

# Sent in every 200: what this server takes beside deposits. Plugin 8.7.3 sends "seen" only then.
# "seen_owner" (2.5.2): first uploader owns a location, "mine" on own rows, a change resends the
# location's live rows. Plugin 8.7.3 syncs seen materials only with it.
# "maps" (2.6.0): driven ground per commander + body, centres owned by the first sender (plugin
# 9.0.0 sends "maps" only then).
FEATURES = ['seen', 'seen_owner', 'maps']

# Drive points in one map set (all maps of a commander on one body); the plugin keeps a point only
# when its 2 km disc paints new ground: 222 on the largest map of 104 measured (2026-12-22).
MAX_POINTS = deposits_config.get('MAX_POINTS', 4000)

# Largest border kept, m: a map is 20 x 20 km (plugin rs_core/coverage.REACH_M 10 km each way).
MAX_BORDER_M = 20000

# New map sets (commander + body) per commander per 24 h; over it the batch gets 429.
MAP_SETS_PER_DAY = deposits_config.get('MAP_SETS_PER_DAY', 1000)

# Age, h, under which a replaced upload token gets a WARN line.
TOKEN_REPLACED_H = 24

# Map sets per download page, and the JSON characters of points + centres after which a page ends
# (at least one set a page): 200,000 are about 8,700 points; the plugin drops an answer over 2 MB.
MAP_PAGE = deposits_config.get('MAP_PAGE', 50)
MAP_PAGE_CHARS = deposits_config.get('MAP_PAGE_CHARS', 200_000)

# Fresh: marked_at missing or within 48 h; older bookmarks (first sync) are not limited.
FRESH_HOURS = deposits_config.get('FRESH_HOURS', 48)

# Elite Dangerous release; dates before it are refused.
EARLIEST = datetime.datetime(2014, 12, 16)

# Surface materials, as the plugin's rs_core/spotmark.MATERIALS (EDRhinoSpotter);
# others are refused (the plugin drops them on download). Bromellite out since 2.5.1 (plugin
# 8.7.3): rings only, no surface location carries it; none was ever stored.
MATERIALS = frozenset(m.lower() for m in (
    "Alexandrite", "Bastnasite", "Copper", "Deuterium",
    "Diamond", "Gold", "Grandidierite", "Haematite", "Helium", "Helium-3",
    "Iridium", "Jadeite", "Lithium", "Low Temp Diamonds", "Magnesite",
    "Methanol Monohydrate Crystals", "Monazite", "Olivine", "Osmium",
    "Palladium", "Periclase Dunite", "Platinum", "Quartz Pyroxenite",
    "Rhodplumsite", "Ruby", "Samarium", "Sapphire", "Serendibite", "Silver",
    "Tantalum", "Thorium", "Thortveitite", "Titanium", "Tritium",
    "Uraninite", "Uranium", "Water"))

REQUIRED_FIELDS = (
    'system',
    'body',
    'location',
    'material',
    'rigs',
    'latitude',
    'longitude',
    'amount',
    'density',
    'depleted',
    'depleted_at',
    'marked_at',
)

# clean_entry: field not sent.
KEEP = object()


def _number(value):
    """int or finite float, not bool. An int is not passed to math.isfinite: past ~1e308 it raises
    OverflowError."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False

    return isinstance(value, int) or math.isfinite(value)


def _integer(value, top):
    """int in 0..top, not bool."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= top


def _name(value):
    """A name the plugin accepts too: 1..MAX_NAME characters, no control/format characters,
    not . or .."""
    if not isinstance(value, str) or len(value) > MAX_NAME:
        return False

    if value.strip() in ('', '.', '..'):
        return False

    return not any(unicodedata.category(c) in ('Cc', 'Cf') for c in value)


def _utc(moment):
    """Naive UTC: SQLite returns DateTime columns naive, so stored and posted values
    compare equal."""
    return moment.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _time(value):
    """ISO 8601 str -> naive UTC datetime; without an offset read as UTC; None -> None.
    Raises ValueError."""
    if value is None:
        return None

    if not isinstance(value, str):
        raise ValueError('not a string')

    moment = datetime.datetime.fromisoformat(value)

    if moment.tzinfo is None:
        return moment

    return _utc(moment)


def clean_entry(entry):
    """One posted bookmark -> (fields dict, '') or (None, reason). Unknown keys are ignored.
    Details: docs/code.md#deposits_server
    """
    if not isinstance(entry, dict):
        return None, 'not an object'

    missing = [field for field in REQUIRED_FIELDS if field not in entry]
    if missing:
        return None, f'missing {", ".join(missing)}'

    for field in ('system', 'body', 'material'):
        if not _name(entry[field]):
            return None, f'{field} not a name'

    if entry['material'].strip().lower() not in MATERIALS:
        return None, 'material not a surface material'

    if not _number(entry['latitude']) or not -90 <= entry['latitude'] <= 90:
        return None, 'latitude not in -90..90'

    if not _number(entry['longitude']) or not -180 <= entry['longitude'] <= 180:
        return None, 'longitude not in -180..180'

    for field, top in (('location', 999), ('rigs', 99)):
        if entry[field] is not None and not _integer(entry[field], top):
            return None, f'{field} not an integer in 0..{top}'

    radius = entry.get('planet_radius')
    if radius is not None and (not _number(radius) or not 1 <= radius <= 1e8):
        radius = None

    address = entry.get('system_address')
    if not _integer(address, MAX_ADDRESS):
        address = None

    body_id = entry.get('body_id')
    if not _integer(body_id, MAX_BODY_ID):
        body_id = None

    if not isinstance(entry['depleted'], bool):
        return None, 'depleted not true/false'

    for field in ('amount', 'density'):
        if entry[field] is not None and not isinstance(entry[field], str):
            return None, f'{field} not a string'

    try:
        depleted_at = _time(entry['depleted_at'])
        marked_at = _time(entry['marked_at'])
        mined_again_at = _time(entry.get('mined_again_at'))
    except (ValueError, OverflowError) as exc:
        return None, f'bad date: {exc}'

    # Absent (plugin before 8.1.0): stored terrain kept.
    terrain = entry.get('terrain', KEEP)
    if terrain is not KEEP and not (isinstance(terrain, str) and TERRAIN_WORD.fullmatch(terrain)):
        terrain = None

    latest = _utc(datetime.datetime.now(datetime.timezone.utc)) + datetime.timedelta(days=1)
    for moment in (depleted_at, marked_at, mined_again_at):
        if moment is not None and not EARLIEST <= moment <= latest:
            return None, 'date before 2014-12-16 or over 24 h ahead (UTC)'

    fields = {
        'system': entry['system'].strip(),
        'body': entry['body'].strip(),
        'material': entry['material'].strip(),
        'location': entry['location'],
        'rigs': None if entry['rigs'] is None else min(entry['rigs'], deposits_orm.MAX_RIGS),
        'latitude': float(entry['latitude']),
        'longitude': float(entry['longitude']),
        'planet_radius': radius,
        'system_address': address,
        'body_id': body_id,
        'amount': entry['amount'],
        'density': entry['density'],
        'depleted': entry['depleted'],
        'depleted_at': depleted_at,
        'mined_again_at': mined_again_at,
        'marked_at': marked_at,
        'terrain': terrain,
    }

    return fields, ''


def _place(entry):
    """system, body, system_address, body_id and saved_at of a posted seen or map set (names
    checked by the caller) -> (dict, '') or (None, reason). A bad address or body_id is None."""
    try:
        saved_at = _time(entry.get('saved_at'))
    except (ValueError, OverflowError) as exc:
        return None, f'bad date: {exc}'

    latest = _utc(datetime.datetime.now(datetime.timezone.utc)) + datetime.timedelta(days=1)
    if saved_at is None or not EARLIEST <= saved_at <= latest:
        return None, 'saved_at missing, before 2014-12-16 or over 24 h ahead (UTC)'

    address = entry.get('system_address')
    body_id = entry.get('body_id')

    return {'system': entry['system'].strip(), 'body': entry['body'].strip(),
            'system_address': address if _integer(address, MAX_ADDRESS) else None,
            'body_id': body_id if _integer(body_id, MAX_BODY_ID) else None,
            'saved_at': saved_at}, ''


def clean_seen(entry):
    """One posted seen set -> (fields dict, '') or (None, reason). Unknown keys are ignored
    (a note sent by a later plugin, too)."""
    if not isinstance(entry, dict):
        return None, 'not an object'

    for field in ('system', 'body'):
        if not _name(entry.get(field)):
            return None, f'{field} not a name'

    location = entry.get('location')
    if not _integer(location, MAX_LOCATION) or location < 1:
        return None, f'location not an integer in 1..{MAX_LOCATION}'

    materials = entry.get('materials')
    if not isinstance(materials, list) or len(materials) > len(MATERIALS):
        return None, f'materials not a list of at most {len(MATERIALS)}'

    names = {}
    for name in materials:
        key = name.strip().lower() if isinstance(name, str) else None
        if key not in MATERIALS:
            return None, 'materials: not a surface material'

        if key in names:
            return None, 'materials: a material twice'

        names[key] = name.strip()

    place, reason = _place(entry)
    if place is None:
        return None, reason

    return {**place, 'location': location, 'materials': sorted(names.values())}, ''


def store_seen(session, commander, fields, now):
    """This commander's set at one location replaces their stored one: a material new to it is
    added, one dropped gets deleted_time, one back loses it; each change takes the next seen rev.
    A set older than the stored one (saved_at) is ignored. A location with live rows of another
    commander is theirs (2.5.2): the set is skipped. Returns (new rows, 'new' | 'changed' | 'same'
    | 'skipped', owner name or None)."""
    Seen = deposits_orm.Seen
    system = deposits_util.get_system(session, fields['system'], fields['system_address'])
    body = deposits_util.get_body(session, system, fields['body'], fields['body_id'])

    if fields['system_address'] is not None and system.address is None:
        system.address = fields['system_address']

    if fields['body_id'] is not None and body.journal_id is None:
        body.journal_id = fields['body_id']

    # system_id first: ix_seen_system_id; no index leads on body_id.
    statement = (sqlalchemy.select(Seen).where(Seen.system_id == system.id,
                                               Seen.body_id == body.id,
                                               Seen.location == fields['location'],
                                               Seen.commander_id != commander.id,
                                               Seen.deleted_time.is_(None)).limit(1))
    owner = session.scalars(statement).first()

    if owner is not None:
        return 0, 'skipped', _name_of(owner.commander)

    statement = sqlalchemy.select(Seen).where(Seen.commander_id == commander.id,
                                              Seen.body_id == body.id,
                                              Seen.location == fields['location'])
    stored = {row.material.name.lower(): row for row in session.scalars(statement).all()}
    latest = max((row.saved_time for row in stored.values()), default=None)

    if latest is not None and fields['saved_at'] < latest:
        return 0, 'same', None

    wanted = {name.lower(): name for name in fields['materials']}
    rev = start = deposits_util.top_seen_rev(session)
    added = changed = 0

    for key, name in wanted.items():
        row = stored.get(key)
        if row is not None and row.deleted_time is None:
            row.saved_time = fields['saved_at']
            continue

        if row is None:
            material = deposits_util.get_or_add(session, deposits_orm.Material, name)
            row = Seen(system=system, body=body, location=fields['location'], material=material,
                       commander=commander, uploaded_time=now, saved_time=fields['saved_at'])
            session.add(row)
            added += 1
        else:
            row.deleted_time, row.saved_time = None, fields['saved_at']
            changed += 1

        rev += 1
        row.rev = rev

    for key, row in stored.items():
        if key not in wanted and row.deleted_time is None:
            rev += 1
            row.rev, row.deleted_time, row.saved_time = rev, now, fields['saved_at']
            changed += 1

    if added or changed:
        _resend_unchanged(stored.values(), start, rev)

    session.flush()

    if not stored:
        return added, 'new' if added else 'same', None

    return added, 'changed' if added or changed else 'same', None


def _resend_unchanged(rows, start, rev):
    """A new seen rev, after `rev`, for each live row of `rows` still at or below `start` (the top
    seen rev before the change): a download then carries the location's whole set, which plugin
    8.7.3 puts in place of its row (2.5.2)."""
    for row in rows:
        if row.deleted_time is None and row.rev <= start:
            rev += 1
            row.rev = rev


def _seen_entry(row, commander_id):
    """One seen row as the download sends it; "deleted": true only on a deleted one, "mine": true
    only on a row of `commander_id` (2.5.2)."""
    entry = {'id': row.id, 'system': _name_of(row.system), 'system_address': row.system.address,
             'body': _name_of(row.body), 'body_id': row.body.journal_id, 'location': row.location,
             'material': _name_of(row.material), 'seen_by': _name_of(row.commander),
             'saved_at': _iso(row.saved_time), 'rev': row.rev}

    if row.deleted_time is not None:
        entry['deleted'] = True

    if row.commander_id == commander_id:
        entry['mine'] = True

    return entry


# As _full, for seen_changes: commander id -> (`seen_after` of the next page, highest seen rev at
# the start of their full download).
_seen_full = {}


def seen_changes(session, commander_id, after):
    """Seen rows with rev > `after`, oldest change first, at most PAGE -> (rev to ask from next,
    list, more). Deleted rows listed with "deleted": true, except in a full download (`after` 0 or
    above the highest: db replaced) and its next pages up to the rev it started at (_seen_full).
    Blacklisted systems as for deposits (`gets_blacklisted`)."""
    Seen = deposits_orm.Seen
    top = deposits_util.top_seen_rev(session)
    next_page, full_to = _seen_full.get(commander_id, (None, 0))

    if after == 0 or after > top:
        after, full_to = 0, top
    elif after != next_page:
        full_to = 0

    load = [sqlalchemy.orm.selectinload(relation)
            for relation in (Seen.system, Seen.body, Seen.material, Seen.commander)]
    statement = (sqlalchemy.select(Seen).where(Seen.rev > after).options(*load)
                 .order_by(Seen.rev).limit(PAGE))
    rows = session.scalars(statement).all()

    commander = session.get(deposits_orm.Commander, commander_id)
    hidden = set() if commander.gets_blacklisted else deposits_util.blacklisted_systems(session)
    out = [_seen_entry(row, commander_id) for row in rows
           if row.system_id not in hidden and (row.deleted_time is None or row.rev > full_to)]
    last = rows[-1].rev if rows else after

    if full_to:
        _seen_full[commander_id] = (last, full_to)

    return last, out, last < top


def _lat_lon(value):
    """[lat, lon] rounded to 6 decimals, or None when not two numbers in -90..90, -180..180."""
    if not isinstance(value, list) or len(value) != 2:
        return None

    lat, lon = value
    if not _number(lat) or not _number(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return None

    return [round(float(lat), 6), round(float(lon), 6)]


def _clean_centres(centres):
    """The posted centres -> (list sorted by location, '') or (None, reason)."""
    if not isinstance(centres, list) or len(centres) > MAX_LOCATION:
        return None, f'centres not a list of at most {MAX_LOCATION}'

    out = {}
    for centre in centres:
        location = centre.get('location') if isinstance(centre, dict) else None
        if not _integer(location, MAX_LOCATION) or location < 1 or location in out:
            return None, f'centres: location not a unique integer in 1..{MAX_LOCATION}'

        point = _lat_lon(centre.get('center'))
        border = centre.get('border_m')
        if point is None:
            return None, 'centres: center not [lat, lon]'

        if border is not None and (not _number(border) or not 0 < border <= MAX_BORDER_M):
            return None, f'centres: border_m not a number in 0..{MAX_BORDER_M}'

        out[location] = {'location': location, 'center': point,
                         'border_m': None if border is None else round(border)}

    return [out[location] for location in sorted(out)], ''


def clean_map_set(entry):
    """One posted map set -> (fields dict, '') or (None, reason). `points` [] is refused: only the
    admin deletes a set. Unknown keys are ignored."""
    if not isinstance(entry, dict):
        return None, 'not an object'

    for field in ('system', 'body'):
        if not _name(entry.get(field)):
            return None, f'{field} not a name'

    points = entry.get('points')
    if not isinstance(points, list) or not 0 < len(points) <= MAX_POINTS:
        return None, f'points not a list of 1 to {MAX_POINTS} (only the admin deletes a set)'

    cleaned = [_lat_lon(point) for point in points]
    if None in cleaned:
        return None, 'points: not [lat, lon]'

    centres, reason = _clean_centres(entry.get('centres', []))
    if centres is None:
        return None, reason

    place, reason = _place(entry)
    if place is None:
        return None, reason

    return {**place, 'points': cleaned, 'centres': centres}, ''


def _owned_centres(session, body, commander):
    """{location: owner name} of the live centres of other commanders' sets on `body`. A deleted
    or disabled commander owns none: the next sender takes the location."""
    MapSet, Commander = deposits_orm.MapSet, deposits_orm.Commander
    statement = (sqlalchemy.select(MapSet).join(Commander, MapSet.commander_id == Commander.id)
                 .where(MapSet.system_id == body.system_id, MapSet.body_id == body.id,
                        MapSet.commander_id != commander.id, MapSet.deleted_time.is_(None),
                        Commander.active.is_(True), Commander.deleted_time.is_(None)))
    owned = {}
    for row in session.scalars(statement).all():
        for centre in json.loads(row.centres):
            owned[centre['location']] = _name_of(row.commander)

    return owned


def store_map_set(session, commander, fields, now):
    """This commander's set on one body replaces their stored one. A centre at a location where
    another commander's live set has one is dropped (first sender owns it). A set the admin deleted
    stays deleted: 'skipped'. Returns ('new' | 'changed' | 'same' | 'skipped', [(location, owner),
    ...] of the dropped centres)."""
    MapSet = deposits_orm.MapSet
    system = deposits_util.get_system(session, fields['system'], fields['system_address'])
    body = deposits_util.get_body(session, system, fields['body'], fields['body_id'])

    if fields['system_address'] is not None and system.address is None:
        system.address = fields['system_address']

    if fields['body_id'] is not None and body.journal_id is None:
        body.journal_id = fields['body_id']

    owned = _owned_centres(session, body, commander)
    dropped = [(c['location'], owned[c['location']]) for c in fields['centres']
               if c['location'] in owned]
    centres = json.dumps([c for c in fields['centres'] if c['location'] not in owned],
                         separators=(',', ':'))
    points = json.dumps(fields['points'], separators=(',', ':'))

    statement = sqlalchemy.select(MapSet).where(MapSet.commander_id == commander.id,
                                                MapSet.body_id == body.id)
    row = session.scalars(statement).first()

    if row is not None and row.deleted_time is not None:
        return 'skipped', []

    if row is not None and fields['saved_at'] < row.saved_time:
        return 'same', dropped

    if row is not None and (row.points, row.centres) == (points, centres):
        row.saved_time = fields['saved_at']
        return 'same', dropped

    rev = deposits_util.top_map_rev(session) + 1
    if row is None:
        row = MapSet(system=system, body=body, commander=commander, uploaded_time=now,
                     first_rev=rev)
        session.add(row)

    result = 'new' if row.id is None else 'changed'
    row.points, row.centres, row.saved_time, row.rev = points, centres, fields['saved_at'], rev
    session.flush()

    return result, dropped


def _map_entry(row, commander_id):
    """One map set as the download sends it; "deleted": true only on a deleted one, "mine": true
    only on a set of `commander_id`."""
    entry = {'id': row.id, 'system': _name_of(row.system), 'system_address': row.system.address,
             'body': _name_of(row.body), 'body_id': row.body.journal_id,
             'commander': _name_of(row.commander), 'points': json.loads(row.points),
             'centres': json.loads(row.centres), 'saved_at': _iso(row.saved_time),
             'first_rev': row.first_rev, 'rev': row.rev}

    if row.deleted_time is not None:
        entry['deleted'] = True

    if row.commander_id == commander_id:
        entry['mine'] = True

    return entry


# As _seen_full, for map_changes.
_map_full = {}


def map_changes(session, commander_id, after):
    """Map sets with rev > `after`, oldest change first, at most MAP_PAGE and MAP_PAGE_CHARS of
    points + centres (at least one) -> (rev to ask from next, list, more). Deleted sets as in
    seen_changes: left out of a full download. Blacklisted systems as for deposits."""
    MapSet = deposits_orm.MapSet
    top = deposits_util.top_map_rev(session)
    next_page, full_to = _map_full.get(commander_id, (None, 0))

    if after == 0 or after > top:
        after, full_to = 0, top
    elif after != next_page:
        full_to = 0

    load = [sqlalchemy.orm.selectinload(relation)
            for relation in (MapSet.system, MapSet.body, MapSet.commander)]
    statement = (sqlalchemy.select(MapSet).where(MapSet.rev > after).options(*load)
                 .order_by(MapSet.rev).limit(MAP_PAGE))
    rows, chars = [], 0
    for row in session.scalars(statement).all():
        size = len(row.points) + len(row.centres)
        if rows and chars + size > MAP_PAGE_CHARS:
            break

        rows.append(row)
        chars += size

    commander = session.get(deposits_orm.Commander, commander_id)
    hidden = set() if commander.gets_blacklisted else deposits_util.blacklisted_systems(session)
    out = [_map_entry(row, commander_id) for row in rows
           if row.system_id not in hidden and (row.deleted_time is None or row.rev > full_to)]
    last = rows[-1].rev if rows else after

    if full_to:
        _map_full[commander_id] = (last, full_to)

    return last, out, last < top


def _state(deposit):
    """The stored values whose change raises rev; system address and journal body id count
    (a teammate's upload filling them is downloaded)."""
    return (deposit.system_id, deposit.location, deposit.latitude, deposit.longitude,
            deposit.planet_radius, _address(deposit), _journal_id(deposit), deposit.rigs,
            deposit.density_id, deposit.amount_id,
            deposit.depleted, deposit.depleted_time, deposit.mined_again_time,
            deposit.marked_time, deposit.terrain_id, deposit.depleted_by_id)


def _address(deposit):
    """The deposit's system address, or None."""
    return deposit.system.address if deposit.system else None


def _journal_id(deposit):
    """The deposit's journal body id, or None."""
    return deposit.body.journal_id if deposit.body else None


def _iso(moment):
    return None if moment is None else moment.isoformat() + 'Z'


def _name_of(row):
    """row.name, or None without a row."""
    return row.name if row else None


def _download_entry(deposit):
    """One deposit as the download sends it; "deleted": true only on a deleted one."""
    # A deleted duplicate's mark would land on the plugin's bookmark of the kept one.
    depleted = bool(deposit.depleted) and deposit.deleted_time is None
    depleted_by = deposit.depleted_by if depleted else None

    entry = {
        'id': deposit.id,
        'system': _name_of(deposit.system),
        'body': _name_of(deposit.body),
        'material': _name_of(deposit.material),
        'location': deposit.location,
        'latitude': deposit.latitude,
        'longitude': deposit.longitude,
        'planet_radius': deposit.planet_radius,
        'system_address': _address(deposit),
        'body_id': _journal_id(deposit),
        'rigs': deposit.rigs,
        'density': _name_of(deposit.density),
        'amount': _name_of(deposit.amount),
        'depleted': depleted,
        'depleted_at': _iso(deposit.depleted_time) if depleted else None,
        'mined_again_at': _iso(deposit.mined_again_time),
        'marked_at': _iso(deposit.marked_time),
        'terrain': _name_of(deposit.terrain),
        'depleted_by': _name_of(depleted_by),
        'spotted_by': _name_of(deposit.commander),
        'rev': deposit.rev,
    }

    if deposit.deleted_time:
        entry['deleted'] = True

    return entry


# Commander id -> (`after` of the next page, highest rev at the start) of their full download
# (`after` 0). Its pages leave the deposits deleted before that out. Any other `after` is not its
# next page: another PC of theirs. Not kept over a restart: the pages left then list them.
_full = {}


def changes(session, commander_id, after, deleted=False):
    """Deposits with rev > `after`, oldest change first, at most PAGE
    -> (rev to ask from next, list, more).
    `after` above the highest rev (db replaced): from 0. Deleted rows count for the page and rev;
    listed with "deleted": true only when `deleted` (the request's "features" has "deleted"),
    else left out; a full download leaves them out, too (_full). Those in a blacklisted system
    count the same way and are listed, deleted or not, only for a commander with
    `gets_blacklisted`.
    Details: docs/code.md#deposits_server
    """
    top = deposits_util.top_rev(session)
    next_page, full_to = _full.get(commander_id, (None, 0))
    if after == 0 or after > top:
        after, full_to = 0, top
    elif after != next_page:
        full_to = 0

    Deposit = deposits_orm.Deposit
    relations = (Deposit.system, Deposit.body, Deposit.material, Deposit.density,
                 Deposit.amount, Deposit.commander, Deposit.depleted_by, Deposit.terrain)
    load = [sqlalchemy.orm.selectinload(relation) for relation in relations]

    statement = (sqlalchemy.select(Deposit)
                 .where(Deposit.rev > after)
                 .options(*load)
                 .order_by(Deposit.rev)
                 .limit(PAGE))
    rows = session.scalars(statement).all()

    # Read after the rows: ticked in between, its new revs are either listed or still to come.
    commander = session.get(deposits_orm.Commander, commander_id)
    hidden = set()
    if not commander.gets_blacklisted:
        hidden = deposits_util.blacklisted_systems(session)

    out = [_download_entry(d) for d in rows
           if d.system_id not in hidden
           and (d.deleted_time is None or (deleted and d.rev > full_to))]
    last = rows[-1].rev if rows else after
    if full_to:
        _full[commander_id] = (last, full_to)

    return last, out, last < top


def store(session, commander, fields, now):
    """Insert or update the one row for this deposit. Returns 'new', 'changed' or 'same'.

    The spotter (first uploader) may change location, rigs, density, terrain, marked_at,
    planet_radius. Anyone: amount, a depleted mark (depleted_by = the sender), a missing
    planet_radius, system address or journal body id (deposits_util.get_system, get_body).
    depleted is cleared only by `mined_again_at` newer than the mark; a depleted mark not newer
    than `mined_again_time`, or RETURN_DAYS old, is ignored.
    Details: docs/code.md#deposits_server
    """
    system = deposits_util.get_system(session, fields['system'], fields['system_address'])
    body = deposits_util.get_body(session, system, fields['body'], fields['body_id'])
    material = deposits_util.get_or_add(session, deposits_orm.Material, fields['material'])

    # Without an address: any same-named system's body (plugins before 8.0.0, imports).
    bodies = [body]
    if fields['system_address'] is None:
        bodies = deposits_util.same_named_bodies(session, fields['system'], fields['body'])

    deposit = deposits_util.find_deposit(session, bodies, material,
                                         fields['latitude'], fields['longitude'],
                                         fields['planet_radius'])

    # The match's own rows: an upload without an address may have found another system's.
    if deposit is not None:
        system, body = deposit.system or system, deposit.body

    # Deleted by the admin: a resend does not bring it back.
    if deposit is not None and deposit.deleted_time is not None:
        return 'same'

    created = deposit is None
    if created:
        deposit = deposits_orm.Deposit(system=system, body=body, material=material,
                                       commander=commander, uploaded_time=now)
        session.add(deposit)

    before = None if created else _state(deposit)
    by_spotter = created or deposit.commander_id == commander.id

    # get_system / get_body picked a row without them when sent; no other row has these.
    if fields['system_address'] is not None and system.address is None:
        system.address = fields['system_address']

    if fields['body_id'] is not None and body.journal_id is None:
        body.journal_id = fields['body_id']

    if created:
        deposit.latitude = fields['latitude']
        deposit.longitude = fields['longitude']

    # Position stays the first upload's: two own bookmarks within 120 m would move it
    # back and forth.
    if by_spotter:
        density = deposits_util.lookup(session, deposits_orm.Density, fields['density'])

        deposit.system = system
        deposit.location = fields['location']
        deposit.rigs = fields['rigs']
        deposit.density = density or deposit.density
        deposit.marked_time = fields['marked_at']

        if fields['terrain'] is None:
            deposit.terrain = None
        elif fields['terrain'] is not KEEP:
            deposit.terrain = deposits_util.get_or_add(session, deposits_orm.Terrain,
                                                       fields['terrain'])

    if fields['planet_radius'] and (by_spotter or not deposit.planet_radius):
        deposit.planet_radius = fields['planet_radius']

    # One body, one radius: taken from another deposit of the body, or given to the ones without.
    if body.id is not None:
        if deposit.planet_radius is None:
            deposit.planet_radius = deposits_util.body_radii(session, [body]).get(body.id)
        elif fields['planet_radius']:
            deposits_util.fill_body_radius(session, body, deposit.planet_radius)

    amount = deposits_util.lookup(session, deposits_orm.Amount, fields['amount'])
    deposit.amount = amount or deposit.amount

    _apply_depleted(deposit, commander, fields, now, created)
    session.flush()

    if not created and _state(deposit) == before:
        return 'same'

    deposit.rev = deposits_util.next_rev(session)
    deposit.import_state = deposits_util.lookup(session, deposits_orm.ImportState, 'pending')
    session.flush()

    return 'new' if created else 'changed'


def _clear_depleted(deposit):
    """Active, without the mark's time and name; amount 'Depleted' becomes unread."""
    deposit.depleted = False
    deposit.depleted_time = None
    deposit.depleted_by = None

    if deposit.amount is not None and deposit.amount.name == 'Depleted':
        deposit.amount = None


def lift_old_marks(now):
    """Take off every Depleted mark RETURN_DAYS d old or more (without a time: marked_time
    counts). Each gets a new rev: the team downloads it. Returns the count. Takes WRITE_LOCK."""
    Deposit = deposits_orm.Deposit
    since = sqlalchemy.func.coalesce(Deposit.depleted_time, Deposit.marked_time)
    statement = (sqlalchemy.select(Deposit)
                 .where(Deposit.depleted, Deposit.deleted_time.is_(None),
                        since <= now - datetime.timedelta(days=RETURN_DAYS))
                 .order_by(Deposit.id))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        pending = deposits_util.lookup(session, deposits_orm.ImportState, 'pending')
        rows = session.scalars(statement).all()
        for rev, deposit in enumerate(rows, deposits_util.next_rev(session)):
            _clear_depleted(deposit)
            deposit.rev = rev
            deposit.import_state = pending
        session.commit()

    return len(rows)


def _apply_depleted(deposit, commander, fields, now, created):
    """Set or clear the Depleted mark from one upload (rules: store())."""
    again = fields['mined_again_at']
    marked_at = fields['depleted_at'] or now

    mined_after_mark = bool(again) and (deposit.depleted_time is None
                                        or again > deposit.depleted_time)
    mark_after_mined = deposit.mined_again_time is None or marked_at > deposit.mined_again_time
    old_mark = fields['depleted'] and marked_at <= now - datetime.timedelta(days=RETURN_DAYS)

    # Mined after the Depleted mark (plugin: a ton REGEN_DAYS+ after it):
    # active again, from anyone.
    if not fields['depleted'] and deposit.depleted and mined_after_mark:
        _clear_depleted(deposit)
        deposit.mined_again_time = again

    elif old_mark and not deposit.depleted:
        _clear_depleted(deposit)

    elif fields['depleted'] and not deposit.depleted and mark_after_mined:
        deposit.depleted = True
        deposit.depleted_time = marked_at
        deposit.depleted_by = commander

    elif created:
        deposit.depleted = False


@app.middleware("http")
async def limit_body(request, call_next):
    """413 for a POST over MAX_BODY bytes, 411 for one without Content-Length or with
    Transfer-Encoding (chunked framing wins over Content-Length, RFC 9112 6.3),
    before the body is read."""
    if request.method != 'POST':
        return await call_next(request)

    length = request.headers.get('content-length')
    has_length = length is not None and length.isascii() and length.isdigit()

    if not has_length or 'transfer-encoding' in request.headers:
        return fastapi.responses.JSONResponse({'detail': 'Content-Length required'},
                                              status_code=411)

    if int(length) > MAX_BODY:
        return fastapi.responses.JSONResponse({'detail': f'Body over {MAX_BODY} bytes'},
                                              status_code=413)

    return await call_next(request)


def _over_rate(commander_id):
    """True when this key sent RATE_PER_MIN requests in the last 60 s; counts this one otherwise."""
    now = time.monotonic()

    with _recent_lock:
        times = _recent[commander_id]
        while times and now - times[0] > 60:
            times.popleft()

        if len(times) >= RATE_PER_MIN:
            return True

        times.append(now)
        return False


@app.get("/robots.txt")
def robots():
    """No crawler anywhere: deposits_util.ROBOTS, and ROBOTS of deposits_util.LOCAL."""
    body = deposits_util.ROBOTS + getattr(deposits_util.LOCAL, 'ROBOTS', '')

    return fastapi.responses.PlainTextResponse(body)


@app.get("/health")
def health():
    """Liveness for the admin or a monitor: no key, no data."""
    return {"status": "ok"}


def _check_request(data):
    """The request's (access_key, deposits, after, with_deleted, seen, seen_after, maps,
    maps_after); the key without whitespace around it (pasted along). Raises HTTPException 401,
    400 or 413. `seen`, `seen_after` (plugin 8.7.3), `maps` and `maps_after` (9.0.0) never fail a
    request: not a list / not an integer is logged and read as not sent."""
    access_key = data.get('access_key')
    if isinstance(access_key, str):
        access_key = access_key.strip()

    if not access_key or not isinstance(access_key, str):
        raise fastapi.HTTPException(status_code=401, detail="Missing required field: access_key")

    deposits = data.get('deposits')
    if not isinstance(deposits, list):
        raise fastapi.HTTPException(status_code=400,
                                    detail="Missing required field: deposits (a list)")

    after = data.get('after')
    if after is not None and not _integer(after, MAX_REV):
        raise fastapi.HTTPException(status_code=400,
                                    detail=f"after must be an integer 0..{MAX_REV}")

    if len(deposits) > MAX_BATCH:
        raise fastapi.HTTPException(status_code=413,
                                    detail=f"Over {MAX_BATCH} deposits in one request")

    features = data.get('features')
    with_deleted = isinstance(features, list) and 'deleted' in features

    seen = data.get('seen')
    if seen is not None and not isinstance(seen, list):
        logger.warning('submit: "seen" not a list, ignored')
    seen = seen if isinstance(seen, list) else []
    if len(seen) > MAX_BATCH:
        raise fastapi.HTTPException(status_code=413,
                                    detail=f"Over {MAX_BATCH} seen sets in one request")

    seen_after = data.get('seen_after')
    if seen_after is not None and not _integer(seen_after, MAX_REV):
        logger.warning(f'submit: "seen_after" not an integer 0..{MAX_REV}, ignored')
        seen_after = None

    maps = data.get('maps')
    if maps is not None and not isinstance(maps, list):
        logger.warning('submit: "maps" not a list, ignored')
    maps = maps if isinstance(maps, list) else []
    if len(maps) > MAX_BATCH:
        raise fastapi.HTTPException(status_code=413,
                                    detail=f"Over {MAX_BATCH} map sets in one request")

    maps_after = data.get('maps_after')
    if maps_after is not None and not _integer(maps_after, MAX_REV):
        logger.warning(f'submit: "maps_after" not an integer 0..{MAX_REV}, ignored')
        maps_after = None

    return access_key, deposits, after, with_deleted, seen, seen_after, maps, maps_after


def _new_today(session, commander, now):
    """Fresh new deposits this commander uploaded in the last 24 h."""
    Deposit = deposits_orm.Deposit
    since = now - datetime.timedelta(days=1)
    fresh_since = now - datetime.timedelta(hours=FRESH_HOURS)

    statement = (sqlalchemy.select(sqlalchemy.func.count(Deposit.id))
                 .where(Deposit.commander_id == commander.id,
                        Deposit.uploaded_time > since,
                        sqlalchemy.or_(Deposit.marked_time.is_(None),
                                       Deposit.marked_time > fresh_since)))

    return session.scalar(statement)


def _store_entries(session, commander, deposits, counts, now):
    """Clean and store each entry of a batch, adding to `counts`.
    Returns the number of fresh new deposits."""
    fresh_since = now - datetime.timedelta(hours=FRESH_HOURS)
    fresh = 0

    for index, entry in enumerate(deposits):
        fields, reason = clean_entry(entry)

        if fields is None:
            counts['skipped'] += 1
            logger.warning(f'submit: CMDR {commander.name!r}, entry {index} skipped: {reason}')
            continue

        result = store(session, commander, fields, now)
        counts[result] += 1

        is_fresh = fields['marked_at'] is None or fields['marked_at'] > fresh_since
        if result == 'new' and is_fresh:
            fresh += 1

        if result != 'same':
            logger.info(f'submit: {result} {fields["body"]!r}, {fields["material"]!r}, '
                        f'CMDR {commander.name!r}')

    return fresh


def _store_seen(session, commander, seen, counts, now):
    """Clean and store each seen set, adding to `counts`. Returns the number of new rows."""
    added = 0

    for index, entry in enumerate(seen):
        fields, reason = clean_seen(entry)

        if fields is None:
            counts['skipped'] += 1
            logger.warning(f'submit: CMDR {commander.name!r}, seen {index} skipped: {reason}')
            continue

        rows, result, owner = store_seen(session, commander, fields, now)
        counts[result] += 1
        added += rows

        if owner is not None:
            logger.info(f'submit: seen skipped {fields["body"]!r} loc {fields["location"]}, '
                        f'CMDR {commander.name!r}: location seen by {owner!r}')
        elif result != 'same':
            logger.info(f'submit: seen {result} {fields["body"]!r} loc {fields["location"]}, '
                        f'{len(fields["materials"])} materials, CMDR {commander.name!r}')

    return added


def _store_maps(session, commander, maps, counts, now):
    """Clean and store each map set, adding to `counts` ('centres_skipped': centres another
    commander owns). Returns the number of new sets."""
    added = 0

    for index, entry in enumerate(maps):
        fields, reason = clean_map_set(entry)

        if fields is None:
            counts['skipped'] += 1
            logger.warning(f'submit: CMDR {commander.name!r}, map set {index} skipped: {reason}')
            continue

        result, dropped = store_map_set(session, commander, fields, now)
        counts[result] += 1
        counts['centres_skipped'] += len(dropped)
        added += result == 'new'

        for location, owner in dropped:
            logger.info(f'submit: map centre skipped {fields["body"]!r} loc {location}, '
                        f'CMDR {commander.name!r}: centre set by {owner!r}')

        if result == 'skipped':
            logger.warning(f'submit: CMDR {commander.name!r}, map set {index} skipped: '
                           f'{fields["body"]!r} deleted by the admin')
        elif result != 'same':
            logger.info(f'submit: map {result} {fields["body"]!r}, {len(fields["points"])} '
                        f'points, CMDR {commander.name!r}')

    return added


def _map_sets_today(session, commander, now):
    """Map sets this commander uploaded for the first time in the last 24 h."""
    MapSet = deposits_orm.MapSet
    statement = (sqlalchemy.select(sqlalchemy.func.count(MapSet.id))
                 .where(MapSet.commander_id == commander.id,
                        MapSet.uploaded_time > now - datetime.timedelta(days=1)))

    return session.scalar(statement)


def _token_replaced(session, commander, now):
    """WARN when the commander's upload token is replaced under TOKEN_REPLACED_H h after it was
    issued (expires - TOKEN_DAYS)."""
    UploadToken = deposits_orm.UploadToken
    statement = (sqlalchemy.select(UploadToken.expires)
                 .where(UploadToken.commander_id == commander.id))
    expires = session.scalar(statement)
    if expires is None:
        return

    age = now - (expires - datetime.timedelta(days=deposits_util.TOKEN_DAYS))
    if age < datetime.timedelta(hours=TOKEN_REPLACED_H):
        logger.warning(f'submit: CMDR {commander.name!r} upload token replaced after '
                       f'{int(age.total_seconds() // 60)} min')


def _seen_today(session, commander, now):
    """Seen rows this commander added in the last 24 h."""
    Seen = deposits_orm.Seen
    statement = (sqlalchemy.select(sqlalchemy.func.count(Seen.id))
                 .where(Seen.commander_id == commander.id,
                        Seen.uploaded_time > now - datetime.timedelta(days=1)))

    return session.scalar(statement)


def _write_batch(commander_id, deposits, token, counts, now, seen, seen_counts, maps,
                 map_counts):
    """Store a batch (deposits, seen sets into `seen_counts`, map sets into `map_counts`) under
    WRITE_LOCK, adding to
    `counts`; issue an upload token when the access key was sent (`token` None). Returns
    (commander, issued token or None).
    Raises HTTPException 401 (key disabled since the check), 429 (daily limit), 500.
    Details: docs/code.md#deposits_server
    """
    with WRITE_LOCK, deposits_orm.SessionFactory() as session:
        # Removed or disabled since the key check.
        commander = session.get(deposits_orm.Commander, commander_id)
        if commander is None or not commander.active:
            raise fastapi.HTTPException(status_code=401, detail="Invalid access key")

        new_today = _new_today(session, commander, now)
        seen_today = _seen_today(session, commander, now) if seen else 0
        maps_today = _map_sets_today(session, commander, now) if maps else 0

        try:
            fresh = _store_entries(session, commander, deposits, counts, now)

            if fresh and new_today + fresh > NEW_PER_DAY:
                session.rollback()
                logger.warning(f'submit: CMDR {commander.name!r} over {NEW_PER_DAY} new deposits '
                               f'in 24 h, batch refused')
                raise fastapi.HTTPException(status_code=429, detail="Daily limit of new deposits")

            added = _store_seen(session, commander, seen, seen_counts, now)
            if added and seen_today + added > SEEN_PER_DAY:
                session.rollback()
                logger.warning(f'submit: CMDR {commander.name!r} over {SEEN_PER_DAY} new seen '
                               f'materials in 24 h, batch refused')
                raise fastapi.HTTPException(status_code=429, detail="Daily limit of seen materials")

            new_sets = _store_maps(session, commander, maps, map_counts, now) if maps else 0
            if new_sets and maps_today + new_sets > MAP_SETS_PER_DAY:
                session.rollback()
                logger.warning(f'submit: CMDR {commander.name!r} over {MAP_SETS_PER_DAY} new map '
                               f'sets in 24 h, batch refused')
                raise fastapi.HTTPException(status_code=429, detail="Daily limit of map sets")

            issued = None
            if token is None:
                _token_replaced(session, commander, now)
                issued = deposits_util.issue_token(session, commander, now)

            session.commit()
        except fastapi.HTTPException:
            raise
        except Exception:
            session.rollback()
            logger.exception(f'submit: CMDR {commander.name}, '
                             f'batch of {len(deposits)} rolled back')
            raise fastapi.HTTPException(status_code=500, detail="Server error, batch not stored")

    return commander, issued


@app.post("/submit")
def submit(data: dict):
    """Store a batch, answer counts, a new upload token when the access key was sent,
    and "rev" or with "after" a download page.
    Contract: EDRhinoSpotter docs/UPLOAD.md, README.md.
    Details: docs/code.md#deposits_server
    """
    access_key, deposits, after, with_deleted, seen, seen_after, maps, maps_after = \
        _check_request(data)

    # Key check before WRITE_LOCK: a request with a wrong key never waits for or blocks a write.
    now = _utc(datetime.datetime.now(datetime.timezone.utc))
    with deposits_orm.SessionFactory() as session:
        commander, token = deposits_util.authenticate(session, access_key, now)

    if commander is None:
        logger.warning('submit: refused, key unknown, expired or disabled')
        # A bad paste: access keys are 64 characters (old ones 32), upload tokens about 140.
        spaces = sum(c.isspace() for c in access_key)
        logger.warning(f'submit: refused key has {len(access_key)} characters, {spaces} whitespace')
        raise fastapi.HTTPException(status_code=401, detail="Invalid access key")

    if _over_rate(commander.id):
        logger.warning(f'submit: CMDR {commander.name} over {RATE_PER_MIN} requests/min, refused')
        raise fastapi.HTTPException(status_code=429, detail="Too many requests")

    counts = {'new': 0, 'changed': 0, 'same': 0, 'skipped': 0}
    seen_counts = dict.fromkeys(counts, 0)
    map_counts = {**counts, 'centres_skipped': 0}
    issued = None

    # An empty poll with a token writes nothing: no WRITE_LOCK.
    if deposits or seen or maps or token is None:
        commander, issued = _write_batch(commander.id, deposits, token, counts, now, seen,
                                         seen_counts, maps, map_counts)

    via = 'access key' if token is None else 'upload token'
    logger.info(f'submit: CMDR {commander.name} via {via}{", new upload token" if issued else ""}')

    answer = {"status": "ok", **counts, "features": FEATURES}
    # "seen" is the download list, as "deposits".
    if seen:
        answer['seen_counts'] = seen_counts
    if maps:
        answer['map_counts'] = map_counts
    if issued:
        answer.update(upload_token=issued.token, expires=issued.expires.isoformat() + 'Z')

    # No "rev" on trial: plugins 8.0.0+ ask for no download.
    if deposits_util.on_trial(commander, now):
        return answer

    with deposits_orm.SessionFactory() as session:
        if after is None:
            answer['rev'] = deposits_util.top_rev(session)
        else:
            rev, page, more = changes(session, commander.id, after, with_deleted)
            answer.update(rev=rev, more=more, deposits=page)

            if page:
                logger.info(f'submit: CMDR {commander.name} downloads {len(page)} '
                            f'after rev {after}')

        # Seen rows on their own counter: "seen_rev" tells 8.7.3 there is something to fetch.
        if seen_after is None:
            answer['seen_rev'] = deposits_util.top_seen_rev(session)
        else:
            seen_rev, rows, seen_more = seen_changes(session, commander.id, seen_after)
            answer.update(seen_rev=seen_rev, seen_more=seen_more, seen=rows)

            if rows:
                logger.info(f'submit: CMDR {commander.name} downloads {len(rows)} seen '
                            f'after seen rev {seen_after}')

        # Map sets on their own counter: "map_rev" tells 9.0.0 there is something to fetch.
        if maps_after is None:
            answer['map_rev'] = deposits_util.top_map_rev(session)
        else:
            map_rev, sets, maps_more = map_changes(session, commander.id, maps_after)
            answer.update(map_rev=map_rev, maps_more=maps_more, maps=sets)

            if sets:
                logger.info(f'submit: CMDR {commander.name} downloads {len(sets)} map sets '
                            f'after map rev {maps_after}')

    return answer
