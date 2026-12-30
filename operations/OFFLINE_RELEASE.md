# Offline release rehearsal and drift review

Use the [Air and Mini workflow](../docs/CODEX_WORKFLOW.md#air-and-mini-workflow).
GitHub holds reviewed code and this schema. Keep the actual records private.
This comparator reads two previously prepared local JSON files and reports
differences. It never inventories a running host, follows inventory paths,
repairs files, starts jobs or decides release approval.

## Air

Verify host, owner, current main and instructions. Use an isolated clean
checkout and a dedicated Python environment with requirements.txt. Use a
fresh home, TMPDIR, writable scratch and a minimal environment without
credentials. Enforce blocked network except fixture loopback and block real
external effects before tests. Run the same integration and schedule modules
with injected transports, synthetic records, simulated clocks and explicit
ticks. Never install a scheduler or copy historical archives for development.

Run the full unittest suite and the focused tests in tests.test_release_drift,
tests.test_scheduled_operations and tests.test_reader_operations. Verify
the exact PR head, parent, scope and tree. After publication fetch that
GitHub ref into a clean Air checkout. Record the full commit and tree,
bundle the named ref with its history, verify the bundle and record SHA-256.
Leave the PR in draft until required acceptance passes.

## Mini

Wait for the approved window and monitoring clearance. Recheck identity,
space and paths. Transfer to a new private location outside sync, inboxes
and active trees. Compare SHA-256 to the Air record. In an empty repository
verify bundle prerequisites and advertised head, fetch the named ref, detach
at the exact SHA and check tree, clean status and dependency versions.
Prove denied external effects and protected originals with canaries. Use
fresh independent writable state and immutable input copies for each side.
Reject escaping symlinks, shared writable links and inherited production
configuration. Preserve existing runs. Compare inventories before and after.

Compare scheduled behavior, recovery, delivery suppression and reader output
offline. Retain differences and failure receipts. Rehearse rollback by switching
only a scratch reference back to the previous verified checkout, checking
the old tree and ensuring new scratch observations and journals survive.
Verify the merged revision and repeat required validation before nomination.
Keep commissioned services and independent MLB pins unchanged.

## Inventory v1

Prepare an independently approved per-component baseline and an observed
inventory from the same scope. Use regular private JSON files up to 4 MiB.
Do not use production files as CLI arguments. The following synthetic example
shows the complete field set for a pinned component.

```json
{
  "version": 1,
  "components": {
    "reader": {
      "source": {
        "commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "tree": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
      },
      "runtime": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
      "files": {
        "reader.py": {
          "sha256": "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
          "mode": "0644"
        },
        "active": {"link": "reader.py"}
      },
      "jobs": {
        "reader": {
          "disk": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
          "loaded": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
        }
      }
    }
  }
}
```

- Use full lowercase Git IDs or a source object containing only legacy with
  the SHA-256 of an approved retained manifest. Include every scoped file.
  Use private stable ASCII aliases (letters, digits, dots, underscores and
  hyphens) for names and path segments. Use relative slash-separated keys.
  Record regular file bytes and four octal mode digits. Record each verified
  internal link by its root-relative regular target. Reject external links,
  chains and unresolved paths during inventory. The tool validates declarations
  only and cannot prove filesystem containment.
- Fingerprint runtime using SHA-256 of compact sorted UTF-8 JSON with ASCII
  escapes, no newline or extra spaces. Include interpreter version, dependency
  versions, helper hashes and configuration schema. Independently fingerprint
  disk and loaded jobs in the same normalized format using schedule, timezone,
  enabled state, executable and working directory aliases, allowlisted flags,
  port and writer role. Normalize unordered sets before encoding. Exclude all
  secrets, free-form arguments, volatile logs, mutable data and credentials
  before hashing. Keep the normalization recipe fixed across captures.
- Use empty jobs only for verified absence of jobs. Use JSON null for unknown
  source, runtime, files, jobs or individual disk or loaded fingerprints.
  Never assume coverage from matching omissions. Check inventory completeness
  independently against the expected component and job roster.

```sh
python3 -IB tools/release_drift.py approved.json observed.json --main "$verified_main"
```

The optional full GitHub main ID provides context only. Exit 0 means the
declared inventory matches, including separately approved pins differing from
main. Exit 1 requires review for drift or unknown coverage. Exit 2 rejects
invalid or unreadable input. Field locations use zero-based sorted unions of
component, file and job names to avoid disclosing private labels. A loaded
mismatch blocks even if copied into the baseline. Never regenerate an
approved baseline from unexplained observations.

## Private release receipt v1

Keep the comparator JSON with its two input hashes and the original inventories.
For each run record UTC time, component scope, PR and base/head/merged IDs,
tree, transfer checksum, interpreter and dependency manifest, isolation
results, evidence counts and hashes, test outcomes, exceptions, reviewer and
independence, rollback target and outcome, approvals and outstanding gates.
Record absent checks explicitly. This manual record and offline comparisons
confer no live authority. Preserve failures and reconcile emergency changes
through reviewed Air PRs.
