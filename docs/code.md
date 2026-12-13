# Code guide

How the server's code is laid out, file by file. The rules the server enforces
(what is stored, who may change what, limits) are in the [README](../README.md);
this page says where in the code they live and why the code is shaped that way.
Docstrings in the code are one or two lines and point here with
`Details: docs/code.md#<section>`.

Files, in the order a request touches them:

| File | What it holds |
|---|---|
| `deposits_config.py` | settings from the environment or `.env` |
| `deposits_orm.py` | tables (SQLAlchemy classes), db file, `create_tables`, `missing_columns` |
| `deposits_server.py` | the upload server: `/submit`, `/health`, entry checks, storing |
| `deposits_util.py` | lookups, matching, keys and tokens, `rev`, backups |
| `deposits_admin.py` | the admin web page, in the same process on its own port |
| `deposits_cli.py` | admin commands: `init`, `upgrade`, `add`, `list`, `disable`, `backup`, `import` |
| `deposits_update.py` | release check and self-update |


## Settings

`deposits_config.get(name, default)` reads `name` from the environment first,
then from `.env` beside the code (`DEPOSITS_ENV` names another file), else
returns `default`. The type of `default` decides the type of the value: `get('PORT', 9000)`
returns an int. A wrong type, or a number below 1, stops the program with a
message naming the key, so a typo in `.env` cannot start a half-configured
server. Every key is listed in `example.env`.


## Submit

`deposits_server.submit` is the only endpoint the plugin calls. One POST does
up to three things: store a batch, hand out an upload token, and answer a
download page. The steps, each its own function:

1. `limit_body` (middleware) refuses a body over `MAX_BODY` or without
   `Content-Length` before it is read.
2. `_check_request` checks the request's own fields: `access_key`, `deposits`
   (a list, at most `MAX_BATCH`), `after`, `features`.
3. `deposits_util.authenticate` finds the commander by upload token or access
   key. This happens before `WRITE_LOCK`: a wrong key never waits for, or
   blocks, a real upload.
