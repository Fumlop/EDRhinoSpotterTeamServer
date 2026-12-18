"""E2E harness: this team server driven by the real RhinoSpotter plugin. Checks and blind spots: deposits_server.md.

Run with the plugin's Python (3.13, requests):  python e2e/deposits_server_e2e.py
Needs: .venv in this repo with requirements.txt; the plugin checkout (github.com/Fumlop/EDRhinoSpotter) in
PLUGIN_DIR, default %LOCALAPPDATA%/EDMarketConnector/plugins/RhinoSpotter; the plugin's live db (copied, never written).
Writes e2e/out/<harness>/report.txt, server.log, upload.log (gitignored: holds a db copy). Exit code 1 on a failure.
"""

import base64
import collections
import concurrent.futures
import contextlib
import datetime
import json
import logging
import math
import os
import e2eout
import hashlib
import hmac
import html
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


class AdminCookie(requests.auth.AuthBase):
    """The admin session `token` on a request."""
    def __init__(self, token):
        self.token = token

    def __call__(self, request):
        request.headers["Cookie"] = f"rs_admin={self.token}"
        return request


def admin_login(admin, password, code="", headers=None, name=""):
    """POST /login, then /login/code when the server asks for a code, as the forms do
    -> (last response, AdminCookie or None)."""
    headers = {"Sec-Fetch-Site": "same-origin", **(headers or {})}

    def cookie(answer, name):
        return (re.search(rf"\b{name}=([^;\s]+)", answer.headers.get("Set-Cookie", "")) or [None, None])[1]

    answer = requests.post(admin + "/login", data={"name": name, "password": password}, timeout=10,
                           headers=headers, allow_redirects=False)
    waiting = cookie(answer, "rs_admin_code")
    if answer.status_code == 200 and waiting:
        answer = requests.post(admin + "/login/code", data={"code": code}, timeout=10, allow_redirects=False,
                               headers={**headers, "Cookie": f"rs_admin_code={waiting}"})
    token = cookie(answer, "rs_admin")
    return answer, AdminCookie(token) if token else None


def totp(key, step):
    """RFC 6238 code (SHA-1, 6 digits) of a base32 `key` for 30 s step `step`."""
    digest = hmac.new(base64.b32decode(key), step.to_bytes(8, "big"), "sha1").digest()
    at = digest[19] % 16
    return str((int.from_bytes(digest[at:at + 4], "big") % 2 ** 31) % 10 ** 6).zfill(6)


