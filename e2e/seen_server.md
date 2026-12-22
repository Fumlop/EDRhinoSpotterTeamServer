# E2E: seen materials upload, store, download (2.5.0, owner 2.5.2)

Harness: `e2e/seen_server_e2e.py`, about 30 s, no network. A real uvicorn process on its own db in
`e2e/out/seen_server_e2e/`, JSON posts as plugin 8.7.3 sends them (its own E2E: `rs_e2etest/seen_sync_e2e.py`
in the plugin). Release 2.4.2 (git tag `v2.4.2`) makes the db that `upgrade` has to take. Output: `report.txt`,
server logs. Spec: `plan/seen-upload.md`.

Plugin 8.7.0 keeps materials seen at a mining location (no bookmark). 2.5.0 takes a commander's set
per (body, location) in `"seen"` beside `"deposits"`, keeps one row per material in table `seen`, and
hands them to teammates in pages after `"seen_after"`, on a counter of their own (`seen_rev`).

## Ways it can fail

- Upgrade: 2.5.0 starts on a 2.4.2 db without table `seen`, or refuses without naming `upgrade`;
  `upgrade` does not create it, loses deposits, or a second run changes something. Checks 1-3.
- Old plugin: a request without `"seen"` answers other than before; `rev` moves when seen rows are
  stored (a pre-8.7.3 plugin would poll for nothing). Checks 4, 12.
- `"features": ["seen"]` missing from a 200 (8.7.3 would never send). Check 4.
- Store: a set not stored one row per material; a resend counted as a change or given a new rev;
  a material dropped from the set not marked deleted with a new rev; a dropped material sent again
  not brought back; `[]` not deleting all; a set with an older `saved_at` overwriting a newer one;
  another commander's set at the same location touched. Checks 5-9.
- Owner (2.5.2): a second commander's set at a location with live rows of another stored instead of
  skipped; a location emptied with `[]` not free for the next uploader; the former owner's newer set
  taken over the new owner's. Checks 9a, 9, 9b.
- `"mine"` missing on the asker's own rows or set on a teammate's. Check 13.
- Validation: a bad set stored, or the whole batch refused for it; unknown keys (a `note`) refused;
  `"seen"` not a list or `"seen_after"` not an integer failing the request instead of being ignored;
  more than MAX_BATCH (50) sets taken instead of 413, as for deposits. Checks 10, 11.
- Download: a teammate does not get the rows, gets deleted rows in a full download, misses them
  after `seen_after`; pages over PAGE (200) not continued (`seen_more`); a blacklisted system's rows
  sent to a commander without `gets_blacklisted`. Checks 13-15.
- Blacklist removal (admin UI): the system's live seen rows keep their old seen rev, so a plugin
  past it never gets them; deleted rows sent again. Check 15b.
- Daily limit: more than SEEN_PER_DAY new rows in 24 h stored instead of 429 for the batch. Check 16.

## Replaced, and what that hides

| Replaced | By | Failures it cannot see |
|---|---|---|
| plugin 8.7.3 | JSON posts as the spec writes them | a plugin that builds the request otherwise |
| clock | real time; `saved_at` set in the posts | none for these checks |

## Not covered

- The admin pages: seen rows are shown nowhere (user, 2026-12-21).
- A commander deleted by the admin: their seen rows stay and are downloaded, as their deposits'
  `spotted_by` stays.
