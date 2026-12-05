"""pass_reads.py <run> [--key SUBSTR] : where a single-context first pass's tokens go (eval/NOTES 2026-12-05, cost split).
A $0 replay on a stored run's own files (review.json, pr/<key>/pr.json, repos/<checkout>), no model call.

cp-s1's single pass was $1.00 of $1.64/PR: output 36%, cache writes 46%, cache reads 18%. Within one agentic call each turn
resends everything before it, so the pass's cache writes are about its prompt + every tool result + its own earlier output
(thinking included), and its cache reads are those same pieces re-read once per later turn. This splits the writes into
those three parts, to tell an effort arm (cuts output, and the writes and reads it causes) from a reading arm (cuts tool
results) before either runs:
  - prompt: single_pass_prompt() rebuilt from the checkout (diff --unified=5 base..HEAD, single_chunk, pr.json's title and
    body, commit log). No project rules, memory or facts (not stored), so it is a floor.
  - tool results: each traced call of the review pass re-run against `git archive HEAD` (GIT_DIR = the run's checkout):
    Read by path and lines (Claude Code's numbered format, 2000 lines by default), Grep/Glob as file lists, Bash only when
    every command is on a positive list (cat, grep, head, tail, wc, ls, nl, echo; sort and uniq only as pipe filters
    with plain flags; sed only as `-n` with line-number print
    scripts; find only with FIND_OK's tests; git diff/show/log/grep/ls-files/blame, with a revision for diff/log and
    none of GIT_BAD's output or driver flags; cd into the tree). Glob patterns are expanded by Python's glob, never a shell, capped at 30,000 chars as the Bash tool caps it.
    Anything else (Write, WebFetch, node, curl, a path outside the tree, redirection, $(...)) is counted as unmeasured.
    The trace keeps 200 chars of each command (util.TRACE_ARG_CHARS), so a cut command is re-run as cut: a floor too.
  - output: tokens_by_kind.review.output (measured).
Each measured result is put in a class: `rediff` (a git diff of files whose diff was already inline in the prompt),
`changed` (reading a file the change touches), `other` (reading any other file), `search` (Grep, Glob, grep -r, find,
ls), and the residual is cache_creation - prompt - results - output, in tokens at CHARS_PER_TOKEN (an estimate; Claude
Code's own system prompt and tool list sit in it). Read it as a split, not as a bill. TRAIN only: refuses sealed keys."""
import glob, io, json, os, re, shlex, subprocess, sys, tarfile, tempfile

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
CHARS_PER_TOKEN = 3.5
BASH_CAP, READ_LINES, READ_LINE_CHARS = 30000, 2000, 2000
SAFE = {"cat", "sed", "grep", "head", "tail", "wc", "ls", "nl", "find", "git", "cd", "true", "echo", "sort", "uniq"}
GIT_SAFE = {"diff", "show", "log", "grep", "ls-files", "blame", "ls-tree", "cat-file", "rev-parse"}
GIT_BAD = ("--output", "-O", "--open-files-in-pager", "--ext-diff", "--textconv", "-c", "--exec", "--config-env",
           "--git-dir", "--work-tree", "--upload-pack")
FIND_OK = {"-name", "-iname", "-path", "-ipath", "-type", "-maxdepth", "-mindepth", "-not", "!", "(", ")", "-o", "-or",
           "-a", "-and", "-print", "-size", "-newer", "-prune", "-regex", "-iregex", "-empty"}
SED_SCRIPT_RX = re.compile(r"^\d+(,\d+)?p(;\s*\d+(,\d+)?p)*;?$")
SEARCH = {"grep", "find", "ls"}
# git diff/show flags that print no patch text unless -p asks (matched on the name before `=`; --stat* and
# --dirstat* by prefix too, for --stat-width and --dirstat-by-file)
NO_PATCH = {"--stat", "--shortstat", "--numstat", "--name-only", "--name-status", "--summary", "-s", "--no-patch",
            "--dirstat", "--quiet", "--exit-code", "--raw", "--compact-summary", "--check", "--cumulative"}
