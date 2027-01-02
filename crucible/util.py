"""Shared helpers: git, state paths, the model call, budget tracking."""
import datetime as dt, hashlib, json, math, os, re, shutil, signal, subprocess, threading

HOME = os.path.expanduser(os.environ.get("CRUCIBLE_HOME", "~/.crucible"))

MODELS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5", "fable": "claude-fable-5-2"}
PREFERENCE = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"]

SEV = ["critical", "important", "medium", "low"]
BLOCKING = {"critical", "important"}

TEST_PATH_RX = re.compile(r"(^|/)(tests?|__tests__|spec|specs|fixtures?|testdata|__fixtures__|__mocks__)(/|$)|"
                          r"\.(test|spec)\.[cm]?[jt]sx?$|_test\.(py|go)$|(^|/)test_[^/]+\.py$|(^|/|_)tests\.rs$")
CODE_EXT_RX = re.compile(r"\.(c|cc|cpp|h|hpp|cs|go|java|kt|rs|swift|py|rb|php|[cm]?[jt]sx?|vue|svelte|glsl|wgsl|frag|vert)$")

# Version of what `crucible learn` writes (meta.json, style.json). Stored files keep their numbers until `learn` re-runs
# (umu's style.json kept a Dependabot-polluted 879-word median for a day after bug j was fixed), so a fix that changes a
# learned number bumps this, says what changed and which files it affects. Unstamped files predate the stamp (v1 or v2).
LEARN_VERSION = 5
LEARN_CHANGES = {
    2: ("bot PRs and comments are skipped and code is sampled from the upstream branch, not your unpushed commits",
        ("meta.json", "style.json")),
    3: ("PR-body length is judged against outside contributors' merged PRs, not the maintainers' own", ("style.json",)),
    4: ("PR size is judged by the lines outside test files, against the same median of merged PRs", ("meta.json",)),
    5: ("Rust's `tests.rs` / `*_tests.rs` count as test files in the PR-size median and the comment-density sample",
        ("meta.json", "style.json")),
}


def learn_version(data):
    """The `crucible learn` version that wrote a meta.json/style.json dict (1 = written before stamping)."""
    v = data.get("learn_version") if isinstance(data, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) else 1


# Words that make "#123" an issue link (shared by readiness and polish, so they always agree).
ISSUE_KW = r"(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?|related(?:\s+issues?|\s+to)?|refs?|issues?)"


class Failed(Exception):
    """A review step failed in a way that must be recorded, not crash."""


class Stopped(BaseException):
    """The process was told to stop (SIGTERM) mid-review. A BaseException, so the many `except Failed` / `except
    Exception` guards inside a review can't swallow it and carry on; run_review records it as a failure, then exits."""


STOPPING = threading.Event()   # set by a SIGTERM mid-review: no new model call starts after it


def child_pids(parent=None):
    """-> pids of `parent`'s (default: this process's) direct children: /proc on Linux (slim images have no pgrep),
    else `pgrep -P` (macOS); [] when neither can tell."""
    parent = os.getpid() if parent is None else parent
    if os.path.isdir("/proc/self"):
        kids = []
        for pid in os.listdir("/proc"):
            try:
                with open(f"/proc/{pid}/stat") as f:
                    stat = f.read()
            except OSError:                                      # not a pid, or it just exited
                continue
            fields = stat[stat.rfind(")") + 2:].split()          # comm may hold spaces or ")": cut after the last ")"
            if len(fields) > 1 and fields[1] == str(parent):
                kids.append(pid)
        return kids
    try:
        return subprocess.run(["pgrep", "-P", str(parent)], capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return []


def stop_child_calls():
    """A SIGTERM mid-review: start no new model call and TERM this process's own children (the `claude` calls in
    flight, in any thread), so a thread pool's shutdown doesn't wait up to a call's timeout for them. Returns how many
    were signalled. A child started in the moment between the listing and its kill runs to its own end."""
    STOPPING.set()
    n = 0
    for pid in child_pids():
        try:
            os.kill(int(pid), signal.SIGTERM)
            n += 1
        except (ValueError, ProcessLookupError, PermissionError):
            pass
    return n


class NoStructuredOutput(Failed):
    """The model finished normally but never got a schema-valid StructuredOutput call through (it answered in prose).
    `text` is that prose answer, so a caller can salvage it."""
    def __init__(self, msg, text):
        super().__init__(msg)
        self.text = text


def git(repo, *args, check=True):
    # diffs carry whatever bytes the files hold: UTF-8 whatever the locale, and never fail on a stray byte
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise Failed(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


_BUILD = None


def crucible_build():
    """crucible's own build, stamped into every review.json so "which build made this finding" can be answered later
    (review.json's `sha` is the PR head, not ours): this checkout's HEAD, with "-dirty" for uncommitted changes, or
    "v<version>" when crucible runs from an install that isn't its own git checkout."""
    global _BUILD
    if _BUILD is None:
        from . import __version__
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        top = git(root, "rev-parse", "--show-toplevel", check=False)
        sha = git(root, "rev-parse", "HEAD", check=False) if top and os.path.realpath(top) == os.path.realpath(root) else ""
        if re.fullmatch(r"[0-9a-f]{40}", sha or ""):
            dirty = git(root, "status", "--porcelain", "--untracked-files=no", check=False)
            _BUILD = sha + ("-dirty" if dirty else "")
        else:
            _BUILD = "v" + __version__
    return _BUILD


def ref_exists(repo, ref):
    return subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}"],
                          capture_output=True).returncode == 0


def _local_remote(repo, url):
    """The directory a local-path remote points at (`/src/x`, `../x`, `file:///src/x`), or None for a network URL.
    Git's rule: no `://` and no `host:` before the first `/` means a path."""
    if url.startswith("file://"):
        path = url[len("file://"):]
    elif "://" in url or re.match(r"[^/]+:", url):
        return None
    else:
        path = url
    return os.path.normpath(os.path.join(repo, os.path.expanduser(path)))


