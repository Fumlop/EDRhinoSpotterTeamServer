# Code guide

One line per function, file by file. The rules the server enforces (what is
stored, who may change what, limits) are in the [README](../README.md).
Functions starting with `_` are used only inside their file.

Request path: `deposits_server.submit` -> `deposits_util.authenticate` ->
`_write_batch` -> `clean_entry` -> `store` -> `deposits_util.get_system`, `get_body`,
`find_deposit` ->
answer with `changes` (download).


## deposits_config

| Function | What it does |
|---|---|
| `get(name, default)` | value from the environment, else `.env`, else `default`; typed like `default`; a bad value stops the program naming the key |
| `_read(path)` | `.env` file -> `{KEY: value}` |


## deposits_log

| Function | What it does |
|---|---|
| `start()` | server and uvicorn log into `DayFiles`; drops a console that is redirected to a file; keeps the console when `LOG_DIR` cannot be written |
| `DayFiles` | logging handler: `server-<date>.<n>.log`, next file each day and at `LOG_MB` |
| `DayFiles._open(day, need)` | continue the newest file of the day or start the next, then `_prune` |
| `DayFiles._prune(day)` | delete files older than `LOG_DAYS` days and the oldest over `LOG_DAYS` files |
| `DayFiles._files()`, `log_files(folder)` | (date, n, path) of the log files, oldest first |
| `newest_file()` | path of the newest log file in `LOG_DIR`, None without one |
| `_today()` | local date |
| `_is_file(stream)` | stream is redirected to a file |


## deposits_orm

| Function | What it does |
|---|---|
| `create_tables()` | drop and create every table, fill the `LOOKUPS` tables, write `db_version` |
| `create_if_empty()` | `create_tables()` when the db file has no tables; True when it did |
| `missing_columns(bind)` | entries of `ADDED_COLUMNS` the db does not have yet (`upgrade` adds them) |
| `pending_upgrade()` | what `upgrade` still has to do, one text each, deposits over `MAX_RIGS` rigs included; empty when the db is current (server start refuses otherwise) |
| `db_version(bind)` | `setting` `db_version`, or None (db from before 1.5.0) |
| `_restrict(target)` | nullable foreign key column, ON DELETE RESTRICT |

Tables: `AdminLogin` (admin page login of a commander), `AdminSession` (who is logged in), `System` (by `address`, name not unique), `Body` (per system, by `journal_id`),
`Material`, `Density`, `Amount`, `Terrain`, `Role`, `Commander`, `ImportState`,
`Deposit` (one row per deposit), `Seen` (one row per commander, body, location, material; own `rev` counter), `MapSet` (one row per commander and body: drive points, owned centres, `first_rev`; own `rev` counter), `Blacklist` (systems only for commanders with `gets_blacklisted`), `UploadToken`, `Setting`.


## deposits_server

