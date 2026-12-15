"""E2E harness: deposits_cli.py dedupe on a server filled with the plugin's live bookmarks. Premise: dedupe.md.

Run with the plugin's Python (3.13, requests):  python e2e/dedupe_e2e.py
Needs: .venv in this repo; the plugin checkout in PLUGIN_DIR (default the EDMC plugins folder); the plugin's live db
(copied, never written). Writes e2e/out/dedupe_e2e/report.txt, dedupe logs, server.log, upload.log.
Exit code 1 on a failure.
"""

import collections
import glob
import json
import logging
import math
import os
import e2eout
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import types

if __name__ != "__main__":
    sys.exit("dedupe_e2e.py is a test script: python e2e/dedupe_e2e.py")

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PLUGIN = os.environ.get("PLUGIN_DIR") or os.path.join(os.environ["LOCALAPPDATA"], "EDMarketConnector", "plugins", "RhinoSpotter")
VPY = os.environ.get("DEPOSITS_VPY") or os.path.join(REPO, ".venv", "Scripts", "python.exe")
OUT = e2eout.fresh(__file__)
LIVE_DB = os.path.join(os.environ["LOCALAPPDATA"], "RhinoSpotter", "db", "rhinospotter.db")
os.makedirs(os.path.join(OUT, "RhinoSpotter", "db"))
os.makedirs(os.path.join(OUT, "server"))
shutil.copy(LIVE_DB, os.path.join(OUT, "RhinoSpotter", "db", "rhinospotter.db"))
live_before = os.stat(LIVE_DB)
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

from rs_core import database                             # noqa: E402
from rs_core import team                                 # noqa: E402
from rs_core import upload                               # noqa: E402

assert database.PATH.startswith(OUT), database.PATH
logging.getLogger().handlers.clear()
logging.getLogger().addHandler(logging.FileHandler(os.path.join(OUT, "upload.log"), encoding="utf-8"))
logging.getLogger().setLevel(logging.INFO)
config = upload.config
upload.NEW_BOOKMARKS_CHECK_INTERVAL = 0.5    # s
SERVER_DB = os.path.join(OUT, "server", "ed_deposits.db")
lines, failed = [], 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    line = f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else "")
    lines.append(line)
    print(line, flush=True)


def note(text):
    lines.append(f"NOTE  {text}")
    print(f"NOTE  {text}", flush=True)


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cli(*args, env):
    done = subprocess.run([VPY, "deposits_cli.py", *args], cwd=REPO, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout + done.stderr


servers = []


def start_server(env):
    log = open(os.path.join(OUT, "server.log"), "a", encoding="utf-8")
    proc = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--host", "127.0.0.1",
                             "--port", env["PORT"]], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    servers.append(proc)
    base = f"http://127.0.0.1:{env['PORT']}"

    def up():
        try:
            return requests.get(base + "/health", timeout=0.5).status_code == 200
        except requests.RequestException:
            return False
    if not wait_for(up, 20):
        raise RuntimeError("server did not start, see server.log")
    return proc, base


def stop_server(proc):
    proc.terminate()
    proc.wait(10)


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


def dump():
    """Every deposit row, id -> tuple of all columns."""
    with sqlite3.connect(f"file:{SERVER_DB}?mode=ro", uri=True) as conn:
        return {r[0]: r for r in conn.execute("SELECT * FROM deposit ORDER BY id")}


def live_rows():
    """Live deposits as dicts; radius falls back to the body's largest."""
    with sqlite3.connect(f"file:{SERVER_DB}?mode=ro", uri=True) as conn:
        body = dict(conn.execute("SELECT body_id, MAX(planet_radius) FROM deposit GROUP BY body_id"))
        cols = ("id", "body_id", "material_id", "lat", "lon", "radius", "depleted", "location", "rigs",
                "density_id", "amount_id", "terrain_id", "rev", "deleted")
        rows = [dict(zip(cols, r)) for r in conn.execute(
            "SELECT id, body_id, material_id, latitude, longitude, planet_radius, depleted, location, rigs, "
            "density_id, amount_id, terrain_id, rev, deleted_time FROM deposit")]
    for r in rows:
        r["body_radius"] = body.get(r["body_id"])
    return rows


