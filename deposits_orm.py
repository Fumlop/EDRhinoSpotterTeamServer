"""
Object Relational Mapper (ORM) classes for the SQLite database used by the deposits_server example.

For more information on SQLAlchemy and its ORM features:
https://docs.sqlalchemy.org/en/21/orm/
"""

# Python std lib
import datetime
import os

# SQLAlchemy
import sqlalchemy
from sqlalchemy import ForeignKey, DateTime, Boolean, Integer, Float, String, Text
import sqlalchemy.orm
from sqlalchemy.orm import Mapped, mapped_column, relationship

import deposits_config


# DEPOSITS_DB overrides the db path (E2E runs, a second server).
_DEFAULT_DB = os.path.join(os.path.dirname(__file__), 'ed_deposits.db')
DB_FILEPATH = deposits_config.get('DEPOSITS_DB', _DEFAULT_DB)

### SQLALCHEMY SETUP ###

engine = sqlalchemy.create_engine(f'sqlite:///{DB_FILEPATH}', echo=False,
                                  connect_args={'timeout': 60})

Declarative_Base = sqlalchemy.orm.declarative_base()

# One session per request or CLI command: `with SessionFactory() as session:`.
SessionFactory = sqlalchemy.orm.sessionmaker(bind=engine, expire_on_commit=False)


def _restrict(target, index=True):
    """Nullable foreign key to `target` ("table.id"), ON DELETE RESTRICT."""
    return mapped_column(ForeignKey(target, ondelete="RESTRICT"), nullable=True, index=index)


## ORM CLASSES ###

class System(Declarative_Base):
    __tablename__ = "system"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Not unique: same-named systems get one row per address (deposits_util.get_system).
    name:           Mapped[str] = mapped_column(String(100), nullable=False, index=True)

    # Journal SystemAddress; None until an upload carries it. UNIQUE allows several NULLs.
    address:        Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Body(Declarative_Base):
    """One row per body of a system row: same-named systems have their own bodies
    (deposits_util.get_body)."""
    __tablename__ = "body"
    __table_args__ = (sqlalchemy.UniqueConstraint('system_id', 'journal_id'),)

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, index=True)

    # None: a body no deposit pointed to at `upgrade` (1.5.0).
    # Not indexed: UNIQUE(system_id, journal_id) leads with it.
    system_id:      Mapped[int | None] = _restrict("system.id", index=False)
    system:         Mapped["System | None"] = relationship("System", foreign_keys=[system_id])

    # Journal BodyID (upload key body_id), 0..MAX_BODY_ID; None until an upload carries it.
    journal_id:     Mapped[int | None] = mapped_column(Integer, nullable=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Material(Declarative_Base):
    __tablename__ = "material"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Density(Declarative_Base):
    __tablename__ = "density"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Amount(Declarative_Base):
    __tablename__ = "amount"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Terrain(Declarative_Base):
    __tablename__ = "terrain"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Role(Declarative_Base):
    __tablename__ = "role"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Commander(Declarative_Base):
    __tablename__ = "commander"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, unique=True)

    # SQLite does not enforce the length: old 32-hex keys stay valid.
    access_key:     Mapped[str] = mapped_column(String(64), nullable=False, unique=True,
                                                index=True)
    active:         Mapped[bool] = mapped_column(Boolean, nullable=False)

    # ROLES; uploads ignore it. NULL only in a db `upgrade` has not finished.
    # Joined: callers read role.name after the session closed.
    role_id:        Mapped[int] = mapped_column(ForeignKey("role.id", ondelete="RESTRICT"),
                                                nullable=False)
    role:           Mapped["Role"] = relationship("Role", foreign_keys=[role_id], lazy="joined")

    # Admin deleted: key replaced, hidden; the name stays on its deposits.
    deleted_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # No download before then; TRIAL_OPEN.
    trial_until:    Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Naive UTC; None: added before 2.2.0.
    added_time:     Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Downloads deposits in blacklisted systems, too.
    gets_blacklisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                   server_default=sqlalchemy.false())

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class AdminLogin(Declarative_Base):
    """Admin page login of a commander with role admin. `password` None: invited, the link
    not used yet.
    Details: docs/code.md#deposits_login"""
    __tablename__ = "admin_login"

    commander_id:   Mapped[int] = mapped_column(ForeignKey("commander.id", ondelete="CASCADE"),
                                                primary_key=True)

    # deposits_login.hash_password.
    password:       Mapped[str | None] = mapped_column(String(200), nullable=True)

    # base32, 160 bit, new with every link; '' once set up without an authenticator app.
    totp_key:       Mapped[str] = mapped_column(String(64), nullable=False)

    # sha256 hex of the link's token; None once used.
    invite:         Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    invite_until:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    commander:      Mapped["Commander"] = relationship("Commander", lazy="joined")


