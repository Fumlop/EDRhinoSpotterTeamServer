# E2E: team server 1.5.0 (github.com/Fumlop/EDRhinoSpotterTeamServer), plugin 8.1.2

Harness: `e2e/deposits_server_e2e.py` in this repo, run with the plugin's Python.
Server side: this repo with its venv (`.venv`, `pip install -r requirements.txt`), real `uvicorn`
on 127.0.0.1, real `deposits_cli.py`, `DEPOSITS_DB` in the run folder. Client side: the real
`rs_core.upload.UploadCore` of the RhinoSpotter plugin (`PLUGIN_DIR`, default the EDMC plugins
folder) on a copy of its live db (LOCALAPPDATA = run folder), EDMC's `config` stood in by a dict.
Old schema: the example before 8.0.0 (`git show af87972:<file>`) and release 1.4.0
(`git show v1.4.0:<file>`), each run as shipped.
Run as a script only: imported (`uvicorn deposits_server_e2e:app`) it exits with the right command.
Output: `e2e/out/<harness>/report.txt`, `server.log`, `upload.log`.
Close EDMC first: its 30-min upload check writes the live `upload_data.json` and fails check 14.
Not testable on Windows: owner-only modes (600 / 700) of the db, `.env` and backups; `install.sh`, `update.sh`.

## Ways it can fail

- `init` on an existing db drops the team's data (old `create_tables.py` did).
- `upgrade` on the old db: columns not added, the server then 500s on every
  submit; data lost without a backup; duplicates left; rows without `rev`.
- The old commander key stops working after the upgrade.
- 1.4.0 -> 1.5.0 `upgrade`: terrain, role or system_address lost in the move to
  their tables; two same-named systems (address 7001 / 7002) merged into one,
  so their deposits on the same-named body merge; a body left in the wrong
  system; old columns left; the download after the upgrade differs from the
  one before (id, system, body, address, terrain, spotter, rev); a resend of the
  same entries counted new or changed; no `db_version`.
- `body_id`: the same journal BodyID under another body name a second deposit;
  another BodyID under the same name the same deposit; a body_id sent later not
  stored, not raising rev, not in the download; out of range (10001) stored.
- Same deposit uploaded again (edit, resend, a teammate): a second row.
- A teammate's upload moves the spotter's position, rigs or density, or takes
  over "spotted by".
- A teammate's depleted mark not stored; a later "not depleted" upload clears it.
- `rev` not raised on a change, raised on an unchanged resend, or two rows
  with one `rev` under concurrent posts.
- One bad entry (bad date, missing field, wrong type) 400s or 500s the whole
  batch of 50; the plugin then resends the good 49 forever.
- A disabled key still accepted; an unknown key not 401 (the plugin's
  "check Access Key" line depends on 401).
- A db error leaves a half-written batch (no rollback); a module-level ORM
  cache hands out objects of a closed session on the next request.
- Upload token: not stored by the plugin, never used, renewed by itself (a stolen one
  would never expire), an expired one leaves the plugin stuck on 401, a disabled
  commander's token still accepted; token rows piling up per request; an old plugin (access key only) refused.
- Download: pages lost or stopped early, a teammate's deposit duplicated next
  to an own bookmark, downloads sent back as uploads, depleted not reaching the
  spotter's PC, deposits without radius dropped, a replaced server db (rev
  reset) never downloading again, a commander without bookmarks never asking.
- Plausibility: non-surface materials or impossible dates stored; one key
  filling the db; no backup, or backups piling up without end.
- Hostile input: an inf radius breaking every download, chunked framing past
  the body limit, names that are folder steps or carry control characters,
  integers that overflow SQLite, the API docs open, keys printed by `list`.
- Unknown keys in an entry (`heading`, `terrain`, `system_address`) refused.
- `/health` missing or needing a key.
- A flood from one key, huge batches or bodies exhaust the server (no limits).
- Live db or live upload data touched.
- Update (team server 1.0.0 / 1.1.0): the server updates itself; the check
  never runs, or dies on an error; a download failure leaves the server
  stopped; a stale `server.pid` after a crash kills another process that got
  that pid; the server not stopped before files are replaced; `.env`, db or
  backups overwritten; a zip entry with `..` or `\\` written outside the folder;
  no backup before the install upgrades the db; an up-to-date server updated
  again; no restart after the update.
