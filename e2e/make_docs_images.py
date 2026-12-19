"""README images docs/admin-control-room.png, admin-statistics.png and admin-commanders.png from a scratch server.

    .venv/Scripts/python.exe e2e/make_docs_images.py

Starts this server on free ports with a db and .env in e2e/out/make_docs_images/, adds made-up commanders
and deposits (every system, body, name and number is invented: never put real ones here), renders the admin pages with headless Microsoft Edge (no window on screen). The repo's .env,
db and server.pid are not read or written. Read the pngs back before committing them.
"""
import json
import os
import e2eout
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
OUT = e2eout.fresh(__file__)
VPY = os.path.join(REPO, ".venv", "Scripts", "python.exe")
EDGE = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PASSWORD = "docs-images-Password-1"
COMMANDERS = [("CMDR Kessa Voight", ""), ("CMDR Brann Okafor", ""), ("CMDR Lio Mareno", ""),
              ("CMDR Tamsin Rook", ""), ("CMDR Wren Halvard", "14")]       # (name, trial days)
DEPOSITS = [   # (commander index, system, body, material, latitude, longitude)
    (0, "Examplis", "Examplis AB 1 a", "Monazite", 12.10, 40.20), (0, "Examplis", "Examplis AB 1 a", "Platinum", 12.50, 41.00),
    (1, "Examplis", "Examplis AB 2", "Bromellite", -8.20, 110.40), (4, "Examplis", "Examplis AB 1 a", "Alexandrite", 13.90, 42.70),
    (1, "Testoria Sector AB-C d1-2", "Testoria Sector AB-C d1-2 3 a", "Grandidierite", 33.30, -70.10),
    (2, "Testoria Sector AB-C d1-2", "Testoria Sector AB-C d1-2 3 a", "Diamond", 34.00, -71.20),
    (2, "Korvane", "Korvane B 2", "Iridium", -2.40, 5.50), (0, "Korvane", "Korvane B 2", "Osmium", -2.90, 6.10),
    (3, "Quillora", "Quillora 1", "Low Temp Diamonds", 51.00, 12.00),
    (1, "Nandrel", "Nandrel 5 b", "Ruby", 7.70, -33.30), (2, "Ulmeric", "Ulmeric 4", "Deuterium", 18.80, 99.90)]

MARKED = ("10-02", "10-03", "10-11", "10-24", "11-07", "11-08", "11-21", "11-29", "12-06", "12-12", "12-13")  # day of each

# More for the statistics page: spots with 1, 2, 3, 4, 5, 6 rigs per material, one body each.
SPREAD = {"Platinum": (9, 6, 5, 3, 2, 1), "Ruby": (6, 5, 3, 2, 0, 1), "Gold": (7, 3, 2, 1, 1, 0), "Sapphire": (4, 3, 2, 1, 0, 1),
          "Tritium": (5, 2, 1, 0, 1, 0), "Silver": (3, 2, 2, 0, 0, 0), "Olivine": (2, 1, 1, 1, 0, 0), "Copper": (2, 1, 0, 0, 0, 0)}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


BROWSER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())


