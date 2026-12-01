"""trace_files.py [review.json ...] : which checkout files one review's tool calls looked at ($0, no model call).

review.json's `tool_trace` (38a36d4) keeps each tool call as {tool, arg[, lines|path]}. Read/Grep/Glob name their path
directly, but most looking happens in Bash (`sed -n`, `cat`, `grep -rn`, `rg`, `git show REV:path`): 285 Bash calls vs
91 Read+Grep+Glob over the first 6 traced reviews (exchange/2026-12-01-crucible-trace-template.md). So a "was the
evidence file opened?" join (eval/NOTES 2026-11-30, "never looked" vs "looked and dismissed") has to read shell
commands too. `looked_at(call)` does that, best effort:

- `how` is "read" (contents shown: cat/head/tail/sed/awk/nl/wc/less/bat, Read, git show REV:path, git diff/log/show
  -- path), "grep" (searched: grep/egrep/fgrep/rg/ag/git grep, Grep; the pattern is kept) or "list" (ls/find/tree,
  Glob). Anything else (python, node, test runners, gh) reports nothing: a script's own file reads are not visible.
- Paths are relative to the checkout as the trace keeps them. `cd`/`git -C` inside one command are followed; a path
  under a directory outside the checkout (`/tmp`, `~`, `.../x`, `..` past the root) is dropped, not guessed at.
- An arg cut at the trace's TRACE_ARG_CHARS (200) may end in half a token: the last token is then dropped.
- A heredoc body (`<<'EOF'`) is a script, not a path list: the command is read up to the `<<` only.

Not wired into review.py; analysis only. With file arguments it prints, per review.json, each traced call's files."""
import fnmatch, json, posixpath, re, shlex, sys

ARG_CAP = 200                       # crucible.util.TRACE_ARG_CHARS when this was written
READERS = {"cat", "head", "tail", "sed", "awk", "nl", "wc", "less", "more", "bat", "cut", "sort", "uniq", "xxd", "od"}
GREPS = {"grep", "egrep", "fgrep", "rg", "ag"}
LISTERS = {"ls", "find", "tree"}
SEPS = {"&&", "||", ";", "|", "&", "\n", "(", ")", "|&", ";;"}
# options that take a value as the next token, per command family
VALUE_OPTS = {
    "head": {"-n", "-c"}, "tail": {"-n", "-c"}, "cut": {"-d", "-f", "-c", "-b"}, "sort": {"-k", "-t"},
    "sed": {"-e", "-f"}, "awk": {"-F", "-v", "-f"}, "wc": set(), "nl": {"-b", "-w", "-s"},
    "grep": {"-e", "-f", "-A", "-B", "-C", "-m", "--include", "--exclude", "--exclude-dir"},
    "rg": {"-e", "-f", "-A", "-B", "-C", "-m", "-g", "--glob", "-t", "--type", "-T", "--type-not", "-M", "-j", "--max-count"},
    "ag": {"-A", "-B", "-C", "-m", "-G", "--ignore"},
    "ls": {"-I", "--ignore"}, "tree": {"-L", "-I", "-P"},
}
VALUE_OPTS["egrep"] = VALUE_OPTS["fgrep"] = VALUE_OPTS["grep"]
REDIRECT = re.compile(r"(?:(?<=\s)|^)\d?(?:>>|>|<)&?\s*(?:&\d|[^\s|;&()]+)")
SED_LINES = re.compile(r"^\s*(\d+)\s*(?:,\s*(\d+|\$))?\s*p\s*$")


def _tokens(cmd):
    """A shell command -> tokens, separators kept as their own tokens. Falls back to a plain split when the quoting is
    unbalanced (a command cut by the trace's arg cap)."""
    cut = cmd.find("<<")
    if cut >= 0:
        cmd = cmd[:cut]
    cmd = REDIRECT.sub(" ", cmd)
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()")
    lex.whitespace = " \t\r"          # newlines separate commands, so keep them as tokens
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return [t for t in lex]
    except ValueError:
        return re.findall(r"&&|\|\||[;&|()\n]|[^\s;&|()]+", cmd.replace("'", " ").replace('"', " "))