class AdminSession(Declarative_Base):
    """One login of the admin page; kept here so that it outlives a server restart."""
    __tablename__ = "admin_session"

    # sha256 hex of the cookie.
    token:          Mapped[str] = mapped_column(String(64), primary_key=True)

    # None: main login.
    commander_id:   Mapped[int | None] = mapped_column(
        ForeignKey("commander.id", ondelete="CASCADE"), nullable=True)

    # deposits_login._opened_with: password or key changed since: no longer valid.
    opened_with:    Mapped[str] = mapped_column(String(64), nullable=False)
    expires:        Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)


class ImportState(Declarative_Base):
    __tablename__ = "import_state"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Deposit(Declarative_Base):
    """One row per deposit: same body + material within MATCH_DISTANCE_M is the same row.
    `commander` is the spotter (first uploader)."""
    __tablename__ = 'deposit'

    id:                     Mapped[int] = mapped_column(Integer, primary_key=True,
                                                        autoincrement=True, unique=True)

    system_id:              Mapped[int | None] = _restrict("system.id")
    system:                 Mapped["System | None"] = relationship("System",
                                                                   foreign_keys=[system_id])

    body_id:                Mapped[int | None] = _restrict("body.id")
    body:                   Mapped["Body | None"] = relationship("Body", foreign_keys=[body_id])

    material_id:            Mapped[int | None] = _restrict("material.id")
    material:               Mapped["Material | None"] = relationship("Material",
                                                                     foreign_keys=[material_id])

    location:               Mapped[int] = mapped_column(Integer, nullable=True)
    latitude:               Mapped[float] = mapped_column(Float, nullable=True)
    longitude:              Mapped[float] = mapped_column(Float, nullable=True)

    # m; None on old uploads.
    planet_radius:          Mapped[float] = mapped_column(Float, nullable=True)

    density_id:             Mapped[int | None] = _restrict("density.id")
    density:                Mapped["Density | None"] = relationship("Density",
                                                                    foreign_keys=[density_id])

    amount_id:              Mapped[int | None] = _restrict("amount.id")
    amount:                 Mapped["Amount | None"] = relationship("Amount",
                                                                   foreign_keys=[amount_id])

    depleted:               Mapped[bool] = mapped_column(Boolean, nullable=True)
    depleted_time:          Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    # First ton that took depleted off.
    mined_again_time:       Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)
    rigs:                   Mapped[int] = mapped_column(Integer, nullable=True)

    # TERRAINS; the spotter's only.
    terrain_id:             Mapped[int | None] = _restrict("terrain.id", index=False)
    terrain:                Mapped["Terrain | None"] = relationship("Terrain",
                                                                    foreign_keys=[terrain_id])

    # Set with the Depleted mark, cleared with it.
    depleted_by_id:         Mapped[int | None] = _restrict("commander.id", index=False)
    depleted_by:            Mapped["Commander | None"] = relationship(
                                "Commander", foreign_keys=[depleted_by_id])

    commander_id:           Mapped[int | None] = _restrict("commander.id")
    commander:              Mapped["Commander | None"] = relationship(
                                "Commander", foreign_keys=[commander_id])

    marked_time:            Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    import_state_id:        Mapped[int | None] = _restrict("import_state.id")
    import_state:           Mapped["ImportState | None"] = relationship(
                                "ImportState", foreign_keys=[import_state_id])

    # First upload.
    uploaded_time:          Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    # Admin delete; not downloaded, resends ignored.
    deleted_time:           Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    # Raised to max(rev) + 1 on insert and on every change; a client asks for rev > its last.
    rev:                    Mapped[int] = mapped_column(Integer, nullable=True, index=True)

    def __repr__(self):
        return (f'<{self.__class__.__name__} "{self.body.name}" loc:{self.location} '
                f'({self.latitude}, {self.longitude}) {self.material.name}>')


