# E2E: chart of the spots scouted on the control room (2.3.0, numbers on the bars 2.4.0)

Harness: `e2e/spots_chart_e2e.py`, under 1 min, no network, no plugin: EDMC may run. A real uvicorn
process on a scratch db; deposits go in by `POST /submit`, the chart is read from the admin page.
Output in `e2e/out/spots_chart_e2e/`: `report.txt`, `server.log`, one png per range.

The chart counts live deposits by `marked_time` (no mark time: `uploaded_time`), UTC, in the last
12, 6, 3, 1 months or the last day.

## Ways it can fail

- No deposits: division by zero, or no chart. Check 1.
- A range shows the wrong number of bars, or bars that leave a gap or overlap (a spot lost or
  counted twice at an edge), or bars of the wrong width. Checks 2, 3.
- A spot falls in the wrong bar, or in a range too short for it. Check 4: every bar of every range
  against a count made here from the times sent.
- A spot without a mark time is missing. Check 4 (one is sent without).
- An offset in the mark time is ignored (counted in local time). Check 4 (one is sent with +02:00).
- A mark time in the future (clock of the player's PC; the server takes up to 24 h) breaks the chart, or is
  counted in a bar that does not cover it. Check 4 (one is sent 20 h ahead).
- The number on a bar, its spoken text, its hover text and its height do not say the same. Every chart read:
  a difference ends the run as FAIL. The edges are read from the hover text, so a wrong text fails 2 to 4.
- Deleted deposits are counted. Check 5.
- The range in the address is made up or markup: error page, or the text gets into the page. Check 6.
- The wrong filter link is marked, or the default is not 3m. Checks 2, 6.
- The chart is open without a login. Check 7.
- Bars are in the page, but not visible: the pngs, looked at by a person.

## Not covered

- Other browsers than Edge; narrow windows.
- A run across a full hour or midnight UTC: the harness reads the bars' own edges, but a spot near
  the oldest edge could drop out between sending and reading.
