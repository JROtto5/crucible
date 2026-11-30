# Getting the reviewer to the one out-of-diff fact: what others do (desk research, 2026-11-30)

The question, from [eval/NOTES.md](../../eval/NOTES.md) ("FOCUS 11-30 b item 1" and "lever 1 ... pre-registered",
both 2026-11-30): crucible's first pass never raises 6 of TRAIN's 22 high-severity flaws in 4 runs. 4 need a fact
from a file the diff doesn't touch, 1 needs a join of two changed files, 1 was cut by the budget. Three levers did not
reach them (a second seat, the recall-first contract, the mentions note, which reached AO only). Lever 1, a call slice
(callee definitions + peer call sites), was measured after this file was drafted: 1 of 6 at its 600-line cap (a docs
hit), 2 of 6 uncapped, gate not met (eval/NOTES 2026-11-30, "lever 1 ... written off"). The gate for any lever is a
mechanical $0 replay reaching **>= 3 distinct** of the missed flaws.

Shapes used below (one flaw each):

| shape | flaw | the fact | where it lives |
|---|---|---|---|
| **S1** callee body | dotnet/android #0 | `ProcessAssemblyDesigner` returns false when `LoadDesigner` failed, so the caller skips work | untouched `FixLegacyResourceDesignerStep.cs:87-90` |
| **S2** peer convention | obot #0 | the API's update is delete-then-recreate, commented beside another call | untouched `modelprovider.go:294-302` |
| **S3** readers of a value | entebus #32 | the dashboard pages compare `?id=` with `COMP-001`, not the raw apiId | untouched `src/routes/company/dashboard/` |
| **S4** repo tree | AO [4, 17] | `packages/agent-orchestrator/bin/ao.js` no longer exists | nowhere (an absence) |
| **J** join of two changed files | nestjs-yalc #0 | the entity's `@PrimaryColumn` guid has no generator | changed `omni-base.entity.ts` |
| **B** budget | mississippi #20 | the planner's treatment of ManualOnly | a file in coverage.missing |

Method: web search and reading of papers, vendor posts and READMEs; no code run, no review, no model call ($0). No
file under `~/rb-work`, `golden/`, `corpus/heldout50` or `corpus/final84` was read. Code of AGPL or proprietary tools
(vulnhuntr, Greptile, Copilot) was not read; they are cited for ideas only. Evidence grades are those of
[2026-11-papers-and-writeups.md](2026-11-papers-and-writeups.md) (A controlled/peer-reviewed, B vendor or preprint with
numbers, C design description, in-house). Lu et al.'s slicing result, LocAgent, IRIS, self-consistency, RevEngine's
"rich" context and the seat/union work are covered there (entries 1, 3, 11, 12) and in
[2026-11-oss-reviewers.md](2026-11-oss-reviewers.md) (T2, T5, T8, T11, T14); they are cited, not repeated.

## One finding from crucible's own code first

The stored runs cannot say whether the agent **opened** the evidence file. `util._claude_once` runs `claude -p
--output-format json --no-session-persistence`: the result keeps the final JSON and the cost, not the tool calls. So
for the 3 flaws where the first pass sat at the golden line and wrote another claim (nestjs, dotnet, obot), "never
looked" and "looked and dismissed" can't be told apart. Every lever below assumes "never looked". Recording the read
and grep calls of future runs (`--output-format stream-json`, keep only tool names and paths) costs no model money
and would split the two. That split decides between context levers (this file) and verifier/prompt levers.

## Catalogue

### 1. Demand-driven callee expansion: open a callee only when the changed line consumes what it returns

**What it is.** Follow a value across a function boundary only where it escapes: a return value used in a branch, an
argument passed down, a global written. Expand to that callee (or caller) and stop when the value stays local.