def remote_slug(repo, remote, _seen=()):
    url = git(repo, "remote", "get-url", remote, check=False)
    local = _local_remote(repo, url) if url else None
    if local is not None:
        # a copy cloned from a local checkout: the project is whatever that checkout is for. Its last two path parts
        # are not an owner/name: "/home/me/dev/card" read as "dev/card" filed reviews under a project that doesn't
        # exist and sent that name to GitHub (2026-11-18, ~/.crucible/reviews/dev__upstream-card)
        if os.path.isdir(local) and os.path.realpath(local) not in _seen:
            slug = upstream_slug(local, _seen + (os.path.realpath(repo),))
            if slug:
                return slug
        m = re.search(r"github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", url)   # a GOPATH-style .../github.com/owner/name
        return m.group(1) if m else None
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url) or re.search(r"[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


def upstream_slug(repo, _seen=()):
    """owner/name of the project the change is FOR (upstream remote wins over origin). A remote that is a local path
    is followed to that checkout's own remotes; None when nothing names a project."""
    remotes = git(repo, "remote", check=False).split()
    for r in ("upstream", "origin"):
        if r in remotes:
            slug = remote_slug(repo, r, _seen)
            if slug:
                return slug
    return None


def project_key(repo):
    slug = upstream_slug(repo)
    return (slug or os.path.basename(os.path.abspath(repo))).replace("/", "__")


REMOTE_TIMEOUT = 30


def remote_git(repo, *args):
    """A git call that talks to a remote: no credential or host-key prompt, and it gives up after REMOTE_TIMEOUT s.
    Returns stdout, or None on any failure (unreachable, auth, timeout). ssh ignores GIT_TERMINAL_PROMPT and asks for
    a passphrase or an unknown host key on /dev/tty, so the child gets its own session with no controlling terminal;
    ssh then falls back to SSH_ASKPASS (`true`) and fails at once (self-review CR-3f1c7fbd)."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", SSH_ASKPASS="true")
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env, timeout=REMOTE_TIMEOUT,
                           stdin=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def remote_head(repo, remote, branch):
    """(default, has_branch) from one `git ls-remote --symref`: the branch the remote calls HEAD right now, and whether
    `branch` still exists there. None when the remote can't be asked (offline, auth, timeout). The local
    refs/remotes/<r>/HEAD is only what clone or `set-head` last saw."""
    out = remote_git(repo, "ls-remote", "--symref", remote, "HEAD", f"refs/heads/{branch}")
    if out is None:
        return None
    m = re.search(r"^ref: refs/heads/(\S+)\tHEAD$", out, re.M)
    return (m.group(1) if m else None), re.search(rf"\trefs/heads/{re.escape(branch)}$", out, re.M) is not None


def default_base(repo, verify=False, log=None):
    """upstream/<default> > origin/<default> > local main/master/dev. Returns a ref name.
    A <remote>/HEAD symref whose target is gone locally is skipped. verify=True also asks the remote whether that
    target branch still exists: a symref left on a deleted feature branch still resolves until a prune and silently
    widens the diff to every commit since that branch forked, so it switches to the remote's default when that is
    fetched, and fails when it isn't."""
    remotes = git(repo, "remote", check=False).split()
    for r in [x for x in ("upstream", "origin") if x in remotes]:
        head = git(repo, "symbolic-ref", "--quiet", f"refs/remotes/{r}/HEAD", check=False)
        if head and ref_exists(repo, head):
            ref = head.replace("refs/remotes/", "")
            got = remote_head(repo, r, ref[len(r) + 1:]) if verify else None
            # only a target deleted upstream is stale: a set-head to a live branch (PRs target develop) is deliberate
            if not got or got[1] or not got[0]:
                return ref
            real = f"{r}/{got[0]}"
            if not ref_exists(repo, f"refs/remotes/{real}"):
                raise Failed(f"{r}/HEAD points at {ref}, which {r} no longer has, and {r}'s default {real} isn't "
                             f"fetched; run `git fetch {r} && git remote set-head {r} -a`, or pass --base")
            if log:
                log(f"crucible: {r}/HEAD points at {ref}, which {r} no longer has; using its default {real} "
                    f"(`git remote set-head {r} -a` fixes the symref, --base overrides)")
            return real
        for b in ("main", "master", "dev", "develop", "next"):
            if ref_exists(repo, f"{r}/{b}"):
                return f"{r}/{b}"
    for b in ("main", "master", "dev", "develop"):
        if ref_exists(repo, b):
            return b
    raise Failed("could not find a base branch; pass --base")


BOT_LOGINS = {"dependabot", "renovate", "renovate-bot", "greenkeeper", "pre-commit-ci", "allcontributors", "imgbot",
              "mergify", "snyk-bot", "codecov", "coderabbitai", "copilot", "github-actions", "netlify", "vercel",
              "changeset-bot", "sonarcloud", "deepsource-autofix", "release-please"}


def is_bot(user):
    """A GitHub REST user object (or login) that is an app or a well-known automation account, not a person."""
    if isinstance(user, str):
        user = {"login": user}
    login = ((user or {}).get("login") or "").lower()
    return (user or {}).get("type") == "Bot" or login.endswith("[bot]") or login in BOT_LOGINS


def is_dirty(repo):
    return bool(git(repo, "status", "--porcelain", "--untracked-files=no", check=False))


def project_dir(project):
    d = os.path.join(HOME, "projects", project)
    os.makedirs(d, exist_ok=True)
    return d


def review_dir(project, sha):
    d = os.path.join(HOME, "reviews", project, sha)
    os.makedirs(d, exist_ok=True)
    return d


def norm_words(s):
    return re.findall(r"[a-z0-9]+", (s or "").lower())


def attribution_expected(project=None):
    """True when AI tool attribution lines (a "Generated with ..." footer, an AI Co-authored-by trailer) are expected,
    so they are never flagged: CRUCIBLE_AI_ATTRIBUTION=expected, or "ai_attribution": "expected" in the project's
    ~/.crucible/projects/<project>/config.json. Some projects and companies require the disclosure."""
    env = os.environ.get("CRUCIBLE_AI_ATTRIBUTION", "").strip().lower()
    if env:
        return env == "expected"
    if not project:
        return False
    cfg = read_json(os.path.join(project_dir(project), "config.json"), {}) or {}
    return str(cfg.get("ai_attribution", "")).strip().lower() == "expected"


def stable_id(file, title):
    h = hashlib.sha1((file + "|" + " ".join(norm_words(title))).encode()).hexdigest()[:8]
    return f"CR-{h}"


def now_stamp():
    """The current time as a stored stamp: ISO to the second, with this box's UTC offset (2026-12-16T00:08:32+01:00),
    so a reader in another zone can place it. Until 2026-12-16 stamps were naive local time, and a review written on
    the Berlin-zoned server was read as ET by stats, 6 h off."""
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


STAMP_SLACK = 90      # s: how far a file's mtime may trail the naive stamp written with it and still date it


def local_stamp(s, written=None):
    """A stored stamp as a naive ISO string in the reader's local zone, the form `stats --since/--until` take, so
    stamps written in different zones compare. A stamp with an offset converts exactly. A legacy naive stamp was
    written in its writer's zone, which is unknown. When `written` (the epoch mtime of the file written with it) is
    given, the writer's offset is the stamp minus that instant, rounded to the half hour. It is trusted only when the
    file was written 0..STAMP_SLACK s after the stamp: a file rewritten later has an mtime that no longer dates it (a
    rewrite at a random later time still passes about 5% of the time, 91 s of every 1800; whole and half-hour zones only, 45-minute ones
    fall back). Otherwise the stamp is read in the reader's zone, as before. Not a stamp: returned unchanged."""
    try:
        t = dt.datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return s
    if t.tzinfo is None and written is not None:
        gap = (t - dt.datetime.fromtimestamp(written, dt.timezone.utc).replace(tzinfo=None)).total_seconds()
        off = round(gap / 1800) * 1800
        if -STAMP_SLACK <= gap - off <= 1 and abs(off) <= 14 * 3600:     # stamps are cut to the second
            t = t.replace(tzinfo=dt.timezone(dt.timedelta(seconds=off)))
    if t.tzinfo is not None:
        t = t.astimezone().replace(tzinfo=None)
    return t.isoformat(timespec="seconds")


def read_json(path, default=None):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=1)
    os.replace(tmp, path)


