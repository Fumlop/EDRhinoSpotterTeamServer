"""
Admin commands for the deposits server db (DEPOSITS_DB, default ed_deposits.db beside this file).

    python deposits_cli.py init [--force]   create the tables; --force drops an existing db's data
    python deposits_cli.py upgrade          older db: new tables and columns, moved columns,
                                            merge duplicate rows (backup first)
    python deposits_cli.py add NAME [--admin]  new commander (role user, or admin),
                                            prints the access key
    python deposits_cli.py list             commanders, active flag, role,
                                            first 4 characters of each key
    python deposits_cli.py disable NAME     key refused from now on (401)
    python deposits_cli.py backup           copy the db into backups/ now (the server does it daily)
    python deposits_cli.py import FILE [--check]  deposits from a JSON list of /submit entries;
                                            --check stores nothing
"""
import argparse
import collections
import datetime
import json
import os
import sys
import urllib.error
import urllib.request

import sqlalchemy as sa

import deposits_config
import deposits_orm
import deposits_util


def init(force):
    db = deposits_orm.DB_FILEPATH
    if os.path.exists(db) and os.path.getsize(db) and not force:
        sys.exit(f'{db} exists. Use "upgrade" for an older db, '
                 f'or "init --force" to delete its data.')

    deposits_orm.create_tables()

    # Holds every access key; Linux: owner only.
    os.chmod(db, 0o600)

    print(f'Created {db}')


def _merge(rows):
    """Rows of one deposit, oldest first -> the survivor; the others are deleted by the caller.
    Survivor: the first upload (spotter). Key fields from the spotter's newest row, amount from
    the newest row that has one, depleted if any row was, at the earliest depleted_time."""
    survivor = rows[0]
    own = [row for row in rows if row.commander_id == survivor.commander_id][-1]

    for column in ('system_id', 'location', 'latitude', 'longitude', 'planet_radius', 'rigs',
                   'density_id', 'marked_time'):
        setattr(survivor, column, getattr(own, column))

    survivor.amount_id = next((row.amount_id for row in reversed(rows) if row.amount_id), None)

    depleted = [row for row in rows if row.depleted]
    depleted_times = [row.depleted_time for row in depleted if row.depleted_time]
    survivor.depleted = bool(depleted)
    survivor.depleted_time = min(depleted_times, default=None)

    return survivor


def _same_deposit(row, head):
    """Whether `row` is the deposit of cluster head `head` (deposits_util.same_spot)."""
    if None in (row.latitude, row.longitude, head.latitude, head.longitude):
        return False

    radius = row.planet_radius or head.planet_radius

    return deposits_util.same_spot(radius, row.latitude, row.longitude,
                                   head.latitude, head.longitude)


def _clusters(group):
    """Rows of one body + material, oldest first -> lists of rows that are one deposit."""
    clusters = []

    for row in group:
        cluster = next((c for c in clusters if _same_deposit(row, c[0])), None)

        if cluster is None:
            clusters.append([row])
        else:
            cluster.append(row)

    return clusters


def _merge_duplicates(session, rows):
    """Merge rows that are one deposit; returns the number of rows removed."""
    groups = {}
    for row in rows:
        groups.setdefault((row.body_id, row.material_id), []).append(row)

    removed = 0
    for group in groups.values():
        for cluster in _clusters(group):
            if len(cluster) < 2:
                continue

            _merge(cluster)
            for row in cluster[1:]:
                session.delete(row)
            removed += len(cluster) - 1

    return removed


def _columns(conn, table):
    """Column names of `table`."""
    statement = f'PRAGMA table_info({table})'

    return {row[1] for row in conn.exec_driver_sql(statement)}


def _rebuild(conn, model, copied):
    """Recreate `model`'s table as the ORM defines it, keeping ids and the `copied` columns.
    legacy_alter_table: the rename leaves other tables' REFERENCES on the old name."""
    table = model.__tablename__
    conn.exec_driver_sql('PRAGMA legacy_alter_table = ON')
    conn.exec_driver_sql(f'ALTER TABLE {table} RENAME TO {table}_old')
    model.__table__.create(conn)

    statement = f'INSERT INTO {table} ({copied}) SELECT {copied} FROM {table}_old'
    conn.exec_driver_sql(statement)
    conn.exec_driver_sql(f'DROP TABLE {table}_old')
    conn.exec_driver_sql('PRAGMA legacy_alter_table = OFF')
    print(f'Rebuilt {table}')


