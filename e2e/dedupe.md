# E2E: `deposits_cli.py dedupe` (team server 1.6.0)

Harness: `e2e/dedupe_e2e.py`, run with the plugin's Python (3.13, requests) like
`deposits_server_e2e.py`. Writes `e2e/out/dedupe-<timestamp>/` (gitignored: holds a db copy).

Data: every bookmark of the plugin's live db (copied, never written) imported into a scratch
server, first without `planet_radius` (uploads before 8.x: 4-decimal matching, duplicates stored),
then again with it (radius filled, no new rows). Spotter = the bookmark's `commander`.
Client: the plugin (`rs_core.upload`, `rs_core.team`) on a copy of the live db, as the commander
of its own bookmarks.

## Ways it can fail

- The fill does not reproduce duplicates (premise: the test would pass on an empty problem).
- Dry run writes something: a row, a rev, a backup.
- Dry run log file missing, or different from the screen output.
- Dry run and `--apply` pick different deposits.
- `--apply` or `upgrade` while the server runs: writes (two writers numbering rev).
- `--apply` without a backup, or a backup not equal to the db before.
- Kept deposit chosen wrong: a depleted one kept while an active one is deleted; one with fewer
  fields kept over one with more (same depleted state).
- A deposit deleted that is more than 100 m from its kept one, or on another body / material.
- Live pairs within 100 m (same body + material) left after `--apply`.
- A deposit outside every group changed (rev, deleted_time, fields).
- Deleted rows without a new rev (clients never learn); kept row's rev not after its group's
  deleted revs (a client that merged both into one bookmark keeps it flagged deleted).
- A second dedupe finds more groups (not idempotent).
- Client: a team bookmark of a deleted deposit not flagged `deleted_on_server`; a bookmark of a
  kept deposit flagged; an own bookmark flagged.
- Client Settings "Remove bookmarks deleted on server" (`team.remove_deleted`): removes a
  bookmark of a kept deposit, or leaves a flagged one.
- Client full download again (fresh `upload_data.json`): a deleted deposit comes back as a new
  bookmark.
- The data imported again after dedupe (resend of every spotter): a deleted deposit comes back or
  a new row is made.
- Live plugin db written.

## Not covered

- Groups chained over 100 m (x-y 60 m, y-z 60 m, x-z 120 m): z stays as its own deposit by design;
  counted, not checked against a rule.
- Own bookmarks of a deleted deposit stay on the client (own bookmarks are never removed by the
  server); counted as the remaining local pairs.
- Admin UI: dedupe is CLI only.
