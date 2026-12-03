"""trace_files.py [review.json ...] : which checkout files one review's tool calls looked at ($0, no model call).

review.json's `tool_trace` (38a36d4) keeps each tool call as {tool, arg[, lines|path]}. Read/Grep/Glob name their path
directly, but most looking happens in Bash (`sed -n`, `cat`, `grep -rn`, `rg`, `git show REV:path`): 285 Bash calls vs
91 Read+Grep+Glob over the first 6 traced reviews (exchange/2026-12-01-crucible-trace-template.md). So a "was the
evidence file opened?" join (eval/NOTES 2026-11-30, "never looked" vs "looked and dismissed") has to read shell
commands too. `looked_at(call)` does that, best effort:

- `how` is "read" (contents shown: cat/head/tail/sed/awk/nl/wc/less/bat, `< file`, Read, `git show REV:path`,
  `git cat-file`, `git blame`), "grep" (searched: grep/egrep/fgrep/rg/ag/git grep, Grep; the pattern is kept),
  "probe" (`git diff`/`git log`/`git show REV -- path`: changes or history of the path, not its contents; an evidence
  file the PR doesn't touch shows nothing there) or "list" (ls/find/tree/git ls-files, Glob). Anything else (python,
  node, test runners, gh) reports nothing: a script's own file reads are not visible.
- `lines`, when known, is "A-B", "A-$" or "A": Read's offset/limit and `sed -n A,Bp` both map to it.
- Paths are relative to the checkout as the trace keeps them. `cd`/`pushd`/`git -C` are followed, and a `cd` inside
  `( ... )` ends with the group. A path under a directory outside the checkout (`/tmp`, `~`, `.../x`, `..` past the
  root) is dropped, not guessed at. `REV:path` is from the repository root unless it starts with `./` or `../`.
- The command is split by a small quote-aware lexer: newlines, `;`, `&&`, `||`, `|`, `&` and `( )` separate commands;
  `>`/`>>`/`2>`/`&>` targets are dropped; a heredoc body (`<<'EOF'` ... `EOF`) is skipped and the commands after its
  terminator are read; `<<<` strings are dropped. `if/then/do/else/{/!` before a command are skipped.
- An arg cut at the trace's TRACE_ARG_CHARS (200) may end in half a token: the last word is then dropped.

Not wired into review.py; analysis only. With file arguments it prints, per review.json, each traced call's files."""
import fnmatch, json, os, posixpath, re, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from crucible.util import TRACE_ARG_CHARS as ARG_CAP  # noqa: E402  (the cut this module undoes)
READERS = {"cat", "head", "tail", "sed", "awk", "nl", "wc", "less", "more", "bat", "cut", "sort", "uniq", "xxd", "od"}
GREPS = {"grep", "egrep", "fgrep", "rg", "ag"}
LISTERS = {"ls", "find", "tree"}
SEPS = {"&&", "||", ";", "|", "&", "\n", "(", ")", "|&", ";;"}
OPS = ["<<<", "<<-", "&&", "||", "|&", ";;", ">>", "&>", ">&", "<<", ";", "|", "&", "(", ")", "<", ">"]
PREFIX = {"{", "}", "!", "if", "then", "do", "else", "elif", "while", "until"}
REV = re.compile(r"^(?:HEAD|FETCH_HEAD|ORIG_HEAD|[0-9a-f]{7,40}|(?:origin|upstream)/[\w./-]+)(?:[~^]\d*|@\{[^}]*\})*$")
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
SED_LINES = re.compile(r"^\s*(\d+)\s*(?:,\s*(\d+|\$))?\s*p\s*$")


