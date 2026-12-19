"""Chart of the spots scouted on the control room. Premise: e2e/spots_chart.md

    .venv/Scripts/python.exe e2e/spots_chart_e2e.py        under 1 min

Writes e2e/out/spots_chart_e2e/report.txt and one png per range; exit 0 when every check passes.
"""
import datetime
import html
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

import e2eout
from make_docs_images import PASSWORD, REPO, VPY, call, edge_png, free_port

OUT = e2eout.fresh(__file__)
DB = os.path.join(OUT, "chart.db")
HOUR, DAY = datetime.timedelta(hours=1), datetime.timedelta(days=1)
SPANS = {"12m": 12, "6m": 26, "3m": 13, "1m": 30, "1d": 24}                # range -> bars
WIDTHS = {"6m": DAY * 7, "3m": DAY * 7, "1m": DAY, "1d": HOUR}              # 12m: calendar months
lines = []


def check(name, ok, detail=""):
    lines.append(f"{'PASS' if ok else 'FAIL'} {name}  {detail}".rstrip())
    print(lines[-1], flush=True)


def ends(name):
    """(start, end) a bar's text names: a month, an hour, or days with the last one included."""
    if re.fullmatch(r"\d{4}-\d\d", name):
        start = datetime.datetime.strptime(name, "%Y-%m")
        return start, (start + DAY * 31).replace(day=1)
    first, _, last = name.removesuffix(" UTC").partition(" to ")
    if ":" in first:
        start = datetime.datetime.strptime(first, "%Y-%m-%d %H:%M")
        assert last == f"{start + HOUR:%H:%M}", name
        return start, start + HOUR
    return datetime.datetime.strptime(first, "%Y-%m-%d"), datetime.datetime.strptime(last or first, "%Y-%m-%d") + DAY


def chart(admin, span=None):
    """(total, [(start, end, count)], marked filter, page) of the control room."""
    page = call(admin + "/" + (f"?spots={span}" if span else ""), auth=True)
    section = page.split('<section id="spots">')[1].split("</section>")[0]
    cols = re.findall(r'aria-label="((\d+) spots? · ([^"]+))" data-tip="([^"]+)">(?:<b style="height:([\d.]+)%"></b>)?'
                      r'<span style="bottom:([\d.]+)%">(\d+)</span>', section)
    bars = [(*ends(name), int(count)) for _, count, name, *_ in cols]
    most = max([1, *(b[2] for b in bars)])
    for said, count, _, tip, height, above, shown in cols:
        assert said == tip and count == shown and float(height or 0) == float(above), f"bar {tip}: shows {shown}, {height}, {above}"
        assert abs(float(above) - 86 * int(count) / most) < 0.1, f"bar {tip}: height {above} %, highest bar {most}"
    return (int(re.search(r'id="spots-total">(\d+)<', section).group(1)), bars,
            re.findall(r'class="on" aria-current="true">(\w+)<', section), page)