4. `_over_rate` counts requests per commander over the last 60 s.
5. `_write_batch` stores the batch under `WRITE_LOCK` (see [Storing](#storing)).
   An empty poll that already carries a token skips this step and the lock.
6. The answer: counts, a new upload token when the access key was sent, and
   `rev` or a download page (see [Download](#download)). A commander on trial
   gets no `rev`, so their plugin never asks for a download.

`WRITE_LOCK` is a plain thread lock. It is enough because the server runs one
uvicorn worker; two workers would need a database lock instead.


## Entry checks

`clean_entry` turns one posted bookmark into the dict `store` uses, or into a
reason it was skipped. A bad entry skips only itself: the rest of the batch is
stored and the plugin does not resend the bad one until it changes. Checks:
names (`_name`: 1..64 characters, no control characters), material in
`MATERIALS`, lat/lon ranges, integers (`_integer`), dates between the game's
release and 24 h ahead. `planet_radius` and `system_address` out of range are
dropped (stored as None) instead of refusing the entry, because they are
optional. Unknown fields are ignored; that is how a newer plugin (for example
`body_id` from 8.1.1) keeps working with this server.

`KEEP` marks a field the upload did not send (`terrain` from plugins before
8.1.0): the stored value stays, which is different from sending None.


## Storing

`_write_batch` re-reads the commander inside the lock (disabled since the key
check: 401), counts the commander's fresh new deposits of the last 24 h
(`_new_today`), then hands every entry to `_store_entries`. If the batch would
cross `NEW_PER_DAY`, the whole batch is rolled back with 429. Any other error
rolls back the batch with 500: a batch is stored whole or not at all.

`store` writes one entry:

- `deposits_util.find_deposit` looks for the same deposit (see
  [Matching](#matching)). None: a new row, the uploader becomes the spotter.
- Admin-deleted rows stay deleted: a resend returns `'same'` and changes nothing.
- `by_spotter`: only the spotter's uploads change system, location number,
  rigs, density, marked time and terrain. The position never moves after the
  first upload, so two of the spotter's own bookmarks within 100 m cannot pull
  it back and forth.
- Anyone sets the amount and fills a missing `planet_radius` or
  `system_address`.
- `_apply_depleted` sets or clears the Depleted mark. A mark from anyone is
  taken unless the deposit was mined again later; `mined_again_at` newer than
  the mark takes it off (the plugin sends that when a ton is mined 14+ days
  after the mark).
- `_state` before and after decides the answer: unchanged is `'same'` and keeps
  its `rev`; new or changed gets `next_rev`.


## Matching

`find_deposit` loads every row of the same body and material and keeps the
nearest one within `MATCH_DISTANCE_M` (100 m, the plugin's bookmark radius).
`_metres_to` measures one row: great-circle distance over the upload's
`planet_radius`, else the row's. With no radius on either side it can only
compare coordinates, rounded to `MATCH_DECIMALS` (4 decimals). A row with another known `system_address` never matches: two
systems can share a name. A live row always wins over an admin-deleted one.


## Download

Every stored change sets the row's `rev` to the highest `rev` + 1
(`next_rev`, under `WRITE_LOCK`, so two writers never share a number). A plugin
asks with `"after": <its last rev>`; `changes` returns up to `PAGE` rows with a
higher `rev`, oldest change first, and `more` when there are further pages.
`_download_entry` builds one entry. Deleted rows count for the page and the
`rev` but are only listed when the request has `"features": ["deleted"]`, so
older plugins never see them. An `after` above the highest `rev` means the db
was replaced (restore): the download starts again from 0.


## Keys and tokens

The access key (64 hex, `add_commander`) is the commander's registration. The
first upload with it gets an upload token (`issue_token`, `TOKEN_DAYS`), which
the plugin sends from then on, so the access key travels over the network once
per six weeks instead of every 30 minutes. One token row per commander; a new
one replaces the old. Tokens are signed (`sign_token`, HMAC with a secret kept
in the `setting` table) so a later admin login can trust name and role inside
them; uploads look the token up in its row and ignore the signature.
Access keys from older servers (32 hex) keep working: the column length is not
enforced by SQLite and `authenticate` compares the whole string.


## Admin page

`deposits_admin.start` runs a second uvicorn server in a thread, only on
loopback or LAN addresses, only with `ADMIN_PASSWORD` (12+ characters). Every
request passes `guard`: Basic auth with the password, a lock after 10 wrong
passwords in 10 minutes per client address (`_locked`), and POSTs only from
this page (`_same_origin`, so another site cannot submit a form with the
browser's saved password). Pages are plain HTML strings built by `_page`;
deletes are soft (`_delete` sets `deleted_time` and a new `rev`) so plugins
learn about them through the download.


## Commands

`deposits_cli.py` works on the db file directly; stop the server for `import`
(it checks `/health` and refuses while one answers, because two writers would
number `rev` twice). `upgrade` adds the columns in `ADDED_COLUMNS`, merges
duplicate rows of the example before 8.0.0 (`_clusters` groups rows of one
deposit, `_merge` keeps the spotter's values) and numbers rows without a `rev`.
`import` sends a JSON list through `clean_entry` and `store`, the same path as
an upload.


## Update

`deposits_update.py check` asks GitHub for the newest release tag.
`apply` downloads it, stops the server only when `/health` answers on the pid
in `server.pid` (a stale pid could name another process), backs up the db,
copies the files over this folder (`_target` skips `.env`, the db, backups and
anything that would land outside the folder), runs the install script and
starts the server again.


## Backups

`deposits_util.backup` copies the db with SQLite's backup API, which gives a
consistent copy while the server writes. The server calls it at start and every
`BACKUP_HOURS`; `BACKUPS_KEPT` copies stay in `backups/`. They hold every
access key: owner-only on Linux.
