# Command reference

Every command runs locally. No command pushes, comments, approves or posts: you submit. (The optional GitHub Action posts the report on a PR; see the README.) `crucible <command> --help` prints the same flags. Stored data lives in `~/.crucible` (or `$CRUCIBLE_HOME`).

New here? Start with [the quickstart](quickstart.md). The description layout (`PR_DRAFT.md`, what counts as your notes) is in the README under "Your PR draft and your notes".

## The loop

```
crucible learn            # once per project: maintainer rules + house style from merged PRs
crucible review           # checks → scanners → model review → per-finding verification
crucible answer ID fixed|refuted|deferred|declined "evidence"
crucible review           # after a fix commit: reviews only what changed since the last round
```

The verdict is GREEN when every finding is answered, no important or critical finding is left open (only `fixed` or `refuted` closes one; `deferred` and `declined` don't), every changed file was reviewed, and no project check fails that passes on the base. "Ready to submit" also needs the readiness items to pass or be waived.

## doctor

`crucible doctor [--live]` checks what crucible needs and says how to fix what's missing: Python 3.10+, git (2.28+ for `demo`) and a git identity, the Claude Code CLI with the flags crucible passes (and 2.1.290+ for Fable; below 2.1.321 it warns that the CLI may under-price Fable (measured on 2.1.290, 2.1.305 and 2.1.319; the versions between are assumed), so reported cost and `--budget` run low), its login (`claude auth status`, or `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN`, under `CRUCIBLE_CLAUDE_DIR` when set), `gh` and its login (optional), and a writable state directory. It exits 1 when something required is missing. `--live` also makes one tiny call to each model a review would use (reviewer, verifier, cheap verifier; about $0.02 in all). It asks without the Fable fallback, so a Fable refusal shows up (as a warning when reviews would move those calls to Opus).

## demo

`crucible demo [DIR]` creates a tiny git repo (default `./crucible-demo`): two commits on `main` and one change on the `add-page-count` branch, plus a `PR_DRAFT.md`. The change has a test that passes and a bug it doesn't catch. Review it with `crucible review DIR --offline --budget 1` (about two minutes and $0.25). The commits are the same on every machine, so the README's recorded run is the one you get, model variation aside. It refuses a directory that isn't empty.

## review

`crucible review [REPO] [--base REF]`

Reviews HEAD against the branch the PR targets. The default base is `upstream/<default>`, then `origin/<default>`, then a local main/master/dev. It runs the project's own lint and test commands, the scanners and readiness, then the model review in chunks. Each candidate finding goes to a separate verifier that tries to falsify it, reading the code or running a probe, and it is kept only if it survives.

- `--force`: review this commit again even if it was already reviewed with the same base and draft. Cached review passes and verdicts are reused, so the findings stay the same.
- `--fresh`: redo everything and bypass the cache.
- `--full`: review the whole change, not just what changed since the last review of this branch.
- `--draft PATH`: the PR description to judge (default `PR_DRAFT.md` in the repo).
- `--budget USD`: stop making model calls once this much is spent.
- `--skip-checks`: don't run the project's lint/test commands. The verifier may still run small probes (`node -e`, `python3 -c`, the test runner).
- `--no-exec` (or `CRUCIBLE_NO_EXEC=1`): run nothing from the checkout. Implies `--skip-checks`, and the verifier gets only read tools (Read/Grep/Glob, `git diff|log|show|grep|blame`, `ls`), so every verification is by reading. Use it in sandboxes and on code you don't trust. A later run without the flag re-reviews instead of reusing the read-only verdict. `--base-checks` re-runs failing checks on the base, to tell pre-existing failures from new ones.
- `--offline`: no GitHub or remote calls (readiness skips the issue, claim and open-PR checks, and the default base isn't checked against the remote's HEAD).
- `--author MODEL[,MODEL...]`: the model(s) that wrote the change, as ids or family names (`opus`, `sonnet`, `fable`, `haiku`), added to what the `Co-Authored-By` trailers say. The reviewer is chosen to be a different model. Pass it when the checkout has no PR history (a scratch repo of the base and head trees, or a shallow clone): review.json's `thin_repo` then says what was missing. A token that is neither a family nor a `claude-` id gets a note. A rerun with a different `--author` re-reviews.
- `--no-tiers`: verify every finding with the strong model only (default: cheap model first, escalate when unsure or blocking).
- `--route`: a round that changes only docs or PR text gets one cheaper pass. Off by default; `crucible routing-replay` shows why.

Exit code 0 means GREEN. The report is printed and saved next to `review.json` in `~/.crucible/reviews/<owner>__<name>/<sha>/`. Its header gives the cost and the tokens used.

Readiness checks whether the linked issue is still unclaimed and whether another open PR changes the same lines. Your own assignment and your own PRs don't count against you. "You" is `CRUCIBLE_GH_USER` if set, else the account `gh` is logged in as. If neither is available, nobody is skipped, and both checks say so when they flag something.

## status

`crucible status [REPO]`: prints the stored report for HEAD without calling a model. Exit 0 when GREEN.

## answer

`crucible answer ID fixed|refuted|deferred|declined "note" [--repo R] [--any-branch]`

Answers a finding on HEAD's review. The note is the evidence: the fixing commit, or why the claim is wrong. `refuted` means the finding is false. A true finding you won't act on (the project doesn't want it, or it's out of scope) is `declined`; `deferred` means it will be done later. `stats` counts fixed, deferred and declined as held up. Like `deferred`, `declined` doesn't close an important or critical finding, on purpose: a true blocking finding keeps the verdict NOT_GREEN until it's fixed (findings have no waiver; `waive` is for readiness items), and submitting anyway is your call, made with the NOT_GREEN verdict in view. Answers carry to later rounds by finding id, and `stats` counts them. If HEAD has no completed review (you committed the fix first, or its review failed or is still running), the answer goes on the review of the nearest first-parent commit, up to 10 back, that has that finding; the command names that commit and prints that review's verdict, not HEAD's. The same holds when HEAD's completed review doesn't have the finding. If no such ancestor has it (after a rebase or amend the old commit is off HEAD's line, or it's more than 10 back), the project's newest stored review with that id is used, one from this branch's review history first, then one of HEAD's ancestors, and the output says `this branch`, `detached HEAD` (the branch can't be told) or `ANOTHER BRANCH`. Ids are made from the file and the title, so another branch's review can share one: a review off this branch's line, or any off HEAD's ancestry on a detached HEAD, is used only with `--any-branch`. HEAD still needs its own completed review to be GREEN, and the answer reaches it only when that commit is the last one reviewed and the cited lines are unchanged.