def call(url, body=None, form=None, auth=False):
    """`auth`: as the admin's browser, with the session of the login."""
    head, data = {}, None
    if auth:
        head = {"Origin": "null", "Sec-Fetch-Site": "same-origin"}
    if body is not None:
        data, head["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif form is not None:
        data, head["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    with BROWSER.open(urllib.request.Request(url, data=data, headers=head), timeout=10) as answer:
        return answer.read().decode()


def edge_png(html_path, png, height):
    """Render `html_path` with headless Edge to `png`, 1440 x `height` px. Returns the png's bytes, 0 when not made."""
    subprocess.run([EDGE, "--headless=new", "--lang=en-US", "--disable-gpu", "--hide-scrollbars", f"--window-size=1440,{height}",
                    f"--screenshot={png}", pathlib.Path(html_path).as_uri()], capture_output=True, timeout=60)
    return os.path.getsize(png) if os.path.exists(png) else 0


def render(admin, path, name, opened=0, height=1000):
    """Admin page `path` to docs/<name>.png, 1440 x `height` px; the first `opened` systems unfolded."""
    page = call(admin + path, auth=True).replace('<details class="sys">', '<details class="sys" open>', opened)
    html_path = os.path.join(OUT, f"{name}.html")
    pathlib.Path(html_path).write_text(page, encoding="utf-8")
    png = os.path.join(REPO, "docs", f"{name}.png")
    print(png if edge_png(html_path, png, height) else f"FAILED {png}")


def main():
    os.makedirs(os.path.join(REPO, "docs"), exist_ok=True)
    port, admin_port = free_port(), free_port()
    env_file = os.path.join(OUT, "docs.env")
    pathlib.Path(env_file).write_text(f"ADMIN_PASSWORD={PASSWORD}\nADMIN_PORT={admin_port}\nTEAM_URL=http://127.0.0.1:{port}/submit\n", encoding="utf-8")
    env = {**os.environ, "DEPOSITS_ENV": env_file, "DEPOSITS_DB": os.path.join(OUT, "docs.db"),
           "PID_FILE": os.path.join(OUT, "server.pid"), "LOG_DIR": os.path.join(OUT, "logs")}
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
        keys = []
        for name, trial in COMMANDERS:
            page = call(admin + "/commanders", form={"name": name, "trial": trial}, auth=True)
            link = page.split("<code>")[1].split("</code>")[0]
            opened = call(link, form={}, auth=True)                        # used up: no LINK NOT OPENED
            keys.append(re.search(r"<code>([0-9a-f]{64})</code>", opened).group(1))
        for n, (who, system, body, material, lat, lon) in enumerate(DEPOSITS):
            call(upload + "/submit", body={"access_key": keys[who], "deposits": [{
                "system": system, "body": body, "location": 1, "material": material, "rigs": (6, 4, 5, 3)[n % 4],
                "latitude": lat, "longitude": lon, "planet_radius": 1_800_000.0, "amount": "High",
                "density": "Medium", "depleted": False, "depleted_at": None,
                "marked_at": f"2026-{MARKED[n]}T18:30:00Z", "commander": "x"}]})
        more = [(material, rigs) for material, counts in SPREAD.items() for rigs, count in enumerate(counts, 1) for _ in range(count)]
        for first in range(0, len(more), 25):
            call(upload + "/submit", body={"access_key": keys[first // 25 % 3], "deposits": [{
                "system": "Examplis", "body": f"Examplis C {n}", "location": 1, "material": material, "rigs": rigs,
                "latitude": 1.0, "longitude": 2.0, "planet_radius": 1_800_000.0, "amount": "High",
                "density": "Medium", "depleted": n % 17 == 0, "depleted_at": None,
                "marked_at": f"2026-{10 + n * 7 % 2}-{1 + n * 11 % 28:02}T12:00:00Z", "commander": "x"}
                for n, (material, rigs) in enumerate(more[first:first + 25], first)]})
        found = call(admin + "/deposits?" + urllib.parse.urlencode({"commander": "CMDR Tamsin Rook"}), auth=True)
        rook = re.search(r'action="/commanders/(\d+)/delete-deposits"', found).group(1)
        call(admin + f"/commanders/{rook}/active", form={"active": 0}, auth=True)
        call(admin + "/commanders/1/role", form={"role": "admin"}, auth=True)
        call(admin + "/commanders/2/blacklist", form={"on": 1}, auth=True)
        call(admin + "/backup", form={}, auth=True)
        render(admin, "/", "admin-control-room", height=1060)
        render(admin, "/statistics", "admin-statistics", height=760)
        render(admin, "/commanders", "admin-commanders", height=900)
    finally:
        server.terminate()
        server.wait(10)
        log.close()


if __name__ == "__main__":
    sys.exit(main())
