# Changelog

## 3.0.2

No database change.

- Admin page **Backups** in the menu: the list of copies and *Back up now* (back to this page after it), no longer on the control room; the *Backup missing* banner stays on both.
- Admin page **Log** (main login only, not in an invited admin's menu): the last 500 lines of the newest file in `logs/`, read from its last 256 KiB, newest on top; *Refresh* loads it again.
- Tests: `e2e/statistics_e2e.py` 21/21 (check 8 no login for both pages, check 9 Log page: newest file, byte and line caps, cut line, escaping, Refresh; 37 materials as in the plugin, was 38); `e2e/deposits_server_e2e.py` (26 Backups and Log pages, 31 invited admin).

## 3.0.1

No database change.

- Maps page: without a search the 20 newest uploads (`NEWEST`, as Deposits), a note says to search for the rest; a search lists up to `LIST_MAX` as before. Column *Centres* dropped.
- Control room: cards *Bodies* (bodies with a live deposit, hover text) and *PML Maps* (live map sets, links to Maps) next to *Deposits*.
- Tests: `e2e/map_server_e2e.py` 26/26 (check 22 new); `e2e/deposits_server_e2e.py` 270/272 (check 14 fails with EDMC open: its upload timer writes the live files).

## 3.0.0

No database change.

**Added**

- Admin page **Maps**: every commander's map set by system, filtered by system or body and by who shared it; points, centres (location and border), saved and uploaded time. *Delete* marks the set deleted with a new map rev: teammates' plugins drop it at the next download.

**Changed**

- Only the admin deletes a map set: `points: []` is skipped (`map_counts` `skipped`, log "points not a list of 1 to 4000"); a resend of a set the admin deleted is skipped (log "deleted by the admin") and the set stays deleted, as deposits. Plugin 9.0.0 never sends `[]`; a set deleted by `[]` under 2.6.0 stays deleted the same way.

**Tests**

- `e2e/deposits_server_e2e.py` 272/272 (check 18 reads the panel line without the plugin 9.0.0 maps part). `e2e/map_server_e2e.py` 25/25: `[]` skipped (10, 12); a centre freed by the owner's set without it (11); admin Maps page and Delete (20); a resend of the deleted set skipped, list filtered by commander (21); log (19).

## 2.6.0

Database change: table `map_set` (the update runs `upgrade` and backs up the db first).

- Team maps (plugin 9.0.0): a commander's driven ground on one body comes in `"maps"` beside `"deposits"`: the drive points of all their maps there (`[lat, lon]`, kept to 6 decimals) and the centre + border of each mining location they set one on. One row per commander and body in table `map_set`; a newer upload replaces it, an older `saved_at` is ignored, `points: []` deletes it.
- A centre at a body + location belongs to the first commander who sent one. Another commander's centre there is dropped from their set (`map_counts` `centres_skipped`, log "centre set by <name>"); their points are stored. The owner's `[]`, or a set without that centre, frees the location; so does disabling or deleting the owner (their points stay downloaded, as their deposits).
- Each set keeps `first_rev`, the map rev of its first upload, also after `[]`: plugins paint sets in that order so duplicate points drop out of the later set only.
- Teammates get the sets in pages after `"maps_after"`, on a counter of their own (`map_rev`): at most `MAP_PAGE` (50) sets and `MAP_PAGE_CHARS` (200,000) characters of points and centres a page, a bigger set alone. `"mine": true` on the asker's own sets; deleted sets with `"deleted": true`, left out of a full download. Blacklisted systems as for deposits; a system taken off the blacklist sends its live sets again.
- Every 200 answer has `"features": ["seen", "seen_owner", "maps"]` and `map_rev`; plugin 9.0.0 sends maps only then. Plugins up to 8.7.3 send no `"maps"` and get the same answers as from 2.5.2 plus those two keys.
- `"maps"` not a list, or `"maps_after"` not a number: logged and ignored. Over 50 sets in one request: 413. New settings `MAX_POINTS` (4000 a set), `MAP_SETS_PER_DAY` (1000 new sets per commander in 24 h, 429 above), `MAP_PAGE`, `MAP_PAGE_CHARS`.
- Map sets are not shown on the admin pages.
- A number past about 1e308 in a posted latitude, longitude or border (as an integer) gave 500 for the whole batch; the entry is now skipped as out of range. Deposits too.
- Tests: `map_server_e2e.py` (new, premise `map_server.md`) 22/22; `seen_server_e2e.py` 19/19 (2, 4: db_version 2.6.0, features); `deposits_server_e2e.py` 271/272 (2, 3b: db_version 2.6.0; check 14 fails with EDMC open); `update_e2e.py` expects the db_version of the checkout (was 2.2.0 written in, failing since 2.5.0), not rerun.

## 2.5.2

No database change.

- Seen materials: the first commander to upload a set for a body and location owns it. A set of another commander there is skipped (`seen_counts` `skipped`, log "location seen by <name>") until the owner empties it with `[]`; then the next uploader owns it. A wrong set is reported to the admin by hand.
- Download: a seen row of the asking commander carries `"mine": true`. A change at a location gives every live row there a new seen rev, so a teammate's next download carries the whole set.
- `"features"` adds `"seen_owner"`: plugin 8.7.3 syncs seen materials only with it (2.5.0 and 2.5.1 get none).
- The plugin side is RhinoSpotter 8.7.3 (2.5.0 and 2.5.1 named it 8.8.0).
- Tests: seen_server_e2e 4 (features), 7 (whole set in the download), 9a, 9, 9b (owner), 13 (`mine`); 19/19. deposits_server_e2e 272/272 (18: the panel line may end in the seen count, download pages counted without the seen ones).

## 2.5.1

- Bromellite is no surface material any more (as plugin 8.7.3): a deposit or seen set with it is skipped with "not a surface material"; out of the worth table. No database change; none was ever stored (Lightsail 2026-12-21: 0 deposits, 0 seen).
- Tests: deposits_server_e2e 21 and seen_server_e2e 10 send a Bromellite one and see it skipped.

## 2.5.0

Database change: new table `seen`; run `upgrade` (the server refuses the old db and names it). No change needed in the plugin: plugins before 8.8.0 send and get what they did before.

- Seen materials (plugin 8.8.0): a commander's materials seen at a mining location without a bookmark come in `"seen"` beside `"deposits"`, one set per body and location. The server keeps one row per material in table `seen`; a newer set of the same commander and location replaces the older one (dropped materials marked deleted, `[]` removes all), an older `saved_at` is ignored. A note is not sent; unknown keys are ignored.
- Teammates get the seen materials in pages after `"seen_after"`, on a counter of their own (`seen_rev`): a plugin that updates later still gets every row stored before. Blacklisted systems and deleted rows as for deposits; a system taken off the blacklist, or a commander given `gets_blacklisted`, gets its live seen rows sent again.
- Every 200 answer has `"features": ["seen"]`; plugin 8.8.0 sends seen materials only then. `"seen"` not a list, or `"seen_after"` not a number, is logged and ignored, never refused; more than 50 seen sets in one request: 413, as for deposits.
- New setting `SEEN_PER_DAY` (2000): new seen rows per commander in 24 h; over it the batch gets 429.
- Seen materials are not shown on the admin pages.
- E2E: `seen_server_e2e.py` (premise `seen_server.md`) 17/17; `deposits_server_e2e.py` 270/272; the 2 misses are check 14, EDMC was open and wrote its live files.

## 2.4.2

No database change. No change in the plugin.

- `/robots.txt` on both apps, no login: `Disallow: /` for every crawler.
- `install_aws.sh` is in the repo root and in the release; `deposits-upgrade` runs the one of the new release.
- E2E: `deposits_server_e2e.py` 270/272; the 2 misses are check 14, EDMC was open and wrote its live files.

## 2.4.1

No database change. No change in the plugin.

- *Deposits* without a filter: the 20 newest uploads, grouped by system as before (was up to 2,000). Any filter or search: every match, up to 2,000.
- *Deposits* with a filter: new column *Amount*, the level the spotter marked (Low, Medium, High, Depleted); empty when none was sent. Body and *Spotted by* are 32 px narrower each to make room; longer names wrap.
- E2E: `deposits_server_e2e.py` 270/272; the 2 misses are check 14, EDMC was open and wrote its live files.

## 2.4.0

No database change. No change in the plugin.

- New page *Statistics*, in the menu below *Deposits*: spots found so far, not depleted, with 4 rigs or more, materials found; per material a bar with the number of spots with 1, 2, 3, 4, 5 and 6 or more rigs.
- Control room: *Find of the day* (FOD), the highest rigs x average price on the newest day (UTC) with a find, and *Latest finds*, the five newest. The prices are a copy of the plugin's (`deposits_stats.WORTH`).
- Control room: the backups are folded. *Backup missing* on top when there is no backup or the newest is more than 1 h late; the card *Last backup* is gone, *Back up now* is in the folded list and in that warning.
- *Spots scouted*: every bar shows its number; the scale and the table below are gone.
- Accessibility: stronger borders, visible focus on everything, a link past the menu, table heads and the current page named for screen readers, larger boxes to tick, no sideways scrolling at 320 px.
- Removed: *Migration* on the control room, the one-time link by which someone sent their team database, with its pages `/migration` and `/migrate/`. `upgrade` and `import` of `deposits_cli.py` stay. Databases received before stay in `migration/` beside the database; they hold access keys: delete them once used. An nginx `location` for `/migrate/` can go.
- Example names in the documentation and pictures are invented.
- E2E: `deposits_server_e2e.py` 271/271, `statistics_e2e.py` (premise `statistics.md`) 18/18, `spots_chart_e2e.py` 18/18, `new_key_browser.mjs` 15/15, `update_e2e.py` 35/35, `requests_e2e.py` 32/32, `backup_e2e.py` 8/8.

## 2.3.0

No database change. No change in the plugin.

- Control room: *Spots scouted*, a chart of the spots marked over time, below the status cards. Ranges *12m* (per month), *6m* and *3m* (per week), *1m* (per day), *1d* (per hour); at first 3m. Counted by the time a spot was marked, in UTC, or uploaded when that is missing. Deleted deposits are not counted.
- E2E: `deposits_server_e2e.py` 278/278, `spots_chart_e2e.py` (premise `spots_chart.md`) 18/18, `new_key_browser.mjs` 15/15, `update_e2e.py` 35/35, `requests_e2e.py` 32/32, `backup_e2e.py` 8/8.

## 2.2.0

Database: `commander.added_time`, `commander.gets_blacklisted`, `db_version` 2.2.0 (`upgrade`, run by `update` and `install`). No change in the plugin.

- One-time key links open at the team server (`TEAM_URL`, path `/key/`), no longer at the address of the admin page, which they gave away to every new commander. Links made before the update no longer open: *New link*. A proxy that forwards only `/submit` must also forward `/key/`.
- Without `TEAM_URL` in `.env` there are no links: the admin page shows a new key once, whatever address it is open at. Before, that was so only on `127.0.0.1`, and links were made without `TEAM_URL`, too.
- Commanders page: a table with name, date added, role (drop-down), *Blacklist-System* and *New key*; everything else unfolds under the name. No part of a key is shown any more, and *show* is gone: a lost key is replaced.
- *Blacklist-System*: a commander with it ticked also downloads deposits in blacklisted systems, those stored before with the next download. Off for everyone after the update.
- The date added is empty for commanders from before this release.
- The token of a key link does not get into the server log.
- E2E: `deposits_server_e2e.py` 278/278, `new_key_browser.mjs` 15/15, `update_e2e.py` 35/35 (also from 2.1.2), `requests_e2e.py` 32/32. The other harnesses were not run for this release.

## 2.1.3

Database: deposits stored with more than 6 rigs get 6 (`upgrade`, run by `update` and `install`). No change in the plugin.

- Rigs: a deposit sent with 7 to 99 rigs is stored as 6, from the plugin, a JSON upload and `import`. A spot fits 6; higher counts were measured (Rhino Atlas import) or counted by single players. Over 99 still refuses the entry. A spotter sending the same high count again changes nothing (no new rev); lowering it is stored as before.
- `upgrade` caps deposits stored before with more than 6, each with a new rev, so plugins download the 6. The server does not start on a database that still has them and names `upgrade`.
- A plugin that downloaded a higher count before keeps it until RhinoSpotter 8.2.4, which stores at most 6.
- E2E: `rigs_e2e.py` (premise `rigs.md`) 10/10 with plugin 8.2.3, control on 2.1.2. `deposits_server_e2e.py` 272/272; checks 26 and 34 now expect 6 where they send 7.

## 2.1.2

No database change. No change in the plugin.

- Terrain: every word the plugin sends is stored and handed out, so *too rough to land* (RhinoSpotter 8.2.3) reaches the team, and later terrains need no server update. Before, all but `flat` and `hills` were stored as not set. A word is 1 to 10 letters a-z; anything else is still stored as not set.
- A bookmark sent as too rough to land before this update keeps "not set" here until its spotter changes it once more. RhinoSpotter 8.2.2 and older get the bookmark, but not that terrain.
- E2E: `terrain_e2e.py` (premise `terrain.md`) 10/10 with plugin 8.2.3 and 8.2.2. The other harnesses were not run for this release.

## 2.1.1

No database change. No change in the plugin.

- Backups: a server start makes one only when the newest copy is 24 h old (`BACKUP_HOURS`) or there is none. Before, every start made one: an update left two copies a second apart, and restarts pushed older ones out of the 14 kept.
- A failed backup leaves no incomplete file in `backups/`.
- E2E: `backup_e2e.py` (premise `backup.md`) 8/8. The other harnesses were not run for this release.

## 2.1.0

Database: new table `blacklist`, `db_version` 2.1.0 (`upgrade`, run by `update` and `install`). No change in the plugin.

- *Blacklist* in the admin page: systems by name, system address or both, whose deposits no player gets. Uploads from there are kept for admins only, marked BLACKLISTED on the Deposits page. Who already downloaded one keeps it. Taken off the list, everyone gets them with the next download.
- E2E: check 36 (blacklist), `new_key_browser.mjs` check 9, `update_e2e.py` also from 2.0.1. `deposits_server_e2e.py` 272/272 with plugin 8.2.2, `new_key_browser.mjs` 14/14, `update_e2e.py` 18/18, `import_e2e.py` 10/10, `dedupe_e2e.py` 26/26.

## 2.0.1

No database change.

- Deposits page: fixed column widths, the same in every system, and a fixed width for the system name. Before, each system's table had widths of its own, so a long name moved all columns beside it. Room for names as `Col 285 Sector QD-I c10-16 ABC 1 c` and commanders of 20 characters; longer ones wrap.
- E2E: `new_key_browser.mjs` check 8 (columns at windows of 2200, 1440 and 700 px), 13/13; `deposits_server_e2e.py` 264/264, `update_e2e.py` 12/12.

## 2.0.0

Database: new tables `admin_login` and `admin_session`, `db_version` 2.0.0 (`upgrade`, run by `update` and `install`). New package: segno (QR code).

- Further admins with a login of their own: *Make admin*, then *Login link* on the commander's card gives a one-time link (24 h); behind it the person sets a password and, optionally, scans a QR code for an authenticator app. Only the main login makes links and backups, changes roles, and disables or deletes admins. The log names who changed what.
- Admin page: a login page in place of the browser's password box (Basic auth is gone; scripts that sent it must log in at `/login`). A login lasts 24 h, also over a server restart; it ends with *Log out* or a new `ADMIN_PASSWORD`.
- Optional authenticator code (TOTP): `deposits_cli.py totp` makes the key, `ADMIN_TOTP` in `.env` turns it on. Asked on a second page after the password. Each code works once.
- Commanders on a page of their own (`/commanders`), filter All / Admins / Users; the control room shows how many. On top *Invite a commander*: name, *Full member* or *Trial: upload only*, then a one-time link to send (24 h, *Copy* button). Opened in a browser it shows the access key once; the admin does not see it. The card says LINK NOT OPENED until then, with *New link*. *New key link...* on a card replaces a key the same way; the old key and its upload token stop at once. With the admin page open on `127.0.0.1` (also through an SSH tunnel) nobody else could open a link: there the page shows the key, as before.
- `install`: the new admin password is shown at the end of the first setup, with the reminder to save it (not when the output of `install.sh` goes to a file: there the place in `.env`). Over SSH also the tunnel command for the admin page.
- Deposits page: filter All / Active / Depleted / Deleted, Gold / Silver / Bronze, and a *From* date; columns *Rigs*, *Lat, Lon* and *Depleted* (day of the mark). Medals as in the plugin (4 rigs bronze, 5 silver, 6+ gold) on the system line, the location and the deposit.
- Same body and material within 120 m is one deposit (before: 100 m), for uploads, `import` and `dedupe`. Stored deposits are not joined by it. RhinoSpotter up to 8.2.2 keeps 100 m: who marks a spot 100 to 120 m from a teammate's gets that one as a second bookmark.
- `TEAM_URL` in `.env`: the server address your commanders enter. The page behind a key link then shows it beside the key, each with a *Copy* button.
- *Upload link* on the control room (main login): a one-time link, 24 h, by which someone sends their team database without a login. Checked and kept in `migration/`, not loaded.
- Guess limit: 10 wrong logins per address (IPv6: per /64) and 100 of all addresses in 10 min. Before, a faked `X-Forwarded-For` gave unlimited guesses on a request from the same machine (a proxy there, or the SSH tunnel), and 10 wrong guesses through a proxy locked out the admin too. Now whoever is logged in stays in, and the server machine itself is exempt from the 100.
- Depleted marks are taken off by the server 40 days after they were set (at start and every hour), and one that old in an upload is ignored. Before, only a ton mined there cleared a mark: each plugin took it off after 40 days, uploaded that without effect, and got the mark back with the next full download.
- Full download (new server URL or new key) without the deposits deleted before; later downloads list newly deleted ones as before. A deleted deposit is sent without its Depleted mark. Before, the mark of a deleted duplicate landed on the plugin's bookmark of the kept one at each full download; the plugin took it off after 40 days and uploaded a bookmark nobody had touched.
- Server log: each login, logout and wrong login with its address.
- `ADMIN_PROXY`: the https proxy in front of a public admin page; needs `ADMIN_TOTP`, accepts only https. Without it, a request with proxy headers is refused (403): an admin page that was reachable through Caddy or a Cloudflare Tunnel against the README stops working until both are set; the log names the reason. [README.md](README.md#admin-page-on-the-internet).
- A malformed `Origin` header gives 403 (before: error 500). Forms over 16 KB refused before the login; `X-Content-Type-Options`, and HSTS over https.
- The login check reads the path from the request line, not from a URL built with the `Host` header.
- E2E: `update_e2e.py` (real update from 1.5.0 and 1.6.2 with both install scripts, 12/12), check 35 (deleted deposits in the download, two PCs of one commander), check 34 (Deposits page: filters, medals, 120 m), check 31 also invite, new key and key link, `new_key_browser.mjs` (the same in headless Edge, 10/10), check 33 (database by upload link), check 32 (marks 40 d old), check 31 (one-time links), check 30 (proxy played by the test, no real nginx), check 26 with the login page. `deposits_server_e2e.py` 264/264 with plugin 8.2.2, `requests_e2e.py` 32/32, `import_e2e.py` 10/10, `dedupe_e2e.py` 26/26. `install.bat` run as a first setup by hand; `install.sh` only in Git Bash on Windows, not on Linux.

## 1.6.2

No database change.

- Log files with limits: `logs/server-<date>.<n>.log`, a new file each day and after 10 MB; 14 days and at most 14 files (140 MB) kept. `LOG_DAYS`, `LOG_MB`, `LOG_DIR` in `.env`. Before: `server.log` without a limit after `update.sh`; no file on Windows or when started by hand.
- Output redirected to a file (`server.log` after `update.sh`) gets only the start and a crash. Terminal, pipe, systemd journal and the window `update.bat` opens show every line as before. An old `server.log` is kept; delete it when you no longer need it.
- E2E: check 29 (size, age, count, a file held open, restart, midnight, `LOG_DIR` not writable, pipe), check 25 (after `update.bat` requests are logged in `logs/`). Linux not run. `deposits_server_e2e.py` 186/186, `import_e2e.py` 10/10.

## 1.6.1

No database change.

- Whitespace around the access key (a space or newline pasted along) is trimmed; before, the key was refused.
- Refused key: a second log line with its length and whitespace count after the trim, never the key: `submit: refused key has 65 characters, 1 whitespace`. Access keys are 64 characters (old ones 32), upload tokens about 140; 65 and 1 = a space or line break inside the key.
- Release check every 24 h (before: 7 days). `UPDATE_CHECK_DAYS` in `.env` still overrides it.
- E2E: check 12 covers keys with whitespace around and inside, cut, wrong, empty and not a string. `deposits_server_e2e.py` 177/177.

## 1.6.0

Run `upgrade` (the update does): it fills radii and removes duplicates once. [docs/MIGRATION.md](docs/MIGRATION.md#d-from-150-to-160), [docs/DEDUPE.md](docs/DEDUPE.md).

- One body, one radius: a deposit uploaded without `planet_radius` takes the radius of another deposit on its body; an upload with one fills every deposit of the body that has none (new rev each, downloaded). 100 m matching uses the body's radius when the upload has none (before: only the same lat/lon to 4 decimals, so uploads from bookmarks without a radius stored duplicates). `upgrade` fills existing rows once.
- `deposits_cli.py dedupe [--apply]`: deposits of one body + material within 100 m listed (kept / deleted, distance) on screen and in `dedupe-<UTC time>.log` beside the db. Kept: active over depleted, then most fields set, then oldest. `--apply` (server stopped): backup, the others marked deleted with a new rev, then the kept one a new rev; clients get `deleted: true` and remove them with Settings > Remove bookmarks deleted on server.
- `upgrade` runs `dedupe --apply` once (`setting` `dedupe_done`) after the radius fill; removed again in a later release. Its hard merge of duplicates now only takes rows without `rev` (data from before 1.0.0, never downloaded).
- `db_version` `1.6.0`: the server refuses to start until `upgrade` ran. `upgrade` refuses while the server answers on `PORT` (it now writes revs).
- E2E: `e2e/dedupe_e2e.py` (premise `e2e/dedupe.md`): a server filled with the plugin's live bookmarks, dry run, backup, apply, client download and removal, full download again, re-import. `deposits_server_e2e.py` 171/172 (check 27 expected `upload_data.json` version 2; plugin 8.2.0 writes 3, expectation fixed after the run), new check 22c (body radius); checks 7 and 10 allow a new rev on rows 2+ of one commander's bookmarks map to and wait until every bookmark is sent (idle checks every 0.5 s hit the 120/min limit); check 9 premise linear in the bookmarks (hung at 2571). `dedupe_e2e.py` 26/26.

## 1.5.0

Run `upgrade` (the update does): it moves data between tables. Step by step: [docs/MIGRATION.md](docs/MIGRATION.md).

- Lookup tables `role` and `terrain`: `commander.role` -> `role_id`, `deposit.terrain` -> `terrain_id` (#12).
- `system_address` on `system.address` (UNIQUE), no longer on every deposit (#13). `system.name` is not unique any more: same-named systems with different addresses get one row each (before: told apart per deposit). `upgrade` splits a name whose deposits carry 2+ addresses.
- `body_id` (journal BodyID, RhinoSpotter 8.1.1+): stored on `body.journal_id`, 0..10000; `body` gets `system_id`, UNIQUE(system_id, journal_id), name not unique. A body is found by system + body_id when sent, by name otherwise; a missing body_id or address is filled by the first upload that has one and raises rev. The download carries `body_id`. RhinoSpotter 8.1.2 uploads every bookmark once more (body_id joined its checksum): each known deposit gets its body_id and a new rev, so teammates download the team once more; no duplicates.
- An upload without `system_address` (plugins before 8.0.0, imports) matches a deposit on any same-named system's body.
- `setting` `db_version` (`1.5.0`): written by `init` and `upgrade`; the server refuses to start while `upgrade` has work and lists it.
- `upgrade` runs its schema changes in one transaction (explicit BEGIN; pysqlite committed before each DDL).
- README: the URL ends in `/submit` (`"POST / HTTP/1.1" 404` without it); `https://` straight to uvicorn logs `Invalid HTTP request received`; schema and SQL route for 1.5.0. `docs/MIGRATION.md`: from the old example, 1.0-1.3, 1.4.
- E2E `deposits_server_e2e.py` exits with the right command when imported (`uvicorn deposits_server_e2e:app`); check 0 names how to make the venv. New checks 3b (real 1.4.0 db upgraded, download equal before and after), 22 (address-less upload on a split name), 22b (body_id), 27 (plugin 8.1.2 takes body_id). `deposits_server_e2e.py` 169/169, `requests_e2e.py` 32/32, `import_e2e.py` 10/10.

## 1.4.0

- Migration: `deposits_cli.py import FILE [--check]` takes a JSON list of deposits (the `/submit` entry format, `commander` = spotter) through the upload's checks and 100 m matching, in one transaction. Missing commanders are added and their keys printed; a disabled or deleted spotter stays so, with a note; upload limits (250 a day, 120 a minute) do not apply; bad entries are skipped with their number and reason; counts at the end; the same file again changes nothing. `--check` writes nothing. Backs up first; refuses while the server answers on `PORT`.
- Backups start with uvicorn, not when `deposits_server` is imported (a CLI import made a backup before).
- README: Porting your own data (import, `/submit`, SQL + `upgrade`) and the database schema.
- E2E: `e2e/import_e2e.py` 10/10 (premise `e2e/import.md`).

## 1.3.0

- Admin UI redesigned (dark "control room"): side bar (Control room, Commanders, Deposits, Backups), status cards, one card per commander, systems as folding lines with their materials, delete confirmations behind "Delete...". Still server-rendered, no script, no fonts or files from outside (CSP unchanged); works at phone width.
- Trial, upload only: when adding a commander, "Team download" now, after 3 / 7 / 14 / 30 / 90 days, or when I allow it. During the trial their uploads are stored and go to the team; answers carry no `rev`, so RhinoSpotter 8.0.0+ asks for no download. The date passing or "Allow download now" ends it; the plugin then downloads from rev 0 by itself. `commander.trial_until` (`upgrade` adds it); `deposits_cli.py list` shows the trial end.
- README rewritten: quick start, the admin page with pictures (`docs/`), reference below. `e2e/make_docs_images.py` remakes the pictures from a scratch server.
- E2E: `e2e/requests_e2e.py` 32/32 (trial 25-28, rendered pages 29); `e2e/deposits_server_e2e.py` 155/155 (check 28: plugin 8.1.0 on trial, downloads after Allow at its next start).

## 1.2.0

- Terrain (`flat` / `hills`) stored from the spotter's upload, sent in the download; a teammate's is ignored; an upload without it (plugin before 8.1.0) keeps the stored one; another value is stored as none. #2
- `depleted_by`: the commander who set the Depleted mark; cleared with the mark; sent while the mark is on. #2
- Download entries carry `id`. A request with `"features": ["deleted"]` gets deleted deposits with `"deleted": true` and their fields; without it they stay out. #1
- Admin UI: delete a commander (type the name). Key and tokens stop working, the row stays hidden so their deposits keep `spotted_by`; adding the name again brings them back with a new key. `deposits_cli.py list` shows `deleted`.
- `upgrade` adds `deposit.terrain`, `deposit.depleted_by_id`, `commander.deleted_time`.
- Admin UI: enable/disable and role refuse a deleted commander (404).
- Works with RhinoSpotter 8.1.0 (team flag, deleted flag, hide list) and with older plugins (no `features`: deleted deposits left out; no `terrain`: stored one kept).
- E2E `e2e/requests_e2e.py` 27/27; `e2e/deposits_server_e2e.py` 153/153 (check 27: plugin 8.1.0).

## 1.1.0

- Admin UI on its own port (127.0.0.1:9001 by default, `ADMIN_HOST`, `ADMIN_PORT`), password `ADMIN_PASSWORD` (12+ characters; off without one; `install` sets one in a new `.env`): commanders (add with key shown once, disable, enable), status, back up now, find and delete deposits (one, or all of a commander after typing the name). Basic auth; 10 wrong passwords per address lock it for 10 min; POSTs only from its own page (Sec-Fetch-Site, else Origin); not frameable. A short password, an `ADMIN_HOST` that is not loopback/LAN (0.0.0.0 included) or a taken port keep only the admin UI off, with an ERROR line.
- Deleted deposits (`deleted_time`; `upgrade` adds the column): out of the team download; a resend counts as `same` and does not bring them back; a live deposit within 100 m wins over a deleted one. Teammates' copies stay until the plugin learns "deleted on server" (EDRhinoSpotter #51).
- Commander role `user` or `admin` (`role`; `upgrade` adds it, existing ones `user`; `deposits_cli.py add --admin`, admin UI button). Uploads and downloads are the same for both; kept for a later hosted admin login.
- Upload token signed: base64url JSON `name`, `role`, `exp` + HMAC-SHA256 (secret in the new `setting` table, made on first use), about 150 characters. Uploads still look the token up in the db (disable acts at once); `deposits_util.read_token()` reads name and role for a later admin login. Plugin 8.0.0 stores it as before.
- First start without a database creates it (tables, lookups, owner-only); before, the server stopped and left an empty file. A db of another program is left alone; a missing `DEPOSITS_DB` folder stops the start with one line.
- Update (`update.sh` / `update.bat`): downloads before it stops the server (a failed download changes nothing); stops only a server that answers `/health` (a stale `server.pid` naming another process stops the update instead); backs up the db before copying; zip entries with `..`, `\` or a drive letter skipped; the server is started again when the install fails; `update.bat` on one line.
- `server.pid`, release check and admin UI start with uvicorn, not on import; `server.pid` is removed on a clean stop; the release check survives any error.
- `python-multipart` in requirements.txt (admin forms).
- E2E moved into this repo: `e2e/deposits_server_e2e.py` drives the RhinoSpotter plugin (`PLUGIN_DIR`); not in a release download. 141/141.

## 1.0.0

First release as its own repository. Until now it was `examples/deposits_server` in
[EDRhinoSpotter](https://github.com/Fumlop/EDRhinoSpotter); the history came along.
Works with RhinoSpotter 8.0.0 and with older plugins (access key on every upload).

- One row per deposit (same body + material within 100 m, same `system_address` when both have one); the first uploader is the spotter.
- Upload tokens: the access key gets a token valid 42 days; disable stops key and tokens.
- Team download: `after` / `rev`, 200 deposits per answer, gzip.
- Depleted: set by anyone; cleared when a commander sends `mined_again_at` newer than the mark.
- Limits: 50 entries and 256 KB per request, 120 requests per minute per key, 250 fresh new deposits per commander per 24 h; plausibility (surface materials, dates 2014-12-16 to 24 h ahead UTC, ranges, names up to 64 characters).
- Backups into `backups/` at start and every 24 h, 14 kept; `deposits_cli.py backup`.
- Settings in `example.env` / `.env`; `install.sh` / `install.bat`; `run_server.sh` / `run_server.bat`.
- Access keys 256 bit; db and backups owner-only on Linux.
- Release check at start and every 7 days (log WARNING); `update.sh` / `update.bat` stop, update, install, start. E2E (plugin repo, check 25) with a local fake release: Windows; Linux not run. `deposits_server_e2e.py` 186/186, `import_e2e.py` 10/10.