def _insert_id(conn, statement, values):
    """Run an INSERT; the new row's id."""
    conn.exec_driver_sql(statement, values)

    return conn.exec_driver_sql('SELECT last_insert_rowid()').scalar()


def _split_systems(conn):
    """deposit.system_address -> system.address. A system row whose deposits carry 2+ addresses
    is split: one row per address, same name; a deposit goes to the row of its address. An
    address already on a row of another name takes the deposit to that row (counted)."""
    names = dict(conn.exec_driver_sql('SELECT id, name FROM system').fetchall())
    owner, filled, split, moved, renamed = {}, 0, 0, 0, 0
    addressed = set()

    statement = ('SELECT id, system_id, system_address FROM deposit '
                 'WHERE system_id IS NOT NULL AND system_address IS NOT NULL ORDER BY id')
    for deposit_id, system_id, address in conn.exec_driver_sql(statement).fetchall():
        target = owner.get(address)

        if target is None and system_id not in addressed:
            statement = 'UPDATE system SET address = ? WHERE id = ?'
            conn.exec_driver_sql(statement, (address, system_id))
            target = system_id
            addressed.add(system_id)
            filled += 1
        elif target is None:
            statement = 'INSERT INTO system (name, address) VALUES (?, ?)'
            target = _insert_id(conn, statement, (names[system_id], address))
            names[target] = names[system_id]
            split += 1

        owner[address] = target
        renamed += names[target] != names[system_id]

        if target != system_id:
            statement = 'UPDATE deposit SET system_id = ? WHERE id = ?'
            conn.exec_driver_sql(statement, (target, deposit_id))
            moved += 1

    print(f'Systems: {filled} addresses filled, {split} same-named systems split off, '
          f'{moved} deposits moved to them')

    if renamed:
        print(f'Systems: {renamed} deposits joined the system of their address under '
              f'another name')


def _place_bodies(conn):
    """body.system_id from the deposits on it. A body used in 2+ system rows is split: one row
    per system row, same name. Bodies no deposit uses keep system_id NULL."""
    names = dict(conn.exec_driver_sql('SELECT id, name FROM body').fetchall())
    owner, placed, split, moved = {}, 0, 0, 0
    placed_ids = set()

    statement = ('SELECT id, body_id, system_id FROM deposit '
                 'WHERE body_id IS NOT NULL AND system_id IS NOT NULL ORDER BY id')
    for deposit_id, body_id, system_id in conn.exec_driver_sql(statement).fetchall():
        target = owner.get((body_id, system_id))

        if target is None and body_id not in placed_ids:
            statement = 'UPDATE body SET system_id = ? WHERE id = ?'
            conn.exec_driver_sql(statement, (system_id, body_id))
            target = body_id
            placed_ids.add(body_id)
            placed += 1
        elif target is None:
            statement = 'INSERT INTO body (name, system_id) VALUES (?, ?)'
            target = _insert_id(conn, statement, (names[body_id], system_id))
            split += 1

        owner[(body_id, system_id)] = target

        if target != body_id:
            statement = 'UPDATE deposit SET body_id = ? WHERE id = ?'
            conn.exec_driver_sql(statement, (target, deposit_id))
            moved += 1

    print(f'Bodies: {placed} given their system, {split} split off per system, '
          f'{moved} deposits moved to them')


def _move_lookups(conn):
    """deposit.terrain -> terrain_id, commander.role -> role_id; a commander without a known
    role gets user."""
    if 'terrain' in _columns(conn, 'deposit'):
        statement = ('UPDATE deposit SET terrain_id = '
                     '(SELECT id FROM terrain WHERE terrain.name = deposit.terrain) '
                     'WHERE terrain IS NOT NULL')
        conn.exec_driver_sql(statement)

    if 'role' in _columns(conn, 'commander'):
        statement = ('UPDATE commander SET role_id = '
                     '(SELECT id FROM role WHERE role.name = commander.role) '
                     'WHERE role_id IS NULL')
        conn.exec_driver_sql(statement)

    statement = ("UPDATE commander SET role_id = (SELECT id FROM role WHERE name = 'user') "
                 'WHERE role_id IS NULL')
    unknown = conn.exec_driver_sql(statement).rowcount

    if unknown:
        print(f'Commanders without a known role set to user: {unknown}')


