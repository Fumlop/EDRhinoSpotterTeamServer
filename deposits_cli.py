"""
Admin commands for the deposits server db (DEPOSITS_DB, default ed_deposits.db beside this file).

    python deposits_cli.py init [--force]   create the tables; --force drops an existing db's data
    python deposits_cli.py upgrade          older db: add new columns, merge duplicate rows (backup first)
    python deposits_cli.py add NAME [--admin]  new commander (role user, or admin), prints the access key
    python deposits_cli.py list             commanders, active flag, role, first 4 characters of each key
    python deposits_cli.py disable NAME     key refused from now on (401)
    python deposits_cli.py backup           copy the db into backups/ now (the server does it daily)
    python deposits_cli.py import FILE [--check]  deposits from a JSON list of /submit entries; --check stores nothing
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
    if os.path.exists(deposits_orm.DB_FILEPATH) and os.path.getsize(deposits_orm.DB_FILEPATH) and not force:
        sys.exit(f'{deposits_orm.DB_FILEPATH} exists. Use "upgrade" for an older db, '
                 f'or "init --force" to delete its data.')
    deposits_orm.create_tables()
    os.chmod(deposits_orm.DB_FILEPATH, 0o600)           # holds every access key; Linux: owner only
    print(f'Created {deposits_orm.DB_FILEPATH}')


def _merge(rows):
    """Rows of one deposit, oldest first -> the survivor; the others are deleted by the caller.
    Survivor: the first upload (spotter). Key fields from the spotter's newest row, amount from the
    newest row that has one, depleted if any row was, at the earliest depleted_time."""
    survivor = rows[0]
    own = [row for row in rows if row.commander_id == survivor.commander_id][-1]
    for column in ('system_id', 'location', 'latitude', 'longitude', 'planet_radius', 'rigs',
                   'density_id', 'marked_time'):
        setattr(survivor, column, getattr(own, column))
    survivor.amount_id = next((row.amount_id for row in reversed(rows) if row.amount_id), None)
    depleted = [row for row in rows if row.depleted]
    survivor.depleted = bool(depleted)
    survivor.depleted_time = min((row.depleted_time for row in depleted if row.depleted_time), default=None)
    return survivor


def upgrade():
    if not os.path.exists(deposits_orm.DB_FILEPATH):
        sys.exit(f'{deposits_orm.DB_FILEPATH} not found. Use "init" for a new db.')
    missing = deposits_orm.missing_columns()
    print(f'Backup: {deposits_util.backup()}')
    with deposits_orm.engine.begin() as conn:
        for table, column, sql_type in missing:
            conn.execute(sa.text(f'ALTER TABLE {table} ADD COLUMN {column} {sql_type}'))
            print(f'Added {table}.{column}')
        conn.execute(sa.text('CREATE INDEX IF NOT EXISTS ix_deposit_rev ON deposit (rev)'))

    Deposit = deposits_orm.Deposit
    with deposits_orm.SessionFactory() as session:
        rows = session.scalars(sa.select(Deposit).order_by(Deposit.id)).all()
        groups = {}
        for row in rows:
            groups.setdefault((row.body_id, row.material_id), []).append(row)
        removed = 0
        for group in groups.values():
            clusters = []
            for row in group:
                for cluster in clusters:
                    head = cluster[0]
                    if (None not in (row.latitude, row.longitude, head.latitude, head.longitude)
                            and deposits_util.same_spot(row.planet_radius or head.planet_radius,
                                                        row.latitude, row.longitude,
                                                        head.latitude, head.longitude)):
                        cluster.append(row)
                        break
                else:
                    clusters.append([row])
            for cluster in clusters:
                if len(cluster) > 1:
                    _merge(cluster)
                    for row in cluster[1:]:
                        session.delete(row)
                    removed += len(cluster) - 1
        session.flush()
        unnumbered = session.scalars(sa.select(Deposit).where(Deposit.rev.is_(None)).order_by(Deposit.id)).all()
        rev = deposits_util.next_rev(session)
        for row in unnumbered:
            row.rev, rev = rev, rev + 1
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


def list_commanders():
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    with deposits_orm.SessionFactory() as session:
        for commander in session.scalars(sa.select(deposits_orm.Commander).order_by(deposits_orm.Commander.name)):
            state = 'deleted ' if commander.deleted_time else 'active  ' if commander.active else 'disabled'
            trial = '' if not deposits_util.on_trial(commander, now) else f'  upload only, team download {deposits_util.trial_end(commander.trial_until)}'
            print(f'{state}  {commander.role:5}  {commander.name}: {commander.access_key[:4]}...{trial}')


def disable(name):
    with deposits_orm.SessionFactory() as session:
        commander = deposits_util.lookup(session, deposits_orm.Commander, name)
        if commander is None:
            sys.exit(f'no commander "{name}"')
        commander.active = False
        session.commit()
        print(f'{name} disabled')


def _server_up():
    """Whether a server answers /health on HOST:PORT from .env (0.0.0.0 asked on 127.0.0.1), any status."""
    host = deposits_config.get('HOST', '127.0.0.1')
    host = '127.0.0.1' if host in ('0.0.0.0', '::') else f'[{host}]' if ':' in host else host
    try:
        with urllib.request.urlopen(f"http://{host}:{deposits_config.get('PORT', 9000)}/health", timeout=2):
            return True
    except urllib.error.HTTPError:          # 503 under load, 502 from a proxy: a server is there
        return True
    except OSError:
        return False


def import_file(path, check=False):
    """Deposits from `path`, a JSON list of /submit entries with "commander" = spotter, through the
    upload's checks and 100 m matching (deposits_server.clean_entry, store); one transaction. Missing
    commanders are added and their keys printed. `check`: counts only, rolled back, no backup."""
    sys.stdout.reconfigure(errors='replace')     # a name the console cannot show must not lose the keys after commit
    if _server_up():
        sys.exit('The server is running: stop it first (two writers would number rev twice).')
    try:
        with open(path, encoding='utf-8') as f:
            entries = json.load(f)
    except (OSError, ValueError) as exc:
        sys.exit(f'{path}: {exc}')
    if not isinstance(entries, list):
        sys.exit(f'{path}: not a JSON list of deposits')
    import deposits_server                               # FastAPI app built on import: only this command needs it
    if not check:
        print(f'Backup: {deposits_util.backup()}')
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    counts, added, inactive = collections.Counter(), [], {}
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
    print(f"{'Would store' if check else 'Stored'}: {counts['new']} new, {counts['changed']} changed, "
          f"{counts['same']} same, {counts['skipped']} skipped, of {len(entries)}")
    for commander in added:
        print(f"{'Would add' if check else 'Added'} {commander.name}" + ('' if check else f': {commander.access_key}'))
    for name, state in inactive.items():
        print(f'Note: {name} is {state}; their deposits are stored under that name')


def main(argv=None):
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
    args = parser.parse_args(argv)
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
        if not os.path.exists(deposits_orm.DB_FILEPATH):
            sys.exit(f'{deposits_orm.DB_FILEPATH} not found.')
        print(f'Backup: {deposits_util.backup()}')
    elif args.command == 'import':
        if not os.path.exists(deposits_orm.DB_FILEPATH):
            sys.exit(f'{deposits_orm.DB_FILEPATH} not found. Use "init" for a new db.')
        import_file(args.file, args.check)


if __name__ == '__main__':
    main()
