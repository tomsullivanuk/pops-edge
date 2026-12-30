# Portable saved reader

Run `python3 -B saved_reader.py --config /absolute/path/to/private.json` from
the checkout with the project dependencies installed. Keep this file outside
the repository. All six keys are required. Use absolute paths to distinct
existing directories and a numeric port (zero selects a free port).

```json
{
  "root": "/example/application",
  "inbox": "/example/automatic-inputs",
  "comparisons": "/example/comparisons",
  "mlb": "/example/reports",
  "state": "/example/private-state",
  "port": 0
}
```

The operator supplies trusted local directories. The application root must
already contain Data/NFL. Missing paths fail startup. No private module
search path, launch agent, browser, preload, provider, notification or
recovery job is started. The process prints its IPv4 loopback URL. Use that
exact address. The reader inherits the canonical NFL and MLB navigation,
saved reports and downloads. /predictions/nfl redirects to the Bet Sheet.
Page load and focus use GET /api/state without preparing cloud files.

Only explicitly wired JSON actions may run. The portable entry point starts
without write bindings. Unbound actions return 405 after authorization.
POST requires the exact single Host, Origin, JSON content type and session
token, no transfer encoding, one exact positive length and an object without
duplicate keys. Limits are 4 KiB or 12 MiB for the upload envelope. This is
a private loopback application, not a remote authentication service.

NCAA/COOPER, scheduler, recovery and live monitoring dependencies are
separate integrations. This launcher does not replace the installed service.

## Optional bindings

The default retains canonical, in-memory NFL replay. The optional
`--schedule-cache` flag uses the configured private state directory for
disposable schedule parses. Keep state separate from data and input trees.
Saved MLB collection receipts must match the selected regular or postseason
package. Their download is digest checked. No MLB update control is installed.

Only `--enable-nfl-actions` binds explicit preparation, generation, accounting
and local upload requests. Generation can acquire provider data when invoked.
Do not enable this flag for a read-only installation. Opening the page alone
does not prepare or acquire anything. An upload requires an existing, separate
Downloads/NFL directory under root. It stages a file there with an append-only
receipt in state and cannot replace the automatic inbox or initiate import.
A workbook requires its own publication timestamp. Refresh and accounting
share the comparisons writer lock. An unfinished refresh remains visible.

## Comparison and operations routes

- GET /season uses verified weekly boards from both stores, with original
  capture chronology. Activity overlays cannot displace the original quote at
  the same instant. Only completed comparison attempts select extra boards.
- GET /api/nfl/sheet-quotes?page=… reads local scheduled observations. A page
  handle expires after eviction from the 64-page in-process cache. The overlay
  checks schedule identity, receipt chronology, response hashes, market matching
  and book values. It never updates reports or triggers acquisition.
- GET /api/nfl/comparisons/status exposes saved or interrupted attempts.
  POST /api/nfl/comparisons/refresh requires the explicit NFL action flag,
  all local guards and a single integer week from 1 through 18. It shares
  the writer lock and writes only comparison artifacts. No Performance import.
- GET /nfl/markets displays scheduled market snapshots and closing benchmarks.
  GET /operations reads retained NFL job receipts on demand. Missing data
  stays unavailable. These views do not run a scheduler, verify live service
  health or grant recovery authority. The operational dashboard for other
  sports, notifications, monitoring and recovery remain separate work.

### Game-day date proof and schedule coverage

When a saved page serializes a stale date, verify the local capture receipt,
selected date, conference, ordered cells and team IDs on every page. Require
complete pagination and unique matches to a fresh pre-capture ESPN schedule
and its registry. The number of scheduled events can exceed the number of
captured matchups only with independent live selection proof. Record each
unmatched schedule event in coverage_gaps with reason no_cooper_matchup.
A gap supplies no forecast. Preserve the prior proof shape for exact slates.
Historical exceptions without live selection proof still require an exact
slate. A missing page, ambiguous matchup or unverified schedule fails proof.

### Game-day percentages

Use the archive decimal check before deriving estimates. Each numeric side
must lie in [0, 100] percent. Accept totals within 0.1 percentage point of
100, including both endpoints. Display the published values. For valid
rounded totals use 100 times each side divided by the published total for
gaps, picks and scoring. Exact totals keep their original values. The Brier
input is the second team's share on the unit interval. Ties make no pick.

Bounds remain nonnumeric. Keep a probability-invalid row in coverage with
its position, identity and reason, without a point forecast, comparison or
score. Preserve the raw cells and the first receipt. This exception cannot
admit an unverified archive, identity, date or incomplete table. Capture
and advance forecasts retain their existing rules.