def main():
    port, admin_port = free_port(), free_port()
    env_file = os.path.join(OUT, "chart.env")
    pathlib.Path(env_file).write_text(f"ADMIN_PASSWORD={PASSWORD}\nADMIN_PORT={admin_port}\nTEAM_URL=http://127.0.0.1:{port}/submit\n", encoding="utf-8")
    env = {**os.environ, "DEPOSITS_ENV": env_file, "DEPOSITS_DB": DB, "PID_FILE": os.path.join(OUT, "server.pid"),
           "LOG_DIR": os.path.join(OUT, "logs")}
    log = open(os.path.join(OUT, "server.log"), "w", encoding="utf-8")
    server = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--host", "127.0.0.1", "--port", str(port)],
                              cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    upload, admin = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{admin_port}"
    try:
        for _ in range(60):
            try:
                call(admin + "/login", form={"password": PASSWORD}, auth=True)
                break
            except OSError:
                time.sleep(0.5)

        empty = [chart(admin, span) for span in SPANS]
        check("1 no deposits: every range has a chart, all bars 0", all(total == 0 and not any(b[2] for b in bars) for total, bars, _, _ in empty))

        page = call(admin + "/commanders", form={"name": "CMDR Chart", "trial": ""}, auth=True)
        opened = call(page.split("<code>")[1].split("</code>")[0], form={}, auth=True)
        key = re.search(r"<code>([0-9a-f]{64})</code>", opened).group(1)

        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        ages = [HOUR * h for h in (0.01, 0.5, 1, 5, 5.2, 23, 25, 47)] + [DAY * d for d in (
            3, 3, 3, 6.9, 7, 7.1, 13, 20, 28, 29, 31, 45, 60, 60, 75, 89, 95, 120, 150, 180, 190, 250, 300, 329, 400, 800)]
        # Exactly on the edges the empty charts showed: the bar that starts there has it.
        edges = [bars[n][0] for _, bars, _, _ in empty for n in (0, 1, len(bars) - 1)]
        times = [now - age for age in ages] + edges + [now + HOUR * 20]
        sent = [t.isoformat() + "Z" for t in times]
        times.append(now - HOUR * 2)
        sent.append((times[-1] + HOUR * 2).isoformat() + "+02:00")
        times.append(now)                                                   # no mark time: the upload counts
        sent.append(None)
        for first in range(0, len(sent), 25):
            answer = call(upload + "/submit", body={"access_key": key, "deposits": [{
                "system": "E2E Chart", "body": f"E2E Chart {n}", "location": 1, "material": "Monazite", "rigs": 4,
                "latitude": 1.0, "longitude": 2.0, "planet_radius": 1_800_000.0, "amount": "High", "density": "Medium",
                "depleted": False, "depleted_at": None, "marked_at": sent[n], "commander": "x"}
                for n in range(first, min(first + 25, len(sent)))]})
        with sqlite3.connect(DB) as conn:
            stored = conn.execute("SELECT count(*) FROM deposit").fetchone()[0]
        check("- all test deposits stored", stored == len(sent), f"{stored} of {len(sent)} {answer[:80]}")

        charts = {span: chart(admin, span) for span in SPANS}
        check("2 bars per range, its filter link marked", all(len(bars) == SPANS[s] and on == [s] for s, (_, bars, on, _) in charts.items()),
              {s: (len(c[1]), c[2]) for s, c in charts.items()})
        check("3 each bar starts where the one before ends; the newest holds now", all(
            all(a[1] == b[0] for a, b in zip(bars, bars[1:])) and bars[-1][0] <= now < bars[-1][1] for _, bars, _, _ in charts.values()))
        months = [(b[0].year * 12 + b[0].month, b[0].day, b[0].hour) for b in charts["12m"][1]]
        this_month = now.year * 12 + now.month
        check("3 bar widths: 12m the first of each of 12 months up to this one, 6m and 3m 7 days, 1m a day, 1d an hour",
              months == [(this_month - n, 1, 0) for n in range(11, -1, -1)]
              and all(end - start == width for s, width in WIDTHS.items() for start, end, _ in charts[s][1])
              and all(start.hour == 0 for s in ("6m", "3m", "1m") for start, _, _ in charts[s][1]))
        for span, (total, bars, _, _) in charts.items():
            want = [sum(start <= t < end for t in times) for start, end, _ in bars]
            got = [b[2] for b in bars]
            check(f"4 {span}: every bar and the total as counted here", got == want and total == sum(want) > 0, f"{total} {got}")

        with sqlite3.connect(DB) as conn:
            gone = conn.execute("SELECT id FROM deposit ORDER BY marked_time DESC LIMIT 1 OFFSET 2").fetchone()[0]
        before = chart(admin, "1d")[0]
        call(admin + f"/deposits/{gone}/delete", form={"back": ""}, auth=True)
        check("5 a deleted deposit is not counted", chart(admin, "1d")[0] == before - 1, f"{before} -> {chart(admin, '1d')[0]}")

        odd = [chart(admin, s) for s in (None, "", "7y", "%3Cscript%3Ealert(1)%3C/script%3E")]
        check("6 no, empty or made-up range: 3m, the text not in the page", all(on == ["3m"] and "alert(1)" not in html.unescape(page) for _, _, on, page in odd))

        bare = urllib.request.urlopen(admin + "/?spots=1m", timeout=10).read().decode()
        check("7 no login: no chart", 'id="spots"' not in bare and "Admin login" in bare)

        for span in SPANS:
            html_path = os.path.join(OUT, f"{span}.html")
            pathlib.Path(html_path).write_text(chart(admin, span)[3], encoding="utf-8")
            check(f"- png {span}", edge_png(html_path, os.path.join(OUT, f"{span}.png"), 860) > 10_000)
    except Exception as error:
        check("- harness", False, repr(error))
    finally:
        server.terminate()
        server.wait(10)
        log.close()

    passed = sum(line.startswith("PASS") for line in lines)
    lines.append(f"{passed}/{len(lines)} passed")
    print(lines[-1])
    pathlib.Path(OUT, "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return passed != len(lines) - 1


if __name__ == "__main__":
    sys.exit(main())