- First start (team server 1.1.0): no db -> the server stops, or leaves an empty file;
  an existing db of another program or an old example db overwritten; lookups
  (amount, density) missing so the first upload 500s; db not owner-only.
- Admin UI (1.1.0):
  - reachable on the public port or through the proxy path (/ on the main port);
    on without ADMIN_PASSWORD; a short password accepted; the password in a log line;
  - no or wrong password lets a page or a POST through; unlimited password guesses;
  - a POST from another web page (no or foreign Origin) changes data (CSRF);
    the page framed by another site;
  - names with HTML (`<script>`) rendered as markup;
  - add: key not shown, shown again later, or the commander not able to upload;
    a duplicate name 500s;
  - disable / enable: key or upload token still accepted after disable, not again after enable;
  - delete: the deposit still in a teammate's download; its spotter's resend
    makes it again; a delete of the last rev leaves `more` true forever (download
    loops); delete by commander needs no confirmation or hits other commanders;
  - backup button: no file, or the list not showing it;
  - status: counts wrong, deleted ones counted as live;
  - admin writes racing an upload for one rev (second writer without WRITE_LOCK).
- Admin login for a public page (check 30):
  - guesses unlimited with a faked X-Forwarded-For, from many addresses, or over one IPv6 /64;
    a stranger's guesses lock out a logged-in admin or the SSH tunnel;
  - a code accepted twice (also two logins at once), an old one accepted, login without a code;
    the answer tells whether password or code was wrong;
  - a session that never ends, lives on after Log out, or whose cookie scripts can read, goes over
    http, or is sent along from another site;
  - reached through a proxy nobody set up (no address, no https) and served all the same;
    ADMIN_PROXY without ADMIN_TOTP, trusting everyone, or a broken ADMIN_TOTP accepted;
  - a large or endless form read before the login; password, key or code in the log;
    wrong logins not in the log, or one log line for each of a million guesses.
  - an address that is not the proxy believed when it sends the proxy's headers; a malformed header
    gives a 500 before the login; the admin not told in the log why a proxy is refused;
  - a code from the future accepted, or an earlier one after a later one; a login lost at a server
    restart, or alive after another ADMIN_PASSWORD; the db holding a usable session token
    or a fast hash of ADMIN_PASSWORD.
- Own logins of further admins, by one-time link (check 31):
  - the link works twice, also two at once, after 24 h, or after a newer one was made; opening it
    (chat preview) uses it up; a guessed link tells more than "not valid";
  - login possible before the link was used, without the code by an admin who set one up, with another
    admin's code or password, or with the main password; the answer tells whether a name exists;
  - the code page works without the password first, late, or after the admin was disabled; a login
    without a code set up is asked for one; the main login is not;
  - an admin who is disabled (page or command line), deleted or made user stays logged in; an old session lives again after a new link was used;
  - an invited admin makes links, changes roles, disables or deletes another admin, or pushes the
    good backups out with 14 new ones;
  - an unknown name is answered slower or faster than a known one;
  - the password stored readable; password, key, code or link in the log; the log does not say who
    changed something;
  - the QR code holds another key than the one checked; a server without further admins shows
    another login page than before; an upgraded db without the table (checks 2 and 3b).

## Isolation: what is replaced, and what that hides

| Replaced | By | Failures it cannot see |
|---|---|---|
| Cloudflare tunnel, https | http on 127.0.0.1 (the plugin allows http only to loopback) | TLS, tunnel timeouts, Cloudflare 502/524 |
| EDMC config | a dict with `get_str` / `get_bool` / `set` | EDMC type coercion |
| two commanders on two PCs | one process, a new `UploadCore` per commander on the same bookmark copy, `upload_data.json` deleted between | commanders whose bookmarks differ by a few m for one deposit; clock skew |
| vScourge's live `ed_deposits.db` | a db written by the old example code with duplicates posted through the old `/submit` | rows his private importer wrote; a schema he changed by hand |
| several uvicorn workers | one worker | `WRITE_LOCK` is per process: two workers can hand out one `rev` twice |