class Seen(Declarative_Base):
    """A material a commander saw at a mining location without a deposit (plugin 8.7.3 "seen"):
    one row per commander, body, location, material. Stored and downloaded, shown nowhere here.
    Live rows at a body + location belong to one commander (store_seen, 2.5.2)."""
    __tablename__ = 'seen'
    __table_args__ = (sqlalchemy.UniqueConstraint('commander_id', 'body_id', 'location',
                                                  'material_id'),)

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    system_id:      Mapped[int | None] = _restrict("system.id")
    system:         Mapped["System | None"] = relationship("System", foreign_keys=[system_id])
    body_id:        Mapped[int | None] = _restrict("body.id", index=False)
    body:           Mapped["Body | None"] = relationship("Body", foreign_keys=[body_id])

    # 1..MAX_LOCATION (deposits_server).
    location:       Mapped[int] = mapped_column(Integer, nullable=False)
    material_id:    Mapped[int | None] = _restrict("material.id", index=False)
    material:       Mapped["Material | None"] = relationship("Material", foreign_keys=[material_id])
    commander_id:   Mapped[int | None] = _restrict("commander.id", index=False)
    commander:      Mapped["Commander | None"] = relationship("Commander",
                                                              foreign_keys=[commander_id])

    # The plugin's saved_at of the set this row came with; naive UTC.
    saved_time:     Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    uploaded_time:  Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)

    # Set when a later set of the commander drops the material; the row stays for the download.
    deleted_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Own counter, not deposit.rev: plugins before 8.7.3 read deposit revs only (seen_rev).
    rev:            Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class MapSet(Declarative_Base):
    """A commander's driven ground on one body (plugin 9.0.0 team maps): every drive point of their
    maps there, and the centre + border of each mining location they set one on. One row per
    commander and body; a new upload replaces it. A centre at a body + location belongs to the
    first commander who sent one (store_map_set)."""
    __tablename__ = 'map_set'
    __table_args__ = (sqlalchemy.UniqueConstraint('commander_id', 'body_id'),)

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    system_id:      Mapped[int | None] = _restrict("system.id")
    system:         Mapped["System | None"] = relationship("System", foreign_keys=[system_id])
    body_id:        Mapped[int | None] = _restrict("body.id", index=False)
    body:           Mapped["Body | None"] = relationship("Body", foreign_keys=[body_id])
    commander_id:   Mapped[int | None] = _restrict("commander.id", index=False)
    commander:      Mapped["Commander | None"] = relationship("Commander",
                                                              foreign_keys=[commander_id])

    # JSON [[lat, lon], ...], 6 decimals; "[]" on a deleted set.
    points:         Mapped[str] = mapped_column(Text, nullable=False)
    # JSON [{"location", "center": [lat, lon], "border_m"}, ...]: only those this commander owns.
    centres:        Mapped[str] = mapped_column(Text, nullable=False)

    # The plugin's saved_at of the set; naive UTC.
    saved_time:     Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    uploaded_time:  Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    # Set by the admin's Delete (page Maps); the row stays for the download.
    deleted_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Map rev of the first upload, never changed: the order plugins paint sets in (earlier wins).
    first_rev:      Mapped[int] = mapped_column(Integer, nullable=False)
    # Own counter (map_rev), not deposit.rev or seen.rev.
    rev:            Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class Blacklist(Declarative_Base):
    """A system whose deposits only commanders with `gets_blacklisted` download
    (deposits_util.blacklisted_systems): by name, by journal SystemAddress, or
    both; at least one is set."""
    __tablename__ = 'blacklist'

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str | None] = mapped_column(String(100), nullable=True)
    address:        Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Naive UTC.
    added_time:     Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)


class UploadToken(Declarative_Base):
    """Short-lived key the server hands out in a 200 answer; the plugin sends it instead of
    the access key."""
    __tablename__ = 'upload_token'

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    commander_id:   Mapped[int] = mapped_column(ForeignKey("commander.id", ondelete="CASCADE"),
                                                nullable=False, index=True)
    commander:      Mapped["Commander"] = relationship("Commander", foreign_keys=[commander_id])

    # Signed, ~150 chars (deposits_util.issue_token); SQLite ignores the length.
    token:          Mapped[str] = mapped_column(String(64), nullable=False, unique=True,
                                                index=True)

    # Naive UTC.
    expires:        Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)


class Setting(Declarative_Base):
    """Server-wide values kept in the db (and its backups): token_secret, db_version."""
    __tablename__ = 'setting'
    name:           Mapped[str] = mapped_column(String(40), primary_key=True)
    value:          Mapped[str] = mapped_column(String(200), nullable=False)


# Release that last changed the schema: setting 'db_version', written by create_tables() and
# upgrade. A db without it is from before 1.5.0.
DB_VERSION = '2.6.0'

# Columns added after the first release of this example: (table, column, SQL type).
# upgrade() adds them.
ADDED_COLUMNS = (('deposit', 'planet_radius', 'FLOAT'),
                 ('deposit', 'rev', 'INTEGER'),
                 ('deposit', 'mined_again_time', 'DATETIME'),
                 ('deposit', 'deleted_time', 'DATETIME'),
                 ('deposit', 'depleted_by_id', 'INTEGER REFERENCES commander(id)'),
                 ('commander', 'deleted_time', 'DATETIME'),
                 ('commander', 'trial_until', 'DATETIME'),
                 ('commander', 'role_id', 'INTEGER REFERENCES role(id)'),
                 ('commander', 'added_time', 'DATETIME'),
                 ('commander', 'gets_blacklisted', 'BOOLEAN NOT NULL DEFAULT 0'),
                 ('deposit', 'terrain_id', 'INTEGER REFERENCES terrain(id)'))