# sort and uniq as pipe filters, with only these flags: sort -o/--output/--compress-program/-T and uniq's second file
# argument write or run, and a bare one would read the replay's own stdin.
PIPE_FLAG_RX = {"sort": re.compile(r"-[nrufbhVdgiM]+|-k\d[\d.,a-zA-Z]*|-t."), "uniq": re.compile(r"-[cdiu]+")}
REV_RX = re.compile(r"^(?:[0-9a-f]{7,40}|HEAD)(?:[.^~][\w.^~]*)?$")


def split_segments(cmd):
    """A shell command -> its top-level segments, split on ; && || and newlines outside quotes (pipes stay inside)."""
    out, cur, q, i = [], "", None, 0
    while i < len(cmd):
        c = cmd[i]
        if q:
            cur += c
            if c == q:
                q = None
            elif c == "\\" and q == '"' and i + 1 < len(cmd):
                cur += cmd[i + 1]; i += 1
        elif c in "'\"":
            q, cur = c, cur + c
        elif c == "\\" and i + 1 < len(cmd):
            cur += c + cmd[i + 1]; i += 1
        elif c in ";\n" or cmd[i:i + 2] in ("&&", "||"):
            out.append(cur); cur = ""
            i += 1 if c in ";\n" else 2
            continue
        else:
            cur += c
        i += 1
    out.append(cur)
    return [s.strip() for s in out if s.strip()]


def safe_segment(seg):
    """-> (ok, words of each piped command) for one segment: every command read-only (SAFE, GIT_SAFE with a revision for
    diff/log), no redirection but 2>/dev/null, no command substitution, no absolute path or `..` outside /dev/null."""
    if "$(" in seg or "`" in seg or "<(" in seg:
        return False, []
    s = seg.replace("2>/dev/null", "").replace("2>&1", "")
    if ">" in s or "<" in s or "&" in s:               # a lone & backgrounds one command and runs the next
        return False, []
    try:
        pipes = [shlex.split(p) for p in _split_pipes(s)]
    except ValueError:
        return False, []
    for pos, w in enumerate(pipes):
        if not w or w[0] not in SAFE:
            return False, []
        if any((a.startswith("/") and a != "/dev/null") or a == ".." or a.startswith("../") or "/../" in a for a in w[1:]):
            return False, []
        if w[0] in ("sort", "uniq") and (pos == 0 or not all(PIPE_FLAG_RX[w[0]].fullmatch(a) for a in w[1:])):
            return False, []                           # pipe filters only: no file argument (uniq writes its second)
        if w[0] == "sed" and not _sed_print_only(w[1:]):
            return False, []
        if w[0] == "find" and any(a.startswith("-") and a not in FIND_OK for a in w[1:]):
            return False, []
        if w[0] == "git":
            args = [a for a in w[1:] if a not in ("-C", ".")]
            sub = next((a for a in args if not a.startswith("-")), "")
            if sub not in GIT_SAFE or any(a.startswith(GIT_BAD) for a in w[1:]):
                return False, []
            if sub in ("diff", "log") and not any(REV_RX.match(a.split("..")[0] or "x") for a in args[args.index(sub) + 1:]):
                return False, []                       # a worktree-vs-index diff would read the run's index, not the PR
    return True, pipes


def _sed_print_only(args):
    """sed's arguments are exactly `-n`, one line-number print script (`12,40p`, `1,5p;9p`) and plain file names: GNU
    sed's e and w commands run and write, so anything else is refused."""
    return (len(args) >= 2 and args[0] == "-n" and SED_SCRIPT_RX.match(args[1]) is not None
            and all(re.fullmatch(r"[\w./@+-]+", f) and not f.startswith("-") for f in args[2:]))


def _split_pipes(s):
    """Split one segment on | outside quotes."""
    out, cur, q = [], "", None
    for c in s:
        if q:
            cur += c
            q = None if c == q else q
        elif c in "'\"":
            q, cur = c, cur + c
        elif c == "|":
            out.append(cur); cur = ""
        else:
            cur += c
    out.append(cur)
    return out