## Checks

1. Old example: `create_tables.py`, `add_new_commander.py`, old server,
   one bookmark posted 3 times plus one other: 4 rows (the bug).
2. The new server on the old db exits and names `deposits_cli.py upgrade`.
   `deposits_cli.py upgrade`: backup in `backups/` holding the 4 old rows, `planet_radius` and `rev` added,
   2 rows left, every row a distinct `rev`; the old key accepted by the new server;
   commanders role user, `db_version` 1.5.0; a second `upgrade` changes no `rev`.
3. `init` on that db refuses (exit != 0, rows still there); `init --force` on
   a new path creates the lookups.
3b. Release 1.4.0 (`git show v1.4.0`), `init`, Ann (admin) and Bob, its own server: Ann posts
   E2E Mig 1 with address 7001 (hills) and 7002 (flat), E2E Mig 2 (7001), E2E Mig 3 (no
   address): 4 deposits; Bob's download kept. The 1.5.0 server on that db exits naming
   `upgrade` and `move deposit.terrain`. `upgrade`: exit 0, "1 same-named systems split
   off", "1 split off per system", db_version. Systems E2E Mig x2 (7001, 7002) and E2E Mig
   NoAddr (none); E2E Mig 1 a body in each; every deposit's body in its system; roles kept;
   old columns gone; `db_version` 1.5.0 stored; a second `upgrade` runs no schema step and
   changes no rows. The 1.5.0 server: Bob's download equal to the 1.4.0 one; Ann's 4
   entries again all `same`.
0b. The script imported (`uvicorn deposits_server_e2e:app`): exits != 0 naming the test and the
   server command.
4. CLI `add` Alice, Bob, Carol prints 64-hex keys; `disable` Carol; `list`
   shows it.
5. `/health` 200 without a key.
6. Alice's plugin uploads the live bookmark copy in batches of 50: panel
   status "N bookmarks uploaded"; every uploaded bookmark (plugin 8.2.2: own ones, teammates' only when mined again or marked depleted there) has a row on the same body +
   material within 100 m; no two rows of one body + material within 100 m;
   every row spotted by Alice; revs distinct.
7. Alice resends everything (upload_data.json deleted): row count and
   max(rev) unchanged.
8. Bob uploads the same bookmarks: row count unchanged, spotter still Alice.
9. Bob marks X depleted, changes Y's rigs and density and moves it 50 m,
   uploads: X depleted with a new rev; Y's rigs, density, position and rev
   unchanged; no new row.
10. Alice (spotter) uploads Y: rigs and density stored, position kept, new rev;
    Z's amount-only change stored, new rev; X as not depleted stays depleted;
    max rev + 2 exactly.
11. Carol (disabled): plugin line "Upload refused - check Access Key in Settings".
12. Raw POST of 4 entries: one with a bad date, one missing `latitude`, one with
    `depleted` "yes", one good with unknown keys: 200, skipped 3, the good one
    stored; the server log names each skipped entry and its reason.
    A valid key with a newline after, CRLF before, or space / tab / no-break space
    around it: trimmed, 200. Refused keys, each 401 with length and whitespace count
    (after the trim) in the log and no part of the key: a valid one with a space and a
    tab inside (66, 2), cut to 40 (40, 0); a wrong one of 64 plus a newline (64, 0).
    Empty, blank, null, number or list as key: 401, not a 500 from trim or count.
13. 2 threads x 20 new deposits posted at once: 40 rows, 40 distinct revs.
14. Live db and live `upload_data.json` untouched.
15. A SQLite trigger aborts the second insert of a 2-entry batch: 500, neither
    row nor body stored; trigger dropped, the first entry again: 200, new 1
    (no stale object from the failed session). Server log: that one traceback.
16. Flood limits: 51 entries -> 413, nothing stored; a 300 KB body -> 413;
    Dave: 121 requests in 60 s -> 120 x 200, the 121st 429 (the 413s are
    refused before the key check and not counted); Alice still 200; an
    unknown key still 401.
17. Upload token (8.0.0): Alice's first plugin upload sends the access key,
    the answer's `upload_token` (64 hex) and `expires` land in
    `upload_data.json`; Bob's upload with his file kept goes in with his token.
    Next upload: token sent, no new one. Server sets it to 3 days left: still
    accepted, not renewed. Expired: 401, the plugin resends with the
    access key in the same round, stored, new token. An old plugin's request
    (access key only): 200 with a token in the answer; 1 token row per
    commander. Bob disabled: the plugin's stored token refused, then his key,
    panel says check the Access Key.
18. Download (8.0.0): Erin's PC (own db with 1 Monazite bookmark, own
    `upload_data.json`): one round uploads hers and pages every surface
    deposit down (200 a page); harness entries in Painite refused and counted
    in the log; spotter as commander; deposits without radius imported.
    Second round: nothing sent back, no download, stored rev = server top.
    Stored rev set to 10^9 (server db replaced): plugin downloads from 0, no
    duplicates. Alice's pull adds only Erin's bookmark.
    Frank (empty db, no bookmarks): one empty POST asks, every surface deposit down. Erin marks one of Alice's
    depleted: server row depleted, spotter Alice; Alice's next round marks her
    own bookmark depleted, no second one. `after` above the top rev: from 0;
    `after` "5": 400; the answer is gzip.