def _migrate(conn):
    """Schema of this release on an older db: new tables and lookups, new columns, system and
    body rebuilt with their keys, MOVED_COLUMNS copied and dropped, db_version. Runs in the
    caller's transaction."""
    before = deposits_orm.db_version(conn)
    deposits_orm.Declarative_Base.metadata.create_all(conn)

    for model, names in deposits_orm.LOOKUPS:
        statement = f'INSERT OR IGNORE INTO {model.__tablename__} (name) VALUES (?)'
        for name in names:
            conn.exec_driver_sql(statement, (name,))

    for table, column, sql_type in deposits_orm.missing_columns(conn):
        conn.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {column} {sql_type}')
        print(f'Added {table}.{column}')

    conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_deposit_rev ON deposit (rev)')

    if 'address' not in _columns(conn, 'system'):
        _rebuild(conn, deposits_orm.System, 'id, name')

    if 'system_address' in _columns(conn, 'deposit'):
        _split_systems(conn)

    if 'journal_id' not in _columns(conn, 'body'):
        _rebuild(conn, deposits_orm.Body, 'id, name')
        _place_bodies(conn)

    _move_lookups(conn)

    # ALTER TABLE DROP COLUMN: SQLite 3.35+.
    for table, column in deposits_orm.MOVED_COLUMNS:
        if column in _columns(conn, table):
            conn.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN {column}')
            print(f'Moved and dropped {table}.{column}')

    statement = "INSERT OR REPLACE INTO setting (name, value) VALUES ('db_version', ?)"
    conn.exec_driver_sql(statement, (deposits_orm.DB_VERSION,))

    if before != deposits_orm.DB_VERSION:
        print(f'db_version: {before or "before 1.5.0"} -> {deposits_orm.DB_VERSION}')


def upgrade():
    """Details: docs/code.md#deposits_cli"""
    db = deposits_orm.DB_FILEPATH
    if not os.path.exists(db):
        sys.exit(f'{db} not found. Use "init" for a new db.')

    # SystemExit on a db without tables, before the backup.
    deposits_orm.missing_columns()
    print(f'Backup: {deposits_util.backup()}')

    # AUTOCOMMIT + explicit BEGIN: pysqlite commits before DDL on its own; this keeps every
    # ALTER/CREATE/DROP of _migrate in one transaction.
    autocommit = deposits_orm.engine.execution_options(isolation_level='AUTOCOMMIT')
    with autocommit.connect() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        try:
            _migrate(conn)
        except BaseException:
            conn.exec_driver_sql('ROLLBACK')
            raise
        conn.exec_driver_sql('COMMIT')

    Deposit = deposits_orm.Deposit
    with deposits_orm.SessionFactory() as session:
        statement = sa.select(Deposit).order_by(Deposit.id)
        rows = session.scalars(statement).all()

        removed = _merge_duplicates(session, rows)
        session.flush()

        statement = sa.select(Deposit).where(Deposit.rev.is_(None)).order_by(Deposit.id)
        unnumbered = session.scalars(statement).all()

        rev = deposits_util.next_rev(session)
        for row in unnumbered:
            row.rev = rev
            rev += 1

        session.commit()

    print(f'Merged duplicates: {removed} rows removed, {len(rows) - removed} deposits, '
          f'{len(unnumbered)} given a rev')


def add(name, role='user'):
    with deposits_orm.SessionFactory() as session:
        try:
            commander = deposits_util.add_commander(session, name, role)
        except ValueError as exc:
            sys.exit(str(exc))

        session.commit()
        print(f'{commander.name}: {commander.access_key}')


def _commander_line(commander, now):
    """One line of `list`: state, role, name, first 4 characters of the key, trial."""
    if commander.deleted_time:
        state = 'deleted '
    elif commander.active:
        state = 'active  '
    else:
        state = 'disabled'

    trial = ''
    if deposits_util.on_trial(commander, now):
        trial = f'  upload only, team download {deposits_util.trial_end(commander.trial_until)}'

    key = commander.access_key[:4]

    return f'{state}  {commander.role.name:5}  {commander.name}: {key}...{trial}'


def list_commanders():
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    Commander = deposits_orm.Commander

    with deposits_orm.SessionFactory() as session:
        statement = sa.select(Commander).order_by(Commander.name)

        for commander in session.scalars(statement):
            print(_commander_line(commander, now))


def disable(name):
    with deposits_orm.SessionFactory() as session:
        commander = deposits_util.lookup(session, deposits_orm.Commander, name)
        if commander is None:
            sys.exit(f'no commander "{name}"')

        commander.active = False
        session.commit()
        print(f'{name} disabled')


