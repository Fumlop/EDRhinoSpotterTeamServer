"""Statistics page, find of the day, latest finds, backup alarm. Premise: e2e/statistics.md

    .venv/Scripts/python.exe e2e/statistics_e2e.py        under 1 min

Writes e2e/out/statistics_e2e/report.txt and one html and png per page; exit 0 when every check passes.
"""
import collections
import datetime
import html
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request

import e2eout
from make_docs_images import PASSWORD, REPO, VPY, call, edge_png, free_port

OUT = e2eout.fresh(__file__)
DB = os.path.join(OUT, "stats.db")
BACKUPS = pathlib.Path(OUT, "backups")
MINUTE, DAY = datetime.timedelta(minutes=1), datetime.timedelta(days=1)
NAME = "CMDR <i>Stats</i>"
lines = []


def check(name, ok, detail=""):
    lines.append(f"{'PASS' if ok else 'FAIL'} {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


def plain(text):
    """Text of a piece of HTML, as a reader sees it."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def fod(page):
    return plain(page.split('id="fod">')[1].split("</div>")[0])


def latest(page):
    """Lines of the latest finds; [] without the section."""
    if 'id="latest"' not in page:
        return []
    return [plain(row) for row in re.findall(r"<li>(.*?)</li>", page.split('id="latest"')[1].split("</section>")[0], re.S)]


def shares(page):
    """{material: (number beside the name, {rigs: number in the part}, spoken text)}."""
    found = {}
    for name, total, said, parts in re.findall(
            r'<li><span>([^<]+)</span><b>(\d+)</b><span class="parts" role="img" aria-label="([^"]*)">(.*?)</span></li>', page):
        numbers = {}
        for rigs, width, tip, number in re.findall(r'<i class="r(\d)" style="flex:(\d+)" data-tip="([^"]+)">(\d+)</i>', parts):
            assert width == number and tip.startswith(f"{number} with {rigs}"), f"{name}: part {rigs}, {width}, {tip}, {number}"
            numbers[int(rigs)] = int(number)
        assert len(numbers) == parts.count("<i "), f"{name}: parts not read"
        found[name] = (int(total), numbers, said)
    return found


def main():
    port, admin_port = free_port(), free_port()
    env_file = os.path.join(OUT, "stats.env")
    pathlib.Path(env_file).write_text(f"ADMIN_PASSWORD={PASSWORD}\nADMIN_PORT={admin_port}\nTEAM_URL=http://127.0.0.1:{port}/submit\n", encoding="utf-8")
    env = {**os.environ, "DEPOSITS_ENV": env_file, "DEPOSITS_DB": DB, "PID_FILE": os.path.join(OUT, "server.pid"),
           "LOG_DIR": os.path.join(OUT, "logs")}
    log = open(os.path.join(OUT, "server.log"), "w", encoding="utf-8")
    server = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--host", "127.0.0.1", "--port", str(port)],
                              cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    upload, admin = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{admin_port}"

    def home():
        return call(admin + "/", auth=True)

    def save(name, page, height):
        html_path = os.path.join(OUT, f"{name}.html")
        pathlib.Path(html_path).write_text(page, encoding="utf-8")
        check(f"- png {name}", edge_png(html_path, os.path.join(OUT, f"{name}.png"), height) > 10_000)

    try:
        for _ in range(60):
            try:
                call(admin + "/login", form={"password": PASSWORD}, auth=True)
                break
            except OSError:
                time.sleep(0.5)

        page, stats = home(), call(admin + "/statistics", auth=True)
        check("1 no deposits: no find of the day, no latest finds, 0 found, 0 of 38 materials, no bar",
              fod(page) == "Find of the day FOD - none yet" and latest(page) == [] and shares(stats) == {}
              and "0 spots found so far" in plain(stats) and "0 of 38 materials" in plain(stats) and "38 materials not found yet" in plain(stats), fod(page))

        added = call(admin + "/commanders", form={"name": NAME, "trial": ""}, auth=True)
        opened = call(added.split("<code>")[1].split("</code>")[0], form={}, auth=True)
        key = re.search(r"<code>([0-9a-f]{64})</code>", opened).group(1)

        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        # (material, rigs, mark); sent in this order, which is not that of the marks.
        sent = [("Ruby", 3, now - MINUTE * 3), ("Water", 6, now - MINUTE), ("Alexandrite", 5, now - MINUTE * 2),
                ("Ruby", 3, now - MINUTE * 5), ("Monazite", 1, now - MINUTE * 4), ("Alexandrite", 6, now - DAY),
                ("Monazite", 6, now + DAY * 20 / 24), ("Copper", 4, now - DAY * 3)]
        sent += [("Gold", rigs, now - DAY * 9) for rigs in (1, 1, 1, 1, 2, 2, 4, 5, 6, 6, 6)]
        sent += [("Silver", rigs, now - DAY * 12) for rigs in (3, 3, 3, 3, 5)]
        answer = call(upload + "/submit", body={"access_key": key, "deposits": [{
            "system": "E2E Stats", "body": f"E2E <u>{n}</u>", "location": 1, "material": material, "rigs": rigs,
            "latitude": 1.0, "longitude": 2.0, "planet_radius": 1_800_000.0, "amount": "High", "density": "Medium",
            "depleted": n in (9, 10), "depleted_at": None, "marked_at": mark.isoformat() + "Z", "commander": "x"}
            for n, (material, rigs, mark) in enumerate(sent)]})
        with sqlite3.connect(DB) as conn:
            ids = {int(re.search(r"<u>(\d+)", body)[1]): n for n, body in conn.execute("SELECT d.id, b.name FROM deposit d JOIN body b ON b.id = d.body_id")}
            conn.execute("UPDATE deposit SET rigs = NULL WHERE id = ?", (ids[8],))           # old uploads: no rig count
        sent[8] = ("Gold", 0, sent[8][2])
        check("- all test deposits stored", len(ids) == len(sent), f"{len(ids)} of {len(sent)} {answer[:80]}")

        check("2 the day's best by rigs x worth, not of yesterday, not ahead of time",
              fod(home()) == f"Find of the day FOD Alexandrite 5 rigs × 205,501 Cr/t {NAME}, E2E <u>2</u> Today", fod(home()))
        call(admin + f"/deposits/{ids[2]}/delete", form={"back": ""}, auth=True)
        gone = {2}
        page = home()
        check("3 deleted: 3 rigs Ruby (6 rigs Water and 1 rig Monazite are worth less), the first of the two",
              fod(page) == f"Find of the day FOD Ruby 3 rigs × 86,189 Cr/t {NAME}, E2E <u>3</u> Today", fod(page))

        rigs_text = {1: "1 rig", 3: "3 rigs", 6: "6 rigs, gold"}
        order = sorted((n for n, s in enumerate(sent) if n not in gone and s[2] <= now), key=lambda n: sent[n][2], reverse=True)[:5]
        want = [f"{NAME} spotted {sent[n][0]}{' FOD' if n == 3 else ''} E2E <u>{n}</u> {rigs_text[sent[n][1]]} {'Today' if sent[n][2] > now - DAY / 2 else 'Yesterday'}"
                for n in order]
        check("4 latest finds: the 5 newest marks, newest first, badge on the find of the day", latest(page) == want and len(want) == 5, latest(page))

        stats = call(admin + "/statistics", auth=True)
        counted = collections.defaultdict(collections.Counter)
        for n, (material, rigs, _) in enumerate(sent):
            if n not in gone:
                counted[material][rigs] += 1
        bars = {m: (sum(c.values()) - c[0], {r: k for r, k in c.items() if r}) for m, c in counted.items() if sum(c.values()) - c[0] >= 5}
        got = {m: (total, parts) for m, (total, parts, _) in shares(stats).items()}
        check("5 every bar and part as counted here, most first", got == bars and list(got) == ["Gold", "Silver"], got)
        check("5 spoken text of a bar", shares(stats)["Silver"][2] == "4 with 3 rigs, 1 with 5 rigs, silver", shares(stats)["Silver"][2])
        words = plain(stats)
        live = len(sent) - len(gone)
        medals = sum(1 for n, s in enumerate(sent) if n not in gone and s[1] >= 4)
        check("5 totals: found, not depleted, 4 rigs or more, materials",
              f"{live} spots found so far {live - 2} not depleted {medals} with 4 rigs or more {len(counted)} of 38 materials" in words, words[60:330])
        check("5 few spots, no rig count and not found: named below the bars",
              "too few for a bar: Monazite 2, Ruby 2, Alexandrite 1, Copper 1, Water 1." in words and "1 spot without a rig count" in words
              and "31 materials not found yet" in words and "Painite" not in words, words[-700:-400])

        check("6 markup in names only as text", not re.search(r"<(i|u)>", page) and "&lt;i&gt;Stats" in page)

        copies = sorted(BACKUPS.glob("*.db"))
        calm = 'id="backup-alarm"' not in page and '<details class="panel folded" id="backups"><summary><h2>Backups</h2>' in page
        check("7 backup made at the start: no alarm, the list folded, the menu link opens it",
              len(copies) == 1 and calm and 'href="/?show=backups#backups"' in page
              and 'id="backups" open>' in call(admin + "/?show=backups", auth=True) and copies[0].name in page, len(copies))

        def aged(hours):
            os.utime(copies[0], (time.time() - hours * 3600,) * 2)
            return re.findall(r'id="backup-alarm".*?</div>', home(), re.S)
        fresh, late = aged(24.5), aged(26)
        check("7 a copy 24.5 h old: no alarm; 26 h: alarm with its age and the button", fresh == [] and len(late) == 1
              and "26 hours old" in late[0] and 'action="/backup"' in late[0], plain(late[0]) if late else "")
        save("control-room-alarm", home(), 1250)
        copies[0].unlink()
        none = home()
        call(admin + "/backup", form={}, auth=True)
        check("7 no copy: alarm; after Back up now none", "There is no backup." in none and "0 kept" in plain(none)
              and 'id="backup-alarm"' not in home() and len(list(BACKUPS.glob("*.db"))) == 1)

        bare = urllib.request.urlopen(admin + "/statistics", timeout=10).read().decode()
        check("8 no login: no statistics", "spots found" not in bare and "Admin login" in bare)

        save("control-room", home(), 1150)
        save("statistics", stats, 620)
    except Exception as error:
        check("- harness", False, repr(error))
    finally:
        server.terminate()
        server.wait(10)
        log.close()

    check("- no error in the server log", "Traceback" not in pathlib.Path(OUT, "server.log").read_text(encoding="utf-8"))
    passed = sum(line.startswith("PASS") for line in lines)
    lines.append(f"{passed}/{len(lines)} passed")
    print(lines[-1])
    pathlib.Path(OUT, "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return passed != len(lines) - 1


if __name__ == "__main__":
    sys.exit(main())