| Function | What it does |
|---|---|
| `submit(data)` | POST /submit: check, authenticate, rate limit, store, answer counts + token + rev or download page |
| `health()` | GET /health: `{"status": "ok"}`, no key |
| `robots()` | GET /robots.txt: no crawler on any path (`deposits_util.ROBOTS`, plus `ROBOTS` of `LOCAL`) |
| `limit_body` | middleware: 411 without Content-Length, 413 over `MAX_BODY`, before the body is read |
| `_check_request(data)` | the request's own fields: `access_key` (whitespace around it trimmed), `deposits`, `after`, `features`, `seen`, `seen_after`, `maps`, `maps_after` (2.6.0); 401 / 400 / 413. `seen` not a list or `seen_after` not an integer: logged, read as not sent; `seen` or `maps` over `MAX_BATCH`: 413; `maps` / `maps_after` malformed: ignored |
| `_over_rate(commander_id)` | True after `RATE_PER_MIN` requests in 60 s |
| `_write_batch(...)` | under `WRITE_LOCK`: re-check the commander, store every entry, daily limit (429), issue token, commit or roll back the whole batch |
| `_new_today(session, commander, now)` | fresh new deposits of this commander in the last 24 h |
| `_store_entries(...)` | `clean_entry` + `store` for each entry; returns the number of fresh new ones |
| `_store_seen(...)`, `_seen_today(...)` | `clean_seen` + `store_seen` for each seen set; new seen rows of this commander in 24 h (`SEEN_PER_DAY`, 429) |
| `clean_seen(entry)` | one posted seen set -> fields dict, or None + reason; unknown keys (a note) ignored |
| `store_seen(session, commander, fields, now)` | the commander's set at one body and location replaces the stored one: added rows, dropped ones `deleted_time`, each change the next seen rev; an older `saved_at` ignored; live rows of another commander there: skipped, that commander owns the location; a change gives the unchanged live rows a new seen rev too (`_resend_unchanged`) (2.5.2) |
| `seen_changes(session, commander_id, after)`, `_seen_full` | seen download page after `seen_after`, as `changes` and `_full`; deleted rows always with `"deleted": true` except in a full download |
| `_seen_entry(row, commander_id)` | one seen row as the download sends it; `"mine": true` on the asker's own rows (2.5.2) |
| `clean_map_set(entry)`, `_clean_centres`, `_lat_lon` | one posted map set -> fields dict, or None + reason: points `[lat, lon]` to 6 decimals, at most `MAX_POINTS`; centres unique location 1..`MAX_LOCATION`, `border_m` 0..`MAX_BORDER_M` or null; unknown keys ignored (2.6.0) |
| `store_map_set(session, commander, fields, now)`, `_owned_centres` | the commander's set on one body replaces the stored one, new map rev, `first_rev` kept; a set the admin deleted stays deleted (`skipped`, 3.0.0); an older `saved_at` ignored; a centre at a location another commander's live set has one: dropped and returned (first sender owns it) (2.6.0) |
| `_store_maps(...)`, `_map_sets_today(...)` | `clean_map_set` + `store_map_set` for each set, `centres_skipped` counted; new sets of this commander in 24 h (`MAP_SETS_PER_DAY`, 429) |
| `map_changes(session, commander_id, after)`, `_map_full`, `_map_entry` | map download page after `maps_after`: `MAP_PAGE` sets and `MAP_PAGE_CHARS` characters of points and centres at most, a bigger set alone; deleted sets as for seen; `"mine": true` on the asker's own (2.6.0) |
| `clean_entry(entry)` | one posted bookmark -> fields dict, or None + reason (that entry is skipped, the batch goes on); rigs over `MAX_RIGS` stored as `MAX_RIGS` |
| `store(session, commander, fields, now)` | insert or update the one row of this deposit; returns `new` / `changed` / `same` |
| `lift_old_marks(now)`, `_returns()` | at start and every hour: Depleted marks of `RETURN_DAYS` (40 d, as the plugin's `yields.RETURN_DAYS`) or more taken off, each with a new `rev`; takes `WRITE_LOCK` |
| `_clear_depleted(deposit)` | active, without time and name of the mark; amount `Depleted` becomes empty |
| `_apply_depleted(...)` | set or clear the Depleted mark from one upload |
| `_state(deposit)` | the values whose change raises `rev` (system address and journal body id included) |
| `_address(deposit)` | the deposit's system address, or None |
| `_journal_id(deposit)` | the deposit's journal body id, or None |
| `changes(session, commander_id, after, deleted)` | download page: rows with `rev > after`, at most `PAGE`; deleted ones only with `deleted`, and in a full download only those deleted since it began; those of a blacklisted system only for a commander with `gets_blacklisted` |
| `_full` | commander id -> (`after` of the next page, highest rev at the start) of their full download (`after` 0 or above the highest rev); its later pages look like any other download, so this keeps the deleted ones out of them. Gone after a restart |
| `_download_entry(deposit)` | one deposit as the download sends it; a deleted one without its Depleted mark, which the plugin would put on its bookmark of the kept duplicate |
| `_number(value)` | int or finite float, not bool |
| `_integer(value, top)` | int in 0..top, not bool |
| `_name(value)` | 1..64 characters, no control characters, not `.` or `..` |
| `_time(value)` | ISO 8601 text -> naive UTC datetime |
| `_utc(moment)` | datetime -> naive UTC |
| `_iso(moment)` | naive UTC datetime -> ISO text with `Z` |
| `_name_of(row)` | `row.name` or None |
| `_first_backup_s()` | seconds from the start to the first backup: until the newest copy is `BACKUP_HOURS` old |
| `_backups()` | thread: `backup()` after `_first_backup_s()`, then every `BACKUP_HOURS` |
| `_update_check()` | thread: release check every `UPDATE_CHECK_DAYS` |
| `_lifespan(app)` | uvicorn start/stop: log files, `server.pid`, threads, admin UI |


## deposits_util

| Function | What it does |
|---|---|
| `authenticate(session, key, now)` | commander for an upload token or access key, or None |
| `_local()`, `LOCAL` | `deposits_local.py` of `LOCAL_DIR` (this server's own additions, outside the repo), or None; both apps take its `router`, the admin guard its `OPEN` paths and `headers(path)`, robots.txt and the login page its `ROBOTS` and `LOGIN` |
| `issue_token(session, commander, now)` | new upload token, valid `TOKEN_DAYS`; replaces the old one |
| `sign_token(session, name, role, expires)` | token text: payload + HMAC signature |
| `read_token(session, token, now)` | payload of a valid, unexpired token, or None |
| `_secret(session)` | HMAC key from the `setting` table, made on first use |
| `_signature(session, payload)` | base64url HMAC-SHA256 of the payload |
| `_b64(data)` | base64url without padding |
| `add_commander(session, name, ...)` | new commander with a 64-hex key; a deleted one comes back with a new key |
| `new_key(session, commander)` | another access key; the old one, its upload token and an unused key link end |
| `drop_key_link(session, commander)`, `unopened_links(session)` | end an unused key link; {commander id: end} of all of them |
| `make_key_link(session, commander, now)`, `key_link(session, token, now)` | one-time link to the access key, `KEY_LINK_H` hours: setting `key_link_<commander id>` holds the token's sha256 and the end |
| `delete_commander(session, commander, now)` | key replaced, tokens removed, hidden; deposits keep the name |
| `on_trial(commander, now)` | True while the commander may upload but not download |
| `trial_end(until)` | text: `when you allow it` / `from <date> UTC` |
| `get_system(session, name, address)` | system row by address, else by name; a same-named system with another address gets its own row |
| `get_body(session, system, name, journal_id)` | body row of that system by journal BodyID, else by name |
| `same_named_bodies(session, system_name, body_name)` | that body in every system row of that name (upload without an address) |
| `find_deposit(session, bodies, material, ...)` | the stored deposit within 120 m on one of the bodies with that material, or None; radius the upload's, else the body's |
| `body_radii(session, bodies)` | body row id -> planet_radius from any deposit of that body |
| `fill_body_radius(session, body, radius)` | that radius on every deposit of the body without one, a new rev each |
| `fill_body_radii(conn)` | `fill_body_radius` for every body on a raw connection (`upgrade`) |
| `_metres_to(row, ...)` | distance to one stored row when it can match, else None |
| `surface_distance(...)` | great-circle distance in m |
| `same_spot(...)` | within 120 m; without a radius the same lat/lon to 4 decimals |
| `get_or_add(session, model, name)` | row by name, added when missing |
| `lookup(session, model, name)` | row by name or None, cached for the session |
| `blacklisted_systems(session, entry_id)` | ids of the system rows the blacklist hides, by name (any case) or address; the one filter of every download, off for `gets_blacklisted` |
| `top_rev(session)` | highest `rev`, 0 for none |
| `next_rev(session)` | `top_rev` + 1; caller holds `WRITE_LOCK` |
| `top_seen_rev(session)` | highest `seen.rev`, 0 for none; deposit revs never count it |
| `top_map_rev(session)` | highest `map_set.rev`, 0 for none (2.6.0) |
| `_copies()` | the db's copies in `backups/`, oldest first |
| `backup_age()` | seconds since the newest copy was written; None without one |
| `backup(keep)` | copy the db into `backups/` with the SQLite backup API; keeps the newest `keep` |


## deposits_admin

| Function | What it does |
|---|---|
| `start()` | admin UI thread; off on a setting `deposits_login.settings_error()` names, when the host is not local, or the port taken |
| `guard` | middleware: `_refusal`, then /login, /robots.txt, /invite/, `LOCAL_OPEN` or a live session (else 303 to /login), security headers, HSTS over https; keeps who sends the request in `_admin` |
| `_refusal(request)` | 403 proxy rules, 411 / 413 form over 16 KB before it is read, 403 POST from another site |
| `login_code(code)` | POST /login/code: second page, only for logins with an authenticator key |
| `login_page()`, `login(name, password)` | GET / POST /login: session cookie `rs_admin` (HttpOnly, SameSite=Strict, Secure over https) |
| `logout()` | POST /logout: ends this session |
| `invite_page(token)`, `use_invite(token, password, repeat, code)` | GET / POST /invite/{token}: page behind a one-time link; needs no session |
| `make_invite(id)` | POST /commanders/{id}/invite: new one-time link, shown once; main login only |
| `_main_login()`, `_may_change(commander)` | 403 unless the main login sends the request; the second only for commanders with role admin |
| `_log(message)` | INFO line of a change with the invited admin's name |
| `home(spots)` | GET /: backup alarm, status cards, find of the day, latest finds, chart |
| `statistics()`, `_share_row(spots)` | GET /statistics: totals, one bar per material from `BAR_MIN` spots on, its parts the spots by rig count |
| `_find_card(find, now)`, `_latest_section(finds, best, now)`, `_rigs_text(rigs)`, `_day(moment, now)` | find of the day and latest finds on the control room |
| `_backup_parts()`, `_age(seconds)` | banner when there is no backup or the newest is over `BACKUP_LATE_S` old, panel with the list of the copies |
| `backups_page()` | GET /backups: banner and list of `_backup_parts` |
| `log_page()`, `_log_tail()` | GET /log, main login only: last `LOG_LINES` lines of `deposits_log.newest_file()`, newest on top, read from its last `LOG_TAIL_BYTES`; Refresh is a GET of the same page |
| `commanders_page(role)` | GET /commanders; `?role=admin`, `user` or `waiting` (key link not opened) |
| `_crew_page(box, role)` | the commanders page with a box on top: the invite form, or the answer to a button |
| `_invite_box(name, error)` | form for a new commander: name, `rights` (`full` / `trial`), `trial` |
| `_here_only(request)` | admin page open under 127.0.0.1 / localhost: a login link made there opens for nobody else |
| `_hand_over(session, commander, note)` | box with a new one-time link to the key, at `KEY_LINK_BASE` (`TEAM_URL` without `/submit`); without `TEAM_URL` the key itself |
| `_role_filter(commanders, waiting, role)` | links All / Admins / Users / Link not opened |
| `find(q, commander, state, since, medal)` | GET /deposits: search, grouped by system |
| `add_commander(name, trial, rights)` | POST /commanders: add, hand over the key. `rights` `full` ignores `trial` (the form sends it anyway); `trial` without a date: 400; without `rights` `trial` counts |
| `ask_new_key(id)` | POST /commanders/{id}/key: the question before `new_key`, shows no key; an admin's only for the main login |
| `new_link(id)` | POST /commanders/{id}/link: another link to the same key while nobody opened the last one |
| `new_key(id, old)` | POST /commanders/{id}/new-key: another key and a one-time link to it, the old one and its upload token end; `old` = first 8 characters of the key to replace, so a double click or a reload makes no second one |
| `key_page(token)`, `use_key_link(token)` | GET / POST /key/{token}: page behind the link, on the team server (`key_pages`, included by `deposits_server`), so the link does not name the admin page; needs no session. GET shows no key; its script sends the POST, which uses the link up and shows the key. A chat preview runs no script |
| `_key_html(title, inner, status)` | such a page with the admin page's security headers |
| `_once(who, more)` | the warning above every new one-time link |
| `_copy(text)` | a key or link with a copy button; the scripts are allowed by hash in the CSP |
| `set_active(id, active)` | POST /commanders/{id}/active: disable or enable |
| `set_role(id, role)` | POST /commanders/{id}/role; main login only. To user: the admin login is removed |
| `set_blacklisted(id, on)` | POST /commanders/{id}/blacklist: `gets_blacklisted`; switched on, `_send_again` for every blacklisted system |
| `end_trial(id)` | POST /commanders/{id}/trial: allow the download now |
| `delete_commander(id, confirm)` | POST /commanders/{id}/delete: needs the name typed |
| `delete_one(id, back)` | POST /deposits/{id}/delete |
| `delete_all(id, confirm)` | POST /commanders/{id}/delete-deposits: every deposit that commander spotted |
| `blacklist()`, `_blacklist_page(name, address, error)`, `_blacklist_row(session, entry)` | GET /blacklist: form and list, with the number of live deposits each entry hides |
| `blacklist_add(name, address)` | POST /blacklist: name, address or both |
| `blacklist_remove(id)` | POST /blacklist/{id}/remove: `_send_again` for the systems no other entry hides |
| `_send_again(session, systems)` | a new `rev` for every deposit there, a new seen rev for every live seen row and a new map rev for every live map set there, so plugins past their old one download them; returns (deposits, seen rows) |
| `backup_now()` | POST /backup, back to /backups; main login only |
| `_delete(session, deposits)` | soft delete: `deleted_time` and a new `rev`, so plugins learn it by download |
| `_home_counts(session)` | deposit numbers, bodies with a live deposit, live map sets for the control room (3.0.1) |
| `_spot_edges(span, now)`, `_spot_counts(session, edges)`, `_spots_section(span, edges, counts)` | chart on the control room: edges of the bars of a `SPOT_SPANS` range, live deposits per bar by `marked_time` (none: `uploaded_time`), bars with filter links and table |
| `_crew(session)` | commanders, number of deleted ones, deposits spotted by each |
| `_commander_row(c, spotted, now, login, link_end)` | two table rows of one commander: the columns, and `_commander_details`, shown while the name is unfolded; only what this admin may change |
| `_badge(c, link_end, now)` | DISABLED, LINK NOT OPENED, LINK EXPIRED or TRIAL beside the name |
| `_login_state(login, now)` | admin login line in those details |
| `_invite_page(token, message, status)` | password form, folded the QR code and key; 404 page when the link is not valid |
| `_logged_in(request, token)` | 303 to / with the session cookie |
| `_release_line()` | banner text of the release check |
| `_medal(rigs)`, `_rigs(rigs)`, `_best_rigs(session)` | medal as in the plugin (`rs_core/medal`): 4 rigs bronze, 5 silver, 6 or more gold; a location or system has that of its best spot not depleted, whatever the filter |
| `_options(chosen, choices)` | options of a drop-down |
| `_find_statement(q, commander, state, since, medal, limit)` | the search query of /deposits, at most `limit` (NEWEST 20 without a filter, LIST_MAX 2,000 with one); `since`: upload day, for `depleted` the day of the mark, for `deleted` that of the delete |
| `_system_block(name, deposits, back, open_all, best, hidden, amount)` | one folded system on /deposits; BLACKLISTED when in `hidden`; column Amount when `amount` (a filter) |
| `_spot_columns(amount)` | colgroup of SPOT_WIDTHS, the Amount width only with `amount` |
| `_deposit_row(d, back, place, amount)` | one table row on /deposits |
| `_trial_until(trial)` | form value -> `trial_until` |
| `_live_commander(session, id)` | commander not deleted, else 404 |
| `_page(title, body, here)` | whole HTML page with side bar |
| `_confirm(action, summary, name, button)` | folded delete form, name typed to confirm |
| `_back(to)` | 303 redirect |
| `_text(message, status)` | plain text answer |
| `_login_page(message, status)`, `_code_page(message, status)` | first page (name field once a commander has an admin login), second page |
| `_with_cookie(...)` | sets an HttpOnly, SameSite=Strict cookie, Secure over https |
| `_heads(*names)` | head row of a table |
| `_html(title, inner, status)` | HTML document around `inner` |
| `_same_origin(request)` | POST sent from this admin page |
| `_local(host)` | loopback or LAN address |
| `_e(value)` | HTML-escaped text |
| `_when(moment)` | `YYYY-MM-DD HH:MM UTC` |
| `_plural(count, word)` | `1 deposit`, `2 deposits` |
| `_now()` | naive UTC now |
| `_name_ok(name)` | commander name allowed |
| `_backups()` | backup files, newest first |


## deposits_stats

Numbers for the admin pages; live deposits only, by `marked_time` (none: `uploaded_time`), UTC.

| Name | What it does |
|---|---|
| `WORTH` | average worth of each material, Cr/t, copied from the plugin's `mining_sheet.json` (`median`); compared by `deposits_server_e2e.py` check 21 |
| `latest(session, now)` | the 5 newest finds, none marked after `now` |
| `find_of_the_day(session, now)`, `value(find)` | highest rigs x worth of the newest day with a find; of equal ones the one found first |
| `by_material(session)` | `Spots` per material (number by rig count, `rigs[0]`: unknown), number of depleted ones |

## deposits_login

Main login: `ADMIN_PASSWORD`, `ADMIN_TOTP`. Further admins: table `admin_login`; a code only when they set one up (`totp_key` not empty).
In memory: wrong logins of the last 10 min, the last code used per key; a restart forgets them.
Sessions: table `admin_session` (sha256 of the cookie), so a login outlives a restart. The db (and its backups) holds the
authenticator keys in clear, passwords as scrypt hashes, links as sha256.

| Function | What it does |
|---|---|
| `settings_error()` | why the admin UI stays off: password under 12 characters, `ADMIN_TOTP` not base32 or under 16 bytes, `ADMIN_PROXY` not addresses, trusting all, or without `ADMIN_TOTP` |
| `proxy_error(request)` | no `ADMIN_PROXY`: any `X-Forwarded-*` / `Forwarded` header refused. With it: https only, `X-Forwarded-For` required; plain http only from loopback without these headers (SSH tunnel). Each reason once in the log |
| `log_in(request, name, password)` | first page: session token, or a token for `enter_code` (5 min, in memory) when the login has an authenticator key. Raises `Refused(message, status)` |
| `enter_code(request, code)` | second page: session token; None when the password is to be entered again |
| `_check_limit(request)` | `Refused` 429 before any check: 10 wrong per address, 100 of all addresses in 10 min (loopback exempt from the 100). Refused tries are not counted or logged, so `_fails` stays at 110 entries at most |
| `_count_wrong(request, what)` | counts and logs a wrong password or code |
| `_let_in(request, login)` | log line and new session |
| `logged_in(request)` | `''` main login, commander name, or None; 24 h from the login. Reads `admin_session` and `admin_login` on every request: a session with another key than the row's, or of a commander no longer an active admin, ends |
| `invite(session, commander)` | token of a one-time link, 24 h; new key, password cleared, so the old login ends |
| `invited(session, token)` | the row a link opens, or None |
| `accept(request, token, password, repeat, code)` | sets the password and logs in; used up only by success, under `WRITE_LOCK` |
| `hash_password(password, salt)` | `salt:hash`, scrypt n 16384, r 8: 16 MB a try |
| `_named(name)`, `_live(login)`, `_is_admin(commander)` | admin_login row by commander name; whether it lets in |
| `_password_ok(login, name, password)` | an unknown name costs the same time |
| `has_named()` | any admin_login row |
| `_open(login)`, `_close(key)` | add, remove a session; both take `WRITE_LOCK` |
| `_opened_with(login, token)` | HMAC of password and authenticator key, keyed with the cookie: a change ends the session, and the db alone does not allow guessing the password |
| `log_out(request)` | ends the session |
| `address(request)` | IPv4, or the /64 of an IPv6 address; uvicorn has put the visitor's address there when `ADMIN_PROXY` is trusted |
| `new_totp()`, `totp_uri(key, name)` | new key; its `otpauth://` address |
| `_code_step(text, code)` | 30 s step of a right code (one step either way), None when wrong or not after the last used step |
| `_totp_bytes(text)` | base32 key as bytes |
| `_loopback(request)` | visitor is this machine |


## deposits_cli

| Function | What it does |
|---|---|
| `main(argv)` | parse the command and run it |
| `init(force)` | create the tables; refuses an existing db without `--force` |
| `upgrade()` | refuses while the server runs; backup, `_migrate` in one transaction, merge duplicate rows without `rev`, number them, cap rigs over `MAX_RIGS` with a new rev each (`_cap_rigs`, 2.1.3), `dedupe` once (`dedupe_done`, 1.6.0 only) |
| `_migrate(conn)` | new tables and lookups, new columns, system and body rebuilt, `MOVED_COLUMNS` copied and dropped, `planet_radius` filled per body, `db_version` |
| `_rebuild(conn, model, copied)` | recreate a table as the ORM defines it, ids kept |
| `_insert_id(conn, statement, values)` | run an INSERT, return the new id |
| `_split_systems(conn)` | `deposit.system_address` -> `system.address`; a name with 2+ addresses split into rows |
| `_place_bodies(conn)` | `body.system_id` from its deposits; a body in 2+ systems split into rows |
| `_move_lookups(conn)` | `terrain` -> `terrain_id`, `role` -> `role_id` |
| `_columns(conn, table)` | column names of a table |
| `add(name, role)` | new commander, prints the key |
| `list_commanders()` | one line per commander |
| `disable(name)` | key refused from now on |
| `totp()` | prints a new `ADMIN_TOTP` and how to enter it; stores nothing |
| `import_file(path, check)` | JSON list through `clean_entry` + `store`, one transaction; refuses while the server runs |
| `dedupe(apply)` | list duplicates within 120 m on screen and in `dedupe-<UTC time>.log`; `apply`: server stopped, backup, `_dedupe` |
| `_dedupe(session, now, apply)` | `_dupe_groups` as log lines; `apply`: the others deleted with a new rev each, then the kept one a new rev |
| `_near(kept, rest, body_radius)` | rows of `rest` within 120 m of `kept`, with their distance |
| `_dupe_groups(session)` | live deposits of one body + material within 120 m of the kept one (active, most fields, oldest) |
| `_dedupe_log(lines, now)` | the lines into `dedupe-<UTC time>.log` beside the db |
| `_merge_duplicates(session, rows)` | merge rows that are one deposit; returns rows removed |
| `_clusters(group)` | rows of one body + material -> lists of rows that are one deposit |
| `_same_deposit(row, head)` | row is the deposit of the cluster head |
| `_merge(rows)` | keep the first row with the spotter's values |
| `_commander_line(commander, now)` | one line of `list` |
| `_read_entries(path)` | JSON list from the import file |
| `_server_up()` | a server answers `/health` |
| `_parser()` | argparse commands |
| `_require_db(hint)` | exit when the db file is missing |


## deposits_update

| Function | What it does |
|---|---|
| `main(argv)` | `check`: newest release; `apply`: download, stop, install, start |
| `latest()` | newest release tag on GitHub, or None |
| `newer(tag)` | tag is after `VERSION` |
| `_numbers(tag)` | `v1.2.3` -> (1, 2, 3) |
| `_download(tag)` | release zip |
| `_stop()` | stop the server from `server.pid`, only while `/health` answers |
| `_alive(pid)` | process runs |
| `_alive_windows(pid)` | same on Windows: OpenProcess + GetExitCodeProcess |
| `_answers()` | server answers `/health` |
| `_install(tag, archive, state)` | backup, copy, install script, start again |
| `_copy(archive)` | copy the release files over this folder |
| `_target(root, name)` | where one zip entry goes, or None for `.env`, db, backups, paths outside |
| `_start()` | `run_server.sh` / `.bat` in the background |
