"""E2E harness: this team server driven by the real RhinoSpotter plugin. Checks and blind spots: deposits_server.md.

Run with the plugin's Python (3.13, requests):  python e2e/deposits_server_e2e.py
Needs: .venv in this repo with requirements.txt; the plugin checkout (github.com/Fumlop/EDRhinoSpotter) in
PLUGIN_DIR, default %LOCALAPPDATA%/EDMarketConnector/plugins/RhinoSpotter; the plugin's live db (copied, never written).
Writes e2e/out/<harness>/report.txt, server.log, upload.log (gitignored: holds a db copy). Exit code 1 on a failure.
"""

import collections
import datetime
import json
import logging
import math
import os
import e2eout
import pathlib
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import types

if __name__ != "__main__":
    sys.exit("deposits_server_e2e.py is a test script, not the server. Test: python e2e/deposits_server_e2e.py; "
             "server: uvicorn deposits_server:app, from the repo root")

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE = os.path.dirname(HERE)                         # this server repo
PLUGIN = os.environ.get("PLUGIN_DIR") or os.path.join(os.environ["LOCALAPPDATA"], "EDMarketConnector", "plugins", "RhinoSpotter")
if not os.path.exists(os.path.join(PLUGIN, "rs_core", "upload.py")):
    sys.exit(f"RhinoSpotter plugin not found in {PLUGIN}: set PLUGIN_DIR to its checkout")
VPY = os.environ.get("DEPOSITS_VPY") or os.path.join(EXAMPLE, ".venv", "Scripts", "python.exe")   # DEPOSITS_VPY: another server Python
OUT = e2eout.fresh(__file__)
LIVE_ROOT = os.path.join(os.environ["LOCALAPPDATA"], "RhinoSpotter")
LIVE_DB = os.path.join(LIVE_ROOT, "db", "rhinospotter.db")
LIVE_UPLOAD = os.path.join(LIVE_ROOT, "upload_data.json")
OLD_REV = "af87972"                     # the example before 8.0.0 (EDRhinoSpotter 13fa24c, examples/deposits_server)
os.makedirs(os.path.join(OUT, "RhinoSpotter", "db"))
shutil.copy(LIVE_DB, os.path.join(OUT, "RhinoSpotter", "db", "rhinospotter.db"))
live_before = {p: os.stat(p) for p in (LIVE_DB, LIVE_UPLOAD) if os.path.exists(p)}
os.environ["LOCALAPPDATA"] = OUT
sys.path.insert(0, PLUGIN)
sys.stdout.reconfigure(encoding="utf-8")

import requests                                          # noqa: E402


class Config:
    """EDMC's config as far as rs_core.upload reads it."""

    def __init__(self):
        self.values = {}

    def get_str(self, key, default=None):
        return self.values.get(key, default)

    def get_bool(self, key, default=False):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


sys.modules["config"] = types.SimpleNamespace(config=Config())

import rs_api                                            # noqa: E402
from rs_core import database                             # noqa: E402
from rs_core import spotcard                             # noqa: E402
from rs_core import spotmark                             # noqa: E402
from rs_core import upload                               # noqa: E402
from rs_core import cards                                # noqa: E402
from rs_core import team                                 # noqa: E402

assert database.PATH.startswith(OUT), database.PATH
logging.getLogger().handlers.clear()
logging.getLogger().addHandler(logging.FileHandler(os.path.join(OUT, "upload.log"), encoding="utf-8"))
logging.getLogger().setLevel(logging.INFO)
config = upload.config
upload.NEW_BOOKMARKS_CHECK_INTERVAL = 0.5    # s
lines, failed = [], 0
servers = []


def check(name, ok, detail=""):
    global failed
    failed += not ok
    line = f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else "")
    lines.append(line)
    print(line, flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def log_dir(log_name):
    """LOG_DIR of the server started with `log_name`."""
    return os.path.join(OUT, log_name + ".d")


def log_text(log_name):
    """What that server logged: its console output (start, crash), then its log files."""
    folder = log_dir(log_name)
    names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    text = ""
    for path in [os.path.join(OUT, log_name)] + [os.path.join(folder, name) for name in names]:
        with open(path, encoding="utf-8") as f:
            text += f.read()
    return text


def start_server(cwd, env, log_name):
    """uvicorn deposits_server:app from `cwd` on a free port; the base URL once /health or / answers."""
    port = free_port()
    env = dict(env, LOG_DIR=log_dir(log_name))              # never the repo's logs/
    log = open(os.path.join(OUT, log_name), "a", encoding="utf-8")
    proc = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--host", "127.0.0.1",
                             "--port", str(port)], cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
    servers.append(proc)
    base = f"http://127.0.0.1:{port}"

    def up():
        try:
            requests.get(base + "/docs", timeout=0.5)
            return True
        except requests.RequestException:
            return False
    if not wait_for(up, 20):
        raise RuntimeError(f"server in {cwd} did not start, see {log_name}")
    return proc, base


def stop_server(proc):
    proc.terminate()
    proc.wait(10)


