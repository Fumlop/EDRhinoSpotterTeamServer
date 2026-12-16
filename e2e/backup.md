# E2E: backups at server start

Harness: `e2e/backup_e2e.py`, about 1 min, no plugin, no network. Real uvicorn processes on a scratch
database in `e2e/out/backup_e2e/`; the age of a copy is set with its file time. Output: `report.txt`,
one log per server.

## Ways it can fail

- An update makes two copies: `upgrade`, then the server start (the bug up to 2.1.0). Check 2, with the
  2.1.0 release as control.
- Restarts or a crash loop push the older copies out of the 14 kept. Check 3.
- No copy at all: first start, or the newest copy older than `BACKUP_HOURS`. Checks 1, 4.
- The copy due while the server runs is not made, or made at once. Check 5.
- A copy dated in the future (clock set back) blocks backups. Check 6.
- A failed copy stays in `backups/` and counts as the newest one. Check 7.
- The backup thread dies and nobody sees it: every check reads the folder, not the log.

## Not covered

- 24 h of real time between two copies of one run: that loop is unchanged since 1.0.0.
- `install_aws.sh` and its timer on Amazon Linux: check 2 runs its order (stop, `upgrade`, start).
- A process killed in the middle of a copy.
