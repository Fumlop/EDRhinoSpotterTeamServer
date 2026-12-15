# Remove duplicate deposits

The same deposit can be on the server twice or more: same body, same material,
less than 120 m apart (100 m before 2.0.0). Uploads from bookmarks without a planet radius (plugins
before 8.x) could not be measured in metres and were stored as new deposits.

`dedupe` finds them, keeps one of each and deletes the rest. It needs 1.6.0 or
newer.

## 1. Look first (nothing changes)

In the server folder, the server may keep running:

```
python deposits_cli.py dedupe
```

Windows: `.venv\Scripts\python.exe deposits_cli.py dedupe`
(Linux / Pi: `.venv/bin/python deposits_cli.py dedupe`).

It prints every group and writes the same text to `dedupe-<UTC time>.log`
beside `ed_deposits.db`:

```
dedupe 2026-12-14 21:30:00 UTC, dry run, nothing changed (--apply deletes)
HIP 44291 / HIP 44291 4 a / Monazite
  keep   #812    Alice                  active   5/6 fields  marked 2026-11-02
  delete #1907   Bob                    active   3/6 fields  marked 2026-11-20  38 m
...
70 groups, 74 deposits would be deleted
```

- `keep`: the deposit that stays.
- `delete`: the duplicates, with their distance to the kept one.
- Read the log. Nothing is changed by this step.

**Which one stays:** an active deposit over a depleted one; then the one with
more fields filled (location, rigs, density, amount, terrain, planet radius);
then the oldest. The deleted ones' values (rigs, amount, depleted) are not copied to
the kept one; they stay in the backup and in the deleted rows.

## 2. Delete

1. Stop the server: close the `run_server` window, or `Ctrl+C` in it
   (service: stop the service).
2. Run:

   ```
   python deposits_cli.py dedupe --apply
   ```

   It refuses while the server runs. It prints `Backup: <path>` first: that
   file is your way back. Then the same list as step 1, ending in
   `... deposits deleted`, and a new `dedupe-<UTC time>.log`.
3. Start the server again (`run_server.bat` / `./run_server.sh`, or the
   service).
4. Check: `python deposits_cli.py dedupe` again ends in
   `0 groups, 0 deposits would be deleted`.

## 3. What the commanders see

Nothing to do for them until they want the bookmarks gone:

- At the next download, RhinoSpotter marks their team bookmarks of the deleted
  deposits as *deleted on the team server*.
- They remove them in EDMC > File > Settings > RhinoSpotter >
  **Remove bookmarks deleted on server**.
- Their own bookmarks stay. If they upload one of them again, the server matches
  it to the kept deposit: no new duplicate.

## Undo

Stop the server, copy the file from `Backup: <path>` over `ed_deposits.db`,
start the server. Deposits uploaded after the dedupe are lost on the server.
