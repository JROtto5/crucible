"""prior.py : do earlier runs (cp-s1, fb-s1, cp-op-s1) hold a claim at the cp-hk-s1 hand-read T flaws? Prints, per run
and PR, findings/nits/dropped/nits_dropped whose title + problem match the flaw regex (eval/NOTES 2026-12-14). The build host, TRAIN only.
`prior.py --raw` instead walks every string field of each review.json except tool_trace (the whole record, not only the four
lists) and prints the path and context of each match of the same regex."""
import json, os, re, sys
os.chdir(os.path.expanduser("~/rb-work/ReviewBench"))
pat={"dotnet_android_11084-ac02d09a":r"designer[^.]{0,80}(cannot|can't|not) (be )?resolv|silently|unresolved",  # deliberately loose: the top-level | lets "silently"/"unresolved" match anywhere; every hit is read by hand (a superset, so no claim is missed)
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


def walk(o, path):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk(v, f"{path}[{i}]")
    elif isinstance(o, str):
        yield path, o


if "--raw" in sys.argv:
    print("## --raw: every non-trace string field")
    for run in ("cp-s1", "fb-s1", "cp-op-s1"):
        for k, p in pat.items():
            r = json.load(open(f".try-agent-{run}/out/{k}/review.json"))
            r.pop("tool_trace", None)
            for path, s in walk(r, run):
                m = re.search(p, s, re.I)
                if m:
                    print(f"{k[:22]} {path}\n    {s[max(0, m.start() - 120):m.end() + 100]!r}")
