"""prior.py : do earlier runs (cp-s1, fb-s1, cp-op-s1) hold a claim at the cp-hk-s1 hand-read T flaws? Prints, per run
and PR, findings/nits/dropped/nits_dropped whose title + problem match the flaw regex (eval/NOTES 2026-12-14). The build host, TRAIN only."""
import json, os, re
os.chdir(os.path.expanduser("~/rb-work/ReviewBench"))
pat={"dotnet_android_11084-ac02d09a":r"designer[^.]{0,80}(cannot|can't|not) (be )?resolv|silently|unresolved",
"Gibbs-Morris_mississippi_471-fdc4ff8d":r"ManualOnly",
"NestDevLab_nestjs-yalc_123-3ce6ba57":r"guid",
"edercnj_ia-dev-environment_198-76a99258":r"golden"}
for run in ("cp-s1","fb-s1","cp-op-s1","cp-hk-s1"):
    for k,p in pat.items():
        f=f".try-agent-{run}/out/{k}/review.json"
        if not os.path.exists(f): print(run,k[:20],"NO REVIEW"); continue
        r=json.load(open(f)); hits=[]
        for b in ("findings","nits","dropped","nits_dropped"):
            for x in r.get(b) or []:
                t=(x.get("title") or "")+" "+(x.get("problem") or x.get("body") or x.get("message") or "")
                if re.search(p,t,re.I): hits.append(f"{b}:{x.get('severity')}:{(x.get('title') or '')[:90]}")
        print(f"{run:9} {k[:22]:22} {len(hits)}", *hits[:4], sep="\n   " if hits else " ")
