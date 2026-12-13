"""E2E: example requests, as a plugin and a browser send them, against a running server. Premise: requests.md.

    .venv/Scripts/python.exe e2e/requests_e2e.py      (Linux: .venv/bin/python)

Ports and admin password from .env (PORT, ADMIN_PORT, ADMIN_PASSWORD; defaults 9000, 9001). The data stays
in the server's db. Writes e2e/out/requests-<timestamp>/report.txt. Exit code 1 on a failure.
"""
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import deposits_config                                  # noqa: E402

UPLOAD = f"http://127.0.0.1:{deposits_config.get('PORT', 9000)}"
ADMIN = f"http://127.0.0.1:{deposits_config.get('ADMIN_PORT', 9001)}"
PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')
RUN = time.strftime("%H%M%S")
OUT = os.path.join(HERE, "out", f"requests-{time.strftime('%Y%m%d-%H%M%S')}")
lines, failed = [], 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    lines.append(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    print(lines[-1])


def call(url, body=None, form=None, headers=None):
    """(status, text) of a GET, a JSON POST (`body`) or a form POST (`form`)."""
    data, head = None, dict(headers or {})
    if body is not None:
        data, head["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif form is not None:
        data, head["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    request = urllib.request.Request(url, data=data, headers=head)
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()
    except OSError as exc:
        return 0, repr(exc)


def submit(key, deposits, after=None):
    body = {"access_key": key, "deposits": deposits}
    if after is not None:
        body["after"] = after
    status, text = call(UPLOAD + "/submit", body=body)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, {"text": text[:200]}


AUTH = {"Authorization": "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode()}
BROWSER = {**AUTH, "Origin": "null", "Sec-Fetch-Site": "same-origin"}     # a form post as Firefox / Chrome send it


def add_commander(name):
    status, page = call(ADMIN + "/commanders", form={"name": name}, headers=BROWSER)
    found = re.search(r"<code>([0-9a-f]{64})</code>", page)
    return status, found.group(1) if found else None


def commander_id(name):
    _, page = call(ADMIN + "/deposits?" + urllib.parse.urlencode({"commander": name}), headers=AUTH)
    found = re.search(r'action="/commanders/(\d+)/delete-deposits"', page)
    return int(found.group(1)) if found else None


def deposit(body, lat, lon, **over):
    entry = {"system": f"E2E Req {RUN} System", "system_address": 1000 + int(RUN), "body": f"E2E Req {RUN} {body}",
             "location": 1, "material": "Monazite", "rigs": 3, "latitude": lat, "longitude": lon,
             "planet_radius": 2_000_000.0, "amount": "High", "density": "Medium", "depleted": False,
             "depleted_at": None, "marked_at": "2026-12-13T10:00:00Z", "commander": "x"}
    entry.update(over)
    return entry


def main():
    status, _ = call(UPLOAD + "/health")
    admin_status, _ = call(ADMIN + "/", headers=AUTH)
    check("0 server answers /health and the admin UI takes the password (premise)",
          status == 200 and admin_status == 200, f"upload {status}, admin {admin_status}")
    if status != 200 or admin_status != 200:
        return

    names = {n: f"CMDR {n} {RUN}" for n in ("Alpha", "Bravo", "Charlie")}
    keys = {}
    for short, name in names.items():
        status, keys[short] = add_commander(name)
        check(f"1 admin UI adds {name} (browser-style POST), key shown", status == 200 and keys[short], status)

    a1, a2, a3 = deposit("A", 10.0, 20.0), deposit("B", 11.0, 21.0, material="Bromellite"), deposit("C", 12.0, 22.0)
    status, answer = submit(keys["Alpha"], [a1, a2, a3])
    token = answer.get("upload_token")
    check("2 Alpha uploads 3 deposits: 3 new, an upload token", status == 200 and answer.get("new") == 3 and token,
          {k: answer.get(k) for k in ("new", "same", "skipped")})
    status, answer = submit(token, [a1, a2, a3])
    check("3 resend with the token: 3 same, no new token", status == 200 and answer.get("same") == 3
          and "upload_token" not in answer, {k: answer.get(k) for k in ("new", "same")})

    b1 = deposit("A", 10.0003, 20.0, amount="Low", rigs=9, density="High")          # 33 m from a1
    status, answer = submit(keys["Bravo"], [b1])
    check("4 Bravo 33 m from Alpha's A: changed 1 (amount), no new row", status == 200 and answer.get("changed") == 1
          and answer.get("new") == 0, {k: answer.get(k) for k in ("new", "changed")})

    status, page = submit(keys["Charlie"], [], after=0)
    every = list(page.get("deposits", []))
    while page.get("more"):                             # 200 per page: this run's deposits are on the last ones
        _, page = submit(keys["Charlie"], [], after=page["rev"])
        every += page.get("deposits", [])
    mine = {d["body"]: d for d in every if d["body"].startswith(f"E2E Req {RUN}")}
    a = mine.get(f"E2E Req {RUN} A", {})
    check("5 Charlie downloads: 3 deposits, spotted by Alpha, A keeps Alpha's position/rigs/density, Bravo's amount",
          len(mine) == 3 and a.get("spotted_by") == names["Alpha"] and a.get("latitude") == 10.0 and a.get("rigs") == 3
          and a.get("density") == "Medium" and a.get("amount") == "Low",
          {k: a.get(k) for k in ("spotted_by", "latitude", "rigs", "density", "amount")})
    top = page.get("rev")

    status, answer = submit(keys["Bravo"], [deposit("A", 10.0003, 20.0, depleted=True, depleted_at="2026-12-13T11:00:00Z")])
    _, later = submit(keys["Charlie"], [], after=top)
    a = {d["body"]: d for d in later.get("deposits", [])}.get(f"E2E Req {RUN} A", {})
    check("6 Bravo marks A depleted: changed, Charlie's next download has A depleted",
          status == 200 and answer.get("changed") == 1 and a.get("depleted") is True, a.get("depleted_at"))
    status, answer = submit(keys["Alpha"], [a1])
    check("7 Alpha resends A without the mark: depleted stays (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, mined_again_at="2026-12-13T09:00:00Z")])
    check("8 mined_again_at older than the mark: depleted stays (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, mined_again_at="2026-12-13T12:00:00Z")])
    _, later = submit(keys["Charlie"], [], after=top)
    a = {d["body"]: d for d in later.get("deposits", [])}.get(f"E2E Req {RUN} A", {})
    check("9 mined_again_at newer than the mark: depleted cleared for the team",
          status == 200 and answer.get("changed") == 1 and a.get("depleted") is False and a.get("mined_again_at"),
          a.get("mined_again_at"))

    bad = [deposit("Bad1", 1.0, 1.0, material="Painite"), deposit("Bad2", 2.0, 2.0, marked_at="2010-01-01T00:00:00Z"),
           deposit("Bad3", 95.0, 3.0), deposit("Good", 4.0, 4.0)]
    status, answer = submit(keys["Alpha"], bad)
    check("10 batch with Painite, a 2010 date, latitude 95 and one good entry: 3 skipped, 1 new",
          status == 200 and answer.get("skipped") == 3 and answer.get("new") == 1,
          {k: answer.get(k) for k in ("new", "skipped")})
    status, _ = submit("0" * 64, [])
    check("11 unknown key: 401", status == 401, status)
    status, _ = submit(keys["Alpha"], [deposit(f"Big{i}", 1.0, i * 0.1) for i in range(51)])
    check("12 51 entries in one request: 413", status == 413, status)

    charlie = commander_id(names["Charlie"])
    status, _ = call(ADMIN + f"/commanders/{charlie}/active", form={"active": 0}, headers=BROWSER)
    off, _ = submit(keys["Charlie"], [])
    call(ADMIN + f"/commanders/{charlie}/active", form={"active": 1}, headers=BROWSER)
    on, _ = submit(keys["Charlie"], [])
    check("13 admin disables Charlie: 401; enables: 200 again", off == 401 and on == 200, f"{off}, {on}")

    _, found = call(ADMIN + "/deposits?" + urllib.parse.urlencode({"q": f"E2E Req {RUN} C"}), headers=AUTH)
    ids = re.findall(r'action="/deposits/(\d+)/delete"', found)
    status, _ = call(ADMIN + f"/deposits/{ids[0]}/delete", form={"back": "/deposits"}, headers=BROWSER) if ids else (0, "")
    _, after_delete = submit(keys["Charlie"], [], after=top)
    bodies = [d["body"] for d in after_delete.get("deposits", [])]
    check("14 admin deletes C (the newest of the three): gone from the download, more false",
          len(ids) == 1 and status in (200, 303) and f"E2E Req {RUN} C" not in bodies and after_delete.get("more") is False,
          f"{status}, more {after_delete.get('more')}")
    status, answer = submit(keys["Alpha"], [a3])
    _, again = submit(keys["Charlie"], [], after=0)
    every = [d["body"] for d in again.get("deposits", [])]
    while again.get("more"):
        _, again = submit(keys["Charlie"], [], after=again["rev"])
        every += [d["body"] for d in again.get("deposits", [])]
    check("15 Alpha resends the deleted C: same, stays out of a full download",
          status == 200 and answer.get("same") == 1 and f"E2E Req {RUN} C" not in every
          and f"E2E Req {RUN} A" in every, f"same {answer.get('same')}, {len(every)} downloaded")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:                            # a crash is a failed check, with the reason
        check("harness ran to the end", False, repr(exc)[:300])
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8") as report:
        report.write(f"requests E2E  {time.strftime('%Y-%m-%d %H:%M:%S')}  run {RUN}\n")
        report.write(f"{len(lines) - failed}/{len(lines)} passed\n\n" + "\n".join(lines) + "\n")
    print(f"{len(lines) - failed}/{len(lines)} passed  ->  {os.path.relpath(OUT, os.path.dirname(HERE))}")
    sys.exit(1 if failed else 0)