def _lex(cmd):
    """A shell command -> items: ("w", word) with quotes removed, or ("op", operator). Quote-aware; `$( )` and
    backticks stay inside their word; a heredoc's body is skipped up to its terminator line; an unbalanced quote (a
    command cut by the trace's arg cap) ends the word."""
    items, i, n, word, inword, pending = [], 0, len(cmd), [], False, []

    def end():
        nonlocal word, inword
        if inword:
            items.append(("w", "".join(word)))
        word, inword = [], False

    def read_word(j):
        """A bare word at j (for a heredoc delimiter) -> (word, next index)."""
        while j < n and cmd[j] in " \t":
            j += 1
        out = []
        while j < n and cmd[j] not in " \t\n;&|()<>":
            c = cmd[j]
            if c in "'\"":
                k = cmd.find(c, j + 1)
                k = n if k < 0 else k
                out.append(cmd[j + 1:k]); j = k + 1
            else:
                out.append(c.replace("\\", "")); j += 1
        return "".join(out), j

    while i < n:
        c = cmd[i]
        if c == "\\" and i + 1 < n:
            if cmd[i + 1] != "\n":
                word.append(cmd[i + 1]); inword = True
            i += 2
        elif c == "'":
            k = cmd.find("'", i + 1)
            k = n if k < 0 else k
            word.append(cmd[i + 1:k]); inword = True; i = k + 1
        elif c == '"':
            j, out = i + 1, []
            while j < n and cmd[j] != '"':
                if cmd[j] == "\\" and j + 1 < n and cmd[j + 1] in '$`"\\\n':   # bash: only these escape in "..."
                    out.append(cmd[j + 1]); j += 2
                else:
                    out.append(cmd[j]); j += 1
            word.append("".join(out)); inword = True; i = j + 1
        elif c == "$" and cmd.startswith("$(", i):
            depth, j = 0, i
            while j < n:
                depth += cmd[j] == "("
                depth -= cmd[j] == ")"
                j += 1
                if depth == 0 and cmd[j - 1] == ")":
                    break
            word.append(cmd[i:j]); inword = True; i = j
        elif c == "`":
            k = cmd.find("`", i + 1)
            k = n if k < 0 else k
            word.append(cmd[i:k + 1]); inword = True; i = k + 1
        elif c == "#" and not inword:
            while i < n and cmd[i] != "\n":
                i += 1
        elif c in " \t\r":
            end(); i += 1
        elif c == "\n":
            end(); items.append(("op", "\n")); i += 1
            while pending:                               # heredoc bodies follow this newline
                delim = pending.pop(0)
                while i < n:
                    k = cmd.find("\n", i)
                    k = n if k < 0 else k
                    line, i = cmd[i:k], k + 1
                    if line.strip() == delim:
                        break
        else:
            op = next((o for o in OPS if cmd.startswith(o, i)), None)
            if op is None:
                word.append(c); inword = True; i += 1
                continue
            if op in (">", ">>", ">&", "<", "<<", "<<-", "<<<") and inword and "".join(word).isdigit():
                word, inword = [], False                 # 2>/dev/null: the fd is not an argument
            end()
            i += len(op)
            if op in ("<<", "<<-"):
                delim, i = read_word(i)
                if delim:
                    pending.append(delim)
            else:
                items.append(("op", op))
    end()
    return items


def _commands(items):
    """Lexed items -> ("sep", op) and ("cmd", words, input files) in order. Redirect targets are dropped, `< f` is an
    input file, a `<<<` string is dropped."""
    words, inputs, skip = [], [], None
    for kind, v in items:
        if skip:
            if kind == "w":
                if skip == "<":
                    inputs.append(v)
                skip = None
                continue
            skip = None
        if kind == "w":
            words.append(v)
        elif v in (">", ">>", "&>", ">&", "<", "<<<"):
            skip = v
        else:
            if words or inputs:
                yield ("cmd", words, inputs)
            words, inputs = [], []
            yield ("sep", v)
    if words or inputs:
        yield ("cmd", words, inputs)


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


def _read_lines(v):
    """The trace's Read "offset+limit" ("40+20", "40+") -> "40-59" / "40-$"."""
    m = re.fullmatch(r"(\d+)\+(\d*)", str(v or ""))
    if not m:
        return v or None
    a = int(m.group(1))
    return f"{a}-{a + int(m.group(2)) - 1}" if m.group(2) else f"{a}-$"


