# RhinoSpotter Team Server

Your team's own place to share RhinoSpotter bookmarks. Every commander's
RhinoSpotter sends the deposits they find here, and gets everyone else's back.
There is no global server: each team runs its own, on a home PC, a Raspberry Pi
or a VPS.

Python 3.13 or newer with SQLite 3.35 or newer (`python3 -c "import sqlite3; print(sqlite3.sqlite_version)"`).
FastAPI, Uvicorn, SQLAlchemy.

## Quick start

1. **Install.** Run `./install.sh` (Linux / Raspberry Pi) or `install.bat` (Windows).
   It sets up Python packages in `.venv`, creates the database and writes `.env`
   with a new admin password, shown once at the end: save it. Debian / Pi OS first: `apt install python3 python3-venv`.
2. **Start.** Run `./run_server.sh` (Linux) or `run_server.bat` (Windows).
   The server listens on `127.0.0.1:9000`.
3. **Open the admin page** on the same machine: `http://127.0.0.1:9001/`.
   Password: the one `install` showed, also `ADMIN_PASSWORD` in `.env`. To change it, edit it
   there (12+ characters) and restart the server.
   A server without a screen (VPS, Pi): run `ssh -L 9001:127.0.0.1:9001 USER@SERVER` on your own
   PC, keep it open, and open the same address there.
4. **Add your commanders.** Under Commanders type a name, pick what they may do and press
   *Add and show key*. Send the key to that commander privately. With `TEAM_URL` set in `.env` (the
   address from step 6) the button is *Create one-time link*: send the link instead.
