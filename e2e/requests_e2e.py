"""E2E: example requests, as a plugin and a browser send them, against a running server. Premise: requests.md.

    .venv/Scripts/python.exe e2e/requests_e2e.py      (Linux: .venv/bin/python)

Ports and admin password from .env (PORT, ADMIN_PORT, ADMIN_PASSWORD; defaults 9000, 9001). The data stays
in the server's db. Writes e2e/out/requests_e2e/report.txt. Exit code 1 on a failure.
"""
import json
import os
import e2eout
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import deposits_config                                  # noqa: E402
from make_docs_images import EDGE, edge_png             # noqa: E402

UPLOAD = f"http://127.0.0.1:{deposits_config.get('PORT', 9000)}"
ADMIN = f"http://127.0.0.1:{deposits_config.get('ADMIN_PORT', 9001)}"
PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')
DB = deposits_config.get('DEPOSITS_DB', os.path.join(os.path.dirname(HERE), 'ed_deposits.db'))   # as deposits_orm.DB_FILEPATH
RUN = time.strftime("%H%M%S")
OUT = e2eout.fresh(__file__)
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


def submit(key, deposits, after=None, features=None):
    body = {"access_key": key, "deposits": deposits}
    if after is not None:
        body["after"] = after
    if features is not None:
        body["features"] = features
    status, text = call(UPLOAD + "/submit", body=body)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, {"text": text[:200]}


