"""E2E: the real RhinoSpotter plugin against the running local server, with a key made in the admin UI.

    set RS_KEY=<access key>   (Linux: export RS_KEY=...)
    python e2e/plugin_live_e2e.py          (the plugin's Python 3.13 with requests; PLUGIN_DIR as in deposits_server_e2e.py)

Uploads every bookmark of a copy of the plugin's live db (LOCALAPPDATA = run folder; the live db and
upload_data.json are never written) to http://127.0.0.1:PORT/submit, then a second round (nothing new), then
checks the team download. Server state is read from DEPOSITS_DB. Writes e2e/out/plugin-<timestamp>/report.txt;
the key appears only as its first 4 characters. Exit code 1 on a failure.
"""
import logging
import os
import shutil
import sqlite3
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, SERVER)
import deposits_config                                  # noqa: E402

KEY = os.environ.get("RS_KEY", "")
PLUGIN = os.environ.get("PLUGIN_DIR") or os.path.join(os.environ["LOCALAPPDATA"], "EDMarketConnector", "plugins", "RhinoSpotter")
URL = f"http://127.0.0.1:{deposits_config.get('PORT', 9000)}/submit"
DB = deposits_config.get('DEPOSITS_DB', os.path.join(SERVER, 'ed_deposits.db'))     # as deposits_orm.DB_FILEPATH
OUT = os.path.join(HERE, "out", f"plugin-{time.strftime('%Y%m%d-%H%M%S')}")
LIVE = os.path.join(os.environ["LOCALAPPDATA"], "RhinoSpotter")
LIVE_FILES = [os.path.join(LIVE, "db", "rhinospotter.db"), os.path.join(LIVE, "upload_data.json")]
lines, failed = [], 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    lines.append(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    print(lines[-1])


def finish():
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8") as report:
        report.write(f"plugin live E2E  {time.strftime('%Y-%m-%d %H:%M:%S')}  key {KEY[:4]}...\n")
        report.write(f"{len(lines) - failed}/{len(lines)} passed\n\n" + "\n".join(lines) + "\n")
    print(f"{len(lines) - failed}/{len(lines)} passed  ->  {os.path.relpath(OUT, SERVER)}")
    sys.exit(1 if failed else 0)


with sqlite3.connect(DB) as conn:
    row = conn.execute("SELECT id, name, active FROM commander WHERE access_key = ?", (KEY,)).fetchone()
check("0 RS_KEY is an active commander's key on this server (premise)", bool(row and row[2]), f"key {KEY[:4]}...")
if not (row and row[2]) or not os.path.exists(os.path.join(PLUGIN, "rs_core", "upload.py")):
    check("0 plugin found (premise): set PLUGIN_DIR", os.path.exists(os.path.join(PLUGIN, "rs_core", "upload.py")))
    finish()
commander_id, commander = row[0], row[1]

os.makedirs(os.path.join(OUT, "RhinoSpotter", "db"))
shutil.copy(LIVE_FILES[0], os.path.join(OUT, "RhinoSpotter", "db", "rhinospotter.db"))
live_before = {p: os.stat(p) for p in LIVE_FILES if os.path.exists(p)}
os.environ["LOCALAPPDATA"] = OUT
sys.path.insert(0, PLUGIN)
sys.stdout.reconfigure(encoding="utf-8")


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
import rs_api                                           # noqa: E402
from rs_core import database                            # noqa: E402
from rs_core import upload                              # noqa: E402

logging.getLogger().handlers.clear()
logging.getLogger().addHandler(logging.FileHandler(os.path.join(OUT, "upload.log"), encoding="utf-8"))
logging.getLogger().setLevel(logging.INFO)
upload.NEW_BOOKMARKS_CHECK_INTERVAL = 5                 # s; 0.5 s polls pass RATE_PER_MIN 120 and get 429
check("0 plugin works on the run copy of its db", database.PATH.startswith(OUT))


def plugin_round(timeout=120):
    """One plugin upload/download round as KEY; the panel status line."""
    upload.config.set(upload.UPLOAD_URL_KEY, URL)
    upload.config.set(upload.UPLOAD_ACCESS_KEY_KEY, KEY)
    core = upload.UploadCore()
    core.update(True)
    end = time.monotonic() + timeout
    while time.monotonic() < end and not (core.status_msg.endswith(("uploaded", "received"))
                                          or any(w in core.status_msg for w in ("Settings", "Contact", "log"))):
        time.sleep(0.1)
    time.sleep(6.0)                                     # one more check interval: a repeat would show here
    status = core.status_msg
    core.update(False)
    return status


def log_text():
    with open(os.path.join(OUT, "upload.log"), encoding="utf-8") as f:
        return f.read()


def spotted():
    with sqlite3.connect(DB) as conn:
        return conn.execute("SELECT count(*) FROM deposit WHERE commander_id = ? AND deleted_time IS NULL",
                            (commander_id,)).fetchone()[0]


own = rs_api.bookmarks()
before = spotted()
status = plugin_round()
first_log = log_text()
check(f"1 first round: '{status}', all {len(own)} bookmarks sent, upload token stored",
      "uploaded" in status and f"Uploading {len(own)} bookmarks" in first_log and "new upload token" in first_log,
      f"server rows spotted by {commander}: {before} -> {spotted()}")
size = len(first_log)
status = plugin_round()
second_log = log_text()[size:]
check("2 second round: nothing uploaded again (checksums kept), token used, no error status",
      "Uploading" not in second_log and "upload token refused" not in second_log
      and not any(w in status for w in ("busy", "Settings", "Contact", "log", "unreachable")), status)
team = [b for b in rs_api.bookmarks() if (b.get("commander") or "").startswith("CMDR ") and b.get("commander") != commander]
check("3 team download: teammates' deposits arrived as bookmarks with the spotter as commander",
      len(team) > 0, f"{len(team)} team bookmarks, e.g. {team[0]['body'] if team else '-'} by {team[0]['commander'] if team else '-'}")
for path, st in live_before.items():
    now = os.stat(path)
    check(f"4 live {os.path.basename(path)} untouched", (st.st_size, st.st_mtime_ns) == (now.st_size, now.st_mtime_ns))
finish()