def cli(*args, env):
    """deposits_cli.py with the venv; (exit code, stdout + stderr)."""
    done = subprocess.run([VPY, "deposits_cli.py", *args], cwd=EXAMPLE, env=env,
                          capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


WRONG_CODE = "Wrong code, or used already: wait for the next one."


def admin_public_checks(first_env, admin_port, admin_closed_with):
    """30. The admin login with ADMIN_TOTP behind an https proxy at 127.0.0.1, which the test plays."""
    admin, password = f"http://127.0.0.1:{admin_port}", "e2e-Public-" + "w8Rt3Vn6Yb"
    rfc = base64.b32encode(b"12345678901234567890").decode()
    check("30 the test's own TOTP gives the RFC 6238 value (premise)", totp(rfc, 59 // 30) == "287082", totp(rfc, 1))

    code, said = cli("totp", env=first_env)
    key = (re.search(r"ADMIN_TOTP=([A-Z2-7]+)", said) or [None, ""])[1]
    _, said2 = cli("totp", env=first_env)
    check("30 deposits_cli.py totp: a 160-bit key and its otpauth address, another one each time",
          code == 0 and len(key) == 32 and f"secret={key}&" in said and key not in said2, f"rc {code}, {len(key)} characters")

    public = {"ADMIN_PASSWORD": password, "ADMIN_TOTP": key, "ADMIN_PROXY": "127.0.0.1"}
    for name, change, word in (
            ("ADMIN_PROXY without ADMIN_TOTP", {"ADMIN_TOTP": ""}, "ADMIN_PROXY needs ADMIN_TOTP"),
            ("ADMIN_PROXY=*", {"ADMIN_PROXY": "*"}, "ADMIN_PROXY=*"),
            ("ADMIN_PROXY=10.0.0.1,0.0.0.0/0", {"ADMIN_PROXY": "10.0.0.1,0.0.0.0/0"}, "trusts every address"),
            ("ADMIN_TOTP not base32", {"ADMIN_TOTP": "not-a-key-1890"}, "ADMIN_TOTP"),
            ("ADMIN_TOTP of 5 bytes", {"ADMIN_TOTP": "MFRGGZDF"}, "under 16 bytes")):
        log_name = f"public-{word.split()[0].strip('*=')}-{len(name)}.log"
        closed, said = admin_closed_with({**public, **change}, log_name)
        check(f"30 {name}: admin UI off with an ERROR, upload server runs, key not in the log",
              closed and "ERROR admin UI off" in said and word in said and key not in said and "not-a-key" not in said,
              said.strip()[-160:])

    proc, _ = start_server(EXAMPLE, {**first_env, **public}, "public.log")

    def up():
        try:
            return requests.get(admin + "/login", timeout=1).status_code == 200
        except requests.RequestException:
            return False
    wait_for(up, 10)
    used = [0]

    def next_code():
        """A code not used yet; waits when the next one is over a step ahead."""
        step = max(used[0] + 1, int(time.time()) // 30)
        while step > int(time.time()) // 30 + 1:
            time.sleep(0.5)
        used[0] = step
        return totp(key, step)

    def via(visitor, proto="https"):
        return {"X-Forwarded-For": visitor, "X-Forwarded-Proto": proto}

    def status(auth, headers=None):
        return requests.get(admin + "/", auth=auth, headers=headers, timeout=5, allow_redirects=False).status_code

    http = requests.get(admin + "/login", headers=via("198.51.100.1", "http"), timeout=5).status_code
    nameless = requests.get(admin + "/login", headers={"X-Forwarded-Proto": "https"}, timeout=5).status_code
    https = requests.get(admin + "/login", headers=via("198.51.100.1"), timeout=5)
    check("30 through the proxy: http 403, without X-Forwarded-For 403, https 200 with HSTS, no code asked on the first page",
          (http, nameless, https.status_code) == (403, 403, 200) and "max-age=" in https.headers.get("Strict-Transport-Security", "")
          and 'name="code"' not in https.text, f"{http}, {nameless}, {https.status_code}")

    me = via("203.0.113.5")
    good = next_code()
    old = totp(key, int(time.time()) // 30 - 2)
    tries = {"no code": (password, ""), "wrong code": (password, "12345x"), "code 60 s old": (password, old),
             "wrong password, right code": ("wrong-password-1", good)}
    said = {name: admin_login(admin, p, c, via("203.0.113.6"))[0] for name, (p, c) in tries.items()}
    texts = {re.search(r'class="bad">([^<]*)', r.text)[1] for r in said.values()}
    answer, auth = admin_login(admin, password, good, me)
    again, _ = admin_login(admin, password, good, me)
    check("30 password and code needed: 401 without code, wrong, 60 s old, or wrong password, the page says which; "
          "both right logs in; the same code again 401",
          all(r.status_code == 401 for r in said.values()) and texts == {"Wrong password.", WRONG_CODE}
          and answer.status_code == 303 and status(auth, me) == 200 and again.status_code == 401,
          f"{[r.status_code for r in said.values()]}, {texts}, {answer.status_code}, again {again.status_code}")
    flags = answer.headers.get("Set-Cookie", "").lower()
    check("30 cookie over https: HttpOnly, Secure, SameSite=strict, 24 h",
          all(f in flags for f in ("httponly", "secure", "samesite=strict", "max-age=86400")), re.sub(r"=[^;]{20,}", "=...", flags))

    shared = next_code()
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        both = [f.result()[0].status_code for f in
                [pool.submit(admin_login, admin, password, shared, via(f"203.0.113.{20 + i}")) for i in range(8)]]
    check("30 one code in 8 logins at once: one gets in", sorted(both) == [303] + [401] * 7, both)

    faked = [admin_login(admin, f"guess-{i}", "000000", via(f"10.1.2.{i}, 198.51.100.7"))[0].status_code for i in range(12)]
    other = admin_login(admin, "guess", "000000", via("198.51.100.8"))[0].status_code
    check("30 12 guesses with a faked address in front of the real one: 10 x 401, then 429; another visitor not locked",
          faked == [401] * 10 + [429] * 2 and other == 401, f"{faked}, other {other}")
    six = [admin_login(admin, "guess", "000000", via(f"2001:db8:1:2::{i:x}"))[0].status_code for i in range(1, 12)]
    check("30 11 guesses from 11 addresses of one IPv6 /64: the 11th 429", six == [401] * 10 + [429], six)

    flood = [admin_login(admin, "guess", "000000", via(f"192.0.2.{i}"))[0].status_code for i in range(1, 121)]
    stranger = admin_login(admin, password, "000000", via("203.0.113.99"))[0].status_code
    tunnel, tunnel_auth = admin_login(admin, password, next_code())
    tunnel_flags = tunnel.headers.get("Set-Cookie", "").lower()
    check("30 guesses from over 100 addresses: new logins 429; the open session and a login through the SSH tunnel work",
          flood[0] == 401 and flood[-1] == 429 and stranger == 429 and status(auth, me) == 200
          and tunnel.status_code == 303 and status(tunnel_auth) == 200 and "secure" not in tunnel_flags,
          f"{flood.count(401)} x 401, {flood.count(429)} x 429, session {status(auth, me)}, tunnel {tunnel.status_code}")

    big = requests.post(admin + "/login", data={"password": "x" * 20000}, headers={**me, "Sec-Fetch-Site": "same-origin"}, timeout=5).status_code
    chunked = requests.post(admin + "/login", data=iter([b"password=x"]), headers={**me, "Sec-Fetch-Site": "same-origin"}, timeout=5).status_code
    cross = requests.post(admin + "/login", data={"password": password}, headers={**me, "Sec-Fetch-Site": "cross-site"}, timeout=5).status_code
    check("30 /login: form of 20 KB 413, without Content-Length 411, sent from another site 403", (big, chunked, cross) == (413, 411, 403),
          f"{big}, {chunked}, {cross}")

    out = requests.post(admin + "/logout", auth=auth, headers={**me, "Sec-Fetch-Site": "same-origin"}, timeout=5, allow_redirects=False)
    check("30 Log out: that session ends on the server, the other one stays",
          out.status_code == 303 and status(auth, me) == 303 and status(tunnel_auth) == 200, f"{out.status_code}, {status(auth, me)}")
    stop_server(proc)
    said = log_text("public.log")
    wrong_lines = said.count("admin: wrong login from") + said.count("admin: right password, wrong code from")
    check("30 log: logins, wrong ones with the real address, refusals once, no line per refused guess; no password, key or code",
          "admin: login from 203.0.113.5" in said and "admin: wrong login from 198.51.100.7, 10 in 10 min" in said
          and said.count("logins from 198.51.100.7 refused") == 1 and said.count("new logins refused") == 1 and "right password, wrong code from 203.0.113.6" in said
          and wrong_lines == 100 and not any(secret in said for secret in (
              "10.1.2.", password, key, good, shared, "guess", "000000", "12345x", "wrong-password")),
          f"{wrong_lines} wrong-login lines")

    # The proxy is another machine: the same headers from 127.0.0.1 are not believed.
    elsewhere = {**first_env, **public, "ADMIN_PROXY": "192.0.2.1"}
    proc, _ = start_server(EXAMPLE, elsewhere, "elsewhere.log")
    wait_for(up, 10)
    posing = requests.get(admin + "/login", headers=via("198.51.100.1"), timeout=5).status_code
    wait_for(lambda: time.time() % 30 < 15, 20)                # no step change during the next three logins
    step = int(time.time()) // 30
    ahead2 = admin_login(admin, password, totp(key, step + 2))[0].status_code
    ahead1, auth = admin_login(admin, password, totp(key, step + 1))
    earlier = admin_login(admin, password, totp(key, step))[0].status_code
    check("30 ADMIN_PROXY is another address: its headers from here not believed, 403", posing == 403, posing)
    check("30 code 60 s ahead 401, 30 s ahead accepted (clock off), the earlier one after it 401",
          (ahead2, ahead1.status_code, earlier) == (401, 303, 401), f"{ahead2}, {ahead1.status_code}, {earlier}")
    before = status(auth)
    stop_server(proc)
    proc, _ = start_server(EXAMPLE, elsewhere, "elsewhere.log")
    wait_for(up, 10)
    after = status(auth)
    stop_server(proc)
    proc, _ = start_server(EXAMPLE, {**elsewhere, "ADMIN_PASSWORD": password + "-new"}, "elsewhere.log")
    wait_for(up, 10)
    changed = [status(auth)]
    stop_server(proc)
    proc, _ = start_server(EXAMPLE, elsewhere, "elsewhere.log")
    wait_for(up, 10)
    changed.append(status(auth))
    token = auth.token
    with contextlib.closing(sqlite3.connect(first_env["DEPOSITS_DB"])) as conn:
        kept = str(conn.execute("SELECT * FROM admin_session").fetchall())
    fast = [hashlib.sha256(t.encode()).hexdigest() for t in (password, f"{password}\n{key}", f"{password}\n")]
    check("30 a login outlives a server restart; another ADMIN_PASSWORD ends it, also when the old one returns; db holds no token or fast hash of the password",
          (before, after) == (200, 200) and changed == [303, 303] and not any(x in kept for x in (token, password, *fast)),
          f"{before}, restart {after}, password changed {changed}")
    stop_server(proc)

    short = ("import sys, uvicorn, deposits_login as l\nl.SESSION_S, l.CODE_S = 4, 1\n"
             "uvicorn.run('deposits_server:app', host='127.0.0.1', port=int(sys.argv[1]))")
    proc = subprocess.Popen([VPY, "-c", short, str(free_port())], cwd=EXAMPLE,
                            env={**first_env, "ADMIN_PASSWORD": password, "ADMIN_TOTP": key, "LOG_DIR": log_dir("short-session.log")},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    servers.append(proc)
    wait_for(up, 20)
    same = {"Sec-Fetch-Site": "same-origin"}
    half = requests.post(admin + "/login", data={"password": password}, headers=same, timeout=5)
    halfway = half.cookies.get("rs_admin_code")
    inside = requests.get(admin + "/", cookies={"rs_admin": halfway}, timeout=5, allow_redirects=False).status_code
    time.sleep(1.5)
    late = requests.post(admin + "/login/code", data={"code": next_code()}, cookies={"rs_admin_code": halfway},
                         headers=same, timeout=5, allow_redirects=False)
    check("30 after the password alone: code page, its cookie opens nothing; code after its time (cut to 1 s): password again",
          half.status_code == 200 and 'name="code"' in half.text and inside == 303 and late.status_code == 401
          and 'name="password"' in late.text and "rs_admin=" not in late.headers.get("Set-Cookie", ""),
          f"{half.status_code}, {inside}, {late.status_code}")
    _, auth = admin_login(admin, password, next_code())
    seen = []
    for _ in range(10):                                        # 5 s, a request every 0.5 s
        seen.append(status(auth))
        time.sleep(0.5)
    check("30 a session ends by itself (time cut to 4 s), also when it is used all the time",
          seen[:6] == [200] * 6 and seen[-1] == 303, f"{seen}")
    stop_server(proc)


def admin_invite_checks(first_env, admin_port):
    """31. Logins of further admins by one-time link, behind the https proxy the test plays."""
    admin, password = f"http://127.0.0.1:{admin_port}", "e2e-Invite-" + "k4Tz8Qm2Ds"
    main_key = base64.b32encode(os.urandom(20)).decode()
    env = {**first_env, "ADMIN_PASSWORD": password, "ADMIN_TOTP": main_key, "ADMIN_PROXY": "127.0.0.1",
           "TEAM_URL": "https://spots.example/submit"}
    proc, base = start_server(EXAMPLE, env, "invite.log")
    used, links = {}, []

    def up():
        try:
            return requests.get(admin + "/login", timeout=1).status_code == 200
        except requests.RequestException:
            return False
    wait_for(up, 10)

    def code_of(key):
        """A code of `key` not used yet."""
        step = max(used.get(key, 0) + 1, int(time.time()) // 30)
        while step > int(time.time()) // 30 + 1:
            time.sleep(0.5)
        used[key] = step
        return totp(key, step)

    via_proxy = {"X-Forwarded-For": "198.51.100.200", "X-Forwarded-Proto": "https"}

    def visit(path, auth=None, data=None, visitor="203.0.113.5"):
        """`path` at the admin page's host, a key link at the team server's."""
        team = path.startswith("/key/")
        headers = {"X-Forwarded-For": visitor, "X-Forwarded-Proto": "https", "Host": "spots.example" if team else "manage.example",
                   "Sec-Fetch-Site": "same-origin"}
        return requests.request("GET" if data is None else "POST", (base if team else admin) + path, data=data, auth=auth, headers=headers,
                                timeout=20, allow_redirects=False)

    def enter(name, word, key, visitor="203.0.113.5"):
        return admin_login(admin, word, code_of(key) if key else "", {"X-Forwarded-For": visitor, "X-Forwarded-Proto": "https"}, name)

    def db(sql, *values):
        with contextlib.closing(sqlite3.connect(first_env["DEPOSITS_DB"])) as conn, conn:
            return conn.execute(sql, values).fetchall()

    def cid(name):
        return db("SELECT id FROM commander WHERE name = ?", name)[0][0]

    def link(name, auth):
        """(path of a new one-time link, its page, its key)."""
        made = visit(f"/commanders/{cid(name)}/invite", auth, {})
        url = re.search(r"<code>(https://manage\.example(/invite/[\w-]+))</code>", made.text)
        links.append(url[2].split("/")[-1])
        page = visit(url[2]).text
        return url[2], page, re.search(r"secret=([A-Z2-7]{32})&amp;", page)[1]

    plain = visit("/login").text
    _, main = enter("", password, main_key)
    for name in ("E2E Ada", "E2E Bea"):
        visit("/commanders", main, {"name": name})

    def added(data):
        page = visit("/commanders", main, data)
        found = re.search(r"<code>https://spots\.example(/key/[\w-]{43})</code>", page.text)
        return page, found and found[1]

    def badge(name):
        """Text of the badge beside the name; ACTIVE for a listed commander without one."""
        return re.search(f"<b>{re.escape(name)}" + r'</b>(?:<span class="badge[^"]*">([^<]*)<)?', visit("/commanders", main).text)[1] or "ACTIVE"

    full, cy_link = added({"name": "E2E Cy", "rights": "full", "trial": "14"})
    trial, _ = added({"name": "E2E Tia", "rights": "trial", "trial": "14"})
    wrong = [added({"name": "E2E Nix", **data})[0].status_code for data in
             ({"rights": "trial"}, {"rights": "trial", "trial": "5"}, {"rights": "admin", "trial": "14"})]
    twice, second = added({"name": "E2E Cy", "rights": "full"})
    rows = db("SELECT name, access_key, trial_until IS NOT NULL FROM commander WHERE name IN ('E2E Cy', 'E2E Tia', 'E2E Nix') ORDER BY name")
    first_cy = rows[0][1]
    check("31 add: a one-time link, no key on the page; Full member with the trial's date still sent: no trial; Trial without or with a wrong date, made-up rights: 400, not added; a second time: exists already, no link",
          cy_link and [(n, t) for n, _, t in rows] == [("E2E Cy", 0), ("E2E Tia", 1)] and wrong == [400] * 3
          and "Upload only for now" in trial.text and "Upload only for now" not in full.text and "E2E Cy exists already." in twice.text and not second
          and not any(re.search(r"[0-9a-f]{64}", p.text) for p in (full, trial, twice)), f"{wrong}, {[r[2] for r in rows]}")
    new_link = f"/commanders/{cid('E2E Cy')}/link"
    waits = [badge("E2E Cy"), "E2E Cy" in visit("/commanders?role=waiting", main).text]
    handed = [visit(new_link, main, {}).text]
    newer = re.search(r"(/key/[\w-]{43})</code>", handed[0])[1]
    old_gone = visit(cy_link, None, {}).status_code
    db("UPDATE setting SET value = substr(value, 1, 65) || '2026-01-01T00:00:00' WHERE name = ?", f"key_link_{cid('E2E Cy')}")
    late = badge("E2E Cy")
    handed.append(visit(new_link, main, {}).text)
    newest = re.search(r"(/key/[\w-]{43})</code>", handed[1])[1]
    at_admin = [requests.request(how, admin + newest, headers={"X-Forwarded-For": "203.0.113.5", "X-Forwarded-Proto": "https", "Host": "manage.example",
                                 "Sec-Fetch-Site": "same-origin"}, timeout=10, allow_redirects=False, auth=who) for who in (None, main) for how in ("GET", "POST")]
    answers = [visit(newest), visit(newest, None, {})]
    shown = answers[1].text
    check("31 key link at the team server's address only: nothing of it names the admin page; the admin page does not open it (to the login; logged in 404), page headers as there",
          "manage.example" not in "".join([full.text, trial.text, twice.text, shown, *handed]) and "<code>https://spots.example/submit</code>" in shown
          and [a.status_code for a in at_admin] == [303, 303, 404, 404] and [a.headers.get("Location") for a in at_admin[:2]] == ["/login"] * 2
          and all(a.headers.get("X-Frame-Options") == "DENY" and a.headers.get("Cache-Control") == "no-store"
                  and "default-src 'none'" in a.headers.get("Content-Security-Policy", "") for a in answers), [a.status_code for a in at_admin])
    after = [badge("E2E Cy"), "<b>E2E Cy</b>" in visit("/commanders?role=waiting", main).text]
    none_left = visit(new_link, main, {}).text
    links += [p[5:] for p in (cy_link, newer, newest)]
    check("31 card: LINK NOT OPENED and its filter, LINK EXPIRED, ACTIVE once opened; New link: the same key, the link before dead; none after it was opened",
          waits == ["LINK NOT OPENED", True] and old_gone == 404 and late == "LINK EXPIRED" and f"<code>{first_cy}</code>" in shown
          and after == ["ACTIVE", False] and "No new link" in none_left and "/key/" not in none_left, f"{waits}, {old_gone}, {late}, {after}")
    table = visit("/commanders", main).text
    keys = [k for k, in db("SELECT access_key FROM commander WHERE deleted_time IS NULL")]
    heads = re.findall(r"<th>(.*?)</th>", table)
    rows = re.findall(r'<tr><td><details class="who">.*?</tr>', table)
    check("31 commanders table: Name, Added, Role, Blacklist-System, Key; one row each, the Key column has only the button; no key, nor its first 4 characters",
          heads == ["Name", "Added", "Role", "Blacklist-System", "Key"] and len(rows) == len(keys) >= 4
          and all(re.search(r"<td>(<form [^>]*/key\"><button>New key</button></form>)?</td></tr>$", row) for row in rows) and sum("New key" in row for row in rows) >= 4
          and not re.search(r"[0-9a-f]{64}", table) and not any(f">{k[:4]}" in table or k[:8] in table for k in keys), f"{heads}, {len(rows)} rows")
    before = visit(f"/commanders/{cid('E2E Ada')}/invite", main, {}).status_code
    for name in ("E2E Ada", "E2E Bea"):
        visit(f"/commanders/{cid(name)}/role", main, {"role": "admin"})
    check("31 without further admins the login page asks for no name; no link for a commander with role user (400)",
          'name="name"' not in plain and before == 400, before)

    path, page, key = link("E2E Ada", main)
    hours = db("SELECT (julianday(invite_until) - julianday('now')) * 24 FROM admin_login")[0][0]
    visit(f"/commanders/{cid('E2E Ada')}/active", main, {"active": 0})
    while_off = visit(path).status_code
    visit(f"/commanders/{cid('E2E Ada')}/active", main, {"active": 1})
    opened = [requests.request(how, admin + path, headers={**via_proxy, "User-Agent": "Discordbot/2.0"}, timeout=5).status_code
              for how in ("GET", "HEAD", "GET")]
    check("31 link: 24 h; 404 while its commander is disabled; opened by a chat preview it stays open",
          23.9 < hours < 24.1 and while_off == 404 and opened[0] == opened[2] == 200 and visit(path).status_code == 200,
          f"{hours:.2f} h, disabled {while_off}, {opened}")
    uri = html.unescape(re.search(r'href="(otpauth:[^"]+)"', page)[1])
    drawn = subprocess.run([VPY, "-c", "import segno, sys; print(segno.make(sys.argv[1], micro=False).svg_inline("
                                       "scale=5, dark='#000', light='#fff'))", uri], capture_output=True, text=True).stdout.strip()
    check("31 link page without a login: the QR code is that of the key shown, and names the commander",
          key in re.search(r'class="clip">([^<]+)', page)[1] and drawn and drawn in page and "E2E%20Ada" in uri and key != main_key,
          uri.replace(key, "..."))

    word = "Ada-long-password-1"
    early = enter("E2E Ada", word, key)[0].status_code
    bad = {"short": ("short", "short", totp(key, int(time.time()) // 30)), "differ": (word, word + "x", totp(key, int(time.time()) // 30)),
           "code": (word, word, "000000")}
    wrong = {n: visit(path, None, dict(zip(("password", "repeat", "code"), v))) for n, v in bad.items()}
    texts = [re.search(r'class="bad">([^<]*)', r.text)[1] for r in wrong.values()]
    check("31 before the link is used: login 401; short or differing password, wrong code 400 with the reason, link still open",
          early == 401 and all(r.status_code == 400 and "Set-Cookie" not in r.headers for r in wrong.values())
          and [t.split()[0] for t in texts] == ["Password:", "The", "Wrong"] and visit(path).status_code == 200,
          f"{early}, {texts}")

    good = code_of(key)
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        both = list(pool.map(lambda _: visit(path, None, {"password": word, "repeat": word, "code": good}), range(6)))
    codes = sorted(r.status_code for r in both)
    first = next(r for r in both if r.status_code == 303)
    ada = AdminCookie(re.search(r"rs_admin=([^;]+)", first.headers["Set-Cookie"])[1])
    made_up = visit("/invite/" + "A" * 43)
    check("31 link used 6 times at once: one gets in (cookie Secure, HttpOnly), then 404, the same page as a made-up link",
          codes == [303] + [404] * 5 and visit("/", ada).status_code == 200 and visit(path).status_code == 404
          and visit(path).text == made_up.text and all(f in first.headers["Set-Cookie"].lower() for f in ("secure", "httponly", "samesite=strict")),
          codes)

    stored = db("SELECT password, invite FROM admin_login WHERE commander_id = ?", cid("E2E Ada"))[0]
    path_b, _, key_b = link("E2E Bea", main)
    word_b = "Bea-long-password-2"
    bea = visit(path_b, None, {"password": word_b, "repeat": word_b, "code": code_of(key_b)})
    bea = AdminCookie(re.search(r"rs_admin=([^;]+)", bea.headers["Set-Cookie"])[1])
    tries = {"Ada, Bea's code": ("E2E Ada", word, key_b), "Ada, Bea's password": ("E2E Ada", word_b, key),
             "Ada, main password": ("E2E Ada", password, key), "Ada, no code": ("E2E Ada", word, ""),
             "main, Ada's password": ("", word, main_key), "Cy, no admin": ("E2E Cy", word, key), "nobody": ("E2E Nobody", word, key)}
    said = {n: enter(*t, visitor="203.0.113.77")[0] for n, t in tries.items()}
    texts = {n: re.search(r'class="bad">([^<]*)', r.text)[1] for n, r in said.items()}
    expected = {n: "Wrong name or password." for n in tries} | {"main, Ada's password": "Wrong password.",
                "Ada, Bea's code": WRONG_CODE, "Ada, no code": WRONG_CODE}
    again = enter("E2E Ada", word, key)[0].status_code
    twice = admin_login(admin, word, totp(key, used[key]), via_proxy, "E2E Ada")[0].status_code
    check("31 login by name: only own password with own code; 7 wrong mixes 401, an unknown name reads like a wrong password; the same code again 401; password stored as scrypt hash",
          [r.status_code for r in said.values()] == [401] * 7 and texts == expected and (again, twice) == (303, 401)
          and word not in stored[0] and re.fullmatch(r"[0-9a-f]{32}:[0-9a-f]{128}", stored[0]) and stored[1] is None,
          f"{[r.status_code for r in said.values()]}, {texts}, right {again}, again {twice}")

    visit("/commanders", main, {"name": "E2E Dee"})
    visit(f"/commanders/{cid('E2E Dee')}/role", main, {"role": "admin"})
    path_d, _, key_d = link("E2E Dee", main)
    word_d = "Dee-long-password-4"
    dee = visit(path_d, None, {"password": word_d, "repeat": word_d, "code": ""})
    dee = AdminCookie(re.search(r"rs_admin=([^;]+)", dee.headers["Set-Cookie"])[1])
    plain_in, dee2 = enter("E2E Dee", word_d, "")
    wrong_d = enter("E2E Dee", word, "")[0].status_code
    main_no_code = enter("", password, "")[0]
    card = visit("/commanders", main).text
    check("31 set up without a code: in with name and password alone, no code page; the main login is still asked for its code",
          visit("/", dee).status_code == 200 and plain_in.status_code == 303 and visit("/", dee2).status_code == 200
          and wrong_d == 401 and main_no_code.status_code == 401 and 'name="code"' in main_no_code.text
          and "set up, password only" in card and "set up, password and code" in card,
          f"{plain_in.status_code}, wrong {wrong_d}, main without code {main_no_code.status_code}")

    def ask(name, word):
        answer = requests.post(admin + "/login", data={"name": name, "password": word}, headers={**via_proxy, "Sec-Fetch-Site": "same-origin"},
                               timeout=10, allow_redirects=False)
        return re.search(r"rs_admin_code=([^;]+)", answer.headers.get("Set-Cookie", ""))[1]

    def code_for(waiting, code):
        cookie = {"Cookie": f"rs_admin_code={waiting}"} if waiting else {}
        return requests.post(admin + "/login/code", data={"code": code}, headers={**via_proxy, **cookie, "Sec-Fetch-Site": "same-origin"},
                             timeout=10, allow_redirects=False).status_code
    waiting = ask("E2E Ada", word)
    skips = [code_for("", code_of(key)), code_for("made-up", code_of(main_key)), code_for(waiting, code_of(main_key))]
    cli("disable", "E2E Ada", env=first_env)
    skips.append(code_for(waiting, code_of(key)))
    cli_back = visit(f"/commanders/{cid('E2E Ada')}/active", main, {"active": 1}).status_code
    right = code_for(waiting, code_of(key))
    check("31 code page: no password first, a made-up cookie, another login's code, or disabled meanwhile 401; then right 303, once",
          skips == [401] * 4 and cli_back == 303 and right == 303 and code_for(waiting, code_of(key)) == 401, f"{skips}, right {right}")

    def seconds(name):
        start = time.perf_counter()
        enter(name, "wrong-password-9", "", visitor=f"198.51.100.{len(took)}")
        return time.perf_counter() - start
    took = []
    for _ in range(7):
        took.append((seconds("E2E Ada"), seconds("E2E Nobody")))
    known, unknown = (sorted(t)[3] for t in zip(*took))
    check("31 unknown name answered as fast as a known one (median of 7, within 40 %)", 0.6 < unknown / known < 1.67,
          f"known {known * 1000:.0f} ms, unknown {unknown * 1000:.0f} ms")

    shown = {what: {html.unescape(n) for n in re.findall(r'<summary><b>([^<]*)</b>', visit("/commanders" + what, main).text)}
             for what in ("", "?role=admin", "?role=user", "?role=%3Cb%3E")}
    roles = dict(db("SELECT c.name, r.name FROM commander c JOIN role r ON r.id = c.role_id WHERE c.deleted_time IS NULL"))
    by_role = {r: {n for n, role in roles.items() if role == r} for r in ("admin", "user")}
    check("31 filter: all, admins, users; an unknown role shows all",
          shown[""] == set(roles) == shown["?role=%3Cb%3E"] and shown["?role=admin"] == by_role["admin"]
          and shown["?role=user"] == by_role["user"] and by_role["admin"] and by_role["user"], f"{shown}")
    home = visit("/commanders", ada).text
    folder = os.path.join(os.path.dirname(first_env["DEPOSITS_DB"]), "backups")
    copies = sorted(os.listdir(folder))
    denied = [visit(f"/commanders/{cid('E2E Bea')}/{what}", ada, data).status_code for what, data in
              (("active", {"active": 0}), ("delete", {"confirm": "E2E Bea"}), ("role", {"role": "user"}), ("invite", {}), ("key", {}), ("blacklist", {"on": 1}))]
    denied += [visit(f"/commanders/{cid('E2E Cy')}/role", ada, {"role": "admin"}).status_code,
               visit(f"/commanders/{cid('E2E Ada')}/invite", ada, {}).status_code, visit("/backup", ada, {}).status_code]
    allowed = [visit(f"/commanders/{cid('E2E Cy')}/active", ada, {"active": 0}).status_code, visit("/deposits", ada).status_code]
    state = db("SELECT c.name, c.active, r.name FROM commander c JOIN role r ON r.id = c.role_id "
               "WHERE c.name IN ('E2E Bea', 'E2E Cy') ORDER BY c.name")
    check("31 an invited admin: no links, roles, backups, disabling, deleting or keys of admins (403, not offered, nothing changed); commanders and deposits yes",
          denied == [403] * 9 and allowed == [303, 200] and copies and sorted(os.listdir(folder)) == copies and state == [("E2E Bea", 1, "admin"), ("E2E Cy", 0, "user")]
          and "/invite" not in home and "/role" not in home and "/backup" not in home and f"/commanders/{cid('E2E Bea')}/" not in home, f"{denied}, {allowed}, {state}")

    keys_of = dict(db("SELECT name, access_key FROM commander WHERE name IN ('E2E Bea', 'E2E Cy')"))
    cy, shown_bea = f"/commanders/{cid('E2E Cy')}/key", visit(f"/commanders/{cid('E2E Bea')}/key", main, {}).text
    shown_cy, by_link, no_login = visit(cy, ada, {}).text, visit(cy, main), visit(cy, None, {})
    check("31 admin page at its own address: the key page shows no key, a user's nor an admin's; keys unchanged; not by GET, not without a login",
          "/new-key" in shown_cy and "/new-key" in shown_bea and cy in home
          and by_link.status_code == 405 and no_login.status_code == 303
          and not any(k in shown_cy + shown_bea + by_link.text + no_login.text + home for k in keys_of.values())
          and dict(db("SELECT name, access_key FROM commander WHERE name IN ('E2E Bea', 'E2E Cy')")) == keys_of,
          f"GET {by_link.status_code}, no login {no_login.status_code}")

    def send(with_key):
        return requests.post(base + "/submit", json={"access_key": with_key, "deposits": []}, timeout=10)

    visit(f"/commanders/{cid('E2E Cy')}/active", main, {"active": 1})
    old_cy, cy_new = keys_of["E2E Cy"], f"/commanders/{cid('E2E Cy')}/new-key"
    old_token = send(old_cy).json()["upload_token"]
    worked = send(old_token).status_code
    refused = [visit(cy_new, None, {"old": old_cy[:8]}).status_code, visit(cy_new, main).status_code,
               visit(cy_new, ada, {}).status_code,
               visit(f"/commanders/{cid('E2E Bea')}/new-key", ada, {"old": keys_of["E2E Bea"][:8]}).status_code]
    made_up = visit(cy_new, ada, {"old": "0" * 8}).text
    kept = dict(db("SELECT name, access_key FROM commander WHERE name IN ('E2E Bea', 'E2E Cy')")) == keys_of
    made = visit(cy_new, ada, {"old": old_cy[:8]}).text
    again = visit(cy_new, ada, {"old": old_cy[:8]}).text
    cy_key = db("SELECT access_key FROM commander WHERE name = 'E2E Cy'")[0][0]
    key_path = re.search(r"<code>https://spots\.example(/key/[\w-]{43})</code>", made)[1]
    answers = [send(k).status_code for k in (old_cy, old_token, cy_key)]
    check("31 new key: not offered on the card itself; refused without a login, by GET, without or with a wrong start of the old key, for an admin by an invited one",
          "/new-key" in shown_cy and "/new-key" not in home and refused == [303, 405, 422, 403]
          and "replaced already" in made_up and "/key/" not in made_up and kept, f"{refused}")
    check("31 new key: the admin gets a link, not the key; old key and its upload token 401 at once, the new one 200; sent twice: no second one",
          "only E2E Cy should open it. If you open it, it is used up." in made and cy_key not in made + again and cy_key != old_cy and len(cy_key) == 64 and worked == 200
          and answers == [401, 401, 200] and "replaced already" in again, f"{answers}")

    def key_row(change=None):
        if change:
            db(f"UPDATE setting SET value = substr(value, 1, 65) || strftime('%Y-%m-%dT%H:%M:%S', 'now', ?) "
               f"WHERE name = 'key_link_{cid('E2E Cy')}'", change)
        return db("SELECT (julianday(substr(value, 66)) - julianday('now')) * 24, value FROM setting WHERE name = ?", f"key_link_{cid('E2E Cy')}")

    hours, stored = key_row()[0]
    previews = [visit(key_path) for _ in range(3)]
    key_row("-1 second")
    late = [visit(key_path).status_code, visit(key_path, None, {}).status_code]
    key_row("+1 hour")
    visit(f"/commanders/{cid('E2E Cy')}/active", main, {"active": 0})
    late += [visit(key_path).status_code, visit(key_path, None, {}).status_code]
    visit(f"/commanders/{cid('E2E Cy')}/active", main, {"active": 1})
    foreign = requests.post(base + key_path, headers={**via_proxy, "Sec-Fetch-Site": "cross-site"}, timeout=10).status_code
    check("31 key link: 24 h, its token not in the db; opened without a script (chat preview) it stays open and shows no key; too old or commander disabled: 404; from another site: 403",
          23.9 < hours <= 24 and key_path[5:] not in stored and [p.status_code for p in previews] == [200] * 3
          and not any(cy_key in p.text or "E2E Cy" in p.text for p in previews) and late == [404] * 4 and foreign == 403, f"{hours:.2f} h, {late}, {foreign}")
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        opened = list(pool.map(lambda _: visit(key_path, None, {}), range(6)))
    gone = [visit(key_path).status_code, visit(key_path, None, {}).status_code]
    won = [o.text for o in opened if o.status_code == 200]
    check("31 key link: opened 6 times at once: the key once, then 404; no row left",
          len(won) == 1 and f"<code>{cy_key}</code>" in won[0] and sum(cy_key in o.text for o in opened) == 1 and gone == [404, 404] and not key_row(),
          f"{[o.status_code for o in opened]}, {gone}")
    unused = re.search(r"(/key/[\w-]{43})</code>", visit(cy_new, ada, {"old": cy_key[:8]}).text)[1]
    second_key = db("SELECT access_key FROM commander WHERE name = 'E2E Cy'")[0][0]
    newest = re.search(r"(/key/[\w-]{43})</code>", visit(cy_new, ada, {"old": second_key[:8]}).text)[1]
    ends = [visit(unused).status_code, visit(unused, None, {}).status_code, visit(newest).status_code]
    visit(f"/commanders/{cid('E2E Cy')}/delete", main, {"confirm": "E2E Cy"})
    visit("/commanders", main, {"name": "E2E Cy"})
    ends += [visit(newest).status_code, visit(newest, None, {}).status_code]
    third_key = db("SELECT access_key FROM commander WHERE name = 'E2E Cy'")[0][0]
    links += [p[5:] for p in (key_path, unused, newest)]
    check("31 key link: a newer key ends the older link; deleted and added again: the link from before does not open the new key",
          ends == [404, 404, 200, 404, 404], f"{ends}")

    code, _ = cli("disable", "E2E Bea", env=first_env)
    off = [visit("/", bea).status_code, enter("E2E Bea", word_b, key_b)[0].status_code]
    visit(f"/commanders/{cid('E2E Bea')}/active", main, {"active": 1})
    on = [visit("/", bea).status_code, enter("E2E Bea", word_b, key_b)[0].status_code]
    check("31 deposits_cli.py disable: session gone at the next click, login 401; enabled again: old session stays gone, login works",
          code == 0 and off == [303, 401] and on == [303, 303], f"{off}, {on}")

    new_path, _, new_key = link("E2E Ada", main)
    replaced = [visit("/", ada).status_code, enter("E2E Ada", word, key)[0].status_code]
    newer_path, _, newer_key = link("E2E Ada", main)
    old_link = visit(new_path).status_code
    db("UPDATE admin_login SET invite_until = datetime('now', '-1 second') WHERE commander_id = ?", cid("E2E Ada"))
    late = [visit(newer_path).status_code,
            visit(newer_path, None, {"password": word, "repeat": word, "code": totp(newer_key, int(time.time()) // 30)}).status_code]
    db("UPDATE admin_login SET invite_until = datetime('now', '+1 hour') WHERE commander_id = ?", cid("E2E Ada"))
    fresh = visit(newer_path, None, {"password": word, "repeat": word, "code": code_of(newer_key)}).status_code
    check("31 new link: old session and login end, an older link 404; after its time 404; used: old session stays ended",
          replaced == [303, 401] and old_link == 404 and late == [404, 404] and fresh == 303
          and visit("/", ada).status_code == 303 and len({key, new_key, newer_key}) == 3, f"{replaced}, {old_link}, {late}, {fresh}")

    _, ada = enter("E2E Ada", word, newer_key)
    _, bea = enter("E2E Bea", word_b, key_b)
    inside = [visit("/", ada).status_code, visit("/", bea).status_code]
    visit(f"/commanders/{cid('E2E Ada')}/role", main, {"role": "user"})
    visit(f"/commanders/{cid('E2E Bea')}/delete", main, {"confirm": "E2E Bea"})
    outside = [visit("/", ada).status_code, visit("/", bea).status_code]
    visit(f"/commanders/{cid('E2E Dee')}/delete", main, {"confirm": "E2E Dee"})
    outside.append(visit("/", dee).status_code)
    left = db("SELECT count(*) FROM admin_login")[0][0]
    check("31 made user, or deleted: session ends, the login row is gone; the main login stays in",
          inside == [200, 200] and outside == [303] * 3 and left == 0 and visit("/", main).status_code == 200, f"{inside}, {outside}, {left} rows")

    sly = [requests.get(admin + "/", headers={"Host": h}, timeout=5, allow_redirects=False).status_code for h in ("a/login?x=", "a/invite/?x=")]
    check("31 Host header made to look like /login or /invite/: no page without a login", 200 not in sly, sly)
    tunnel = admin_login(admin, password, code_of(main_key))[1]
    visit(f"/commanders/{cid('E2E Ada')}/role", main, {"role": "admin"})
    near = requests.post(f"{admin}/commanders/{cid('E2E Ada')}/invite", auth=tunnel, headers={"Sec-Fetch-Site": "same-origin"}, timeout=5).text
    links.append(re.search(r"/invite/([\w-]+)</code>", near)[1])
    check("31 link made through the SSH tunnel: the page says it works only on this PC", "works only on this PC" in near)
    stop_server(proc)

    said = log_text("invite.log")
    secret = [word, word_b, word_d, key_d, waiting, password, main_key, key, key_b, new_key, newer_key, good, old_cy, cy_key, first_cy, second_key, third_key, old_token, *links]
    check("31 log: who changed what (invited admin by name), links made and used; no password, key, code or link",
          "admin 'E2E Ada': commander 'E2E Cy' disabled" in said and "admin: one-time link for the admin login of 'E2E Ada' made" in said
          and "admin 'E2E Ada': one-time link used from 203.0.113.5" in said and "admin 'E2E Ada': login from 203.0.113.5" in said
          and "admin 'E2E Ada': new access key for commander 'E2E Cy', with a one-time link" in said
          and said.count("access key of commander 'E2E Cy' opened by its one-time link from 203.0.113.5") == 2
          and "Traceback" not in said and not any(s in said for s in secret), [s[:4] for s in secret if s in said])


def migration_checks(first_env, admin_port):
    """33. A database sent by a one-time upload link."""
    admin, password = f"http://127.0.0.1:{admin_port}", "e2e-Move-" + "p7Rw3Nc9Xa"
    home = os.path.join(OUT, "move")
    folder, env = os.path.join(home, "migration"), {**first_env, "ADMIN_PASSWORD": password, "DEPOSITS_DB": os.path.join(home, "ed_deposits.db")}
    for name in ("ADMIN_TOTP", "ADMIN_PROXY"):
        env.pop(name, None)
    os.makedirs(home)
    proc, _ = start_server(EXAMPLE, env, "move.log")
    wait_for(lambda: log_text("move.log").count("admin UI on"), 10)
    _, main = admin_login(admin, password)
    page = {"Sec-Fetch-Site": "same-origin"}

    old = os.path.join(home, "old.db")                     # a 1.5.0-like file: the live schema without 2.0.0's tables
    with contextlib.closing(sqlite3.connect(first_env["DEPOSITS_DB"])) as src, contextlib.closing(sqlite3.connect(old)) as dst:
        src.backup(dst)
        dst.executescript("DROP TABLE admin_session; DROP TABLE admin_login; UPDATE setting SET value='1.5.0' WHERE name='db_version'")
        want = [dst.execute(q).fetchone()[0] for q in
                ("SELECT count(*) FROM commander", "SELECT count(*) FROM deposit WHERE deleted_time IS NULL")]
    good = open(old, "rb").read()
    with_trigger = os.path.join(home, "trigger.db")
    shutil.copy(old, with_trigger)
    with contextlib.closing(sqlite3.connect(with_trigger)) as conn:
        # Named as a table made after it: a check by name finds only the table.
        conn.executescript("CREATE TRIGGER zz AFTER UPDATE ON deposit BEGIN DELETE FROM commander; END; CREATE TABLE zz (a)")
    other = os.path.join(home, "other.db")
    with contextlib.closing(sqlite3.connect(other)) as conn:
        conn.executescript("CREATE TABLE note (text)")

    def new_link():
        made = requests.post(admin + "/migration", auth=main, headers=page, timeout=10).text
        return re.search(r"/migrate/[\w-]{43}", made)[0]

    def send(path, data, headers=None):
        return requests.post(admin + path, files={"file": ("../../evil.db", data)}, headers=headers, timeout=60)

    def stored():
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    start = requests.get(admin + "/", auth=main, timeout=5).text
    stranger = requests.post(admin + "/migration", headers=page, timeout=5, allow_redirects=False).status_code
    older, link = new_link(), new_link()
    open_page = requests.get(admin + link, timeout=5)
    check("33 button on the control room; link needs the login; its page opens without one; a newer link ends the older",
          'action="/migration"' in start and stranger == 303 and open_page.status_code == 200 and 'type="file"' in open_page.text
          and requests.get(admin + older, timeout=5).status_code == 404, f"{stranger}, {open_page.status_code}")

    big = b"x" * (200 * 1024)
    bogus = [send("/migrate/" + "A" * 43, big, page).status_code, send(older, big, page).status_code, send(link + "x", big).status_code]
    with socket.create_connection(("127.0.0.1", admin_port), timeout=5) as raw:
        raw.sendall(f"POST {link} HTTP/1.1\r\nHost: a\r\nContent-Type: multipart/form-data; boundary=b\r\n"
                    f"Content-Length: {51 * 1024 * 1024}\r\n\r\n".encode())
        too_big = raw.recv(64).split()[1]
    check("33 a made-up or older link reads no large body (413); over 50 MB 413 also on the valid one",
          bogus == [413] * 3 and too_big == b"413" and stored() == [], f"{bogus}, {too_big}")

    wrong = {"text": b"hello", "empty": b"", "other": open(other, "rb").read(), "trigger": open(with_trigger, "rb").read(),
             "cut": good[:len(good) // 2]}
    answers = {what: send(link, data, page) for what, data in wrong.items()}
    none = requests.post(admin + link, data={"a": "b"}, headers=page, timeout=5).status_code
    check("33 no database, another one, one with a trigger, a cut one, no file: 400 with what to do, nothing kept, link still open",
          all(a.status_code == 400 and "ed_deposits.db" in a.text for a in answers.values()) and none == 400 and stored() == []
          and requests.get(admin + link, timeout=5).status_code == 200, f"{ {k: a.status_code for k, a in answers.items()} }, {none}, {stored()}")

    with socket.create_connection(("127.0.0.1", admin_port), timeout=5) as raw:         # one that never finishes
        raw.sendall(f"POST {link} HTTP/1.1\r\nHost: a\r\nContent-Type: multipart/form-data; boundary=b\r\n"
                    f"Content-Length: {1024 * 1024}\r\n\r\n--b".encode())
        time.sleep(1)
        second = send(link, good).status_code
        others = requests.get(admin + "/login", timeout=5).status_code
    freed = wait_for(lambda: send(link, b"hello").status_code == 400, 10)
    check("33 an upload that hangs: a second one 409, the rest of the page works; its end frees the place",
          second == 409 and others == 200 and freed and stored() == [], f"{second}, {others}, {stored()}")

    live_before = open(env["DEPOSITS_DB"], "rb").read()
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        codes = sorted(a.status_code for a in pool.map(lambda _: send(link, good), range(4)))    # as curl: no Origin
    files = stored()
    same = len(files) == 1 and open(os.path.join(folder, files[0]), "rb").read() == good
    start = requests.get(admin + "/", auth=main, timeout=5).text
    with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn:
        live = conn.execute("SELECT count(*) FROM commander").fetchone()[0]
    said = log_text("move.log")
    check("33 sent 4 times at once: one is kept, byte for byte, under the server's own name; the link is used up; listed for the main login",
          codes.count(200) == 1 and all(c in (200, 404, 409, 413) for c in codes) and same and re.fullmatch(r"upload-[\d-]+\.db", files[0])
          and requests.get(admin + link, timeout=5).status_code == 404 and files[0] in start
          and not os.path.exists(os.path.join(home, "evil.db")), f"{codes}, {files}")
    check("33 the running database is not replaced; counts in the log, the link not",
          live == 0 and live_before and f"received from 127.0.0.1: {want[0]} commanders, {want[1]} deposits" in said
          and link.split("/")[-1] not in said and older.split("/")[-1] not in said, f"{live} commanders live, sent {want}")

    link = new_link()
    with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn, conn:
        conn.execute("UPDATE setting SET value = substr(value, 1, 65) || '2026-01-01T00:00:00' WHERE name = 'migration_link'")
    late = [requests.get(admin + link, timeout=5).status_code, send(link, good, page).status_code]
    check("33 link older than 24 h (time moved in the db): 404, file refused", late[0] == 404 and late[1] in (404, 413) and stored() == files, f"{late}")
    stop_server(proc)

    moved = {**env, "DEPOSITS_DB": os.path.join(folder, files[0]), "PORT": str(free_port())}
    code, text = cli("upgrade", env=moved)
    check("33 the file received can be upgraded", code == 0 and "1.5.0 -> 2.2.0" in text, text.strip()[-200:])


def download_checks(first_env, admin_port):
    """35. Deleted deposits in the download; the key page with the admin page on 127.0.0.1. Own db, 7 per page."""
    admin, password = f"http://127.0.0.1:{admin_port}", "e2e-Down-" + "q7Lw3Nc9Xs"
    env = {**first_env, "ADMIN_PASSWORD": password, "DEPOSITS_DB": os.path.join(OUT, "download", "ed_deposits.db"), "PAGE": "7"}
    for name in ("ADMIN_TOTP", "ADMIN_PROXY"):
        env.pop(name, None)
    os.makedirs(os.path.dirname(env["DEPOSITS_DB"]))
    proc, base = start_server(EXAMPLE, env, "download.log")
    wait_for(lambda: log_text("download.log").count("admin UI on"), 10)
    key = re.search(r"[0-9a-f]{64}", cli("add", "Ada", env=env)[1])[0]
    mark = {"depleted": True, "depleted_at": f"{datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3):%Y-%m-%dT%H:%M:%SZ}"}
    requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [
        entry(f"D {n}", float(n), 5.0, **(mark if n in (2, 3, 9) else {})) for n in range(1, 21)]})

    def delete(*which, rev=None):
        with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn, conn:
            for n in which:
                conn.execute("UPDATE deposit SET deleted_time = '2026-12-14 22:00:00.000000', rev = coalesce(?, rev) WHERE latitude = ?", (rev, n))

    def page(after, features=("deleted",)):
        return requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [], "after": after, "features": list(features)}).json()

    def pages(after, between=None, **kind):
        got = []
        while True:
            answer = page(after, **kind)
            got += answer["deposits"]
            if not answer["more"]:
                return {int(d["latitude"]): d for d in got}
            after = answer["rev"]
            if between:
                between = between()
    delete(2, 9, 17)
    live = set(range(1, 21)) - {2, 9, 17}
    full = pages(0)
    check("35 full download, 3 pages: no deleted deposit on any of them; a live one keeps its Depleted mark",
          set(full) == live and not any("deleted" in d for d in full.values()) and full[3]["depleted"] is True, sorted(full))
    delta = pages(1)
    gone = [delta.get(n, {}) for n in (2, 9, 17)]
    check("35 later download: the deleted ones with deleted true and without their Depleted mark (it would land on the kept duplicate)",
          set(delta) == set(range(2, 21)) and all(d.get("deleted") is True and d["depleted"] is False and d["depleted_at"] is None
                                                  and d["depleted_by"] is None for d in gone) and delta[3]["depleted"] is True,
          [(d.get("deleted"), d.get("depleted"), d.get("depleted_at")) for d in gone])
    during = pages(0, between=lambda: delete(12, rev=21))
    check("35 deleted while a full download runs: that one is listed, those from before are not; plugin without the feature gets none",
          set(during) - {12} == live - {12} and during[12].get("deleted") is True and set(pages(1, features=())) == live - {1, 12}, sorted(during))
    second = {}
    def other_pc():
        second.update(pages(1))
    pages(0, between=other_pc)
    page(0)                                                  # a full download given up after its first page
    check("35 second PC of the same commander, while the first runs a full download or gave one up: gets every deleted one",
          all({2, 9, 12, 17} <= {n for n, d in got.items() if d.get("deleted")} for got in (second, pages(1))), sorted(second))
    check("35 after above the highest rev (db replaced): a full download", not any("deleted" in d for d in pages(999).values()))

    _, auth = admin_login(admin, password)
    origin = {"Sec-Fetch-Site": "same-origin"}
    def press(path, **data):
        return requests.post(admin + path, data=data, auth=auth, headers=origin, timeout=10).text
    added = re.search(r"<code>([0-9a-f]{64})</code>", press("/commanders", name="Bob", rights="full"))[1]
    with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn:
        bob = conn.execute("SELECT id FROM commander WHERE name = 'Bob'").fetchone()[0]
    again = press(f"/commanders/{bob}/key")
    other = re.search(r"<code>([0-9a-f]{64})</code>", press(f"/commanders/{bob}/new-key", old=added[:8]))[1]
    works = [requests.post(base + "/submit", timeout=10, json={"access_key": k, "deposits": []}).status_code for k in (added, other)]
    home = requests.get(admin + "/commanders", auth=auth, timeout=10).text
    check("35 without TEAM_URL (no address for a link): add and new key give the key itself, no link, no badge; the question before a new key shows none",
          added not in again and "<code>" not in again and "Replace the key" in again and 'class="badge' not in home and works == [401, 200] and "/key/" not in again and "LINK" not in home
          and "Add and show key" in home and other not in home, works)
    stop_server(proc)


def blacklist_checks(first_env, admin_port):
    """36. Systems on the blacklist: in no download, for admins only. Own db, 4 per page."""
    admin, password = f"http://127.0.0.1:{admin_port}", "e2e-Black-" + "t8Rw2Vn6Jc"
    env = {**first_env, "ADMIN_PASSWORD": password, "DEPOSITS_DB": os.path.join(OUT, "blacklist", "ed_deposits.db"), "PAGE": "4"}
    for name in ("ADMIN_TOTP", "ADMIN_PROXY"):
        env.pop(name, None)
    os.makedirs(os.path.dirname(env["DEPOSITS_DB"]))
    proc, base = start_server(EXAMPLE, env, "blacklist.log")
    wait_for(lambda: log_text("blacklist.log").count("admin UI on"), 10)
    ada, bob = (re.search(r"[0-9a-f]{64}", cli("add", name, env=env)[1])[0] for name in ("Ada", "Bob"))
    core, other = 10477373803, 2 ** 53 + 1                     # the second one is not exact as a float

    def send(key, *spots, **more):
        answer = requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": list(spots), **more})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def spot(n, system, **over):
        return {**entry(f"{system} {n}", float(n), 5.0, system=system), **over}

    def pages(key, after=0, features=("deleted",)):
        """(latitudes sent, whole text, rev at the end) of all pages."""
        got, text = [], ""
        for _ in range(50):
            answer = send(key, after=after, features=list(features))
            got += answer["deposits"]
            text += json.dumps(answer)
            after = answer["rev"]
            if not answer["more"]:
                return sorted(int(d["latitude"]) for d in got), text, after
        raise AssertionError("more pages without an end")

    _, auth = admin_login(admin, password)

    def press(path, login=auth, site="same-origin", **data):
        return requests.post(admin + path, data=data, auth=login, headers={"Sec-Fetch-Site": site}, timeout=10, allow_redirects=False)

    def db(sql, *values):
        with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn, conn:
            return conn.execute(sql, values).fetchall()

    def remove(name=None, address=None):
        return press(f"/blacklist/{db('SELECT id FROM blacklist WHERE name IS ? AND address IS ?', name, address)[0][0]}/remove")

    # Pages of 4: the first two hold only Core spots.
    send(ada, *[spot(n, "Core", system_address=core) for n in range(1, 9)], spot(9, "Core B"), spot(10, "Farm", system_address=other),
         spot(11, "Farm"), spot(12, "Open"), spot(13, "Core", body="Core old", system_address=None))
    everything, _, seen = pages(bob)
    added = press("/blacklist", name="  cORE ")
    full = {who: pages(key) for who, key in (("Ada", ada), ("Bob", bob))}
    check("36 on the list by name, other case: in nobody's full download, not the uploader's either; a page of only hidden ones ends nothing; 'Core B' stays",
          everything == list(range(1, 14)) and added.status_code == 303 and all(got[0] == [9, 10, 11, 12] for got in full.values())
          and '"Core"' not in full["Bob"][1], {who: got[0] for who, got in full.items()})
    late = send(ada, spot(14, "Core", system_address=core), spot(15, "Open"))
    db("UPDATE deposit SET deleted_time = '2026-12-14 22:00:00.000000', rev = (SELECT max(rev) + 1 FROM deposit) WHERE latitude = 3")
    marked = send(bob, spot(1, "Core", system_address=core, depleted=True, depleted_at=None))
    delta, text, seen = pages(bob, seen)
    check("36 new, changed and deleted spots there: stored, the plugin gets its normal answer, none in the next download, not as deleted either",
          late["new"] == 2 and marked["changed"] == 1 and delta == [15] and '"Core"' not in text
          and db("SELECT count(*) FROM deposit d JOIN system s ON s.id = d.system_id WHERE s.name = 'Core'")[0][0] == 10, f"{late['new']} new, {marked['changed']} changed, {delta}")

    press("/blacklist", address=str(other))
    by_address = pages(bob)[0]
    page = requests.get(admin + "/blacklist", auth=auth, timeout=10).text
    check("36 by address only: also the same system sent without an address; the page names the system and counts what is hidden",
          by_address == [9, 12, 15] and f'<span class="dim">Farm</span></td><td class="mono">{other}</td>' in page
          and ">2 deposits</a>" in page and ">9 deposits</a>" in page, by_address)
    deposits_page = requests.get(admin + "/deposits", auth=auth, timeout=10).text
    badges = {name: "BLACKLISTED" in line for name, line in re.findall(r"<summary><b>(.*?)</b>(.*?)</summary>", deposits_page)}
    check("36 Deposits page: admins see the spots, the system says BLACKLISTED", badges == {"Core": True, "Core B": False, "Farm": True, "Open": False}, badges)

    press("/blacklist", name="Core", address=str(core))
    remove("cORE")
    still = pages(bob, seen)[0]
    remove("Core", core)
    back, text, _ = pages(bob, seen)
    revs = db("SELECT count(*), count(DISTINCT rev) FROM deposit")[0]
    check("36 removed: nothing while another entry still hides it; then every spot of it comes with the next download, the deleted one as deleted",
          still == [] and back == [1, 2, 3, 4, 5, 6, 7, 8, 13, 14] and text.count('"deleted": true') == 1 and revs[0] == revs[1], f"{still}, {back}, {revs}")

    before = db("SELECT count(*) FROM blacklist")
    refused = {what: press("/blacklist", **data) for what, data in {
        "empty": {}, "spaces": {"name": "  ", "address": " "}, "long": {"name": "x" * 65}, "control": {"name": "a\u202eb"},
        "word": {"address": "12a"}, "minus": {"address": "-5"}, "big": {"address": str(2 ** 63)}, "arabic digits": {"address": "\u0661\u0662"},
        "twice": {"address": str(other)}}.items()}
    strangers = [press("/blacklist", login=None, name="Nobody").headers.get("Location"), press("/blacklist", site="cross-site", name="Nobody").status_code,
                 requests.get(admin + "/blacklist", timeout=10, allow_redirects=False).headers.get("Location")]
    check("36 refused: nothing entered, names and addresses that are none, the same entry twice; without a login, from another site",
          all(r.status_code == 200 and 'class="bad"' in r.text for r in refused.values()) and strangers == ["/login", 403, "/login"]
          and db("SELECT count(*) FROM blacklist") == before, {w: r.status_code for w, r in refused.items()} | {"strangers": strangers})
    press("/blacklist", name="<b>Sol</b>")
    page = requests.get(admin + "/blacklist", auth=auth, timeout=10).text
    check("36 a name is shown as text; no deposit there yet is said", "&lt;b&gt;Sol" in page and "<b>Sol" not in page and "none yet" in page)

    # Blacklist-System (2.2.0): Cleo gets those systems, too. On the list: Farm (10, 11) by address, Core B (9) by name.
    press("/blacklist", name="core b")
    cleo = re.search(r"[0-9a-f]{64}", cli("add", "Cleo", env=env)[1])[0]
    def cid(name):
        return db("SELECT id FROM commander WHERE name = ?", name)[0][0]
    def tick(on, name="Cleo", **kind):
        return press(f"/commanders/{cid(name)}/blacklist", **({"on": 1} if on else {}), **kind)
    def box(name):
        """Whether the box of `name` on the commanders page is ticked."""
        home = requests.get(admin + "/commanders", auth=auth, timeout=10).text
        return " checked" in re.search(f'aria-label="Blacklisted systems for {name}"([^>]*)>', home)[1]
    full, _, seen = pages(cleo)
    ticked = tick(True)
    got, boxes = {who: pages(key, seen)[0] for who, key in (("Cleo", cleo), ("Bob", bob), ("Ada", ada))}, [box("Cleo"), box("Bob")]
    check("36 Blacklist-System ticked: a plugin past those revs gets the hidden spots with its next download, nobody else; only that box ticked",
          not {9, 10, 11} & set(full) and ticked.status_code == 303 and got == {"Cleo": [9, 10, 11], "Bob": [], "Ada": []} and boxes == [True, False], f"{got}, {boxes}")
    top = db("SELECT max(rev) FROM deposit")
    tick(True)
    same = db("SELECT max(rev) FROM deposit") == top
    seen = pages(cleo, seen)[2]
    send(ada, spot(16, "Farm", system_address=other), spot(17, "Open"))
    send(cleo, spot(19, "Farm", system_address=other))
    db("UPDATE deposit SET deleted_time = '2026-12-14 22:00:00.000000', rev = (SELECT max(rev) + 1 FROM deposit) WHERE latitude = 11")
    later, text, _ = pages(cleo, seen)
    check("36 ticked: new ones there come, their own too, a deleted one as deleted; a full download has them; ticked twice raises no rev",
          same and later == [11, 16, 17, 19] and text.count('"deleted": true') == 1 and {9, 10, 16, 19} <= set(pages(cleo)[0])
          and not {9, 10, 16, 19} & set(pages(bob)[0]), f"{later}, {same}")
    tick(False)
    seen = pages(cleo)[2]
    send(ada, spot(18, "Farm", system_address=other))
    off = [pages(cleo, seen)[0], sorted({9, 10, 16, 18, 19} & set(pages(cleo)[0])), box("Cleo")]
    tick(True)
    press(f"/commanders/{cid('Cleo')}/delete", confirm="Cleo")
    gone = tick(True).status_code
    press("/commanders", name="Cleo", rights="full")
    back = db("SELECT gets_blacklisted, added_time > datetime('now', '-1 minute') FROM commander WHERE name = 'Cleo'")
    wrong = [tick(True, login=None).headers.get("Location"), tick(True, site="cross-site").status_code, press("/commanders/999/blacklist", on=1).status_code]
    check("36 ticked off: none any more; deleted 404, added again: not ticked, added now; without a login, from another site, unknown: refused",
          off == [[], [], False] and gone == 404 and back == [(0, 1)] and wrong == ["/login", 403, 404] and not box("Cleo"), f"{off}, {gone}, {back}, {wrong}")
    db("UPDATE commander SET added_time = NULL WHERE name = 'Bob'")
    home = requests.get(admin + "/commanders", auth=auth, timeout=10).text
    dates = {n: re.search(f"<b>{n}</b>" + r'.*?<td class="mono">([^<]*)</td>', home)[1] for n in ("Ada", "Bob")}
    since = db("SELECT date(added_time) FROM commander WHERE name = 'Ada'")[0][0]
    check("36 column Added: the date, '-' for a commander from before 2.2.0", dates == {"Ada": since, "Bob": "-"} and since, dates)

    stop_server(proc)
    proc, base = start_server(EXAMPLE, env, "blacklist2.log")
    log = log_text("blacklist.log")
    check("36 the list outlives a restart; the log names each change", set(pages(bob)[0]).isdisjoint({10, 11})
          and "blacklist: 'cORE', address None added" in log and "removed, 10 deposits shared again" in log
          and "commander 'Cleo' blacklisted systems on, 3 deposits" in log and "commander 'Cleo' blacklisted systems off" in log and "Traceback" not in log)
    stop_server(proc)


def deposits_filter_checks(first_env, admin_port):
    """34. Filters of the Deposits page, on a db of their own."""
    admin, password = f"http://127.0.0.1:{admin_port}", "e2e-Filter-" + "r5Hd8Vb2Ke"
    env = {**first_env, "ADMIN_PASSWORD": password, "DEPOSITS_DB": os.path.join(OUT, "filter", "ed_deposits.db")}
    for name in ("ADMIN_TOTP", "ADMIN_PROXY"):
        env.pop(name, None)
    os.makedirs(os.path.dirname(env["DEPOSITS_DB"]))
    proc, base = start_server(EXAMPLE, env, "filter.log")
    wait_for(lambda: log_text("filter.log").count("admin UI on"), 10)
    key = re.search(r"[0-9a-f]{64}", cli("add", "Ada", env=env)[1])[0]
    now = datetime.datetime.now(datetime.timezone.utc)

    def day(days):
        return f"{now - datetime.timedelta(days=days):%Y-%m-%d}"

    def spot(n, system, marked=None, **over):
        mark = {} if marked is None else {"depleted": True, "depleted_at": day(marked) + "T00:00:00Z"}
        return entry(over.pop("body", f"{system} {n}"), float(n), 5.0, system=system, marked_at=day(30) + "T12:00:00Z", **{**mark, **over})

    # F1 active, F2 marked 10 d ago, F3 marked 20 d ago, F4 marked without a time (bookmark 30 d old),
    # F5 marked and deleted; all uploaded 5 d ago except F6, active, today.
    requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [
        spot(1, "Aramo"), spot(2, "Aramo", 10), spot(3, "Eme", 20), spot(4, "Eme", 1), spot(5, "Eme", 1), spot(6, "Eme")]})
    with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn, conn:
        conn.execute("UPDATE deposit SET uploaded_time = ? WHERE latitude < 6", (day(5) + " 00:00:00.000000",))
        conn.execute("UPDATE deposit SET depleted_time = NULL WHERE latitude = 4")
        conn.execute("UPDATE deposit SET deleted_time = ? WHERE latitude = 5", (day(0) + " 00:00:00.000000",))
    _, auth = admin_login(admin, password)

    def found(**params):
        page = requests.get(admin + "/deposits", params=params, auth=auth, timeout=10)
        assert page.status_code == 200, (params, page.status_code)
        return sorted(int(n) for n in re.findall(r"<td>(?:Aramo|Eme) (\d)</td>", page.text)), page.text

    everything, plain = found()
    got = {what: found(**params)[0] for what, params in {
        "depleted": {"state": "depleted"}, "active": {"state": "active"}, "made up": {"state": "<b>"},
        "deleted": {"state": "deleted"}, "deleted from today": {"state": "deleted", "since": day(0)},
        "deleted from tomorrow": {"state": "deleted", "since": day(-1)}, "Aramo depleted": {"q": "aramo", "state": "depleted"},
        "depleted from day 10": {"state": "depleted", "since": day(10)}, "depleted from day 9": {"state": "depleted", "since": day(9)},
        "depleted from day 30": {"state": "depleted", "since": day(30)}, "uploaded from day 5": {"since": day(5)},
        "uploaded from day 4": {"since": day(4)}, "active from day 4": {"state": "active", "since": day(4)},
        "no date": {"since": "31.12.2026"}}.items()}
    want = {"depleted": [2, 3, 4], "active": [1, 6], "made up": [1, 2, 3, 4, 5, 6], "deleted": [5], "deleted from today": [5],
            "deleted from tomorrow": [], "Aramo depleted": [2],
            "depleted from day 10": [2], "depleted from day 9": [], "depleted from day 30": [2, 3, 4],
            "uploaded from day 5": [1, 2, 3, 4, 5, 6], "uploaded from day 4": [6], "active from day 4": [6], "no date": [1, 2, 3, 4, 5, 6]}
    check("34 Deposits page: all, active, depleted, deleted, with a system name and with a date (that day included)",
          everything == [1, 2, 3, 4, 5, 6] and got == want, {k: (v, want[k]) for k, v in got.items() if v != want[k]} or f"{len(got)} filters")
    _, page = found(commander="Ada", state="depleted", since=day(25))
    _, whole = found(commander="Ada")
    check("34 column Depleted with the day of the mark; the choice stays in the form and in the way back of a delete; 'Delete all' only beside the unfiltered list",
          "<th>Depleted</th>" in plain and f"<span class=warn>{day(10)}</span>" in plain and "<span class=warn>yes</span>" in plain
          and '<option value="depleted" selected>' in page and f'type="date" value="{day(25)}"' in page
          and f'commander=Ada&amp;state=depleted&amp;since={day(25)}&amp;medal="' in page
          and "/delete-deposits" in whole and "/delete-deposits" not in page)

    # (number, rigs, location, depleted, deleted) on one body; latitude 1 degree apart.
    medals = [(1, 4, 1, 0, 0), (2, 6, 1, 1, 0), (3, 5, 2, 0, 0), (4, 7, 2, 0, 1), (5, 7, 3, 0, 0), (6, 3, 4, 0, 0)]
    requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [
        spot(n, "Medal", 1 if depleted else None, body="Medal body", latitude=20.0 + n, rigs=rigs, location=location, material="Ruby")
        for n, rigs, location, depleted, _ in medals] + [spot(9, "Plain", rigs=3)]})
    with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn, conn:
        conn.execute("UPDATE deposit SET deleted_time = ? WHERE latitude = 24", (day(0) + " 00:00:00.000000",))

    def medal_page(**params):
        """(system line's medal, [(location's colour, location, rigs, own medal)])"""
        text = requests.get(admin + "/deposits", params={"q": "Medal body", **params}, auth=auth, timeout=10).text
        line = re.search(r'<summary><b>Medal</b>(?:<span class="medal (\w+)" title="\d+ rigs">(\d)</span>)?', text)
        return line and line.groups(), sorted(re.findall(
            r'<b class="(\w*)">(\d)</b></td><td class="mono">(?:<span class="medal (\w+)" title="\d rigs">)?(\d)', text))

    line, found_rows = medal_page()
    check("34 medals: system and location of their best spot neither depleted nor deleted; own one on each such spot; 3 rigs none, 7 sent stored 6 (2.1.3), gold",
          line == ("gold", "6") and found_rows == sorted([("bronze", "1", "bronze", "4"), ("bronze", "1", "", "6"), ("silver", "2", "silver", "5"),
                                                          ("silver", "2", "", "6"), ("gold", "3", "gold", "6"), ("", "4", "", "3")])
          and "medal" not in re.search(r"<summary><b>Plain</b>.*?</summary>", found()[1])[0], f"{line}, {found_rows}")
    narrow = [medal_page(medal="bronze"), medal_page(state="deleted"), medal_page(since=day(-1))]
    check("34 medals do not follow the filter: bronze only, deleted only: the system stays gold, location 2 silver",
          narrow == [(("gold", "6"), [("bronze", "1", "bronze", "4")]), (("gold", "6"), [("silver", "2", "", "6")]), (None, [])], narrow)
    check("34 column Lat, Lon with 4 decimals", "<th>Lat, Lon</th>" in plain and '<td class="mono">1.0000, 5.0000</td>' in plain)
    by_medal = {m: sorted(r[3] for r in medal_page(medal=m)[1]) for m in ("gold", "silver", "bronze", "tin")}
    by_medal["gold active"] = sorted(r[3] for r in medal_page(medal="gold", state="active")[1])
    check("34 filter gold, silver, bronze; with the state; another word: all",
          by_medal == {"gold": ["6", "6", "6"], "silver": ["5"], "bronze": ["4"], "tin": ["3", "4", "5", "6", "6", "6"], "gold active": ["6"]}, by_medal)
    # 2,000,000 m radius: 1 degree of latitude = 34,906.585 m.
    made = {m: requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [
        spot(50, f"Near {m}"), {**spot(50, f"Near {m}"), "latitude": 50.0 + m / 34906.585}]}).json()["new"] for m in (119, 121)}
    east = {m: requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [
        spot(60, f"East {m}"), {**spot(60, f"East {m}"), "longitude": 5.0 + m / 34906.585 / math.cos(math.radians(60))}]}).json()["new"]
        for m in (119, 121)}
    other = requests.post(base + "/submit", timeout=10, json={"access_key": key, "deposits": [
        spot(70, "Same place"), {**spot(70, "Same place"), "material": "Ruby"}, {**spot(70, "Same place"), "body": "Same place b"}]}).json()["new"]
    check("34 same spot: 119 m apart one row, 121 m two, north and east; another material or body at the same place: its own row",
          made == east == {119: 1, 121: 2} and other == 3, f"{made}, {east}, {other}")
    from rs_core import medal, palette
    style = requests.get(admin + "/login", timeout=10).text
    theirs = {name: getattr(palette, name.upper()) for name in ("bronze", "silver", "gold")}
    check("34 medals and colours are those of the installed plugin",
          [medal.colour(n) for n in range(3, 8)] == [None, theirs["bronze"], theirs["silver"], theirs["gold"], theirs["gold"]]
          and all(f".medal.{name} {{ background: {colour}; }}" in style for name, colour in theirs.items()), theirs)
    stop_server(proc)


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
        return metres(radius, a_lat, a_lon, b_lat, b_lon) <= 120.0
    return (round(a_lat, 4), round(a_lon, 4)) == (round(b_lat, 4), round(b_lon, 4))


def row_of(bookmark, table):
    """The server rows a bookmark maps to: same body + material within 120 m."""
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


def day(text):
    """A 2026-12 date of these checks moved by the days since 2026-12-15: a Depleted mark of 40 d is taken off."""
    moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    moved = moment + (datetime.date.today() - datetime.date(2026, 12, 15))
    return moved.isoformat().replace("+00:00", "Z")


def return_checks(first_env):
    """32. Depleted marks 40 d old, on a db of their own."""
    env = {**first_env, "DEPOSITS_DB": os.path.join(OUT, "returns", "ed_deposits.db")}
    env.pop("ADMIN_PASSWORD", None)
    os.makedirs(os.path.dirname(env["DEPOSITS_DB"]))
    now = datetime.datetime.now(datetime.timezone.utc)

    def ago(days):
        return (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def db(sql, *values):
        with contextlib.closing(sqlite3.connect(env["DEPOSITS_DB"])) as conn, conn:
            return conn.execute(sql, values).fetchall()

    proc, base = start_server(EXAMPLE, env, "returns.log")     # makes the db
    keys = {name: re.search(r"[0-9a-f]{64}", cli("add", name, env=env)[1])[0] for name in ("Ada", "Bea")}

    def send(name, *entries, after=None):
        more = {} if after is None else {"after": after, "features": ["deleted"]}
        return requests.post(base + "/submit", json={"access_key": keys[name], "deposits": list(entries), **more},
                             timeout=10).json()

    def team(after=0):
        return {d["body"]: d for d in send("Ada", after=after)["deposits"]}

    def spot(n, days=None, **over):
        mark = {} if days is None else {"depleted": True, "depleted_at": ago(days), "amount": "Depleted"}
        return entry(f"E2E R{n}", float(n), 5.0, **{"marked_at": ago(60), **mark, **over})

    send("Ada", spot(1), spot(2, 41), spot(3), spot(4), spot(5), spot(6))
    send("Bea", spot(1, 39.9), spot(3, 10), spot(4, 10), spot(5, 10))
    got = team()
    check("32 mark 39.9 d old: depleted, by Bea; 41 d old: stored active, amount not 'Depleted'",
          got["E2E R1"]["depleted"] and got["E2E R1"]["depleted_by"] == "Bea"
          and not got["E2E R2"]["depleted"] and got["E2E R2"]["depleted_at"] is None and got["E2E R2"]["amount"] is None,
          f"{got['E2E R1']['depleted_at']}, {got['E2E R2']}")

    stop_server(proc)                                          # R3-R5: 40 d pass
    old = (now - datetime.timedelta(days=40, hours=1)).strftime("%Y-%m-%d %H:%M:%S.000000")
    where = "WHERE body_id = (SELECT id FROM body WHERE name = ?)"
    db(f"UPDATE deposit SET depleted_time = ? {where}", old, "E2E R3")
    db(f"UPDATE deposit SET depleted_time = NULL {where}", "E2E R4")
    db(f"UPDATE deposit SET depleted_time = ?, deleted_time = ? {where}", old, old, "E2E R5")
    top = db("SELECT max(rev) FROM deposit")[0][0]
    before = db(f"SELECT * FROM deposit {where}", "E2E R5")
    proc, base = start_server(EXAMPLE, env, "returns.log")
    wait_for(lambda: "2 deposits depleted 40 d ago or more: active again" in log_text("returns.log"), 10)
    got = team(after=top)
    check("32 server start after 40 d: R3 and R4 (no time: its marked_at) active, downloaded by the team with a rev each; R1 not",
          set(got) == {"E2E R3", "E2E R4"} and len({d["rev"] for d in got.values()}) == 2
          and all((d["depleted"], d["depleted_at"], d["depleted_by"], d["mined_again_at"], d["amount"])
                  == (False, None, None, None, None) for d in got.values()) and team()["E2E R1"]["depleted"], f"{got}")
    check("32 a deleted one is left alone", db(f"SELECT * FROM deposit {where}", "E2E R5") == before)

    top = db("SELECT max(rev) FROM deposit")[0][0]
    answers = [send("Bea", spot(3, 40.05)), send("Bea", spot(3, None)), send("Ada", spot(3, 45))]
    states = [(a.get("new"), a.get("changed")) for a in answers]
    amount = db(f"SELECT amount_id FROM deposit {where}", "E2E R3")[0][0]
    check("32 the old mark sent again, by two commanders: stays active",
          not team()["E2E R3"]["depleted"] and all(new == 0 for new, _ in states), f"{states}, amount {amount}")
    send("Bea", spot(3, 0.01))
    new = team()["E2E R3"]
    check("32 a new mark after that: depleted again, by Bea", new["depleted"] and new["depleted_by"] == "Bea", f"{new}")

    top = db("SELECT max(rev) FROM deposit")[0][0]
    stop_server(proc)
    proc, base = start_server(EXAMPLE, env, "returns.log")
    time.sleep(1.5)
    check("32 next start: nothing to take off, no new rev", db("SELECT max(rev) FROM deposit")[0][0] == top
          and "Traceback" not in log_text("returns.log"))
    stop_server(proc)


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
        logins = conn.execute("SELECT count(*) FROM admin_login").fetchone()[0]
    check("2 upgrade: commanders get role user, empty table admin_login, db_version 2.2.0",
          roles == {"user"} and logins == 0 and version == [("2.2.0",)], f"{roles} {version}")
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
    check("3b upgrade: exit 0, one same-named system split off, one body split off, db_version 1.4 -> 2.2.0",
          code == 0 and "1 same-named systems split off" in said and "1 split off per system" in said
          and "db_version: before 1.5.0 -> 2.2.0" in said, said.strip().replace("\n", " | ")[-400:])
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
    check("3b db_version 2.2.0 stored; a second upgrade: exit 0, no schema step, rows and systems unchanged",
          version == [("2.2.0",)] and again_code == 0 and "Rebuilt" not in again and "Moved" not in again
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
    # Plugin 8.2.2: a teammate's bookmark only when mined again or marked depleted by this commander.
    marks = [b for b in rs_api.bookmarks()
             if not b["team"] or b["mined_again_at"] or (b["depleted"] and not b["depleted_by"])]
    before = len(rows(db))
    status = plugin_upload(url, keys["Alice"])
    table = [r for r in rows(db) if r["spotter"] != "Jack Sparrow"]
    check("6 Alice: plugin status", status.startswith(f"{len(marks)} bookmarks uploaded"), status)
    unmatched = [m["id"] for m in marks if not row_of(m, table)]
    check("6 every uploaded bookmark has a row on its body + material within 120 m", not unmatched,
          f"{len(marks)} bookmarks, {len(table)} rows, unmatched ids {unmatched[:10]}")
    close = [(a["id"], b["id"]) for i, a in enumerate(table) for b in table[i + 1:]
             if a["body"] == b["body"] and a["material"] == b["material"]
             and near(a["radius"] or b["radius"], a["lat"], a["lon"], b["lat"], b["lon"])]
    check("6 no two rows of one body + material within 120 m", not close, str(close[:10]))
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
    # Rows 2+ bookmarks map to (bookmarks within 120 m of each other): each resend writes both, the row's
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
    # their row, not depleted, with a planet radius (50 m must stay inside the 120 m match).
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
    set_bookmark(x["id"], depleted_at=day("2026-12-13T10:00:00Z"))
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
    set_bookmark(target["id"], amount="Depleted", depleted_at=day("2026-12-13T11:00:00Z").replace("Z", "+00:00"))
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
    # Server start: no second copy beside upgrade's; e2e/backup_e2e.py.
    check("21 a backup in backups/", len(made) >= 1, str(made[-1:]))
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

    spot = dict(depleted=True, depleted_at=day("2026-12-01T10:00:00Z"))
    gina(entry("E2E Again", 5.0, 9.0, **spot))
    top = gina().json()["rev"]
    r1 = frank(entry("E2E Again", 5.0, 9.0, depleted=False, mined_again_at=day("2026-12-05T10:00:00Z")))
    s1 = again_state()
    page = [d for d in gina(after=top).json().get("deposits", []) if d["body"] == "E2E Again"]
    check("23 another commander's mined_again_at after the mark: active again, sent in the download",
          r1.json().get("changed") == 1 and s1 and not s1[0][0] and s1[0][2]
          and page and page[0]["depleted"] is False and page[0]["mined_again_at"] == day("2026-12-05T10:00:00Z"),
          f"{r1.text[:60]} {s1} {page[:1]}")
    gina(entry("E2E Again", 5.0, 9.0, **spot))
    check("23 the old Depleted mark sent again (12-01, before 12-05): stays active", not again_state()[0][0], str(again_state()))
    gina(entry("E2E Again", 5.0, 9.0, depleted=True, depleted_at=day("2026-12-10T10:00:00Z")))
    frank(entry("E2E Again", 5.0, 9.0, depleted=False))
    frank(entry("E2E Again", 5.0, 9.0, depleted=False, mined_again_at=day("2026-12-08T10:00:00Z")))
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
    _, auth = admin_login(admin, password)
    origin = {"Origin": admin}
    main_root = requests.get(base26 + "/", timeout=5).status_code
    no_auth = requests.get(admin + "/", timeout=5, allow_redirects=False)
    basic = requests.get(admin + "/", auth=("admin", password), timeout=5, allow_redirects=False)
    no_auth_post = requests.post(admin + "/commanders", data={"name": "Mallory"}, headers=origin, timeout=5,
                                 allow_redirects=False)
    wrong, _ = admin_login(admin, "wrong-password-1")
    home = requests.get(admin + "/", auth=auth, timeout=5)
    check("26 admin only on its own port: main port / is 404; without a session (or with Basic auth) sent to /login, "
          "wrong password 401, page after the right one",
          main_root == 404 and [(r.status_code, r.headers.get("Location")) for r in (no_auth, basic, no_auth_post)]
          == [(303, "/login")] * 3 and wrong.status_code == 401 and home.status_code == 200 and "Control room" in home.text
          and 'action="/logout"' in home.text,
          f"main {main_root}, none {no_auth.status_code}, POST {no_auth_post.status_code}, wrong {wrong.status_code}, "
          f"right {home.status_code}")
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
          browser_like.status_code == 200 and "Access key of Browser Ann" in browser_like.text and cross.status_code == 403,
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
    start = requests.get(admin + "/", auth=auth, timeout=5).text
    counted = re.search(r'<a class="big" href="/commanders">(\d+)</a>\s*<span class="dim">active · (\d+) disabled', start)
    with sqlite3.connect(first_db) as conn:
        active, disabled = conn.execute("SELECT sum(active), sum(NOT active) FROM commander WHERE deleted_time IS NULL").fetchone()
    home = requests.get(admin + "/commanders", auth=auth, timeout=5)
    check("26 commanders on a page of their own: the control room has their number and the link, no cards",
          counted and counted.groups() == (str(active), str(disabled)) and active >= 3
          and "Ann&lt;b&gt;" not in start and 'action="/commanders"' not in start and 'action="/commanders"' in home.text,
          f"{counted and counted.groups()}, db {active} active, {disabled} disabled")
    check("26 add: page shows the 64-hex key once, the commanders page nothing of it; name HTML escaped; duplicate refused without 500",
          key_ann and key_bob and key_ann not in home.text and f"{key_ann[:4]}..." not in home.text and "Ann&lt;b&gt;" in home.text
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
    check("26 live deposit wins over a nearer deleted one: the upload changes the live row (7 rigs sent, stored 6)",
          near_live.get("new") == 1 and near_upd.get("changed") == 1 and live_rigs == [(6,)], f"{near_live} {near_upd} {live_rigs}")
    pages = requests.get(admin + "/", auth=auth, timeout=5).text + requests.get(admin + "/commanders", auth=auth, timeout=5).text + requests.get(admin + "/deposits", auth=auth, timeout=5).text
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
    set_bookmark(t1["id"], depleted_at=day("2026-12-13T12:00:00+00:00").replace("Z", "+00:00"))
    status, tail = dan_round()
    check("27 Dan marks the team bookmark T1 depleted: uploaded, server depleted_by Dan",
          "Uploading 1 bookmarks" in tail and server_row("E2E T1")[2] and server_row("E2E T1")[3] == "Dan",
          f"{status!r}, {server_row('E2E T1')}")
    requests.post(url26, json={"access_key": key_cara, "deposits": [
        entry("E2E T2", 31.0, 41.0, terrain="flat", depleted=True, depleted_at=day("2026-12-13T12:30:00Z"))]}, timeout=10)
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

    guesses = [admin_login(admin, f"guess-{i:04d}-xxxx")[0].status_code for i in range(9)]
    locked = admin_login(admin, password)[0].status_code
    still_in = requests.get(admin + "/", auth=auth, timeout=5, allow_redirects=False).status_code
    check("26 10 wrong passwords: then 429 even with the right one; who is logged in stays in",
          guesses == [401] * 9 and locked == 429 and still_in == 200, f"{guesses}, then {locked}, session {still_in}")
    proxied = [requests.get(admin + "/login", headers={name: value}, timeout=5) for name, value in
               (("X-Forwarded-For", "198.51.100.1"), ("X-Forwarded-Proto", "https"), ("X-Forwarded-Host", "a.example"),
                ("Forwarded", "for=198.51.100.1"))]
    told = log_text("admin.log").count("refused: Came through a proxy: set ADMIN_PROXY")
    check("26 without ADMIN_PROXY a request with any proxy header is refused; answer and log (once) name ADMIN_PROXY",
          all(r.status_code == 403 and "ADMIN_PROXY" in r.text for r in proxied) and told == 1,
          f"{[r.status_code for r in proxied]}, {told} log lines")
    odd = [requests.post(admin + "/login", data={"password": "x"}, headers={"Origin": value}, timeout=5).status_code
           for value in ("http://[", "http://[::1", "null", "://")]
    check("26 malformed Origin header without a login: 403, no 500, no traceback in the log",
          odd == [403] * 4 and "Traceback" not in log_text("admin.log"), odd)
    stop_server(proc26)
    admin_log = log_text("admin.log")
    check("26 server log: admin actions named, no password and no key in it",
          "admin: commander 'Bob' added" in admin_log and "admin: deposit" in admin_log and password not in admin_log
          and key_ann not in admin_log and key_bob not in admin_log, admin_log.count("admin:"))

    admin_public_checks(first_env, admin_port, admin_closed_with)
    admin_invite_checks(first_env, admin_port)
    return_checks(first_env)
    migration_checks(first_env, admin_port)
    deposits_filter_checks(first_env, admin_port)
    download_checks(first_env, admin_port)
    blacklist_checks(first_env, admin_port)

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