def pairs(rows):
    """Live (a, b) id pairs on one body + material within 100 m (radius: either row's, else the body's)."""
    by = collections.defaultdict(list)
    for r in rows:
        if r["deleted"] is None and r["lat"] is not None:
            by[(r["body_id"], r["material_id"])].append(r)
    found = []
    for group in by.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if near(a["radius"] or b["radius"] or a["body_radius"], a["lat"], a["lon"], b["lat"], b["lon"]):
                    found.append((a["id"], b["id"]))
    return found


def info(r):
    return sum(1 for k in ("location", "rigs", "density_id", "amount_id", "terrain_id", "radius") if r[k] not in (None, 0))


def groups_of(log_text):
    """[(kept id, [deleted ids])] from a dedupe log."""
    groups = []
    for action, deposit_id in re.findall(r"^\s+(keep|delete)\s+#(\d+)", log_text, re.M):
        if action == "keep":
            groups.append((int(deposit_id), []))
        else:
            groups[-1][1].append(int(deposit_id))
    return groups


def newest_log(after):
    logs = sorted(p for p in glob.glob(os.path.join(OUT, "server", "dedupe-*.log")) if p not in after)
    return logs[-1] if logs else None


def plugin_upload(url, key, fresh, timeout=180):
    """One plugin round (upload, then download) as `key`; fresh: upload_data.json deleted first. The status line."""
    if fresh and upload.UPLOAD_DATA_FILEPATH.exists():
        upload.UPLOAD_DATA_FILEPATH.unlink()
    config.set(upload.UPLOAD_URL_KEY, url)
    config.set(upload.UPLOAD_ACCESS_KEY_KEY, key)
    core = upload.UploadCore()
    core.update(True)
    wait_for(lambda: core.status_msg.endswith(("uploaded", "received")) or "Settings" in core.status_msg
             or "Contact" in core.status_msg or "log" in core.status_msg or downloaded_all(), timeout)
    time.sleep(1.5)
    status = core.status_msg
    core.update(False)
    return status


def downloaded_all():
    """upload_data.json download_rev at the server's top rev: a download-only round shows no status."""
    try:
        rev = json.loads(upload.UPLOAD_DATA_FILEPATH.read_text(encoding="utf-8")).get("download_rev") or 0
        with sqlite3.connect(f"file:{SERVER_DB}?mode=ro", uri=True) as conn:
            return rev >= (conn.execute("SELECT MAX(rev) FROM deposit").fetchone()[0] or 0) > 0
    except (OSError, ValueError, sqlite3.Error):
        return False


def bookmarks():
    with sqlite3.connect(database.PATH) as conn:
        return {i: json.loads(d) for i, d in conn.execute("SELECT id, data FROM bookmarks")}


def entry(b, owner, radius):
    e = {"system": b["system"], "body": b["planet_name"], "material": b["commodity"],
         "location": b.get("location_index") or 0, "rigs": b.get("rigs") or 0,
         "latitude": b["latitude"], "longitude": b["longitude"], "amount": b.get("amount"),
         "density": b.get("density"), "depleted": bool(b.get("depleted_at")), "depleted_at": b.get("depleted_at"),
         "marked_at": b.get("marked_at"), "commander": b.get("commander") or owner}
    for key in ("system_address", "body_id", "terrain"):
        if b.get(key) is not None:
            e[key] = b[key]
    if radius and b.get("planet_radius"):
        e["planet_radius"] = b["planet_radius"]
    return e


def counts(said):
    m = re.search(r"(\d+) new, (\d+) changed", said)
    return (int(m.group(1)), int(m.group(2))) if m else None