19. Hostile input (8.0.0 review): `planet_radius` 1e999 stored without
    radius, downloads still 200; `..`, a newline name, rigs 100, location
    10^20, a year-1 date: each skipped, batch 200; `after` 2^63: 400;
    Content-Length plus `Transfer-Encoding: chunked`: refused; `/docs` and
    `/openapi.json` 404; `list` prints no full key.
20. Fuzz (seed 20261213): 110 requests with Frank's key, 0-5 entries each,
    1-4 fields per entry deleted or set to junk (huge ints, inf-range floats,
    control/bidi strings, lists, dicts, bad dates), sometimes a junk `after`;
    100 junk bodies (invalid JSON, wrong shapes, random bytes). No 500, the
    server answers `/health`, no new ERROR line in its log.
21. Plausibility (8.0.0): Painite and, from 2.5.1, Bromellite (not a surface material), a 2010 date, a
    2030 depleted date: skipped with the reason. Times without offset are UTC:
    +20 h kept, +30 h skipped; +30 h local written with +14:00 (+16 h UTC) kept. A backup lies
    in `backups/` (server start: `backup.md`); `cli backup` x15 keeps the newest 14, each a readable db.
    250 fresh deposits of Frank's in 24 h (inserted by the harness): his next
    fresh new one 429; a new one marked 12 days ago (backlog) 200, new 1, nothing stored, the log names it; a resend of one of his known
    deposits still 200 with new 0. The server's MATERIALS list equals
    rs_core/spotmark.MATERIALS.
22. system_address (8.0.0, on `system` since 1.5.0): same system name, body name and spot
    with address 111 and 222 are two deposits in two system rows; the same upload without
    an address adds none, also for a deposit only on the second row (222). An address sent later fills the system row, raises rev and comes
    down in the download. 2^63 stores the entry without an address. The db upgraded in
    step 2 has `system.address`, `body.journal_id`, no `deposit.system_address`.
22b. body_id (1.5.0): body_id 7 under another body name: same deposit, no body row for that
    name; body_id 8 under the first name: a new one. body_id sent later fills the body, raises
    rev, comes down in the download; 10001 stores the entry without one, 10000 with.
23. Mined again (8.0.0): Gina's deposit depleted 12-01; Frank (not the
    spotter) sends depleted false with mined_again_at 12-05: active, the
    download carries it. Gina's old 12-01 mark again: stays active. A new mark
    12-10, then depleted false without mined_again_at or with 12-08: stays
    depleted.
24. Admin settings (8.0.0): a .env (DEPOSITS_ENV) with MAX_BATCH=2,
    `PAGE = 7`, TOKEN_DAYS="3", BACKUPS_KEPT= gives 2 / 3, PAGE=9 from the
    environment wins, empty and missing keys keep their defaults;
    RATE_PER_MIN=lots stops the start with a message naming the key.