def _resolve(path, cwd):
    """A path as typed, under the shell's current dir -> a checkout-relative path, or None when outside it."""
    if cwd is None or not path or path.startswith(("/", "~", "...", "$")) or path == "-":
        return None
    full = posixpath.normpath(posixpath.join(cwd, path))
    if full == ".." or full.startswith("../"):
        return None
    return full


def _cd(target, cwd):
    if cwd is None:
        return None
    if target in (".", "./"):
        return cwd
    return _resolve(target, cwd)


def _operands(cmd, args):
    """Non-option arguments of one command, with value-taking options' values skipped. `--` ends options."""
    vals, out, i, ended = VALUE_OPTS.get(cmd, set()), [], 0, False
    explicit = []                                       # values of -e (grep/rg patterns, sed scripts)
    while i < len(args):
        a = args[i]
        if ended or not a.startswith("-") or a == "-":
            out.append(a)
        elif a == "--":
            ended = True
        elif a in vals:
            if a in ("-e", "-f") and i + 1 < len(args):
                explicit.append(args[i + 1])
            i += 1
        elif "=" not in a and not a.startswith("--") and len(a) > 2 and a[:2] in vals:   # -n20, -A3
            pass
        i += 1
    return out, explicit


def _sed_lines(script):
    m = SED_LINES.match(script or "")
    if not m:
        return None
    return f"{m.group(1)}-{m.group(2)}" if m.group(2) else m.group(1)


def _segment(seg, cwd, piped):
    """One simple command -> (hits, new cwd). `piped` means stdin is a pipe (no file args = reading the pipe)."""
    hits = []
    while seg and re.match(r"^[A-Za-z_]\w*=", seg[0]):          # FOO=1 cmd
        seg = seg[1:]
    while seg and seg[0] in ("timeout", "time", "env", "nice", "command", "sudo", "xargs"):
        seg = seg[1:]
        while seg and (seg[0].startswith("-") or re.match(r"^\d+[smh]?$", seg[0])):
            seg = seg[1:]
    if not seg:
        return hits, cwd
    cmd, args = posixpath.basename(seg[0]), seg[1:]
    if cmd == "cd":
        return hits, _cd(args[0] if args else "~", cwd)
    if cmd == "pushd" and args:
        return hits, _cd(args[0], cwd)
    if cmd == "git":
        here = cwd
        while args and args[0].startswith("-"):
            if args[0] == "-C" and len(args) > 1:
                here = _cd(args[1], here)
                args = args[2:]
            elif args[0] in ("-c",) and len(args) > 1:
                args = args[2:]
            else:
                args = args[1:]
        if not args:
            return hits, cwd
        sub, rest = args[0], args[1:]
        if sub == "grep":
            hits += _grep("grep", rest, here, piped=False, git=True)
        elif sub in ("show", "diff", "log", "blame", "cat-file"):
            if "--" in rest:
                for p in rest[rest.index("--") + 1:]:
                    r = _resolve(p, here)
                    if r:
                        hits.append({"path": r, "how": "read"})
            for a in rest:
                if ":" in a and not a.startswith("-") and sub in ("show", "cat-file"):
                    r = _resolve(a.split(":", 1)[1], here)
                    if r:
                        hits.append({"path": r, "how": "read"})
            if sub == "blame":
                ops, _ = _operands("blame", [a for a in rest if a != "--"])
                for p in ops[-1:]:
                    r = _resolve(p, here)
                    if r and {"path": r, "how": "read"} not in hits:
                        hits.append({"path": r, "how": "read"})
        elif sub == "ls-files":
            ops, _ = _operands("ls", rest)
            for p in ops or ["."]:
                r = _resolve(p, here)
                if r:
                    hits.append({"path": r, "how": "list"})
        return hits, cwd
    if cmd in GREPS:
        return _grep(cmd, args, cwd, piped), cwd
    if cmd in READERS:
        ops, explicit = _operands(cmd, args)
        lines = None
        if cmd in ("sed", "awk") and not explicit and not any(a == "-f" for a in args):
            script, ops = (ops[0] if ops else None), ops[1:]
            lines = _sed_lines(script) if cmd == "sed" else None
        elif cmd == "sed" and explicit:
            lines = _sed_lines(explicit[0])
        for p in ops:
            if re.fullmatch(r"[+-]?\d+", p) and cmd in ("head", "tail"):
                continue
            r = _resolve(p, cwd)
            if r:
                h = {"path": r, "how": "read"}
                if lines:
                    h["lines"] = lines
                hits.append(h)
        return hits, cwd
    if cmd in LISTERS:
        if cmd == "find":
            roots = []
            for a in args:
                if a.startswith(("-", "(", "!")):
                    break
                roots.append(a)
            ops = roots or ["."]
        else:
            ops, _ = _operands(cmd, args)
            ops = ops or ["."]
        for p in ops:
            r = _resolve(p, cwd)
            if r:
                hits.append({"path": r, "how": "list"})
        return hits, cwd
    return hits, cwd