def cli(*args, env):
    """deposits_cli.py with the venv; (exit code, stdout + stderr)."""
    done = subprocess.run([VPY, "deposits_cli.py", *args], cwd=EXAMPLE, env=env,
                          capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def rows(db):
    """Server deposits: dicts with body, material, lat, lon, radius, rigs, depleted, spotter, density, amount, rev."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cols = {c[1] for c in conn.execute("PRAGMA table_info(deposit)")}
    extra = ", d.planet_radius, d.rev" if "rev" in cols else ", NULL, NULL"
    found = [dict(zip(("id", "body", "material", "lat", "lon", "rigs", "depleted", "spotter", "density",
                       "amount", "radius", "rev"), r))
             for r in conn.execute(
                 "SELECT d.id, b.name, m.name, d.latitude, d.longitude, d.rigs, d.depleted, c.name, dn.name, a.name"
                 + extra + " FROM deposit d JOIN body b ON b.id = d.body_id JOIN material m ON m.id = d.material_id"
                 " LEFT JOIN commander c ON c.id = d.commander_id LEFT JOIN density dn ON dn.id = d.density_id"
                 " LEFT JOIN amount a ON a.id = d.amount_id ORDER BY d.id")]
    conn.close()
    return found


def metres(radius, a_lat, a_lon, b_lat, b_lon):
    """Haversine, written here independently of deposits_util."""
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b_lon - a_lon) / 2) ** 2)
    return 2 * radius * math.asin(math.sqrt(h))


def near(radius, a_lat, a_lon, b_lat, b_lon):
    if radius:
        return metres(radius, a_lat, a_lon, b_lat, b_lon) <= 100.0
    return (round(a_lat, 4), round(a_lon, 4)) == (round(b_lat, 4), round(b_lon, 4))


def row_of(bookmark, table):
    """The server rows a bookmark maps to: same body + material within 100 m."""
    return [r for r in table if r["body"] == bookmark["body"] and r["material"] == bookmark["material"]
            and near(bookmark["planet_radius"] or r["radius"], bookmark["latitude"], bookmark["longitude"],
                     r["lat"], r["lon"])]


def sent():
    """Bookmarks with a checksum in upload_data.json (uploaded), 0 without the file."""
    try:
        data = json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))
        return len(data.get("uploaded_bookmark_checksums") or {})
    except (OSError, ValueError):
        return 0


def plugin_upload(url, key, fresh=True, timeout=60, until=None):
    """One plugin upload round as `key`; fresh: upload_data.json deleted first. The panel status line.
    `until`: also done when it returns True (status can end on 429: idle checks every 0.5 s are 120/min)."""
    if fresh and upload.UPLOAD_DATA_FILEPATH.exists():
        upload.UPLOAD_DATA_FILEPATH.unlink()
    config.set(upload.UPLOAD_URL_KEY, url)
    config.set(upload.UPLOAD_ACCESS_KEY_KEY, key)
    core = upload.UploadCore()
    core.update(True)
    wait_for(lambda: core.status_msg.endswith(("uploaded", "received")) or "Settings" in core.status_msg
             or "Contact" in core.status_msg or "log" in core.status_msg or (until and until()), timeout)
    time.sleep(0.8)                             # one more check interval: a second round would show here
    status = core.status_msg                    # update(False) clears it
    core.update(False)
    return status


def set_bookmark(bookmark_id, **fields):
    """Edit one bookmark in the run's db copy: JSON data and the mirrored columns."""
    conn = sqlite3.connect(database.PATH)
    data = json.loads(conn.execute("SELECT data FROM bookmarks WHERE id = ?", (bookmark_id,)).fetchone()[0])
    data.update(fields)
    conn.execute("UPDATE bookmarks SET data = ?, rigs = ?, depleted_at = ? WHERE id = ?",
                 (json.dumps(data), data.get("rigs"), data.get("depleted_at"), bookmark_id))
    conn.commit()
    conn.close()


def server_log():
    return log_text("server.log")


def entry(body, lat, lon, **over):
    base = {"system": "E2E System", "body": body, "location": 1, "material": "Monazite", "rigs": 3,
            "latitude": lat, "longitude": lon, "planet_radius": 2_000_000.0, "amount": "High",
            "density": "Medium", "depleted": False, "depleted_at": None,
            "marked_at": "2026-12-01T10:00:00Z", "commander": "x"}
    base.update(over)
    return base


def main():
    env = dict(os.environ)
    env["TEAMSERVER_RELEASES"] = "http://127.0.0.1:9"       # release check: no call to GitHub from a test run
    no_env = os.path.join(OUT, "empty.env")                  # the repo's own .env (a local server's) is never read
    open(no_env, "w").close()
    env["DEPOSITS_ENV"] = no_env
    env["PID_FILE"] = os.path.join(OUT, "server.pid")       # nor its server.pid written
    # Plugin rounds of 2520 bookmarks (51 POSTs + an idle check every 0.5 s) in checks 7, 10, 17
    # exceed 120/min and wait out 429s; check 16 starts its own server at the default 120.
    env["RATE_PER_MIN"] = "10000"
    imported = subprocess.run([sys.executable, "-c", "import deposits_server_e2e"], cwd=HERE,
                              capture_output=True, text=True)
    check("0b imported (uvicorn deposits_server_e2e:app): exits, names the test and the server command",
          imported.returncode != 0 and "python e2e/deposits_server_e2e.py" in imported.stderr
          and "uvicorn deposits_server:app" in imported.stderr, imported.stderr.strip()[-160:])
    if not os.path.exists(VPY):
        check("0 .venv with requirements.txt in this repo (premise)", False,
              f"{VPY} missing: python -m venv .venv, then .venv\\Scripts\\pip install -r requirements.txt; "
              f"or set DEPOSITS_VPY to a Python that has them")
        return

    # 1. The pre-8.0.0 example, run as shipped, collects duplicates.
    old = os.path.join(OUT, "old_example")
    os.makedirs(old)
    for name in ("deposits_orm.py", "deposits_util.py", "deposits_server.py", "create_tables.py",
                 "add_new_commander.py"):
        src = subprocess.run(["git", "show", f"{OLD_REV}:{name}"], cwd=EXAMPLE,
                             capture_output=True, text=True, encoding="utf-8").stdout
        with open(os.path.join(old, name), "w", encoding="utf-8") as f:
            f.write(src)
    old_env = {k: v for k, v in env.items() if k != "DEPOSITS_DB"}
    subprocess.run([VPY, "create_tables.py"], cwd=old, env=old_env, capture_output=True)
    added = subprocess.run([VPY, "add_new_commander.py"], cwd=old, env=old_env, capture_output=True, text=True).stdout
    old_key = added.split("key:")[1].split(">")[0] if "key:" in added else ""
    proc, base = start_server(old, old_env, "server_old.log")
    one = entry("E2E Old 1", 10.0, 20.0)
    other = entry("E2E Old 2", -5.0, 7.0)
    for batch in ([one], [one], [one, other]):
        requests.post(base + "/submit", json={"access_key": old_key, "deposits": batch}, timeout=10)
    stop_server(proc)
    old_db = os.path.join(old, "ed_deposits.db")
    check("1 old example: one bookmark posted 3 times + one other -> 4 rows", len(rows(old_db)) == 4,
          f"{len(rows(old_db))} rows")

    # 2. upgrade in place.
    db = os.path.join(OUT, "server", "ed_deposits.db")
    os.makedirs(os.path.dirname(db))
    shutil.copy(old_db, db)
    env["DEPOSITS_DB"] = db
    early = subprocess.run([VPY, "-c", "import deposits_server"], cwd=EXAMPLE, env=env, capture_output=True, text=True)
    check("2 new server on the old db refuses to start and says upgrade",
          early.returncode != 0 and "deposits_cli.py upgrade" in early.stdout + early.stderr,
          (early.stdout + early.stderr).strip()[-160:])
    code, said = cli("upgrade", env=env)
    upgraded = rows(db)
    backup_dir = os.path.join(os.path.dirname(db), "backups")
    backups = sorted(os.listdir(backup_dir)) if os.path.isdir(backup_dir) else []
    check("2 upgrade: exit 0", code == 0, said.strip().replace("\n", " | "))
    check("2 upgrade: a backup in backups/ holding the 4 old rows",
          len(backups) == 1 and len(rows(os.path.join(backup_dir, backups[0]))) == 4, str(backups))
    check("2 upgrade: 2 rows left, one per deposit", len(upgraded) == 2, f"{len(upgraded)} rows")
    revs = [r["rev"] for r in upgraded]
    check("2 upgrade: every row a distinct rev", None not in revs and len(set(revs)) == len(revs), str(revs))
    with sqlite3.connect(db) as conn:
        roles = {r[0] for r in conn.execute("SELECT r.name FROM commander c JOIN role r ON r.id = c.role_id")}
        version = conn.execute("SELECT value FROM setting WHERE name = 'db_version'").fetchall()
    check("2 upgrade: commanders get role user, db_version 1.6.0", roles == {"user"} and version == [("1.6.0",)],
          f"{roles} {version}")
    cli("upgrade", env=env)
    check("2 second upgrade: revs unchanged", [r["rev"] for r in rows(db)] == revs, str([r["rev"] for r in rows(db)]))

    # 3. init refuses an existing db.
    code, said = cli("init", env=env)
    check("3 init on an existing db refuses, rows kept", code != 0 and len(rows(db)) == 2, said.strip()[:120])
    fresh_env = dict(env, DEPOSITS_DB=os.path.join(OUT, "server", "fresh.db"))
    code, said = cli("init", env=fresh_env)
    conn = sqlite3.connect(fresh_env["DEPOSITS_DB"])
    amounts = [r[0] for r in conn.execute("SELECT name FROM amount ORDER BY id")]
    conn.close()
    check("3 init on a new path: tables and lookups", code == 0 and amounts == ["Depleted", "Low", "Medium", "High"],
          str(amounts))

    # 3b. Release 1.4.0 as shipped (git tag v1.4.0), then this upgrade: role, terrain, system_address move
    # into their tables; a system name with two addresses becomes two systems, each with its own body.
    v14 = os.path.join(OUT, "v1_4_0")
    os.makedirs(v14)
    for name in ("deposits_config.py", "deposits_orm.py", "deposits_util.py", "deposits_server.py",
                 "deposits_admin.py", "deposits_update.py", "deposits_cli.py"):
        src = subprocess.run(["git", "show", f"v1.4.0:{name}"], cwd=EXAMPLE,
                             capture_output=True, text=True, encoding="utf-8").stdout
        with open(os.path.join(v14, name), "w", encoding="utf-8") as f:
            f.write(src)
    v14_env = dict(env, DEPOSITS_DB=os.path.join(v14, "ed_deposits.db"))
    subprocess.run([VPY, "deposits_cli.py", "init"], cwd=v14, env=v14_env, capture_output=True)
    v14_keys = {}
    for name, extra in (("Ann", ["--admin"]), ("Bob", [])):
        said = subprocess.run([VPY, "deposits_cli.py", "add", name, *extra], cwd=v14, env=v14_env,
                              capture_output=True, text=True).stdout
        v14_keys[name] = said.strip().rsplit(": ", 1)[-1]
    mig = [entry("E2E Mig 1", 1.0, 1.0, system="E2E Mig", system_address=7001, terrain="hills"),
           entry("E2E Mig 1", 1.0, 1.0, system="E2E Mig", system_address=7002, terrain="flat"),
           entry("E2E Mig 2", 2.0, 2.0, system="E2E Mig", system_address=7001),
           entry("E2E Mig 3", 3.0, 3.0, system="E2E Mig NoAddr")]
    proc, base = start_server(v14, v14_env, "server_v14.log")
    stored = requests.post(base + "/submit", json={"access_key": v14_keys["Ann"], "deposits": mig}, timeout=10).json()
    before = requests.post(base + "/submit", json={"access_key": v14_keys["Bob"], "deposits": [], "after": 0},
                           timeout=10).json().get("deposits", [])
    stop_server(proc)
    check("3b v1.4.0: Ann's 4 entries stored as 4 deposits (address 7001 / 7002 apart)",
          stored.get("new") == 4 and len(before) == 4, f"{stored} {len(before)}")
    v14_db = os.path.join(OUT, "v1_4_0_upgraded", "ed_deposits.db")     # own folder: its backups/ not check 21's
    os.makedirs(os.path.dirname(v14_db))
    shutil.copy(v14_env["DEPOSITS_DB"], v14_db)
    mig_env = dict(env, DEPOSITS_DB=v14_db)
    early = subprocess.run([VPY, "-c", "import deposits_server"], cwd=EXAMPLE, env=mig_env, capture_output=True, text=True)
    check("3b server on the 1.4.0 db refuses to start, names upgrade and what it does",
          early.returncode != 0 and "deposits_cli.py upgrade" in early.stderr and "move deposit.terrain" in early.stderr,
          early.stderr.strip()[-200:])
    code, said = cli("upgrade", env=mig_env)
    check("3b upgrade: exit 0, one same-named system split off, one body split off, db_version 1.4 -> 1.6.0",
          code == 0 and "1 same-named systems split off" in said and "1 split off per system" in said
          and "db_version: before 1.5.0 -> 1.6.0" in said, said.strip().replace("\n", " | ")[-400:])
    with sqlite3.connect(v14_db) as conn:
        systems = conn.execute("SELECT name, address FROM system ORDER BY name, address").fetchall()
        bodies = conn.execute("SELECT b.name, s.address FROM body b JOIN system s ON s.id = b.system_id "
                              "ORDER BY b.name, s.address").fetchall()
        roles = dict(conn.execute("SELECT c.name, r.name FROM commander c JOIN role r ON r.id = c.role_id"))
        left = {t: {c[1] for c in conn.execute(f"PRAGMA table_info({t})")} & {"system_address", "terrain", "role"}
                for t in ("deposit", "commander")}
        sane = conn.execute("SELECT count(*) FROM deposit d JOIN body b ON b.id = d.body_id "
                            "WHERE b.system_id IS NOT d.system_id").fetchone()[0]
        version = conn.execute("SELECT value FROM setting WHERE name = 'db_version'").fetchall()
    again_code, again = cli("upgrade", env=mig_env)
    with sqlite3.connect(v14_db) as conn:
        again_rows = conn.execute("SELECT count(*) FROM deposit").fetchone()[0]
        again_systems = conn.execute("SELECT name, address FROM system ORDER BY name, address").fetchall()
    check("3b db_version 1.6.0 stored; a second upgrade: exit 0, no schema step, rows and systems unchanged",
          version == [("1.6.0",)] and again_code == 0 and "Rebuilt" not in again and "Moved" not in again
          and again_rows == 4 and again_systems == systems, f"{version} {again.strip()[-120:]!r} {again_rows}")
    check("3b systems: E2E Mig twice (7001, 7002), E2E Mig NoAddr without",
          systems == [("E2E Mig", 7001), ("E2E Mig", 7002), ("E2E Mig NoAddr", None)], str(systems))
    check("3b bodies: E2E Mig 1 in both systems, every deposit's body in the deposit's system",
          bodies == [("E2E Mig 1", 7001), ("E2E Mig 1", 7002), ("E2E Mig 2", 7001), ("E2E Mig 3", None)] and sane == 0,
          f"{bodies} mismatched {sane}")
    check("3b roles kept (Ann admin, Bob user); old columns gone", roles == {"Ann": "admin", "Bob": "user"}
          and left == {"deposit": set(), "commander": set()}, f"{roles} {left}")
    proc, base = start_server(EXAMPLE, mig_env, "server_v15.log")
    after = requests.post(base + "/submit", json={"access_key": v14_keys["Bob"], "deposits": [], "after": 0},
                          timeout=10).json().get("deposits", [])
    resent = requests.post(base + "/submit", json={"access_key": v14_keys["Ann"], "deposits": mig}, timeout=10).json()
    stop_server(proc)
    keep = ("id", "system", "body", "system_address", "terrain", "spotted_by", "rev")
    pick = lambda page: sorted(tuple(d.get(k) for k in keep) for d in page)     # noqa: E731
    check("3b download after upgrade equals the 1.4.0 one (id, system, body, address, terrain, spotter, rev)",
          pick(after) == pick(before) and len(after) == 4, f"{pick(before)} | {pick(after)}")
    check("3b Ann's 4 entries again: all same", resent.get("same") == 4, str(resent))

    # 4. CLI commanders.
    keys = {}
    for name in ("Alice", "Bob", "Carol", "Dave", "Erin", "Frank", "Gina"):   # Gina: raw requests of 12-15
        code, said = cli("add", name, env=env)
        keys[name] = said.strip().rsplit(": ", 1)[-1]
        check(f"4 add {name}: 64-hex key", code == 0 and len(keys[name]) == 64
              and all(c in "0123456789abcdef" for c in keys[name]), said.strip())
    code, said = cli("add", "Alice", env=env)
    check("4 add an existing name refuses", code != 0, said.strip())
    cli("disable", "Carol", env=env)
    code, said = cli("list", env=env)
    check("4 list shows Carol disabled", re.search(r"disabled\s+user\s+Carol:", said) is not None, said.strip().replace("\n", " | "))

    proc, base = start_server(EXAMPLE, env, "server.log")
    url = base + "/submit"
    r = requests.post(url, json={"access_key": old_key, "deposits": [one]}, timeout=10)
    check("2 old key accepted by the new server; resend fills planet_radius, no new row",
          r.status_code == 200 and r.json().get("changed") == 1 and len(rows(db)) == 2, r.text[:200])
    r = requests.post(url, json={"access_key": old_key, "deposits": [one]}, timeout=10)
    check("2 second resend: same", r.status_code == 200 and r.json().get("same") == 1, r.text[:200])

    # 5. /health.
    r = requests.get(base + "/health", timeout=5)
    check("5 /health 200 without a key", r.status_code == 200 and r.json() == {"status": "ok"}, r.text[:100])

    # 6. Alice uploads the live bookmark copy through the plugin.
    marks = rs_api.bookmarks()
    before = len(rows(db))
    status = plugin_upload(url, keys["Alice"])
    table = [r for r in rows(db) if r["spotter"] != "Jack Sparrow"]
    check("6 Alice: plugin status", status.startswith(f"{len(marks)} bookmarks uploaded"), status)
    unmatched = [m["id"] for m in marks if not row_of(m, table)]
    check("6 every bookmark has a row on its body + material within 100 m", not unmatched,
          f"{len(marks)} bookmarks, {len(table)} rows, unmatched ids {unmatched[:10]}")
    close = [(a["id"], b["id"]) for i, a in enumerate(table) for b in table[i + 1:]
             if a["body"] == b["body"] and a["material"] == b["material"]
             and near(a["radius"] or b["radius"], a["lat"], a["lon"], b["lat"], b["lon"])]
    check("6 no two rows of one body + material within 100 m", not close, str(close[:10]))
    check("6 every new row spotted by Alice", all(r["spotter"] == "Alice" for r in table),
          str({r["spotter"] for r in table}))
    all_revs = [r["rev"] for r in rows(db)]
    check("6 revs distinct", len(set(all_revs)) == len(all_revs), f"{len(all_revs)} rows")
    check("6 rows = bookmarks less merged ones", len(table) <= len(marks) and len(rows(db)) == before + len(table),
          f"{len(table)} rows for {len(marks)} bookmarks")

    data = json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))
    tok = data.get("upload_token") or {}
    check("6 upload_data.json keeps the upload token from the answer (signed <payload>.<hmac>, owner, expiry)",
          re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}", tok.get("token", "")) is not None and len(data.get("owner") or "") == 16
          and datetime.datetime.fromisoformat(tok.get("expires", "2000-01-01T00:00:00+00:00")) > datetime.datetime.now(datetime.timezone.utc),
          str({k: (v if k != "token" else f"{len(v)} chars") for k, v in tok.items()}))
    check("6 server log: Alice via access key, new upload token",
          "CMDR Alice via access key, new upload token" in server_log())

    # 7. Alice resends everything.
    n_rows, max_rev = len(rows(db)), max(r["rev"] for r in rows(db))
    revs_before = {r["id"]: r["rev"] for r in rows(db)}
    # Rows 2+ bookmarks map to (bookmarks within 100 m of each other): each resend writes both, the row's
    # values alternate and its rev rises. Every other row keeps its rev.
    shared = collections.Counter(r["id"] for m in marks for r in row_of(m, table))
    clustered = {row_id for row_id, n in shared.items() if n > 1}
    status = plugin_upload(url, keys["Alice"], timeout=180, until=lambda: sent() >= len(marks))
    moved = {r["id"] for r in rows(db) if r["rev"] != revs_before.get(r["id"])}
    check("7 Alice resend: every bookmark sent, same rows, a new rev only on rows 2+ bookmarks map to",
          sent() >= len(marks) and len(rows(db)) == n_rows and moved <= clustered,
          f"{status}; rows {len(rows(db))}/{n_rows}, new rev on {len(moved)} rows, {len(moved - clustered)} "
          f"outside the {len(clustered)} clustered; max rev {max(r['rev'] for r in rows(db))}/{max_rev}")
    max_rev = max(r["rev"] for r in rows(db))

    # 8. Bob uploads the same bookmarks.
    status = plugin_upload(url, keys["Bob"], timeout=180)
    table = [r for r in rows(db) if r["spotter"] != "Jack Sparrow"]
    check("8 Bob: same rows, spotter still Alice",
          len(rows(db)) == n_rows and all(r["spotter"] == "Alice" for r in table), status)

    # 9. Bob marks X depleted; changes Y's rigs, density and moves it 50 m. X, Y, Z: bookmarks alone on
    # their row, not depleted, with a planet radius (50 m must stay inside the 100 m match).
    hits = {m["id"]: tuple(r["id"] for r in row_of(m, table)) for m in marks}     # row_of once: 2500 x 2500
    shared = collections.Counter(hits.values())
    single = [m for m in marks if len(hits[m["id"]]) == 1 and not m["depleted"] and m["planet_radius"]
              and shared[hits[m["id"]]] == 1]
    if len(single) < 3:
        check("9 three bookmarks alone on their row (premise)", False, f"{len(single)}")
        return
    x, y, z = single[0], single[1], single[2]
    x_row, y_row, z_row = (row_of(m, table)[0] for m in (x, y, z))
    new_rigs = 6 if (y["rigs"] or 0) != 6 else 2
    new_density = "Low" if y["density"] != "Low" else "High"
    moved_lat = y["latitude"] + math.degrees(50.0 / y["planet_radius"])
    set_bookmark(x["id"], depleted_at="2026-12-13T10:00:00Z")
    set_bookmark(y["id"], rigs=new_rigs, density=new_density, latitude=moved_lat)
    status = plugin_upload(url, keys["Bob"], fresh=False)
    now = {r["id"]: r for r in rows(db)}
    check("9 Bob's upload: 2 changed bookmarks sent", status == "2 bookmarks uploaded", status)
    check("9 Bob's depleted mark stored, new rev", now[x_row["id"]]["depleted"] == 1
          and now[x_row["id"]]["rev"] > max_rev, str(now[x_row["id"]]))
    y_now = now[y_row["id"]]
    check("9 Bob's rigs, density and 50 m move on Alice's row ignored, rev unchanged",
          (y_now["rigs"], y_now["density"], y_now["lat"], y_now["lon"], y_now["rev"])
          == (y_row["rigs"], y_row["density"], y_row["lat"], y_row["lon"], y_row["rev"]),
          f"{y_now} vs {y_row}")
    check("9 the moved bookmark made no new row", len(rows(db)) == n_rows, f"{len(rows(db))} vs {n_rows}")

    # 10. Alice (spotter): Y's rigs and density stored, position kept; Z's amount stored;
    # X uploaded not depleted stays depleted.
    set_bookmark(x["id"], depleted_at=None)
    new_amount = "Low" if z["amount"] != "Low" else "Medium"
    set_bookmark(z["id"], amount=new_amount)
    rev_before = max(r["rev"] for r in rows(db))
    revs_before = {r["id"]: r["rev"] for r in rows(db)}
    status = plugin_upload(url, keys["Alice"], timeout=180, until=lambda: sent() >= len(marks))
    now = {r["id"]: r for r in rows(db)}
    y_now = now[y_row["id"]]
    check("10 Alice's rigs and density stored with a new rev, position kept",
          (y_now["rigs"], y_now["density"], y_now["lat"], y_now["lon"]) == (new_rigs, new_density, y_row["lat"],
                                                                            y_row["lon"])
          and y_now["rev"] > rev_before, f"{status}; {y_now}")
    check("10 Alice's amount-only change stored with a new rev",
          now[z_row["id"]]["amount"] == new_amount and now[z_row["id"]]["rev"] > rev_before, str(now[z_row["id"]]))
    check("10 Alice's 'not depleted' does not clear the mark", now[x_row["id"]]["depleted"] == 1,
          str(now[x_row["id"]]))
    moved = {i for i, r in now.items() if r["rev"] != revs_before.get(i)} - {y_row["id"], z_row["id"]}
    check("10 every bookmark sent; a new rev only on Y, Z and rows 2+ bookmarks map to (full resend)",
          sent() >= len(marks) and moved <= clustered, f"{sent()}/{len(marks)} sent, {len(moved - clustered)} "
          f"other rows with a new rev"),

    # 9b. Bob's second upload (upload_data.json kept) used his upload token.
    check("9 Bob's upload with upload_data.json kept went in with his upload token",
          "CMDR Bob via upload token" in server_log())

    # 11. Carol is disabled.
    status = plugin_upload(url, keys["Carol"])
    check("11 Carol (disabled): plugin says check Access Key", status == "Upload refused - check Access Key in Settings",
          status)

    # 12. Bad entries skipped, the good one stored.
    n = len(rows(db))
    good = entry("E2E Bad batch", 1.0, 1.0, heading=90.0, terrain="flat", system_address=123)
    batch = [entry("E2E Bad batch", 2.0, 2.0, marked_at="13.12.2026"),
             {k: v for k, v in entry("E2E Bad batch", 3.0, 3.0).items() if k != "latitude"},
             entry("E2E Bad batch", 4.0, 4.0, depleted="yes"), good]
    r = requests.post(url, json={"access_key": keys["Gina"], "deposits": batch}, timeout=10)
    body = r.json() if r.status_code == 200 else {}
    check("12 batch with 3 bad entries: 200, skipped 3, new 1, unknown keys ignored",
          r.status_code == 200 and body.get("skipped") == 3 and body.get("new") == 1 and len(rows(db)) == n + 1,
          r.text[:200])
    r = requests.post(url, json={"access_key": "0" * 32, "deposits": []}, timeout=10)
    check("12 unknown key: 401", r.status_code == 401, str(r.status_code))
    good_key = keys["Gina"]

    def with_key(key):
        """Status of an empty upload with `key`, and what the server logged."""
        seen = len(server_log())
        answer = requests.post(url, json={"access_key": key, "deposits": []}, timeout=10)
        return answer.status_code, server_log()[seen:]

    padded = (good_key + "\n", "\r\n" + good_key, f" \t{good_key}\u00a0 ")
    codes = [with_key(key)[0] for key in padded]
    check("12 key with whitespace around it: trimmed, 200 each", codes == [200] * 3, str(codes))
    for label, bad_key, size, spaces in (
            ("space and tab inside", good_key[:40] + " \t" + good_key[40:], 66, 2),
            ("cut to 40", good_key[:40], 40, 0),
            ("wrong, 64 long, newline after", "0" * 64 + "\n", 64, 0)):
        code, said = with_key(bad_key)
        check(f"12 refused key, {label}: 401, log has length {size}, whitespace {spaces}, no key",
              code == 401 and f"refused key has {size} characters, {spaces} whitespace" in said
              and good_key[:8] not in said and good_key[-8:] not in said,
              f"{code} {said[-200:]}")
    codes = [with_key(key)[0] for key in ("", " \n", None, 12345, [good_key])]
    check("12 empty, blank, null, number, list as key: 401 each", codes == [401] * 5, str(codes))
    r = requests.post(url, json={"access_key": keys["Gina"], "deposits": []}, timeout=10)
    check("12 empty list: 200", r.status_code == 200, r.text[:100])
    r = requests.post(url, json={"access_key": keys["Gina"]}, timeout=10)
    check("12 no deposits list: 400", r.status_code == 400, str(r.status_code))

    # 17. Upload token: renewal, expiry, an old plugin's request, a disabled commander.
    def server_token():
        return json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))["upload_token"]["token"]

    def toggle_z():
        now_amount = next(m["amount"] for m in rs_api.bookmarks() if m["id"] == z["id"])
        set_bookmark(z["id"], amount="Medium" if now_amount == "Low" else "Low")

    plugin_upload(url, keys["Alice"])
    first = server_token()
    mark = len(server_log())
    toggle_z()
    status = plugin_upload(url, keys["Alice"], fresh=False)
    check("17 next upload sends the upload token, no new one",
          status == "1 bookmarks uploaded" and "CMDR Alice via upload token\n" in server_log()[mark:]
          and server_token() == first, status)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE upload_token SET expires = datetime('now', '+3 days') WHERE token = ?", (first,))
    conn.commit()
    mark = len(server_log())
    toggle_z()
    status = plugin_upload(url, keys["Alice"], fresh=False)
    second = server_token()
    check("17 token with 3 days left: accepted, not renewed (a token never renews itself)",
          "CMDR Alice via upload token\n" in server_log()[mark:] and "new upload token" not in server_log()[mark:]
          and second == first, status)
    conn.execute("UPDATE upload_token SET expires = datetime('now', '-1 day') WHERE token = ?", (second,))
    conn.commit()
    mark = len(server_log())
    toggle_z()
    status = plugin_upload(url, keys["Alice"], fresh=False)
    log_part = server_log()[mark:]
    check("17 expired token: 401, plugin resends with the access key, stored, new token",
          status == "1 bookmarks uploaded" and "key unknown, expired or disabled" in log_part
          and "CMDR Alice via access key, new upload token" in log_part and server_token() not in (first, second),
          status)
    r = requests.post(url, json={"access_key": keys["Bob"], "deposits": []}, timeout=10)
    body = r.json() if r.status_code == 200 else {}
    check("17 old plugin's request (access key only): 200, answer carries upload_token and expires",
          r.status_code == 200 and re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}", body.get("upload_token", "")) is not None and body.get("expires", "").endswith("Z"),
          r.text[:120])
    count = conn.execute("SELECT COUNT(*) FROM upload_token t JOIN commander c ON c.id = t.commander_id"
                         " WHERE c.name = 'Bob'").fetchone()[0]
    check("17 a new token deletes the commander's older ones: 1 row for Bob", count == 1, str(count))
    plugin_upload(url, keys["Bob"])
    bob_token = server_token()
    cli("disable", "Bob", env=env)
    mark = len(server_log())
    toggle_z()
    status = plugin_upload(url, keys["Bob"], fresh=False)
    log_part = server_log()[mark:]
    check("17 disabled commander: plugin's upload token refused, then the access key; panel says check the key",
          status == "Upload refused - check Access Key in Settings"
          and log_part.count("key unknown, expired or disabled") >= 2      # token + key; one more key per 0.5 s check
          and "CMDR Bob via" not in log_part, status)
    r = requests.post(url, json={"access_key": bob_token, "deposits": []}, timeout=10)
    check("17 disabled commander's token: 401", r.status_code == 401, str(r.status_code))
    conn.close()

    # 13. Concurrent posts.
    n = len(rows(db))
    codes = []

    def poster(t):
        for i in range(20):
            res = requests.post(url, json={"access_key": keys["Gina"],
                                           "deposits": [entry(f"E2E Concurrent {t}", float(i), float(t))]},
                                timeout=20)
            codes.append(res.status_code)
    threads = [threading.Thread(target=poster, args=(t,)) for t in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    after = rows(db)
    new_revs = [r["rev"] for r in after if r["body"].startswith("E2E Concurrent")]
    check("13 2 threads x 20 posts: all 200, 40 rows, 40 distinct revs",
          codes.count(200) == 40 and len(after) == n + 40 and len(set(new_revs)) == 40,
          f"codes {set(codes)}, rows {len(after) - n}, revs {len(set(new_revs))}")
    all_revs = [r["rev"] for r in after]
    check("13 all revs distinct over the table", len(set(all_revs)) == len(all_revs))

    # 15. A db error mid-batch: whole batch rolled back, the next request works (no stale ORM objects).
    n = len(rows(db))
    conn = sqlite3.connect(db)
    conn.execute("CREATE TRIGGER e2e_boom BEFORE INSERT ON deposit WHEN NEW.body_id ="
                 " (SELECT id FROM body WHERE name = 'E2E Boom') BEGIN SELECT RAISE(ABORT, 'e2e boom'); END")
    conn.commit()
    r = requests.post(url, json={"access_key": keys["Gina"],
                                 "deposits": [entry("E2E Rollback", 30.0, 30.0), entry("E2E Boom", 31.0, 31.0)]},
                      timeout=10)
    bodies = [b for (b,) in conn.execute("SELECT name FROM body WHERE name IN ('E2E Rollback', 'E2E Boom')")]
    check("15 db error mid-batch: 500, no row and no body of the batch stored",
          r.status_code == 500 and len(rows(db)) == n and not bodies, f"{r.status_code}, bodies {bodies}")
    conn.execute("DROP TRIGGER e2e_boom")
    conn.commit()
    conn.close()
    r = requests.post(url, json={"access_key": keys["Gina"], "deposits": [entry("E2E Rollback", 30.0, 30.0)]},
                      timeout=10)
    check("15 next request with the rolled-back body: 200, new 1",
          r.status_code == 200 and r.json().get("new") == 1 and len(rows(db)) == n + 1, r.text[:200])

    # 16. Flood limits.
    r = requests.post(url, json={"access_key": keys["Dave"],
                                 "deposits": [entry("E2E Flood", float(i), 0.0) for i in range(51)]}, timeout=10)
    check("16 51 entries in one request: 413, nothing stored", r.status_code == 413
          and not [x for x in rows(db) if x["body"] == "E2E Flood"], str(r.status_code))
    big = json.dumps({"access_key": keys["Dave"], "deposits": [], "pad": "x" * 300_000})
    r = requests.post(url, data=big, headers={"Content-Type": "application/json"}, timeout=10)
    check("16 300 KB body: 413", r.status_code == 413, str(r.status_code))
    env_120 = {k: v for k, v in env.items() if k != "RATE_PER_MIN"}       # the default
    proc_120, base_120 = start_server(EXAMPLE, env_120, "server_120.log")
    url_120 = base_120 + "/submit"
    codes = [requests.post(url_120, json={"access_key": keys["Dave"], "deposits": []}, timeout=10).status_code
             for _ in range(121)]
    alice = requests.post(url_120, json={"access_key": keys["Alice"], "deposits": []}, timeout=10).status_code
    check("16 Dave: 121 requests in a minute -> 120 x 200, the 121st 429, Alice unaffected (default RATE_PER_MIN)",
          codes.count(200) == 120 and codes[-1] == 429 and alice == 200,
          f"200 x {codes.count(200)}, 429 x {codes.count(429)}, Alice {alice}")
    r = requests.post(url_120, json={"access_key": "f" * 32, "deposits": []}, timeout=10)
    check("16 unknown key still 401 while Dave is limited", r.status_code == 401, str(r.status_code))
    stop_server(proc_120)

    # 18. Download: Erin's PC (own db, own upload_data.json) gets the team's deposits; her depleted
    # mark reaches Alice's PC; nothing downloaded is sent back.
    alice_db, alice_data = database.PATH, upload.UPLOAD_DATA_FILEPATH
    erin_dir = os.path.join(OUT, "erin")
    os.makedirs(erin_dir)
    database.PATH = os.path.join(erin_dir, "rhinospotter.db")
    upload.UPLOAD_DATA_FILEPATH = pathlib.Path(erin_dir, "upload_data.json")
    spotcard.save({"system": "E2E Erin", "planet_name": "E2E Erin 1", "commodity": "Monazite",
                   "latitude": 3.0, "longitude": 4.0, "planet_radius": 2_000_000.0, "rigs": 2,
                   "amount": "High", "density": "High", "location_index": 1,
                   "marked_at": "2026-12-13T10:00:00+00:00", "commander": "Erin"})
    mark = len(server_log())
    status = plugin_upload(url, keys["Erin"])
    all_rows = rows(db)
    # Rows in materials the plugin refuses (share.check); none since the server checks materials too.
    server_rows = [r for r in all_rows if r["material"] in spotmark.MATERIALS]
    erin = rs_api.bookmarks()
    pages = server_log()[mark:].count("CMDR Erin downloads")
    erin_log = open(os.path.join(OUT, "upload.log"), encoding="utf-8").read()
    refused = sum(int(n) for n in re.findall(r"team download: (\d+) deposits skipped", erin_log))
    check("18 Erin's first round: her 1 bookmark up, every surface deposit down, in pages of 200",
          len(erin) == len(server_rows) and pages == -(-len(all_rows) // 200)
          and status == f"1 bookmarks uploaded, {len(server_rows) - 1} team bookmarks received",
          f"{len(erin)} local, {len(server_rows)} of {len(all_rows)} on the server, {pages} pages, {status}")
    check("18 server holds only surface materials, the plugin refused none",
          len(server_rows) == len(all_rows) and refused == 0, f"{refused} refused, {len(all_rows) - len(server_rows)} non-surface on the server")
    by_spotter = collections.Counter(b["commander"] for b in erin)
    spotters = collections.Counter(r["spotter"] for r in server_rows)
    check("18 each imported bookmark carries its spotter as commander", by_spotter == spotters,
          f"{dict(by_spotter)} vs {dict(spotters)}")
    no_radius = sum(1 for r in server_rows if r["radius"] is None)
    check("18 deposits without planet radius imported too", no_radius > 0
          and sum(1 for b in erin if b["planet_radius"] is None) == no_radius, str(no_radius))
    mark = len(server_log())
    status = plugin_upload(url, keys["Erin"], fresh=False, timeout=3)
    part = server_log()[mark:]
    def stored_rev():
        return json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))["download_rev"]

    top = max(r["rev"] for r in rows(db))
    check("18 second round: nothing sent back, one empty download, stored rev = server's top",
          "CMDR Erin downloads" not in part and "submit: new " not in part and "submit: changed " not in part
          and len(rows(db)) == len(all_rows) and stored_rev() == top, f"{status!r}, rev {stored_rev()} vs {top}")
    data = json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))
    data["download_rev"] = 10 ** 9
    upload.UPLOAD_DATA_FILEPATH.write_text(json.dumps(data), encoding="utf-8")
    mark = len(server_log())
    plugin_upload(url, keys["Erin"], fresh=False, timeout=5)
    check("18 stored rev above the server's (server db replaced): plugin downloads from 0, no duplicates",
          f"CMDR Erin downloads 200 after rev {10 ** 9}" in server_log()[mark:]
          and len(rs_api.bookmarks()) == len(erin) and stored_rev() <= top,
          f"{len(rs_api.bookmarks())} local, rev {stored_rev()}")
    target = next(b for b in erin if b["commander"] == "Alice" and not b["depleted"] and b["planet_radius"])
    set_bookmark(target["id"], amount="Depleted", depleted_at="2026-12-13T11:00:00+00:00")
    status = plugin_upload(url, keys["Erin"], fresh=False)
    stored = next(r for r in rows(db) if r["body"] == target["body"] and r["lat"] == target["latitude"]
                  and r["lon"] == target["longitude"])
    check("18 Erin marks one of Alice's deposits depleted: server row depleted, spotter still Alice",
          status.startswith("1 bookmarks uploaded") and stored["depleted"] and stored["spotter"] == "Alice", status)
    database.PATH, upload.UPLOAD_DATA_FILEPATH = alice_db, alice_data
    alice_before = rs_api.bookmarks()
    status = plugin_upload(url, keys["Alice"], fresh=False, timeout=3)
    alice_after = rs_api.bookmarks()
    known = {b["id"] for b in alice_before}

    def within_100m(a, b):
        radius = a["planet_radius"] or b["planet_radius"]
        if a["body"] != b["body"] or a["material"] != b["material"] or not radius:
            return False
        p1, p2 = math.radians(a["latitude"]), math.radians(b["latitude"])
        h = (math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2)
             * math.sin(math.radians(b["longitude"] - a["longitude"]) / 2) ** 2)
        return 2 * radius * math.asin(math.sqrt(h)) <= 100

    dupes = [b for b in alice_after if b["id"] not in known and any(within_100m(b, o) for o in alice_before)]
    check("18 Alice's pull: Erin's bookmark in once, no new bookmark within 100 m of one she had",
          not dupes and sum(1 for b in alice_after if b["commander"] == "Erin" and b["body"] == "E2E Erin 1") == 1,
          f"{len(alice_before)} -> {len(alice_after)}, {len(dupes)} dupes")
    mine = [b for b in rs_api.bookmarks() if b["body"] == target["body"] and b["material"] == target["material"]
            and b["latitude"] == target["latitude"] and b["longitude"] == target["longitude"]]
    check("18 Alice's next round: her own bookmark depleted, no second one",
          len(mine) == 1 and mine[0]["depleted"], f"{len(mine)} found, {status!r}")
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": [], "after": 10 ** 9}, timeout=10)
    body = r.json() if r.status_code == 200 else {}
    check("18 after above the highest rev (server db replaced): starts from 0",
          r.status_code == 200 and len(body.get("deposits", [])) == 200 and body.get("more") is True, r.text[:80])
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": [], "after": "5"}, timeout=10)
    check("18 after not an integer: 400", r.status_code == 400, str(r.status_code))
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": [], "after": 0},
                      headers={"Accept-Encoding": "gzip"}, timeout=10, stream=True)
    frank_dir = os.path.join(OUT, "frank")
    os.makedirs(frank_dir)
    database.PATH = os.path.join(frank_dir, "rhinospotter.db")
    upload.UPLOAD_DATA_FILEPATH = pathlib.Path(frank_dir, "upload_data.json")
    status = plugin_upload(url, keys["Frank"], timeout=5)
    frank = rs_api.bookmarks()
    surface = sum(1 for r in rows(db) if r["material"] in spotmark.MATERIALS)
    check("18 Frank without bookmarks: one empty POST asks, then every surface deposit down",
          len(frank) == surface and status == f"{surface} team bookmarks received", f"{len(frank)} of {surface}, {status!r}")
    database.PATH, upload.UPLOAD_DATA_FILEPATH = alice_db, alice_data
    check("18 download answer gzip-compressed", r.headers.get("Content-Encoding") == "gzip",
          str(r.headers.get("Content-Encoding")))

    log_before_19 = server_log()            # check 12 counts the skipped lines of checks 1-18 only
    # 19. Hostile input.
    raw = ('{"access_key": "%s", "deposits": [%s]}' % (keys["Erin"], json.dumps(entry("E2E Inf", 7.0, 7.0))
           .replace('"planet_radius": 2000000.0', '"planet_radius": 1e999')))
    r = requests.post(url, data=raw, headers={"Content-Type": "application/json"}, timeout=10)
    stored = [x for x in rows(db) if x["body"] == "E2E Inf"]
    r2 = requests.post(url, json={"access_key": keys["Erin"], "deposits": [], "after": 0}, timeout=10)
    check("19 planet_radius 1e999 (inf): stored without radius, downloads still 200",
          r.status_code == 200 and len(stored) == 1 and stored[0]["radius"] is None and r2.status_code == 200,
          f"{r.status_code}, {stored}, {r2.status_code}")
    bad = [entry("..", 8.0, 8.0), entry("E2E Bad\nname", 8.0, 9.0), entry("E2E Rigs", 8.0, 10.0, rigs=100),
           entry("E2E Loc", 8.0, 11.0, location=10 ** 20), entry("E2E Date", 8.0, 12.0, marked_at="0001-01-01T00:00:00+05:00")]
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": bad}, timeout=10)
    check("19 '..', newline name, rigs 100, location 10^20, year-1 date: each skipped, batch 200",
          r.status_code == 200 and r.json().get("skipped") == 5, r.text[:120])
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": [], "after": 2 ** 63}, timeout=10)
    check("19 after 2^63: 400", r.status_code == 400, str(r.status_code))
    host, port = base.split("//")[1].split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(b"POST /submit HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                     b"Content-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")
        reply = sock.recv(200)
    check("19 Content-Length plus Transfer-Encoding: chunked refused before the body is read",
          b" 411 " in reply.split(b"\r\n")[0] or b" 400 " in reply.split(b"\r\n")[0], reply[:40])
    check("19 /docs and /openapi.json off", requests.get(base + "/docs", timeout=5).status_code == 404
          and requests.get(base + "/openapi.json", timeout=5).status_code == 404)
    code, said = cli("list", env=env)
    check("19 list shows no full access key", keys["Alice"] not in said and keys["Alice"][:4] in said,
          said.strip().splitlines()[0] if said.strip() else "")

    # 21. Plausibility, backups, daily limit.
    server_src = open(os.path.join(EXAMPLE, "deposits_server.py"), encoding="utf-8").read()
    listed = set(re.findall(r'"([A-Z][A-Za-z0-9 -]+)"', server_src.split("MATERIALS = frozenset", 1)[1].split("))", 1)[0]))
    check("21 server material list equals rs_core/spotmark.MATERIALS", listed == set(spotmark.MATERIALS),
          str(listed ^ set(spotmark.MATERIALS)))
    mark = len(server_log())
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": [
        entry("E2E Painite", 9.0, 1.0, material="Painite"), entry("E2E Old date", 9.0, 2.0, marked_at="2010-01-01T00:00:00Z"),
        entry("E2E Future", 9.0, 3.0, depleted=True, depleted_at="2030-01-01T00:00:00Z")]}, timeout=10)
    part = server_log()[mark:]
    check("21 Painite, a 2010 date, a 2030 date: skipped with the reason",
          r.status_code == 200 and r.json().get("skipped") == 3 and "material not a surface material" in part
          and part.count("before 2014-12-16 or over 24 h ahead (UTC)") >= 2, r.text[:100])
    soon = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%S")
    late = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%S")
    r = requests.post(url, json={"access_key": keys["Erin"], "deposits": [
        entry("E2E Naive soon", 9.0, 4.0, marked_at=soon), entry("E2E Naive late", 9.0, 5.0, marked_at=late),
        entry("E2E Offset", 9.0, 6.0, marked_at=late[:19] + "+14:00")]}, timeout=10)
    check("21 no offset = UTC: +20 h kept, +30 h skipped; +30 h written as +14:00 (= +16 h UTC) kept",
          r.status_code == 200 and r.json().get("new") == 2 and r.json().get("skipped") == 1, r.text[:120])
    made = sorted(os.listdir(backup_dir))
    check("21 server start made a backup in backups/", len(made) >= 2 and "backup: " in server_log(), str(made[-1:]))
    for _ in range(15):
        cli("backup", env=env)
    kept = os.listdir(backup_dir)
    check("21 cli backup x15: the newest 14 kept, each a readable db with rows",
          len(kept) == 14 and len(rows(os.path.join(backup_dir, sorted(kept)[-1]))) == len(rows(db)), str(len(kept)))
    requests.post(url, json={"access_key": keys["Frank"], "deposits": [entry("E2E Frank Known", 9.0, 8.0)]}, timeout=10)
    conn = sqlite3.connect(db)
    frank_id = conn.execute("SELECT id FROM commander WHERE name = 'Frank'").fetchone()[0]
    conn.executemany("INSERT INTO deposit (commander_id, uploaded_time, marked_time, latitude, longitude)"
                     " VALUES (?, datetime('now'), datetime('now'), ?, 0)", [(frank_id, i / 1000) for i in range(250)])
    conn.commit()
    mark = len(server_log())
    fresh = datetime.datetime.now(datetime.timezone.utc).isoformat()
    r = requests.post(url, json={"access_key": keys["Frank"], "deposits": [entry("E2E Limit", 9.0, 9.0, marked_at=fresh)]},
                      timeout=10)
    backlog = requests.post(url, json={"access_key": keys["Frank"], "deposits": [entry("E2E Backlog", 9.0, 7.0)]}, timeout=10)
    again = requests.post(url, json={"access_key": keys["Frank"], "deposits": [entry("E2E Frank Known", 9.0, 8.0)]}, timeout=10)
    conn.execute("DELETE FROM deposit WHERE commander_id = ? AND body_id IS NULL", (frank_id,))
    conn.commit()
    conn.close()
    check("21 250 fresh new deposits in 24 h: the next fresh one 429, nothing stored",
          r.status_code == 429 and not [x for x in rows(db) if x["body"] == "E2E Limit"]
          and "CMDR 'Frank' over 250 new deposits in 24 h" in server_log()[mark:], str(r.status_code))
    check("21 at the limit a new bookmark marked 12 days ago (backlog) still 200, new 1",
          backlog.status_code == 200 and backlog.json().get("new") == 1, backlog.text[:120])
    check("21 at the limit a batch of a known deposit still 200, nothing new",
          again.status_code == 200 and again.json().get("new") == 0, again.text[:120])

    # 22. system_address: stored, separates same-named systems, filled later, sent in the download.
    def gina(*entries, **extra):
        return requests.post(url, json={"access_key": keys["Gina"], "deposits": list(entries), **extra}, timeout=10)

    a = gina(entry("E2E Addr", 5.0, 5.0, system="E2E Addr Sys", system_address=111))
    b = gina(entry("E2E Addr", 5.0, 5.0, system="E2E Addr Sys", system_address=222))
    c = gina(entry("E2E Addr", 5.0, 5.0, system="E2E Addr Sys"))
    addr_rows = [x for x in rows(db) if x["body"] == "E2E Addr"]
    with sqlite3.connect(db) as conn:
        named = conn.execute("SELECT address FROM system WHERE name = 'E2E Addr Sys' ORDER BY id").fetchall()
    check("22 same body/spot, address 111 then 222: two deposits, two system rows; without an address: no third",
          [r.json().get("new") for r in (a, b, c)] == [1, 1, 0] and len(addr_rows) == 2 and named == [(111,), (222,)],
          f"{[r.text[:60] for r in (a, b, c)]}, {len(addr_rows)} rows, systems {named}")
    only = gina(entry("E2E Addr Only2", 6.0, 6.0, system="E2E Addr Sys", system_address=222))
    bare = gina(entry("E2E Addr Only2", 6.0, 6.0, system="E2E Addr Sys"))
    check("22 a deposit only on the second same-named system (222): the upload without an address finds it",
          only.json().get("new") == 1 and bare.json().get("same") == 1, f"{only.text[:60]} | {bare.text[:60]}")
    gina(entry("E2E Addr Late", 5.0, 6.0, system="E2E Late Sys"))
    top = gina().json()["rev"]
    filled = gina(entry("E2E Addr Late", 5.0, 6.0, system="E2E Late Sys", system_address=333))
    page = gina(after=top).json().get("deposits", [])
    check("22 address sent later fills the system row, raises rev, comes down in the download",
          filled.json().get("changed") == 1 and [d.get("system_address") for d in page if d["body"] == "E2E Addr Late"] == [333],
          f"{filled.text[:80]} | {[(d['body'], d.get('system_address')) for d in page]}")
    huge = gina(entry("E2E Addr Huge", 5.0, 7.0, system="E2E Huge Sys", system_address=2 ** 63))
    conn = sqlite3.connect(db)
    huge_addr = conn.execute("SELECT s.address FROM deposit d JOIN body b ON b.id = d.body_id "
                             "JOIN system s ON s.id = d.system_id WHERE b.name = 'E2E Addr Huge'").fetchall()
    cols = {t: {c[1] for c in conn.execute(f"PRAGMA table_info({t})")} for t in ("deposit", "system", "body")}
    conn.close()
    check("22 address 2^63: entry stored, address dropped", huge.json().get("new") == 1 and huge_addr == [(None,)],
          f"{huge.text[:80]} {huge_addr}")
    check("22 upgraded pre-8.0.0 db: address on system, journal_id on body, none on deposit",
          "address" in cols["system"] and "journal_id" in cols["body"] and "system_address" not in cols["deposit"],
          str({t: sorted(c) for t, c in cols.items()}))

    # 22b. body_id (journal BodyID, plugin 8.1.1): the body of a system is found by it, name or not.
    bid = dict(system="E2E Bid Sys", system_address=444)
    first = gina(entry("E2E Bid", 5.0, 8.0, body_id=7, **bid))
    renamed = gina(entry("E2E Bid renamed", 5.0, 8.0, body_id=7, **bid))
    other = gina(entry("E2E Bid", 5.0, 8.0, body_id=8, **bid))
    with sqlite3.connect(db) as conn:
        bid_bodies = conn.execute("SELECT b.name, b.journal_id FROM body b JOIN system s ON s.id = b.system_id "
                                  "WHERE s.name = 'E2E Bid Sys' ORDER BY b.journal_id").fetchall()
    check("22b body_id 7 again under another body name: same deposit, no body row for the new name; "
          "body_id 8 under the old name: another body",
          [r.json().get(k) for r, k in ((first, "new"), (renamed, "same"), (other, "new"))] == [1, 1, 1]
          and bid_bodies == [("E2E Bid", 7), ("E2E Bid", 8)],
          f"{[r.text[:70] for r in (first, renamed, other)]} {bid_bodies}")
    gina(entry("E2E Bid Late", 5.0, 9.0, **bid))
    top = gina().json()["rev"]
    late = gina(entry("E2E Bid Late", 5.0, 9.0, body_id=9, **bid))
    page = gina(after=top).json().get("deposits", [])
    big = gina(entry("E2E Bid Big", 5.0, 10.0, body_id=10_001, **bid))
    edge = gina(entry("E2E Bid Edge", 5.0, 11.0, body_id=10_000, **bid))
    with sqlite3.connect(db) as conn:
        big_id = conn.execute("SELECT name, journal_id FROM body WHERE name IN ('E2E Bid Big', 'E2E Bid Edge') "
                              "ORDER BY name").fetchall()
    check("22b body_id sent later fills the body, raises rev, comes down in the download; 10001 stored without, "
          "10000 with",
          late.json().get("changed") == 1 and [d.get("body_id") for d in page if d["body"] == "E2E Bid Late"] == [9]
          and big.json().get("new") == 1 and edge.json().get("new") == 1
          and big_id == [("E2E Bid Big", None), ("E2E Bid Edge", 10_000)],
          f"{late.text[:70]} | {[(d['body'], d.get('body_id')) for d in page]} | {big_id}")

    # 22c. One body, one radius (1.6.0): a deposit without planet_radius takes the body's, an upload with one
    # fills the others (new rev, downloaded), matching uses the body's radius, upgrade fills old rows.
    rad = dict(system="E2E Rad Sys", system_address=555)

    def rad_rows():
        with sqlite3.connect(db) as conn:
            return conn.execute("SELECT m.name, d.planet_radius FROM deposit d JOIN body b ON b.id = d.body_id "
                                "JOIN material m ON m.id = d.material_id WHERE b.name = 'E2E Rad' "
                                "ORDER BY m.name").fetchall()
    gina(entry("E2E Rad", 1.0, 1.0, planet_radius=None, **rad))                        # Monazite, body has none
    lone = rad_rows()
    top = gina().json()["rev"]
    gina(entry("E2E Rad", 2.0, 2.0, material="Bromellite", **rad))                     # 2,000,000 m
    page = gina(after=top).json().get("deposits", [])
    gina(entry("E2E Rad", 3.0, 3.0, material="Grandidierite", planet_radius=None, **rad))
    check("22c first deposit of a body without radius: none; an upload with one fills it (new rev, in the download); "
          "a later one without takes the body's",
          lone == [("Monazite", None)]
          and [(d["material"], d.get("planet_radius")) for d in page if d["body"] == "E2E Rad"]
          == [("Monazite", 2_000_000.0), ("Bromellite", 2_000_000.0)]
          and rad_rows() == [("Bromellite", 2e6), ("Grandidierite", 2e6), ("Monazite", 2e6)],
          f"{lone} | {[(d['material'], d.get('planet_radius')) for d in page]} | {rad_rows()}")
    with sqlite3.connect(db) as conn:                   # a row from before 1.6.0: no radius, its body has one
        conn.execute("UPDATE deposit SET planet_radius = NULL WHERE body_id = (SELECT id FROM body "
                     "WHERE name = 'E2E Rad') AND material_id = (SELECT id FROM material WHERE name = 'Monazite')")
    step = 50 / 2_000_000 * 180 / math.pi                                               # 50 m in degrees
    moved = gina(entry("E2E Rad", 1.0 + step, 1.0, planet_radius=None, **rad))
    count = sum(1 for name, _ in rad_rows() if name == "Monazite")
    check("22c 50 m away, no radius on the upload or the row: matched through the body's radius, no second deposit",
          moved.json().get("new") == 0 and count == 1, f"{moved.text[:80]} Monazite rows {count}")
    old = os.path.join(OUT, "radius_upgrade", "ed_deposits.db")                        # own folder: own backups/
    os.makedirs(os.path.dirname(old))
    with sqlite3.connect(db) as source, sqlite3.connect(old) as copy:
        source.backup(copy)
    with sqlite3.connect(old) as conn:
        conn.execute("UPDATE deposit SET planet_radius = NULL WHERE body_id = (SELECT id FROM body "
                     "WHERE name = 'E2E Rad') AND material_id = (SELECT id FROM material WHERE name = 'Monazite')")
        old_top = conn.execute("SELECT MAX(rev) FROM deposit").fetchone()[0]
    code, said = cli("upgrade", env=dict(env, DEPOSITS_DB=old))
    with sqlite3.connect(old) as conn:
        filled = conn.execute("SELECT d.planet_radius, d.rev FROM deposit d JOIN body b ON b.id = d.body_id "
                              "JOIN material m ON m.id = d.material_id "
                              "WHERE b.name = 'E2E Rad' AND m.name = 'Monazite'").fetchall()
    check("22c upgrade on a db with a radius-less row: filled from its body, rev above the old top, said so",
          code == 0 and filled and filled[0][0] == 2e6 and filled[0][1] > old_top
          and "planet_radius taken from another deposit of the same body: " in said,
          f"{code} {filled} top {old_top} | {said.strip()[-160:]}")

    # 23. Mined again: mined_again_at newer than the Depleted mark clears it, from any commander.
    def frank(*entries, **extra):
        return requests.post(url, json={"access_key": keys["Frank"], "deposits": list(entries), **extra}, timeout=10)

    def again_state():
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        got = conn.execute("SELECT d.depleted, d.depleted_time, d.mined_again_time FROM deposit d "
                           "JOIN body b ON b.id = d.body_id WHERE b.name = 'E2E Again'").fetchall()
        conn.close()
        return got

    spot = dict(depleted=True, depleted_at="2026-12-01T10:00:00Z")
    gina(entry("E2E Again", 5.0, 9.0, **spot))
    top = gina().json()["rev"]
    r1 = frank(entry("E2E Again", 5.0, 9.0, depleted=False, mined_again_at="2026-12-05T10:00:00Z"))
    s1 = again_state()
    page = [d for d in gina(after=top).json().get("deposits", []) if d["body"] == "E2E Again"]
    check("23 another commander's mined_again_at after the mark: active again, sent in the download",
          r1.json().get("changed") == 1 and s1 and not s1[0][0] and s1[0][2]
          and page and page[0]["depleted"] is False and page[0]["mined_again_at"] == "2026-12-05T10:00:00Z",
          f"{r1.text[:60]} {s1} {page[:1]}")
    gina(entry("E2E Again", 5.0, 9.0, **spot))
    check("23 the old Depleted mark sent again (12-01, before 12-05): stays active", not again_state()[0][0], str(again_state()))
    gina(entry("E2E Again", 5.0, 9.0, depleted=True, depleted_at="2026-12-10T10:00:00Z"))
    frank(entry("E2E Again", 5.0, 9.0, depleted=False))
    frank(entry("E2E Again", 5.0, 9.0, depleted=False, mined_again_at="2026-12-08T10:00:00Z"))
    check("23 new mark 12-10; depleted false without mined_again_at, or with 12-08: stays depleted",
          bool(again_state()[0][0]), str(again_state()))

    # 24. .env: values from the file, the environment wins, a bad value stops the start with its key.
    env_file = os.path.join(OUT, "test.env")
    with open(env_file, "w", encoding="utf-8") as f:
        f.write("# comment\nMAX_BATCH=2\nPAGE = 7\nTOKEN_DAYS=\"3\"\nBACKUPS_KEPT=\n")
    probe = "import deposits_server as s, deposits_util as u; print(s.MAX_BATCH, s.PAGE, u.TOKEN_DAYS, u.BACKUPS_KEPT, s.RATE_PER_MIN)"
    read = subprocess.run([VPY, "-c", probe], cwd=EXAMPLE, capture_output=True, text=True,
                          env={**env_120, "DEPOSITS_ENV": env_file, "PAGE": "9"})
    check("24 .env read (2, 3), environment wins (PAGE 9), empty and missing keep defaults (14, 120)",
          read.stdout.split() == ["2", "9", "3", "14", "120"], (read.stdout + read.stderr).strip()[-200:])
    with open(env_file, "a", encoding="utf-8") as f:
        f.write("RATE_PER_MIN=lots\n")
    bad = subprocess.run([VPY, "-c", probe], cwd=EXAMPLE, capture_output=True, text=True,
                         env={**env_120, "DEPOSITS_ENV": env_file})
    check("24 RATE_PER_MIN=lots: no start, the message names the key",
          bad.returncode != 0 and "RATE_PER_MIN='lots'" in bad.stderr, bad.stderr.strip()[-160:])

    # 25. Update: release check logs a newer release; update.bat stops, copies, installs, starts again.
    import http.server, io, zipfile                    # noqa: E401
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as z:
        tracked = subprocess.run(["git", "ls-files"], cwd=EXAMPLE, capture_output=True, text=True).stdout.split()
        for name in tracked:
            data = open(os.path.join(EXAMPLE, name), "rb").read()
            if name == "deposits_update.py":
                running = re.search(rb"VERSION = '([^']+)'", data).group(1).decode()
                data = data.replace(f"VERSION = '{running}'".encode(), b"VERSION = '9.9.9'")
            z.writestr(f"EDRhinoSpotterTeamServer-9.9.9/{name}", data)
        z.writestr("EDRhinoSpotterTeamServer-9.9.9/NEW.txt", "new in 9.9.9")
        z.writestr("EDRhinoSpotterTeamServer-9.9.9/.env", "PORT=1\n")
        z.writestr("EDRhinoSpotterTeamServer-9.9.9/../escaped.txt", "x")
        z.writestr("EDRhinoSpotterTeamServer-9.9.9/x\\..\\..\\escaped2.txt", "x")
        z.writestr("EDRhinoSpotterTeamServer-9.9.9/C:/escaped3.txt", "x")
    broken = {"zip": False}

    class Releases(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/releases/latest":
                self.send_response(302)
                self.send_header("Location", "/releases/tag/v9.9.9")
                self.end_headers()
                return
            if self.path == "/archive/refs/tags/v9.9.9.zip" and broken["zip"]:
                self.send_response(500)
                self.end_headers()
                return
            body = zip_buf.getvalue() if self.path == "/archive/refs/tags/v9.9.9.zip" else b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    releases = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Releases)
    threading.Thread(target=releases.serve_forever, daemon=True).start()
    upd = os.path.join(OUT, "upd")
    shutil.copytree(EXAMPLE, upd, ignore=shutil.ignore_patterns(".git", "__pycache__", "server.pid", "server.log", ".env", "backups",
                                                                 "logs", "e2e"))
    port = free_port()
    upd_db = os.path.join(OUT, "upd.db")
    with open(os.path.join(upd, ".env"), "w", encoding="utf-8") as f:
        f.write(f"PORT={port}\nDEPOSITS_DB={upd_db}\n")
    env_before = open(os.path.join(upd, ".env"), encoding="utf-8").read()
    upy = os.path.join(upd, ".venv", "Scripts", "python.exe")
    upd_env = {**{k: v for k, v in env.items() if k not in ("DEPOSITS_DB", "DEPOSITS_ENV", "PID_FILE", "LOG_DIR")},
               "TEAMSERVER_RELEASES": f"http://127.0.0.1:{releases.server_port}"}
    subprocess.run([upy, "deposits_cli.py", "init"], cwd=upd, env=upd_env, capture_output=True)
    subprocess.run([upy, "deposits_cli.py", "add", "Upd"], cwd=upd, env=upd_env, capture_output=True)
    upd_log = open(os.path.join(OUT, "upd_server.log"), "ab")
    subprocess.Popen(["cmd", "/c", os.path.join(upd, "run_server.bat")], cwd=upd, env=upd_env, stdout=upd_log, stderr=upd_log)

    def upd_up():
        try:
            return requests.get(f"http://127.0.0.1:{port}/health", timeout=0.5).status_code == 200
        except requests.RequestException:
            return False
    started = wait_for(upd_up, 30)

    def upd_logs():
        """upd/logs/*, the default LOG_DIR."""
        folder = os.path.join(upd, "logs")
        names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        return "".join(open(os.path.join(folder, n), encoding="utf-8").read() for n in names)
    wait_for(lambda: "update available" in upd_logs(), 10)
    pid_file = os.path.join(upd, "server.pid")
    pid_before = open(pid_file).read().strip() if os.path.exists(pid_file) else None
    said = upd_logs()
    check("25 server start: server.pid written, release check logs 'update available: v9.9.9'",
          started and pid_before and f"update available: v9.9.9 (running {running})" in said, said.strip()[-200:])
    checked = subprocess.run([upy, "deposits_update.py", "check"], cwd=upd, env=upd_env, capture_output=True, text=True)
    check("25 deposits_update.py check: exit 0, names v9.9.9", checked.returncode == 0 and "v9.9.9" in checked.stdout,
          checked.stdout.strip())
    applied = subprocess.run(["cmd", "/c", os.path.join(upd, "update.bat")], cwd=upd, env=upd_env,
                             capture_output=True, text=True, timeout=300)
    back = wait_for(upd_up, 30)
    pid_after = open(pid_file).read().strip() if os.path.exists(pid_file) else None
    version = re.search(r"VERSION = '([^']+)'", open(os.path.join(upd, "deposits_update.py"), encoding="utf-8").read())
    commanders = sqlite3.connect(upd_db).execute("SELECT name FROM commander").fetchall()
    check("25 update.bat: stopped, 9.9.9 files in, .env and db kept, '..' entry not written, server up again with a new pid",
          applied.returncode == 0 and back and pid_after and pid_after != pid_before
          and version and version.group(1) == "9.9.9" and os.path.exists(os.path.join(upd, "NEW.txt"))
          and open(os.path.join(upd, ".env"), encoding="utf-8").read() == env_before
          and commanders == [("Upd",)] and not os.path.exists(os.path.join(OUT, "escaped.txt")),
          f"rc {applied.returncode}, up {back}, pid {pid_before}->{pid_after}, {version and version.group(1)}, "
          f"{commanders} | {applied.stdout.strip()[-200:]} {applied.stderr.strip()[-200:]}")
    redirect = os.path.join(upd, "server.log")                  # empty: DETACHED_PROCESS gives the server a console of its own
    size, mark = os.path.getsize(redirect), len(upd_logs())
    for _ in range(20):
        requests.get(f"http://127.0.0.1:{port}/health?after-update", timeout=5)
    check("25 after update.bat: requests logged in logs/, its earlier lines kept, server.log does not grow",
          os.path.getsize(redirect) == size and upd_logs()[mark:].count("/health?after-update") == 20 and upd_logs().startswith(said),
          f"server.log {size} -> {os.path.getsize(redirect)} bytes")
    check("25 '..', backslash and drive-letter zip entries written nowhere",
          not os.path.exists(os.path.join(OUT, "escaped.txt")) and not os.path.exists(os.path.join(OUT, "escaped2.txt"))
          and not os.path.exists(os.path.join(os.path.dirname(OUT), "escaped2.txt"))
          and not os.path.exists("C:/escaped3.txt") and not any("escaped" in n for n in os.listdir(upd)))
    current = subprocess.run([upy, "deposits_update.py", "check"], cwd=upd, env=upd_env, capture_output=True, text=True)
    check("25 after the update: check exits 1, 'Up to date: 9.9.9'",
          current.returncode == 1 and "Up to date: 9.9.9" in current.stdout, current.stdout.strip())
    check("25 release site unreachable (main server, TEAMSERVER_RELEASES on a closed port): log says no release found, server runs",
          "update check: no release found" in server_log())
    upd_file = os.path.join(upd, "deposits_update.py")

    def downgrade():
        text = open(upd_file, encoding="utf-8").read()
        open(upd_file, "w", encoding="utf-8").write(text.replace("VERSION = '9.9.9'", f"VERSION = '{running}'"))
    downgrade()
    broken["zip"] = True
    failed_dl = subprocess.run([upy, "deposits_update.py", "apply"], cwd=upd, env=upd_env, capture_output=True, text=True, timeout=120)
    pid_kept = open(pid_file).read().strip() if os.path.exists(pid_file) else None
    check("25 download fails (500): exit 1, says nothing changed, server not stopped (same pid, /health 200)",
          failed_dl.returncode == 1 and "nothing changed" in failed_dl.stdout and pid_kept == pid_after and upd_up(),
          f"rc {failed_dl.returncode}, pid {pid_after}->{pid_kept} | {failed_dl.stdout.strip()[-160:]}")
    broken["zip"] = False
    if pid_after:
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid_after], capture_output=True)
    wait_for(lambda: not upd_up(), 10)
    with open(pid_file, "w", encoding="utf-8") as f:        # stale file after a crash, naming a live other process
        f.write(str(os.getpid()))
    stale = subprocess.run(["cmd", "/c", os.path.join(upd, "update.bat")], cwd=upd, env=upd_env,
                           capture_output=True, text=True, timeout=300)
    check("25 stale server.pid naming another live process (no /health): not killed (this harness lives), exit 1, nothing changed",
          stale.returncode == 1 and "nothing changed" in stale.stdout
          and f"VERSION = '{running}'" in open(upd_file, encoding="utf-8").read(),
          f"rc {stale.returncode} | {stale.stdout.strip()[-200:]}")
    os.remove(pid_file)
    backups_upd = os.path.join(OUT, "backups")                 # beside upd.db
    before_upd = set(os.listdir(backups_upd)) if os.path.isdir(backups_upd) else set()
    plain = subprocess.run(["cmd", "/c", os.path.join(upd, "update.bat")], cwd=upd, env=upd_env,
                           capture_output=True, text=True, timeout=300)
    made_upd = sorted((set(os.listdir(backups_upd)) if os.path.isdir(backups_upd) else set()) - before_upd)
    check("25 no server.pid: 'not running', a new backup file of the db, updated, not started",
          plain.returncode == 0 and "Server was not running." in plain.stdout and len(made_upd) == 1
          and "VERSION = '9.9.9'" in open(upd_file, encoding="utf-8").read() and not upd_up(),
          f"rc {plain.returncode}, backups {made_upd} | {plain.stdout.strip()[-200:]}")
    new_mtime = os.stat(os.path.join(upd, "NEW.txt")).st_mtime_ns
    again = subprocess.run(["cmd", "/c", os.path.join(upd, "update.bat")], cwd=upd, env=upd_env,
                           capture_output=True, text=True, timeout=120)
    check("25 update.bat on an up-to-date server: exit 1, 'Up to date', no file touched",
          again.returncode == 1 and "Up to date" in again.stdout and os.stat(os.path.join(upd, "NEW.txt")).st_mtime_ns == new_mtime,
          f"rc {again.returncode} | {again.stdout.strip()[-120:]}")
    releases.shutdown()

    # 26. First start creates the db; admin UI: password, own port, CSRF, add / disable / delete / backup.
    first_db = os.path.join(OUT, "first", "ed_deposits.db")
    os.makedirs(os.path.dirname(first_db))
    admin_port = free_port()
    first_env = {**env, "DEPOSITS_DB": first_db, "ADMIN_PORT": str(admin_port)}
    proc26, base26 = start_server(EXAMPLE, first_env, "first.log")
    with sqlite3.connect(first_db) as conn:
        amounts = sorted(r[0] for r in conn.execute("SELECT name FROM amount"))
    first_log = log_text("first.log")
    check("26 first start without db: tables and lookups made, server up, log says so",
          amounts == ["Depleted", "High", "Low", "Medium"] and "new database ed_deposits.db created" in first_log,
          f"{amounts}")
    try:
        requests.get(f"http://127.0.0.1:{admin_port}/", timeout=2)
        admin_off = False
    except requests.RequestException:
        admin_off = True
    check("26 no ADMIN_PASSWORD: admin port closed, log says off", admin_off and "admin UI off" in first_log)
    stop_server(proc26)
    foreign_db = os.path.join(OUT, "first", "other.db")
    with sqlite3.connect(foreign_db) as conn:
        conn.execute("CREATE TABLE notes (text TEXT)")
        conn.execute("INSERT INTO notes VALUES ('keep me')")
    foreign = subprocess.run([VPY, "-c", "import deposits_server"], cwd=EXAMPLE, capture_output=True, text=True,
                             env={**first_env, "DEPOSITS_DB": foreign_db})
    with sqlite3.connect(foreign_db) as conn:
        tables = sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
        kept = conn.execute("SELECT text FROM notes").fetchall()
    check("26 first start on a db of another program: no start, says init, its table and row untouched",
          foreign.returncode != 0 and "deposits_cli.py init" in foreign.stderr and tables == ["notes"] and kept == [("keep me",)],
          f"{tables} {kept} | {foreign.stderr.strip()[-120:]}")
    missing_dir = subprocess.run([VPY, "-c", "import deposits_server"], cwd=EXAMPLE, capture_output=True, text=True,
                                 env={**first_env, "DEPOSITS_DB": os.path.join(OUT, "no_such_dir", "x.db")})
    check("26 DEPOSITS_DB in a missing folder: one-line message, no traceback",
          missing_dir.returncode != 0 and "does not exist" in missing_dir.stderr and "Traceback" not in missing_dir.stderr,
          missing_dir.stderr.strip()[-160:])

    def admin_closed_with(extra, log_name):
        proc, base_x = start_server(EXAMPLE, {**first_env, **extra}, log_name)
        try:
            requests.get(f"http://127.0.0.1:{admin_port}/", timeout=2)
            closed = False
        except requests.RequestException:
            closed = True
        up = requests.get(base_x + "/health", timeout=5).status_code == 200
        stop_server(proc)
        return closed and up, log_text(log_name)
    ok_short, short_log = admin_closed_with({"ADMIN_PASSWORD": "short"}, "short.log")
    check("26 ADMIN_PASSWORD under 12 characters: upload server runs, admin UI off with an ERROR, password not in the log",
          ok_short and "ERROR admin UI off: ADMIN_PASSWORD" in short_log and "short" not in short_log.replace("short.log", ""),
          short_log.strip()[-160:])
    ok_all, all_log = admin_closed_with({"ADMIN_PASSWORD": "e2e-Admin-x7Kq2Lm9Pz", "ADMIN_HOST": "0.0.0.0"}, "allhosts.log")
    check("26 ADMIN_HOST=0.0.0.0 (every interface): admin UI off with an ERROR, upload server runs",
          ok_all and "ERROR admin UI off: ADMIN_HOST=0.0.0.0" in all_log, all_log.strip()[-160:])
    blocker = socket.create_server(("127.0.0.1", admin_port))
    ok_busy, busy_log = admin_closed_with({"ADMIN_PASSWORD": "e2e-Admin-x7Kq2Lm9Pz"}, "busy.log")
    blocker.close()
    check("26 ADMIN_PORT taken: admin UI off with an ERROR naming the port, upload server runs",
          ok_busy and f"ERROR admin UI off: port {admin_port}" in busy_log, busy_log.strip()[-160:])

    password = "e2e-Admin-" + "x7Kq2Lm9Pz"
    proc26, base26 = start_server(EXAMPLE, {**first_env, "ADMIN_PASSWORD": password}, "admin.log")
    admin = f"http://127.0.0.1:{admin_port}"

    def admin_up():
        try:
            requests.get(admin + "/", timeout=1)
            return True
        except requests.RequestException:
            return False
    wait_for(admin_up, 10)
    auth = ("admin", password)
    origin = {"Origin": admin}
    main_root = requests.get(base26 + "/", timeout=5).status_code
    no_auth = requests.get(admin + "/", timeout=5)
    wrong = requests.get(admin + "/", auth=("admin", "wrong-password-1"), timeout=5)
    home = requests.get(admin + "/", auth=auth, timeout=5)
    check("26 admin only on its own port: main port / is 404; admin 401 without and with a wrong password, 200 with it",
          main_root == 404 and no_auth.status_code == 401 and "Basic" in no_auth.headers.get("WWW-Authenticate", "")
          and wrong.status_code == 401 and home.status_code == 200 and "RhinoSpotter team server" in home.text,
          f"main {main_root}, none {no_auth.status_code}, wrong {wrong.status_code}, right {home.status_code}")
    check("26 admin answers carry X-Frame-Options DENY and a CSP",
          home.headers.get("X-Frame-Options") == "DENY" and "frame-ancestors 'none'" in home.headers.get("Content-Security-Policy", ""))
    csrf_none = requests.post(admin + "/commanders", data={"name": "Mallory"}, auth=auth, timeout=5, allow_redirects=False)
    csrf_foreign = requests.post(admin + "/commanders", data={"name": "Mallory"}, auth=auth, timeout=5,
                                 headers={"Origin": "http://evil.example"}, allow_redirects=False)
    with sqlite3.connect(first_db) as conn:
        mallory = conn.execute("SELECT count(*) FROM commander WHERE name='Mallory'").fetchone()[0]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))                      # TEST-NET-1: no packet is sent for UDP connect
            lan_ip = probe.getsockname()[0]
        except OSError:
            lan_ip = None
    if lan_ip and not lan_ip.startswith("127."):
        try:
            requests.get(f"http://{lan_ip}:{admin_port}/", timeout=2)
            lan_closed = False
        except requests.RequestException:
            lan_closed = True
        check("26 ADMIN_HOST 127.0.0.1: the admin port does not answer on this PC's LAN address", lan_closed, lan_ip)
    else:
        check("26 LAN address of this PC found for the bind check (premise)", False, str(lan_ip))
    browser_like = requests.post(admin + "/commanders", data={"name": "Browser Ann"}, auth=auth, timeout=5,
                                 headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
    cross = requests.post(admin + "/commanders", data={"name": "Mallory"}, auth=auth, timeout=5, allow_redirects=False,
                          headers={"Origin": admin, "Sec-Fetch-Site": "cross-site"})
    check("26 browser form POST (Origin null, Sec-Fetch-Site same-origin): accepted; Sec-Fetch-Site cross-site: 403",
          browser_like.status_code == 200 and "Browser Ann added" in browser_like.text and cross.status_code == 403,
          f"{browser_like.status_code}, {cross.status_code}")
    check("26 Referrer-Policy same-origin (no-referrer would make browsers send Origin: null)",
          home.headers.get("Referrer-Policy") == "same-origin", home.headers.get("Referrer-Policy"))
    check("26 POST without Origin or from another site: 403, nothing added (CSRF)",
          csrf_none.status_code == 403 and csrf_foreign.status_code == 403 and mallory == 0,
          f"{csrf_none.status_code}, {csrf_foreign.status_code}, rows {mallory}")

    def add_cmdr(name):
        page = requests.post(admin + "/commanders", data={"name": name}, auth=auth, headers=origin, timeout=5)
        found = re.search(r"<code>([0-9a-f]{64})</code>", page.text)
        return page, found.group(1) if found else None
    page_ann, key_ann = add_cmdr("Ann<b>")
    _, key_bob = add_cmdr("Bob")
    dup, key_dup = add_cmdr("Bob")
    home = requests.get(admin + "/", auth=auth, timeout=5)
    check("26 add: page shows the 64-hex key once, the home page only its first 4; name HTML escaped; duplicate refused without 500",
          key_ann and key_bob and key_ann not in home.text and key_ann[:4] in home.text and "Ann&lt;b&gt;" in home.text
          and "Ann<b>" not in home.text and dup.status_code == 200 and "exists already" in dup.text and key_dup is None,
          f"dup {dup.status_code}")
    url26 = base26 + "/submit"
    ann_entries = [entry("E2E Admin A", 10.0, 20.0, system="Sys<script>alert(1)</script>"),
                   entry("E2E Admin B", 11.0, 21.0), entry("E2E Admin C", 12.0, 22.0)]
    bob_own = requests.post(url26, json={"access_key": key_bob, "deposits": [entry("E2E Admin Bob", 13.0, 23.0)]}, timeout=10)
    first = requests.post(url26, json={"access_key": key_ann, "deposits": ann_entries}, timeout=10)   # Ann's C: newest rev
    ann_token = first.json().get("upload_token") if first.status_code == 200 else None
    check("26 a key added in the admin UI uploads", first.status_code == 200 and first.json().get("new") == 3
          and bob_own.status_code == 200, f"{first.status_code} {first.text[:100]}")

    with sqlite3.connect(first_db) as conn:
        ann_id = conn.execute("SELECT id FROM commander WHERE name='Ann<b>'").fetchone()[0]

    def token_says(token):
        probe = ("import datetime, sys, deposits_orm as o, deposits_util as u\n"
                 "with o.SessionFactory() as s: print(u.read_token(s, sys.argv[1], datetime.datetime.utcnow()))")
        return subprocess.run([VPY, "-c", probe, token], cwd=EXAMPLE, env=first_env, capture_output=True, text=True).stdout.strip()
    said_user = token_says(ann_token)
    made_admin = requests.post(admin + f"/commanders/{ann_id}/role", data={"role": "admin"}, auth=auth, headers=origin,
                               timeout=5, allow_redirects=False).status_code
    as_admin = requests.post(url26, json={"access_key": key_ann, "deposits": []}, timeout=10)
    new_token = as_admin.json().get("upload_token", "") if as_admin.status_code == 200 else ""
    said_admin = token_says(new_token)
    forged = token_says(new_token[:-3] + ("AAA" if not new_token.endswith("AAA") else "BBB"))
    ann_token = new_token
    check("26 role: token carries name and role (user, then admin after the switch), signature checked, upload same for both",
          "'name': 'Ann<b>'" in said_user and "'role': 'user'" in said_user and made_admin == 303
          and as_admin.status_code == 200 and "'role': 'admin'" in said_admin and forged == "None",
          f"{said_user[:80]} | {said_admin[:80]} | {forged}")
    def set_active(value):
        return requests.post(admin + f"/commanders/{ann_id}/active", data={"active": value}, auth=auth,
                             headers=origin, timeout=5, allow_redirects=False).status_code
    off = set_active(0)
    by_key = requests.post(url26, json={"access_key": key_ann, "deposits": []}, timeout=10).status_code
    by_token = requests.post(url26, json={"access_key": ann_token, "deposits": []}, timeout=10).status_code
    on = set_active(1)
    again_token = requests.post(url26, json={"access_key": ann_token, "deposits": []}, timeout=10).status_code
    check("26 disable: key and upload token 401; enable: token works again",
          off == 303 and by_key == 401 and by_token == 401 and on == 303 and again_token == 200,
          f"off {off}, key {by_key}, token {by_token}, on {on}, token {again_token}")

    def bob_download(after=0):
        got = requests.post(url26, json={"access_key": key_bob, "deposits": [], "after": after}, timeout=10).json()
        return got.get("rev"), got.get("more"), sorted(d["body"] for d in got.get("deposits", []))
    find = requests.get(admin + "/deposits", params={"q": "Sys<script>"}, auth=auth, timeout=5)
    check("26 find: system with <script> found and shown escaped",
          find.status_code == 200 and "Sys&lt;script&gt;" in find.text and "<script>" not in find.text)
    with sqlite3.connect(first_db) as conn:
        top_id = conn.execute("SELECT id FROM deposit ORDER BY rev DESC LIMIT 1").fetchone()[0]
        top_body = conn.execute("SELECT b.name FROM deposit d JOIN body b ON b.id=d.body_id WHERE d.id=?", (top_id,)).fetchone()[0]
        a_id = conn.execute("SELECT d.id FROM deposit d JOIN body b ON b.id=d.body_id WHERE b.name='E2E Admin A'").fetchone()[0]
    rev_before, _, _ = bob_download()
    deleted = [requests.post(admin + f"/deposits/{i}/delete", data={"back": "/deposits"}, auth=auth, headers=origin,
                             timeout=5, allow_redirects=False).status_code for i in (top_id, a_id)]
    rev_after, more, bodies = bob_download()
    _, more_tail, tail = bob_download(rev_before)
    check("26 delete one (incl. the newest rev): gone from a teammate's download, rev raised, more false (no paging loop)",
          deleted == [303, 303] and top_body not in bodies and "E2E Admin A" not in bodies and len(bodies) == 2
          and rev_after > rev_before and more is False and more_tail is False and tail == [],
          f"{deleted}, {bodies}, rev {rev_before}->{rev_after}, more {more}/{more_tail}")
    resend = requests.post(url26, json={"access_key": ann_token, "deposits": [ann_entries[0]]}, timeout=10).json()
    _, _, bodies2 = bob_download()
    check("26 the spotter's resend of a deleted deposit: counted same, stays deleted",
          resend.get("same") == 1 and resend.get("new") == 0 and "E2E Admin A" not in bodies2, str(resend))
    wrong_confirm = requests.post(admin + f"/commanders/{ann_id}/delete-deposits", data={"confirm": "Ann"},
                                  auth=auth, headers=origin, timeout=5)
    _, _, bodies3 = bob_download()
    right_confirm = requests.post(admin + f"/commanders/{ann_id}/delete-deposits", data={"confirm": "Ann<b>"},
                                  auth=auth, headers=origin, timeout=5, allow_redirects=False).status_code
    _, _, bodies4 = bob_download()
    check("26 delete all of a commander: wrong name deletes nothing, right name removes only theirs",
          "Nothing deleted" in wrong_confirm.text and bodies3 == bodies2 and right_confirm == 303
          and bodies4 == ["E2E Admin Bob"], f"{bodies3} -> {bodies4}")
    home = requests.get(admin + "/", auth=auth, timeout=5).text
    check("26 status counts live and deleted apart",
          '<span class="big" id="live">1</span><span class="dim" id="deleted">3 deleted</span>' in home,
          re.sub(r"\s+", " ", home)[:300])
    backup_dir26 = os.path.join(os.path.dirname(first_db), "backups")
    before_b = set(os.listdir(backup_dir26)) if os.path.isdir(backup_dir26) else set()
    made = requests.post(admin + "/backup", auth=auth, headers=origin, timeout=10, allow_redirects=False).status_code
    after_b = set(os.listdir(backup_dir26)) if os.path.isdir(backup_dir26) else set()
    new_b = sorted(after_b - before_b)
    home = requests.get(admin + "/", auth=auth, timeout=5).text
    check("26 Back up now: a new file in backups/, listed as last backup",
          made == 303 and len(new_b) == 1 and f'<span id="last-backup"><span class="mono clip">{new_b[0]}</span>' in home, f"{made}, {new_b}")
    # A live deposit 35 m from a deleted one (uploads cannot make that pair: the second would match the first,
    # so the deleted copy is planted in the db): an upload 6 m from the deleted one updates the live one.
    near_live = requests.post(url26, json={"access_key": key_bob, "deposits": [entry("E2E Near", 50.0010, 60.0)]}, timeout=10).json()
    with sqlite3.connect(first_db) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(deposit)") if r[1] != "id"]
        conn.execute(f"INSERT INTO deposit ({', '.join(cols)}) SELECT {', '.join(cols)} FROM deposit d"
                     " WHERE d.body_id = (SELECT id FROM body WHERE name='E2E Near')")
        conn.execute("UPDATE deposit SET latitude=50.0, deleted_time='2026-12-13 10:00:00', rev=(SELECT max(rev)+1 FROM deposit)"
                     " WHERE id=(SELECT max(id) FROM deposit)")
    near_upd = requests.post(url26, json={"access_key": key_bob, "deposits": [entry("E2E Near", 50.00005, 60.0, rigs=7)]}, timeout=10).json()
    with sqlite3.connect(first_db) as conn:
        live_rigs = conn.execute("SELECT d.rigs FROM deposit d JOIN body b ON b.id=d.body_id WHERE b.name='E2E Near'"
                                 " AND d.deleted_time IS NULL").fetchall()
    check("26 live deposit wins over a nearer deleted one: the upload changes the live row",
          near_live.get("new") == 1 and near_upd.get("changed") == 1 and live_rigs == [(7,)], f"{near_live} {near_upd} {live_rigs}")
    pages = requests.get(admin + "/", auth=auth, timeout=5).text + requests.get(admin + "/deposits", auth=auth, timeout=5).text
    check("26 admin pages never show the admin password", password not in pages)
    with sqlite3.connect(first_db) as conn:
        victims = [r[0] for r in conn.execute("SELECT id FROM deposit WHERE deleted_time IS NULL")]
    race_errors = []

    def race_upload(i):
        r = requests.post(url26, json={"access_key": key_bob, "deposits": [entry(f"E2E Race {i}", 30.0 + i, 40.0)]}, timeout=20)
        if r.status_code != 200:
            race_errors.append(r.status_code)

    def race_delete(deposit_id):
        r = requests.post(admin + f"/deposits/{deposit_id}/delete", data={"back": "/deposits"}, auth=auth,
                          headers=origin, timeout=20, allow_redirects=False)
        if r.status_code != 303:
            race_errors.append(r.status_code)
    threads = [threading.Thread(target=race_upload, args=(i,)) for i in range(10)] + \
              [threading.Thread(target=race_delete, args=(v,)) for v in victims]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with sqlite3.connect(first_db) as conn:
        revs = [r[0] for r in conn.execute("SELECT rev FROM deposit")]
    check(f"26 10 uploads and {len(victims)} admin deletes at once: all answered, every rev distinct (one WRITE_LOCK)",
          not race_errors and None not in revs and len(set(revs)) == len(revs), f"errors {race_errors}, {len(revs)} rows")

    # The wrong password above was the 1st; 9 more make FAILS_ALLOWED = 10.
    # 27. Plugin 8.1.0 on Dan's PC against this server: id, team flag, terrain, depleted_by, deleted flag,
    # team bookmarks upload marks only, hide list, Reload, upload_data.json version 1 -> one full download.
    _, key_cara = add_cmdr("Cara")
    _, key_dan = add_cmdr("Dan")
    requests.post(url26, json={"access_key": key_cara, "deposits": [entry("E2E T1", 30.0, 40.0, terrain="hills", body_id=3),
                                                                     entry("E2E T2", 31.0, 41.0, terrain="flat")]}, timeout=10)
    saved_paths = database.PATH, upload.UPLOAD_DATA_FILEPATH
    dan_dir = os.path.join(OUT, "dan")
    os.makedirs(dan_dir)
    database.PATH = os.path.join(dan_dir, "rhinospotter.db")
    upload.UPLOAD_DATA_FILEPATH = pathlib.Path(dan_dir, "upload_data.json")
    spotcard.save({"system": "E2E Dan", "planet_name": "E2E Dan 1", "commodity": "Monazite", "latitude": 5.0,
                   "longitude": 6.0, "planet_radius": 2_000_000.0, "rigs": 2, "amount": "High", "density": "High",
                   "location_index": 1, "marked_at": "2026-12-13T10:00:00+00:00", "commander": "Dan", "terrain": "flat"})
    log_path = os.path.join(OUT, "upload.log")

    def dan(body):
        return next((b for b in rs_api.bookmarks() if b["body"] == body), None)

    def server_row(body):
        with sqlite3.connect(first_db) as conn:
            return conn.execute("SELECT d.id, t.name, d.depleted, c.name FROM deposit d JOIN body b ON b.id = d.body_id "
                                "LEFT JOIN terrain t ON t.id = d.terrain_id "
                                "LEFT JOIN commander c ON c.id = d.depleted_by_id WHERE b.name = ?", (body,)).fetchone()

    def dan_round(timeout=8):
        size = len(open(log_path, encoding="utf-8").read())
        status = plugin_upload(url26, key_dan, fresh=False, timeout=timeout)
        return status, open(log_path, encoding="utf-8").read()[size:]

    status = plugin_upload(url26, key_dan)
    t1, t2 = dan("E2E T1"), dan("E2E T2")
    check("27 Dan (8.1.0) downloads Cara's two: team, server id, the spotter's terrain, commander Cara",
          bool(t1 and t2) and t1["team"] and t2["team"] and isinstance(t1["server_id"], int)
          and t1["terrain"] == "hills" and t2["terrain"] == "flat" and t1["commander"] == "Cara",
          f"{status!r}, {t1 and {k: t1[k] for k in ('team', 'server_id', 'terrain', 'commander')}}")
    check("27 Dan (8.1.2) takes body_id from the download: T1 3, T2 none",
          bool(t1 and t2) and t1.get("body_id") == 3 and t2.get("body_id") is None,
          f"{t1 and t1.get('body_id')}, {t2 and t2.get('body_id')}")
    own = dan("E2E Dan 1")
    check("27 Dan's own bookmark: not team, uploaded with its terrain", own and not own["team"]
          and server_row("E2E Dan 1")[1] == "flat", str(server_row("E2E Dan 1")))
    set_bookmark(t1["id"], rigs=9, note="mine", density="Low")
    _, tail = dan_round()
    with sqlite3.connect(first_db) as conn:
        rigs_t1 = conn.execute("SELECT d.rigs FROM deposit d JOIN body b ON b.id = d.body_id WHERE b.name = 'E2E T1'").fetchone()
    check("27 rigs, note, density edited on a team bookmark: not uploaded (team checksum: marks only), server rigs 3",
          "Uploading" not in tail and rigs_t1 == (3,), f"{rigs_t1}, {tail[-120:]!r}")
    set_bookmark(t1["id"], depleted_at="2026-12-13T12:00:00+00:00")
    status, tail = dan_round()
    check("27 Dan marks the team bookmark T1 depleted: uploaded, server depleted_by Dan",
          "Uploading 1 bookmarks" in tail and server_row("E2E T1")[2] and server_row("E2E T1")[3] == "Dan",
          f"{status!r}, {server_row('E2E T1')}")
    requests.post(url26, json={"access_key": key_cara, "deposits": [
        entry("E2E T2", 31.0, 41.0, terrain="flat", depleted=True, depleted_at="2026-12-13T12:30:00Z")]}, timeout=10)
    dan_round()
    t2 = dan("E2E T2")
    check("27 Cara marks T2 depleted: Dan's copy depleted, depleted_by Cara",
          t2 and t2["depleted"] and t2["depleted_by"] == "Cara", str(t2 and (t2["depleted"], t2["depleted_by"])))
    requests.post(url26, json={"access_key": key_cara, "deposits": [entry("E2E T1", 30.0, 40.0, terrain="flat")]}, timeout=10)
    dan_round()
    check("27 the spotter changes T1's terrain to flat: Dan's team copy follows",
          dan("E2E T1")["terrain"] == "flat", str(dan("E2E T1")["terrain"]))
    gone = requests.post(admin + f"/deposits/{server_row('E2E T2')[0]}/delete", data={"back": "/deposits"}, auth=auth,
                         headers=origin, timeout=5, allow_redirects=False).status_code
    dan_round()
    t2 = dan("E2E T2")
    flagged = team.deleted_on_server()
    check("27 admin deletes T2: Dan's copy stays, flagged deleted on server, listed for removal",
          gone == 303 and t2 and t2["deleted_on_server"] and [b["body"] for b in flagged] == ["E2E T2"],
          f"{gone}, {[b['body'] for b in flagged]}")
    removed = team.remove_deleted()
    check("27 'Remove bookmarks deleted on server': 1 removed, T1 and Dan's own stay",
          removed == 1 and dan("E2E T2") is None and dan("E2E T1") and dan("E2E Dan 1"), str(removed))
    t1 = dan("E2E T1")
    team.hide(t1["server_id"])
    cards.delete({"id": t1["id"]})
    requests.post(url26, json={"access_key": key_cara, "deposits": [entry("E2E T1", 30.0, 40.0, terrain="flat", amount="Low")]},
                  timeout=10)
    dan_round()
    check("27 Dan deletes T1 locally (hide list), Cara changes it: not downloaded again",
          dan("E2E T1") is None and t1["server_id"] in team.hidden(), str(team.hidden()))
    upload.UploadCore().reload_team()
    dan_round()
    check("27 'Reload team bookmarks': hide list empty, T1 back with its server id",
          not team.hidden() and dan("E2E T1") and dan("E2E T1")["server_id"] == t1["server_id"], str(team.hidden()))
    set_bookmark(dan("E2E T1")["id"], server_id=None)
    data = json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))
    data["version"] = 1
    upload.UPLOAD_DATA_FILEPATH.write_text(json.dumps(data), encoding="utf-8")
    _, first = dan_round()
    data = json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8"))
    _, second = dan_round()
    check("27 upload_data.json from 8.0.0 (version 1): downloads from rev 0 once (server id filled again), saved as the "
          f"plugin's version ({upload.UPLOAD_DATA_VERSION})",
          dan("E2E T1")["server_id"] == t1["server_id"] and data["version"] == upload.UPLOAD_DATA_VERSION
          and "Download:" in first
          and "Download:" not in second, f"{dan('E2E T1')['server_id']}, version {data['version']}, second round {second.count('Download:')} downloads")
    team.hide(999999)
    plugin_upload(url26 + "?other", key_dan, fresh=False, timeout=8)
    check("27 Server URL changed: hide list emptied (server ids are per server)", not team.hidden(), str(team.hidden()))

    # 28. Plugin 8.1.0 on Gus's PC, Gus added on trial (upload only until allowed): own bookmark up, no team
    # bookmarks down; after Allow download now the next EDMC start downloads the team's.
    trial_page = requests.post(admin + "/commanders", data={"name": "Gus", "trial": "open"}, auth=auth, headers=origin, timeout=5)
    key_gus = re.search(r"<code>([0-9a-f]{64})</code>", trial_page.text).group(1)
    gus_dir = os.path.join(OUT, "gus")
    os.makedirs(gus_dir)
    database.PATH = os.path.join(gus_dir, "rhinospotter.db")
    upload.UPLOAD_DATA_FILEPATH = pathlib.Path(gus_dir, "upload_data.json")
    spotcard.save({"system": "E2E Gus", "planet_name": "E2E Gus 1", "commodity": "Monazite", "latitude": 7.0,
                   "longitude": 8.0, "planet_radius": 2_000_000.0, "rigs": 2, "amount": "High", "density": "High",
                   "location_index": 1, "marked_at": "2026-12-13T10:00:00+00:00", "commander": "Gus"})
    size = len(open(log_path, encoding="utf-8").read())
    status = plugin_upload(url26, key_gus)
    trial_log = open(log_path, encoding="utf-8").read()[size:]
    with sqlite3.connect(first_db) as conn:
        gus_id = conn.execute("SELECT id FROM commander WHERE name = 'Gus'").fetchone()[0]
        gus_rows = conn.execute("SELECT COUNT(*) FROM deposit d JOIN body b ON b.id = d.body_id WHERE b.name = 'E2E Gus 1'").fetchone()[0]
    check("28 Gus on trial (8.1.0): own bookmark uploaded, no team bookmark downloaded, no download request",
          gus_rows == 1 and dan("E2E T1") is None and "Download:" not in trial_log and "Upload only for now" in trial_page.text,
          f"{status!r}, rows {gus_rows}")
    allowed = requests.post(admin + f"/commanders/{gus_id}/trial", auth=auth, headers=origin, timeout=5, allow_redirects=False)
    status = plugin_upload(url26, key_gus, fresh=False)
    t1_gus = dan("E2E T1")
    check("28 Allow download now, next EDMC start: Gus downloads the team's bookmarks (T1 team, server id)",
          allowed.status_code == 303 and bool(t1_gus) and t1_gus["team"] and t1_gus["server_id"] == t1["server_id"],
          f"{allowed.status_code}, {status!r}")
    database.PATH, upload.UPLOAD_DATA_FILEPATH = saved_paths

    guesses = [requests.get(admin + "/", auth=("admin", f"guess-{i:04d}-xxxx"), timeout=5).status_code for i in range(9)]
    locked = requests.get(admin + "/", auth=auth, timeout=5).status_code
    check("26 10 wrong passwords: then 429 even with the right one", guesses == [401] * 9 and locked == 429,
          f"{guesses}, then {locked}")
    stop_server(proc26)
    admin_log = log_text("admin.log")
    check("26 server log: admin actions named, no password and no key in it",
          "admin: commander 'Bob' added" in admin_log and "admin: deposit" in admin_log and password not in admin_log
          and key_ann not in admin_log and key_bob not in admin_log, admin_log.count("admin:"))

    # 20. Fuzz: 110 requests with mutated entries (Frank's key), 100 junk bodies before the key check.
    rng = random.Random(20261213)
    junk_values = [None, True, -1, 0, 2 ** 70, -1e308, 1e308, "", " ", "..", "x" * 5000, "\u202e\x00\n",
                   "Z", [], {}, [1, 2], {"a": 1}, "2026-13-45", "0001-01-01T00:00:00+14:00", "NaN"]
    codes = collections.Counter()
    for _ in range(110):
        batch = []
        for _ in range(rng.randint(0, 5)):
            e = entry(f"E2E Fuzz {rng.randint(0, 9)}", rng.uniform(-90, 90), rng.uniform(-180, 180))
            for key in rng.sample(sorted(e), rng.randint(1, 4)):
                if rng.random() < 0.2:
                    del e[key]
                else:
                    e[key] = rng.choice(junk_values)
            batch.append(e if rng.random() < 0.9 else rng.choice(junk_values))
        body = {"access_key": keys["Frank"], "deposits": batch}
        if rng.random() < 0.2:
            body["after"] = rng.choice(junk_values)
        codes[requests.post(url, json=body, timeout=10).status_code] += 1
    for _ in range(100):
        raw = rng.choice([b"", b"{", b"[]", b"null", b'{"access_key": 5}', b'{"deposits": "x"}',
                          bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 300)))])
        codes[requests.post(url, data=raw, headers={"Content-Type": "application/json"}, timeout=10).status_code] += 1
    check("20 fuzz: 210 mutated or junk requests, no 500, server still answers /health",
          500 not in codes and requests.get(base + "/health", timeout=5).status_code == 200, str(dict(codes)))

    # 29. Log files: start, size, age, count, a file held open, midnight, a LOG_DIR that cannot be written.
    today = datetime.date.today()
    folder = log_dir("rotate.log")
    os.makedirs(folder)

    def day_file(days_ago, number=1):
        return f"server-{today - datetime.timedelta(days=days_ago)}.{number}.log"
    for name in (day_file(2), day_file(3), day_file(20), "notes.txt", "server-old.log"):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(f"seed {name}\n")
    log_env = {**env, "LOG_DAYS": "3", "LOG_MB": "1"}
    proc29, base29 = start_server(EXAMPLE, log_env, "rotate.log")
    names = set(os.listdir(folder))
    check("29 start with LOG_DAYS=3: today's file made, 2 days old kept, 3 and 20 days old deleted, other files kept",
          names == {day_file(0), day_file(2), "notes.txt", "server-old.log"}, str(sorted(names)))
    held = open(os.path.join(folder, day_file(2)), encoding="utf-8")      # a log viewer: Windows refuses the delete
    session = requests.Session()

    def flood(megabytes):
        """/health requests, each about 8 KB in the access log; the statuses seen."""
        return {session.get(f"{base29}/health?{'x' * 8000}", timeout=10).status_code
                for _ in range(megabytes * 135)}
    statuses = flood(4)
    sizes = {name: os.path.getsize(os.path.join(folder, name)) for name in os.listdir(folder)}
    newest = [day_file(0, n) for n in range(3, 6)]
    check("29 4 MB logged with LOG_MB=1 and the oldest file open elsewhere: every request 200, no file over 1 MB",
          statuses == {200} and set(newest) <= set(sizes) and max(sizes.values()) <= 1024 * 1024,
          f"{statuses} {sizes}")
    held.close()
    flood(1)
    names = {name for name in os.listdir(folder) if name.startswith("server-2")}
    check("29 file closed again: the next new file deletes it, newest 3 left", names == {day_file(0, n) for n in (4, 5, 6)},
          str(sorted(names)))
    console = os.path.getsize(os.path.join(OUT, "rotate.log"))
    check("29 console sent to a file: start lines only, no request", console < 2000
          and "/health" not in open(os.path.join(OUT, "rotate.log"), encoding="utf-8").read(), f"{console} bytes")
    stop_server(proc29)
    before = os.path.getsize(os.path.join(folder, day_file(0, 6)))
    proc29, base29 = start_server(EXAMPLE, log_env, "rotate.log")
    after = os.path.getsize(os.path.join(folder, day_file(0, 6)))
    names = {name for name in os.listdir(folder) if name.startswith("server-2")}
    check("29 restart on the same day: appends to the newest file, no new one",
          after > before and names == {day_file(0, n) for n in (4, 5, 6)}, f"{before} -> {after}, {sorted(names)}")
    stop_server(proc29)

    midnight = os.path.join(OUT, "midnight")
    probe = ("import datetime, logging, sys, deposits_log as d\n"
             "day = [datetime.date(2027, 2, 27)]\n"
             "d._today = lambda: day[0]\n"
             "log = d.DayFiles(sys.argv[1], 3, 10 ** 6)\n"
             "for step in range(5):\n"
             "    log.emit(logging.LogRecord('x', 20, '', 0, f'line {step}', None, None))\n"
             "    day[0] += datetime.timedelta(days=1)\n")
    ran = subprocess.run([VPY, "-c", probe, midnight], cwd=EXAMPLE, env=env, capture_output=True, text=True)
    written = {name: open(os.path.join(midnight, name), encoding="utf-8").read() for name in os.listdir(midnight)}
    check("29 midnight, 5 days over a month end: one file a day with its own line, the last 3 left",
          written == {"server-2027-03-01.1.log": "line 2\n", "server-2027-03-02.1.log": "line 3\n",
                      "server-2027-03-03.1.log": "line 4\n"}, f"{written} {ran.stderr[-200:]}")

    with open(log_dir("nolog.log"), "w") as f:                 # LOG_DIR is a file
        f.write("not a folder")
    proc29, base29 = start_server(EXAMPLE, env, "nolog.log")
    code = requests.get(base29 + "/health?still-logged", timeout=5).status_code
    stop_server(proc29)
    said = open(os.path.join(OUT, "nolog.log"), encoding="utf-8").read()
    check("29 LOG_DIR cannot be written: server runs, ERROR says so, the console keeps the log",
          code == 200 and "ERROR no log files: LOG_DIR cannot be written" in said and "/health?still-logged" in said,
          said.strip()[-200:])

    port = free_port()
    piped = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--port", str(port)], cwd=EXAMPLE,
                             env=dict(env, LOG_DIR=log_dir("pipe")), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    servers.append(piped)

    def piped_up():
        try:
            return requests.get(f"http://127.0.0.1:{port}/health?piped", timeout=0.5).status_code == 200
        except requests.RequestException:
            return False
    up = wait_for(piped_up, 20)
    piped.terminate()
    said = piped.communicate(timeout=10)[0].decode("utf-8", "replace")
    in_file = "".join(open(os.path.join(log_dir("pipe"), n), encoding="utf-8").read() for n in os.listdir(log_dir("pipe")))
    check("29 console is a pipe (journal, terminal): the request is there and in the log file",
          up and "/health?piped" in said and "/health?piped" in in_file, said.strip()[-160:])

    log = server_log()
    reasons = ("entry 0 skipped: bad date", "entry 1 skipped: missing latitude",
               "entry 2 skipped: depleted not true/false")
    check("12 server log names each skipped entry and why", log_before_19.count("skipped:") == 3
          and all(reason in log_before_19 for reason in reasons), f"{log_before_19.count('skipped:')} skipped lines")
    check("15 server log: one error, the injected one, batch rolled back",
          log.count(" ERROR ") == 1 and "batch of 2 rolled back" in log and "e2e boom" in log,
          f"{log.count(' ERROR ')} ERROR lines")


try:
    main()
except Exception:
    check("harness ran to the end", False, traceback.format_exc()[-400:])
finally:
    for proc in servers:
        if proc.poll() is None:
            stop_server(proc)

for path, st in live_before.items():
    now = os.stat(path)
    check(f"14 live {os.path.basename(path)} untouched", (st.st_size, st.st_mtime_ns) == (now.st_size, now.st_mtime_ns))
check("14 harness db is the run copy", database.PATH.startswith(OUT), database.PATH)

with open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8") as report:
    report.write(f"deposits server E2E  {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    report.write(f"{len(lines) - failed}/{len(lines)} passed\n\n" + "\n".join(lines) + "\n")
print(f"{len(lines) - failed}/{len(lines)} passed  ->  {OUT}")
sys.exit(1 if failed else 0)