FAILURES = "failures.jsonl"   # in reviews/: one line per failed review, never rewritten


def record_review_outcome(home, project, sha, record):
    """Append a failed review to <home>/reviews/failures.jsonl (repo, sha, time, reason). review.json is overwritten by a
    later round on the same commit, so a failure there is lost once a retry succeeds; this file only grows. The first
    write of any outcome starts the file with a `started` line, so a reader can tell "no failure since X" from
    "not recorded" (peer reviewer 2026-12-12: an exact zero is a broken read until a second source agrees)."""
    os.makedirs(os.path.join(home, "reviews"), exist_ok=True)
    p = os.path.join(home, "reviews", FAILURES)
    now = now_stamp()
    lines = [] if os.path.exists(p) else [{"started": now}]
    if record.get("status") == "failed":
        lines.append({"repo": project, "sha": sha, "time": now, "reason": str(record.get("reason") or "")[:300]})
    if lines:
        with open(p, "a") as fh:
            fh.writelines(json.dumps(x) + "\n" for x in lines)


SPEND = "spend.jsonl"   # in reviews/: one line per model call of any command, never rewritten
# What the running process is doing, for its spend lines: cli.main sets "cmd", the command's project key when known.
SPEND_CTX = {"cmd": None, "project": None}
_SPEND_LOCK = threading.Lock()


