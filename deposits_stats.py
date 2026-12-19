"""What the team found: latest finds, find of the day, spots per material. For deposits_admin."""
import typing

import sqlalchemy as sa

import deposits_orm

# Average worth, Cr/t, of every material of deposits_server.MATERIALS. Copied from the plugin, keep
# in step: `median` of mining_sheet.json (2026-12-17), Bromellite from rs_core/grounds.UNSHEETED.
WORTH = {
    'Alexandrite': 205501, 'Bastnasite': 67451, 'Bromellite': 33396, 'Copper': 525,
    'Deuterium': 34938, 'Diamond': 105166, 'Gold': 44707, 'Grandidierite': 186152,
    'Haematite': 2316, 'Helium': 85617, 'Helium-3': 80084, 'Iridium': 180136, 'Jadeite': 28816,
    'Lithium': 2254, 'Low Temp Diamonds': 110592, 'Magnesite': 32729,
    'Methanol Monohydrate Crystals': 2379, 'Monazite': 207586, 'Olivine': 26923, 'Osmium': 46293,
    'Palladium': 53704, 'Periclase Dunite': 156402, 'Platinum': 58114, 'Quartz Pyroxenite': 39824,
    'Rhodplumsite': 175916, 'Ruby': 86189, 'Samarium': 25922, 'Sapphire': 98291,
    'Serendibite': 163234, 'Silver': 33775, 'Tantalum': 14814, 'Thorium': 12332,
    'Thortveitite': 156402, 'Titanium': 4905, 'Tritium': 53566, 'Uraninite': 2401, 'Uranium': 7881,
    'Water': 615}

# Rig counts told apart; the last one holds more, too.
MOST_RIGS = 6

# Lines of the latest finds.
LATEST = 5


class Spots(typing.NamedTuple):
    """Live deposits of one material: `rigs[n]` with n rigs, `rigs[0]` without a rig count."""
    material: str
    rigs: list

    @property
    def total(self):
        return sum(self.rigs)


def _found():
    """Column: when a deposit was found, the mark; without one, the upload."""
    Deposit = deposits_orm.Deposit

    return sa.func.coalesce(Deposit.marked_time, Deposit.uploaded_time)


def _finds(now):
    """Statement: live deposits, newest first; none found after `now` (a clock that runs ahead)."""
    Deposit = deposits_orm.Deposit
    found = _found()

    return (sa.select(Deposit.id, Deposit.rigs, found.label('found'),
                      deposits_orm.Commander.name.label('commander'),
                      deposits_orm.Material.name.label('material'),
                      deposits_orm.Body.name.label('body'))
            .outerjoin(Deposit.commander)
            .outerjoin(Deposit.material)
            .outerjoin(Deposit.body)
            .where(Deposit.deleted_time.is_(None))
            .where(found <= now)
            .order_by(found.desc(), Deposit.id.desc()))


def latest(session, now):
    """The newest LATEST finds."""
    statement = _finds(now).limit(LATEST)

    return session.execute(statement).all()


def value(find):
    """Rigs x average worth of the material."""
    return find.rigs * WORTH[find.material]


def find_of_the_day(session, now):
    """The find with the highest value() of the newest day (UTC) that has one; of equal ones
    the one found first. None without any."""
    statement = (_finds(now)
                 .where(deposits_orm.Deposit.rigs > 0)
                 .where(deposits_orm.Material.name.in_(WORTH)))
    newest = session.execute(statement.limit(1)).first()
    if newest is None:
        return None

    day = newest.found.replace(hour=0, minute=0, second=0, microsecond=0)
    finds = session.execute(statement.where(_found() >= day)).all()

    return max(reversed(finds), key=value)


def by_material(session):
    """([Spots] of every material with a live deposit, most first; number of depleted ones)."""
    Deposit = deposits_orm.Deposit
    name = deposits_orm.Material.name
    statement = (sa.select(name, Deposit.rigs, Deposit.depleted, sa.func.count(Deposit.id))
                 .join(Deposit.material)
                 .where(Deposit.deleted_time.is_(None))
                 .group_by(name, Deposit.rigs, Deposit.depleted))

    materials = {}
    gone = 0
    for material, rigs, depleted, count in session.execute(statement):
        spots = materials.setdefault(material, Spots(material, [0] * (MOST_RIGS + 1)))
        spots.rigs[min(max(rigs or 0, 0), MOST_RIGS)] += count
        gone += count if depleted else 0

    return sorted(materials.values(), key=lambda spots: (-spots.total, spots.material)), gone
