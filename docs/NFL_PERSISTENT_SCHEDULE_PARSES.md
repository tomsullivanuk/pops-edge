# Disposable schedule parses

The core refresh opts in with its NFL data directory. Standalone refresh
engines and NFLReader default to no disk cache. For an opted-in reader,
pass schedule_cache_data pointing to a separate private directory outside
the evidence tree. No adapter, job or production configuration change is
included. Commissioning or rebuilding a production cache needs separate approval.

Only the verified schedule replay callback can use this shortcut. Each
source and receipt is still checked and outcomes are recomputed for the
requested rule. The reader's existing private snapshot lifetime is unchanged.
Refreshes with the cache retain admitted memory entries at saturation
(32 MiB or 2,048 entries) to avoid cycling through history. Ordinary
refresh engines retain LRU eviction.

## Identity and trust

Entry keys bind schema, source digest, season/week, the current recursion/integer-decoding limits and caller frame depth at the verified-source hook, and a conservative fingerprint. A different recursion budget misses and runs the unchanged parser; only successful parses at that context are published. Tracing/profiling or unavailable context introspection disables disk reuse at that call. Memory hits return independent copies. The fingerprint hashes actual files for nfl_schedule, nfl_performance_sources, retrieve_kalshi_nfl, nfl_forecast_import, the cache codec, datetime, json/decoder/scanner and uuid, plus Python version/cache tag/byte order and deterministic loaded-code identities for schedule parsing/scope, compact extraction and date parsing. Relevant lookup tables are in the fingerprinted modules. Whitespace or unrelated module edits may safely cause misses. No manual version number alone grants compatibility.

An HMAC-SHA256 authenticates binding and every serialized payload byte. The private random 32-byte key is outside the entries directory at `<NFL data>/cache-control/schedule-parses-v1.key`, mode 0600. Directories are owned by the application user, mode 0700. Entries live under `<NFL data>/derived-cache/schedule-parses-v1/entries/`. File reads are bounded, regular-file/owner/mode checked, use no-follow opens and compare opened/named identity before returning. Key changes during an engine's lifetime disable disk use. A missing key with existing entry material is not recreated. Insecure, missing or unauthenticated material falls back, not into scientific authority. Key bytes are never logged.

Trust assumes the same application/OS user boundary as the local code: possession of the private key or code replacement capability can forge derivations. HMAC protects cached entries against accidental corruption/untrusted entry replacement; it does not mathematically prove parser correctness or defend against compromise of the trusted producer/key. Tests compare actual derivations with uncached results.

## Bounds and fallback

Limits are 256 KiB per entry, 64 MiB total, 4,096 entries; conservative publication admission reserves space/count for a temporary name as well as the final name. Count and bytes include pre-existing temporary/unrecognized material; scans stop at capacity. No eviction, automatic deletion, key rotation or repair occurs. Entries are published with a private temporary file and atomic no-overwrite link; only the writer's own temporary file is removed afterward. Interrupted residue consumes capacity safely. Conflicting entries are never silently overwritten.

The strict bounded JSON codec preserves top-level tuple/list conventions and finite JSON scalar precision and returns independent objects. Unsupported/deep/oversized results simply are not persisted; original parsing acceptance/errors remain. Schema, MAC, binding and compact shape failures, permission/I/O errors, full storage or missing identities use ordinary parsing. Failure of that actual parser still propagates as before. Cache trouble does not suppress evidence failures. Stats are bounded counters on the engine's optional `schedule_cache.stats`: disabled, miss, hit, rejected, write, existing, oversized, capacity and write_failure as applicable; no reports or scientific IDs contain cache diagnostics.

Only the engine holding the nonblocking entries directory lock can publish.
Contending engines may read authenticated entries. If initialization fails,
continue with ordinary parsing. Never copy caches or keys to GitHub or
include them in an evidence transfer. Offline timings are workload specific.
