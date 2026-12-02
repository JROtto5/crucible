# The reviewer is at the line and writes another claim: what outside work says (desk research, 2026-12-02)

The question, from [eval/NOTES.md](../../eval/NOTES.md) (2026-12-01, "round variance, read"): for three of TRAIN's six
never-raised high flaws (nestjs-yalc #0, dotnet/android #0, obot #0) every stored run sits at the flaw's line and
writes the *same other claim* there, over two briefs and two models (4 of 4 runs for nestjs and dotnet, 3 of 4 for
obot). Six levers failed their $0 gates on these flaws. NOTES asked for new outside research before a seventh. The
companion file [2026-12-out-of-diff-evidence.md](2026-12-out-of-diff-evidence.md) covers *reach* (getting the
outside fact in front of the model); the 12-01 bound showed reach is not the limit. This file covers *attention*.

Method: web search and abstracts/HTML of the papers below; no code run, no model call ($0). TRAIN PR titles and
bodies were read from the stored `pr.json` inputs on the build host (r8train); no held-out or final84 file was read.
Grades as in the papers file: **A** controlled or peer-reviewed, **B** preprint or vendor with numbers, **C** design
description.

## 1. Satisfaction of search (radiology): checklist evidence is mixed

**What it is.** Finding one abnormality makes a second one on the same image less likely to be reported (Berbaum and
colleagues, a long programme on chest, abdominal and fracture imaging). **Countermeasure evidence.** A checklist trial
(Acad Radiol 13(3):296-304, 2006, "Can a checklist reduce SOS errors?") removed the SOS effect but lowered overall
accuracy against verbalised search (ROC AUC 0.68 vs 0.75; reader population not verified here). A vocalised-checklist study (2016) neither reduced nor
eliminated the SOS effect; its authors keep the checklist for organising the report, not for preventing the miss. A
medical-student study found more second abnormalities with a checklist (50.1% vs 41.9%), in novices only. **A** for
the effect in human readers; mixed for checklists. Exact author lists of the two trials were not verified here.

**For us.** The analogy is loose (a model, not an eye), but the outcome matches ours: recall-first's "count two flaws
at one line as two" (stage 1, 9a0065e) is a checklist line, and it did not move these flaws. The radiology evidence
is consistent with that (one trial removed the effect at an accuracy cost, one did not reduce it). An attention fix
is unlikely to be one more instruction.

## 2. Self-aggregation (SWR-Bench): k runs help only where runs differ

**What it is.** SWR-Bench (arXiv 2509.01494, FSE 2026; 1,000 verified PRs from 12 Python projects, LLM judge with
~90% human agreement) merges several independent reviews into one. Gemini-2.5-Flash, 10 self-aggregated runs: recall
30.44% (+118.83%), F1 21.91% (+43.67%); precision is in a figure only. The reason given: single passes are noisy and
miss different defects (only 27 found change-points overlapped across five runs of one model). **B+** (peer-reviewed
venue, one model's numbers in text).

**For us.** It is the strongest outside case for k samples, and it rests on runs disagreeing. Our three near flaws
are the opposite case: the runs agree on the same wrong claim (rounds_reach.py, 12-01). k samples remain the lever for
the 7 come-and-go flaws, which is a different problem and had its own cost bar fail ($2.12 vs $0.44 per sample).
Reach on these three: 0, on our own stored samples.

## 3. Framing from PR metadata (bias injection)

**What it is.** Alexopoulos, Alexopoulos, Spinellis & Mitropoulos, "When AI Agrees Too Much: Manipulating Automated
Code Review via Bias Injection" (arXiv 2603.18740): framing in PR metadata steers LLM reviewers (6 LLMs, then 33 CVEs
in 20 projects against Claude Code and CodeRabbit); a refined framing attack hid the vulnerability in 32 of 33 cases,
while blunt templates backfired. No mitigation with numbers. **B** (preprint).

**For us.** A lever would be a description-blind pass. Checked at $0 on the three near flaws' stored PR text: none
of the three bodies describes the flawed behaviour (nestjs: a feature list for a new example module; dotnet: "make it
a pre-trim step" for size; obot: credential storage and git hosts). The framing that does sit at the line is in the
*code*: a comment the dotnet change adds ("matches ProcessAssembly's filtering"), which is exactly the claim every run checks.
A description-blind pass would not remove that. Reach on paper: 0 of 3.

## 4. Fragile localisation (semantic-preserving mutations)

**What it is.** Haroon et al., "Assessing the Impact of Code Changes on the Fault Localizability of LLMs" (arXiv
2504.04372, under review): over 750,013 tasks and 10 LLMs, semantic-preserving mutations made models fail on faults
they had localised before in 78% of cases; reasoning is better when the relevant code comes earlier in the context.
**B** (preprint).

**For us.** It suggests a varied view of the same site (comments stripped, or the site moved to the front) as a
cheap decorrelator. On paper it could change the claim at dotnet's line (the comment is the attractor). It gives no
reason to expect a change at nestjs (the other claims there are real defects, and the missing guid sits in a
different changed file) or obot (the convention lives in an untouched file). Reach on paper: at most 1 of 3.

## Reach on paper, and the decision

| idea | nestjs #0 | dotnet #0 | obot #0 | other 3 never-raised | can reach >= 3 of 6? |
|---|---|---|---|---|---|
| checklist / "two flaws per line" (measured as recall-first) | no | no | no | no | no (measured) |
| k self-aggregated samples (measured as round variance) | no | no | no | no | no (measured, 2 of 8) |
| description-blind pass | no | no | no | unlikely (argued) | no: 0 of 3 checked |
| varied view (comments stripped / site first) | no | possible | no | unlikely (argued) | no: at most 1 of 3 checked |

"Unlikely (argued)": the other three (entebus #32, AO [4,17], mississippi #20) were not checked one by one. They are
reach or budget misses in the companion file (readers in an untouched directory, an absent path, a file the budget
never read), and both ideas only change how code already in the prompt is shown. That is an argument, not a
measurement: seat-s1 did sit at entebus's line with another claim once. On the three checked, no idea reaches more
than 1, so none reaches 3 of the 6 without at least two of the unchecked flaws, and none gets a gate or a run (FOCUS 11-30 b: a lever that can't reach the
misses gets a NOTES line, not a run). What the outside work adds is an explanation: these three are anchoring misses
where the runs agree, the case that both the radiology checklist trials and SWR-Bench's aggregation leave open. The
untested ideas from the companion file (peer majority, co-change, test-gap) reach at most 1-2 of 6 each on paper.

**Where that leaves the TRAIN gate.** Six flaws is too small a target to keep designing levers against; every new
lever is fit to the same six. The higher-value next step is a fresh miss list (FOCUS: another agent/the peer reviewer's known-miss label
format, or the next paid run's TRAIN misses with tool traces) rather than a seventh lever on these six.

## Sources

- Berbaum et al., satisfaction of search programme; Handbook of Medical Image Perception and Techniques, "Satisfaction
  of search in radiology" (Cambridge): <https://www.cambridge.org/core/books/handbook-of-medical-image-perception-and-techniques/satisfaction-of-search-in-radiology/D6DFE5D9B971E52897609D913C0CD960>
- "Can a Checklist Reduce SOS Errors?", Academic Radiology 13(3):296-304 (2006): <https://iro.uiowa.edu/esploro/outputs/journalArticle/Can-a-Checklist-Reduce-SOS-Errors/9984051872202771>
- "The influence of a vocalized checklist on detection of multiple abnormalities in chest radiography" (2016): <https://experts.arizona.edu/en/publications/the-influence-of-a-vocalized-checklist-on-detection-of-multiple-a/>
- SWR-Bench, arXiv 2509.01494 (FSE 2026): <https://arxiv.org/abs/2509.01494>
- Alexopoulos et al., arXiv 2603.18740: <https://arxiv.org/abs/2603.18740>
- Haroon et al., arXiv 2504.04372: <https://arxiv.org/abs/2504.04372>
