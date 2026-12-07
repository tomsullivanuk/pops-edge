# NFL performance by game kickoff

Protocol ID `nfl-game-kickoff-contract-value-v2`. Product Owner approved the design on December 7, 2026. Activation requires a separately authorized effective season and week. Begin at a clean weekly boundary before its first kickoff. Each week belongs to one protocol for the prospective season report.

## Population and measurement

How accurately did the available ELWAY forecast and the contemporaneous Kalshi midpoint estimate each game's final contract payout? Include every official regular-season game in each covered week, including missed games and games without a wager. Use the [v1 protocol](NFL_MODEL_PERFORMANCE_PROTOCOL.md) for contract identity, forecast validation, semantic release identity, two-sided midpoint, payout, paired squared error and outcome corrections. This revision replaces weekly selection, freezing and coverage rules. Lead time varies by game and must be visible.

## A single refresh for the remaining games

Keep an in-progress official week as the automatic target while it contains a game with a known future kickoff. Show target week and open, closed and unresolved game counts. When the schedule leaves the target ambiguous, request week selection. Use official game identity independently of workbook filenames. A single validated import triggers a comparison capture for eligible games in the chosen week. A completed game never receives a new baseline, even if its result has yet to arrive.

## How each game freezes

Use the official kickoff from preserved schedule evidence at the relevant boundary. Require valid, ordered publication, import, validation and capture timestamps. Publication, import and validation must precede kickoff. A qualifying paired price request must start after or at validation and complete strictly before that game's kickoff. Test each response independently within a batch. Unknown kickoff leaves that game unresolved. Preserve earlier schedule observations and correction lineage. An earlier established start can invalidate evidence. A later correction cannot reopen a window that already closed.

For each game, select the latest unambiguous valid ELWAY release for the target week by publication time among versions imported and validated before that game's cutoff. A later eligible release supersedes earlier forecasts for open games even if its comparison capture fails. For the selected release use the first valid paired quote from its import attempt, or a separately recorded pregame retry for a missing quote. An identical import or routine price refresh cannot reset a quote. A missing quote stays a gap. Conflicting newest versions leave selection unresolved. Invalid imports remain visible as rejections.

At kickoff, derive the frozen comparison or gap from recorded evidence. No running process is required at kickoff. Closed games retain their selection across later imports. Score each paired game once after a supported final result. Display official population, awaiting results, scored games, misses and unresolved cases so counts reconcile even when a week has zero captures. Preserve observation times, retries, release, kickoff, forecast age and protocol in the report. Show protocol-specific totals and identify the boundary wherever a season summary spans both protocols.

## Acceptance examples

- Week 10, Friday November 13, 2026. Washington–Giants has started. A first refresh still targets Week 10. Show 14 scheduled, one missed, 13 eligible for capture.
- Week 12, Thanksgiving morning, November 26. Green Bay–Rams started Wednesday. Show 16 scheduled, one missed, 15 eligible. Capture the Thanksgiving and later games in one refresh where valid quotes are available.
- With a Thursday baseline already captured, a genuinely newer Saturday release keeps Thursday's comparison and selects Saturday's release for Sunday. A missing Saturday quote is a visible gap. A duplicate Saturday import cannot replace a successful quote.
- A batch overlaps two kickoffs. A response finishing exactly at its game's kickoff fails eligibility. A valid response for a later game still qualifies. A manual retry can fill only an open game's missing observation.
- Replay historical v1 reports under their recorded activation and evidence boundaries. Existing Week 10 and Week 12 boards may be evaluated in a separately labeled retrospective analysis. These examples establish eligibility counts only.
