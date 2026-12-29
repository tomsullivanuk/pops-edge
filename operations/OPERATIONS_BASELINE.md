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

## Offline boundaries

Use separate private copies for state, inputs, output archives and lock files. Supply mock transports, a test clock where supported, and recording callbacks for sends, mirrors, preload, restart, browser and workflow actions. Native Swift sources are separate helpers. Only their self-tests belong in offline validation. No commands here install a service or pair an account.

On the installed reader the ELWAY inbox check runs every minute and snapshots every two minutes. Use Watch.check and Dashboard.collect explicitly in a harness. Preload.step handles one pending request with a supplied read function. The installed startup and completed-refresh triggers remain unbound. Page viewing alone cannot dispatch these jobs. The existing portable reader still serves its original Operations route. The new dashboard and recovery controls require separate integration and review before any cutover.

Scheduled NFL tests use synthetic responses. The transport must preserve the deployed distinction between normal markets and eligible championship events. No live routing, browser startup, provider credentials or user data are included. The ELWAY shadow check has no import authority. Never use a replay to replace prospective evidence.