def classify(pipes, changed, inline):
    """The class of one safe segment's output: rediff / changed / other / search / none (cd, echo, true)."""
    w = pipes[0]
    if w[0] == "git":
        sub = next((a for a in w[1:] if not a.startswith("-") and a not in (".",)), "")
        asked = "-p" in w or "--patch" in w or "-u" in w
        quiet = any(a.split("=")[0] in NO_PATCH or a.startswith(("--stat", "--dirstat")) for a in w)
        patch = (sub == "log" and asked) or (sub in ("diff", "show") and (asked or not quiet)
                                              and not (sub == "show" and any(":" in a for a in w)))
        if patch:                                      # a diff, a commit's patch, or a log with patches
            return "rediff" if inline else "diff"
        if sub in ("grep", "ls-files", "ls-tree", "log"):
            return "search"
        return "changed" if any(a in changed for a in w) else "other"
    if w[0] in ("cd", "echo", "true"):
        return "none"
    if w[0] in SEARCH and (w[0] != "grep" or any(a.startswith("-") and "r" in a.lstrip("-") and len(a) < 6 for a in w[1:])
                           or len([a for a in w[1:] if not a.startswith("-")]) < 2):
        return "search"
    files = [a for a in w[1:] if not a.startswith("-")]
    return "changed" if any(_norm(f) in changed for f in files) else "other"


def _norm(p):
    return os.path.normpath(p) if p else p


def read_chars(text, lines=None):
    """Claude Code's Read output size for a file's text: numbered lines (`<n>\\t`), a window of `start+count` lines or
    the first READ_LINES, each line cut at READ_LINE_CHARS."""
    rows = text.split("\n")
    start, count = 1, READ_LINES
    if lines:
        a, _, b = lines.partition("+")
        start, count = int(a or 1), int(b) if b else READ_LINES
    rows = rows[start - 1:start - 1 + count]
    return sum(len(r[:READ_LINE_CHARS]) + len(str(start + i)) + 2 for i, r in enumerate(rows))


