# E2E: rigs over 6 stored as 6 (2.1.3)

Harness: `e2e/rigs_e2e.py`, about 1 min, no network. Real uvicorn processes and the real plugin's
upload worker, one process and data folder per commander: the checkout in `PLUGIN_DIR`. Release
2.1.2 (git tag `v2.1.2`) as the control. Output in `e2e/out/rigs_e2e/`: `report.txt`, one log per
server.

A spot fits 6 rigs at most; the Rhino Atlas import (measured values) and single players sent up to 13.
2.1.3 stores 7..99 as 6; over 99 still refuses the entry. Rows stored before are capped by `upgrade`
(each with a new rev); the server refuses a db that still holds them, so every update runs it.

## Ways it can fail

- 2.1.2 already caps: the control shows nothing. Check 1.
- 2.1.3 starts on a db that still holds more than 6 (the cap would never happen), or refuses without
  naming `upgrade`. Check 2.
- `upgrade` leaves the 9, caps without a new rev (plugins never download the 6), says nothing, or caps
  again on a second run. Check 3.
- A plugin bookmark with 12 rigs stored as 12. Check 4.
- The spotter's plugin, which still holds 9 locally, sends it again with an edit: stored as 9, or
  quiet rounds raise the rev. Checks 5, 6.
- The teammate's plugin gets more than 6. Check 7.
- Edges: 7 or 99 not stored as 6; 6, 0 or no rigs changed; 100 stored instead of the entry refused,
  or the whole batch refused for it. Check 8.
- The spotter can no longer lower the rigs (12 to 5). Check 9.
- `deposits_cli.py import` stores 13 (it shares `clean_entry`, but is its own path). Check 10.

## Not covered

- EDMC around the plugin (config is a stand-in) and its 30 min between checks (0.5 s here).
- The admin page: it shows the stored value.
- The update scripts themselves (`update.sh`, `install.sh`, `install_aws.sh`): they run `upgrade` when
  `pending_upgrade()` lists anything (install_aws.sh always), read, not run here.
- A plugin that downloaded 7+ before keeps it: the plugin takes the higher of local and downloaded.
