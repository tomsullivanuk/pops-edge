# Operations source baseline · December 29, 2026

The schedule inventory in [installed-schedules.json](installed-schedules.json) records launchd timing keys for 14 Mini jobs. It contains no launch arguments or deployment configuration. It is never read by a scheduler. Activation, provider access, credential pairing, recovery controls and deployment each remain outside this offline baseline.

| Installed job | Local schedule or trigger | Offline implementation |
| --- | --- | --- |
| cooper.capture | 08:00 Central | cooper_capture.daily and cooper_window with an injected page |
| cooper.health | At load, every 600 seconds and at 08:30 | cooper_recovery.run and cooper_health.assess |
| cooper.import | At load and every 300 seconds | cooper_watch.poll on private local copies |
| ncaa.pilot | At load and hourly at :05 | scheduled_operations.ncaa_tick |
| ncaa.registry | 06:30 | scheduled_operations.registry_check, inspection only |
| nfl.periodic | At load and every five minutes on the clock | nfl_periodic.run and nfl_postseason |
| elway.shadow | 08:37, 12:37, 16:37, 20:37 through January 11 | scheduled_operations.shadow_tick and elway_shadow.run |
| operations.health | At load and every 300 seconds | edge_health.run with an injected probe and diagnostic callback |
| recovery.watch | At load and every 120 seconds | recovery_watch.Watchdog with injected actions |
| phone-alerts | At load and every 60 seconds | scheduled_operations.phone_tick |
| heartbeat | At load and every 30 seconds | scheduled_operations.heartbeat_tick |
| saved-reader | At load, kept alive with a ten-second throttle | Existing portable saved_reader plus separately callable edge_ops.Dashboard |
| pr17c1.prospective | Every 30 seconds | Existing pinned MLB activation entry point |
| pr17c1.lifecycle | Hourly at :07 | Existing pinned MLB lifecycle entry point |

Launch times describe opportunities to run. Receipts establish what happened. launchd can coalesce delayed events. The observer's 30-second evaluation interval does not set external heartbeat frequency. Recovery must retain original failures. COOPER allows at most two retries, ten minutes apart, before 09:00 Central under the existing eligibility checks. A valid separate import can establish recovery without replacing an earlier failure. A rejected or partial future forecast still has its own coverage status.

The NCAA collection window is half-open from 2026-12-22 22:00 UTC to 2027-04-06 05:00 UTC. Registry inspection begins December 25 Central. NFL regular-season polling ends January 20 and periodic work stops February 22 Central. Keep distinct postseason schedules, market identities and kickoff cutoffs.

## COOPER page transitions

Each saved page remains diagnostic until the usual verification and import.
For paginated tables, `diagnostic.transitions` records the expected position,
elapsed milliseconds, active frame and document checks, filters, range, Next
state, pointer and click observations, and a digest of the ordered team IDs.
A returned browser action alone cannot distinguish a missed click from a
delivered click with no update.

Within one 30-second click and wait budget, allow one in-document activation
only when the same pointer pressed the original Next and released on its
replacement, the original detached, no click was observed, and the same
document still has the unchanged saved view. A delivered click gets no replay.
Require one observed Next click, an exact contiguous range and fresh identities
before saving. Recheck saved forecast cells before reactivation. On a date
switch, reject any target page that still contains a matchup observed on the
immediately preceding date, including rows visible before an advance-only
retry. A whole page of identical matchups across dates remains ambiguous
even after a repaint or reorder. A genuine rematch can therefore need review.
Frame inspection timeouts do not qualify as click or range timeouts. Preserve
partial failures and normal retry eligibility. The in-page action never starts
another capture.

For the optional DOM regression, inject a fresh blank Playwright Chromium page
with a disposable profile and network denied into
`tests.cooper_pagination_browser.exercise(page)`. It uses only synthetic
iframe markup, real snapshot readback, and a deliberate 30-second timeout.

## Offline boundaries

Use separate private copies for state, inputs, output archives and lock files. Supply mock transports, a test clock where supported, and recording callbacks for sends, mirrors, preload, restart, browser and workflow actions. Native Swift sources are separate helpers. Only their self-tests belong in offline validation. No commands here install a service or pair an account.

On the installed reader the ELWAY inbox check runs every minute and snapshots every two minutes. Use Watch.check and Dashboard.collect explicitly in a harness. Preload.step handles one pending request with a supplied read function. The explicit offline bindings below do not start the installed background loops. Page viewing alone cannot dispatch these jobs.

Scheduled NFL tests use synthetic responses. The transport must preserve the deployed distinction between normal markets and eligible championship events. No live routing, browser startup, provider credentials or user data are included. The ELWAY shadow check has no import authority. Never use a replay to replace prospective evidence.

## Offline reader integration

Use only private copies and a fresh, private state directory. The default
saved reader retains its existing routes. To inspect the Operations dashboard
locally, supply the usual saved-reader config with port 0 and pass
`--offline-operations`. The optional `ncaa` path points to the copied support
tree containing COOPER and NCAA-pilot-202612. Put copied MLB operations
receipts in `state/mlb-operations`. Keep all inputs separate from state.
Only use a private, writable copy of the comparisons store with its own
refresh.lock for retry exclusion. Never reuse a production lock or profile.