5. **Make it reachable over https** (see [Reach it from the internet](#reach-it-from-the-internet)).
6. **Each commander** enters the server URL and their key in
   EDMC > File > Settings > RhinoSpotter. That is all on their side.
   The URL ends in `/submit`: `https://deposits.example.org/submit`; a test on the
   server PC itself: `http://127.0.0.1:9000/submit`. Without `/submit` the server
   log shows `"POST / HTTP/1.1" 404 Not Found`.

## The admin page

![Control room](docs/admin-control-room.png)

**Control room**: is the server running, is there a newer release, how many
deposits, bodies with a spot, PML maps and commanders, newest upload, database size.
*Find of the day* (FOD): the spot worth most on the newest day (UTC) with a find, rigs x average price of the
material. *Latest finds*: the five newest.
*Spots scouted* shows how many spots were marked over time: *12m*, *6m*, *3m*, *1m* or *1d*.
A red *Backup missing* on top says when there is no backup, or the newest is over an hour late.

![Statistics](docs/admin-statistics.png)

**Statistics**: all spots found so far, and per material how many have 1, 2, 3, 4, 5 or 6 and more rigs.

![Commanders](docs/admin-commanders.png)

**Commanders**: *Invite a commander* on top, then a table with name, date added, role, *Blacklist-System* and
key; *All*, *Admins*, *Users* and,
while there are any, *Link not opened* filter the list.
A click on a name unfolds the rest: deposits spotted, trial, admin login, *Disable*, *Delete...*. A badge beside the
name says DISABLED, TRIAL or LINK NOT OPENED. Role and *Blacklist-System* are stored as soon as you change them.
The date is missing (`-`) for commanders added before 2.2.0.
Only the main login can change a role, or anything about an admin.

| Button | What happens |
|---|---|
| Create one-time link | New commander: *Full member*, or *Trial: upload only* (below). You get a one-time link (24 h, *Copy* button) to send; it is shown only then, and you never see the key. It opens at the address in `TEAM_URL`, never at that of the admin page, and shows the key and the server address once, each with a *Copy* button; then it is dead. The preview of a chat does not use it up. The badge says LINK NOT OPENED until they open it. |
| New link | While the link is not opened, or is too old: another one to the same key; the one before is dead. |
| New key | Key lost, or seen by someone else: after a question (*Replace the key*) a new key and a link to it. The old key stops at once: the commander uploads and receives nothing until the new one is in their RhinoSpotter. Admins: main login only. |
| Add and show key | In place of the link while `TEAM_URL` is not set in `.env`: the server does not know the address for a link, so you see the new key once and send it yourself. The same after *New key*. A key is never shown again later. |
| Disable / Enable | Disable stops their key at once (uploads refused). Their deposits stay for the team. Enable brings the same key back. |
| Role | *user* or *admin*. An admin can get a login for this page (*Login link* under the name, see below); uploads and downloads are the same. Back to *user* ends that login. |
| Blacklist-System | Ticked: this commander also gets the deposits in systems on the [*Blacklist*](#the-admin-page), those already stored with their next download. Not ticked any more: no further ones; what their RhinoSpotter has stays there. |
| Delete... | Type the name to confirm. The key stops for good and the commander leaves the list. Their deposits stay, with their name. Adding the name again gives a new key. |
| Allow download now | Ends a trial (below). |

**Trial: upload only.** For a commander you do not know yet, choose it under
*What may they do?*, with *after 3 / 7 / 14 / 30 / 90 days* or *when I allow it*.
During the trial their uploads are stored and the team receives them, but
they receive nothing. When the date passes, or you press *Allow download now*,
their RhinoSpotter downloads every team deposit by itself at their next EDMC
start or next upload.
Works with RhinoSpotter 8.0.0 and newer; nothing to change on their side.

**Deposits**: every system as one line; click it to open its deposits.
Search by system, body or material, or by who spotted them; show all, only active, depleted or deleted ones;
only gold (6 rigs or more), silver (5) or bronze (4) ones, medals as in RhinoSpotter: a system and a location show that of their best spot not depleted;
*From*: uploaded on that day or later, with *Depleted* or *Deleted* marked or deleted on that day or later (UTC).
*Lat, Lon* with 4 decimals tells spots apart that share body, material and location.
*Delete* takes a deposit out of the team download; a resend does not bring it back.
RhinoSpotter 8.1.0 and newer flags its copy "deleted on server"; older plugins keep it.
Undo: restore a backup.

**Maps** (3.0.0): the driven ground each commander shares per body (RhinoSpotter 9.0.0), by system.
Without a search the 20 newest uploads; search by system or body, or by who shared it, for the
rest. *Points*: drive points. *Delete* takes the set out of the team download and frees its
centres; a resend does not bring it back. Only the admin
deletes a map. Undo: restore a backup.

**Blacklist**: systems whose deposits only commanders with *Blacklist-System* ticked get, for example your core systems. Enter the system name
(any case), the system address (`SystemAddress` in the journal), or both: either one is enough to match.
Enter the name whenever you know it: deposits from old plugins or an import may have no address.
Uploads from there are still accepted and kept; on this page every admin sees them (*Deposits* marks the system BLACKLISTED);
without the tick not even the commander who uploaded one gets it back by download. A commander who already has such a deposit
keeps it, unmarked and without further updates: the server cannot take it back, so enter your systems before
the first invitation.
*Hidden* says *none yet* while nobody uploaded anything there: check the spelling. *Remove...* shares the
deposits with everyone at their next download. Every admin can change the list; the log names the invited admin who did.
The database, its backups and the log hold these systems too.

**Backups**: the list of copies in `backups/`, *Back up now*; the same *Backup missing* banner as the control room.

**Log** (main login only): the last 500 lines of the newest file in `logs/`, newest on top; *Refresh* reads it again.

### Admin page access

- Only on the server machine by default (`ADMIN_HOST=127.0.0.1`, `ADMIN_PORT=9001`).
  From another PC at home: set `ADMIN_HOST` to the server's LAN address, or use an
  SSH tunnel: `ssh -L 9001:127.0.0.1:9001 pi@server`.
- Plain http. **Never** forward the admin port through your router, or through an https proxy
  without the steps below.
- No `ADMIN_PASSWORD` (or under 12 characters): the admin page is off, the server runs on.
- 10 wrong logins lock that address for 10 minutes; 100 from all addresses together stop new
  logins for 10 minutes, except on the server machine itself (SSH tunnel). Whoever is logged in
  stays in. Logins and wrong logins are in the server log with their address.
- A login lasts 24 hours on that device, also over a server restart. It ends earlier with *Log out*
  and when `ADMIN_PASSWORD` or `ADMIN_TOTP` changes.
- **Authenticator code** (recommended): a second step at login, see
  [below](#authenticator-code-totp).
- **Further admins**: set the role *admin* in the table, then *Login link* under the name. Send them the link
  privately: it works once, for 24 hours. Behind it they choose a password of their own; a code from an
  [authenticator app](#authenticator-code-totp) is optional for them. From then on they log in with commander name and password,
  and the code if they set one up. Without it a stolen password is enough to get in. Make the link at
  the address they will use, not through the SSH tunnel.
  They can do everything, deleting deposits and commanders included, except make links or backups,
  read the log, change roles, and disable or delete admins: only the main login (`ADMIN_PASSWORD`) can. The server log names who changed what. *Disable*, the role *user*,
  *Delete* or a new link end their login at once; a new link is also the way back after a lost phone.

### Authenticator code (TOTP)

With it, the login asks for the password and then for a 6-digit code that an app on your phone shows.
The code changes every 30 seconds, so a stolen password alone is not enough. Any app for time-based
codes works (Google Authenticator, Aegis, ...); the phone needs no connection to the server.

| Login | Code |
| --- | --- |
| Main login (`ADMIN_PASSWORD`) | Optional; required when the admin page is [on the internet](#admin-page-on-the-internet) |
| Further admins | Optional, each decides for themselves; never required |

**Main login, turn on:**

1. `python deposits_cli.py totp` prints a new key. It stores nothing.
2. Add the printed line `ADMIN_TOTP=...` to `.env`.
3. In the app choose *Enter a setup key*: any name, the key, *time based*. Or open the printed
   `otpauth://` address on the phone.
4. Restart the server. The next login asks for the code.

Turn off: delete the line `ADMIN_TOTP` from `.env` and restart the server. With `ADMIN_PROXY` set, the
admin page then stays off.

**Further admins:** on the page behind their login link, open *Optional: also ask for a code from my
phone*, scan the QR code and type the code the app shows. Left empty, their logins ask for the
password only. To turn it on or off later, the main login makes a *New login link*: they choose a
password again, and scan the new QR code or leave the code empty.

**Code refused:**

- Each code works once. Wait for the next one.
- The clocks of phone and server may differ by 30 seconds at most. Set both to automatic time.
- A wrong code counts as a wrong login: 10 lock the address for 10 minutes.

**Lost the phone:** for the main login make a new key (steps 1 to 4, in place of the old line); a
further admin needs a *New login link*. The old key stops working.

The key is as secret as the password: whoever has it can make the codes.

### Admin page on the internet

The SSH tunnel needs none of this and shows strangers no login page. If you want it public:

1. Set `ADMIN_TOTP` ([above](#authenticator-code-totp)). Without it the admin page stays off when `ADMIN_PROXY` is set.
2. Put an https proxy in front of port 9001, on a host name of its own. It must send the visitor's
   address and the protocol. nginx on the same machine, with a certificate:

   ```
   location / {
       proxy_pass http://127.0.0.1:9001;
       proxy_set_header Host $http_host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
   }
   ```

   Caddy sends these headers by itself and gets the certificate too: the second block of the
   [Caddy example](#example-caddy).

   Without these headers the server takes every visitor for the SSH tunnel: password and code are
   still asked, but all visitors share its 10 tries.

3. Set `ADMIN_PROXY` in `.env` to the proxy's address as this server sees it: `127.0.0.1` for the
   one above. With another proxy in front of it (a CDN), add its address ranges, separated by commas without spaces;
   else every visitor counts as that one address for the limit of 10 wrong logins.
4. The way from the visitor to your machine must be https all along: a CDN that talks plain http to
   your machine sends the password unprotected on that part.

## Reach it from the internet

RhinoSpotter only sends to `https://` addresses (plain `http://` only to
localhost). Uvicorn itself speaks plain http: an `https://` URL straight to port
9000 shows `WARNING: Invalid HTTP request received.` in the server log. Put an
https proxy in front of port 9000: Caddy, nginx, or a
[Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/) (no port
forwarding, works with a dynamic IP, hides your IP, TLS and DDoS protection
included, free with your own domain).

### Example: Caddy

Caddy gets and renews the https certificate by itself. Both host names must point to your public
address, and your router must forward ports 80 and 443 to the Caddy machine. `Caddyfile`, with Caddy
on the same machine as the team server:

```
spots.example.com {
    reverse_proxy 127.0.0.1:9000
}

# Only for an admin page on the internet
manage.example.com {
    reverse_proxy 127.0.0.1:9001
}
```

Your commanders enter `https://spots.example.com/submit`; put the same address into `.env` as `TEAM_URL`, then
one-time key links open there. A proxy that forwards only `/submit` must also forward `/key/`. The second block also needs `ADMIN_TOTP` and
`ADMIN_PROXY=127.0.0.1` in `.env`, see [Admin page on the internet](#admin-page-on-the-internet).

**Caddy on another machine of your network:** `<ip-host>` is the address of the team server,
`<ip-caddy>` that of the Caddy machine. Write `<ip-host>` in place of `127.0.0.1` in the `Caddyfile`, and in `.env`:

```
HOST=<ip-host>
# Only with the second block
ADMIN_HOST=<ip-host>
ADMIN_PROXY=<ip-caddy>
ADMIN_TOTP=<your key>
```

Between the two machines it is plain http: let the firewall of the team server accept ports 9000 and
9001 from the Caddy machine only. Restart the server after a change in `.env`.

## Backups

The server copies the database into `backups/` every 24 h, also counted over a
restart, and keeps the newest 14; an update makes one more before it. Each copy
holds every access key, and the authenticator keys and password hashes of
further admins: keep `backups/` private.

**To restore:** stop the server, copy one file from `backups/` over
`ed_deposits.db`, start the server.

**Copy backups off the machine.** A dead disk or a lost Pi takes the database and
`backups/` together. Linux / Pi, every night at 03:30:

```
# crontab -e   (adjust the paths)
30 3 * * * cd /home/pi/deposits_server && .venv/bin/python deposits_cli.py backup && rsync -a backups/ backuphost:deposits_backups/
```

Windows: Task Scheduler with `.venv\Scripts\python.exe deposits_cli.py backup`,
then copy `backups\` to another drive or a cloud folder.

## Updates

The Control room shows when a newer release is out (checked at start and every
24 h; also a WARNING in the server log). The server never updates itself.

**To update:** run `./update.sh` (Linux) or `update.bat` (Windows). It downloads
the release, stops the server, backs up the database, copies the new files
(keeps `.env`, the database and `backups/`), upgrades the database and starts
the server again (Windows: in a window of its own). If it does not come up:
`server.log` has the reason on Linux; on Windows run `run_server.bat` in a
terminal and read its output. Under systemd or another service manager: stop the
service, run the update, start the service.

## Log

The server writes `logs/server-<date>.<n>.log`: a new file each day, and the
next number once a file reaches 10 MB. It keeps 14 days and at most 14 files
(140 MB); older ones are deleted. Change it with `LOG_DAYS`, `LOG_MB` and
`LOG_DIR` in `.env`.

A terminal or the systemd journal shows the same lines. Output redirected to a
file (`run_server.sh > my.log`, and `server.log` after `update.sh`) gets only
the start and a crash: nothing would ever shorten that file.

---

# Reference

## How it works

![Upload: who does what](flow_upload.svg)

![Team download](flow_download.svg)

![Access key and upload token](flow_token.svg)

Dashed boxes: setup and backups. Red: answers that stop a request or an entry.
All three on one page: [flow.html](flow.html).

## Settings

Every setting is a key in `example.env`, with its default. The server reads the
environment first, then `.env` beside the server (`DEPOSITS_ENV=<path>` for
another file), then the default. A value that is not a number where one is
needed stops the start with a message naming the key.

| Key | Default | |
|---|---|---|
| `HOST`, `PORT`, `LIMIT_CONCURRENCY` | 127.0.0.1, 9000, 20 | Upload server, read by `run_server` |
| `DEPOSITS_DB` | `ed_deposits.db` beside the server | Database path |
| `MAX_BATCH`, `MAX_BODY` | 50, 262144 | Deposits, seen sets, map sets and bytes per request (413 above) |
| `RATE_PER_MIN` | 120 | Requests per minute per key (429 above) |
| `NEW_PER_DAY`, `FRESH_HOURS` | 250, 48 | New fresh deposits per commander in 24 h |
| `SEEN_PER_DAY` | 2000 | New seen materials per commander in 24 h (429 above); one row per material and location |
| `PAGE` | 200 | Deposits, and seen materials, per download answer |
| `MAX_POINTS` | 4000 | Drive points in one map set (a commander's maps on one body) |
| `MAP_SETS_PER_DAY` | 1000 | New map sets per commander in 24 h (429 above) |
| `MAP_PAGE`, `MAP_PAGE_CHARS` | 50, 200000 | Map sets, and characters of their points and centres, per download answer; a bigger set alone |
| `TOKEN_DAYS` | 42 | Upload token lifetime, days |
| `BACKUP_HOURS`, `BACKUPS_KEPT` | 24, 14 | Backup interval, copies kept |
| `LOG_DAYS`, `LOG_MB` | 14, 10 | Log: days kept (and files kept), MB per file; see [Log](#log) |
| `LOG_DIR` | `logs` beside the server | Log folder, one per server |
| `LOCAL_DIR` | `local` beside the db | This server's own additions, kept outside the repo: `deposits_local.py` there is loaded when it exists |
| `ADMIN_PASSWORD`, `ADMIN_HOST`, `ADMIN_PORT` | empty, 127.0.0.1, 9001 | Admin page |
| `TEAM_URL` | empty | Address your commanders enter, `https://.../submit`. One-time key links open there, under `/key/`; empty: no links, you send the key yourself |
| `ADMIN_TOTP`, `ADMIN_PROXY` | empty, empty | Authenticator key; address of the https proxy in front of the admin page |
| `UPDATE_CHECK_DAYS` | 1 | Release check interval, days |

## Admin commands

Windows: `.venv\Scripts\python.exe` in place of `python`.

| Command | Does |
|---|---|
| `python deposits_cli.py init` | Creates `ed_deposits.db`. Refuses if it exists; `--force` deletes its data. |
| `python deposits_cli.py add "CMDR Name" [--admin]` | New commander (role user, or admin), prints the key |
| `python deposits_cli.py list` | All commanders: active, disabled or deleted, role, first 4 characters of the key, trial end |
| `python deposits_cli.py disable "CMDR Name"` | That key is refused from now on |
| `python deposits_cli.py upgrade` | Brings an older database to this release, backup first (`install` and `update` run it); [docs/MIGRATION.md](docs/MIGRATION.md) |
| `python deposits_cli.py backup` | Copies the database into `backups/` now |
| `python deposits_cli.py dedupe [--apply]` | Lists deposits that are one deposit (same body + material within 120 m) and writes the list to `dedupe-<UTC time>.log`; `--apply` (server stopped) backs up and deletes the duplicates; [docs/DEDUPE.md](docs/DEDUPE.md) |
| `python deposits_cli.py totp` | New authenticator key for the admin page (`ADMIN_TOTP`) |
| `python deposits_cli.py import FILE [--check]` | Deposits from a JSON file (see [Porting your own data](#porting-your-own-data-into-this-server)); `--check` writes nothing |

## Keys and upload tokens

The access key is the commander's registration. The first upload with it gets
an upload token back (valid 6 weeks); RhinoSpotter sends that token from then
on. After 6 weeks the token is refused once, the plugin sends the access key
again and gets a new one: nothing for the commander to do. Disable stops the
key and every token of that commander. Plugins before 8.0.0 keep sending the
access key; that still works.

## What the server stores

- One row per deposit. An upload on the same body, same material, within
  120 m of a stored deposit updates that row.
- Systems are kept by `system_address`, bodies by system + `body_id` (the
  journal's `BodyID`, RhinoSpotter 8.1.1+); without them, by name. Two systems
  of the same name with different addresses are two systems, each with its own
  bodies. A missing `system_address` or `body_id` is filled by the first upload
  that has one.
- The first commander to upload a deposit is its spotter. Only the spotter's
  uploads change rigs, density, terrain and location number;
  the position never moves. An upload without `terrain` (plugin before 8.1.0)
  keeps the stored one.
- Any commander can set the amount and mark a deposit depleted; the server keeps
  who did (`depleted_by`). Any commander who mines it again clears the mark: the
  plugin sends `mined_again_at` (first ton 14 days or more after the Depleted
  mark) and the server takes the mark off when that is newer. An older Depleted
  mark sent again is ignored.
- A Depleted mark is taken off 40 days after it was set: the deposit is active again for
  everyone. A mark that old in an upload is ignored.
- Refused per entry: a material that is not a surface material, a date before
  2014-12-16 or more than 24 h ahead of the server clock (UTC; a time without
  offset counts as UTC), numbers out of range, names over 64 characters or with
  control characters. The rest of the batch is stored; the plugin does not send
  the bad entry again until it changes.
- Over 250 fresh new deposits (marked in the last 48 h) from one commander in
  24 h: a batch with a fresh new one is refused whole (429), the plugin tries
  again in 30 min. Older bookmarks and known deposits still go through.
- A database error stores nothing of that batch (500); the plugin retries later.
- Fields and amount/density names the server does not know are ignored.
- Run one Uvicorn worker (the default).

Browse the data with [DB Browser for SQLite](https://sqlitebrowser.org/).

## Team download

Every stored change raises the deposit's `rev`: one counter per server, +1 per
change, up to 2^62. Each answer carries the highest `rev`; plugins from 8.0.0
then ask with `"after": <their last rev>` and get the changed deposits, 200 per
answer, gzip-compressed. Nothing changed: one small request per commander per
30 min. A commander on trial gets no `rev`, so their plugin asks for nothing.

Each entry carries `id` (the server's row id), `spotted_by`, `terrain`, and
`depleted_by` while the Depleted mark is on. A request with
`"features": ["deleted"]` (plugin 8.1.0) also gets deleted deposits, with
`"deleted": true`; without it they are left out. A full download (`"after": 0`: new
server URL, new key) leaves out those deleted before it began, on every page. A
deleted deposit is sent without a Depleted mark. Deposits in a system on the *Blacklist*, deleted or
not, are only in the downloads of commanders with *Blacklist-System* ticked.

## Porting your own data into this server

**The migration command (recommended).** Write your deposits into a JSON file,
a list of entries (table below), then:

```
python deposits_cli.py import my_deposits.json --check    # dry run: prints what it would do, writes nothing
python deposits_cli.py import my_deposits.json            # backs up the db, then imports
```

- Stop the server first; the command refuses while it answers on `HOST`:`PORT`
  from `.env` (started with another port: stop it yourself).
- Every entry goes through the same checks and matching as an upload (not its
  limits: no 250 a day, no 120 a minute): same body
  and material within 120 m is the same deposit (already on the server or twice
  in the file), whose spotter stays.
- `commander` in each entry is the spotter. A commander not on the server is
  added; their key is printed at the end, send it to them. A disabled or deleted
  one stays so; their deposits go in under their name, with a note.
- A bad entry is skipped and printed with its number and reason; the rest goes in.
- Counts at the end: new, changed, same, skipped. Importing the same file again
  changes nothing.

```json
[
  {"system": "Examplis", "body": "Examplis AB 1 a", "location": 1, "material": "Monazite", "rigs": 4,
   "latitude": 12.1, "longitude": 40.2, "planet_radius": 1800000.0, "amount": "High", "density": "Medium",
   "depleted": false, "depleted_at": null, "marked_at": "2025-03-01T18:30:00Z", "terrain": "hills",
   "commander": "CMDR Kessa Voight"}
]
```

**From another machine:** POST the same entries to `/submit` with a commander's
key, 50 per request, at most 120 requests a minute; that commander is the spotter
of every new one, `commander` in the entry is ignored.

Each entry:

| Field | Required | Value |
|---|---|---|
| `system`, `body` | yes | names, up to 64 characters |
| `material` | yes | a surface material as RhinoSpotter spells it: `Monazite`, `Low Temp Diamonds`, ... (`MATERIALS` in `deposits_server.py`) |
| `location` | yes | location number on the body, 0..999 |
| `rigs` | yes | 0..99; 7 and more stored as 6 (2.1.3) |
| `latitude`, `longitude` | yes | degrees, -90..90 and -180..180 |
| `amount` | yes | `Low`, `Medium`, `High`, `Depleted` or null |
| `density` | yes | `Low`, `Medium`, `High` or null |
| `depleted` | yes | true / false |
| `depleted_at`, `marked_at` | yes | ISO 8601, `2025-03-01T18:30:00Z`, or null; not before 2014-12-16 |
| `planet_radius` | no | m, 1..1e8 |
| `system_address` | no | the journal's `SystemAddress` |
| `body_id` | no | the journal's `BodyID`, 0..10000 |
| `terrain` | no | `flat`, `hills`, `rough` or another word, 1 to 10 letters a-z; else stored as none |
| `mined_again_at` | no | ISO 8601 |
| `commander` | for `import` | the spotter's name |

Old `marked_at` dates do not count against the 250 new deposits a day.

**Last resort, SQL then `upgrade`.** For data you cannot turn into JSON. Back
up first (`deposits_cli.py backup`), stop the server, insert
your rows, run `deposits_cli.py upgrade`, start the server. `upgrade` merges
rows of the same body and material within 120 m (the lowest `id` stays, so rows
already in the db win) and gives every row without a `rev` one, so plugins
download them. Rules:

- Names go into `system` (with its `address` when known), `body` (with its
  `system_id`), `material`; a deposit points at their `id`. `amount`
  (`Depleted`, `Low`, `Medium`, `High`), `density` (`Low`, `Medium`, `High`)
  and `terrain` (`flat`, `hills`) are filled by `init`: look them up by name.
  Another terrain (`rough`) has a row only once an upload brought it: insert it when
  missing.
- `system.name` and `body.name` are not unique: insert a row only when it is
  missing (`WHERE NOT EXISTS`, below).
- `commander_id` is the spotter: add commanders first (admin page or
  `deposits_cli.py add`), never by SQL, so each gets a real key.
- Times are naive UTC text: `2025-03-01 18:30:00.000000`.
- Leave `rev`, `deleted_time`, `depleted_by_id` and `import_state_id` empty.

Example, one deposit (tested: inserted twice 33 m apart, `upgrade` keeps one):

```sql
INSERT INTO system (name, address) SELECT 'Examplis', NULL
    WHERE NOT EXISTS (SELECT 1 FROM system WHERE name = 'Examplis');
INSERT INTO body (name, system_id) SELECT 'Examplis AB 1 a', (SELECT min(id) FROM system WHERE name = 'Examplis')
    WHERE NOT EXISTS (SELECT 1 FROM body WHERE name = 'Examplis AB 1 a');
INSERT OR IGNORE INTO material (name) VALUES ('Monazite');
INSERT INTO deposit (system_id, body_id, material_id, location, latitude, longitude, planet_radius,
                     density_id, amount_id, depleted, rigs, terrain_id, commander_id,
                     marked_time, uploaded_time)
VALUES ((SELECT min(id) FROM system WHERE name = 'Examplis'),
        (SELECT min(id) FROM body WHERE name = 'Examplis AB 1 a'),
        (SELECT id FROM material WHERE name = 'Monazite'),
        1, 12.1, 40.2, 1800000.0,
        (SELECT id FROM density WHERE name = 'Medium'),
        (SELECT id FROM amount WHERE name = 'High'),
        0, 4, (SELECT id FROM terrain WHERE name = 'hills'),
        (SELECT id FROM commander WHERE name = 'CMDR Importer'),
        '2025-03-01 18:30:00.000000', '2026-12-13 12:00:00.000000');
```

SQL route checks nothing: a wrong material name or a latitude of 95 goes in as is.

### Database schema

SQLite, as `deposits_cli.py init` creates it (server 1.5.0). Indexes left out.

```sql
CREATE TABLE system   (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL,   -- name not unique
                       address INTEGER UNIQUE);                             -- journal SystemAddress
CREATE TABLE body     (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL,   -- name not unique
                       system_id INTEGER REFERENCES system (id),
                       journal_id INTEGER,                                  -- journal BodyID (upload key body_id)
                       UNIQUE (system_id, journal_id));
CREATE TABLE material (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL UNIQUE);
CREATE TABLE amount   (id INTEGER PRIMARY KEY, name VARCHAR(10) NOT NULL UNIQUE);  -- Depleted, Low, Medium, High
CREATE TABLE density  (id INTEGER PRIMARY KEY, name VARCHAR(10) NOT NULL UNIQUE);  -- Low, Medium, High
CREATE TABLE terrain  (id INTEGER PRIMARY KEY, name VARCHAR(10) NOT NULL UNIQUE);  -- flat, hills; others with their first upload
CREATE TABLE role     (id INTEGER PRIMARY KEY, name VARCHAR(10) NOT NULL UNIQUE);  -- user, admin
CREATE TABLE import_state (id INTEGER PRIMARY KEY, name VARCHAR(10) NOT NULL UNIQUE);  -- pending, imported, rejected

CREATE TABLE commander (
    id           INTEGER PRIMARY KEY,
    name         VARCHAR(100) NOT NULL UNIQUE,
    access_key   VARCHAR(64) NOT NULL,           -- 64 hex
    active       BOOLEAN NOT NULL,               -- 0: disabled
    role_id      INTEGER NOT NULL REFERENCES role (id),
    deleted_time DATETIME,                       -- set: deleted, hidden, key replaced
    trial_until  DATETIME,                       -- set: upload only until then; 9999-12-31: until allowed
    added_time   DATETIME,                       -- NULL: added before 2.2.0
    gets_blacklisted BOOLEAN NOT NULL DEFAULT 0  -- 1: downloads deposits in blacklisted systems, too
);

CREATE TABLE admin_login (                        -- admin page login of a commander with role admin
    commander_id INTEGER PRIMARY KEY REFERENCES commander (id) ON DELETE CASCADE,
    password     VARCHAR(200),                   -- scrypt salt:hash; NULL: link not used yet
    totp_key     VARCHAR(64) NOT NULL,           -- base32; '': no code asked
    invite       VARCHAR(64) UNIQUE,             -- sha256 of the one-time link
    invite_until DATETIME
);

CREATE TABLE admin_session (                      -- one login of the admin page, 24 h
    token        VARCHAR(64) PRIMARY KEY,        -- sha256 of the cookie
    commander_id INTEGER REFERENCES commander (id) ON DELETE CASCADE,   -- NULL: main login
    opened_with  VARCHAR(64) NOT NULL,           -- HMAC; password or key changed since: ended
    expires      DATETIME NOT NULL
);

CREATE TABLE deposit (
    id               INTEGER PRIMARY KEY,
    system_id        INTEGER REFERENCES system (id),
    body_id          INTEGER REFERENCES body (id),   -- the body row, not the journal BodyID
    material_id      INTEGER REFERENCES material (id),
    location         INTEGER,                    -- location number on the body
    latitude         FLOAT,                      -- degrees
    longitude        FLOAT,
    planet_radius    FLOAT,                      -- m
    density_id       INTEGER REFERENCES density (id),
    amount_id        INTEGER REFERENCES amount (id),
    depleted         BOOLEAN,
    depleted_time    DATETIME,                   -- when the Depleted mark was set
    mined_again_time DATETIME,                   -- first ton that took the mark off
    rigs             INTEGER,
    terrain_id       INTEGER REFERENCES terrain (id),   -- the spotter's
    depleted_by_id   INTEGER REFERENCES commander (id),
    commander_id     INTEGER REFERENCES commander (id),   -- spotter (first upload)
    marked_time      DATETIME,                   -- when the spotter marked it
    import_state_id  INTEGER REFERENCES import_state (id),
    uploaded_time    DATETIME,                   -- first upload
    deleted_time     DATETIME,                   -- admin delete: not downloaded
    rev              INTEGER                     -- raised on every change; plugins download rev > their last
);

CREATE TABLE upload_token (
    id           INTEGER PRIMARY KEY,
    commander_id INTEGER NOT NULL REFERENCES commander (id) ON DELETE CASCADE,
    token        VARCHAR(64) NOT NULL,           -- signed, about 150 characters
    expires      DATETIME NOT NULL
);

CREATE TABLE blacklist (                          -- systems only for gets_blacklisted; name, address or both
    id           INTEGER PRIMARY KEY,
    name         VARCHAR(100),                   -- any case
    address      INTEGER,                        -- journal SystemAddress
    added_time   DATETIME NOT NULL
);

CREATE TABLE setting (name VARCHAR(40) PRIMARY KEY, value VARCHAR(200) NOT NULL);   -- token_secret, db_version
```

`setting` `db_version` is the release that last changed the schema (`2.2.0`);
none in a db from before 1.5.0. In a db `upgrade` brought from an older release,
`commander.role_id` and `deposit.terrain_id` are added columns: nullable in the
DDL, filled by `upgrade`.

All times are naive UTC. The exact DDL: `sqlite3 ed_deposits.db .schema`.

## Endpoints

| | |
|---|---|
| `POST /submit` | `{"access_key": "<key or upload token>", "deposits": [...]}` from the plugin. 200: `{"status": "ok", "new", "changed", "same", "skipped", "rev"}` (`rev` not for a commander on trial), plus `upload_token` and `expires` when a new token is due. With `"after": <rev>`: `rev`, `more`, `deposits` (changed after that rev, 200 at most; `"features": ["deleted"]` adds deleted ones). Every 200 has `"features": ["seen", "seen_owner", "maps"]`, `seen_rev` and `map_rev`. Plugin 8.7.3 also sends `"seen": [{system, body, location, materials, saved_at}]` (`system_address`, `body_id` optional) (answer `seen_counts`; a set at a location with live rows of another commander is `skipped`: the first uploader owns it until they send `[]`) and `"seen_after": <seen rev>` (answer `seen_rev`, `seen_more`, `seen`; `"mine": true` on the asker's own rows; a change at a location sends all its live rows again); either one malformed is ignored. Plugin 9.0.0 also sends `"maps": [{system, body, points, centres, saved_at}]` (`points` `[[lat, lon], ...]`, `centres` `[{location, center, border_m}]`; answer `map_counts` with `centres_skipped`: a centre at a location another commander's set has one is dropped, the first sender owns it; `points: []` is skipped, only the admin deletes a set; a resend of an admin-deleted set is skipped) and `"maps_after": <map rev>` (answer `map_rev`, `maps_more`, `maps` with `commander`, `first_rev`, `"mine"`, `"deleted"`); malformed ones are ignored. 400: no `deposits` list, or `after` not an integer 0..2^62. 401: key or token missing, unknown, expired or disabled. 413 (over 50 deposits, seen sets or map sets), 429: limits above. |
| `GET /health` | `{"status": "ok"}`, no key needed |

What the plugin sends: [docs/UPLOAD.md](https://github.com/Fumlop/EDRhinoSpotter/blob/main/docs/UPLOAD.md) in the
[RhinoSpotter plugin repo](https://github.com/Fumlop/EDRhinoSpotter).

## Upgrading

From any older release or the example before 8.0.0: [docs/MIGRATION.md](docs/MIGRATION.md),
step by step. The server refuses to start on an older database and names
`deposits_cli.py upgrade`.

## Tests

- `e2e/deposits_server_e2e.py` drives this server with the real RhinoSpotter
  plugin: install, upgrade, uploads, team download, limits, admin page, trial,
  update. It needs the plugin checkout (`PLUGIN_DIR`, default the EDMC plugins
  folder). Checks and blind spots: `e2e/deposits_server.md`.
- `e2e/requests_e2e.py` sends example requests to a running local server and
  renders the admin pages to png. Premise: `e2e/requests.md`.

Neither is part of a release download.

## Contact

Problems: open an issue on the [RhinoSpotter GitHub repo](https://github.com/Fumlop/EDRhinoSpotter),
or find vScourge on Discord. vScourge runs this server for
[FLC Federal United Command](https://discord.com/invite/fuc).
