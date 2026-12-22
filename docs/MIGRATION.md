# Migration guide

How to bring a running team server to the newest release (2.5.2) without
losing deposits, commanders or keys. Pick the section for the version you run
now; each one is complete on its own.

Commanders change nothing in RhinoSpotter. Their keys, upload tokens and team
downloads keep working across every step below.

## Which version do I run?

| You see | You run | Section |
|---|---|---|
| `create_tables.py`, `add_new_commander.py` in the folder; no `deposits_cli.py` | the example before 8.0.0 (`examples/deposits_server` in the plugin repo) | [A](#a-from-the-example-before-800) |
| Server log `update check: 1.0.0 is current` (or 1.1.0, 1.2.0, 1.3.0); from 1.1.0 also the admin page footer `version 1.x.0` | 1.0.0 to 1.3.0 | [B](#b-from-100-to-130) |
| Log `update check: 1.4.0 is current`; admin page `version 1.4.0` | 1.4.0 | [C](#c-from-140-to-150) |
| Log `update check: 1.5.0 is current`; admin page `version 1.5.0` | 1.5.0 | [D](#d-from-150-to-160) |

`upgrade` always takes the database straight to the newest schema, from any
older one. There is no need to stop at 1.3.0 or 1.4.0 on the way.

## Before you start

- SQLite 3.35 or newer under the server's Python (1.5.0 drops columns):
  `.venv/bin/python -c "import sqlite3; print(sqlite3.sqlite_version)"`
  (Windows: `.venv\Scripts\python.exe`). Python 3.13 for Windows ships 3.45+;
  Debian 12 / Raspberry Pi OS 12 have 3.40. Older: `upgrade` stops with an
  error and changes nothing.
- Note the time. Every update or `upgrade` prints `Backup: <path>`: that file is
  your way back.

## What each release changed in the database

| Release | Database change | Done by |
|---|---|---|
| 2.6.0 | table `map_set` (team maps of plugin 9.0.0); `db_version` = `2.6.0` | `upgrade` |
| 2.5.2 | none | - |
| 2.5.1 | none | - |
| 2.5.0 | table `seen` (seen materials of plugin 8.7.3); `db_version` = `2.5.0` | `upgrade` |
| 2.4.2 | none | - |
| 2.4.1 | none | - |
| 2.4.0 | none | - |
| 2.3.0 | none | - |
| 2.2.0 | `commander.added_time` (empty for commanders from before), `commander.gets_blacklisted` (0); `db_version` = `2.2.0` | `upgrade` |
| 2.1.3 | deposits with more than 6 rigs get 6, each a new rev; uploads with 7 or more are stored with 6 | `upgrade` |
| 2.1.2 | none; `terrain` gets a row per new word with its first upload | - |
| 2.1.1 | none | - |
| 2.1.0 | table `blacklist`; `db_version` = `2.1.0` | `upgrade` |
| 2.0.1 | none | - |
| 2.0.0 | tables `admin_login`, `admin_session`; `db_version` = `2.0.0` | `upgrade` |
| 1.0.0 | `deposit.planet_radius`, `rev`, `system_address`, `mined_again_time`; duplicate rows merged; table `upload_token` | `upgrade`, server start |
| 1.1.0 | `deposit.deleted_time`, `commander.role`; table `setting` | `upgrade`, server start |
| 1.2.0 | `deposit.terrain`, `deposit.depleted_by_id`, `commander.deleted_time` | `upgrade` |
| 1.3.0 | `commander.trial_until` | `upgrade` |
| 1.4.0 | none | - |
| 1.6.2 | none (log files in `logs/`) | - |
| 1.6.1 | none | - |
| 1.6.0 | no schema change; `deposit.planet_radius` filled from the body's other deposits; duplicates within 100 m marked deleted once (`setting` `dedupe_done`); `db_version` = `1.6.0` | `upgrade` |
| 1.5.0 | tables `role`, `terrain`; `commander.role` -> `role_id`, `deposit.terrain` -> `terrain_id`, `deposit.system_address` -> `system.address`; `body` gets `system_id` and `journal_id` (journal BodyID); `system.name` and `body.name` no longer unique; `setting` `db_version` = `1.5.0` | `upgrade` |

From 1.5.0 on, `setting` `db_version` says which schema a database has:

```
sqlite3 ed_deposits.db "SELECT value FROM setting WHERE name = 'db_version'"
```

No row: the database is from before 1.5.0.

## A. From the example before 8.0.0

The old example has no update script. Install the release next to it and move
the database over.

1. Stop the old server (Ctrl+C in its window, or stop its service).
2. Copy the old `ed_deposits.db` somewhere safe (a second copy, by hand).
3. Download the newest release zip from
   https://github.com/Fumlop/EDRhinoSpotterTeamServer/releases/latest and unpack
   it into a new folder, e.g. `deposits_server_new/`.
4. Copy the old `ed_deposits.db` into that new folder.
5. In the new folder run `./install.sh` (Linux / Pi) or `install.bat` (Windows).
   It sets up `.venv`, writes `.env` with a new admin password and runs
   `deposits_cli.py upgrade` on the database: a backup in `backups/` first, then
   every column and table listed above, duplicate rows merged.
6. Read the `upgrade` output. Expect lines like
   `Merged duplicates: 3 rows removed, 120 deposits, 120 given a rev` and
   `db_version: before 1.5.0 -> 1.5.0`. An error line: stop here, see
   [If something goes wrong](#if-something-goes-wrong).
7. Start: `./run_server.sh` or `run_server.bat`. The server listens on
   `127.0.0.1:9000` (`PORT` in `.env`).
8. Check: open `http://127.0.0.1:9000/health` (answers `{"status":"ok"}`) and
   the admin page `http://127.0.0.1:9001/` (password: `ADMIN_PASSWORD` in `.env`).
   The commanders are there with their old keys.
9. If your https proxy or tunnel pointed at another folder's port, point it at
   this server's `PORT`. The URL the commanders use stays the same.

## B. From 1.0.0 to 1.3.0

1. Run `./update.sh` (Linux) or `update.bat` (Windows) in the server folder.
   Under systemd or another service manager: stop the service first, run the
   update, start the service. On 1.0.0, use the manual route below: its
   updater stops the server before the download, and its `update.bat` can run
   lines of the new copy that replaced it (both fixed in 1.1.0).
2. The update downloads the newest release, stops the server, backs up the
   database, copies the new files (keeps `.env`, the database and `backups/`),
   runs `upgrade` and starts the server again. Its output shows the `upgrade`
   lines (as in A, step 6).
3. Check the newest file in `logs/` for `update check: <version> is current`.
4. Check `/health` and the admin page (A, step 8). The admin page footer shows
   `version 1.5.0`.

Manual route (any version): stop the server; download and unpack the newest
release over the server folder (keep `.env`, `ed_deposits.db`, `backups/`); run
`install.sh` / `install.bat`; read the `upgrade` output; start the server.

## C. From 1.4.0 to 1.5.0

1.5.0 moves data between tables (#12, #13) and adds `body_id` matching. Steps
as in B; what to look for in the `upgrade` output:

```
Added commander.role_id
Added deposit.terrain_id
Rebuilt system
Systems: 41 addresses filled, 0 same-named systems split off, 0 deposits moved to them
Rebuilt body
Bodies: 121 given their system, 0 split off per system, 0 deposits moved to them
Moved and dropped deposit.system_address
Moved and dropped deposit.terrain
Moved and dropped commander.role
db_version: before 1.5.0 -> 1.5.0
Merged duplicates: 0 rows removed, 526 deposits, 0 given a rev
```

- `Systems: N addresses filled`: N systems got their `system_address` from
  their deposits.
- `same-named systems split off` above 0: one system name had deposits with two
  different addresses (two real systems of the same name). Each now has its own
  row; nothing is lost.
- `Bodies: N given their system`: every body is tied to its system row.
  `split off per system` above 0 goes with the split systems above.
- `Commanders without a known role set to user: N`: only when a role other
  than `user` / `admin` was in the database (hand-edited).
- `Systems: N deposits joined the system of their address under another name`:
  one address was stored under two system names (a renamed system). Those
  deposits now show the first name.
- The schema steps (every line above `db_version`) run in one transaction:
  either all of them are done, or none and the database is as before. The
  merge of duplicates runs after it; a second `upgrade` repeats it safely.

Your own SQL or scripts on the database: `deposit.system_address`,
`deposit.terrain` and `commander.role` are gone. Join `system.address`,
`terrain.name` and `role.name` instead (schema: README, Database schema).

## D. From 1.5.0 to 1.6.0

Run the update (`./update.sh` or `update.bat`); it runs `upgrade`. New lines in
its output:

```
planet_radius taken from another deposit of the same body: 412
db_version: 1.5.0 -> 1.6.0
Merged duplicates: 0 rows removed, 0 deposits, 0 given a rev
70 groups, 74 deposits deleted, once (setting dedupe_done); list: /srv/deposits_server/dedupe-20261215-101500.log
```

- `planet_radius taken ...`: deposits uploaded without a radius got their
  body's; each has a new rev, so every commander downloads them once.
- `... deposits deleted, once`: duplicates (same body + material within 100 m; from 2.0.0 on 120 m)
  marked deleted; the log lists kept and deleted ones. Commanders remove theirs
  with Settings > Remove bookmarks deleted on server. Details and undo:
  [DEDUPE.md](DEDUPE.md). A second `upgrade` does not run it again.

## If something goes wrong

- **The server does not start** and the log says `run "python deposits_cli.py
  upgrade" first` with a list: `upgrade` did not run or failed. Run it by hand
  in the server folder (`.venv/bin/python deposits_cli.py upgrade`, Windows
  `.venv\Scripts\python.exe deposits_cli.py upgrade`) and read its output.
- **`upgrade` ends with an error**: nothing of its migration was kept. Send the
  output, `server.log` and the newest file in `logs/` (names commanders) to the issue tracker
  (https://github.com/Fumlop/EDRhinoSpotterTeamServer/issues).
- **Back to the old version**: stop the server; copy the backup `upgrade`
  printed (`Backup: backups/ed_deposits-<UTC time>.db`, or in `backups/` the
  newest file older than the update) over `ed_deposits.db`; put the old
  release's files back (unpack its zip from the releases page); start the
  server. Not a newer file in `backups/`: the server backs up every
  24 h (up to 2.1.0 also at every start), so that one is of the new version. Deposits uploaded after the update are
  lost on the server; RhinoSpotter sends a bookmark again only when it changes,
  or when the commander deletes `upload_data.json` (plugin docs/UPLOAD.md).
- A release before 2.0.0 does not start on a 2.0.0 database ("run upgrade"): restore the backup as
  above. Logins of further admins made after the update are lost with it.
- A release before 2.2.0 does not start on a 2.2.0 database ("run upgrade"): restore the backup as above.
- A release before 2.1.0 does not start on a 2.1.0 database, and knows no blacklist: going back shares the
  deposits in those systems.
- Never run an old release's `install` or `upgrade` on a 1.5.0 database: a
  1.4.0 server refuses it with "run upgrade", and 1.4.0's `upgrade` adds empty
  old columns, so roles and terrain go missing. Restore the backup instead.

## Commanders (RhinoSpotter plugin)

Nothing to do for an upgrade. For a new setup, or when uploads fail after a
server move:

- The server URL ends in `/submit`: `https://deposits.example.org/submit`. Without
  it the server log shows `"POST / HTTP/1.1" 404 Not Found`.
- `https://` straight to the uvicorn port (no proxy) shows `WARNING: Invalid HTTP
  request received.` in the server log: use the proxy's https address, or
  `http://127.0.0.1:9000/submit` on the server PC itself.
- RhinoSpotter 8.1.2 also takes `body_id` from the team download; older
  plugins ignore it.
