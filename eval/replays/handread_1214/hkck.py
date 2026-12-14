"""hkck.py : golden indices covered per PR in cp-hk-s1 judge checkpoint (5 of 13 judged), with the flaw hits.
want = golden indices of flaws_train.tsv rows on the two judged PRs that hold one: Maui #3 and AO #4/17 are T flaws,
Maui #22 is an L flaw (r8train credits it)."""
import json, os
os.chdir(os.path.expanduser("~/rb-work/ReviewBench"))
d=json.load(open("runs/cp-hk-s1/scoring/results.checkpoint.json"))["details"]
want={"CommunityToolkit_Maui_3181-1e8d2e2f":{3,22},"ComposioHQ_agent-orchestrator_1277-76652c7c":{4,17}}
for k,v in d.items():
    cov=set()
    for c in v["candidate_findings"]:
        cov|=set(c.get("covered_golden_indices") or [])
    print(k[:45], sorted(cov), "flaw hits:", sorted(cov & want.get(k,set())))
