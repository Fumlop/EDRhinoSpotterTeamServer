"""E2E: deposits_cli.py import on a scratch db, the real server before and after. Premise: import.md.

    .venv/Scripts/python.exe e2e/import_e2e.py      (Linux: .venv/bin/python)

Writes e2e/out/import-<timestamp>/report.txt, the import file, CLI outputs, server logs. Exit code 1 on a failure.
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
VPY = os.path.join(REPO, ".venv", "Scripts", "python.exe") if os.name == "nt" else os.path.join(REPO, ".venv", "bin", "python")
OUT = os.path.join(HERE, "out", f"import-{time.strftime('%Y%m%d-%H%M%S')}")
lines, failed = [], 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    lines.append(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    print(lines[-1])


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
ENV = {**os.environ, "DEPOSITS_ENV": os.path.join(OUT, "test.env"), "DEPOSITS_DB": os.path.join(OUT, "import.db"),
       "PID_FILE": os.path.join(OUT, "server.pid"), "TEAMSERVER_RELEASES": "http://127.0.0.1:9", "PORT": str(PORT)}


def cli(*args, name):
    """deposits_cli.py with `args`; output saved as <name>.txt. Returns (exit code, output)."""
    done = subprocess.run([VPY, "deposits_cli.py", *args], cwd=REPO, env=ENV, capture_output=True, text=True, timeout=120)
    text = done.stdout + done.stderr
    with open(os.path.join(OUT, f"{name}.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    return done.returncode, text


def start_server(log_name):
    log = open(os.path.join(OUT, log_name), "w", encoding="utf-8")
    proc = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--host", "127.0.0.1", "--port", str(PORT)],
                            cwd=REPO, env=ENV, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1)
            return proc
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"server did not start, see {log_name}")


def stop_server(proc):
    proc.terminate()
    proc.wait(10)


def submit(key, deposits, after=None):
    body = {"access_key": key, "deposits": deposits, **({} if after is None else {"after": after})}
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}/submit", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def entry(body, lat, commander, **over):
    base = {"system": "E2E Import System", "system_address": 4242, "body": body, "location": 1, "material": "Monazite",
            "rigs": 3, "latitude": lat, "longitude": 20.0, "planet_radius": 2_000_000.0, "amount": "High",
            "density": "Medium", "depleted": False, "depleted_at": None, "marked_at": "2025-03-01T18:30:00Z",
            "commander": commander, "terrain": "hills"}
    base.update(over)
    return base


def db(sql, *args):
    with sqlite3.connect(ENV["DEPOSITS_DB"]) as conn:
        return conn.execute(sql, args).fetchall()


def state():
    """(deposit rows, max rev, commanders, backup files): what an import may change."""
    folder = os.path.join(OUT, "backups")
    return (db("SELECT COUNT(*) FROM deposit")[0][0], db("SELECT MAX(rev) FROM deposit")[0][0],
            db("SELECT COUNT(*) FROM commander")[0][0], len(os.listdir(folder)) if os.path.isdir(folder) else 0)


def main():
    os.makedirs(OUT)
    open(ENV["DEPOSITS_ENV"], "w").close()
    cli("init", name="init")
    _, added = cli("add", "CMDR Ann", name="add")
    key_ann = added.strip().rsplit(": ", 1)[-1]
    cli("add", "CMDR Gone", name="add-gone")
    cli("disable", "CMDR Gone", name="disable-gone")
    server = start_server("server-before.log")
    status, _ = submit(key_ann, [entry("E2E Imp Known", 10.0, "x", amount="Low", terrain="flat")])
    check("0 premise: Ann uploads one deposit through the server", status == 200, status)

    rows = [entry("E2E Imp Known", 10.0003, "CMDR Old Bob", amount="High", terrain="hills"),   # 33 m from Ann's
            entry("E2E Imp New", 30.0, "CMDR Old Bob"),
            entry("E2E Imp New", 30.0002, "CMDR Old Cy"),                                    # 22 m: same deposit
            entry("E2E Imp Flat", 40.0, " CMDR Old Cy ", terrain="flat"),                   # spaces: the same Cy
            entry("E2E Imp Gone", 45.0, "CMDR Gone"),
            entry("E2E Imp Bad", 50.0, "CMDR Old Bob", material="Painite"),
            entry("E2E Imp Bad", 95.0, "CMDR Old Bob"),
            {k: v for k, v in entry("E2E Imp Bad", 51.0, "CMDR Old Bob").items() if k != "rigs"},
            entry("E2E Imp Bad", 52.0, ""),
            "not an object"]
    path = os.path.join(OUT, "import.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)

    before = state()
    code, text = cli("import", path, name="import-server-running")
    check("1 server running: import refused with a message, nothing written",
          code != 0 and "stop it first" in text and state() == before, f"exit {code}, {state()} vs {before}")
    stop_server(server)

    code, text = cli("import", path, "--check", name="import-check")
    check("2 --check: counts printed (2 new, 1 changed, 1 same, 5 skipped), nothing written, no backup",
          code == 0 and "Would store: 3 new, 1 changed, 1 same, 5 skipped, of 10" in text and "Would add CMDR Old Bob" in text
          and state() == before, f"{text.strip().splitlines()[-3:]}, {state()} vs {before}")

    code, text = cli("import", path, name="import")
    after = state()
    keys = dict(line.split(": ", 1) for line in text.splitlines() if line.startswith("Added "))
    reasons = [line for line in text.splitlines() if line.startswith("entry ")]
    check("3 import: backup made, 2 new rows, counts printed, each bad entry with its index and reason",
          code == 0 and "Stored: 3 new, 1 changed, 1 same, 5 skipped, of 10" in text and after[0] == before[0] + 3
          and after[3] == before[3] + 1
          and [r.split(":")[0] for r in reasons] == [f"entry {i} skipped" for i in range(5, 10)]
          and "material not a surface material" in reasons[0] and "latitude" in reasons[1] and "missing rigs" in reasons[2]
          and "commander not a name" in reasons[3] and "not an object" in reasons[4], f"{text.strip()[-300:]}")
    check("4 missing commanders added with a key printed, once each (spaces trimmed), none for the empty name; "
          "the disabled one stays disabled with a note",
          set(keys) == {"Added CMDR Old Bob", "Added CMDR Old Cy"} and all(len(k) == 64 for k in keys.values())
          and after[2] == before[2] + 2 and "Note: CMDR Gone is disabled" in text
          and db("SELECT active FROM commander WHERE name = 'CMDR Gone'") == [(0,)], sorted(keys))
    known = db("SELECT c.name, a.name, t.name FROM deposit d JOIN body b ON b.id = d.body_id JOIN commander c "
               "ON c.id = d.commander_id LEFT JOIN amount a ON a.id = d.amount_id "
               "LEFT JOIN terrain t ON t.id = d.terrain_id WHERE b.name = 'E2E Imp Known'")
    check("5 deposit already on the server: one row, spotter Ann kept with her terrain, the imported amount taken",
          known == [("CMDR Ann", "High", "flat")], known)
    new = db("SELECT COUNT(*) FROM deposit d JOIN body b ON b.id = d.body_id WHERE b.name = 'E2E Imp New'")[0][0]
    check("6 two entries of one deposit in the file: one row", new == 1, new)

    server = start_server("server-after.log")
    status, _ = submit(keys.get("Added CMDR Old Bob", "x"), [])
    wrong, _ = submit("0" * 64, [])
    _, got = submit(key_ann, [], after=0)
    down = {d["body"]: d for d in got.get("deposits", [])}
    check("7 an added commander's key works (an unknown key: 401)", status == 200 and wrong == 401, f"{status}, {wrong}")
    check("8 Ann downloads the imported deposits: spotted_by, terrain, rev above her upload",
          down.get("E2E Imp New", {}).get("spotted_by") == "CMDR Old Bob" and down.get("E2E Imp Flat", {}).get("terrain") == "flat"
          and down.get("E2E Imp Known", {}).get("spotted_by") == "CMDR Ann" and got.get("rev", 0) > (before[1] or 0),
          {b: (d.get("spotted_by"), d.get("terrain")) for b, d in down.items()})
    stop_server(server)

    code, text = cli("import", path, name="import-again")
    again = state()
    check("9 the same file again: all same, no new rows, rev and commanders unchanged",
          code == 0 and "Stored: 0 new, 0 changed, 5 same, 5 skipped, of 10" in text
          and again[:3] == after[:3], f"{text.strip().splitlines()[-1]}, {again} vs {after}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:                            # a crash is a failed check, with the reason
        check("crash", False, repr(exc))
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8") as report:
        report.write(f"import E2E  {time.strftime('%Y-%m-%d %H:%M:%S')}\n{len(lines) - failed}/{len(lines)} passed\n\n"
                     + "\n".join(lines) + "\n")
    print(f"{len(lines) - failed}/{len(lines)} passed  ->  {os.path.relpath(OUT, REPO)}")
    sys.exit(1 if failed else 0)