Each stored `review.json` carries `verdict` (GREEN, NOT_GREEN or FAILED): the verdict this command would print, computed when the round is written (answers carried from the last round included) and rewritten by `crucible answer` when an answer changes it, so `jq .verdict` on a stored review is current. It is absent on reviews stored before 2026-12-12 until their next answer, and on a record verdict() couldn't read (the review log says why). While a review of the same commit is running, `crucible answer` on that commit refuses and writes nothing; answer after it finishes.

## waive

`crucible waive ITEM "reason" [--repo R]`: marks a readiness item as not applicable on this branch. The reason must be at least 20 characters, and the report prints it.

## learn

`crucible learn [REPO] [--prs N] [--no-style]`

Reads the project's last N merged PRs (default 25) and its contributing docs. It writes the maintainer rules the review checks against, and the house style: body length, headings, comment density. Bot PRs and commits that aren't on the upstream branch are skipped.

## polish, prep, reply

- `crucible polish [REPO]`: rewrites the body of `PR_DRAFT.md` in the house style into `PR_DRAFT.polished.md`. It keeps every fact and the template's issue lines. Copy the result over `PR_DRAFT.md` to accept it.
- `crucible prep [REPO]`: the questions a maintainer is likely to ask about this change, written to `PREP.md`.
- `crucible reply PR_URL [--repo R]`: draft answers to a PR's review comments, written to `REPLIES.md`. Nothing is posted.

