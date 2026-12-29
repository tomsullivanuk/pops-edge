# NFL routine completed-week fetching policy

December 1, 2026. Product Owner approved stopping routine prior-week research
result fetching once every game has a validated final result, with an explicit
historical revisit available for an exceptional correction. This governs fetching
operations; it does not change the digest-bound research protocol, scoring,
prospective enrollment, original capture times, fixed cohorts or correction replay.

Existing immutable raw schedule/results are the durable memory. Each research
refresh freshly verifies the chain and referenced sources once, and derives a
refresh-start completion set. No permanent flag or saved report has evidence
or capture authority. Completion requires the entire retained official game
population (including research-excluded starting games), consistent identities,
known kickoffs and validated final summaries whose source receipt completion is
strictly after both the kickoff and any reported actual start. Receipt completion
must not exceed archive/event insertion time or the analysis boundary. Later
attachment cannot rescue an at/before-start response. Unknown,
removed, postponed, conflicted, unsupported or incomplete games keep a week active.
Validated finality is independent of whether any research quote was captured;
completion never claims complete research Coverage.

Automatic selection skips research schedule requests and full selection reports
for completed weeks. Routine enrolled-week outcome fetching also skips them.
Unfinished weeks retain the original ordered observation, report and target errors.
The existing capture service remains the authority for actual import eligibility.
Historical saved-report replay/generation, final summary, all-workbook Bet Sheet
acquisition, freshness guards and Mini adapter behavior remain unchanged. A week
completed during this refresh is eligible for suppression on the next refresh.

Accepted operating tradeoff: this routine will not discover a rare later provider
correction for a completed week. Explicit outcome acquisition remains available
through `operate_nfl_performance.py --store ... outcomes --season ... --week ...`;
that command does not consult completion suppression. Use the existing explicit
report command at a new actual analysis boundary if publication is authorized.
Do not overwrite prior receipts, reports, outcomes, activation or research quotes.
New locally retained observations are checked on the next refresh, and historical
reports still validate their own pinned boundaries normally. Ordinary workbook
schedule acquisition may also retain changed evidence; its scope is unchanged.

No weekday or elapsed-calendar assumption proves completion. Cancelled or otherwise
unsupported games may require manual attention; this policy does not fabricate a
final result. The completion set is a local refresh-start snapshot, not a permanent
provider-finality guarantee, a cross-refresh validation cache or recovery subsystem.