This mode disables NFL actions. It collects one snapshot and attempts one
saved NFL Performance preload before serving. Recovery starts paused for new
state. The authenticated toggle affects only the private recovery journal
under `state/recovery-3a`. Missing and overdue records remain visible.
Refreshing the view never collects data, starts preload or imports files.

For deterministic tests use `saved_reader.make_handler(config, operations=True)`.
The caller drives the following individual opportunities through `handler.ops`.

- `startup()` collects a dashboard snapshot and queues a read.
- `collect()` updates the snapshot. No timer is installed.
- `check_workbook(prepare=..., generate=...)` uses recording fakes only.
  Supply a private baseline under `state/elway-watch`. Missing baseline
  means attention. A durable claim survives interruption and restart.
- A completed workflow run queues a read after writer release. An incomplete
  or failed run queues nothing. `preload.step()` consumes one pending read
  through the same reader cache. A busy writer defers it. Recovery.warm
  allows one bounded retry when enabled and eligible. The scheduled NFL
  callback remains separate. No automatic loop consumes later requests.

Keep single-writer cache admission and COOPER's separate output store.
Whether to offer an equivalent inbox summary outside the input tree remains
a Product Owner decision. Do not copy the installed summary writer.

## Runtime inventory

The offline reader and tests use Python 3.14.5 on macOS with the four
pinned packages in requirements.txt. Isolate the following optional components.

- The installed browser workflows use Playwright 1.66.1, greenlet 3.5.6 and
  a Chrome channel. Offline tests inject pages. No browser, login, profile
  or provider access is required for this mode.
- The installed MLB signing environment includes cryptography 50.0.2,
  cffi 2.1.1 and pycparser 3.12. Keep the existing pinned MLB installation
  independent. The offline reader needs neither signing nor keys.
- Swift 6.4.2 built the native helper self-tests. Real delivery and pairing
  require separate macOS services and approvals. Never copy those bindings
  into a replay environment.

These are observed versions. They do not authorize installing services,
scheduling tasks, acquiring data, changing credentials or switching traffic.

## Explicit private reader lifecycle

The CLI above stays single-step. A commissioning harness may instead use the
same server with a single, scoped owner. No dispatch is supplied by default.

```python
with saved_reader.server(config, operations=True) as http:
    with reader_lifecycle.running(http, prepare=fake_prepare, generate=fake_generate):
        http.serve_forever()
```

Use recording effects and local fixtures only. Acquire exclusive locks on the
private state and comparisons directories before startup. Keep both directories
fixed for the owner's lifetime. A second owner of either fails closed. The
owner checks workbooks at startup and every 60 seconds, collects Operations
every 120 seconds starting immediately, and consumes coalesced startup and
completed refresh requests separately. Keep the separate periodic writer callback. For an in-process fixture, pass
a callback requesting preload after writer release. Do not start another
consumer or the incumbent's loops. Missed ticks are skipped.

A busy writer defers admission. Reads use the existing content-verified
snapshot without monopolizing the writer during rendering. Workbook effects
must enforce writer exclusion at dispatch. Existing exclusive forecast claims
survive restart. A claim without completion requires review. A restart rereads
current NFL reports once, even after a crash between release and notification.
Drain requests before leaving the context. Workers and tracked generation must
finish before ownership is released and the cache closes. If drain stalls,
keep the other owner stopped and inspect the writer. Reader recovery controls
remain independent of normal monitoring. No schedule, input summary, transport
or delivery configuration is installed here.

Workbook duplicate checks also accept historical confirmed Excel attempts
referencing a verification file. Use only the identifier from that reference
and validate the local receipt, workbook bytes and review. Ambiguous or
damaged records remain visible for inspection and cannot authorize dispatch.

## COOPER single tables and supervised previews

A complete single table may contain 1 through 25 games. Require the empty
end marker and no pager in the live view, plus the matching single table,
row count, empty marker and closed credit footer in the archive. A full
first page alone proves nothing about later games. The legacy exception
for unconfirmed short receipts remains limited to fewer than 25 games.

An explicitly authorized supervised advance may be added once under
`COOPER/attempts/<observed>/supervised/<target>/`. Use a fresh capture
with its real timestamps and the normal future snapshot layout. The parent
receipt has kind `supervised_advance`, no retry index, no daily pages and
one requested future date. Publish the verified directory as a unit.
The reader applies the usual archive, chronology, conflict and matchup
checks. Preserve scheduled results, failed receipts and retry limits.
This path does not authorize a capture or a retrospective repair.

## COOPER passive diagnostics

During the existing Table activation, record whether a click was requested,
whether the call returned, and which trusted Table events the in-frame
observer saw. A sample after activation and another on failure report
Table and Capsules pressed states, table row count, date, range, document
visibility and focus. A missing sample means unknown. The failure sample
uses the visible candidate at inspection time. It does not prove document
continuity. Next transitions distinguish any observed pointer events from
those matching the button. A prior event listener can hide events even when
the browser delivered them. Zero observed clicks never authorize replay.

The prospective worker records the failed stage and saved page count when
known, with bounded control observations if available. A closed page does
not establish what closed it. No free-form page content, error text,
browser traces or URLs are needed. These fields confer no admission or
retry authority. Preserve the existing budgets, date checks, page validation,
ownership and publication rules. Qualify the separate daily host adapter
and prospective worker before any activation.