def main():
    env = dict(os.environ)
    # RATE_PER_MIN: two full rounds of 2600 bookmarks within a minute are 130+ requests.
    env.update(TEAMSERVER_RELEASES="http://127.0.0.1:9", DEPOSITS_DB=SERVER_DB, PORT=str(free_port()), RATE_PER_MIN="10000",
               PID_FILE=os.path.join(OUT, "server.pid"), LOG_DIR=os.path.join(OUT, "logs"),
               DEPOSITS_ENV=os.path.join(OUT, "empty.env"))
    open(env["DEPOSITS_ENV"], "w").close()

    # Client copy: test server ids only (the live ones are another server's).
    with sqlite3.connect(database.PATH) as conn:
        conn.execute("UPDATE bookmarks SET data = json_remove(data, '$.server_id', '$.deleted_on_server')")
        conn.execute("DELETE FROM meta WHERE key = ?", (team.HIDDEN_KEY,))
    marks = bookmarks()
    owner = collections.Counter(b.get("commander") for b in marks.values() if not b.get("team")).most_common(1)[0][0]
    usable = [b for b in marks.values() if b.get("latitude") is not None and b.get("commodity")]
    note(f"live copy: {len(marks)} bookmarks, {sum(1 for b in marks.values() if not b.get('team'))} own")

    # 1. Fill: without radius (uploads before 8.x), then with it.
    cli("init", env=env)
    code, said = cli("add", owner, env=env)
    key = said.strip().rsplit(": ", 1)[-1]
    check("1 owner commander added", code == 0 and len(key) == 64, said.strip()[-80:])
    for name, radius in (("fill_no_radius.json", False), ("fill_radius.json", True)):
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
            json.dump([entry(b, owner, radius) for b in usable], f)
    code, first = cli("import", os.path.join(OUT, "fill_no_radius.json"), env=env)
    code2, second = cli("import", os.path.join(OUT, "fill_radius.json"), env=env)
    skipped = len(re.findall(r"^entry \d+ skipped", first, re.M))
    with open(os.path.join(OUT, "fill.txt"), "w", encoding="utf-8") as f:
        f.write(first + "\n----\n" + second)
    check("1 import without radius: exit 0, rows stored", code == 0 and (counts(first) or (0,))[0] > 0,
          f"{counts(first)} skipped {skipped}")
    check("1 import with radius: exit 0, no new row", code2 == 0 and (counts(second) or (1,))[0] == 0, str(counts(second)))
    rows = live_rows()
    no_radius = sum(1 for r in rows if not r["radius"])
    dupes = pairs(rows)
    check("1 premise: the server holds pairs within 100 m (the real server's state)", len(dupes) > 0,
          f"{len(rows)} deposits, {len(dupes)} pairs, {no_radius} without radius")

    # 1b. upgrade on a copy: dedupe once (setting dedupe_done), same counts as the dry run; not again.
    copy = os.path.join(OUT, "upgrade_copy", "ed_deposits.db")             # own folder: own backups/ and logs
    os.makedirs(os.path.dirname(copy))
    with sqlite3.connect(SERVER_DB) as source, sqlite3.connect(copy) as target:
        source.backup(target)
    copy_env = dict(env, DEPOSITS_DB=copy)
    _, dry_copy = cli("dedupe", env=copy_env)
    planned = re.search(r"(\d+) groups, (\d+) deposits would be deleted", dry_copy)
    code, said = cli("upgrade", env=copy_env)
    done = re.search(r"(\d+) groups, (\d+) deposits deleted, once \(setting dedupe_done\); list: (\S+)", said)
    with sqlite3.connect(copy) as conn:
        mark = conn.execute("SELECT value FROM setting WHERE name = 'dedupe_done'").fetchall()
    check("1b upgrade: dedupe ran once with the dry run's counts, log written, setting dedupe_done set",
          code == 0 and planned and done and done.groups()[:2] == planned.groups() and os.path.isfile(done.group(3))
          and len(mark) == 1, f"{planned and planned.groups()} | {said.strip()[-200:]} | {mark}")
    code, again = cli("upgrade", env=copy_env)
    _, after_copy = cli("dedupe", env=copy_env)
    check("1b second upgrade: no dedupe; dry run after it finds 0 groups",
          code == 0 and "once (setting dedupe_done)" not in again
          and "0 groups, 0 deposits would be deleted" in after_copy, again.strip()[-160:])

    # 2. Client downloads the team before dedupe.
    proc, base = start_server(env)
    url = base + "/submit"
    status = plugin_upload(url, key, fresh=True)
    before_marks = bookmarks()
    with_id = sum(1 for b in before_marks.values() if b.get("server_id"))
    check("2 client round before dedupe: status, bookmarks carry server ids", "received" in status or "uploaded" in status,
          f"{status} | {with_id}/{len(before_marks)} with server_id")

    # 3. Dry run while the server runs.
    before = dump()
    seen = set(glob.glob(os.path.join(OUT, "server", "dedupe-*.log")))
    backups_before = set(glob.glob(os.path.join(OUT, "server", "backups", "*")))
    code, said = cli("dedupe", env=env)
    log = newest_log(seen)
    log_text = open(log, encoding="utf-8").read() if log else ""
    shutil.copy(log, os.path.join(OUT, "dedupe_dry_run.log")) if log else None
    dry = groups_of(said)
    backups = set(glob.glob(os.path.join(OUT, "server", "backups", "*"))) - backups_before
    check("3 dry run: exit 0, no row changed, no backup", code == 0 and dump() == before and not backups,
          f"{code} new backups {sorted(backups)}")
    check("3 dry run: log file written, equals the screen output, says dry run",
          bool(log) and log_text.strip() in said and "dry run, nothing changed" in log_text, str(log))
    to_delete = sorted(i for _, ids in dry for i in ids)
    check("3 dry run: groups listed, count line matches",
          dry and f"{len(dry)} groups, {len(to_delete)} deposits would be deleted" in said,
          said.strip().splitlines()[-2] if said.strip() else "")

    rows = {r["id"]: r for r in live_rows()}
    wrong = []
    for kept, ids in dry:
        k = rows[kept]
        for i in ids:
            d = rows[i]
            if (d["body_id"], d["material_id"]) != (k["body_id"], k["material_id"]) \
                    or not near(k["radius"] or d["radius"] or k["body_radius"], k["lat"], k["lon"], d["lat"], d["lon"]):
                wrong.append(("far", kept, i))
            if k["depleted"] and not d["depleted"]:
                wrong.append(("depleted kept", kept, i))
            if bool(k["depleted"]) == bool(d["depleted"]) and info(d) > info(k):
                wrong.append(("fewer fields kept", kept, i))
    check("3 every deleted one: same body + material, within 100 m of the kept one; kept: active first, then most fields",
          not wrong, str(wrong[:5]))
    check("3 each deposit in at most one group", len({i for k, ids in dry for i in [k, *ids]})
          == sum(1 + len(ids) for _, ids in dry))

    # 4. --apply refused while the server runs.
    code, said = cli("dedupe", "--apply", env=env)
    check("4 --apply with the server running: refused, nothing changed",
          code != 0 and "server is running" in said and dump() == before, said.strip()[-100:])
    code, said = cli("upgrade", env=env)
    check("4 upgrade with the server running: refused, nothing changed",
          code != 0 and "server is running" in said and dump() == before, said.strip()[-100:])
    stop_server(proc)

    # 5. --apply.
    cols = [c[1] for c in sqlite3.connect(f"file:{SERVER_DB}?mode=ro", uri=True).execute("PRAGMA table_info(deposit)")]
    di, ri = cols.index("deleted_time"), cols.index("rev")
    top = max(r[ri] or 0 for r in before.values())
    seen = set(glob.glob(os.path.join(OUT, "server", "dedupe-*.log")))
    time.sleep(1.1)                                     # log name is per second
    code, said = cli("dedupe", "--apply", env=env)
    log = newest_log(seen)
    if log:
        shutil.copy(log, os.path.join(OUT, "dedupe_apply.log"))
    applied = groups_of(said)
    backup = re.search(r"Backup: (.+)", said)
    backup = backup.group(1).strip() if backup else ""
    after = dump()
    check("5 --apply: exit 0, same groups as the dry run", code == 0 and applied == dry,
          f"{code} {len(applied)} vs {len(dry)} groups")
    backed = {}
    if os.path.isfile(backup):
        with sqlite3.connect(f"file:{backup}?mode=ro", uri=True) as b:
            backed = {r[0]: r for r in b.execute("SELECT * FROM deposit ORDER BY id")}
    check("5 backup written before the change, equals the db before", backed == before, f"{backup} {len(backed)} rows")
    touched = {i for k, ids in applied for i in [k, *ids]}
    deleted_ok = all(after[i][di] is not None and after[i][ri] > top for i in to_delete)
    order_ok = all(after[k][ri] > max(after[i][ri] for i in ids) for k, ids in applied)
    same = lambda a, b: [v for n, v in enumerate(a) if n != ri] == [v for n, v in enumerate(b) if n != ri]  # noqa: E731
    kept_ok = all(after[k][di] is None and same(after[k], before[k]) for k, _ in applied)
    others = [i for i in before if i not in touched and after[i] != before[i]]
    check("5 deleted rows: deleted_time and a rev above the old top", deleted_ok)
    check("5 kept row: live, fields unchanged, rev after its group's deleted ones", kept_ok and order_ok)
    check("5 rows outside every group unchanged", not others, str(others[:10]))
    left = pairs(live_rows())
    check("5 no live pair within 100 m left (checked independently)", not left, str(left[:10]))

    # 6. Again: nothing to do.
    code, said = cli("dedupe", env=env)
    check("6 second dry run: 0 groups", code == 0 and "0 groups, 0 deposits would be deleted" in said,
          said.strip().splitlines()[-2] if said.strip() else "")

    # 7. Client downloads the change; Settings "Remove bookmarks deleted on server".
    proc, base = start_server(env)
    url = base + "/submit"
    status = plugin_upload(url, key, fresh=False)
    marks = bookmarks()
    kept_ids = {k for k, _ in applied}
    deleted_ids = set(to_delete)
    flagged = {i for i, b in marks.items() if b.get("deleted_on_server")}
    flagged_own = [i for i in flagged if not marks[i].get("team")]
    flagged_kept = [i for i in flagged if marks[i].get("server_id") in kept_ids]
    missed = [i for i, b in marks.items() if b.get("team") and before_marks.get(i, {}).get("server_id") in deleted_ids
              and i not in flagged and b.get("server_id") not in kept_ids]
    check("7 client: round done (not busy); team bookmarks of deleted deposits flagged; none of a kept deposit; no own one",
          "busy" not in status and flagged and not flagged_own and not flagged_kept and not missed,
          f"{status} | flagged {len(flagged)} own {flagged_own[:5]} kept {flagged_kept[:5]} missed {missed[:5]}")
    count = len(team.deleted_on_server())
    removed = team.remove_deleted()
    marks = bookmarks()
    server = {r["id"]: r for r in live_rows()}
    lost = [k for k in kept_ids if not any(
        b.get("latitude") is not None and near(b.get("planet_radius") or server[k]["body_radius"],
                                               b["latitude"], b["longitude"], server[k]["lat"], server[k]["lon"])
        and b.get("server_id") == k for b in marks.values())]
    check("7 Remove bookmarks deleted on server: all flagged removed; every kept deposit still has its bookmark",
          removed == count == len(flagged) and not lost, f"removed {removed} of {count}, kept without bookmark {lost[:5]}")
    own_left = sum(1 for b in marks.values() if not b.get("team") and b.get("server_id") in deleted_ids)
    note(f"client: {len(before_marks)} -> {len(marks)} bookmarks; own bookmarks of deleted deposits stay: {own_left}")

    # 8. Full download again (fresh upload_data.json, own bookmarks uploaded again): nothing comes back.
    live_count = sum(1 for r in live_rows() if r["deleted"] is None)
    status = plugin_upload(url, key, fresh=True)
    again = bookmarks()
    new_live = sum(1 for r in live_rows() if r["deleted"] is None)
    check("8 full round again: done (not busy), no bookmark added, none flagged; no deposit added on the server",
          "busy" not in status and "uploaded" in status and len(again) == len(marks) and not any(b.get("deleted_on_server") for b in again.values())
          and new_live == live_count, f"{status} | {len(marks)} -> {len(again)}, live {live_count} -> {new_live}")
    stop_server(proc)

    # 9. Every spotter resends: nothing comes back.
    code, said = cli("import", os.path.join(OUT, "fill_radius.json"), env=env)
    final = dump()
    touched_deleted = [i for i in deleted_ids if final[i] != after[i]]
    check("9 all data imported again: no new row, deleted rows unchanged (state, fields, rev)",
          code == 0 and (counts(said) or (1,))[0] == 0 and not touched_deleted,
          f"{counts(said)} deleted rows changed {touched_deleted[:5]}")

    now = os.stat(LIVE_DB)
    check("10 live plugin db untouched", (now.st_mtime_ns, now.st_size) == (live_before.st_mtime_ns, live_before.st_size))


try:
    main()
except Exception:
    import traceback
    check("harness ran to the end", False, traceback.format_exc().strip().splitlines()[-1])
    traceback.print_exc()
finally:
    for server in servers:
        if server.poll() is None:
            server.terminate()
summary = f"{len(lines) - sum(1 for x in lines if x.startswith('NOTE')) - failed} passed, {failed} failed"
print(summary)
with open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n" + summary + "\n")
print(f"Report: {OUT}")
sys.exit(1 if failed else 0)