**Sources.** RepoAudit (Guo et al., ICML 2025, arXiv 2501.18160): the explorer starts at the function holding a source
value and expands via the call graph only when the tracked value escapes through a return, parameter or global; depth
is capped at 4 functions; a validator checks data-flow order with a parser and asks the LLM for contradictions in path
conditions. 40 true bugs in 15 projects at 78.43% precision, $2.54 per project; dropping the validators raised false
positives by 245% (NPD, memory leak, UAF only). LLift (Li et al., OOPSLA 2024, arXiv 2308.00245): an LLM asked about
callee post-conditions on top of a static analyser, ~50% precision on ~1,000 Linux use-before-init candidates, 13 new
bugs. vulnhuntr (Protect AI, AGPL-3.0, idea only): the model names the functions/classes it needs, a parser fetches
them, repeated until the call chain from input to output is complete. Greptile v3 (2025-11-26, already cited) follows
nested calls across files in a tool loop. **A** for the bug classes measured (memory safety, UBI), **C** for review.

**Reach.** S1 only: dotnet's changed line branches on `ProcessAssemblyDesigner(...)`'s bool, so "return value used in
a condition" selects exactly that callee and its `return false` paths. Not S2 (obot's fact is beside another caller,
not in the callee), S3, S4 or J.
**Where.** A narrower lever 1: for each call on a changed line whose result feeds an `if`, `return`, `&&`/`||` or an
assignment tested later, attach the callee's return statements with their guard lines (not the whole body).

**$0 replay.** In `slice_train.py`'s frame: restrict callees to result-consumed calls, attach only `return` lines plus 3
lines above each. Report reach on the 6 and lines per PR. Expected reach 1 (dotnet); its value is a smaller slice
than lever 1 at the same S1 reach, not the gate. **$/PR.** +$0.01 to +$0.05 (a few hundred input lines).

### 2. Peer convention as a majority rule ("bugs as deviant behaviour")

**What it is.** For an API called on a changed line, look at how the rest of the repo calls it: what is called before
and after it, which checks surround it. If most peers do X and the change doesn't, show the change beside the majority.

**Sources.** Engler et al., "Bugs as Deviant Behavior", SOSP 2001: infer beliefs from code (MUST beliefs flagged on
any contradiction, MAY beliefs ranked statistically, e.g. lock/unlock paired 999 of 1000 times); hundreds of Linux and
OpenBSD bugs. PR-Miner (Li & Zhou, ESEC/FSE 2005): frequent-itemset rules mined from call co-occurrence; of the top 60
violations, 16 confirmed bugs in Linux, 6 in PostgreSQL, 1 in Apache. Copilot code review (GitHub blog 2026-07-10,
cited in the papers file) rewrote its tool guidance so the agent "greps for callers, views the most relevant caller
ranges, then decides" (about 20% lower cost, no recall figure). **A** for systems C code; **C** for LLM review.

**Reach.** S2: obot's `CreateCredential` has about 20 peer sites; the convention (delete, then recreate) is a sequence
fact, which a co-occurrence summary ("N of M peers call `DeleteCredential` within 15 lines before") states without
ranking the one right peer into 3 slots. Not S1, S3, S4, J.
**Where.** Beside lever 1's peers: per external callee, a one-line co-occurrence summary over all peer sites (calls
within ±15 lines that appear at >= 50% of them and not at the changed site), then the 1-2 peers that show it.

**$0 replay.** On PR-head checkouts: for each call on an added line, list callees co-occurring at >= half the peer sites
but absent near the changed call. Reached when the summary names the locus's call (`DeleteCredential`) and one
attached peer lies in `modelprovider.go:294-302`. Count false summaries on the other 54 TRAIN PRs as noise. Report the
window at ±10 and ±25 as well as ±15 (15 was chosen after seeing obot); if obot is reached only at 15, mark it tuned.
Expected reach 1 (obot). **$/PR.** +$0.01 to +$0.03.

### 3. Lexical similar-code retrieval (RepoCoder / BM25 style)

**What it is.** Use the changed hunk itself as a search query and retrieve the most similar windows elsewhere in the
repo. Similar code tends to be a peer doing the same job, or code written against the same entity or route.

