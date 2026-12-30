# Codex Pull Request Workflow

This is the standard Pops' Edge workflow, adapted from the established Library
Valuation PR process. The unit of work is one narrowly scoped, reviewable PR.

## Standard PR prompt

Use this standard copy-ready structure:

```markdown
# PRX — Descriptive Title
## Context
## Objective
## Requirements
## Constraints
## Acceptance Criteria
## Completion Report
```

Prompts focus on product outcomes, avoid unnecessary implementation
prescription, state architecture boundaries and unchanged contracts, favor
focused PRs, and separate research, documentation, architecture, and
implementation when warranted. Requirements should include inspection,
validation, documentation, and authorization boundaries where relevant.

## Codex Role

### Product Owner

The user owns product vision, priorities, budget, tradeoffs, and approval of
material product decisions.

### Product Manager and Chief Architect

ChatGPT clarifies product goals, identifies unresolved architecture questions,
defines architecture, records durable product and design decisions, determines
PR scope and sequencing, decides whether documentation must precede
implementation, and performs product and architecture review of completed work.

### Implementation Engineer

Codex inspects the repository, implements the approved scope, makes routine
engineering decisions that do not alter product or architecture, writes and
runs tests, validates the result, and reports completion.

### Conflict rule

Architecture and product decisions precede implementation. If implementation
conflicts with the documented product model, architecture, contracts, or
approved PR scope, Codex must stop the affected work and report the conflict
and available options. Codex must not invent a local workaround or make an
implicit product decision.

### Review standard

Passing tests alone is not sufficient for approval. Implementation must also
match the documented architecture, preserve existing contracts, remain within
approved scope, and maintain long-term product coherence.

## Air and Mini workflow