# 1.5.0 (#12, #13): (table, column) moved to role / terrain / system.address.
# upgrade() copies and drops them.
MOVED_COLUMNS = (('deposit', 'system_address'), ('deposit', 'terrain'), ('commander', 'role'))

# Filled by init; another word gets its row with the first upload that has it
# (deposits_server.TERRAIN_WORD).
TERRAINS = ('flat', 'hills')

# Commander.trial_until: upload only until the admin allows the download.
TRIAL_OPEN = datetime.datetime(9999, 12, 31)

# admin: may get a login for the admin page (AdminLogin); upload and download are the same for both.
ROLES = ('user', 'admin')

# Rigs stored at most (2.1.3): a spot fits 6; more were counted or measured, not placed. Uploads
# store 7..99 as this (deposits_server.clean_entry); upgrade caps rows stored before.
MAX_RIGS = 6

LOOKUPS = ((Amount, ('Depleted', 'Low', 'Medium', 'High')),
           (Density, ('Low', 'Medium', 'High')),
           (ImportState, ('pending', 'imported', 'rejected')),
           (Terrain, TERRAINS),
           (Role, ROLES))


### FUNCTIONS ###

def create_tables():
    """Create every table and fill the lookup tables. Drops existing tables first."""
    Declarative_Base.metadata.drop_all(engine)
    Declarative_Base.metadata.create_all(engine)

    with SessionFactory() as session:
        for model, names in LOOKUPS:
            session.add_all(model(name=name) for name in names)

        session.add(Setting(name='db_version', value=DB_VERSION))
        session.commit()


def create_if_empty():
    """create_tables() and mode 600 when the db file is missing or has no tables; True when it
    did. A db with any table is left alone (missing_columns() / upgrade handle older ones)."""
    if not os.path.isdir(os.path.dirname(os.path.abspath(DB_FILEPATH))):
        raise SystemExit(f'DEPOSITS_DB: folder of {DB_FILEPATH} does not exist; '
                         f'create it or fix DEPOSITS_DB in .env')

    if sqlalchemy.inspect(engine).get_table_names():
        return False

    create_tables()

    # Holds every access key; Linux: owner only.
    os.chmod(DB_FILEPATH, 0o600)

    return True


def missing_columns(bind=engine):
    """ADDED_COLUMNS entries the db behind `bind` (engine, or upgrade's connection) does not
    have yet. Raises SystemExit when the db has no tables."""
    inspector = sqlalchemy.inspect(bind)
    tables = {table for table, _, _ in ADDED_COLUMNS}

    if not tables <= set(inspector.get_table_names()):
        raise SystemExit(f'{DB_FILEPATH} has no deposit table: '
                         f'run "python deposits_cli.py init" first')

    have = {table: {column['name'] for column in inspector.get_columns(table)}
            for table in tables}

    return [entry for entry in ADDED_COLUMNS if entry[1] not in have[entry[0]]]


def pending_upgrade():
    """What `upgrade` still has to do, one short text each; empty when the db is current.
    Raises SystemExit when the db has no tables (missing_columns)."""
    todo = [f'add {table}.{column}' for table, column, _ in missing_columns()]
    inspector = sqlalchemy.inspect(engine)
    tables = set(inspector.get_table_names())

    todo += [f'create {model.__tablename__}' for model, _ in LOOKUPS
             if model.__tablename__ not in tables]

    for model in (Seen, MapSet):
        if model.__tablename__ not in tables:
            todo.append(f'create {model.__tablename__}')

    if 'address' not in {column['name'] for column in inspector.get_columns('system')}:
        todo.append('rebuild system with address')

    if 'journal_id' not in {column['name'] for column in inspector.get_columns('body')}:
        todo.append('rebuild body with system_id, journal_id')

    for table, column in MOVED_COLUMNS:
        if column in {c['name'] for c in inspector.get_columns(table)}:
            todo.append(f'move {table}.{column}')

    over = sqlalchemy.text('SELECT count(*) FROM deposit WHERE rigs > :top')
    with engine.connect() as conn:
        if conn.execute(over, {'top': MAX_RIGS}).scalar():
            todo.append(f'rigs over {MAX_RIGS} stored as {MAX_RIGS}')

    version = db_version(engine)
    if version != DB_VERSION:
        todo.append(f'db_version {version or "before 1.5.0"} -> {DB_VERSION}')

    return todo


def db_version(bind):
    """setting 'db_version' of the db behind `bind` (engine or connection), or None."""
    if 'setting' not in sqlalchemy.inspect(bind).get_table_names():
        return None

    statement = sqlalchemy.text("SELECT value FROM setting WHERE name = 'db_version'")
    if isinstance(bind, sqlalchemy.engine.Engine):
        with bind.connect() as conn:
            return conn.execute(statement).scalar()

    return bind.execute(statement).scalar()
