"""hkcost.py : per-PR cost_usd, model, fallback and finding counts of cp-hk-s1 review.json, and the 13-PR mean (the C bar, CLI $)."""
import glob, json, os, time
os.chdir(os.path.expanduser("~/rb-work/ReviewBench"))
tot=[]
for p in sorted(glob.glob(".try-agent-cp-hk-s1/out/*/review.json")):
    r=json.load(open(p)); k=p.split("/")[2]
    c=r.get("cost_usd") or 0; tot.append(c)
    print(f"{k[:50]:50} {c:6.2f} {r.get('review_model')} fb={bool(r.get('model_fallbacks'))} kept={len(r.get('findings',[]))} nits={len(r.get('nits',[]))} drop={len(r.get('dropped',[]))} {time.strftime('%m-%d %H:%M',time.localtime(os.path.getmtime(p)))}")
print(len(tot), round(sum(tot)/len(tot),3))
