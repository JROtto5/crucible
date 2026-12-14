import json,os,re
os.chdir(os.path.expanduser("~/rb-work/ReviewBench"))
pat={"Gibbs-Morris_mississippi_471-fdc4ff8d":r"gateway|ISagaRecoveryService|registration|register",
"Nixbug_entebus-web-executive_120-630b29d5":r"ownerName|companySchema|schema",
"dotnet_android_11084-ac02d09a":r"TrimmerRootDescriptor|root descriptor|LlvmIr",
"dougborg_katana-openapi-client_309-dfc5d17b":r"cache|sync",
"swarmbase_swarmbase_161-46963834":r"snapshot|handler",
"CommunityToolkit_Maui_3181-1e8d2e2f":r"seekable|bytesRemaining|length"}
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
