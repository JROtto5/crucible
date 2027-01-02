# crucible

[![tests](https://github.com/JROtto5/crucible/actions/workflows/tests.yml/badge.svg)](https://github.com/JROtto5/crucible/actions/workflows/tests.yml)

**An AI code reviewer that runs on your machine: it checks your pull request before anyone else sees it, and keeps only the findings a second model couldn't disprove.**

- **Runs the project's own checks.** Lint and tests first, then a Claude model reviews the diff (a different model from the one that wrote it, when the commits say which).
- **Tries to disprove every finding.** Each one goes to a second model whose only job is to knock it down, by reading the code or running it. Only what survives is kept.
- **Pinned to one commit.** You answer each finding (fixed, refuted, deferred or declined) until the verdict is GREEN.
- **Built for open-source contributions.** It also holds the PR description to the project's template and house style.
- **Never posts.** The CLI never posts, pushes or approves anything; the optional [GitHub Action](#run-it-on-pull-requests-github-action) posts its report as a PR comment.

MIT, Python standard library only.

<a href="docs/example-report.md"><img src="docs/report-example.png" width="720" alt="A crucible report on gabrie30/ghorg pull request 731, round 1: verdict NOT_GREEN with 2 findings kept, 2 dropped by verification and 0 blocking; readiness checks (template followed, no linked issue, tests updated, base unchanged); and a low finding about a missing test for an empty language filter, with the verifier's evidence."></a>

*A real report, trimmed: round 1 of [gabrie30/ghorg#731](https://github.com/gabrie30/ghorg/pull/731), which went on to GREEN and was merged as submitted. [The walkthrough](docs/example-report.md) reads all three rounds.*

## Try it in 5 minutes

You need Python 3.10+, git, and the [Claude Code CLI](https://docs.claude.com/en/docs/claude-code/setup), logged in with a Claude subscription or with `ANTHROPIC_API_KEY` set. On Debian or Ubuntu, pipx also needs `python3-venv`. `crucible doctor --live` also makes one tiny call to each model a review uses (about $0.02), to prove the account can reach them.

```sh
pipx install git+https://github.com/JROtto5/crucible
crucible doctor                                   # what's missing: Claude Code CLI, its login, git, gh
crucible demo                                     # ./crucible-demo: a tiny repo with one change on a branch
crucible review crucible-demo --offline --budget 1
```

The demo change adds `page_count()` to a paging helper, with a test that passes. A recorded run (2026-11-23, 89 s, $0.24), trimmed:

```text
crucible: crucible-demo HEAD 9ab44f9436 vs main (merge-base dac1f52556)
  models: review claude-opus-5-5, verify claude-sonnet-5-5 (author: unknown)
  review pass 1/1: shelf.py, test_shelf.py
  verifying 3 finding(s), one per call (tiers: claude-haiku-5-5 → claude-sonnet-5-5)

**Verdict: NOT_GREEN** · **Ready to submit: no**
- 3 findings kept · 0 dropped by verification · 2 blocking open · 3 unanswered

### CR-044dd90f · important · `shelf.py:12`
**page_count() rounds down and drops the last partial page**
`len(items) // size` is floor division. Whenever len(items) isn't a multiple of size, the last page (which
page() does return) isn't counted. 45 items gives 2, though page(items, 3) returns [40..44]. [...]
- wrong if: page_count(list(range(45))) returns 3 and page_count(list(range(5))) returns 1 on this HEAD.
- fix: Use ceiling division: `return -(-len(items) // size)` or `(len(items) + size - 1) // size`. [...]
- verification: verified by executed: [...] The probe printed `2 0 2`. page_count(range(45)) returns 2,
  not the 3 pages page() needs. [...]

### CR-e84c0689 · important · `test_shelf.py:13`
**Test only covers an exact multiple of the page size, so it misses the bug**

### CR-6d2a740c · low · `PR_DRAFT.md:2`
**PR description doesn't mention the rounding or empty-list choice**
```

Each finding in the full report also says what the verifier read or ran, and the readiness checklist follows (this draft links no issue). Fix the bug, add the missing cases to the test, commit, and run the same command again: only what changed is re-reviewed. In a recorded second round after that fix ($0.20), the important findings were dropped as fixed and two low ones were left to answer with `crucible answer CR-… fixed|refuted|deferred|declined "why"`. When nothing blocking is open and every finding is answered, the verdict is GREEN. Models vary from run to run, so your wording and finding count will differ.

On your own change, commit it and run `crucible review path/to/repo --budget 3`; the base defaults to `upstream/<default>`, then `origin/<default>`. [docs/quickstart.md](docs/quickstart.md) walks through a real merged PR on a public repo (pyinfra) where crucible finds the crash that shipped.

## What it needs and what it costs

- **Claude Code CLI**, tested with 2.1.325. Every model call goes through `claude -p`, billed to whatever account the CLI is logged in to (`CRUCIBLE_CLAUDE_DIR` picks another config dir). Fable 5.2 (used only when the commits say both Opus and Sonnet wrote the change, or when you choose it) needs 2.1.290 or newer, and 2.1.321 or newer to be billed right: crucible takes each call's cost from the CLI, and 2.1.290, 2.1.305 and 2.1.319 price Fable at a quarter to half of list (the versions between are assumed the same), so its reported cost and `--budget` run that much low (`crucible doctor` warns).
- **Models.** The reviewer is `claude-opus-5-5`, or `claude-sonnet-5-5` when the commits say Opus wrote the change. Each finding is checked by `claude-haiku-5-5` alone, and its verdict is final (until 2026-12-30, Sonnet or Opus re-checked blocking or unsure verdicts; eval/NOTES mc-1230). `CRUCIBLE_REVIEW_MODEL` and `CRUCIBLE_VERIFY_MODEL` override them.
- **`gh`** (optional, logged in) for `learn`, `reply` and the readiness checks that look up the linked issue and other open PRs. `--offline` skips them.
- **Cost per review.** The demo: $0.20 to $0.25. Real PRs: on the 25 benchmark PRs below, mean $2.13, median $1.51, max $5.02 with `--budget 5`. An outside team's run on their own PRs averaged $1.53 (max $3.29 on a ~6,000-line diff). `--budget USD` caps spend; a review cut short by it can't be GREEN.

## Benchmark, with its caveats

On a private, unofficial run of [ReviewBench](https://github.com/review-bench/ReviewBench) (the 25 test PRs behind review-bench.ai, scored locally with the benchmark's own judge, one round, 2026-11-19, crucible 85fc223), crucible's grounded F1 was **73.7 on high-severity issues**, which would place it about #5 on the site's high-severity table, and 70.4 across all severities, at a mean $2.13 per PR. It was not submitted to the site and nobody else has reproduced it. With 25 PRs and one round, one high-severity issue moves F1 by about 2 points. Method, per-PR notes and the misses: [eval/NOTES.md](eval/NOTES.md) ("ReviewBench run 6").

## Run it on pull requests (GitHub Action)

`action.yml` in this repo reviews a PR in CI and posts the report as a PR comment, updated in place on later pushes. The crucible CLI itself still never posts: the action's last step does, on your repository, because you added the workflow.

```yaml
# .github/workflows/crucible.yml
name: crucible
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write

concurrency:                          # a new push cancels the review of the old one
  group: crucible-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  review:
    # fork PRs get no secrets; never switch this to pull_request_target, which would run with your key on their code
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0              # crucible diffs against the merge-base
      - uses: JROtto5/crucible@v0.5.0
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}   # or claude-code-oauth-token: (from `claude setup-token`)
          budget: 3
```

The PR's title and body are judged as its description. By default the action runs with `--no-exec --offline`: no lint or test commands from the PR, the verifier only reads, and no GitHub lookups. `exec: "true"` turns execution back on for repos where every PR author is trusted. Other inputs: `base` (required outside `pull_request` events), `path`, `args` (extra `crucible review` flags), `comment`, `claude-code-version` (default 2.1.325) and `dry-run`. Outputs: `verdict` (GREEN, NOT_GREEN or FAILED), `report` and `comment-url`. A report finishing after a newer push leaves the comment alone. This repo's CI runs only the dry run: a real run needs a key, so the CLI install and the key handling are not covered there. The action doesn't fail the job on NOT_GREEN; test `steps.<id>.outputs.verdict` if you want it to.

`dry-run: "true"` runs the whole pipeline with a stand-in for the Claude CLI that raises one placeholder finding, so it needs no key and costs nothing. This repo's own CI runs it on every PR ([.github/workflows/action.yml](.github/workflows/action.yml)): once on a fixture made by `crucible demo`, checking the outputs, and once on the PR itself, posting the comment.

## Commands

```text
crucible learn   ~/src/project                  # maintainer rules + house style from merged PRs
crucible review  ~/src/project --budget 3       # checks → scanners → review → verification → verdict
crucible answer  CR-80b53167 fixed "restore for…of; re-added [1,2,3] test"
crucible status                                  # GREEN / NOT_GREEN + readiness, for this exact commit
crucible polish                                  # PR_DRAFT.md → PR_DRAFT.polished.md in the project's voice
crucible prep                                    # likely maintainer questions + evidence-backed answers
crucible eval                                    # score the reviewer on 43 labelled fixture changes
crucible reply   https://github.com/o/r/pull/12  # draft answers to real review comments (never posted)
```

## Measured, not guessed

`crucible eval` runs the full review on 43 labelled fixture changes in JS, TS and Python: 39 build cases and 4 held-out ones (below). The 23 build bug cases cover off-by-one, a null edge, a missing `await`, refcount/ownership, an API break, a caller the change left stale in a file the diff doesn't touch, shell and SQL injection, a units mix-up, a race, pagination, a deleted test hiding a regression, a committed secret, a server that advertises PKCE but never checks `code_verifier`, a result order other files rely on that the change drops (twice: in the changed function, and one file away from where it is promised), a denylist an odd spelling gets past (a host's other spellings; a path checked raw and decoded later), a missing value treated like an empty one (a falsy override replaced by the default; a patch that sends null for fields the user didn't touch), a command stub the README advertises as working, a package the code requires that only the lockfile lists, and a slowdown the PR's own table measures in a change that only removes code (the one case that runs with a PR description). The 7 build clean cases are a refactor, a docs change, a fix with tests, an opt-in option with tests, the same PKCE server with the check in place, and correct versions of the order and override cases. The 9 nit cases plant several non-blocking problems each (maintainability, also across files, stale docs, reliability, a sibling temp file, an unwired knob, three planted in an earlier commit than HEAD, PKCE S256 that a discovery document advertises but the handlers leave optional, and a new error message that breaks a rule in the project guide which an older message breaks too) and run only with `--nits`. Latest results ([eval/RESULTS.md](eval/RESULTS.md)):

| | recall (blocking) | recall (any severity) | false blocking findings on clean changes | cost, 16 cases |
|---|---|---|---|---|
| v0.2 verification (strong model only) | 92% | 100% | 0 | $4.02 |
| v0.3 tiered verification | 92% | 100% | 0 | verification $1.75 vs $2.30 |

The one blocking miss is the refcount case: the bug is found, but rated medium. Every crucible change has to keep or improve these numbers.

### First independent measurement (2026-11-09)

An independent engineering team ran crucible v0.4.0 on their own code: private PRs, not crucible's fixtures. They used a sandboxed container and sent back only totals. The test set was **36 defects their human reviewers caught** (on 27 PR heads) that their production AI reviewer had missed. Their reviewer ran on the same heads, paired.

| | crucible v0.4.0 | their production reviewer |
|---|---|---|
| Flagged the same defect the human caught | **8 / 36 = 22%** (Wilson 95% 12–38%) | 1 / 36 = 3% (0–14%) |
| Same or adjacent defect | 10 / 36 = 28% (16–44%) | 2 / 36 = 6% (2–18%) |
| Paired difference per head | **+7 catches, 95% interval [+2, +12]** (head-clustered bootstrap); 8 heads better, 1 worse | |
| False alarms on 25 findings humans had rejected (18 heads) | 2 | 2 (two runs gave 2 and 6) |
| Cost per review | $1.53 mean (max $3.29 on a ~6,000-line diff), 4.8 min | $0.93 |

Caveats, in their words and ours:
- **Most catches were non-blocking.** Only 1 of crucible's 8 was rated at a blocking severity.
- **n is small.** The false-alarm set (n = 25) is below our n ≥ 60 bar, so it's too few to quote as a rate.
- **Possible leakage.** Some PR descriptions were written after the human comment and could leak the human's point. Re-run with descriptions dated before the judgment, 5 of the 8 catches held. So the conservative figure is 5 / 36 = 14% (6–29%).
- **No execution.** The run had no test execution (`--skip-checks` didn't stop the verifier's probes, and the sandbox refused them; `--no-exec` now does this properly), so every verification was by reading.
- **Larger PRs.** These are company-scale changes, larger than the small upstream PRs crucible is tuned for.


The cases above are the **build** split: crucible's prompts and verifier have been tuned while watching them, so they flatter it. Cases from real catches go in a **held-out** split (`"split": "holdout"` in `expected.json`) that no prompt change may be justified by, and `crucible eval` reports held-out recall and false blocking on their own line (`--split holdout` runs only those). The first two (2026-11-07): a shutdown fix that calls a helper whose close waits without a bound before its new bounded wait, so the hang it fixes comes back (from gamescope #2516), and the correct version of the same fix. Held-out: recall 1/1, false blocking 0 on 1 clean case, $1.07. Two cases are far too few to read a percentage from; the column exists so each new real catch lands where tuning can't flatter it.

## How a review works

1. **Clean tree, exact commit.** Uncommitted changes to tracked files are refused, so the verdict really describes `HEAD`. The base defaults to `upstream/<default>`, then `origin/<default>`, and the merge-base is printed. That default is checked against the remote's own HEAD (`git ls-remote --symref`, skipped by `--offline`): a `<remote>/HEAD` whose branch was deleted on the remote is replaced by the remote's default (and the switch is logged), or the review stops with the fetch command if that default isn't fetched. A `set-head` to a branch the remote still has is kept.
2. **The project's own checks run first.** Lint, typecheck and test commands are detected from `package.json` scripts (CI workflow `run:` lines are shown as hints). In monorepos (nx, pnpm workspaces, lerna, turbo, `workspaces`) the scripts of the packages the change touches run in those package directories. You can override them in `~/.crucible/projects/<owner>__<repo>/config.json`. Failures are fed to the reviewer as facts. With `--base-checks`, a failing check is re-run on the base in a throwaway worktree, so a pre-existing failure doesn't block you. Checks run in your working tree; if one fails and its output names an untracked file (a scratch script, a capture), it is re-run on a clean checkout of HEAD and that result counts, so a scratch file that isn't in the commit can't fail it. The clean checkout has tracked files and `node_modules` only, so a check that needs a gitignored file (`.env`, generated code) can still fail there; the report says which run it shows, and the reviewer sees both outputs.
3. **Deterministic scanners.** Secrets, merge markers and debug statements. Secrets in test or fixture paths drop to medium.
4. **House-style checks**, measured against the project's `STYLE.md`:
   - comments denser than the file's own style, or narrating the obvious;
   - big uncommented logic in files that normally explain themselves;
   - generated-sounding descriptions: emoji, "This PR introduces…", filler, bullet bloat, a body far longer than what outside contributors' merged PRs usually have, headings the project never uses;
   - a description with no testing evidence.
   - an AI tool attribution line in the description ("🤖 Generated with …", an AI `Co-authored-by`), cited at its own line (drop it unless the project's policy asks for AI disclosure).

   These are medium/low and answerable, not blocking.
5. **Chunked review by a different model than the author.** The author model is read from `Co-Authored-By` trailers (or `--author opus,sonnet` when the checkout has no PR history), and the reviewer is chosen to differ. Files are grouped into chunks, and big files are split by hunk. **Coverage is recorded, and anything less than 100% can't be GREEN.** The reviewer reads whole functions, callers, the matching tests and public types. It gets concrete severity definitions, at most 10 ranked findings per chunk, and the project's learned rules and repeat-mistakes memory. Every finding must name file:line and a `wrong_if`, the observation that would prove it false.

   **Translation catalogs** (`.po`/`.pot`) with 200 or more changed lines are shown to the reviewer as a digest of their entries instead of a diff, because a `msgmerge` refresh is mostly bookkeeping. On Lutris #6952 a one-line markup fix plus the refresh the maintainer asked for was 17k lines, and the catalogs took 31 of 33 chunks. The digest shows every translation the change edits, adds or clears (old and new), in a `.pot` template the msgids new to it, and every touched entry whose translation has markup, entities or format placeholders, since those can break at runtime. It counts the rest: plain-text entries whose translation didn't change, new untranslated stubs, fuzzy guesses (gettext ignores them) and obsolete `#~` blocks. Each entry carries its line in the new file, strings are cut only past 4,000 characters, with a marker, a big digest is split into chunks like any big diff, and the reviewer can open the file. The report names the digested catalogs. `CRUCIBLE_CATALOG_DIGEST=0` sends the raw diff instead.
6. **Verification, one finding per call, in parallel.** Haiku 5.5 verifies each finding, and its verdict is final. Until 2026-12-30 a strong verifier (Sonnet 5.5) re-checked a finding whenever the claim survived at a blocking severity or Haiku wasn't confident. In a replay of the stored verdicts on ReviewBench's sealed held-out 50, Haiku alone kept every high-severity item the tiers credited (22/60) and their high precision (19/20), for 13.6% less per PR. 9 findings that Sonnet had dropped were never judged; counting each of them as a false positive, the false-positive rate goes from 8.8% to 9.6% (eval/NOTES 2026-12-30 mc-1230). `CRUCIBLE_VERIFY_MODEL=sonnet` brings the tiers back. The verifier gets only the claim, its `wrong_if` and the cited code, never the reviewer's argument, so it can't anchor on it. Its job is to *disprove* the finding. It may run `node`, the project's test runner or `pytest` to show a concrete result, and it must report exactly what it read or ran (`--no-exec` turns this off: no project checks, and the verifier gets only read tools). Findings proven by execution rank first. If the verifier fails to return, the finding is kept and marked **unverified** (fail closed), and the next plain `crucible review` (same commit or a later one) verifies it again.
7. **Honesty caps.** A finding the reviewer itself marks as not caused by this change, or not reachable in real use, is capped to non-blocking `low`. A finding the last verifier tier rejects only at low confidence ("I could not check") is kept as **disputed**, at most `medium` so it never blocks, and still needs an answer like any other.
8. **Dedupe.** Findings with the same root cause (same file, overlapping lines, similar claim) are merged, keeping the higher severity.
9. **Readiness**, deterministic, each item pass/fail/warn with evidence:
   - the PR description matches the template's sections;
   - an issue is linked with a linking keyword or an issue URL (a bare `#123` is often a PR reference and doesn't count; template placeholders like `Closes #(issue_number)` are reported);
   - tests are touched when source changes;
   - when CI runs the tests against several versions of a declared dependency (a `strategy.matrix` axis such as `three-version: [0.159.0, 0.168.0, latest]` or `django-version`, matched to package.json or the Python requirements), the versions the local install doesn't match are named with the command to try the oldest. Advisory only: it never blocks, `latest`-style values count as covered, runtime and platform axes (`node-version`, `python-version`, `os`) are not packages, and pyproject dependencies are read on Python 3.11+ (tomllib);
   - docs/types are touched when exported API changes;
   - a changeset/changelog is added where the repo uses one;
   - conventional commits, if commitlint is configured;
   - DCO sign-off, if required;
   - no AI co-author trailer or "Generated with …" line in the branch's commits (warn only: some projects do take them);
   - no whitespace-only churn;
   - size: the lines changed outside test files, compared with the same count over the project's merged PRs (`crucible learn` measures it; older learned data falls back to all lines and says so);
   - the issue is still open, unassigned and has no competing open PR (`gh`).
   - no other open PR changes the same lines, whatever issue it links (`gh`, warn only). Up to the 300 most recently updated open PRs are read; the 20 most focused that share a file are compared line by line (a line you change inside one of their hunks), listed most focused first. PRs that share only a file are counted, and any PR that couldn't be compared is named, never passed. Bots, your own PRs, lockfiles, changelogs and package.json are ignored.
   - the base branch hasn't moved under the change (`git ls-remote`, warn only, skipped by `--offline`): the review diffs against your local `<remote>/<branch>`, as of your last fetch, so this reads the remote's live tip and names the files changed upstream since your merge-base that your change also touches (old names of renamed files included). If the tip commit isn't local, its objects are fetched by URL into your clone (no submodules); that moves no ref, so your tracking branches stay as they were. ssh never prompts here: no terminal is attached. A local branch or SHA as `--base` makes it "na".

**GREEN** means coverage is complete, no non-pre-existing check failures remain, no critical or important finding is left unless it's fixed or refuted, and every finding has an answer. **Ready to submit** means GREEN plus no failed readiness item.

## Using crucible as a lens in another reviewer

`crucible review --lens` runs crucible as one reviewer inside another tool, which merges its findings with its own.

- **Code only.** The reviewer never sees the PR description, and nothing about it is judged. There are no readiness items, no house-style findings and no
  debug-statement scanner rows, and no GitHub calls (it implies `--offline`).
- **One file for the host:** `lens.json` in the review directory. Its path is printed, and the exit code is 3 if the
  review failed. A review that read none of the changed files (every pass failed) is `status: failed`, never a clean
  `done`. The file also carries `files`, `reviewed`, `missing` (counts) and `failed_reason`, so a partial review is
  visible. Each row has:
  - `id`: a stable `CL-` + 12 hex id, from the file, line and normalized title, so the same finding keeps its id across
    runs;
  - `file` and `line`: always a file tracked in the repo, never a temp or draft path;
  - `severity`, `title`, `problem`, `fix`, and `wrong_if` (one line: the observation that would refute it);
  - `verification`: verified; unverified when the verifier couldn't settle it; or disputed when the batch arm's "no" cited nothing (`CRUCIBLE_VERIFY_BATCH`). Dropped findings, and findings the verifier doubted at low confidence, never appear.
  
  `--nits` adds the verified nit tier as rows with `"tier": "nit"`.
- **Small tier, on by default with `--lens`:** a change under 200 changed lines is reviewed on a budget capped at $1,
  with no nit sweep. Use `--no-small-tier` to turn it off, `--small-tier` to use it without `--lens`, or
  `CRUCIBLE_SMALL_TIER=1/0`.
- **AI attribution:** where a project or company requires AI attribution lines, set `"ai_attribution": "expected"` in
  `~/.crucible/projects/<owner>__<repo>/config.json`, or `CRUCIBLE_AI_ATTRIBUTION=expected`. crucible then never flags
  a "Generated with ..." footer or an AI Co-authored-by trailer.

## Answers, re-reviews, memory

- **Stable IDs.** IDs come from a hash of the file and the normalized claim. Answers to findings that no longer exist are dropped automatically.
- **Incremental re-review on every new commit.** When the branch has a complete review of an earlier commit with the same base, only the hunks changed since then are reviewed. That includes a commit you amended or squashed: the old commit just has to still exist locally, and share a changed file with the new one. Other findings whose cited lines weren't touched are carried forward with their lines remapped, and findings in touched code are verified again, so a fixed bug drops out. A finding about something missing ("no test for X", "no CHANGELOG entry") is verified again when the file where the missing piece would go changes (the reviewer names it; if it names a file that doesn't exist, any change in that directory counts, and with no name, any change does), with that file's diff in front of the verifier, so it drops out once the test lands. Checks, scanners, house style and readiness always run on the whole change. `--full` forces a full review.
- **Stable verdicts.** Review and verification results are cached by what they depend on (diff, rules, memory, check outcomes), not by volatile check output, so `crucible review --force` on the same commit gives the same findings. `--fresh` redoes the review and bypasses the cache. A plain rerun on a reviewed commit reuses its verdict only if the base and the PR draft are unchanged; edit `PR_DRAFT.md` and the next run judges it again.
- **Answers carry forward** when the same finding comes back and its cited lines weren't touched since the last reviewed commit, even if the reviewer reworded it.
- **Feedback.** `crucible vote ID down "reason"` writes a **proposal**, not a rule. `crucible proposals PROJECT --accept N` promotes it into the dated repeat-mistakes memory, and only the newest ~40 entries go into each review.
- **Budget.** `--budget USD` caps spend. Hitting the cap leaves the review incomplete, so it can't be GREEN. The total cost is printed in every report. Before the first review pass, a change whose passes look too dear for the budget prints a `budget:` line with how many passes it likely covers and a `--budget` that would cover them all (the 75th-percentile past pass cost per model, with or without `--nits`; `CRUCIBLE_PASS_USD_EST` overrides it), and review.json records it as `budget_forecast`.
- **Precision log.** `crucible stats` reads your stored reviews offline (no model calls) and prints, per project and overall: reviews, $/review, unique model findings, how many verification kept or dropped, and how the kept ones were answered (fixed / deferred / declined / refuted / unanswered). "Held up" is the share of answered kept findings that weren't refuted. A finding shown in several rounds counts once (same id, or the same title in one project), so carried findings and full re-reviews of an amended commit don't inflate it. Held up comes with its Wilson 95% interval and is marked too few to quote below 60 answered findings; the cost per held-up finding is the spend divided by the findings that held up. Tokens per review and per held-up finding come from the reviews that recorded every model call's usage (each review.json stores `tokens_review` and `tokens_verify`, by token kind and by model, plus `tokens_by_kind`: calls, the CLI's own $ and tokens per call kind — `review`, `verify_cheap`, `verify`, `salvage` — with whether the kind ran without tools; the report header shows the total, and `stats` prints the per-kind cache write / read split for the metered reviews that have it); reviews from before token metering, or with a result served from the cache, are left out, and with none left it prints "not recorded", never 0. `--since 2026-11-07T05:15` counts only reviews finished since then, and `--until` only those finished before a time (`--since 2026-12-09 --until 2026-12-10` is one exact day). Every report says how many reviews it read and how new the newest is, and a window with no reviews prints "No data", not a row of zeros. Two lines count degraded reviews apart: "Done with no model work" (every review pass failed) and "Partial input" (some changed files were never read; their findings stay in held). "Failed: k reviews" comes from an append-only record (`reviews/failures.jsonl`) that a retry never rewrites; before the record starts it says "not recorded", not 0. When some of those failures hit a usage or spend limit (no verdict reached), the line says how many, apart from the other failures. "Model spend, all commands" adds up every model call from an append-only ledger (`reviews/spend.jsonl`, one line per call of any command: review, prep, reply, polish, learn, doctor) by command, with what was spent outside `crucible review`, since the table's $ counts stored reviews only; a call that timed out or came back unparsed has no $ figure and is counted apart, never as $0, and before the ledger starts the line says "not recorded". "Unreadable records" counts stored files or lines stats couldn't parse, which it skips instead of stopping. "Per review" puts the median, p90 and max cost and wall time next to the $/rev mean, naming the most expensive and the slowest review. `--project owner/name`, `--include-self`, `--json` (`"answered": false` when there's no data).
- **Cost routing (opt-in).** `--route` (or `CRUCIBLE_ROUTE=1`) gives a round whose changed files are all docs or PR text (Markdown/reST/AsciiDoc and README/LICENSE-style files; agent instructions and prompt files count as code) one cheaper pass: `claude-sonnet-5-5` reviews (`CRUCIBLE_ROUTE_DOCS_MODEL`), and verification stops at the cheap tier. Code changes keep the full pipeline. It's off by default because no stored review has been docs-only yet, so the replay can't clear it. `crucible routing-replay` replays your stored reviews offline, at no cost, and shows what each candidate rule would have lost: findings by severity (and whether the author later fixed them), extra findings kept, and the refuted share before and after. A rule that loses an important/critical finding, or any medium, stays off. Settling low findings on the cheap tier is such a rule: on 57 upstream reviews it lost 4 real lows, one of which the author fixed.
- **Anchoring replay (costs money).** The verifier is shown a finding's claim and its falsification test, never the reviewer's argument for it, because a persuasive argument anchors the check. `crucible anchor-replay --clones DIR [--per-class N] [--votes N]` measures that choice on your own answered findings: it checks out each finding's commit from a local clone under DIR (into a temp repo; the clone isn't touched) and verifies it twice, with today's prompt and with the argument added. It reports, over the findings both arms judged, how many author-refuted findings each arm still keeps and how many fixed/deferred/declined ones it drops, plus the cost. `--votes N` asks the verifier N times per arm (N times the cost) and keeps a finding only if every vote keeps it; the report then also shows each arm's first vote alone and how often the votes split, which measures the verifier's own noise. Findings on the PR description are skipped, because their draft text isn't stored. Needs git 2.44+.
- **Reviewer replay (costs money).** `crucible model-replay --clones DIR [--models opus sonnet] [--rounds N]` re-reviews stored full rounds once per reviewer model, at the commit and base they were reviewed at, and scores each arm against your answers (fixed/deferred/declined = held up, refuted = false alarm). Every arm runs read-only (`--no-exec --offline`) in a throwaway home with crucible's defaults for its reviewer. Findings are matched by file, nearby line and shared wording. Labels exist only for what the stored round's reviewer raised, so held-up recall favours that model; the other arms' unlabelled findings are listed for you to judge. The report breaks each arm down by change shape: kind (single-file or multi-file by production files, i.e. outside tests and docs; tests only; docs/PR text) and production lines changed (≤50, 51–200, >200), with buckets under 60 labelled findings marked too few to quote. Finished arms are kept and reused, so a larger `--rounds` pays only for the new rounds (`--fresh` re-runs them all).

## `crucible learn`

Learning reads the project's most recent merged PRs through `gh` and writes three files:
- `rules.md`: recurring requests from maintainer review comments, each with links to its source, and from CONTRIBUTING, AGENTS.md and the PR template.
- `meta.json`: median and p75 merged-PR size.
- `STYLE.md` / `style.json`, measured from PRs by repeat contributors:
  - title format and length;
  - body length (median and p75 words), and separately for merged PRs from outside contributors (not owner, member or collaborator). The length check compares a draft with the outside contributors' median when at least 5 such PRs exist, because owners often merge their own PRs with a one-line body;
  - how often PRs use headings, tables, screenshots and emoji;
  - how issues are referenced;
  - commit format;
  - comment density across the codebase;
  - the voice, comment conventions, how reviewers are called out, and what regulars never do;
  - three real example bodies with links.

These are snapshots: they keep their numbers until you run `learn` again. Both JSON files record the `learn` version that wrote them. When a later crucible computes one of them differently, readiness shows "⚠️ learned project data is current" with what the old file is missing; re-run `crucible learn` to refresh. Nothing warns when the project itself moves on (new merged PRs shift the medians), so the file's `learned` date is the thing to check.

## Your PR draft and your notes

crucible reads the description from `PR_DRAFT.md` in the repo (or `--draft PATH`). `PR_DRAFT.polished.md` is only a proposal from `polish`: copy it over `PR_DRAFT.md` to accept it. Only the part you would paste into GitHub is judged. Your own notes in the same file are excluded from the style checks, the readiness checks (template sections, the linked issue) and the reviewer's description findings:

- your notes start at the first notes heading (`Explain it to me`, `Issue to file first`, `Author notes`, `Do not submit`, …) or at a `<!-- crucible: notes -->` line, and run to the end of the file;
- before that point, a `## Body` heading starts the body, and anything above it (a metadata preamble, a `## Title` section) counts as notes;
- a `## Title` section gives the title; without `## Body`, a leading `# Title` line does.

Markers inside code fences are ignored.

Headings from the repo's own PR template never count as "headings this project rarely uses", even with emoji prefixes.

## Assistants (drafts only)

- `polish` rewrites the body of `PR_DRAFT.md` in the house style and carries your notes over below a `<!-- crucible: notes -->` line. Issue-link lines the template requires (`Closes #12`, `Related issue: #34697`) always survive the rewrite verbatim. It keeps every fact, number and test result, adds no unprovable claims, lists anything it removed in `PR_DRAFT.polish-notes.md`, and re-scans the result for generated-text tells. An AI attribution line the rewrite adds on its own is removed (and listed); one you wrote yourself is kept.
- `prep` predicts reviewer questions and answers them with file:line and test evidence. It also writes "explain it like you wrote it" notes.
- `reply` fetches the comments on an open PR and drafts replies that follow [crucible/guides/answering-maintainers.md](crucible/guides/answering-maintainers.md).

crucible's working files (`PR_DRAFT*.md`, `PREP.md`, `REPLIES.md`, `PR.diff`) are added to `.git/info/exclude`, so they never end up in your commit.

## Isolation

Model calls run with `--setting-sources ""` and an empty MCP config. A checked-out project's `.claude/` settings and hooks are never loaded, and your own MCP servers stay out of the loop. The reviewer is read-only (git/read tools). The verifier can additionally run tests and `node`, but has no file-write tools.

## Install details

[docs/example-report.md](docs/example-report.md) reads one real PR's reports round by round, from the first NOT_GREEN to merged. [docs/case-studies.md](docs/case-studies.md) shows real catches (and a miss) on upstream PRs, with links. [docs/commands.md](docs/commands.md) is the command reference.

Requirements are under [What it needs](#what-it-needs-and-what-it-costs). On a CLI older than 2.1.290, Fable calls move to Opus (`CRUCIBLE_FABLE_FALLBACK`), as on a spend limit. Without pipx: `pip install --user git+https://github.com/JROtto5/crucible`.

Nothing else is installed: crucible uses only the Python standard library. To work on crucible itself, or to run `crucible eval` (its fixture cases live in the repository, not the package):

```bash
git clone https://github.com/JROtto5/crucible && cd crucible
pipx install --editable .
python3 -m unittest discover -s tests
```

Environment variables:
- `CRUCIBLE_REVIEW_MODEL`, `CRUCIBLE_VERIFY_MODEL`: override the reviewer and verifier models. The verifier defaults to Haiku 5.5 alone (Sonnet 5.5 when Haiku wrote the change); `CRUCIBLE_VERIFY_MODEL=sonnet` restores the Haiku-then-Sonnet tiers.
- `CRUCIBLE_ASSIST_MODEL`: the model for `polish`, `prep` and `reply`.
- `CRUCIBLE_CLAUDE_DIR`: which Claude account to bill.
- `CRUCIBLE_NITS_DROP`: which verifier "no" drops a nit. `sure` (default): only a refutation the verifier is sure of; a nit it doubts stays, at low severity and marked disputed in the report. `any` (the default with `--lens`): any "no" drops it. Disputed nits are never written to lens.json.
- `CRUCIBLE_PASS_JOBS`: how many review passes (after the first) run at once on a change too big for one pass (default 3; 1 = one after another). Under `--budget`, each call reserves its share of what is left, so parallel calls can't overspend it, and a call whose share would be under $1 waits for a running one to finish: tight budgets run fewer passes at once, down to one.
- `CRUCIBLE_PASS_USD_EST`: the USD per review pass that `--budget`'s up-front forecast assumes (default: the measured 75th percentile for the review model, with or without `--nits`; Opus $0.54/$0.60, Sonnet $0.22/$0.30). A value that isn't a number is ignored.
- `CRUCIBLE_FABLE_FALLBACK`: the model a Fable call moves to when the account refuses it for a spend or usage limit (default `opus`; a short name or full id; `off` turns it off). Each move is listed under `model_fallbacks` in review.json.
- `CRUCIBLE_VERIFY_CHEAP`: the cheap verification tier (default `claude-haiku-5-5`; `none` turns tiering off, as does `--no-tiers`).
- `CRUCIBLE_PROBE_TIMEOUT_S=120`: the wall clock on each probe the verifier runs (`node -e`, a test runner), in seconds. The default 120 is the CLI's own Bash default, but the model can no longer ask for up to 10 minutes. `0`/`off` leaves the CLI's limits. With it unset, a `BASH_DEFAULT_TIMEOUT_MS`/`BASH_MAX_TIMEOUT_MS` you exported yourself is kept; set this knob to override them. Probes still run in your checkout; use `--no-exec` for code you don't trust.
- `CRUCIBLE_PROBE_NET=off`: the verifier's probes (`node`, `npx`, `npm`, `pytest`, `python3`, `python`) run with no network, each under `bwrap --unshare-net`, while the CLI's own API traffic is untouched (an npm-installed `claude` keeps its own `node` unwrapped; only its Bash tool gets the shims). Verdicts are cached per setting. Needs bubblewrap (`bwrap`) that can make a network namespace; without it the review stops before any model call. Default: probes keep the network. `python3 bench/probe_net/check.py` shows which you get, at $0 (the CLI runs one probe against a stand-in API on loopback).
- `CRUCIBLE_NO_TOOLS_CACHE=1`: keep prompt caching on for tool-less calls (`learn`, verdict salvage). They run uncached by default: one request never re-reads its cache, so the cache write only adds cost.
- `CRUCIBLE_TOOL_TRACE=0`: run model calls with plain json output. By default every call with tools runs with stream-json, and review.json's `tool_trace` lists what each one read and searched: its kind, model and label (the pass's files, or the findings it verified), `n_calls`, and up to 150 `{tool, arg}` entries (`truncated` beyond that, `timed_out` for a call cut by its timeout). File contents are never kept. A file path a tool was given (Read's file, Grep/Glob's directory) is relative to the checkout, or only its basename when outside it. In free text (patterns, shell commands) the checkout prefix is cut and home directories become `~`; other absolute paths there (`/etc/hosts`, `/tmp/x`) stay as written. A cache hit makes no call and leaves no entry.
- `CRUCIBLE_PRIOR_OPEN=0`: a full review (`--full`, a branch rebased onto a new base, or an earlier round that was incomplete) starts from scratch. By default it also verifies the previous round's unanswered findings again when their cited lines (the line and two either side) still appear, once and unchanged, in the file at HEAD. Their old verdict is not kept. Each one is marked `prior_open` in review.json, the round records `prior_open: {from, reverified}`, and the report has one line on it. Findings about something missing ("no test for X") are left out, because their fix lands in another file. Why: of the findings that vanished into a full round with no answer, 28 of the 80 whose code could be read still had their cited lines unchanged, so the commit between the rounds had not changed the code they were about (whether each one was right, or was fixed in another file, is not known; eval/NOTES 2026-12-02).
- `CRUCIBLE_NO_FIELD_READS=1`: leave the `--nits` field-reads note (fields the change reads that nothing writes) out of the review prompt; the off arm of a paired on/off measurement.
- `CRUCIBLE_SEATS=2` (off by default, being measured): a second, independent review seat. After the passes, each pass is reviewed again in a fresh call that isn't told what the first seat raised: `CRUCIBLE_SEAT2_MODEL` (default `sonnet`; the first seat's model when that one wrote the change), `CRUCIBLE_SEAT2_ORDER` (`reversed`, the default, or `same` file order), at most `CRUCIBLE_SEAT2_SHARE` of `--budget` (default 0.30). Both seats' findings are deduped together and verified as usual, and each records its `seat` in review.json. When the seat runs, the `--nits` bug sweep is off unless `CRUCIBLE_BUG_SWEEP=1`.
- `CRUCIBLE_RECALL_FIRST=1` (off by default, being measured): the recall-first reporting contract for the review passes. The prompt's "at most 10 findings ... an empty list is a good answer" becomes "report every problem you can support" (two different flaws at one line are two findings), the findings list has no schema cap (a guard keeps 40 per pass), and every pass, not only the first, gets the PR's title and body as a spec, with each promise checked against the code. Findings are verified one by one as usual; more of them means more verification spend. The second seat's brief is unchanged. With it off, prompts and cache keys are byte-identical.
- `CRUCIBLE_MENTIONS=1` (off by default, being measured): with `--nits`, the review prompt also lists lines outside the change that still use a value it removed, replaced or moved (a path or route string, an id format such as `COMP-001`, a moved or deleted file's old path), and repo paths named on its added lines or in files it adds or moves that don't exist at the reviewed commit (`crucible/mentions.py`, $0: git grep, no model call). Off, the prompt is byte-identical.
- `CRUCIBLE_FIRST_PASS=single` (off by default, being measured): the first pass is one review call over the whole change, not one call per 45k-char chunk. The diff goes in the prompt up to 60,000 chars; above that the prompt lists the files riskiest first with the `git diff` command to read each one, so no file is left out. The brief is short: eight angles to check (logic, error and edge paths, absent vs empty, security, API and compatibility, state and concurrency, tests, the PR's promises), at most 10 findings, no house-style section and no context notes. The bug sweep and the nit sweep are off with it unless `CRUCIBLE_BUG_SWEEP=1` / `CRUCIBLE_NITS_SWEEP=1` force them. Verification, nits and checks are unchanged. The prompt keeps the project rules and memory.md. `CRUCIBLE_RECALL_FIRST` is ignored with it (one arm at a time), and a second seat (`CRUCIBLE_SEATS=2`) keeps its own brief. When the diff is indexed rather than inlined, review.json `coverage.indexed` lists those files and the report's coverage line says so, since crucible can't check which diffs the reviewer opened. Full reviews only: an incremental round is chunked and runs its sweeps as usual. A stored review is not reused across the knob. Why: on 13 TRAIN PRs on Fable the chunked pass was 54% of $3.78/PR (eval/NOTES 2026-12-04). With it off, every prompt, schema and cache key is byte-identical.
- `CRUCIBLE_REVIEW_EFFORT=low|medium|high` (default high, being measured): the reasoning effort of the first pass's review calls only. Seats, sweeps and verification keep their own effort. Any other value stops the review. review.json records it (`review_effort`, and in `inputs`) when it isn't high, the pass cache is keyed on it, and a stored review is not reused across it. Why: cp-s1's single pass at effort high was $1.00 of $1.64/PR, with output 36% of it, cache writes 46% and reads 18% (eval/NOTES 2026-12-05, cp-med-s1). Unset or high, every prompt and cache key is byte-identical.
- `CRUCIBLE_RELEASE_NOTE=1` (default off): a claim that names both a release word (publish, PyPI, twine, a release workflow or tag) and a built thing that could go out stale (`dist/`, a bundle, artifacts, a wheel or sdist, "ships") gets one more line in its verifier prompt. The line names the repo's publishing workflows (`.github/workflows`, `.gitlab`, `.circleci`, `.gitlab-ci.yml`) and `package.json` when it has a publish hook script, at most 6 paths with `package.json` always kept, and asks whether that release path already prevents the consequence. Why: a stale-`dist/` publish claim was refuted by the repo's publish workflow, which nothing pointed the verifier at (eval/NOTES 2026-12-05). Off, or on a claim without both cues, every prompt and cache key is byte-identical.
- `CRUCIBLE_VERIFY_BATCH=1` (off by default, being measured): the review's own findings are verified a batch of 6 per call on the strong verifier, kept unless disproved. A claim is dropped only when the verifier declares a disproof (`disproof`: `line` or `command`) and its citation is there: a `file:line`, or a backticked command with an argument (`pytest a.py`; a bare name such as `retry_loop` doesn't count). The code checks only that; whether the citation disproves the claim is the audit's call. A "no" without one ("could not reproduce", "other code does the same", "predates this change") is kept as **disputed**, at the verifier's severity. Then one tool-less call on another model (`CRUCIBLE_DROP_AUDIT_MODEL`; default: the review model) reads only the drops and their reasons, and restores as disputed those that rest on a doubt. A drop stands only when the audit answers "don't restore" for it; a restore, no answer, or a failed audit call keeps it as disputed. The citation check is shallow on purpose (a phrase in backticks passes it); the audit is the judge. review.json `verify_batch` counts each outcome and the cost, and the report has one line on it. A re-check of an absence anchor, or of a claim about the PR description, still runs one claim per call. A stored review is not reused across the knob. With it off, every prompt, schema and cache key is byte-identical.
- `CRUCIBLE_KEEP_PRE=0` (default on): a finding the reviewer already marked as not caused by the change is listed as a low, non-blocking pre-existing note, and the per-finding verifier now checks only that it holds and is reachable, not who caused it. Before, it also had to be caused by the change, so every such finding was dropped even when true (eval/NOTES 2026-12-30: 7 of 9 in a week were true). It can't change the verdict. `0` (or false/no/off) restores the causation gate, with prompts and cache keys exactly as before. The batched verifier already kept these as disputed.
- `CRUCIBLE_CATALOG_DIGEST=0`: review big `.po`/`.pot` changes as a raw diff instead of the entry digest.
- `CRUCIBLE_HOME`: where state is kept (default `~/.crucible`). `CRUCIBLE_CACHE` can point at a shared cache.

A review checks every `CRUCIBLE_*` setting above before any model work and stops on a value that setting's parser gives no meaning to (`CRUCIBLE_MENTIONS=true`, `CRUCIBLE_SEATS=opus,sonnet`, `CRUCIBLE_FIRST_PASS=singel` used to run the default without a word). Numbers out of range are clamped as before; only a value that isn't a number is refused. Model settings take any name except a blank one where blank isn't the default. A `CRUCIBLE_*` name crucible doesn't read is only noted. `crucible doctor` lists both.

Run `crucible eval` (about $5–6 when there were 24 cases; on 2026-11-12, 20 of them with `--nits` cost $5.03) after changing prompts or models.

Found a wrong finding, a missed bug or a crash? See [CONTRIBUTING.md](CONTRIBUTING.md): issue templates ask for exactly what's needed to turn it into a regression test.

MIT licensed.