These working files are added to `.git/info/exclude`, so they never end up in a commit.

## Feedback and memory

- `crucible vote ID up|down "reason"`: thumbs on a finding. A down-vote becomes a memory proposal, not a rule.
- `crucible proposals OWNER/NAME [--accept N]`: list proposals, or accept one into the project's memory.
- `crucible remember OWNER/NAME "lesson"`: add a lesson directly. Every later review reads the memory.

## Measuring

- `crucible stats [--project P] [--since T] [--until T] [--include-self] [--json]`: the real-PR precision log, offline. `--since` keeps reviews finished at or after T and `--until` those finished before T, so `--since D --until D+1` is exactly day D (undated reviews are outside any window). It shows how many kept findings were fixed, deferred, declined or refuted (columns `fixed`, `defer`, `decl`, `refut`; `--json` keys `fixed`, `deferred`, `declined`, `refuted`), "held up" with its 95% interval, the cost per held-up finding, and tokens per held-up finding for reviews that recorded token counts, with calls, $ and cache write / read tokens per call kind (review, verify_cheap, verify, salvage) for reviews stored since per-kind metering. A `done` review whose every review pass failed (a limit, a refused model, the budget) reviewed nothing: it is counted on its own line, "Done with no model work: k of n", and left out of the token figures. A review that skipped part of its input (`coverage.missing`: a failed or held pass, a hunk too big to fit) is counted on "Partial input: k of n reviews with model work", with the changed files never read; its findings stay in the held figure, and n leaves out the no-model-work reviews. `--json` carries them as `window.no_work` and `window.partial`. Answers on findings that are not the reviewer's (style, scanner, rule-verified, or "?" with no source) stay out of the held figure and are printed on their own line, "Answers on non-model findings", or "none in this window"; `--json` carries them as `overall.other_answers`. A failed review is appended to `reviews/failures.jsonl`, which a later round on the same commit never rewrites (review.json keeps only the last round). Stats prints "Failed: k reviews (record since T)" from it, says failures before T are not recorded, and says "Failed: not recorded" if the file doesn't exist yet; when at least one recorded failure's reason matches `util.LIMIT_RX` (hit your … limit, spend limit, usage limit) the line adds ", j hit a usage limit, k other": a run stopped by a limit reached no verdict, so it is a capacity failure, not a review failure. `--json` carries `window.failed`, with that count as `window.failed.usage_limit` (0 when none). Every model call, from any command, appends one line to `reviews/spend.jsonl` (time, command, project, call kind, model, the CLI's $ or null when the call timed out or its output didn't parse, and whether it answered); stats prints "Model spend, all commands: $X in N calls (ledger since T): review $a (n calls), prep $b (m calls), …; outside `crucible review` $Y", says how many calls had no $ figure (not counted, never $0), and "not recorded" before the ledger starts. The ledger follows `--project` and `--include-self` by the project the command ran on (a call with no project, e.g. `reply` without `--repo`, is outside any `--project`). `eval` and `model-replay` run their reviews in throwaway homes, so their calls land in those homes' ledgers, not this one. `--json` carries `window.spend` (`calls`, `unknown`, `cost`, `by_cmd`, `unreadable`). A stored record stats can't read (a review.json or answers.json cut short, not JSON or not an object, or a failures.jsonl or spend.jsonl line that isn't an object) is skipped and counted on "Unreadable records: k files, e.g. PATH; m failure lines; s spend lines" (either part left out when it is 0, or "Unreadable records: none"), never a crash; it is left out of every figure, at any date, so the line says they may undercount. An answers.json that is empty or holds `null` counts as unreadable too. Files follow `--project` and `--include-self` by their project folder; a failure line that isn't an object names no project, so it is counted in every scope. `--json` carries `window.unreadable` (paths under reviews/) and `window.failed.unreadable`. Below the table, "Per review" gives cost and wall time (started → finished) as median, p90 and max, with the max review named (repo @ sha), cost over the same reviews as the $/rev mean, and wall time over those with a usable start and finish (a review missing either, or finishing before it started, is counted apart, not as 0 s, so wall time's n can be smaller than cost's); p90 is nearest-rank and printed only when that series has 10 reviews or more. `--json` carries it as `spread`. "Stored verdict: N GREEN, M NOT_GREEN, K without the field" counts the window's reviews by review.json's stored `verdict` (stats reads only finished reviews, so failed ones are on the Failed line, not here); a review stored before the field existed counts as "without", never as either verdict. `--json` carries `window.verdicts`. "Started, not finished: k" counts review dirs holding a `.lock` but no review.json (a run that died before writing; a failed run writes review.json first, so it is never counted here), dated by the lock's mtime; a lock still held (a running review), or one that vanishes mid-scan, is not counted; a lock stats can't open or flock is counted, since it is no sign of a running review. `--json` carries `window.unfinished`. Reviews of crucible itself are left out unless `--include-self` is given; when that leaves a window with no data, the report says how many it hid ("N self-reviews of crucible hidden here; add --include-self to count them."), and `--json` always carries the count as `window.hidden_self`. Stamps are written with the writer's UTC offset (`2026-12-16T00:08:32+01:00`) and read in the reader's zone, so `--since`/`--until` are this box's local time whatever zone wrote the review. A stamp written before 2026-12-16 has no offset: it is dated by its review.json's mtime when that file was written within 90 s of the stamp and not just after answers.json, and is otherwise read in the reader's zone. With `--since` or `--until`, "Clocks (this reader's local time; other zones' stamps converted): ..." names the event time each windowed line filters by: Window by finish time (start time for a record without one), Failed by when the failure was recorded, Started, not finished by the lock's mtime, Model spend by when the call ended; `--json` carries `window.clocks` (windowed reads only).
- `crucible eval [--cases ...] [--split build|holdout]`: runs the review on the labelled fixture changes in `eval/` and scores recall and false blocking. This costs money (about $4 for the full set).
- `crucible routing-replay`: replays stored reviews offline to show what each cost-routing rule would have lost.
- `crucible anchor-replay --clones DIR [--votes N]`: re-verifies answered findings with and without the reviewer's argument, to measure anchoring. With `--votes N` a finding is kept only if all N verdicts keep it, and the report adds the first vote alone and how often the votes split. This makes model calls (N per finding per arm).
- `crucible model-replay --clones DIR [--models opus sonnet] [--rounds N] [--budget USD] [--exclude SHA...] [--fresh]`: re-reviews stored full rounds once per reviewer model, at the commit and base they were reviewed at, and scores each arm against the author's answers (fixed/deferred/declined = held up, refuted = false alarm). A replayed finding matches a labelled one by file, nearby line and shared wording; kept findings that match no label are listed for you to judge. Labels exist only for findings the stored arm (the first model) raised, so this favours it on recall. Each arm runs with `--no-exec --offline --full --fresh` in a throwaway home, so stored reviews and `stats` are untouched. This makes model calls (a full review per round per arm; `--budget` caps each). The report breaks each arm down by change shape: kind (single-file or multi-file by production files, i.e. outside tests and docs; tests only; docs/PR text) and production lines changed (≤50, 51–200, >200), with buckets under 60 labelled findings marked too few to quote. Each finished arm is kept in `~/.crucible/replays/model-arms` (keyed by round, base, model and `--budget`) and scored again from there by later runs, so answers given since re-label it and a larger `--rounds` pays only for the rounds it adds: rounds already replayed with every arm stay in the sample first. The report says how many arms were reused and what this run spent. `--fresh` re-runs every arm; `--exclude` leaves out rounds by commit prefix (7+ hex characters).