def _segment(seg, cwd, piped, inputs=()):
    """One simple command -> (hits, new cwd). `piped` means stdin is a pipe (no file args = reading the pipe);
    `inputs` are its `< file` redirects."""
    hits = []
    while seg and seg[0] in PREFIX:
        seg = seg[1:]
    while seg and re.match(r"^[A-Za-z_]\w*=", seg[0]):          # FOO=1 cmd
        seg = seg[1:]
    while seg and seg[0] in ("timeout", "time", "env", "nice", "command", "sudo", "xargs"):
        seg = seg[1:]
        while seg and (seg[0].startswith("-") or re.match(r"^\d+[smh]?$", seg[0])):
            seg = seg[1:]
    if not seg:
        return hits, cwd
    cmd, args = posixpath.basename(seg[0]), seg[1:]
    if inputs and (cmd in READERS or cmd in GREPS):
        for p in inputs:
            r = _resolve(p, cwd)
            if r:
                hits.append({"path": r, "how": "read"} if cmd in READERS else
                            {"path": r, "how": "grep", "pattern": _pattern(cmd, args)})
        piped = True                                    # stdin is the file: no operand means the input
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
            ops = rest[rest.index("--") + 1:] if "--" in rest else []
            for p in ops:                               # changes or history of the path, not its contents
                r = _resolve(p, here)
                if r and sub != "blame":
                    hits.append({"path": r, "how": "probe"})
            for a in rest:
                if ":" in a and not a.startswith("-") and sub in ("show", "cat-file"):
                    q = a.split(":", 1)[1]
                    r = _resolve(q, here if q.startswith(("./", "../")) else ".")
                    if r:
                        hits.append({"path": r, "how": "read"})
            if sub == "blame":
                bops, _ = _operands("blame", [a for a in rest if a != "--"])
                for p in bops[-1:]:
                    r = _resolve(p, here)
                    if r:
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


def _is_rev(a):
    """A whole operand naming a revision (HEAD~2, a hash, origin/main) or a range (main..topic, A...B). A path with
    `..` in it (`src/../lib`, `../x`) is not a range: a side is empty, starts with `.`, or meets the `..` at a `/`.
    Known gap: a bare local branch or tag (`git grep PAT main src`, no `--`) reads as a path. git decides that by what
    exists, and the trace has no file system, so only `--` makes such a call exact."""
    if REV.match(a):
        return True
    parts = re.split(r"\.\.\.?", a, maxsplit=1)
    return (len(parts) == 2 and bool(parts[0]) and not parts[0].startswith(".") and not parts[0].endswith("/")
            and not parts[1].startswith(("/", ".")) and not re.search(r"\s", a))


def _pattern(cmd, args):
    ops, explicit = _operands("grep" if cmd in ("grep", "egrep", "fgrep") else cmd, args)
    return explicit[0] if explicit else (ops[0] if ops else None)