Follow [host responsibilities](../AGENTS.md#air-and-mini-responsibilities).
Verify hostname and user before discovery and again inside SSH. Report the
execution context privately. Verify current GitHub main and read its complete
root AGENTS.md. Confirm the intended paths, clean state and approvals. If a
host is unavailable, pause its steps. Never forward credentials or unlock a
Keychain to publish.

### Develop on the Air

Use a clean nonsynced checkout and dedicated environment. Keep private test
home, fixtures, temporary state, logs and receipts outside Git. Use the same
integrations and schedule functions as production with fixture transports,
explicit simulated ticks and fake delivery. No live scheduler, provider,
browser, inbox, production credentials or original archive on the Air.
Check branch, base, diff, tests, untracked files and staged paths before each
authorized commit. Verify author identity and both origin URLs. Record the
base, branch, parents, full SHA, tree, changed paths, checks and limitations.
Validate from a clean checkout and preserve tested history.

### Publish and review

1. Publish from the Air. Check Git push access and the GitHub API account
   separately, without a test write. Immediately before writing, verify the
   repository, current base, remote branch and matching PRs. If the base moved,
   assess the changes and revalidate affected behavior before continuing.
   Stop on unexpected head changes or a conflicting PR.
2. For a new branch, confirm the name is unused. For corrections, verify the
   existing draft and confirm its expected head is an ancestor of the new
   candidate. Push only the verified SHA to the named branch with a normal
   non-force push and no additional tags. Check the remote SHA after the push.
3. When authorized, open a draft against the intended base or update the
   existing draft through its branch. Verify the PR's head, base, commit list,
   file changes, description and draft status. Report the link and any
   unverified checks. Keep auto-merge off. Conduct a separate acceptance
   review of the exact head. Complete any required Mini checks below before
   acceptance. Keep the PR in draft through corrections and review until a
   transition is authorized.
4. For an authorized merge, recheck the accepted SHA, base, reviews, required
   checks and mergeability. Guard the merge against a changed head. Verify
   the merged PR, new GitHub `main` revision and integrated changes. A merge
   commit can have a different SHA from the accepted head. Record both.

If a write fails or its result is unclear, preserve the error and follow
[GitHub access diagnostics](GITHUB_ACCESS_DIAGNOSTICS.md). Read the remote
branch, PR and merge state before any retry. Resume at the first unfinished
authorized step. Check for an existing PR after an uncertain creation result.
Only a new explicit owner exception permits publishing from the Mini.

### Stage from Air to Mini

Fetch the verified GitHub head on the Air. Create a Git bundle from its named
ref and record its SHA-256, full commit and tree. After the staging window
opens, transfer over verified SSH to a fresh private Mini root. Check the
checksum, bundle prerequisites and advertised ref before import. Check out
the exact detached object and verify clean status, tree and dependencies.
Leave prior runs intact. The Mini needs no GitHub credentials.

Prove separate writable state, denied egress, protected originals and simulated
external effects before replay. Compare frozen local copies and preserve input
inventories and failure records. Record results and reviewer limitations.
Repeat affected checks on corrections. Reverify the actual merged SHA and
tree and repeat required offline validation before release nomination.
Investigate unexplained differences. Never fix drift automatically.

### Deploy on the Mini only with authorization

Reverify the target immediately before changing production. Identify the
approved merged revision, deployed source, adapter, service configuration,
working directory and data roots. Compare the deployed files with the approved
changes, preserve local integrations and record a rollback path. Resolve any
unclear differences before writing. For a targeted deployment, document the
exact files and deviations. Verify service health and the affected behavior,
check evidence preservation and report limitations. Routine collection and
monitoring must remain independent of the Air.

## 1. Confirm the contract

Before editing, restate the objective, in-scope work, exclusions, acceptance
criteria, validation, and authorization boundaries. Treat the current worktree
as user-owned: inspect existing changes and do not overwrite, discard, stage,
or commit unrelated work.

## 2. Inspect before changing

- Read current-facing and developer documentation.
- Inspect relevant source, tests, configuration, scripts, and git status.
- Search for existing conventions and external dependencies.
- Establish the behavioral baseline and identify files expected to change.

If the requested scope conflicts with existing uncommitted work, preserve that
work and report the overlap.

## 3. Implement the smallest coherent change

- Keep the PR aligned to its stated objective.
- Prefer durable documentation and explicit contracts over speculative
  abstraction.
- Preserve backward compatibility unless the PR explicitly changes it.
- Do not edit generated outputs, local data, archives, virtual environments, or
  credentials.
- Do not perform excluded release operations such as commits, pushes, tags, or
  repository/directory renames.

## 4. Validate

Run validation in proportion to risk. Unless a PR specifies stronger checks,
the Pops' Edge baseline is:

```bash
./venv/bin/python -m unittest discover -s tests
./venv/bin/python -m py_compile *.py tests/*.py
bash -n update_all.sh update_wagers.sh update_worldcup.sh
```

Also:

- search for hard-coded repository paths when changing product structure;
- inspect `git diff --check`;
- inspect the complete diff and diff summary;
- report skipped or environment-dependent checks explicitly; and
- confirm generated artifacts and user-owned changes were not accidentally
  added.

Validation commands must not invoke live update workflows unless the PR
explicitly requires and authorizes their external side effects.

## 5. Review handoff

Do not commit until the user reviews the completion report when the task
requires review-first handoff. After approval, stage only the intended files,
inspect the staged diff, and commit with a focused message. Push, tag, release,
and rename operations require explicit authorization.

Review evaluates whether the product objective was met, architecture and
unchanged contracts were preserved, unapproved policy was avoided, provenance
and failure behavior are clear, tests validate product semantics, deferred work
is documented, and scope remained bounded. Passing tests alone is not
sufficient for approval.

## Documentation expectations

- Update durable documentation in the same PR as the decision or behavior it
  describes.
- Keep `README.md` current-facing and concise.
- Use `ARCHITECTURE.md` for present system boundaries, `ROADMAP.md` for ordered
  direction, `BACKLOG.md` for uncommitted work, and `CHANGELOG.md` for shipped
  or planned version history.
- Put release-specific scope in a release plan and operational release gates in
  `RELEASE_CHECKLIST.md`.
- Preserve historical and provider-specific names when renaming them would
  misrepresent compatibility or scope.
- Do not edit generated reports as documentation.

## Release workflow

1. Confirm every release-plan PR is reviewed and its acceptance criteria are
   traceable.
2. Run the complete deterministic validation suite from a clean, supported
   environment.
3. Complete `RELEASE_CHECKLIST.md`, documentation, migration notes, known
   limitations, and rollback guidance.
4. Inspect status and staged content; keep local/generated artifacts out.
5. Obtain explicit approval before the release commit, tag, push, hosted
   release, repository rename, or other external mutation.
6. Create the approved release artifacts and verify the resulting tag/remote.
7. Record the release in `CHANGELOG.md` and report any post-release follow-up.

## Completion report

Use these exact sections:

### 1. Summary

State the outcome and scope in a few sentences, including preserved behavior.

### 2. Repository State Before PR

Describe the branch/worktree state observed before editing. Clearly distinguish
pre-existing modifications and untracked files from work performed in the PR.

### 3. Files Changed

Separate `Modified` and `Created`. List each intended file and its purpose.

### 4. Key Decisions

Record naming, compatibility, sequencing, architectural, or operational
decisions and why they were made.

### 5. Acceptance Criteria

Report each criterion with `✓` or `✗` and evidence.

### 6. Tests and Validation

List exact commands and results. Include path searches, syntax checks, and
diff checks where applicable. Explain anything not run.

### 7. Risks and Open Questions

Identify unresolved dependencies, assumptions, follow-up work, or `None`.

### 8. Git Diff Summary

Summarize only changes made by the current PR. If worktree-wide Git output
includes pre-existing work, say so and do not attribute it to the PR.

### 9. Git Status

Separate pre-existing repository changes from current-PR changes. State
explicitly whether anything was staged, committed, pushed, tagged, or renamed.

### 10. Suggested Next PR

Name the next PR in the release plan and summarize its bounded objective.
