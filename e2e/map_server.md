# E2E: team maps upload, store, download (2.6.0)

Harness: `e2e/map_server_e2e.py`, about 30 s, no network. A real uvicorn process on its own db in
`e2e/out/map_server_e2e/`, JSON posts as plugin 9.0.0 is to send them (protocol: plugin
`plan/team-maps.md`, then `docs/UPLOAD.md` "Maps"). Release 2.5.2 (git tag `v2.5.2`) makes the db
that `upgrade` has to take. Output: `report.txt`, server logs.

2.6.0 takes a commander's drive points on one body, and the centre + border of each mining
location they set one on, in `"maps"` beside `"deposits"`; one row per commander and body in
table `map_set`, replaced by each upload; downloads after `"maps_after"` on a counter of their own
(`map_rev`). A centre at a body + location belongs to the first commander who sent one.

## Ways it can fail

- Upgrade: 2.6.0 starts on a 2.5.2 db without table `map_set`, or refuses without naming
  `upgrade`; `upgrade` does not create it, loses deposits or seen rows, or a second run changes
  something. Checks 1-3.
- Older plugin (8.7.3 and before): a request without `"maps"` answers other than before beside
  `"maps"` in `features` and `map_rev`; `rev` or `seen_rev` moves when map sets are stored.
  Checks 4, 13.
- Store: a set not stored, points not rounded to 6 decimals; a resend counted as a change or given
  a new rev; a changed set not given a new rev, or `first_rev` changed by it; a set with an older
  `saved_at` overwriting a newer one; another commander's set touched. Checks 5-8.
- Centre owner: a second commander's centre at a location with a live centre of another stored;
  their points refused along with it; `centres_skipped` not counted; a centre at another location
  of theirs dropped too; a disabled or deleted commander's centre still blocking the location.
  Checks 9, 11b (disabled), 11c (deleted, still active).
- `[]` (3.0.0): a set with no points stored or deleting the stored one (only the admin deletes).
  Checks 10, 12. A location freed by the owner's set without its centre not taken by the next
  sender; a later change given a new `first_rev` (paint order would change). Check 11.
- Admin (3.0.0): the Maps page not listing a set or its Delete; Delete not marking it deleted with
  a new map rev and `[]` points and centres, or changing `first_rev`; a resend of the deleted set
  stored or bringing it back; the commander filter showing others; the deleted set not marked.
  Checks 20, 21; log line 19.
- Admin list (3.0.1): without a search more or other than the 20 newest uploads, or no note that a
  search shows the rest; the Centres column back; a commander or body search cut at 20; the control room
  Bodies card not the bodies with a live deposit, PML Maps not the live sets, the Bodies hover
  text missing. Check 22 (25 sets written into the db: MAP_SETS_PER_DAY stops them by upload; the run's live
  deposits, at least 2, lie on 1 body, so Bodies differs from Deposits).
- Validation: a bad set stored or the whole batch refused for it; unknown keys refused; more than
  MAX_POINTS points stored; a huge integer (10^400) in a point or `border_m` failing the whole
  batch with 500 instead of skipping the set; `"maps"` not a list or `"maps_after"` not an integer failing the
  request; over MAX_BATCH (50) sets taken instead of 413. Checks 12, 12b.
- Download: a teammate does not get the sets, gets deleted sets in a full download, misses changes
  after `maps_after`; `"mine"` missing on own sets or set on others'; pages not cut at MAP_PAGE
  sets or MAP_PAGE_CHARS characters of points, or a set bigger than MAP_PAGE_CHARS never sent;
  `maps_more` wrong. Checks 14-16.
- Blacklist: a blacklisted system's sets sent to a commander without `gets_blacklisted`; a system
  taken off the list (admin UI) not sending its live sets again with new map revs. Checks 17, 17b.
- Daily limit: more than MAP_SETS_PER_DAY new sets in 24 h stored instead of 429. Check 18.

## Replaced, and what that hides

| Replaced | By | Failures it cannot see |
|---|---|---|
| plugin 9.0.0 | JSON posts as the plan writes them | a plugin that builds the request otherwise |
| clock | real time; `saved_at` set in the posts | none for these checks |

## Not covered

- The plugin side (merge, compaction, display): its own E2E.
- The Maps page's system/body search and the LIST_MAX cap on a search: same query shape as
  Deposits, not run.
- A commander deleted by the admin: their sets stay and are downloaded, as their seen rows and
  deposits; their centres stop blocking (checks 11b disabled, 11c deleted).