def _grep(cmd, args, cwd, piped, git=False):
    family = "grep" if cmd in ("grep", "egrep", "fgrep") else cmd
    ops, explicit = _operands(family, args)
    if explicit:
        pattern, paths = explicit[0], ops
    else:
        pattern, paths = (ops[0] if ops else None), ops[1:]
    if git:     # git grep PAT [REV...] [-- PATH...]: before `--` every operand is a rev; with no `--`, rev-shaped ones
        k = args.index("--") if "--" in args else None
        pre, pre_explicit = _operands(family, args[:k] if k is not None else args)
        pre = pre if pre_explicit else pre[1:]
        paths = args[k + 1:] if k is not None else [a for a in pre if not _is_rev(a)]
        paths = [a.split(":", 1)[1] or "." if ":" in a and not a.startswith(":") else a for a in paths]   # HEAD:lib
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
    in the order seen. how: read / grep / probe / list."""
    tool, arg = (call or {}).get("tool"), str((call or {}).get("arg") or "")
    if tool == "Read":
        r = _resolve(arg, ".")
        lines = _read_lines(call.get("lines"))
        return [dict({"path": r, "how": "read"}, **({"lines": lines} if lines else {}))] if r else []
    if tool == "Grep":
        r = _resolve(call.get("path") or ".", ".")
        return [{"path": r, "how": "grep", "pattern": arg}] if r else []
    if tool == "Glob":
        r = _resolve(call.get("path") or ".", ".")
        return [{"path": r, "how": "list", "pattern": arg}] if r else []
    if tool != "Bash":
        return []
    items = _lex(arg)
    if len(arg) >= ARG_CAP and items and items[-1][0] == "w":   # cut by the trace: the last word may be half a path
        items = items[:-1]
    out, cwd, stack, prev = [], ".", [], None
    for kind, *rest in _commands(items):
        if kind == "sep":
            prev = rest[0]
            if prev == "(":
                stack.append(cwd)
            elif prev == ")" and stack:
                cwd = stack.pop()
            continue
        words, inputs = rest
        hits, cwd = _segment(words, cwd, piped=prev in ("|", "|&"), inputs=inputs)
        for h in hits:
            if h not in out:
                out.append(h)
    return out


def covers(hit, path):
    """Did this hit look at `path` (checkout-relative)? A read or grep of a directory, or a glob, covers what is under
    it. A "list" (names only) or a "probe" (changes or history only) never counts as having seen a file's contents."""
    if hit["how"] in ("list", "probe"):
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


def entry_head(c):
    """One tool_trace entry -> its header line: kind, label, call count, and why its calls may not be all of them
    (`truncated`: more than the TRACE_MAX_CALLS kept; `timed_out`: cut short)."""
    flags = [f for f in ("truncated", "timed_out") if c.get(f)]
    return (f"-- {c.get('kind')} n_calls={c.get('n_calls')}" + (" " + " ".join(f.upper() for f in flags) if flags else "")
            + (f" | {str(c.get('label'))[:100]}" if c.get("label") else ""))


def main(argv):
    """trace_files.py [--kind K] [--wide] review.json ...: per tool_trace entry, a header (entry_head), then each call
    with the files it looked at. --kind keeps only entries of that kind (`review` = the first-pass calls; verify,
    seat2, ... are other kinds). --wide prints whole args, not the first 70 characters. A call whose arg reached the
    trace's ARG_CAP is marked CUT: its last word was cut and dropped, so a path there is not seen."""
    kind, wide, files = None, False, []
    it = iter(argv)
    for a in it:
        if a == "--kind":
            kind = next(it, None)
            if not kind or kind.startswith("--") or kind.endswith(".json"):
                sys.exit("usage: trace_files.py [--kind K] [--wide] review.json ...  (--kind needs a kind, e.g. review)")
        elif a == "--wide":
            wide = True
        else:
            files.append(a)
    for f in files:
        d = json.load(open(f))
        print(f"== {f}")
        entries = d.get("tool_trace") or []
        if kind and not any(c.get("kind") == kind for c in entries):   # silence here would read as "never looked"
            kinds = sorted({str(c.get("kind")) for c in entries})
            print(f"  NO ENTRY of kind {kind!r} (kinds present: {', '.join(kinds) or 'none, no tool_trace'})")
        for c in entries:
            if kind and c.get("kind") != kind:
                continue
            print(entry_head(c))
            for e in c.get("calls") or []:
                hits = looked_at(e)
                arg = str(e.get("arg"))
                cut = " CUT" if len(arg) >= ARG_CAP else ""
                print(f"  {e.get('tool'):5} {(arg if wide else arg[:70])!r}{cut}")
                for h in hits:
                    print(f"        {h['how']:4} {h['path']}" + (f" [{h['lines']}]" if h.get("lines") else ""))


if __name__ == "__main__":
    main(sys.argv[1:])
