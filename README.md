# RhinoSpotter Team Server

Your team's own place to share RhinoSpotter bookmarks. Every commander's
RhinoSpotter sends the deposits they find here, and gets everyone else's back.
There is no global server: each team runs its own, on a home PC, a Raspberry Pi
or a VPS.

Python 3.13 or newer. FastAPI, Uvicorn, SQLAlchemy, SQLite.

## Quick start

1. **Install.** Run `./install.sh` (Linux / Raspberry Pi) or `install.bat` (Windows).
   It sets up Python packages in `.venv`, creates the database and writes `.env`
   with a new admin password. Debian / Pi OS first: `apt install python3 python3-venv`.
2. **Start.** Run `./run_server.sh` (Linux) or `run_server.bat` (Windows).
   The server listens on `127.0.0.1:9000`.
3. **Open the admin page** on the same machine: `http://127.0.0.1:9001/`.
   Password: `ADMIN_PASSWORD` in `.env` (any user name).
4. **Add your commanders.** Under Commanders type a name and press
   *Add and show key*. The key is shown once: send it to that commander privately.
5. **Make it reachable over https** (see [Reach it from the internet](#reach-it-from-the-internet)).
6. **Each commander** enters the server URL and their key in
   EDMC > File > Settings > RhinoSpotter. That is all on their side.

## The admin page

![Control room](docs/admin-control-room.png)

**Control room**: is the server running, is there a newer release, how many
deposits, newest upload, database size, last backup, *Back up now*.

**Commanders**: one card per commander.

| Button | What happens |
|---|---|
| Add and show key | New commander; the key is shown once. *Team download* picks when they start receiving (below). |
| Disable / Enable | Disable stops their key at once (uploads refused). Their deposits stay for the team. Enable brings the same key back. |
| Make admin / Make user | No difference yet; kept for a later admin login. |
| Delete... | Type the name to confirm. The key stops for good and the commander leaves the list. Their deposits stay, with their name. Adding the name again gives a new key. |
| Allow download now | Ends a trial (below). |

**Trial: upload only.** For a commander you do not know yet, set
*Team download* to *after 3 / 7 / 14 / 30 / 90 days* or *when I allow it*.
During the trial their uploads are stored and the team receives them, but
they receive nothing. When the date passes, or you press *Allow download now*,
their RhinoSpotter downloads every team deposit by itself at their next EDMC
start or next upload.
Works with RhinoSpotter 8.0.0 and newer; nothing to change on their side.

**Deposits**: every system as one line; click it to open its deposits.
Search by system, body or material, or by who spotted them.
*Delete* takes a deposit out of the team download; a resend does not bring it back.
RhinoSpotter 8.1.0 and newer flags its copy "deleted on server"; older plugins keep it.
Undo: restore a backup.

![Deposits](docs/admin-deposits.png)

**Backups**: the list of copies in `backups/`.

### Admin page access

- Only on the server machine by default (`ADMIN_HOST=127.0.0.1`, `ADMIN_PORT=9001`).
  From another PC at home: set `ADMIN_HOST` to the server's LAN address, or use an
  SSH tunnel: `ssh -L 9001:127.0.0.1:9001 pi@server`.
- Plain http. **Never** forward the admin port through your router or the https proxy.
- No `ADMIN_PASSWORD` (or under 12 characters): the admin page is off, the server runs on.
- 10 wrong passwords lock that address for 10 minutes.

## Reach it from the internet

RhinoSpotter only sends to `https://` addresses (plain `http://` only to
localhost). Put an https proxy in front of port 9000: Caddy, nginx, or a
[Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/) (no port
forwarding, works with a dynamic IP, hides your IP, TLS and DDoS protection
included, free with your own domain).

## Backups

The server copies the database into `backups/` at start and every 24 h and
keeps the newest 14. Each copy holds every access key: keep `backups/` private.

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
7 days; also a WARNING in the server log). The server never updates itself.

**To update:** run `./update.sh` (Linux) or `update.bat` (Windows). It downloads
the release, stops the server, backs up the database, copies the new files
(keeps `.env`, the database and `backups/`), upgrades the database and starts
the server again. Output in `server.log`. Under systemd or another service
manager: stop the service, run the update, start the service.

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
| `MAX_BATCH`, `MAX_BODY` | 50, 262144 | Deposits and bytes per request (413 above) |
| `RATE_PER_MIN` | 120 | Requests per minute per key (429 above) |
| `NEW_PER_DAY`, `FRESH_HOURS` | 250, 48 | New fresh deposits per commander in 24 h |
| `PAGE` | 200 | Deposits per download answer |
| `TOKEN_DAYS` | 42 | Upload token lifetime, days |
| `BACKUP_HOURS`, `BACKUPS_KEPT` | 24, 14 | Backup interval, copies kept |
| `ADMIN_PASSWORD`, `ADMIN_HOST`, `ADMIN_PORT` | empty, 127.0.0.1, 9001 | Admin page |
| `UPDATE_CHECK_DAYS` | 7 | Release check interval |

## Admin commands

Windows: `.venv\Scripts\python.exe` in place of `python`.

| Command | Does |
|---|---|
| `python deposits_cli.py init` | Creates `ed_deposits.db`. Refuses if it exists; `--force` deletes its data. |
| `python deposits_cli.py add "CMDR Name" [--admin]` | New commander (role user, or admin), prints the key |
| `python deposits_cli.py list` | All commanders: active, disabled or deleted, role, first 4 characters of the key, trial end |
| `python deposits_cli.py disable "CMDR Name"` | That key is refused from now on |
| `python deposits_cli.py upgrade` | Adds the columns a newer release needs (`install` and `update` run it) |
| `python deposits_cli.py backup` | Copies the database into `backups/` now |

## Keys and upload tokens

The access key is the commander's registration. The first upload with it gets
an upload token back (valid 6 weeks); RhinoSpotter sends that token from then
on. After 6 weeks the token is refused once, the plugin sends the access key
again and gets a new one: nothing for the commander to do. Disable stops the
key and every token of that commander. Plugins before 8.0.0 keep sending the
access key; that still works.

## What the server stores

- One row per deposit. An upload on the same body, same material, within
  100 m of a stored deposit updates that row. When both carry a
  `system_address` and they differ, it is another deposit (same-named system).
  A missing `system_address` is filled by the first upload that has one.
- The first commander to upload a deposit is its spotter. Only the spotter's
  uploads change rigs, density, terrain (`flat` / `hills`) and location number;
  the position never moves. An upload without `terrain` (plugin before 8.1.0)
  keeps the stored one.
- Any commander can set the amount and mark a deposit depleted; the server keeps
  who did (`depleted_by`). Any commander who mines it again clears the mark: the
  plugin sends `mined_again_at` (first ton 14 days or more after the Depleted
  mark) and the server takes the mark off when that is newer. An older Depleted
  mark sent again is ignored.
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
`"deleted": true`; without it they are left out.

## Endpoints

| | |
|---|---|
| `POST /submit` | `{"access_key": "<key or upload token>", "deposits": [...]}` from the plugin. 200: `{"status": "ok", "new", "changed", "same", "skipped", "rev"}` (`rev` not for a commander on trial), plus `upload_token` and `expires` when a new token is due. With `"after": <rev>`: `rev`, `more`, `deposits` (changed after that rev, 200 at most; `"features": ["deleted"]` adds deleted ones). 400: no `deposits` list, or `after` not an integer 0..2^62. 401: key or token missing, unknown, expired or disabled. 413, 429: limits above. |
| `GET /health` | `{"status": "ok"}`, no key needed |

What the plugin sends: [docs/UPLOAD.md](https://github.com/Fumlop/EDRhinoSpotter/blob/main/docs/UPLOAD.md) in the
[RhinoSpotter plugin repo](https://github.com/Fumlop/EDRhinoSpotter).

## Upgrading from the example before 8.0.0

Stop the server, run `python deposits_cli.py upgrade`, start it again. The
server refuses to start on an old database until then. It first copies the
database into `backups/`, then adds the new columns and merges duplicate rows
into one per deposit. Existing keys keep working.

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
