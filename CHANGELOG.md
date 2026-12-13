# Changelog

## 1.0.0

First release as its own repository. Until now it was `examples/deposits_server` in
[EDRhinoSpotter](https://github.com/Fumlop/EDRhinoSpotter); the history came along.
Works with RhinoSpotter 8.0.0 and with older plugins (access key on every upload).

- One row per deposit (same body + material within 100 m, same `system_address` when both have one); the first uploader is the spotter.
- Upload tokens: the access key gets a token valid 42 days; disable stops key and tokens.
- Team download: `after` / `rev`, 200 deposits per answer, gzip.
- Depleted: set by anyone; cleared when a commander sends `mined_again_at` newer than the mark.
- Limits: 50 entries and 256 KB per request, 120 requests per minute per key, 250 fresh new deposits per commander per 24 h; plausibility (surface materials, dates 2014-12-16 to 24 h ahead UTC, ranges, names up to 64 characters).
- Backups into `backups/` at start and every 24 h, 14 kept; `deposits_cli.py backup`.
- Settings in `example.env` / `.env`; `install.sh` / `install.bat`; `run_server.sh` / `run_server.bat`.
- Access keys 256 bit; db and backups owner-only on Linux.
- Release check at start and every 7 days (log WARNING); `update.sh` / `update.bat` stop, update, install, start. E2E (plugin repo, check 25) with a local fake release: Windows; Linux not run.
