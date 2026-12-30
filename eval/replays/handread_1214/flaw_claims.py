"""flaw_claims.py T|L : hand-read helper for the cp-hk-s1 partial read (eval/NOTES 2026-12-14). Run on the build host.
Prints every kept finding, nit and dropped finding in cp-hk-s1's stored review.json whose JSON matches a keyword regex
for one flaw of eval/replays/data/flaws_train.tsv, so each hit can be read by hand against the flaw (the judge decides;
this is not a bar). T = the six T flaws on the 8 PRs the judge did not reach; L = r8train-credited flaws.
The keywords are nouns from each flaw's text. TRAIN keys only (no sealed key)."""
import json
import os
import re
import sys

os.chdir(os.path.expanduser("~/rb-work/ReviewBench"))
T={"Gibbs-Morris_mississippi_471-fdc4ff8d":r"ManualOnly|manual",
"NestDevLab_nestjs-yalc_123-3ce6ba57":r"guid|primary key",
"Nixbug_entebus-web-executive_120-630b29d5":r"apiId|COMP-|dashboard",
"dotnet_android_11084-ac02d09a":r"designer",
"edercnj_ia-dev-environment_198-76a99258":r"golden|GoldenFile|fixture",
"obot-platform_obot_6351-343e5688":r"CreateCredential|credential"}
L={"Gibbs-Morris_mississippi_471-fdc4ff8d":r"gateway|ISagaRecoveryService|registration|register",
"Nixbug_entebus-web-executive_120-630b29d5":r"ownerName|companySchema|schema",
"dotnet_android_11084-ac02d09a":r"TrimmerRootDescriptor|root descriptor|LlvmIr",
"dougborg_katana-openapi-client_309-dfc5d17b":r"cache|sync",
"swarmbase_swarmbase_161-46963834":r"snapshot|handler",
"CommunityToolkit_Maui_3181-1e8d2e2f":r"seekable|bytesRemaining|length"}
pat = {"T": T, "L": L}[sys.argv[1]]
for k,p in pat.items():
    r=json.load(open(f".try-agent-cp-hk-s1/out/{k}/review.json"))
    print("=====",k)
    for bucket in ("findings","nits","dropped"):
        for f in r.get(bucket) or []:
            t=json.dumps(f)
            if re.search(p,t,re.I):
                ver=(f.get("verification") or {})
                print(f" [{bucket}] {f.get('severity')} {f.get('file')}:{f.get('line')} :: {f.get('title') or ''}")
                print("    ", (f.get("problem") or f.get("body") or f.get("message") or "")[:400].replace("\n"," "))
                if bucket=="dropped": print("    VER:", str(ver.get("evidence") or ver)[:300])
