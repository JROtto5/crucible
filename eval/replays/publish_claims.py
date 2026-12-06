"""publish_claims.py [store] : the CRUCIBLE_RELEASE_NOTE baseline (eval/NOTES 2026-12-05, rule fixed before the count).

Every finding kept (`findings`) or refuted (`dropped`) in every review.json under the local store (default ~/.crucible),
deduped by (repo, id) to its last round by `finished`. A claim is a cue hit when title + problem + wrong_if matches CUE.
Each hit was then read by hand, and the ones whose claimed consequence is what a release, publish or install delivers to
users are listed in R (repo, id) with the reason for the verifier's outcome. This prints the hit count, the R rows with
their outcome, the refuted share with a Wilson 95% interval, the last-14-days subset, and how many R rows the knob's
two-cue rule (review.RELEASE_CUE and RELEASE_ARTIFACT_CUE) fires on. Read-only, $0."""
import glob, json, math, os, re, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from crucible.review import RELEASE_ARTIFACT_CUE, RELEASE_CUE  # noqa: E402

CUE = re.compile(r"\bpublish\w*|\bship(s|ped|ping)?\b|\binstall(s|ed|ing|ation)?\b|\bpypi\b|\bnpm (package|registry)\b", re.I)
SINCE = "2026-11-21"
# Hand labels (12-05): the 7 of the cue hits whose consequence is what a release/publish/install delivers. Why each ended as it did.
R = {
    ("gkjohnson__three-mesh-bvh", "CR-8183ab0e"): "kept: the export is reachable through package.json's ./webgpu entry",
    ("lutris__lutris", "CR-3e1d6ef0"): "refuted: not caused by HEAD (the earlier regeneration commit did it)",
    ("tox-dev__tox", "CR-df22d733"): "refuted BY THE RELEASE PATH: release prep renames named fragments before towncrier build (docs/development.rst, found unaided)",
    ("dev__upstream-card", "CR-b49e8966"): "refuted: the file has no entry-point guard at all",
    ("dev__upstream-card", "CR-b210a24a"): "refuted: the file has no entry-point guard at all",
    ("Open-Wine-Components__umu-launcher", "CR-a4fad30c"): "refuted: wrong citation, the pin predates the change",
    ("JROtto5__crucible", "CR-07360916"): "refuted: the change itself already removed the table form",
}


def wilson(k, n, z=1.96):
    if not n:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(100 * (c - h), 1), round(100 * (c + h), 1))


def text(f, keys=("title", "problem", "wrong_if")):
    return " ".join(str(f.get(k) or "") for k in keys)


def main(store):
    best = {}
    for p in glob.glob(os.path.join(store, "**", "review.json"), recursive=True):
        try:
            with open(p) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        for k in ("findings", "dropped"):
            for f in d.get(k) or []:
                key = (d.get("repo"), f.get("id"))
                fin = d.get("finished") or ""
                if key not in best or fin > best[key][0]:
                    best[key] = (fin, d.get("started") or "", k, f)
    hits = {key: v for key, v in best.items() if CUE.search(text(v[3]))}
    print(f"{len(best)} deduped claims, {len(hits)} cue hits, {len(R)} hand-labelled R")
    missing = [key for key in R if key not in hits]
    if missing:
        print(f"R rows not found in this store: {missing}")
    def two(f):  # release_note's trigger, same fields in the same order (it can't be called: it needs the knob and a checkout)
        t = text(f, ("title", "wrong_if", "problem"))
        return bool(RELEASE_CUE.search(t) and RELEASE_ARTIFACT_CUE.search(t))

    rows = [(key, hits[key]) for key in R if key in hits]
    for key, (_, st, k, f) in rows:
        print(f"  {st[:10]} {k:8} {str(f.get('severity')):9} two-cue={two(f)!s:5} {key[0]} {f.get('title', '')[:70]}\n      {R[key]}")
    for label, sel in (("all dates", rows), (f"since {SINCE}", [r for r in rows if r[1][1][:10] >= SINCE])):
        n = len(sel)
        k = sum(1 for _, v in sel if v[2] == "dropped")
        print(f"{label}: refuted {k}/{n}, Wilson 95% {wilson(k, n)}")
    print(f"two-cue rule fires on {sum(two(v[3]) for _, v in rows)} of {len(rows)} R rows, "
          f"{sum(two(v[3]) for key, v in hits.items() if key not in R)} of {len(hits) - len(rows)} other cue hits")
    print("every cue hit (R = hand-labelled release consequence; other = the word is incidental):")
    for key, (_, st, k, f) in sorted(hits.items(), key=lambda kv: (kv[0][0] or "", kv[1][1])):
        print(f"  {'R    ' if key in R else 'other'} {k:8} {key[0]} {key[1]} {f.get('title', '')[:80]}")

if __name__ == "__main__":
    main(os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/.crucible"))
