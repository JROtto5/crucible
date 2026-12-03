# The reviewer traces the flaw and accepts it: what outside work says about the yardstick (desk research, 2026-12-03)

The question, from [eval/NOTES.md](../../eval/NOTES.md) (2026-12-02, "test-gap probe, run"): in 2 of the probe's 4
misses (dotnet/android #0, GitPython U16) the call traced the flawed behaviour correctly and then judged it fine,
measuring it against the old code or "handled gracefully" rather than against what the change is for. The upstream
miss list (same day) has the verifier doing the same on stored drops: U20 and U23 (GitPython) confirmed the defect and
dropped it as pre-existing, and U04 (three-mesh-bvh) confirmed a breaking signature change and dropped it on "in-repo
callers updated". The companion files cover reach ([2026-12-out-of-diff-evidence.md](2026-12-out-of-diff-evidence.md))
and attention ([2026-12-attention-misses.md](2026-12-attention-misses.md)). This file covers the *oracle*: which
yardstick the model uses when it decides that behaviour it has already described is wrong.

Method: web search and arXiv abstract pages; no code run, no model call ($0). Grades as in the papers file: **A**
controlled or peer-reviewed, **B** preprint with numbers, **C** design description.

## 1. LLM test oracles encode actual behaviour, not intended behaviour

Konstantinou, Degiovanni and Papadakis, "Do LLMs generate test oracles that capture the actual or the expected program
behaviour?" (arXiv 2410.21136, v1 October 2024): a controlled study on 24 Java repositories, over two tasks (judging a
given oracle, writing one) and several prompts. LLM oracles mostly match what the code *does*, the same bias as
Randoop and EvoSuite. The models do better at writing oracles than at classifying them. Meaningful test and variable
names move them toward the expected behaviour. **B** (preprint, controlled design).

**For us.** A verifier asked "does this claim hold?" is doing oracle *classification*, the weaker task, on code whose
current behaviour it can read. The paper predicts the yardstick slides toward "what it does now / did before", which
is what U16's "matches the old code" and the GitPython "pre-existing" drops show. Names help in the paper. Our
equivalent is the stated purpose of the change (PR title/body, the issue). But recall-first, which already treated the
body as a spec, failed its stage 1 (eval/NOTES 9a0065e), so stating intent alone is not enough here.

## 2. Judging against a written spec over-corrects

Jin and Chen, "Are LLMs Reliable Code Reviewers? Systematic Overcorrection in Requirement Conformance Judgement"
(arXiv 2603.00539, February 2026): given a natural-language requirement and a solution, models often call correct
code non-compliant. Prompts that ask for explanations and fixes make it *worse*. Their filter treats the proposed fix
as counterfactual evidence and runs both versions against tests. **B** (abstract read; figures not checked here).

**For us.** This is the other side of section 1: hand the model an explicit spec and it raises false alarms. So a
"judge against intent" verifier would trade the misses above for disputed false positives. Their fix-and-run filter
needs execution, which upstream reviews don't have (`no_exec`; the probe's write attempts were refused, NOTES 12-02).

## 3. Spec-grounded review (SGCR)

"SGCR: A Specification-Grounded Framework for Trustworthy LLM Code Review" (arXiv 2512.17540, December 2025) grounds
review in explicit human-written specifications and runs a second path for issues the specs don't name. A position
paper (arXiv 2603.25773) notes that its 90.9% gain is in adoption rate, not defect detection. **C** for detection.

**For us.** It needs a per-repo spec we don't have. The cheap version is the PR body, already tried (section 1).

## What this suggests, and what it reaches

The common shape: the verifier confirms the mechanism, then accepts it by a yardstick (old code, the author's intent,
an unsupported platform, unreachable in practice). The cheapest lever that doesn't need a better oracle is to stop
throwing those away: keep a confirmed-mechanism drop as a non-blocking `low` that says why it was doubted. A human
then applies the oracle. Its $0 reach replay was pre-registered in eval/NOTES (2026-12-03, 0b93ef1) before the script
existed, and its result is the entry after it: G1 met (U04, U20, U23: 3 flaws, 2 repos), G3 met (0.19 per upstream
review, 0.20 per TRAIN PR-run), **G2 not met** (no TRAIN high flaw reached on a sure read; Maui #3 is unsure). A hand
read of the first 20 confirmed drops finds 12 true, so a built version would need a structured "mechanism confirmed"
verdict field, not this regex.

## Sources
- [Konstantinou, Degiovanni, Papadakis, arXiv 2410.21136](https://arxiv.org/abs/2410.21136v1)
- [Jin, Chen, arXiv 2603.00539](https://arxiv.org/abs/2603.00539)
- [SGCR, arXiv 2512.17540](https://arxiv.org/abs/2512.17540v1); [position paper, arXiv 2603.25773](https://arxiv.org/pdf/2603.25773)