def record_spend(kind, model, cost, ok, fallback_from=None):
    """Append one model call to <home>/reviews/spend.jsonl: time, command, project, call kind, model, the CLI's $
    (None when the call died before reporting one: unknown, not zero) and whether it returned an answer.
    review.json holds only a review's own calls; prep, reply, polish, learn and doctor --live printed their cost and
    kept it nowhere, so `crucible stats` cost was review spend, not all spend (peer reviewer 2026-12-19: sum every log the
    spend comes from before quoting a cost). The first write starts the file with a `started` line, as failures.jsonl
    does. A write error never fails the call it records. A retry on the fallback model carries `fallback_from` (the
    model it left), so stats can count a fallback's answers, not only its attempts (peer reviewer 2026-12-20: a fallback
    can look normal in the logs and answer nothing)."""
    p = os.path.join(HOME, "reviews", SPEND)
    now = now_stamp()
    row = {"time": now, "cmd": SPEND_CTX.get("cmd") or "other", "project": SPEND_CTX.get("project"), "kind": kind,
           "model": model, "cost_usd": None if cost is None else round(float(cost), 6), "ok": bool(ok)}
    if fallback_from:
        row["fallback_from"] = fallback_from
    try:
        with _SPEND_LOCK:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            lines = ([] if os.path.exists(p) else [{"started": now}]) + [row]
            with open(p, "a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(x) + "\n" for x in lines))
    except (OSError, TypeError, ValueError):
        pass


def exclude_locally(repo, names=("PR_DRAFT.md", "PR_DRAFT.polished.md", "PR_DRAFT.polish-notes.md", "PR.diff", "PREP.md", "REPLIES.md")):
    """Keep crucible's working files out of the contributor's commits."""
    gd = git(repo, "rev-parse", "--git-dir", check=False)
    if not gd:
        return
    p = os.path.join(repo if not os.path.isabs(gd) else "", gd, "info", "exclude")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    have = open(p).read() if os.path.exists(p) else ""
    add = [n for n in names if n not in have.split("\n")]
    if add:
        with open(p, "a") as fh:
            fh.write(("\n" if have and not have.endswith("\n") else "") + "\n".join(add) + "\n")


TOKEN_FIELDS = (("input", "inputTokens", "input_tokens"), ("output", "outputTokens", "output_tokens"),
                ("cache_read", "cacheReadInputTokens", "cache_read_input_tokens"),
                ("cache_creation", "cacheCreationInputTokens", "cache_creation_input_tokens"))
TOKEN_KINDS = tuple(k for k, _, _ in TOKEN_FIELDS)


def usage_of(d, model):
    """-> {model: {input, output, cache_read, cache_creation}} from one `claude -p` JSON result, or None when it
    reports no usage. Prefers `modelUsage` (per model, including any helper model the CLI used) over the top-level
    `usage`, which is filed under the requested model."""
    mu = d.get("modelUsage")
    if isinstance(mu, dict):
        out = {m: {k: int(u.get(camel) or 0) for k, camel, _ in TOKEN_FIELDS}
               for m, u in mu.items() if isinstance(u, dict)}
        if out:
            return out
    u = d.get("usage")
    if isinstance(u, dict) and any(snake in u for _, _, snake in TOKEN_FIELDS):
        return {model: {k: int(u.get(snake) or 0) for k, _, snake in TOKEN_FIELDS}}
    return None


def token_summary(by_model, unmetered=0, cached=0):
    """Token counts per model -> {"total", each kind, "by_model", "unmetered_calls", "cached_calls"}. total = all
    four kinds. unmetered_calls counts model calls that reported no usage (a timeout, unreadable output), so the
    totals undercount; cached_calls counts results served from the cache, whose tokens were spent elsewhere. `stats`
    leaves a review with either out of its token figures rather than quote a low one."""
    out = {k: sum(u.get(k, 0) for u in by_model.values()) for k in TOKEN_KINDS}
    return {"total": sum(out.values()), **out, "by_model": {m: dict(u) for m, u in sorted(by_model.items())},
            "unmetered_calls": unmetered, "cached_calls": cached}


def token_diff(after, before):
    """Per-model token counts in `after` that weren't in `before` (two Budget.token_snapshot() results)."""
    out = {}
    for m, u in after.items():
        d = {k: u.get(k, 0) - before.get(m, {}).get(k, 0) for k in TOKEN_KINDS}
        if any(d.values()):
            out[m] = d
    return out


class Budget:
    def __init__(self, limit):
        self.limit, self.spent, self.lock = limit, 0.0, threading.Lock()
        self.tokens, self.unmetered, self.cached = {}, 0, 0   # model -> counts; calls with no usage; cache hits
        self.kinds = {}                                       # call kind -> calls, cost, tokens (kind_snapshot)
        self.fallbacks = []                                   # model swaps after a limit (fallback_snapshot)
        self.traces = []                                      # each tool call's reads and searches (trace_snapshot)

    def note_trace(self, kind, model, calls, n=None, label=None, timed_out=False):
        t = {"kind": kind, "model": model, "n_calls": len(calls) if n is None else n, "calls": calls}
        if t["n_calls"] > len(calls):
            t["truncated"] = True
        if label:
            t["label"] = str(label)[:TRACE_LABEL_CHARS]
        if timed_out:
            t["timed_out"] = True
        with self.lock:
            self.traces.append(t)

    def trace_snapshot(self):
        """-> review.json's tool_trace: per model call with tools, in finish order, what it read and searched
        ({tool, arg[, lines|path]}), with its kind, model, label (the pass or finding it was about), n_calls (all
        its tool calls; `truncated` when that is more than the TRACE_MAX_CALLS kept) and `timed_out`. A cache hit
        makes no call and leaves no entry. It tells a reviewer that never opened a file from one that opened it and wrote
        another claim, which the cost and the final JSON alone can't (docs/research/2026-12-out-of-diff-evidence.md)."""
        with self.lock:
            return [dict(t, calls=[dict(c) for c in t["calls"]]) for t in self.traces]

    def note_fallback(self, kind, frm, to, reason, answered=None, not_run=None):
        e = {"kind": kind, "from": frm, "to": to, "reason": reason[:200]}
        if not_run:                                   # refused before any call: says nothing of the fallback model
            e["not_run"] = not_run[:200]
        elif answered is not None:
            e["answered"] = bool(answered)
        with self.lock:
            self.fallbacks.append(e)

    def fallback_snapshot(self):
        """-> review.json's model_fallbacks: one entry per call that moved off its model after a spend/usage limit,
        with `answered`: whether the retry on the fallback model returned an answer, or `not_run` (the reason) when the
        retry was refused before any call (the budget ran out, no CLI), which the spend ledger has no line for."""
        with self.lock:
            return [dict(f) for f in self.fallbacks]

    def _kind(self, kind, tools):
        k = self.kinds.setdefault(kind, {"calls": 0, "no_tools": True, "cost_usd": 0.0, "unmetered_calls": 0,
                                         "cached_calls": 0, **dict.fromkeys(TOKEN_KINDS, 0)})
        k["no_tools"] = k["no_tools"] and not tools
        return k

    def meter(self, usage, kind="other", tools=True, cost=0.0):
        """Record one model call's usage (usage_of's result); None counts the call as unmetered. `kind` names what
        the call was for (review, verify, salvage, ...) and `tools` whether it could use any, so the cache-write vs
        cache-read split can be read per kind: a call with no tools is one turn and never re-reads its own cache
        writes, a tool loop does."""
        with self.lock:
            k = self._kind(kind, tools)
            k["calls"] += 1
            k["cost_usd"] += cost or 0
            if usage is None:
                self.unmetered += 1
                k["unmetered_calls"] += 1
                return
            for m, u in usage.items():
                t = self.tokens.setdefault(m, dict.fromkeys(TOKEN_KINDS, 0))
                for n in TOKEN_KINDS:
                    t[n] += u.get(n, 0)
                    k[n] += u.get(n, 0)

    def cached_call(self, kind="other"):
        with self.lock:
            self.cached += 1
            self._kind(kind, False)["cached_calls"] += 1

    def kind_snapshot(self):
        """-> {kind: {calls, no_tools, cost_usd, unmetered_calls, cached_calls, input, output, cache_read,
        cache_creation}}. cost_usd is the CLI's own per-call figure, so it needs no price table. A kind with only
        cache hits made no call; its no_tools says nothing then."""
        with self.lock:
            return {n: dict(k, cost_usd=round(k["cost_usd"], 4)) for n, k in sorted(self.kinds.items())}

    def token_snapshot(self):
        """-> (per-model counts, unmetered calls, cache hits) so far."""
        with self.lock:
            return {m: dict(u) for m, u in self.tokens.items()}, self.unmetered, self.cached

    def remaining(self):
        return None if self.limit is None else max(0.0, self.limit - self.spent)

    def add(self, c):
        with self.lock:
            self.spent += c or 0

    def exhausted(self):
        return self.limit is not None and self.spent >= self.limit


TOOLS_READ = ["Read", "Grep", "Glob", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(git grep:*)",
              "Bash(git blame:*)", "Bash(ls:*)"]
# Python gets the same reach as JS: `node:*` already runs any script, so the project's own unittest/pytest runner and
# `-c` probes add no new class of access. Without them 58 of 149 stored Python verifications had a run refused and
# fell back to reading (5 of 149 executed, vs 14 of 64 for JS; 2026-11-06).
PY_RUNNERS = [f"Bash({py} {arg}:*)" for py in ("python3", "python") for arg in ("-m unittest", "-m pytest", "-c")]
TOOLS_RUN = TOOLS_READ + ["Bash(node:*)", "Bash(npx vitest:*)", "Bash(npx jest:*)", "Bash(npx mocha:*)",
                          "Bash(npm test:*)", "Bash(npm run test:*)", "Bash(pytest:*)"] + PY_RUNNERS


def probe_env(tools):
    """-> the CLI env that puts a wall clock on each probe a call may run, or {} for a read-only call. The CLI's Bash
    tool gives a command 2 min unless the model asks for more, up to 10 min, so one hung probe (a test that waits on
    a socket) could hold a verify call for most of its 1500 s. CRUCIBLE_PROBE_TIMEOUT_S (default 120, the CLI's own
    default, so only a probe that asked for longer is cut) sets both limits; 0/off leaves the CLI's. With the knob
    unset, a BASH_*_TIMEOUT_MS the user exported is kept. With CRUCIBLE_PROBE_NET=off it also carries
    probe_net_env(). ROADMAP L24."""
    if not tools or not set(tools) - set(TOOLS_READ):
        return {}
    explicit = "CRUCIBLE_PROBE_TIMEOUT_S" in os.environ
    v = os.environ.get("CRUCIBLE_PROBE_TIMEOUT_S", "120").strip().lower()
    if v in ("", "0", "off", "no", "false"):
        return probe_net_env()
    try:
        s = float(v)
    except ValueError:
        s = math.nan
    if not (math.isfinite(s) and s > 0):
        raise Failed(f"CRUCIBLE_PROBE_TIMEOUT_S={v!r}: use a positive number of seconds, or 0/off")
    ms = str(max(1, round(s * 1000)))
    # the default yields to a limit the user exported for the CLI themselves; a CRUCIBLE_PROBE_TIMEOUT_S they set wins
    env = {k: ms for k in ("BASH_DEFAULT_TIMEOUT_MS", "BASH_MAX_TIMEOUT_MS") if explicit or not os.environ.get(k)}
    return {**env, **probe_net_env()}


# Every command TOOLS_RUN lets a probe start with. Each gets a shim that runs the real one with no network.
PROBE_BINS = ("node", "npx", "npm", "pytest", "python3", "python")
_NET_LOCK, _NET_ENV = threading.Lock(), {}


def probe_net_off():
    return os.environ.get("CRUCIBLE_PROBE_NET", "").strip().lower() == "off"


def probe_net_env():
    """-> the CLI env that runs every probe with no network, or {} when CRUCIBLE_PROBE_NET isn't `off` (the default:
    probes keep the network, as before). ROADMAP L24, second half.

    The probe runs inside the CLI's Bash tool, so wrapping the whole call (`unshare -n`) would cut the CLI's own API
    traffic, and the CLI's sandbox needs socat, which ax1 lacks. Instead a temp dir of shims, one per PROBE_BINS
    command, goes first on the CLI's PATH; each runs the real binary under `bwrap --unshare-net`, whose children
    (a test runner's subprocesses, `npx`'s node) inherit the empty network namespace. CLAUDE_ENV_FILE, which the CLI
    sources before each Bash command, puts the shims first again after anything a shell rc did to PATH (a user's own
    CLAUDE_ENV_FILE is sourced first). The shims go on the CLI process's own PATH only when the `claude` found is not a
    `#!` script: an npm-installed CLI runs on `node` and would itself land in the empty namespace (self-review
    CR-87957214); then the env file alone carries them. Checked at $0 with the CLI pointed at a scripted stub API
    (bench/probe_net/check.py): a `node -e fetch(...)` probe reached a loopback
    canary without this and got ECONNREFUSED with it, while the call still finished. No bwrap, or one that can't make
    a network namespace here, stops the review: a knob that asked for no network never runs probes with it."""
    if not probe_net_off():
        return {}
    with _NET_LOCK:
        if not _NET_ENV:
            _NET_ENV.update(_make_probe_shims())
        return dict(_NET_ENV)


def _make_probe_shims():
    import atexit, shlex, tempfile
    bw = shutil.which("bwrap")
    why = "bwrap (bubblewrap) is not installed" if not bw else None
    if bw:
        try:
            r = subprocess.run([bw, "--unshare-net", "--dev-bind", "/", "/", "--", "true"], capture_output=True,
                               text=True, timeout=30)
            if r.returncode:
                why = f"`bwrap --unshare-net` fails here: {(r.stderr or '').strip()[:200] or f'exit {r.returncode}'}"
        except (OSError, subprocess.SubprocessError) as e:
            why = f"`bwrap --unshare-net` fails here: {e}"
    if why:
        raise Failed(f"CRUCIBLE_PROBE_NET=off: {why}. Install bubblewrap, unset the knob, or use --no-exec.")
    d = tempfile.mkdtemp(prefix="crucible-probe-net-")
    atexit.register(shutil.rmtree, d, True)
    for name in PROBE_BINS:
        real = shutil.which(name)
        if not real:
            continue
        sh = os.path.join(d, name)
        with open(sh, "w") as f:
            f.write(f"#!/bin/sh\n# crucible CRUCIBLE_PROBE_NET=off: {name} with no network\n"
                    f"exec {shlex.quote(bw)} --unshare-net --die-with-parent --dev-bind / / -- {shlex.quote(real)} \"$@\"\n")
        os.chmod(sh, 0o755)
    envf = os.path.join(d, "env.sh")
    with open(envf, "w") as f:
        user = os.environ.get("CLAUDE_ENV_FILE")
        if user:
            f.write(f"[ -r {shlex.quote(user)} ] && . {shlex.quote(user)}\n")
        f.write(f"export PATH={shlex.quote(d)}:\"$PATH\"\n")
    env = {"CLAUDE_ENV_FILE": envf}
    if not _is_script(shutil.which("claude")):
        env["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    return env


def _is_script(path):
    """True when `path` starts with `#!` (an interpreter runs it), or can't be read."""
    if not path:
        return False
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return True


BUDGET_EXHAUSTED = "budget exhausted"     # claude()'s refusal before a call starts (review.py tells holds apart by it)


def no_review_pass(rev):
    """True when a finished review had review passes to run and none came back (each failed: a limit, a refused
    model, the budget). Its "done" status hides that nothing was reviewed. An incremental round with no changed code
    runs no pass at all and is not this."""
    chunks = (rev.get("coverage") or {}).get("chunks") or []
    return bool(chunks) and not any(c.get("status") == "reviewed" for c in chunks)


# A spend or usage limit on the account, as the CLI words it ("You've hit your monthly spend limit", "...5-hour limit",
# "Claude usage limit reached"). Only these move a call to another model: any other failure is the model's own.
LIMIT_RX = re.compile(r"hit your [\w -]*limit|spend limit|usage limit", re.I)


def fable_fallback():
    """The model a Fable call moves to when the account's Fable spend runs out (CRUCIBLE_FABLE_FALLBACK, default
    Opus; empty/0/off turns it off). ReviewBench run 3 lost PR 13 whole and PR 1 in part to "You've hit your monthly
    spend limit" on Fable 5.2 while Opus and Sonnet worked on the same account (eval/NOTES.md, 2026-11-12)."""
    v = os.environ.get("CRUCIBLE_FABLE_FALLBACK", MODELS["opus"]).strip()
    return None if v.lower() in ("", "0", "off", "no", "false") else MODELS.get(v, v)


# An older Claude Code that refuses the model outright ("Claude Code 2.1.285 does not support this model; version
# 2.1.290 or newer is required", seen on the peer reviewer's host, GitHub #2). Fable 5.2 needs Claude Code >= 2.1.290; on an
# older CLI the Fable call moves to the fallback model like a limit does, instead of failing every pass.
UNSUPPORTED_RX = re.compile(r"does not support this model|version [\d.]+ or newer is required", re.I)


CLI_MISSING = ("Claude Code CLI ('claude') not found on PATH. crucible makes every model call through it: install it "
               "(https://docs.claude.com/en/docs/claude-code/setup), log in (`claude`, or set ANTHROPIC_API_KEY), then retry.")


def claude_cli_path():
    """-> the `claude` executable crucible will run, or None."""
    return shutil.which("claude")


def fallback_for(model, err):
    """-> the model claude() retries a refused call on, or None: only a Fable call refused for a limit (or by a CLI
    too old for it) moves, to fable_fallback()."""
    to = fable_fallback() if model == MODELS["fable"] else None
    return to if to and to != model and is_limit(err) and str(err) != BUDGET_EXHAUSTED else None


def is_limit(err):
    return bool(LIMIT_RX.search(str(err)) or UNSUPPORTED_RX.search(str(err)))


def claude(prompt, model, schema, cwd, budget=None, tools=TOOLS_READ, effort="high", timeout=1500, kind="other",
           fallback=True, label=None):
    """One isolated, structured model call. Raises Failed on any problem. `kind` labels its tokens and cost in the
    budget (Budget.kind_snapshot). A Fable call refused for a spend/usage limit, or by a Claude Code too old for the
    model, is retried once, on its own, on
    fable_fallback() and noted in the budget (review.json model_fallbacks); the rest of the review keeps its models.
    fallback=False never retries (`crucible doctor --live` reports the refusal itself). `label` names what
    the call was about (a pass, a finding) in review.json's tool_trace."""
    try:
        return _claude_once(prompt, model, schema, cwd, budget, tools, effort, timeout, kind, label)
    except Failed as e:
        to = fallback_for(model, e) if fallback else None
        if not to:
            raise
        try:
            out = _claude_once(prompt, to, schema, cwd, budget, tools, effort, timeout, kind, label, fallback_from=model)
        except Failed as e2:
            if budget:
                before = str(e2) in (BUDGET_EXHAUSTED, CLI_MISSING)
                budget.note_fallback(kind, model, to, str(e), answered=False, not_run=str(e2) if before else None)
            raise
        if budget:
            budget.note_fallback(kind, model, to, str(e), answered=True)
        return out


# a label names every claim of a batched verify call (up to VERIFY_BATCH/NIT_BATCH of them), so it gets more room
TRACE_MAX_CALLS, TRACE_ARG_CHARS, TRACE_LABEL_CHARS = 150, 200, 2000


def tool_trace_on():
    """CRUCIBLE_TOOL_TRACE (default on): calls with tools run with --output-format stream-json so their tool calls
    can be kept; 0/off goes back to the plain json output."""
    return os.environ.get("CRUCIBLE_TOOL_TRACE", "1").strip().lower() not in ("", "0", "off", "no", "false")


HOME_RX = re.compile(r"(?<![\w.~-])/(?:home|Users)/[^/\s'\"`]+")


def _scrub(text, cwd):
    """Free text from a tool input (a pattern, a shell command) with the checkout's own prefix cut (`<root>/x` -> `x`,
    a bare `<root>` -> `.`, a sibling such as `<root>x` left alone) and any home directory left (`~`, /home/<user>,
    /Users/<user>) folded to `~`."""
    text = str(text)
    if cwd:
        root = re.escape(os.path.realpath(cwd))
        text = re.sub(root + r"/", "", text)
        text = re.sub(root + r"(?=[\s'\"`:;,)]|$)", ".", text)
    home = os.path.expanduser("~")
    if home not in ("", "/", "~"):
        text = re.sub(re.escape(home) + r"(?=/|[\s'\"`:;,)]|$)", "~", text)
    return HOME_RX.sub("~", text)


def _short_path(p, cwd):
    """A Read/Grep/Glob path as the trace keeps it: relative to the checkout, or `.../name` anywhere outside it,
    absolute, relative (`../../x`) or `~/x`. Free text (patterns, shell commands) goes through _scrub instead."""
    p = os.path.expanduser(str(p))
    if not cwd:
        return _scrub(p, None) if not os.path.isabs(p) else ".../" + os.path.basename(p.rstrip("/\\"))
    root = os.path.realpath(cwd)
    full = os.path.realpath(os.path.join(root, p))
    if full == root or full.startswith(root + os.sep):
        return os.path.relpath(full, root)
    return ".../" + os.path.basename(p.rstrip("/\\"))


def trace_entry(name, inp, cwd):
    """One tool_use block -> {tool, arg[, lines|path]}, or None for the schema's own StructuredOutput call."""
    if name == "StructuredOutput" or not isinstance(inp, dict):
        return None
    e = {"tool": name}
    if name == "Read":
        e["arg"] = _short_path(inp.get("file_path", ""), cwd)
        if inp.get("offset") or inp.get("limit"):
            e["lines"] = f"{inp.get('offset') or 1}+{inp.get('limit') or ''}"
    elif name in ("Grep", "Glob"):
        e["arg"] = _scrub(inp.get("pattern", ""), cwd)
        if inp.get("path"):
            e["path"] = _short_path(inp["path"], cwd)
    elif name == "Bash":
        e["arg"] = _scrub(inp.get("command", ""), cwd)
    else:
        e["arg"] = _scrub(json.dumps(inp, sort_keys=True), cwd)
    e["arg"] = e["arg"][:TRACE_ARG_CHARS]
    return e


def stream_trace(out, cwd=None):
    """-> (result event or None, tool trace, number of tool calls seen) from a stream-json stdout, whole or cut
    short by a timeout. The trace keeps the first TRACE_MAX_CALLS calls; the count is all of them."""
    result, trace, n = None, [], 0
    for line in (out or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "result":
            result = ev
        elif ev.get("type") == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    e = trace_entry(b.get("name"), b.get("input"), cwd)
                    if e:
                        n += 1
                        if len(trace) < TRACE_MAX_CALLS:
                            trace.append(e)
    return result, trace, n


def parse_cli_output(out, cwd=None):
    """The CLI's stdout -> (result dict, tool trace, tool calls seen). A stream-json run is one event per line: the
    final {"type": "result"} event holds what --output-format json prints whole, and the assistant events hold the
    tool calls. Plain json output (one object, no events) parses too, with an empty trace. Raises ValueError when
    neither shape is there."""
    try:
        d = json.loads(out)
        if isinstance(d, dict) and d.get("type") in (None, "result"):    # a lone stream event is not a result
            return d, [], 0
    except ValueError:
        pass
    result, trace, n = stream_trace(out, cwd)
    if result is None:
        raise ValueError("no result event")
    return result, trace, n


def _claude_once(prompt, model, schema, cwd, budget, tools, effort, timeout, kind, label=None, fallback_from=None):
    if budget and budget.exhausted():
        raise Failed(BUDGET_EXHAUSTED)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"    # a verifier's python probe must not leave __pycache__ in the checkout
    env.update(probe_env(tools))
    if os.environ.get("CRUCIBLE_CLAUDE_DIR"):
        env["CLAUDE_CONFIG_DIR"] = os.path.expanduser(os.environ["CRUCIBLE_CLAUDE_DIR"])
    if not tools and os.environ.get("CRUCIBLE_NO_TOOLS_CACHE", "0") != "1":
        # A tool-less call (learn rules, learn style, verdict salvage) is one request that never re-reads its own
        # prompt, so caching only adds the write premium (2x input at the CLI's 1-hour TTL): a cold 8.6k-token call
        # cost 49% less uncached (eval/NOTES.md, 2026-11-10). Tool loops (review, verify, polish, prep, reply)
        # re-read their prompt every turn and keep caching. CRUCIBLE_NO_TOOLS_CACHE=1 restores it (the A/B lever).
        env["DISABLE_PROMPT_CACHING"] = "1"
    stream = bool(tools) and tool_trace_on()
    cmd = ["claude", "-p", "--model", model, "--effort", effort,
           *(["--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]),
           "--json-schema", json.dumps(schema), "--no-session-persistence",
           # never load the checked-out project's settings/hooks or the user's MCP servers
           "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--permission-mode", "default"]
    if tools:
        cmd += ["--allowedTools", ",".join(tools)]
    else:
        cmd += ["--tools", ""]
    if budget and budget.remaining() is not None:
        cmd += ["--max-budget-usd", f"{max(budget.remaining(), 0.01):.2f}"]
    # UTF-8 both ways whatever the locale: the CLI speaks UTF-8 JSON, and drafts carry "→"/CJK
    # prompt goes on stdin: --allowedTools is variadic and would swallow a trailing positional prompt
    if STOPPING.is_set():
        raise Failed("stopped by SIGTERM before this model call")
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", input=prompt, timeout=timeout)
    except FileNotFoundError:
        raise Failed(CLI_MISSING)
    except subprocess.TimeoutExpired as e:
        record_spend(kind, model, None, False, fallback_from)
        if budget:
            budget.meter(None, kind, bool(tools))      # it may well have used tokens; unknown is not zero
            if stream:                                 # what it read before the cut is still on stdout
                part = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else e.stdout
                _, trace, n = stream_trace(part, cwd)
                budget.note_trace(kind, model, trace, n, label, timed_out=True)
        raise Failed(f"model call timed out after {timeout}s")
    try:
        d, trace, n = parse_cli_output(r.stdout or "", cwd)
    except ValueError:
        record_spend(kind, model, None, False, fallback_from)
        if budget:
            budget.meter(None, kind, bool(tools))
        raise Failed(f"model call failed: {(r.stderr or r.stdout)[-500:]}")
    record_spend(kind, model, d.get("total_cost_usd"), not d.get("is_error") and "structured_output" in d, fallback_from)
    if budget:
        if stream:
            budget.note_trace(kind, model, trace, n, label)
        budget.add(d.get("total_cost_usd", 0))
        budget.meter(usage_of(d, model), kind, bool(tools), d.get("total_cost_usd", 0))
    if not d.get("is_error") and "structured_output" not in d and d.get("subtype") == "success" \
            and isinstance(d.get("result"), str) and d["result"].strip():
        raise NoStructuredOutput(f"model call failed (success): {d['result'][:500]}", d["result"])
    if d.get("is_error") or "structured_output" not in d:
        raise Failed(f"model call failed ({d.get('subtype')}): {str(d.get('result'))[:500]}")
    return d["structured_output"], d.get("total_cost_usd", 0)


# crucible never posts (RULES 22), so every `gh api` call must be a read. gh turns a call into a write three ways:
# an explicit -X/--method, a field flag with no method (gh then sends POST), or a GraphQL mutation. --input sends a
# body, so it is never a read here.
GH_VALUE_FLAGS = {"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "--input", "-q", "--jq",
                  "-t", "--template", "--hostname", "--cache", "-p", "--preview"}
GH_FIELD_FLAGS = ("-f", "--raw-field", "-F", "--field")


def gh_write_reason(args):
    """-> why these `gh api` args would write, or None for a read. A flag missing its value, no endpoint, or a
    GraphQL document that doesn't open with `query` or `{` counts as a write."""
    method, endpoint, fields, query = None, None, [], None
    it = iter(args)
    for a in it:
        name, val = a, None
        if a.startswith("--") and "=" in a:                # --method=POST
            name, val = a.split("=", 1)
        elif a.startswith("-") and not a.startswith("--") and len(a) > 2:
            # shorthands bundle the way pflag reads them: -XPOST, -X=POST, -fquery=..., -iX POST (-i takes no value)
            for i, ch in enumerate(a[1:], 1):
                if "-" + ch in GH_VALUE_FLAGS:
                    name, val = "-" + ch, a[i + 1:].removeprefix("=") or None   # pflag drops the "=" after a shorthand
                    break
        if name == "--input":
            return "--input sends a request body"
        if name in GH_VALUE_FLAGS:
            if val is None:
                val = next(it, None)
            if val is None:
                return f"{name} has no value"
            if name in ("-X", "--method"):
                method = val.upper()
            elif name in GH_FIELD_FLAGS:
                fields.append(val)
                if val.startswith("query="):
                    query = val[len("query="):]
        elif a.startswith("-"):
            continue                                       # --paginate, --slurp, -i, --verbose: no value, no write
        elif endpoint is None:
            endpoint = a
    if endpoint is None:
        return "no endpoint"
    if endpoint == "graphql":
        if method not in (None, "POST", "GET"):
            return f"{method} on graphql"
        if query is None:
            return "graphql with no query field"
        body = "\n".join(ln for ln in query.splitlines() if not ln.lstrip().startswith("#")).lstrip()
        if not (body.startswith("{") or re.match(r"query\b", body)):
            return f"graphql operation is not a query: {body[:20]!r}"
        if re.search(r"\b(?:mutation|subscription)\b", body):   # a later operation in the same document
            return "graphql document holds a mutation or subscription"
        return None
    if method not in (None, "GET"):
        return f"method {method}"
    if fields and method is None:
        return "field flags with no -X GET make gh send POST"
    return None


def gh_json(*args, check=False):
    why = gh_write_reason(args)
    if why:          # a programming error, not a network one: refuse even when the caller tolerates failures
        raise Failed(f"refusing gh api {' '.join(args)[:120]}: crucible only reads from GitHub ({why})")
    try:
        r = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:     # gh not installed, or hung: same as a failed call
        if check:
            raise Failed(f"gh api {' '.join(args)}: {e}")
        return None
    if r.returncode != 0:
        if check:
            raise Failed(f"gh api {' '.join(args)}: {r.stderr.strip()[:300]}")
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None
