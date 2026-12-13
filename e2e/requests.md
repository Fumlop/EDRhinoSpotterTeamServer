# E2E: example requests against a running server

Harness: `e2e/requests_e2e.py`, run with this repo's `.venv` Python against a server that runs
(`run_server.bat` / `run_server.sh`): upload port from `PORT`, admin port from `ADMIN_PORT`,
password from `ADMIN_PASSWORD` in `.env`. No plugin: each step is the JSON a plugin sends, written
by hand. Run it against a local dev server only, never a team's live one: the data stays in that
server's db for a look in the admin UI (no temp db, by design); names carry the run time
(`E2E Req <HHMMSS> ...`), so runs do not collide.
Output: `e2e/out/requests-<timestamp>/report.txt`, one line per request with the answer.

## Ways it can fail

- Server not running, or the admin UI off: every step fails; the harness stops at step 0 and says which.
- Admin UI: add refused, key not shown, a browser-style POST (Origin null, Sec-Fetch-Site
  same-origin) refused.
- Upload: new deposits not counted new; a resend counted new or changed (rev raised for nothing);
  no upload token in the first answer; the token not accepted afterwards.
- A teammate within 100 m: a second row; the spotter's position, rigs or density changed by the
  teammate; the teammate's amount not taken.
- Depleted: a teammate's mark not stored; a later upload without the mark clears it;
  `mined_again_at` newer than the mark does not clear it, an older one does.
- Plausibility: a non-surface material, a date before 2014-12-16, a latitude of 95 stored, or the
  whole batch refused for one bad entry.
- Keys: an unknown key not 401; a disabled commander's token accepted; not again after enable.
- Limits: 51 entries not 413.
- Download: pages missing deposits, `spotted_by` wrong, a deleted deposit still listed, `more`
  true forever after a delete of the newest rev.
- Delete: a resend of a deleted deposit brings it back.
- Terrain (1.2.0): the spotter's not stored or not downloaded; a teammate's taken; an upload without the
  key (plugin 8.0.0) clears it; an unknown value refuses the entry instead of storing none.
- depleted_by: not the commander who set the mark; still sent after mined again.
- id missing in the download; `features: ["deleted"]` does not list a deleted deposit with `deleted: true`
  and its position; a plugin without the feature gets it.
- Commander delete: done without the name typed; a deleted commander enabled again by a POST; the old key or token still works; the commander still
  listed; their deposits lose `spotted_by`; added again, the old key works or the new one does not.

## What it does not cover

- The browser itself (rendering, real form posts): that is the manual UI test.
- The plugin side: `e2e/deposits_server_e2e.py` drives the real plugin.
- Concurrency, update, first start, backups: `e2e/deposits_server_e2e.py`.