Server Python: `DEPOSITS_VPY=<python.exe>` runs the server and CLI with another venv
(3.14: 101/101, out/20261213-135856).
25. Update (team server 1.1.0): a fake release site (local, TEAMSERVER_RELEASES)
    says v9.9.9. A copy of the server started with run_server.bat writes
    server.pid and logs 'update available'; `check` exits 0. update.bat stops
    it, copies the 9.9.9 files, keeps .env and the db, skips `..`, backslash
    and drive-letter zip entries, runs install.bat and starts it again (new
    pid). Then: `check` says up to date; the main server's log says 'no release
    found' (closed port); a failed download (500) leaves the server running; a
    server.pid naming another live process (this harness) stops the update with
    nothing changed; without server.pid the update runs with a new backup file
    and no start; update.bat on an up-to-date copy touches nothing.
26. First start and admin UI (team server 1.1.0): a missing db is created; a
    db of another program and a missing folder stop the start untouched; a short
    password, ADMIN_HOST 0.0.0.0 and a taken port keep only the admin UI off;
    then every page and form with requests (no browser): auth, guess limit,
    CSRF by Origin and by Sec-Fetch-Site as a browser sends it, LAN address not
    answering, escaping, add / disable / role / delete / backup, signed token,
    a live deposit winning over a nearer deleted one, admin deletes racing
    uploads for distinct revs. Backups and Log pages (3.0.2): *Back up now* not back on the
    Backups page, the new copy not first in its list, the list still on the control room; the Log
    page without the admin line of that backup near its top, oldest on top, no Refresh or menu
    link. Caps, file choice and escaping of the Log page: `statistics_e2e.py` check 9.
27. Plugin 8.1.0 on Dan's PC (own db, own upload_data.json) against server 1.2.0
    (the check-26 server, Cara uploads by request). Ways it can fail, each checked:
    - downloaded bookmark without `team`, `server_id`, the spotter's terrain or
      commander = spotter; own bookmark marked team or uploaded without terrain;
    - rigs / note / density edited on a team bookmark uploaded (log has no
      "Uploading" and the server row keeps rigs 3);
    - a Depleted mark set on a team bookmark not uploaded, or depleted_by not Dan;
    - a teammate's mark without depleted_by on Dan's copy;
    - the spotter's terrain change not following on the team copy;
    - admin delete: Dan's copy gone, or not flagged, or Remove taking more than it;
    - a locally deleted team bookmark downloaded again (hide list), or Reload not
      bringing it back;
    - Server URL changed: the hide list kept (server ids are per server);
    - upload_data.json version 1: no download from rev 0, or one every round.
    - plugin 8.1.2: the downloaded body_id (3 on T1) not on Dan's team copy, or one on T2.
    Not covered here: the window (plugin `rs_e2etest/team_e2e.py`), commander
    delete and revive (`e2e/requests_e2e.py` 22-24).
28. Plugin 8.1.0 on Gus's PC, Gus added in the admin UI on trial "when I allow it"
    (server 1.3.0). Ways it can fail, each checked:
    - the trial commander's own bookmark not uploaded;
    - team bookmarks downloaded during the trial, or a download request sent;
    - Allow download now: the next EDMC start (new UploadCore) not downloading,
      or the team copy without `team` / the server id.
    Not covered here: the trial date passing (`e2e/requests_e2e.py` 28, planted
    date), the rendered page (`e2e/requests_e2e.py` 29: `admin-*.png` in its out folder).
29. Log files (server 1.6.2), own servers with LOG_DAYS=3, LOG_MB=1 and planted
    files. Ways it can fail, each checked:
    - a file from before the last 3 days kept at start, or one of the 3 days or a
      file with another name deleted;
    - a file over 1 MB, or more than 3 log files left;
    - a file open in another program (Windows refuses the delete): a request fails,
      or the file stays after it is closed;
    - restart on the same day: the newest file overwritten, or a new one each start;
    - midnight, month end: lines in the wrong day's file, old days kept (the handler
      alone with a planted date, the clock of a server is not changed);
    - console redirected to a file growing with every request, or a pipe losing its
      lines; check 25: requests after `update.bat` not in `logs/`, or its earlier
      lines gone (Windows: that server has its own console, `server.log` stays empty);
    - LOG_DIR not writable: no start, or no log at all.
    Checks 6-28 read the server log from these files, so uvicorn, server and admin
    lines are covered there. Not covered: disk full, systemd, Linux.