**Sources.** RepoCoder (Zhang et al., EMNLP 2023, arXiv 2303.12570): sliding-window similarity retrieval, iterated with
the model's own draft as the next query; >10% over in-file completion on RepoEval. CodeFuse-CR-Bench (arXiv
2509.14856): BM25 top-1/3/5 files as review context. AACR-Bench (arXiv 2601.19494, 2026-01): 200 PRs, 1,505 comments;
without context, Claude 4.5 Sonnet's recall falls as the context an issue needs widens (45.8% diff-level, 38.6%
repo-level issues); BM25 retrieval *lowered* its F1 (14.46 -> 9.98) while it helped DeepSeek-V3.2; an agent setting
gave the best F1 (16.12) but the authors report "contextual tunnel vision" (agents chasing dependencies and missing
local issues). CodeRAG (Li et al., arXiv 2504.10046; v2 renamed GraphCodeAgent): requirement graph plus code graph for
generation, large Pass@1 gains on DevEval. **A** for completion/generation; **A-, mixed to negative** for review.

**Reach.** Possible S2 (obot's peer handler does the same credential update), possible S3 (other code building or
parsing the dashboard `?id=`), possible J (another entity/upsert pair showing a guid generator). Unknown until
measured; it is the only deterministic retriever here that could touch three shapes at once.

**$0 replay.** BM25 (no model, e.g. a 40-line sliding window over tracked files at the PR head, same skips as lever 1)
with each changed hunk's added + removed lines as the query; top 5 windows per hunk, 600-line cap per PR. Reached when a
window covers a locus line (for entebus, any line under `src/routes/company/dashboard/`). Print attached lines per PR
over all 60 TRAIN PRs. Gate >= 3. **$/PR.** +$0.05 to +$0.15 (like the mentions note: 2-8k input tokens per
pass, mostly cache-read).

### 4. Assumption (contract) extraction, then resolve each assumption in the repo

**What it is.** Ask, per changed hunk, "what must be true outside this hunk for this code to be correct?" Each answer
names a target: a callee's contract, a peer's convention, a reader's expectation, a path, a type's property. Resolve
each target with a cheap lookup and give the reviewer (or a verifier) the found line beside the assumption.

**Sources.** Engler 2001 (above) is the deterministic ancestor: MUST beliefs are assumptions read off code. Creed (Liu
& Böhme, arXiv 2610.15729, 2026-10): infers the security beliefs a developer appears to hold, judges each, derives the
conditions that violate it; beats explanation-based detectors on a real vulnerability benchmark (abstract only read; no
numbers, and whether it looks outside the function was not verified). SGCR (Wang et al., ASE 2025, arXiv 2512.17540):
an "implicit" path where a proposer reviews freely and a verifier checks each candidate against retrieved project
specifications; 42% vs 22% developer adoption in deployment. AssumptionMiner (arXiv 2607.22898): extracts implicit
assumptions in LLM code generation, F1 0.816 on 676 annotated assumptions (generation, not review). LLift's
post-constraints (above) are the same idea for one bug class. **B** for review (one industrial deployment, one
preprint without numbers); **C** for reach across files.