def _server_up():
    """Whether a server answers /health on HOST:PORT from .env (0.0.0.0 asked on 127.0.0.1),
    any status."""
    host = deposits_config.get('HOST', '127.0.0.1')
    if host in ('0.0.0.0', '::'):
        host = '127.0.0.1'
    elif ':' in host:
        host = f'[{host}]'

    url = f"http://{host}:{deposits_config.get('PORT', 9000)}/health"

    try:
        with urllib.request.urlopen(url, timeout=2):
            return True
    except urllib.error.HTTPError:
        # 503 under load, 502 from a proxy: a server is there.
        return True
    except OSError:
        return False


def _read_entries(path):
    """The JSON list in `path`; exits naming the file when it cannot be read or is no list."""
    try:
        with open(path, encoding='utf-8') as f:
            entries = json.load(f)
    except (OSError, ValueError) as exc:
        sys.exit(f'{path}: {exc}')

    if not isinstance(entries, list):
        sys.exit(f'{path}: not a JSON list of deposits')

    return entries


def import_file(path, check=False):
    """Deposits from `path`, a JSON list of /submit entries with "commander" = spotter, through
    the upload's checks and 100 m matching (deposits_server.clean_entry, store); one transaction.
    Missing commanders are added and their keys printed.
    `check`: counts only, rolled back, no backup.
    Details: docs/code.md#deposits_cli
    """
    # A name the console cannot show must not lose the keys after commit.
    sys.stdout.reconfigure(errors='replace')

    if _server_up():
        sys.exit('The server is running: stop it first (two writers would number rev twice).')

    entries = _read_entries(path)

    # FastAPI app built on import: only this command needs it.
    import deposits_server

    if not check:
        print(f'Backup: {deposits_util.backup()}')

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    counts = collections.Counter()
    added = []
    inactive = {}

    with deposits_orm.SessionFactory() as session:
        for index, entry in enumerate(entries):
            fields, reason = deposits_server.clean_entry(entry)
            name = entry.get('commander') if isinstance(entry, dict) else None

            if fields is not None and not deposits_server._name(name):
                fields, reason = None, 'commander not a name'

            if fields is None:
                counts['skipped'] += 1
                print(f'entry {index} skipped: {reason}')
                continue

            commander = deposits_util.lookup(session, deposits_orm.Commander, name.strip())

            if commander is None:
                commander = deposits_util.add_commander(session, name.strip())
                added.append(commander)
            elif commander.deleted_time or not commander.active:
                inactive[commander.name] = 'deleted' if commander.deleted_time else 'disabled'

            counts[deposits_server.store(session, commander, fields, now)] += 1

        if check:
            session.rollback()
        else:
            session.commit()

    verb = 'Would store' if check else 'Stored'
    print(f"{verb}: {counts['new']} new, {counts['changed']} changed, "
          f"{counts['same']} same, {counts['skipped']} skipped, of {len(entries)}")

    for commander in added:
        if check:
            print(f'Would add {commander.name}')
        else:
            print(f'Added {commander.name}: {commander.access_key}')

    for name, state in inactive.items():
        print(f'Note: {name} is {state}; their deposits are stored under that name')


def _parser():
    parser = argparse.ArgumentParser(description='Deposits server admin')
    commands = parser.add_subparsers(dest='command', required=True)

    commands.add_parser('init').add_argument('--force', action='store_true')
    commands.add_parser('upgrade')

    adding = commands.add_parser('add')
    adding.add_argument('name')
    adding.add_argument('--admin', action='store_true')

    commands.add_parser('list')
    commands.add_parser('disable').add_argument('name')
    commands.add_parser('backup')

    importing = commands.add_parser('import')
    importing.add_argument('file')
    importing.add_argument('--check', action='store_true')

    return parser


def _require_db(hint=''):
    """Exit when the db file does not exist."""
    if not os.path.exists(deposits_orm.DB_FILEPATH):
        sys.exit(f'{deposits_orm.DB_FILEPATH} not found.{hint}')


def main(argv=None):
    args = _parser().parse_args(argv)

    if args.command == 'init':
        init(args.force)
    elif args.command == 'upgrade':
        upgrade()
    elif args.command == 'add':
        add(args.name, 'admin' if args.admin else 'user')
    elif args.command == 'list':
        list_commanders()
    elif args.command == 'disable':
        disable(args.name)
    elif args.command == 'backup':
        _require_db()
        print(f'Backup: {deposits_util.backup()}')
    elif args.command == 'import':
        _require_db(' Use "init" for a new db.')
        import_file(args.file, args.check)


if __name__ == '__main__':
    main()
