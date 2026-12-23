# E2E: statistics page, find of the day, latest finds, backup alarm (2.4.0)

Harness: `e2e/statistics_e2e.py`, under 1 min, no network, no plugin: EDMC may run. A real uvicorn
process on a scratch db; deposits go in by `POST /submit`, the pages are read from the admin page.
Output in `e2e/out/statistics_e2e/`: `report.txt`, `server.log`, one html and png per page.

Find of the day: rigs x average worth of the material (`deposits_stats.WORTH`), newest UTC day with a
find, by the time of the mark. Latest finds: the 5 newest. Statistics: live deposits by material and rigs.

## Ways it can fail

- No deposits: error page, or a find out of nothing. Check 1.
- The find of the day is the one with most rigs, or with the dearest material, not the product. Check 2:
  6 rigs Water and 1 rig Monazite lose to 3 rigs Ruby.
- A better find of the day before wins. Check 2: 6 rigs Alexandrite yesterday.
- A mark ahead of time (clock of the player's PC) is the newest day. Check 2: 6 rigs Monazite, 20 h ahead.
- Of two equal ones the later wins, so the find changes during the day. Check 2: the second Ruby.
- A deleted deposit stays find of the day, or in the lists and totals. Check 3: the best one is deleted.
- Latest finds in the order of the upload, more or fewer than 5, badge on the wrong line. Check 4.
- A part of a bar has the wrong number, colour or place; a total leaves out spots without a rig count, or
  counts depleted ones as not depleted. Check 5: every number against a count made here.
- A material with few spots or none vanishes. Check 5: the two lists below the bars.
- Markup in a commander's or body's name gets into the page. Check 6.
- The alarm stays off although no backup was made, or is on all the time. Check 7: copies 24.5 h and 26 h
  old, no copy, and after *Back up now*.
- The list of backups is on the control room, or cannot be reached from the menu (*Backups*). Check 7.
- The backups or the log open without a login. Check 8.
- Log page: an older file shown (a sort of the names as text puts `.9` after `.10`), or a file of another
  name; more than the last 256 KiB read, or a line cut at its start; oldest on top; markup in a line
  as markup; Refresh shows the old end, or more than 500 lines. Check 9: a seeded `.10` of 400 lines
  of 1 KB, decoys `.9` and `server-other.log`, then 600 more lines and a second load.
- The statistics are open without a login. Check 8.
- The numbers are in the page, but not readable: the pngs, looked at by a person.

## Not covered

- Other browsers than Edge.
- What an invited admin sees: `deposits_server_e2e.py` check 31 (*Backups* without *Back up now*, no *Log*).
- The Log page without a log file (`LOG_DIR` cannot be written): the page says the log is on the console.
- A run across midnight UTC: the finds of "today" would be yesterday's.
- Whether the prices are right: `deposits_server_e2e.py` check 21 compares them with the plugin's sheet.
