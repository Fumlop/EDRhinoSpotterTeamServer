# CLAUDE.md

RhinoSpotter Team Server: the server a team runs to share RhinoSpotter bookmarks.

- The client is the RhinoSpotter EDMC plugin: https://github.com/Fumlop/EDRhinoSpotter.
  The protocol between them is the plugin's `docs/UPLOAD.md`; a change on one side is checked
  against the other, in the same session when both are checked out.
- End-to-end tests live in the plugin repo (`rs_e2etest/deposits_server_e2e.py`): they drive
  the real plugin against this server. Run them after every server change.
- Copied from the plugin, keep in step: `MATERIALS` (plugin `rs_core/spotmark.MATERIALS`),
  `MAX_NAME` (`rs_core/share.MAX_TEXT`), `MAX_ADDRESS` (`rs_core/share.RANGES`).
- Comments in technical register, numbers with units, as in the plugin's CLAUDE.md.
