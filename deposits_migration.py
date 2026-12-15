"""A database sent by someone else: one-time upload link, check of the file, folder migration/
beside the db. The server never loads the file; that stays a step of the server admin.
"""
import contextlib
import datetime
import hashlib
import os
import pathlib
import secrets
import shutil
import sqlite3

import deposits_orm
import deposits_util

# Bytes of an uploaded database; 2,500 deposits are about 1 MB.
MAX_FILE = 50 * 1024 * 1024

LINK_H = 24

# setting: '<sha256 of the token> <valid until, naive UTC ISO>'. One link at a time.
LINK = 'migration_link'

FOLDER = os.path.join(os.path.dirname(os.path.abspath(deposits_orm.DB_FILEPATH)), 'migration')


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def make_link():
    """Token of a new upload link; an older one ends."""
    token = secrets.token_urlsafe(32)
    until = _now() + datetime.timedelta(hours=LINK_H)
    value = f'{hashlib.sha256(token.encode()).hexdigest()} {until.isoformat(timespec="seconds")}'

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        session.merge(deposits_orm.Setting(name=LINK, value=value))
        session.commit()

    return token


def _valid(session, token):
    """The setting row `token` opens, or None."""
    row = session.get(deposits_orm.Setting, LINK)
    if row is None:
        return None

    wanted, until = row.value.split()
    given = hashlib.sha256(token.encode()).hexdigest()
    if not secrets.compare_digest(wanted, given) or _now().isoformat() > until:
        return None

    return row


def is_open(token):
    with deposits_orm.SessionFactory() as session:
        return _valid(session, token) is not None


def _counts(path):
    """(commanders, deposits not deleted) of the database file `path`. Raises ValueError when it
    is no team server database."""
    uri = pathlib.Path(path).as_uri() + '?mode=ro&immutable=1'

    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.execute('PRAGMA trusted_schema = OFF')
            # The server makes neither; they would run on the upgrade.
            statement = "SELECT count(*) FROM sqlite_master WHERE type IN ('trigger', 'view')"
            if conn.execute(statement).fetchone()[0]:
                raise ValueError('triggers or views')

            if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('damaged')

            commanders = conn.execute('SELECT count(*) FROM commander').fetchone()[0]
            has_deleted = any(c[1] == 'deleted_time'
                              for c in conn.execute('PRAGMA table_info(deposit)'))
            live = ' WHERE deleted_time IS NULL' if has_deleted else ''
            deposits = conn.execute(f'SELECT count(*) FROM deposit{live}').fetchone()[0]
    except sqlite3.Error as exc:
        # Not its text: that can quote the file, line breaks included, into the log.
        raise ValueError(type(exc).__name__) from exc

    return commanders, deposits


def receive(token, source):
    """Store the open file `source` in FOLDER: (file name, commanders, deposits). The link is used
    up only by success; None when it is no longer valid. Raises ValueError for a wrong file.
    Details: docs/code.md#deposits_migration
    """
    # The file holds every access key; modes ignored on Windows.
    os.makedirs(FOLDER, mode=0o700, exist_ok=True)
    part = os.path.join(FOLDER, f'{secrets.token_hex(8)}.part')

    try:
        # O_BINARY: Windows only, there the default is text mode.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        with os.fdopen(os.open(part, flags, 0o600), 'wb') as target:
            shutil.copyfileobj(source, target)

        commanders, deposits = _counts(part)

        with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
            row = _valid(session, token)
            if row is None:
                return None

            name = f'upload-{_now():%Y%m%d-%H%M%S}.db'
            os.replace(part, os.path.join(FOLDER, name))
            session.delete(row)
            session.commit()
    finally:
        if os.path.exists(part):
            os.remove(part)

    return name, commanders, deposits


def files():
    """(name, bytes) of the databases received, newest first."""
    if not os.path.isdir(FOLDER):
        return []

    names = sorted((n for n in os.listdir(FOLDER) if n.endswith('.db')), reverse=True)

    return [(n, os.path.getsize(os.path.join(FOLDER, n))) for n in names]
