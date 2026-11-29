"""bound_mutants.py [file:line ...] : for each bounded quantifier {m,n} on the given lines of crucible/*.py (all of
them if no argument), build the four one-step mutants {m,n-1} {m,n+1} {m+1,n} {m-1,n} (skipping invalid ones), run
the full test suite (unittest, as CONTRIBUTING and CI run it) once per mutant on a temp copy of the repo, and print
killed/total per quantifier and overall. A mutant whose run passes TIMEOUT seconds counts as killed (a hang is a fail).
A bound side is pinned at the bound and one past it only when both of its mutants are killed. $0, no model call.
Use `-k TEXT` to only mutate quantifiers whose line contains TEXT."""
import os, re, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
Q = re.compile(r"\{(\d+),(\d+)\}")
TIMEOUT = 300


def sites(targets):
    out = []
    for fn in sorted(os.listdir(os.path.join(ROOT, "crucible"))):
        if not fn.endswith(".py"):
            continue
        for i, line in enumerate(open(os.path.join(ROOT, "crucible", fn)), 1):
            for m in Q.finditer(line):
                key = f"{fn}:{i}"
                if not targets or key in targets:
                    out.append((fn, i, m.start(), int(m.group(1)), int(m.group(2)), m.group(0)))
    return out


def mutants(lo, hi):
    for name, a, b in (("hi-1", lo, hi - 1), ("hi+1", lo, hi + 1), ("lo+1", lo + 1, hi), ("lo-1", lo - 1, hi)):
        if 0 <= a <= b:
            yield name, f"{{{a},{b}}}"


def main(argv):
    flt = None
    if "-k" in argv:
        j = argv.index("-k"); flt = argv[j + 1]; argv = argv[:j] + argv[j + 2:]
    todo = sites(set(argv))
    tmp = tempfile.mkdtemp(prefix="bm_")
    try:
        work = os.path.join(tmp, "repo")
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(".git", "__pycache__"))

        def run():
            try:
                return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-f"], cwd=work,
                                      capture_output=True, timeout=TIMEOUT).returncode
            except subprocess.TimeoutExpired:
                return "timeout"
        if run() != 0:
            sys.exit("baseline copy fails its tests (or passes TIMEOUT)")
        killed = total = 0
        for fn, ln, col, lo, hi, txt in todo:
            path = os.path.join(work, "crucible", fn)
            orig = open(path).read()
            lines = orig.split("\n")
            if flt and flt not in lines[ln - 1]:
                continue
            res = []
            for name, rep in mutants(lo, hi):
                lines2 = list(lines)
                lines2[ln - 1] = lines[ln - 1][:col] + rep + lines[ln - 1][col + len(txt):]
                open(path, "w").write("\n".join(lines2))
                rc = run()
                res.append(f"{name} {'SURVIVES' if rc == 0 else 'killed (timeout)' if rc == 'timeout' else 'killed'}")
                killed += rc != 0; total += 1
                open(path, "w").write(orig)
            print(f"{fn}:{ln} {txt}: " + ", ".join(res), flush=True)
        print(f"killed {killed} of {total}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main(sys.argv[1:])