30. Admin login set up for the internet: ADMIN_TOTP and ADMIN_PROXY=127.0.0.1, the proxy played by
    the test (X-Forwarded-For, X-Forwarded-Proto on requests from 127.0.0.1; no real nginx). Codes
    from the test's own RFC 6238 code, checked against the RFC's test value. Session time cut to
    4 s in one server for the expiry.
31. Further admins by one-time link, proxy played as in 30: link page, wrong entries, 6 uses at once,
    mixed-up logins, rights of an invited admin (Backups page without *Back up now*; no Log page, no
    menu link to it), a new commander (key shown instead of a link, Full member made a
    trial or a trial a full member, badge and filter of an unopened link), the key link names the admin page, opens there,
    or comes without the security headers, the key page (shows a key, opens by GET), key replaced (old key or its
    upload token still works, made by a double click or a reload, for an admin by an invited one), the
    one-time link to it (burnt by a chat preview, opened twice, too old, after a newer key, after delete
    and add, from another site), disable by command line, new and expired links (time
    moved in the db), made user, deleted, names in the log. The QR code is compared with one drawn
    from the same address; no phone reads it. The copy button and the clicks: `new_key_browser.mjs`.
    Commanders table: a column missing or in another order; a commander without a row; the Key column or the rest of the
    page shows a key or its start; an invited admin changes role or box of an admin. Unfolding, and role and box stored on
    change: `new_key_browser.mjs`.
32. Depleted marks 40 d old, own db, two commanders. Ways it can fail: never taken off; taken off
    early (39.9 d); without a new `rev` (nobody downloads it), or all with one `rev`; a mark without a
    time stays for ever; amount stays "Depleted"; a deleted deposit changed; the old mark sent again by
    an older plugin brings it back; a new mark refused; a new `rev` at every start. Ages are written
    into the db while the server is down. Not covered: the hourly run (only the one at the start).
35. Deleted deposits in the download, own server and db, 7 per page. Ways it can fail: a full download lists them
    (on its first page, or on a later one, whose `after` looks like any other); a later download does not, so the
    plugins keep them; one deleted while a full download runs is lost; a second PC of the same commander gets no
    deleted ones while the first runs a full download; the Depleted mark of a deleted duplicate is sent
    and lands on the kept deposit in the plugin. Also: no `TEAM_URL`, so no address for a link:
    the new key has to be shown, nothing must wait for a link. Not covered: a server restart during a full download
    (the pages left then list the deleted ones).
36. Blacklisted systems, own server and db, 4 per page. Ways it can fail: a spot there in a full download, a later one, as
    deleted (it carries the coordinates), or in the uploader's own download; a page of only hidden spots ends the
    download or never ends it; another case of the name, only the address, or an upload without an address gets
    through; a system whose name only begins the same is hidden; the upload is refused, so the plugin shows an error;
    taken off the list, the spots never come, or come while another entry still hides them; a typo is taken
    silently; a stranger adds or reads entries; the list is gone after a restart. Blacklist-System ticked for one commander: spots stored before never come (the plugin is
    past their `rev`), others get them, too; ticked twice raises `rev`; ticked off they still come; it survives delete and
    add; a stranger ticks it; only systems on the list by address come, not those by name; their own upload does not come
    back. Column Added: a made-up date for a commander from before 2.2.0, none for a new one. Not covered: plugins that got a spot
    before (they keep it, by decision); a download running at the moment of the change.
34. Filters of the Deposits page, own server and db. Ways it can fail: a deleted deposit listed as
    active or depleted; a mark without a time left out; the first day of *From* left out; the date
    compared with the upload for depleted ones; the filter lost after a delete; *Delete all* (every
    deposit of a commander) beside a list that shows only some; a medal for 3 rigs, none for 7; a system or
    location with the medal of a depleted or deleted spot, or of another location; colours not the plugin's;
    spots up to 120 m apart stored twice, farther ones, other materials or bodies joined. Without a
    filter more than the 20 newest uploads, older ones among them, or a column Amount; with a search
    fewer than all, no Amount, or a deposit without an amount shown with another's (2.4.1).