**Reach.** In principle all four plus J: dotnet ("`ProcessAssemblyDesigner` returns false only when there is nothing to
do"), obot ("`CreateCredential` overwrites"), entebus ("the dashboard accepts the raw apiId"), AO ("this path exists"),
nestjs ("the entity generates its guid"). Each assumption, once stated, points at one file. This is the only candidate
whose *mechanism* covers more than two shapes. The risk is the model stating the wrong assumptions: the 3 RL flaws show
it already reads these lines and thinks of something else.
**Where.** A short tool-less call per chunk before the first pass (or a section of the first pass's output) that
returns `{assumption, target_kind, target_name}`; a deterministic resolver per kind (definition, peer sites, readers,
path exists, type declaration); the resolved lines go into the pass prompt as a note, like `callers_note`.

**$0 replay (an upper bound, no model).** For each changed hunk, enumerate every *anchor* an assumption could name:
each called name, each string literal that looks like a path or URL, each identifier on a changed line, each type
named in a signature or generic argument. Resolve every anchor by every resolver (definition, peer calls, URL path to
route file, path existence, type declaration incl. one hop through `extends`/generic arguments). Reached when a
resolved line is in the locus. This bounds what a perfect extractor could reach and prints the anchor count per hunk,
i.e. how much choosing the model would have to do. If the bound is < 3 the lever is dead at $0; if >= 3, a later paid
step (outside this note) asks the model for assumptions on the 6 stored diffs only and checks whether it names the
reaching anchor. **$/PR.** +$0.15 to +$0.50 (one extra medium-effort call per chunk plus the resolved lines).

### 5. Data-flow and code-property-graph slicing

**What it is.** Build a graph (AST + control + data flow, or a line-level dependency graph) and slice forward from the
changed lines to their readers, or backward to their sources.

**Sources.** LLMDFA (Wang et al., NeurIPS 2024, arXiv 2402.10754): LLM-synthesised extractors plus a parser and an SMT
solver, no compilation; 87.1% precision / 80.8% recall on its dataflow benchmark. RepoGraph (Ouyang et al., ICLR 2025,
arXiv 2410.14684): line-level nodes, a 1- or 2-hop ego-graph around one search term (k >= 3 adds noise); +2.0 to +2.7
points resolve rate on SWE-bench Lite for Agentless, AutoCodeRover and SWE-agent. CodePlan (Bairi et al., FSE 2024,
arXiv 2309.12499): incremental dependency analysis plus change may-impact analysis decides which other locations an
edit obliges; 5 of 7 repos pass validity checks vs none for baselines. Lu et al. (ICML 2025; papers file entry 3) is
the review-specific result. Joern (Apache-2.0) is the open multi-language CPG. **A** on their own tasks.

**Reach.** S3 in principle (forward slice of the changed value to its readers), but entebus's value leaves the program
as a URL string and comes back through the framework's file-system router: no language-level graph links them. S1 via
return flow (as entry 1). Not S2 (a convention is not a data flow), not S4. J via a type edge (repository generic ->
entity class) if the graph has type edges.

**$0 replay / $/PR.** Not cheap: six languages among the misses, uneven Joern frontends for C#, Go and TS, minutes of
compute per repo. The may-impact idea is better tested through entry 6's route resolver and entry 4's type hop.

### 6. Value-to-consumer resolution: routes and paths (extends the mentions note)

**What it is.** When a changed line builds a URL or path, resolve it to the file that consumes it: a route string to
the framework's route file, a repo path to whether it exists. Link checkers do the second (lychee, MIT/Apache-2.0,
checks local file links); file-system routers (SvelteKit, Next.js) make the first a path rewrite.

**Sources.** No measured study of this in LLM review was found. CodePlan's may-impact analysis (entry 5) is the nearest
principled form. The mentions note already does the path half (`crucible/mentions.py`, missing paths) and reached AO.
**C / in-house.**

**Reach.** S4 (AO, already reached by mentions) and S3 (entebus: `/company/dashboard?id=` -> `src/routes/company/
dashboard/`; that the repo uses SvelteKit-style routing is inferred from the path shape, not checked). Not S1, S2, J.

**$0 replay.** Add to `mentions_train.py`: URL-path literals (and template literals with the `${}` parts cut) on added
lines, mapped to `src/routes/<path>/`, `app/<path>/`, `pages/<path>` at HEAD. Reached when a mapped file is in the
entebus locus. Expected 2 with AO. Alone it fails the gate. Unioned with lever 1 as measured, in flaws, **if entry 6 reaches
entebus (not measured)**: 3 at the cap (entebus, AO, and lever 1's loose mississippi docs hit) and 4 uncapped (plus
dotnet at 1,832 lines; obot not reached). If it doesn't, 2 at the cap and 3 uncapped. Either way a union clears >= 3
only on the loose hit or an uncapped slice.
The gate is per lever; whether a union of deterministic notes counts as one lever should be decided before running
it. **$/PR.** +$0.01 to +$0.05.

### 7. Co-change (logical coupling) from history

**What it is.** Files that historically change together with the changed files are likely readers or peers; show their
relevant lines. **Sources.** Zimmermann et al., "Mining Version Histories to Guide Software Changes", ICSE 2004 / IEEE
TSE 31(6) 2005 (ROSE): association rules over past commits predict further changes and expose coupling program analysis
can't see; precision/recall figures were not verified for this note. **A** for change prediction, none for review.
**Reach.** Possibly S3 and S2 if the consumer pages or `modelprovider.go` co-changed with the edited file. Not S1, S4.
**$0 replay.** `git log` at the PR base: top-5 co-changed files per changed file (support >= 3 commits). Reached when a
locus file is in the list. **Unverified precondition:** whether the stored checkouts keep enough history.
**$/PR.** +$0.02 to +$0.10.

### 8. Agentic retrieval policy (when an agent decides to open a file)

**Sources.** Copilot code review (2026-07-10): guidance that starts from the diff, forms specific questions, greps for
callers and views narrow ranges beat generic browse-the-repo guidance (cost -20%, quality held; **B**). AutoCodeRover
(Zhang et al., ISSTA 2024, arXiv 2404.05427): stratified search APIs (`search_class`, `search_method`, ...) iterated
until enough context, 19% SWE-bench Lite at ~$0.43/issue (**A**, repair task). AACR-Bench: agent benefit is strongly
model-dependent and agents can tunnel into dependencies (**A-**). RevEngine's second look naming unopened files is
oss-reviewers T8. **Reach.** Any shape, but only through the model's choice, which is the thing that failed in 4 runs.
**$0 replay.** None on stored runs (no tool traces, see above). Instrument first.

### 9. Test-gap prompts

Eder et al., "Did We Test Our Changes?" (AST 2013) define change coverage (changed methods tested / changed); CQSE's
"5x more errors in untested changes" appears only in a blog, unverified. **B**, needs coverage data ReviewBench doesn't
give (`--skip-checks`). It says where to look, not which outside fact matters: reaches none of S1-S4. Low priority.

### 10. Many cheap hypotheses + a strong verifier; k samples

Covered in the papers file (entries 1, 11, 12) and oss-reviewers (T2, T11); BugLens (Li et al., ASE 2025, arXiv
2504.11711, precision 0.10 -> 0.72 on a kernel taint analyser's warnings) and KNighter (SOSP 2025, arXiv 2503.09002,
checkers from patches, ~35% FP after triage) add that a verifier fixes precision, not reach. In-house: the seat failed
stage 1 and the 6 flaws were never raised in 4 runs, so more samples of the same context are unlikely to reach them.
k samples remain the lever for the 7 flaws that come and go (NOTES item 3), a different problem. The useful variant
here is entry 4: hypotheses that each carry a lookup target.

## Reach on paper

Rows other than lever 1 are on paper; lever 1's row is the measured result (eval/NOTES 2026-11-30).

| entry | S1 dotnet | S2 obot | S3 entebus | S4 AO | J nestjs | can pass >= 3 alone? |
|---|---|---|---|---|---|---|
| lever 1 (measured, written off) | uncapped only | not reached | no | no | not reached | no: 1 of 6 at cap, 2 uncapped (one a docs hit) |
| 1 callee on consumed return | yes | no | no | no | no | no |
| 2 peer majority rule | no | likely | no | no | no | no |
| 3 BM25 similar code | no | possible | possible | no | possible | possible, unknown |
| 4 assumption anchors (bound) | yes | yes | yes (via 6) | yes | yes (type hop) | yes as a bound; real reach depends on the model |
| 6 route + path resolution | no | no | likely | yes | no | no; with lever 1, if entebus: 3 at cap (one loose) / 4 uncapped |
| 7 co-change | no | possible | possible | no | n/a | unlikely |

## Top 3

1. **Assumption anchors, bound replay (entry 4).** The only mechanism that covers all four out-of-diff shapes and the
   join. Run the no-model bound first: if all resolvers together reach < 3 at a sane size, every context lever is dead
   for these flaws and the problem is the model's attention, not the evidence.
2. **BM25 similar-code windows (entry 3).** One deterministic retriever that might reach S2, S3 and J at once; cheap
   to replay; mixed evidence for review (AACR-Bench), so it needs the size/noise count beside reach.
3. **Route + path resolution added to mentions (entry 6), reported unioned with lever 1.** Likely S3 + measured S4 at
   almost no cost; if it reaches entebus (unmeasured), with lever 1 as measured it reaches 3 flaws at the cap (one
   the loose mississippi docs hit) and 4 uncapped; if not, 2 and 3. Before running, decide whether the gate may count a union, and whether the loose hit counts in one.

Also worth doing, $0 and independent of any lever: record the tool trace (reads, greps) of future paid runs.

## Caveat

Six flaws is a tiny, in-sample target, and every locus was fixed after the flaw was known; any resolver can be tuned to
reach four specific bugs, so each replay should print its noise (attached lines on the other 54 TRAIN PRs) and keep its
parameters as pre-registered. Reach is not use: the mentions note put AO's fact in front of the model and that has not
yet been shown to produce a finding, and AACR-Bench and "lost in the middle" both show extra context can lower recall.
None of the external results measures recall of real high-severity review findings with and without out-of-diff
retrieval; the strongest (RepoAudit, LLift, PR-Miner, Engler) are about bug classes in C/systems code, the
review-specific ones are vendor posts or a single deployment. Not verified for this note: LLift's exact callee
mechanics, Creed's method beyond its abstract, ROSE's precision/recall numbers, the CQSE 5x figure, whether entebus
uses SvelteKit routing, and whether the stored ReviewBench checkouts keep git history for entry 7.

## Sources

Papers: RepoAudit (Guo et al., ICML 2025, arXiv 2501.18160); LLift (Li, Hao, Zhai & Qian, OOPSLA 2024, doi
10.1145/3649828, arXiv 2308.00245); BugLens (Li, Zhang, Pei & Qian, ASE 2025, arXiv 2504.11711); LLMDFA (Wang et al.,
NeurIPS 2024, arXiv 2402.10754); RepoGraph (Ouyang et al., ICLR 2025, arXiv 2410.14684); CodePlan (Bairi et al., FSE
2024, arXiv 2309.12499); RepoCoder (Zhang et al., EMNLP 2023, arXiv 2303.12570); CodeRAG / GraphCodeAgent (Li et al.,
arXiv 2504.10046); AutoCodeRover (Zhang, Ruan, Fan & Roychoudhury, ISSTA 2024, arXiv 2404.05427); AACR-Bench (arXiv
2601.19494); CodeFuse-CR-Bench (arXiv 2509.14856); Creed (Liu & Böhme, arXiv 2610.15729); SGCR (Wang et al., arXiv
2512.17540); AssumptionMiner (arXiv 2607.22898); KNighter (SOSP 2025, arXiv 2503.09002); Engler et al., "Bugs as
Deviant Behavior", SOSP 2001; PR-Miner (Li & Zhou, ESEC/FSE 2005, doi 10.1145/1081706.1081755); ROSE (Zimmermann,
Weißgerber, Diehl & Zeller, IEEE TSE 31(6), 2005); Eder et al., "Did We Test Our Changes?", AST 2013.
Write-ups and tools: GitHub, "Better tools made Copilot code review worse" (2026-07-10) and Greptile v3 (2025-11-26),
URLs in the papers file; vulnhuntr (AGPL-3.0, README only), <https://github.com/protectai/vulnhuntr>; lychee,
<https://github.com/lycheeverse/lychee>; Joern, <https://github.com/joernio/joern>.
