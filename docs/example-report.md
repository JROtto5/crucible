# A worked example: one PR from first review to GREEN

This walks through crucible's real reports on one public pull request,
[gabrie30/ghorg#731](https://github.com/gabrie30/ghorg/pull/731) ("Ignore empty and space-padded entries in topic and
language filters"). It took three rounds on 2026-12-16, then the maintainer merged it as submitted, with no review
comments. Everything quoted below is crucible's stored output for those rounds. Only local paths are shortened and some
lines are trimmed (marked `…`).

The change: `GHORG_TOPICS=" , "` or `GHORG_GITHUB_FILTER_LANGUAGE="go, rust,"` was split on `,` without trimming, so
blank or space-padded entries never matched and filtered out repos they shouldn't have. The PR adds a helper that trims
each entry and drops empty ones, and uses it in the topic and GitHub language filters.

## Round 1 (commit 717b01b): NOT_GREEN with nothing blocking

```
crucible review ~/src/ghorg --base origin/master --draft PR_BODY.md --skip-checks
```

The report opens with the verdict and what it rests on:

```
# crucible · gabrie30/ghorg @ 717b01b3ff

**Verdict: NOT_GREEN** · **Ready to submit: no**

- 2 findings kept · 2 dropped by verification · 0 blocking open · 2 unanswered
- coverage: 5/5 files
- models: review `claude-opus-5-5`, verify `claude-haiku-5-5 → claude-sonnet-5-5` · author unknown
- base `origin/master` (merge-base 571766f0c5) · cost $0.5541 · 836,684 tokens (review 240,155, verify 596,529)
```

How to read it:

- **The verdict and "ready to submit" are two different things.** The verdict is about the code. It is NOT_GREEN here
  although nothing is blocking, because two kept findings have no answer yet. GREEN needs every kept finding answered
  (fixed, deferred, declined or refuted) and no blocking one open. "Ready to submit" also needs the readiness checks below.
- **"Dropped by verification"** means the reviewer raised 4 findings and a separate verifier call, which doesn't see the
  reviewer's argument, threw 2 out. They are still listed at the bottom of the report, folded, with the reason for each.
- **Coverage 5/5** means every changed file was reviewed. On a change too big for `--budget`, this is where you'd see
  what was skipped.
- `--skip-checks` was used, so the project's own tests were not run by crucible (the section says so). The Go tests
  were run separately before the PR opened.

### Readiness

These are $0 checks against the repo's own habits. Trimmed to the ones that said something:

```
- ✅ PR description follows template: PULL_REQUEST_TEMPLATE.md: all 3 sections present
- ❌ issue linked: no 'Fixes #N' / 'Related issue: #N' / issue URL in the draft (a bare #N doesn't count)
- ✅ tests updated for behaviour change: tests: ['scm/filter_test.go', 'scm/github_test.go']
- ✅ changelog: CHANGELOG.md updated
- ✅ size vs project norm: 20 changed lines outside tests vs median merged PR 45 (45 more in tests)
- ✅ no open PR changes the same lines: checked 1 of 1 open PRs
- ✅ base branch hasn't moved under the change: origin's master is still at the merge-base 571766f0c5
- ✅ no other change redefines the same symbols: 2 definition(s): splitFilterList in package scm, …
…
```

The ❌ is real but not a code problem: there was no issue, because this was a bug found while reading the code, and
ghorg's CONTRIBUTING doesn't ask for one. Round 3 shows how to record that.

### The two kept findings

Each finding has a severity, a location, a "wrong if" (the test that would prove the finding false), a suggested fix
and the verifier's evidence. The first one:

```
### CR-78de2444 · low · `scm/github_test.go:139`
**No test for a language filter with only empty entries** → *unanswered*

Before this change, GHORG_GITHUB_FILTER_LANGUAGE=" , " filtered out every repo, because no language equals " " or "".
Now it applies no filter at all. That behaviour change is covered for topics (filter_test.go) but not for languages.
The only new language case is "go, rust,".

- wrong if: A TestGetOrgRepos subtest sets GHORG_GITHUB_FILTER_LANGUAGE to a blank-entries value and asserts the full
  repo count.
- fix: Add a subtest that sets GHORG_GITHUB_FILTER_LANGUAGE to " , " and expects all fixture repos back.
- verification: **verified** by executed: The falsification test does not exist at HEAD. … The gap is real and caused
  by this range: 717b01b3 changed the guard at github.go:215 … so a blank-only value now disables the filter. …
  Severity stays low: a test-coverage gap for a narrow edge case, not a runtime bug. The Node probe confirms the logic
  but is not the Go code path; the Go test was not run.
```

The verifier says what it could and couldn't do: `go test` needed approval it didn't have, so it modelled the split in a
small probe and says that the probe is not the Go code path. Read "verified by executed" together with that sentence.

The second, `CR-53488aca · low · scm/filter.go:11`, said the new helper copied `cmd.splitPrefixList` (added a PR earlier,
#730) line for line, and suggested one exported helper in `scm`. The verifier corrected the overstatement ("only
identifiers and the doc comment differ, so 'line for line' overstates it; the logic is identical") and kept it as low.

### What was dropped, and why that matters

Two findings were dropped. One said the PR body used first-person prose; the verifier found the only "I" was in the AI
disclosure line, so it was right to drop it. The other said Gitea still checks the raw `GHORG_TOPICS` value, so `" , "`
still makes one API call per repo. The verifier agreed this was true, then dropped it because `gitea.go` wasn't touched
by the change. That was the rule at the time. Since 2026-12-30 (`CRUCIBLE_KEEP_PRE`, on by default) a true finding that
already says it isn't caused by the change is kept as a low, non-blocking note instead of being dropped. The same
point came back in round 3 anyway, as you'll see.

### Answering

Both findings were fixed in the next commit, and the answers were recorded so the next round knows:

```
crucible answer --repo ~/src/ghorg CR-78de2444 fixed "scm/github_test.go:155 adds the GHORG_GITHUB_FILTER_LANGUAGE=' , ' case"
crucible answer --repo ~/src/ghorg CR-53488aca fixed "helper moved to exported scm.SplitFilterList (scm/filter.go:12); cmd/repository_filter.go:106,127 call it, cmd's splitPrefixList deleted"
```

## Round 2 (commit 1643789): GREEN, still not ready

```
**Verdict: GREEN** · **Ready to submit: no**

- 0 findings kept · 5 dropped by verification · 0 blocking open · 0 unanswered
- incremental since `717b01b3ff`: 4 file(s) re-reviewed, 0 finding(s) carried, 2 re-verified
```

The second run was **incremental**: it reviewed what changed since round 1, and re-verified the two answered findings
against the new code instead of trusting the answers. The summary says what it checked ("no references to the old names
remain, and the #730 prefix tests … still cover the helper") and what it couldn't ("Bash permission was denied, so this
is a static review"). Not ready only because of the issue-link check.

## Round 3 (commit d76e29c): GREEN and ready to submit

This round followed a one-line doc comment edit and a reworded PR body. The issue check now reads:

```
- ⏭️ issue linked: waived (self-found; ghorg needs no issue before a PR (CONTRIBUTING), same as merged #730)
```

That came from `crucible waive "issue linked" "self-found; ghorg needs no issue before a PR (CONTRIBUTING), same as merged #730" --repo ~/src/ghorg`.
A waiver belongs to the branch it was made on (on a detached checkout, to that one commit, so a new commit needs its
own). It needs a reason of at least 20 characters, and the report prints it, so a reader can disagree with it. It
doesn't make the ❌ disappear silently.

One new low finding was kept, `CR-4dd616e2` at `scm/gitea.go:186`: the PR body said `" , "` is now treated like an unset
flag, but Gitea and Bitbucket still gate on the raw value, so that holds only for which repos get cloned, not for every
code path. It was capped to low as "not caused by this change". It was answered by fixing the claim, not the code:

```
→ fixed: PR description no longer claims ' , ' is treated like an unset flag everywhere; it now says it no longer
  filters out every repo, which holds on all providers. Gitea's per-repo topic fetch and Bitbucket's warning on a raw
  ' , ' are pre-existing gates (2020 blame), untouched here; left out to keep the PR to the parsing fix.
```

That is a normal outcome: the PR stays small, and the description stops promising more than the code does.

```
**Verdict: GREEN** · **Ready to submit: yes**
- 1 findings kept · 3 dropped by verification · 0 blocking open · 0 unanswered
- base `origin/master` (merge-base 571766f0c5) · cost $0.2305 · 341,910 tokens (review 86,696, verify 255,214)
```

## What it cost and what shipped

Three rounds, $1.29 in all ($0.55, $0.51, $0.23). Each round ran in about a minute, and all three fit between 12:05 and 12:16 ET, fixes included. The PR opened from
commit d76e29c and merged on 2026-12-17 with that same commit: one commit, no change requests.

What crucible changed in the PR: a test for the blank language filter, one shared helper instead of two copies, and a
description that claims only what the code does. What it did not do: run the Go tests (blocked by approval here; run
them yourself, or let `crucible review` run the project's checks by leaving out `--skip-checks`), or decide for the
author. Every finding was answered by a person, and crucible never posts to the PR.