def run_segment(seg, cwd, env):
    """Run one vetted segment in the archive; -> output chars (stdout+stderr, capped like the Bash tool)."""
    try:
        p = subprocess.run(["bash", "-c", seg], cwd=cwd, env=env, capture_output=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None
    return min(len(p.stdout) + len(p.stderr), BASH_CAP)


def measure_call(c, root, env, changed, inline):
    """One tool_trace call -> [(class, chars or None)]; None = unmeasured."""
    t, arg = c["tool"], c.get("arg", "")
    if t == "Read":
        f = os.path.join(root, arg)
        if not os.path.isfile(f) or not os.path.realpath(f).startswith(os.path.realpath(root) + os.sep):
            return [("unmeasured", None)]
        text = open(f, encoding="utf-8", errors="replace").read()
        return [("changed" if _norm(arg) in changed else "other", read_chars(text, c.get("lines")))]
    if t in ("Grep", "Glob"):
        path = c.get("path") or "."
        if path.startswith(".../"):
            return [("unmeasured", None)]
        if ".." in arg.split("/") or arg.startswith("/") or ".." in path.split("/") or path.startswith("/"):
            return [("unmeasured", None)]
        if t == "Glob":                                # expanded in Python: the pattern never reaches a shell
            hits = glob.glob(arg, root_dir=os.path.join(root, path), recursive=True)
            return [("search", sum(len(h) + 1 for h in hits))]
        try:
            p = subprocess.run(["grep", "-rlE", "--", arg, path], cwd=root, env=env, capture_output=True, timeout=20,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return [("search", None)]
        return [("search", len(p.stdout))]
    if t != "Bash":
        return [("unmeasured", None)]
    out, cwd = [], root
    for seg in split_segments(arg):
        ok, pipes = safe_segment(seg)
        if not ok:
            out.append(("unmeasured", None))
            continue
        if pipes[0][0] == "cd" and len(pipes) == 1:
            nxt = os.path.realpath(os.path.join(cwd, pipes[0][1] if len(pipes[0]) > 1 else "."))
            if nxt == os.path.realpath(root) or nxt.startswith(os.path.realpath(root) + os.sep):
                cwd = nxt
            continue
        rel = os.path.relpath(cwd, root)
        changed_here = {os.path.relpath(p, rel) if rel != "." else p for p in changed}
        out.append((classify(pipes, changed_here, inline), run_segment(seg, cwd, env)))
    return out or [("none", 0)]


def git(repo, *a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout


def prompt_chars(repo, rev, pr):
    """single_pass_prompt's length for this PR (no rules, memory or facts), and whether the diff went inline."""
    from crucible import diff as diff_mod
    from crucible.review import single_chunk, single_pass_prompt
    base, sha = rev
    files = diff_mod.parse(git(repo, "diff", "--unified=5", "--no-color", f"{base}..{sha}"))
    chunks, _ = single_chunk(files, base, sha)
    if not chunks:                                     # nothing but binary files: no diff text went in
        chunks = [{"text": ""}]
    draft = f"# {pr.get('title') or ''}\n\n{pr.get('body') or ''}"
    clog = git(repo, "log", "--format=%h %s", f"{base}..{sha}")
    p = single_pass_prompt(pr.get("repo", "x"), sha, base, chunks[0], "", "", "", clog, [f["path"] for f in files], draft, True)
    return len(p), not chunks[0].get("indexed"), {f["path"] for f in files}


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    run, key = args[0], (args[args.index("--key") + 1] if "--key" in args else "")
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    ta = f"{B}/.try-agent-{run}"
    keys = sorted(k for k in os.listdir(f"{ta}/out") if key in k and os.path.isfile(f"{ta}/out/{k}/review.json"))
    if any(k in sealed for k in keys):
        sys.exit(f"refused: sealed key in {run}")
    cols = ("prompt", "rediff", "diff", "changed", "other", "search", "unmeasured_calls", "cut_args", "output", "residual")
    tot = dict.fromkeys(cols, 0.0)
    print(f"{'pr':34} {'calls':>5} {'inl':>3} " + " ".join(f"{c[:9]:>9}" for c in cols) + "   (k tokens; cache_creation)")
    for k in keys:
        rev = json.load(open(f"{ta}/out/{k}/review.json"))
        pr = json.load(open(f"{ta}/pr/{k}/pr.json"))
        repo = f"{ta}/repos/{k.rsplit('_', 1)[0]}"
        tk = (rev.get("tokens_by_kind") or {}).get("review") or {}
        calls = [c for e in rev.get("tool_trace") or [] if e["kind"] == "review" for c in e["calls"]]
        pchars, inline, changed = prompt_chars(repo, (rev["base"], rev["sha"]), pr)
        row = dict.fromkeys(cols, 0.0)
        with tempfile.TemporaryDirectory() as root:
            data = subprocess.run(["git", "-C", repo, "archive", rev["sha"]], capture_output=True, check=True).stdout
            tarfile.open(fileobj=io.BytesIO(data)).extractall(root, filter="data")
            env = {"PATH": "/usr/bin:/bin", "HOME": root, "GIT_DIR": os.path.join(repo, ".git"), "GIT_WORK_TREE": root,
                   "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat",
                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
            for c in calls:
                row["cut_args"] += len(c.get("arg", "")) >= 200
                for cls, n in measure_call(c, root, env, changed, inline):
                    if n is None:
                        row["unmeasured_calls"] += 1
                    elif cls in row:
                        row[cls] += n / CHARS_PER_TOKEN / 1000
        row["prompt"] = pchars / CHARS_PER_TOKEN / 1000
        row["output"] = tk.get("output", 0) / 1000
        row["residual"] = tk.get("cache_creation", 0) / 1000 - sum(row[c] for c in ("prompt", "rediff", "diff", "changed",
                                                                                   "other", "search", "output"))
        for c in cols:
            tot[c] += row[c]
        print(f"{k[:34]:34} {len(calls):5} {'y' if inline else 'n':>3} " + " ".join(
            f"{row[c]:9.1f}" if c not in ("unmeasured_calls", "cut_args") else f"{int(row[c]):9}" for c in cols)
            + f"   {tk.get('cache_creation', 0) / 1000:.0f}")
    n = len(keys) or 1
    print(f"{'mean':34} {'':5} {'':>3} " + " ".join(f"{tot[c] / n:9.1f}" for c in cols))


if __name__ == "__main__":
    main()
