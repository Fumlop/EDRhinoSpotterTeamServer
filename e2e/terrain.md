# E2E: terrain words

Harness: `e2e/terrain_e2e.py`, about 1 min, no network. Real uvicorn processes and the real plugin's
upload worker, one process and data folder per commander: the checkout in `PLUGIN_DIR` (8.2.3 or newer)
and its tag `v8.2.2`. Output in `e2e/out/terrain_e2e/`: `report.txt`, one log per server.

## Ways it can fail

- `rough` from the plugin stored as none (the bug up to 2.1.1). Checks 1 (control, release 2.1.1), 2.
- 2.1.2 refuses a 2.1.1 database, or needs `upgrade`. Check 2.
- A bookmark sent as `rough` to 2.1.1 stays without terrain after an edit. Check 3.
- `flat` or `hills` lost, or the spotter's change of a stored terrain not taken. Check 4.
- The teammate's plugin does not get `rough`. Check 5.
- 8.2.2, which does not know the word, loses the bookmark or its sync stops. Check 6.
- A word no plugin knows yet is not stored, or stops a plugin. Check 7.
- Junk stored and handed to every plugin: capitals, blanks, markup, other alphabets, over 10 letters, not
  a string; or the whole upload refused for it. Check 8.
- A teammate changes the spotter's terrain. Check 9.
- Going back to 2.1.1 fails on the database, or loses the word. Check 10.

## Not covered

- EDMC around the plugin (config is a stand-in) and its 30 min between checks (0.5 s here).
- `import` with a new word: the same `clean_entry` and `store`.
- The admin page: it shows no terrain.
