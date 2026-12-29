# NFL public market reads

NFL capture keeps the public series, catalog and order book route checks.
The shared client coordinates starts through a per-user SQLite ledger.
It spaces admissions by at least 150 ms, rejects duplicate URLs within a
capture attempt and honors cooldowns and enclosing deadlines. A local hold
fails the attempted read. There is no automatic retry or bypass. The client
retains the Mini's 30-day housekeeping policy for coordination metadata.
This ledger holds no response bodies. Original receipts and research evidence
live separately and are never pruned by the coordinator.

The Bet Sheet creates one discovery dictionary per workbook. A complete
capture can supply the series and all catalog pages to another slice that
opens after discovery finishes and within 60 seconds of its first request.
A clock reversal before discovery finishes or expiration requires a new
catalog. A partial or failed source cannot seed reuse. Each selected order
book is requested afresh. Independent research captures omit the dictionary.

Reused receipts retain their original response bytes and times. The summary
records the original run, slice opening time and reused request count.
The request count covers new attempts including local failures. It excludes
copied receipts and is not proof of provider dispatch. The board preserves
the new manifest-bound shared discovery receipt. Replay verifies its source
identifier, timing and counts against the saved slice and rechecks the
catalog chain locally. It does not require the original run directory.
Existing ordinary captures keep their previous replay contract.

Only NFL calls are connected here. No other sport, scheduler or production
configuration changes. Validate with fake responses and temporary ledger
directories. Deployment and live acquisition require separate authorization.
