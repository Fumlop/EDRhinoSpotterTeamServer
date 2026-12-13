# E2E: `deposits_cli.py import` (team server 1.4.0)

Harness: `e2e/import_e2e.py`, run with this repo's venv. A scratch db and `.env` in
`e2e/out/import-<timestamp>/`; the real CLI as a subprocess, the real server (uvicorn) for the
upload before and the download after. The repo's `.env`, db and `server.pid` are not read or written.

Input: a JSON file, a list of entries in the `/submit` format (README, Porting your own data);
`commander` in each entry is the spotter.

## Ways it can fail

- Server running: the import writes anyway (two writers numbering `rev`).
- `--check`: writes something (rows, `rev`, commanders, a backup).
- No backup before a real import.
- A bad entry (non-surface material, latitude 95, missing field, no commander name):
  stored, or stops the whole import, or skipped without its index and reason printed.
- A deposit already on the server (same body, material, within 100 m): a second row;
  its spotter replaced by the importing commander; the teammate's amount not taken.
- Two entries of one deposit in the file: two rows.
- A commander not on the server: not added, or added twice (same name with spaces), or added without
  a key printed, or the key not working. A disabled commander as spotter: enabled, or no note printed.
- Imported deposits: no `rev` (never downloaded), `spotted_by` wrong, terrain lost.
- The same file imported twice: new rows or new `rev`s (not idempotent).
- Counts printed not matching what was stored.

## Not covered

- Files over a few hundred entries (speed): the import runs one transaction, as an upload batch does.
- CSV or other formats: JSON only.
