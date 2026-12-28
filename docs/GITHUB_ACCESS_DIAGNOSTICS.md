# GitHub access diagnostics

Use this checklist when a GitHub operation unexpectedly fails. Capture the
failure **before retrying, requesting elevation, responding to an approval
prompt or restarting the session**. Keep the original session open.

## 1. Preserve the first failure

Record UTC time, local offset, app version, viewing device, execution host,
session label, local/SSH/cloud mode, visible network restrictions, tool and
operation. Copy the exact error, exit or HTTP code and approval prompt with
sensitive values replaced by `[REDACTED]`. Note whether a prompt was absent,
pending, declined or expired. Never repeat a write to reconstruct the error.

Keep the incident record private and outside Git. Omit credentials, headers,
cookies, tokens, key material, private URLs, raw auth JSON and environment
dumps. Redact host and user identifiers before sharing externally.

## 2. Compare independent contexts

Run the [probe](../tools/github_access_check.py) once per context from the
repository root. Use the corresponding line in each environment. Verify the
actual execution host and user. The device displaying a chat may differ from
the host executing commands.

```sh
python3 -IB tools/github_access_check.py original failure local
python3 -IB tools/github_access_check.py terminal failure local
python3 -IB tools/github_access_check.py fresh failure local
```

- Start in the failing session. Replace `local` with `ssh`, `cloud` or `unknown`
  as appropriate. Mode is a supplied label.
- Compare with ordinary Terminal and a **new** ChatGPT session verified to
  execute directly on the same host as the failure. Aim for two minutes between
  samples. Record time gaps. Reopening the same chat is not an independent check.
- If a context, tool or network request is unavailable, record why and continue
  with permitted checks. If GitHub itself blocks access to these instructions,
  use an existing local copy and record any unverified revision.
- Use `baseline` instead of `failure` during healthy operation. On recovery,
  repeat with `recovery` in each available context. Distinguish a working new
  session from recovery of the original session.

The probe prints UTC timestamps and selected fields to stdout. It checks DNS,
public HTTPS endpoints and active GitHub CLI authentication with automatic
refresh disabled. It skips authentication if that option is unavailable.
Do not sign in, change settings, grant permissions, refresh credentials, run
test writes or modify services as part of diagnosis. Existing authorization
and deployment rules still apply.

## 3. Record and interpret the difference

| Measurement | Original | Terminal | Fresh | Recovery by context |
|---|---|---|---|---|
| Time, host, user, mode and policy | | | | |
| Network flag and DNS results | | | | |
| HTTPS status and curl exit per host | | | | |
| CLI version, active auth state and error markers | | | | |
| Redacted error and approval prompt | | | | |

An unset restriction flag alone proves nothing. If only the original session
fails, investigate its policy or routing. If both ChatGPT sessions fail while
Terminal works, look for a shared execution restriction. If every context
fails, compare GitHub with the independent Apple control before attributing the
failure to GitHub. DNS failure leaves credential validity unknown. Check the
CLI auth state even when JSON output returns exit code zero.

Keep connector 403s, browser approval failures and CLI errors separate.
Successful reads or authentication do not establish repository write access.

Record last known good, first bad, last bad and first recovered times. Compare
host, policy, network flag, DNS, HTTPS, CLI state, app version, VPN and prompt
history. Mark unknown causes explicitly. For an unexplained recurrence,
prepare a redacted OpenAI Support summary with the timeline, context matrix,
exact errors, intervening events and remaining questions. Obtain authorization
before sending it.

## 4. Distinguish Air publication from Mini access

For the [Air and Mini workflow](CODEX_WORKFLOW.md#air-and-mini-workflow),
identify which operation failed. Fetching the Mini branch from the Air uses
SSH access to the Mini checkout. On the publishing host, check Git push
access separately from the GitHub API account used to create or merge PRs.
Use the Air by default. Publish directly from the verified Mini only for a
[permitted fallback](../AGENTS.md#air-and-mini-responsibilities).
An Air-only instruction rules out fallback. Keep diagnosis read-only.

- Compare the original failure with Terminal and a fresh session on the
  **same execution host** first. For a Mini SSH failure, also compare direct
  Mini execution under the same user. Use `other` for additional samples,
  for example `python3 -IB tools/github_access_check.py other failure ssh`
  inside a verified SSH session. Record timestamps and unavailable contexts.
- Compare CLI version and executable selection, account, and presence only of
  `GH_TOKEN` and `GITHUB_TOKEN`. If available, compare the default Keychain's
  lock status using a read-only status query. Never retrieve secret values,
  unlock a Keychain, forward an agent or copy a token for this comparison.
- If DNS and HTTPS succeed in both sessions but authentication succeeds only
  directly, a locked SSH Keychain is a possible explanation. A 401 alone does
  not establish token expiration. A successful public repository read does
  not prove authenticated access. Keep network and credential findings separate.
- A Mini SSH authentication error need not block an authorized Air push when
  the exact candidate has been verified. Before switching publishers, check
  for a completed write or a changed head and follow the root fallback rules.
  Report the route used and any unresolved failure in the original session.