def _grep(cmd, args, cwd, piped, git=False):
    family = "grep" if cmd in ("grep", "egrep", "fgrep") else cmd
    ops, explicit = _operands(family, args)
    if explicit:
        pattern, paths = explicit[0], ops
    else:
        pattern, paths = (ops[0] if ops else None), ops[1:]
    recursive = git or cmd in ("rg", "ag") or any(
        a.startswith("-") and not a.startswith("--") and ("r" in a or "R" in a) for a in args) or "--recursive" in args
    if not paths:
        if piped or not recursive:
            return []
        paths = ["."]
    out = []
    for p in paths:
        r = _resolve(p, cwd)
        if r:
            out.append({"path": r, "how": "grep", "pattern": pattern})
    return out


def looked_at(call):
    """One tool_trace call {tool, arg[, lines|path]} -> [{path, how[, lines|pattern]}], checkout-relative, deduped,
    in the order seen. how: read / grep / list."""
    tool, arg = (call or {}).get("tool"), str((call or {}).get("arg") or "")
    if tool == "Read":
        r = _resolve(arg, ".")
        return [dict({"path": r, "how": "read"}, **({"lines": call["lines"]} if call.get("lines") else {}))] if r else []
    if tool == "Grep":
        r = _resolve(call.get("path") or ".", ".")
        return [{"path": r, "how": "grep", "pattern": arg}] if r else []
    if tool == "Glob":
        r = _resolve(call.get("path") or ".", ".")
        return [{"path": r, "how": "list", "pattern": arg}] if r else []
    if tool != "Bash":
        return []
    tokens = _tokens(arg)
    if len(arg) >= ARG_CAP and tokens:                  # cut by the trace: the last token may be half a path
        tokens = tokens[:-1]
    out, cwd = [], "."
    for seg_start, seg in _segments_with_pipes(tokens):
        hits, cwd = _segment(seg, cwd, piped=seg_start == "|")
        for h in hits:
            if h not in out:
                out.append(h)
    return out


def _segments_with_pipes(tokens):
    """Like _split, but each segment comes with the separator before it, so a grep after `|` reads the pipe."""
    seg, before = [], None
    for t in tokens:
        if t in SEPS:
            if seg:
                yield before, seg
            seg, before = [], t
        elif t.strip():
            seg.append(t)
    if seg:
        yield before, seg


def covers(hit, path):
    """Did this hit look at `path` (checkout-relative)? A read or grep of a directory, or a glob, covers what is under
    it; a "list" covers names only, so it never counts as having seen a file's contents."""
    if hit["how"] == "list":
        return False
    p = hit["path"]
    if p == "." or p == path or path.startswith(p.rstrip("/") + "/"):
        return True
    return any(c in p for c in "*?[") and (fnmatch.fnmatch(path, p) or fnmatch.fnmatch(path, p + "/*"))


def files_looked(trace):
    """A whole tool_trace (list of model calls) -> {path: sorted hows}, over every kept call."""
    seen = {}
    for c in trace or []:
        for e in c.get("calls") or []:
            for h in looked_at(e):
                seen.setdefault(h["path"], set()).add(h["how"])
    return {p: sorted(v) for p, v in seen.items()}


def main(argv):
    for f in argv:
        d = json.load(open(f))
        print(f"== {f}")
        for c in d.get("tool_trace") or []:
            for e in c.get("calls") or []:
                hits = looked_at(e)
                print(f"  {e.get('tool'):5} {str(e.get('arg'))[:70]!r}")
                for h in hits:
                    print(f"        {h['how']:4} {h['path']}" + (f" [{h['lines']}]" if h.get("lines") else ""))


if __name__ == "__main__":
    main(sys.argv[1:])
