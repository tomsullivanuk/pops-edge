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

Apply the [root instructions](../AGENTS.md#air-and-mini-responsibilities) at
each handoff. The device displaying a conversation can differ from the host
running its commands. Identify the executing host and user locally and again
inside any SSH session. Record the mode, current GitHub `main` SHA and
authorized actions. Read-only planning and review may continue if the Mini
is unavailable. Pause work that depends on the missing host.

### Prepare and validate on the Mini

1. Verify the repository, branch, worktree and local changes. Use an isolated
   development checkout based on the agreed revision. Preserve unrelated work.
2. Inspect the complete intended diff. When authorized to commit, verify the
   author identity before committing. Validate the exact candidate from a clean
   checkout with the supported dependencies. Keep temporary outputs outside
   the source tree. See [validation](#4-validate).
3. Record the branch, reviewed base, full candidate SHA, parent(s), tree ID,
   changed files, checks, results and limitations. Use the same base on both
   machines. A correction also identifies the previous published head.

### Transfer the candidate to the Air

Verify the authoritative GitHub fetch and push URLs in an isolated Air
checkout. Fetch current `main` and the required base history from GitHub.
Use the existing private SSH configuration to fetch just the named Mini
branch. Keep GitHub as `origin`. The following commands inspect and transfer
objects without switching branches or publishing. Set `mini_repo` to the
verified SSH repository address, `branch` to the short branch name and
`base` and `candidate` to the recorded full commit IDs.

```sh
(
  set -eu
  git fetch --no-tags origin main
  git fetch --no-tags --no-recurse-submodules "$mini_repo" "refs/heads/$branch"
  test "$(git rev-parse FETCH_HEAD)" = "$candidate"
  git show -s --format='%H %P %T' "$candidate"
  git diff --check "$base" "$candidate"
  git diff --stat "$base" "$candidate"
)
```

Stop on any failure. Compare the printed commit, parents and tree with the
Mini record. Compare the full diff or its digest using identical options on
both hosts. Use the verified SHA for subsequent operations because a later
fetch replaces `FETCH_HEAD`. If history is shallow, obtain missing ancestors
from GitHub and repeat verification. If identity or history remains uncertain,
pause. Do not copy files, cherry-pick, amend or rebase to recreate the candidate.
A changed candidate needs fresh validation.

### Publish and review

1. Use the Air by default. Publish directly from the verified Mini only when
   the [fallback rules](../AGENTS.md#air-and-mini-responsibilities) permit it.
   On the publishing host, check Git push access and the GitHub API account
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
   unverified checks. Keep auto-merge off. Review and accept the exact head.
4. For an authorized merge, recheck the accepted SHA, base, reviews, required
   checks and mergeability. Guard the merge against a changed head. Verify
   the merged PR, new GitHub `main` revision and integrated changes. A merge
   commit can have a different SHA from the accepted head. Record both.

If a write fails or its result is unclear, preserve the error and follow
[GitHub access diagnostics](GITHUB_ACCESS_DIAGNOSTICS.md). Read the remote
branch, PR and merge state before any retry or fallback. Resume at the first
unfinished authorized step. A successful push followed by a failed PR creation
requires checking for an existing PR before opening one. Direct Mini fallback
uses the same checks on the original validated commit without an Air transfer.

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