def ago(hours):
    """That many hours ago, as the plugin writes times."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))


MARKED = ago(48)        # one value per run: a resend must be the same bookmark


def download(key, after=0, features=None):
    """Every page from `after` -> ({body: entry} of this run's deposits, last rev)."""
    _, page = submit(key, [], after=after, features=features)
    every = list(page.get("deposits", []))
    while page.get("more"):
        _, page = submit(key, [], after=page["rev"], features=features)
        every += page.get("deposits", [])
    return {d["body"]: d for d in every if d.get("body", "").startswith(f"E2E Req {RUN}")}, page.get("rev")


def login():
    """{"Cookie": session} from the admin login page; {} when refused (wrong password, ADMIN_TOTP set)."""
    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    form = urllib.parse.urlencode({"password": PASSWORD}).encode()
    request = urllib.request.Request(ADMIN + "/login", data=form, headers={"Sec-Fetch-Site": "same-origin"})
    try:
        urllib.request.build_opener(Stay).open(request, timeout=10)
    except urllib.error.HTTPError as answer:
        if answer.code == 303:
            return {"Cookie": answer.headers["Set-Cookie"].split(";")[0]}
    except OSError:
        pass
    return {}


AUTH = login()
BROWSER = {**AUTH, "Origin": "null", "Sec-Fetch-Site": "same-origin"}     # a form post as Firefox / Chrome send it


def add_commander(name, trial=""):
    status, page = call(ADMIN + "/commanders", form={"name": name, "trial": trial}, headers=BROWSER)
    found = re.search(r"<code>([0-9a-f]{64})</code>", page)
    return status, found.group(1) if found else None


def shot(path, name):
    """Admin page `path` saved as admin-<name>.html and rendered by headless Edge to admin-<name>.png
    (1440 x 1800 px, no window on screen). Returns the png's size in bytes, 0 when not made."""
    _, page = call(ADMIN + path, headers=AUTH)
    os.makedirs(OUT, exist_ok=True)
    html_path, png = os.path.join(OUT, f"admin-{name}.html"), os.path.join(OUT, f"admin-{name}.png")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(page)
    return edge_png(html_path, png, 1800)


def card(home, name):
    """The two table rows of `name` on the commanders page, '' when not listed."""
    found = re.search(r'<tr><td><details class="who"><summary><b>' + re.escape(name) + r'</b>.*?<tr class="fold">.*?</tr>', home)
    return found.group(0) if found else ""


def commander_id(name):
    _, page = call(ADMIN + "/deposits?" + urllib.parse.urlencode({"commander": name}), headers=AUTH)
    found = re.search(r'action="/commanders/(\d+)/delete-deposits"', page)
    return int(found.group(1)) if found else None


def deposit(body, lat, lon, **over):
    entry = {"system": f"E2E Req {RUN} System", "system_address": 1000 + int(RUN), "body": f"E2E Req {RUN} {body}",
             "location": 1, "material": "Monazite", "rigs": 3, "latitude": lat, "longitude": lon,
             "planet_radius": 2_000_000.0, "amount": "High", "density": "Medium", "depleted": False,
             "depleted_at": None, "marked_at": MARKED, "commander": "x"}
    entry.update(over)
    return entry


def main():
    status, _ = call(UPLOAD + "/health")
    admin_status = call(ADMIN + "/", headers=AUTH)[0] if AUTH else 401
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

    status, answer = submit(keys["Bravo"], [deposit("A", 10.0003, 20.0, depleted=True, depleted_at=ago(4))])
    _, later = submit(keys["Charlie"], [], after=top)
    a = {d["body"]: d for d in later.get("deposits", [])}.get(f"E2E Req {RUN} A", {})
    check("6 Bravo marks A depleted: changed, Charlie's next download has A depleted, depleted_by Bravo",
          status == 200 and answer.get("changed") == 1 and a.get("depleted") is True
          and a.get("depleted_by") == names["Bravo"], {k: a.get(k) for k in ("depleted_at", "depleted_by")})
    status, answer = submit(keys["Alpha"], [a1])
    check("7 Alpha resends A without the mark: depleted stays (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, mined_again_at=ago(30))])
    check("8 mined_again_at older than the mark: depleted stays (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, mined_again_at=ago(3))])
    _, later = submit(keys["Charlie"], [], after=top)
    a = {d["body"]: d for d in later.get("deposits", [])}.get(f"E2E Req {RUN} A", {})
    check("9 mined_again_at newer than the mark: depleted cleared for the team, depleted_by gone",
          status == 200 and answer.get("changed") == 1 and a.get("depleted") is False and a.get("mined_again_at")
          and a.get("depleted_by") is None and "depleted_by" in a, {k: a.get(k) for k in ("mined_again_at", "depleted_by")})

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

    # 1.2.0: terrain, id, deleted flag, commander delete
    mine, top = download(keys["Charlie"])
    check("16 download entries carry the server id; terrain None before anyone sent one",
          all(isinstance(d.get("id"), int) for d in mine.values()) and mine.get(f"E2E Req {RUN} A", {}).get("terrain", 0) is None,
          sorted(d.get("id") for d in mine.values()))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, terrain="hills")])
    mine, _ = download(keys["Charlie"], top)
    check("17 spotter Alpha sends terrain hills: changed, downloaded", status == 200 and answer.get("changed") == 1
          and mine.get(f"E2E Req {RUN} A", {}).get("terrain") == "hills", answer.get("changed"))
    status, answer = submit(keys["Bravo"], [deposit("A", 10.0003, 20.0, terrain="flat")])   # amount High as in 17: only terrain differs
    check("18 teammate Bravo sends terrain flat: ignored (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0)])
    check("19 spotter upload without a terrain key (plugin 8.0.0): terrain kept (same)",
          status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, terrain="Lava 1")])
    mine_all, _ = download(keys["Charlie"])
    check("20 spotter sends a terrain that is no plain word, 'Lava 1': stored as none, not refused",
          status == 200 and answer.get("changed") == 1 and mine_all.get(f"E2E Req {RUN} A", {}).get("terrain") is None,
          answer.get("changed"))
    flagged, _ = download(keys["Charlie"], 1, features=["deleted"])          # after 0: a full download, no deleted ones
    whole, _ = download(keys["Charlie"], features=["deleted"])
    plain, _ = download(keys["Charlie"])
    c = flagged.get(f"E2E Req {RUN} C", {})
    check("21 features ['deleted']: the deleted C comes with deleted true, id and position; without it, and in a full download, C is left out",
          c.get("deleted") is True and isinstance(c.get("id"), int) and c.get("latitude") == 12.0
          and f"E2E Req {RUN} C" not in plain and f"E2E Req {RUN} C" not in whole and "deleted" not in plain.get(f"E2E Req {RUN} A", {}),
          {k: c.get(k) for k in ("id", "deleted")})

    bravo = commander_id(names["Bravo"]) or 0
    _, home = call(ADMIN + "/commanders", headers=AUTH)
    wrong, page = call(ADMIN + f"/commanders/{bravo}/delete", form={"confirm": "Bravo"}, headers=BROWSER)
    still, _ = submit(keys["Bravo"], [])
    check("22 delete Bravo with a wrong name typed: refused, key still works",
          f'action="/commanders/{bravo}/delete"' in home and "not deleted" in page and still == 200, f"{wrong}, {still}")
    status, _ = call(ADMIN + f"/commanders/{bravo}/delete", form={"confirm": names["Bravo"]}, headers=BROWSER)
    dead, _ = submit(keys["Bravo"], [])
    enable_deleted, _ = call(ADMIN + f"/commanders/{bravo}/active", form={"active": 1}, headers=BROWSER)
    _, home = call(ADMIN + "/commanders", headers=AUTH)
    submit(keys["Alpha"], [deposit("A", 10.0, 20.0, depleted=True, depleted_at=ago(2))])
    submit(keys["Bravo"], [])
    mine, _ = download(keys["Charlie"])
    check("23 delete Bravo with the name: key 401, enable on the deleted one 404, gone from the list, deposits keep names",
          status in (200, 303) and dead == 401 and enable_deleted == 404 and names["Bravo"] not in home
          and mine.get(f"E2E Req {RUN} A", {}).get("spotted_by") == names["Alpha"], f"{status}, key {dead}")
    status, new_key = add_commander(names["Bravo"])
    old, _ = submit(keys["Bravo"], [])
    fresh, _ = submit(new_key or "x", [])
    _, home = call(ADMIN + "/commanders", headers=AUTH)
    check("24 add Bravo again: a new key works, the old one stays 401, back in the list",
          status == 200 and new_key and new_key != keys["Bravo"] and old == 401 and fresh == 200 and names["Bravo"] in home,
          f"old {old}, new {fresh}")

    # Trial (1.3.0): upload only, no "rev" and no download, until the date or "Allow download now".
    for short in ("Delta", "Echo", "Foxtrot"):
        names[short] = f"CMDR {short} {RUN}"
    _, keys["Delta"] = add_commander(names["Delta"], "7")
    _, keys["Echo"] = add_commander(names["Echo"], "open")
    bad, _ = call(ADMIN + "/commanders", form={"name": names["Foxtrot"], "trial": "5"}, headers=BROWSER)
    status, up = submit(keys["Delta"], [deposit("D", 14.0, 24.0)])
    _, asked = submit(keys["Delta"], [], after=0)
    _, open_up = submit(keys["Echo"], [])
    _, home = call(ADMIN + "/commanders", headers=AUTH)
    delta = card(home, names["Delta"])
    home_png = shot("/commanders", "home") if os.path.exists(EDGE) else 0          # while Delta and Echo are on trial
    check("25 trial 7 days: upload stored, no rev in the answer, after=0 answers no rev and no deposits; "
          "card TRIAL with the date and Allow download now; 'open' trial no rev; 5 days not offered: 400",
          status == 200 and up.get("new") == 1 and "rev" not in up and "rev" not in asked and "deposits" not in asked
          and "rev" not in open_up and "TRIAL" in delta and "Upload only; team download from " in delta and "d left)" in delta
          and "Allow download now" in delta and "team download when you allow it" in card(home, names["Echo"]) and bad == 400,
          f"{sorted(up)}, {sorted(asked)}, bad {bad}")
    mine, _ = download(keys["Alpha"])
    check("26 a trial commander's upload is in a full member's download, spotted_by set",
          mine.get(f"E2E Req {RUN} D", {}).get("spotted_by") == names["Delta"])
    delta_id = commander_id(names["Delta"]) or 0
    allowed, _ = call(ADMIN + f"/commanders/{delta_id}/trial", form={}, headers=BROWSER)
    _, after_allow = submit(keys["Delta"], [])
    got, _ = download(keys["Delta"])
    _, home = call(ADMIN + "/commanders", headers=AUTH)
    check("27 Allow download now: rev in the answer, download from 0 has the team's deposits, badge TRIAL gone",
          allowed in (200, 303) and "rev" in after_allow and f"E2E Req {RUN} A" in got and ">active ·" in card(home, names["Delta"])
          and "TRIAL" not in card(home, names["Delta"]),
          f"{allowed}, {sorted(got)[:3]}")
    with sqlite3.connect(DB) as conn:       # the date passing: trial_until set 1 minute into the past
        conn.execute("UPDATE commander SET trial_until = datetime('now', '-1 minute') WHERE name = ?", (names["Echo"],))
    _, ended = submit(keys["Echo"], [])
    echo_got, _ = download(keys["Echo"])
    gone_id = commander_id(names["Echo"]) or 0
    call(ADMIN + f"/commanders/{gone_id}/delete", form={"confirm": names["Echo"]}, headers=BROWSER)
    allow_deleted, _ = call(ADMIN + f"/commanders/{gone_id}/trial", form={}, headers=BROWSER)
    check("28 trial date passed: rev in the answer without an admin step, download from 0 has the team's deposits; "
          "Allow on a deleted commander: 404",
          "rev" in ended and f"E2E Req {RUN} A" in echo_got and allow_deleted == 404, f"{sorted(ended)}, {allow_deleted}")

    if not os.path.exists(EDGE):
        lines.append("SKIP  29 screenshots: Microsoft Edge not found")
        print(lines[-1])
        return
    sizes = [home_png, shot("/deposits?" + urllib.parse.urlencode({"q": f"E2E Req {RUN}"}), "deposits"),
             shot("/deposits", "deposits-folded")]
    check("29 home, a search and the folded deposit list rendered to admin-*.png (read them back)", all(sizes), sizes)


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
