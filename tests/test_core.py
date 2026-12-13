import atexit, json, os, re, shlex, shutil, subprocess, sys, tempfile, textwrap, time, unittest
from unittest import mock as _mock  # noqa: F401  (makes unittest.mock importable as an attribute under any test order)

# Every temp dir the suite makes (fixture repos, clones, homes, and those of crucible subprocesses through TMPDIR)
# goes under one root that is removed at exit. Each run used to leave ~80 git repos in /tmp, and the pytest check of
# every self-review runs the suite too: 2026-11-07 the tmpfs hit its inode limit with ~16k crucible-* dirs.
def _sweep_stale_roots(base, max_age=7200):
    """atexit doesn't run when a run is killed (a check timeout, SIGKILL), so remove roots earlier runs left behind.
    Only our own prefix, and only old ones: a suite takes seconds, so a 2 h old root isn't a concurrent run's."""
    import glob, time
    for d in glob.glob(os.path.join(base, "crucible-tests-*")):
        try:
            if time.time() - os.path.getmtime(d) > max_age:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


_sweep_stale_roots(tempfile.gettempdir())
_TMP_ROOT = tempfile.mkdtemp(prefix="crucible-tests-")
atexit.register(shutil.rmtree, _TMP_ROOT, True)
tempfile.tempdir = _TMP_ROOT
os.environ["TMPDIR"] = _TMP_ROOT
_TMP_HOME = tempfile.mkdtemp(prefix="crucible-test-home-")
os.environ["CRUCIBLE_HOME"] = _TMP_HOME
# review passes one after another unless a test asks for parallel ones: the fakes charge in call order, so a
# CRUCIBLE_PASS_JOBS exported in the shell must not leak in
os.environ["CRUCIBLE_PASS_JOBS"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crucible import catalog as C, diff as D, readiness as R, review as V, routing as RT, style as S, util as U  # noqa: E402

# util reads CRUCIBLE_HOME once, at import. If crucible was imported before this module (a probe that imports it and
# then runs the tests), every fixture would land in the user's real ~/.crucible and show up in `crucible stats`
# (2026-11-07 01:24: crucible-repo-*, o__r, t__polish). Stop instead of writing there.
if os.path.realpath(U.HOME) != os.path.realpath(_TMP_HOME):
    raise RuntimeError(f"crucible was imported before the tests set CRUCIBLE_HOME; refusing to write to {U.HOME}")


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(files, branch_files=None, msg="change"):
    d = tempfile.mkdtemp(prefix="crucible-repo-")
    sh(d, "git", "init", "-q", "-b", "main")
    sh(d, "git", "config", "user.email", "t@t"); sh(d, "git", "config", "user.name", "t")
    for p, t in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, p)) or d, exist_ok=True)
        open(os.path.join(d, p), "w").write(t)
    sh(d, "git", "add", "-A"); sh(d, "git", "commit", "-qm", "init")
    if branch_files is not None:
        sh(d, "git", "checkout", "-qb", "fix")
        for p, t in branch_files.items():
            os.makedirs(os.path.dirname(os.path.join(d, p)) or d, exist_ok=True)
            if t is None:
                os.remove(os.path.join(d, p))
            else:
                open(os.path.join(d, p), "w").write(t)
        sh(d, "git", "add", "-A"); sh(d, "git", "commit", "-qm", msg)
    return d


class TestTempRoot(unittest.TestCase):
    def test_suite_temp_dirs_live_under_one_root(self):
        self.assertEqual(tempfile.gettempdir(), _TMP_ROOT)
        self.assertTrue(make_repo({"a": "1"}).startswith(_TMP_ROOT + os.sep))

    def test_stale_roots_from_killed_runs_are_swept(self):
        base = tempfile.mkdtemp()
        old, new, other = (os.path.join(base, n) for n in ("crucible-tests-old", "crucible-tests-new", "someone-else"))
        for d in (old, new, other):
            os.makedirs(d)
        os.utime(old, (0, 0)); os.utime(other, (0, 0))
        _sweep_stale_roots(base)
        self.assertEqual(sorted(os.listdir(base)), ["crucible-tests-new", "someone-else"])


class TestIds(unittest.TestCase):
    def test_stable_across_wording_case(self):
        self.assertEqual(U.stable_id("a.js", "Off-by-one in loop!"), U.stable_id("a.js", "off by one in LOOP"))

    def test_differs_by_file(self):
        self.assertNotEqual(U.stable_id("a.js", "x"), U.stable_id("b.js", "x"))

    def test_collisions_get_suffix(self):
        fs = V.assign_ids([{"file": "a", "title": "same"}, {"file": "a", "title": "same"}])
        self.assertEqual(fs[1]["id"], fs[0]["id"] + "-2")


class TestDiffMath(unittest.TestCase):
    DIFF = """diff --git a/m.js b/m.js
index 1..2 100644
--- a/m.js
+++ b/m.js
@@ -1,3 +1,4 @@
 a
-b
+B
+console.log(x)
 c
\\ No newline at end of file
diff --git a/gone.js b/gone.js
deleted file mode 100644
--- a/gone.js
+++ /dev/null
@@ -1,1 +0,0 @@
-const k = "ghp_abcdefghijklmnopqrstuvwxyz0123"
diff --git a/test/fixtures/keys.js b/test/fixtures/keys.js
--- /dev/null
+++ b/test/fixtures/keys.js
@@ -0,0 +1,2 @@
+// fixture
+const k = "ghp_abcdefghijklmnopqrstuvwxyz0123"
"""

    def test_line_numbers_and_no_newline(self):
        f = D.parse(self.DIFF)[0]
        adds = [(t, n) for h in f["hunks"] for k, t, _o, n in h["lines"] if k == "+"]
        self.assertEqual(adds, [("B", 2), ("console.log(x)", 3)])
        ctx = [t for h in f["hunks"] for k, t, *_ in h["lines"] if k == " "]
        self.assertEqual(ctx, ["a", "c"])          # "\ No newline" is not a line

    def test_deleted_file_path_and_no_scan(self):
        files = D.parse(self.DIFF)
        self.assertTrue(files[1]["deleted"]); self.assertEqual(files[1]["path"], "gone.js")
        hits = D.scan(files)
        self.assertFalse([h for h in hits if h["file"] == "gone.js"])

    def test_fixture_secret_is_medium_debug_is_low(self):
        hits = {(h["file"], h["title"]): h for h in D.scan(D.parse(self.DIFF))}
        self.assertEqual(hits[("test/fixtures/keys.js", "Possible secret in added line")]["severity"], "medium")
        self.assertEqual(hits[("m.js", "Debug statement left in")]["line"], 3)

    def test_intended_console_output_is_not_a_debug_leftover(self):
        """DRG-146: every real-code fire was a build-script message or a tagged server log (ReviewBench
        simnaut_emdash_2); leftovers in product code, debugger;, pdb and print("DEBUG still fire."""
        quiet = [("i18n/build.ts", 'console.log("No tracked files found.");'),
                 ("app/api/oauth/route.ts", 'console.log("[OAuth] Setup complete: created admin user", id);'),
                 ("scripts/release.js", "console.log(`Publishing ${name}`);"),
                 ("packages/x/bench/run.ts", "console.log(results);"),
                 ("examples/basic/index.js", "console.log(room.state);"),
                 ("src/net.ts", "// console.log(packet);"),
                 ("app/views.py", '# print("DEBUG", row)'),
                 ("packages/core/scripts/gen.ts", "console.log(out);"),
                 ("packages/@scope/pkg/scripts/gen.ts", "console.log(out);"),
                 ("apps/web/scripts/seed.ts", "console.log(out);"),
                 ("README.md", "console.log(room.state);"),
                 ("src/a.ts", "// debugger;")]
        loud = [("src/frontend/Login.tsx", "console.log(res)"),
                ("packages/next/src/build/index.ts", "console.log(config);"),
                ("src/tools/parse.ts", "console.log(tokens);"),
                ("src/worker.js", "console.log( 'done' );"),
                ("scripts/release.js", "debugger;"),
                ("tools/gen.py", "breakpoint()"),
                ("app/views.py", 'print("DEBUG", row)'),
                ("src/a.ts", "console.log('[]', x);"),
                ("src/a.ts", "console.log('[DEBUG] x', x);"),
                ("src/a.ts", 'console.log("[" + JSON.stringify(x) + "]")'),
                ("src/a.ts", "console.log('[', a, ']')"),
                ("app/docs/[slug]/page.tsx", "console.log(res)"),
                ("pages/tools/index.tsx", "console.log(res)"),
                ("packages/@scope/docs/src/index.ts", "console.log(res)"),
                ("src/a.ts", "  #dump() { console.log(this.state) }")]
        for path, line in quiet + loud:
            diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,1 @@\n+{line}\n"
            fired = any(h["title"] == "Debug statement left in" for h in D.scan(D.parse(diff)))
            self.assertEqual(fired, (path, line) in loud, (path, line))

    def test_elided_example_key_is_not_a_secret(self):
        """ReviewBench run 2: two critical "Possible secret" findings were doc-comment placeholders."""
        diff = ("diff --git a/k.rs b/k.rs\n--- a/k.rs\n+++ b/k.rs\n@@ -1,0 +1,4 @@\n"
                '+///     SecretString::new("-----BEGIN PRIVATE KEY-----\\n..."),\n'
                '+/// let kp = KeyPair::new("ssh", SecretString::new("-----BEGIN OPENSSH PRIVATE KEY-----\u2026"))\n'
                '+const PEM: &str = "-----BEGIN RSA PRIVATE KEY-----\\nMIIEowIBAAKCAQEA7bq";\n'
                '+let k = "-----BEGIN EC PRIVATE KEY-----<your key here>";\n')
        hits = [h["line"] for h in D.scan(D.parse(diff)) if h["title"] == "Possible secret in added line"]
        self.assertEqual(hits, [3])

    def test_rust_test_files_grade_a_secret_as_test_code(self):
        """DRG-225: `tests.rs` / `*_tests.rs` are Rust test modules, so a key there is medium, not critical."""
        want = {"src/net/stun.rs": "critical", "src/net/contests.rs": "critical",
                "src/net/stun_tests.rs": "medium", "src/net/tests.rs": "medium", "tests.rs": "medium"}
        for path, sev in want.items():
            diff = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,1 @@\n"
                    '+    let key = "AKIA' 'IOSFODNN7EXAMPLE1";\n')  # split so this file holds no key
            hits = [h for h in D.scan(D.parse(diff)) if h["title"] == "Possible secret in added line"]
            self.assertEqual([(h["severity"], h["reachable_in_real_use"]) for h in hits], [(sev, sev == "critical")], path)

    def test_chunk_coverage_splits_big_file(self):
        big = "diff --git a/b.js b/b.js\n--- a/b.js\n+++ b/b.js\n" + "".join(
            f"@@ -{i},1 +{i},1 @@\n-x{i}\n+y{i}\n" for i in range(1, 400))
        chunks, unc = D.chunk(D.parse(big), max_chars=2000)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(unc, [])
        self.assertTrue(all(c["files"] == ["b.js"] for c in chunks))

    def test_review_order_ranks(self):
        want = {0: ["src/auth/login.ts", "packages/auth-x/src/routes/callback.ts", "app/middleware/session.py"],
                1: ["packages/admin/src/App.tsx", "src/routes/api/posts.ts", "tests/auth/test_login.py", "src/util.ts",
                    ".github/workflows/ci.yml", "src/user/.codex/AGENTS.md.template", "src/tokenizer.ts",
                    "templates/index.html", "templates/starter/src/a.ts",
                    "src/auth/session_tests.rs", "src/auth/tests.rs"],
                2: ["README.md", "docs/guide.md"],
                3: ["pnpm-lock.yaml", "demos/a/src/x.astro", ".changeset/x.md",
                    "dist/a.min.js", "server/package-lock.json"]}
        for rank, paths in want.items():
            for p in paths:
                self.assertEqual(D.review_rank(p), rank, p)

    def test_review_order_regroups_only_a_multi_pass_change(self):
        def diff(paths, body=1):
            return "".join(f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1,1 +1,1 @@\n-a\n+{'b' * body}\n"
                           for p in paths)
        paths = [".agents/skills/x/notes.md", "demos/site/a.ts", "packages/admin/src/a.ts",
                 "packages/auth-atproto/src/routes/login.ts", "pnpm-lock.yaml"]
        one, _ = D.chunk(D.parse(diff(paths)))
        self.assertEqual([c["files"] for c in one], [paths])               # fits one pass: path order, as before
        many, unc = D.chunk(D.parse(diff(paths, body=900)), max_chars=1000)
        self.assertEqual(unc, [])
        self.assertEqual([f for c in many for f in c["files"]],
                         ["packages/auth-atproto/src/routes/login.ts", "packages/admin/src/a.ts",
                          ".agents/skills/x/notes.md", "demos/site/a.ts", "pnpm-lock.yaml"])

    def test_region_touched(self):
        r = D.changed_old_ranges("diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -10,2 +10,3 @@\n x\n+y\n x\n")
        self.assertTrue(D.region_touched(r["a"], 12)); self.assertFalse(D.region_touched(r["a"], 30))

    def test_map_line(self):
        h = D.hunks_old_new("diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -5,1 +5,3 @@\n-x\n+y\n+y\n+y\n")["a"]
        self.assertEqual(D.map_line(h, 2), 2); self.assertIsNone(D.map_line(h, 5)); self.assertEqual(D.map_line(h, 10), 12)

    def test_formatting_only(self):
        d = "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1,1 +1,1 @@\n-foo( x )\n+foo(x)\n@@ -9,1 +9,1 @@\n-a\n+b\n"
        self.assertEqual(D.formatting_only_hunks(D.parse(d)), ["a:1"])

    def test_formatting_only_keeps_whitespace_inside_string_literals(self):
        # GitPython 7386a157 git/remote.py: the 4 -> 2 spaces inside the regex literal is the whole fix.
        d = ("diff --git a/r.py b/r.py\n--- a/r.py\n+++ b/r.py\n@@ -1,1 +1,1 @@\n"
             '-_re = re.compile(r"^ *(.) ([^ ]+)(    \\(.*\\)?$)?")\n'
             '+_re = re.compile(r"^ *(.) ([^ ]+)(  \\(.*\\)?$)?")\n'
             "@@ -5,1 +5,1 @@\n-msg = 'a b'\n+msg = 'a  b'\n"
             "@@ -9,1 +9,1 @@\n-x = `${a} b`\n+x = `${a}  b`\n"
             "@@ -12,1 +12,1 @@\n-s = \"it\\\" s\"\n+s = \"it\\\"  s\"\n")
        self.assertEqual(D.formatting_only_hunks(D.parse(d)), [])
        # Re-indenting or re-spacing code around a string is still churn.
        d = ("diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1,2 +1,2 @@\n"
             "-  foo( 'a b' , x )\n-  y='it''s'\n+    foo('a b', x)\n+    y = 'it''s'\n")
        self.assertEqual(D.formatting_only_hunks(D.parse(d)), ["a:1"])
        # An apostrophe in a comment leaves the quote open to the end of the line: spacing before it is still
        # churn, spacing after it is kept (hidden, never invented), and a real change is never flagged.
        d = ("diff --git a/c b/c\n--- a/c\n+++ b/c\n@@ -1,1 +1,1 @@\n-x = f( 1 )  # don't\n+x = f(1) # don't\n"
             "@@ -5,1 +5,1 @@\n-x = 1  # don't  go\n+x = 1  # don't go\n"
             "@@ -9,1 +9,1 @@\n-x = f(1)  # don't\n+x = f(2)  # don't\n")
        self.assertEqual(D.formatting_only_hunks(D.parse(d)), ["c:1"])


class TestBaseAndDirty(unittest.TestCase):
    def test_default_base_prefers_upstream(self):
        up = make_repo({"a.txt": "1\n"})
        work = tempfile.mkdtemp(prefix="crucible-clone-")
        sh(work, "git", "clone", "-q", up, "c")
        c = os.path.join(work, "c")
        sh(c, "git", "remote", "add", "upstream", up); sh(c, "git", "fetch", "-q", "upstream")
        self.assertEqual(U.default_base(c), "upstream/main")
        sh(c, "git", "remote", "remove", "upstream")
        self.assertEqual(U.default_base(c), "origin/main")

    def test_slug_follows_a_local_path_remote(self):
        # a review copy cloned from a local checkout: its origin is a path, and the path's last two parts are not an
        # owner/name (2026-11-18: /home/johnr/dev/upstream-card was filed as project "dev/upstream-card")
        up = make_repo({"a.txt": "1\n"})
        work = tempfile.mkdtemp(prefix="crucible-clone-")
        sh(work, "git", "clone", "-q", up, "c")
        c = os.path.join(work, "c")
        self.assertIsNone(U.upstream_slug(c))       # the source has no remote: nothing names a project
        self.assertEqual(U.project_key(c), "c")
        sh(up, "git", "remote", "add", "origin", "git@github.com:own/proj.git")
        self.assertEqual(U.upstream_slug(c), "own/proj")
        self.assertEqual(U.project_key(c), "own__proj")
        sh(c, "git", "remote", "set-url", "origin", "file://" + up)
        self.assertEqual(U.upstream_slug(c), "own/proj")
        sh(c, "git", "remote", "set-url", "origin", os.path.relpath(up, c))
        self.assertEqual(U.upstream_slug(c), "own/proj")
        # a path that isn't on this machine (a copy synced from another host) names nothing, not "dev/proj"
        sh(c, "git", "remote", "set-url", "origin", "/nowhere/dev/proj")
        self.assertIsNone(U.upstream_slug(c))
        sh(c, "git", "remote", "set-url", "origin", "/nowhere/go/src/github.com/own/proj")
        self.assertEqual(U.upstream_slug(c), "own/proj")
        # two checkouts that point at each other: stop, don't recurse forever
        sh(up, "git", "remote", "set-url", "origin", c)
        sh(c, "git", "remote", "set-url", "origin", up)
        self.assertIsNone(U.upstream_slug(c))
        # network URLs keep their old reading, GitHub or not
        for url, slug in (("https://github.com/own/proj.git", "own/proj"), ("ssh://git@gitlab.com/grp/proj", "grp/proj"),
                          ("git@gitlab.com:grp/proj.git", "grp/proj")):
            sh(c, "git", "remote", "set-url", "origin", url)
            self.assertEqual(U.upstream_slug(c), slug, url)

    def test_default_base_stale_origin_head(self):
        # origin/HEAD left on a feature branch deleted upstream (still fetched, never pruned): verify asks the remote
        up = make_repo({"a.txt": "1\n"})
        sh(up, "git", "checkout", "-q", "-b", "feat"); sh(up, "git", "commit", "-q", "--allow-empty", "-m", "f")
        sh(up, "git", "checkout", "-q", "main")
        work = tempfile.mkdtemp(prefix="crucible-clone-")
        sh(work, "git", "clone", "-q", up, "c")
        c = os.path.join(work, "c")
        sh(c, "git", "remote", "set-head", "origin", "feat")
        # a set-head to a branch the remote still has is deliberate and kept
        self.assertEqual(U.remote_head(c, "origin", "feat"), ("main", True))
        self.assertEqual(U.default_base(c, verify=True), "origin/feat")
        sh(up, "git", "branch", "-q", "-D", "feat")
        self.assertEqual(U.remote_head(c, "origin", "feat"), ("main", False))
        self.assertEqual(U.default_base(c), "origin/feat")
        said = []
        self.assertEqual(U.default_base(c, verify=True, log=said.append), "origin/main")
        self.assertIn("no longer has", said[0])
        # the remote's default isn't fetched: fail rather than diff against the wrong branch
        sh(c, "git", "update-ref", "-d", "refs/remotes/origin/main")
        with self.assertRaises(U.Failed):
            U.default_base(c, verify=True)
        # offline: the local symref is all there is, so it stands
        sh(c, "git", "remote", "set-url", "origin", os.path.join(work, "gone"))
        self.assertIsNone(U.remote_head(c, "origin", "feat"))
        self.assertEqual(U.default_base(c, verify=True), "origin/feat")

    def test_default_base_dangling_origin_head(self):
        # the symref target was pruned: fall through to the usual branch names instead of returning a dead ref
        up = make_repo({"a.txt": "1\n"})
        sh(up, "git", "branch", "feat")
        work = tempfile.mkdtemp(prefix="crucible-clone-")
        sh(work, "git", "clone", "-q", up, "c")
        c = os.path.join(work, "c")
        sh(c, "git", "remote", "set-head", "origin", "feat")
        sh(c, "git", "update-ref", "-d", "refs/remotes/origin/feat")
        self.assertEqual(U.default_base(c), "origin/main")

    def test_dirty_ignores_untracked(self):
        d = make_repo({"a.txt": "1\n"})
        open(os.path.join(d, "PR_DRAFT.md"), "w").write("x")
        self.assertFalse(U.is_dirty(d))
        open(os.path.join(d, "a.txt"), "w").write("2\n")
        self.assertTrue(U.is_dirty(d))


class TestReadiness(unittest.TestCase):
    def test_tests_touched(self):
        self.assertEqual(R.tests_touched(["src/a.js"])["status"], "fail")
        self.assertEqual(R.tests_touched(["src/a.js", "test/a.test.js"])["status"], "pass")
        self.assertEqual(R.tests_touched(["README.md"])["status"], "na")

    def test_tests_touched_rust_inline(self):
        def rs(path, *added, kind="+"):
            return {"path": path, "hunks": [{"new_start": 1, "lines": [(kind, t, None, 1) for t in added]}]}
        ok = lambda files: R.tests_touched([f["path"] for f in files], files)["status"]
        self.assertEqual(ok([rs("src/lib.rs", "fn f() {}")]), "fail")
        self.assertEqual(ok([rs("src/lib.rs", "fn f() {}", "#[cfg(test)]", "mod tests {")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "    #[test]", "    fn splits_char() {")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "    #[tokio::test]")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "    #[test_case(1)]")]), "pass")
        # a removed test, a test-named function without the attribute, or the attribute in a non-Rust file is no test
        self.assertEqual(ok([rs("src/lib.rs", "    #[test]", kind="-")]), "fail")
        self.assertEqual(ok([rs("src/lib.rs", "fn test_helper() {}", "#[testing_only]")]), "fail")
        self.assertEqual(ok([rs("src/a.py", "#[test]")]), "fail")
        self.assertEqual(ok([rs("src/a.rs", "fn f() {}"), rs("src/net/dpi/stun_tests.rs", "fn g() {}")]), "pass")
        self.assertEqual(R.tests_touched(["src/a.rs", "src/net/tests.rs"])["status"], "pass")
        self.assertEqual(R.tests_touched(["src/a.rs", "src/contests.rs"])["status"], "fail")
        self.assertEqual(ok([rs("src/lib.rs", "    #[rstest]")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "    #[test_log::test]")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", '#[cfg(all(test, feature = "x"))]')]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "#[cfg(all(unix, test))]")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", '#[cfg(all(not(target_os = "windows"), test))]')]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "    #[wasm_bindgen_test]")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs"), rs("src/net/mocks.rs", "#![cfg(test)]")]), "pass")
        self.assertEqual(ok([rs("src/lib.rs", "#[cfg( all( feature = \"x\" , test ) )]")]), "pass")
        for line in ("#[cfg(any(test, fuzzing))]", "#[cfg(not(test))]", "#[cfg(all(not(test), unix))]",
                     "#[cfg(all(unix, not(test)))]", "#[cfg(testing)]", '#[cfg(all(feature = "test"))]',
                     "#[cfg(all(unix, testing))]", "#[cfg(all(no_test))]", "#[cfg(all(unix, any(test, x)))]",
                     "#[cfg(all(not(windows), not(test)))]", "#![cfg_attr(not(test), no_std)]",
                     "#[cfg_attr(test, derive(Debug))]"):
            self.assertEqual(ok([rs("src/lib.rs", line)]), "fail", line)
        # the real readiness run goes through evaluate(), which must hand the parsed files on
        d = make_repo({"src/lib.rs": "fn f() {}\n"}, {"src/lib.rs": "fn f() {}\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}\n"})
        base = U.git(d, "merge-base", "main", "HEAD")
        out = R.evaluate(d, "t__rust", base, D.parse(U.git(d, "diff", f"{base}..HEAD")), offline=True)
        self.assertIn(("tests updated for behaviour change", "pass"), [(i["item"], i["status"]) for i in out["items"]])

    def test_issue_link(self):
        self.assertEqual(R.linked_issue("Fixes #1234"), 1234)
        self.assertEqual(R.linked_issue("see https://github.com/o/r/issues/77"), 77)
        self.assertIsNone(R.linked_issue("no link here"))

    def test_commit_style_and_changeset(self):
        d = make_repo({"commitlint.config.js": "module.exports={}\n", ".changeset/README.md": "x\n", "a.js": "1\n"},
                      {"a.js": "2\n"}, msg="updated stuff")
        base = U.git(d, "merge-base", "main", "HEAD")
        self.assertEqual(R.commit_style(d, base, ["updated stuff"])["status"], "fail")
        self.assertEqual(R.commit_style(d, base, ["fix(core): handle null"])["status"], "pass")
        self.assertEqual(R.changelog(d, ["a.js"])["status"], "fail")
        self.assertEqual(R.changelog(d, ["a.js", ".changeset/odd-cats.md"])["status"], "pass")

    def test_template_sections(self):
        d = make_repo({".github/PULL_REQUEST_TEMPLATE.md": "## Description\n\n## Testing\n"})
        self.assertEqual(R.check_draft(d, "## Description\nx")["status"], "fail")
        self.assertEqual(R.check_draft(d, "## Description\nx\n## Testing\nnpm test")["status"], "pass")

    def test_template_without_headings(self):
        # quickstart run on itsdangerous: a checklist-only template read "all 0 sections present"
        d = make_repo({".github/pull_request_template.md": "- [ ] Add tests\n- [ ] Add a changelog entry\n"})
        item = R.check_draft(d, "Fixes #1. " + "word " * 50)
        self.assertEqual((item["item"], item["status"]), ("PR description drafted", "pass"))
        self.assertIn("has no section headings to check", item["evidence"])
        self.assertEqual(R.check_draft(d, "Fixes #1.")["status"], "warn")

    def test_template_tracked_but_not_on_disk(self):
        # supabase/supabase #53101: a sparse checkout had no .github/ on disk, and readiness said "no PR template"
        d = make_repo({".github/pull_request_template.md": "## What kind of change\n\n## What is the current behavior\n",
                       "apps/docs/a.mdx": "x\n"})
        sh(d, "git", "sparse-checkout", "set", "apps/docs")
        self.assertFalse(os.path.exists(os.path.join(d, ".github")))
        self.assertEqual(R.template_text(d)[0], ".github/pull_request_template.md")
        item = R.check_draft(d, "## What kind of change\ndocs\n")
        self.assertEqual(item["status"], "fail")
        self.assertIn("What is the current behavior", item["evidence"])

    def test_template_name_any_case_and_location(self):
        for rel in ("Pull_Request_Template.md", "docs/PULL_REQUEST_TEMPLATE.md",
                    ".github/PULL_REQUEST_TEMPLATE/pull_request_template.md"):
            d = make_repo({rel: "## Summary\n"})
            self.assertEqual(R.template_text(d), (rel, "## Summary\n"), rel)
        # .github wins over the root, as on GitHub
        d = make_repo({"pull_request_template.md": "## Root\n", ".github/pull_request_template.md": "## Hub\n"})
        self.assertEqual(R.template_text(d)[0], ".github/pull_request_template.md")
        # falsifiers: near-miss names and other templates are not the PR template
        d = make_repo({".github/pull_request_template.md.bak": "## A\n", ".github/ISSUE_TEMPLATE/bug.md": "## B\n",
                       "src/pull_request_template.md": "## C\n"})
        self.assertEqual(R.template_text(d), (None, ""))
        self.assertEqual(R.check_draft(d, "x" * 300)["status"], "pass")
        # run from a subdirectory of the work tree: listing and reading both resolve against that directory
        d = make_repo({"pkg/.github/pull_request_template.md": "## Sub\n", ".github/pull_request_template.md": "## Top\n"})
        os.remove(os.path.join(d, "pkg/.github/pull_request_template.md"))
        self.assertEqual(R.template_text(os.path.join(d, "pkg")), (".github/pull_request_template.md", "## Sub\n"))
        # a directory that isn't a git repo still works from disk
        d = tempfile.mkdtemp(prefix="crucible-nogit-")
        os.makedirs(os.path.join(d, ".github"))
        open(os.path.join(d, ".github", "PULL_REQUEST_TEMPLATE.md"), "w").write("## X\n")
        self.assertEqual(R.template_text(d)[0], ".github/PULL_REQUEST_TEMPLATE.md")



def _po(entries, refs_at=1):
    """A catalog from (msgid, msgstr, flags) tuples; refs_at shifts every `#:` source line, like a refactor would."""
    out = ['msgid ""', 'msgstr ""', '"Content-Type: text/plain; charset=UTF-8\\n"', ""]
    for i, (mid, mstr, flags) in enumerate(entries):
        if flags == "obsolete":
            out += [f'#~ msgid "{mid}"', f'#~ msgstr "{mstr}"', ""]
            continue
        out.append(f"#: app/ui.py:{refs_at + i}")
        if flags:
            out.append(f"#, {flags}")
        out += [f'msgid "{mid}"', f'msgstr "{mstr}"', ""]
    return "\n".join(out)


FILLER = [(f"Plain label {i}", f"Etiquette {i}", "") for i in range(120)]
OLD_PO = _po(FILLER + [("Open <b>file</b>", "Ouvrir <b>fichier</b", ""),          # broken, and the change fixes it
                       ("See <a href='x'>docs</a>", "Voir <a href='x'>docs<a>", ""),   # broken, only references move
                       ("Saved %s", "Enregistré %s", ""),
                       ("Gone soon", "Bientôt parti", "")])
NEW_PO = _po(FILLER + [("Open <b>file</b>", "Ouvrir <b>fichier</b>", ""),
                       ("See <a href='x'>docs</a>", "Voir <a href='x'>docs<a>", ""),
                       ("Saved %s", "Enregistré %s", ""),
                       ("Brand new", "", ""),
                       ("Saved %d files", "Enregistré %s", "fuzzy"),
                       ("Gone soon", "Bientôt parti", "obsolete")], refs_at=7)


class TestCatalogDigest(unittest.TestCase):
    """A msgmerge refresh is thousands of bookkeeping lines (Lutris #6952: 31 of 33 chunks, $19.45); the digest
    keeps what a reviewer can judge and still shows the entry where that review's real catch was."""

    def _files(self, old, new, path="po/fr.po"):
        repo = make_repo({path: old}, {path: new})
        return repo, D.parse(sh(repo, "git", "diff", "--unified=5", "main..HEAD"))

    def test_parse_entries(self):
        text = ('msgctxt "menu"\nmsgid "File"\nmsgstr "Fichier"\n#, fuzzy\nmsgid "One"\nmsgid_plural "Many"\n'
                'msgstr[0] "Un"\nmsgstr[1] "Plusieurs"\n\n#~ msgid "Old"\n#~ msgstr "Vieux"\n\nmsgid ""\n"wrap"\n'
                '"ped"\nmsgstr "x"\n')
        e = C.parse(text)
        self.assertEqual([x["key"] for x in e], [("menu", "File", None), (None, "One", "Many"), (None, "Old", None),
                                                 (None, "wrapped", None)])
        self.assertEqual(e[1]["strs"], ["Un", "Plusieurs"])            # no blank line between entries 1 and 2
        self.assertTrue(e[1]["fuzzy"]); self.assertFalse(e[0]["fuzzy"])
        self.assertTrue(e[2]["obsolete"]); self.assertEqual((e[3]["start"], e[3]["end"]), (13, 16))

    def test_refresh_is_digested(self):
        repo, files = self._files(OLD_PO, NEW_PO)
        self.assertTrue(C.should_digest(files[0]))
        new_lines = NEW_PO.split("\n")
        got = C.digest_files(files, lambda p: OLD_PO, lambda p: NEW_PO)
        self.assertEqual(got, ["po/fr.po"])
        t = files[0]["text"]
        self.assertNotIn("#: app/ui.py", t)                             # the bookkeeping is gone
        self.assertNotIn("Plain label 5", t)                            # touched plain text: counted, not shown
        self.assertIn('- msgstr "Ouvrir <b>fichier</b"', t)              # the edit, old and new
        self.assertIn('+ msgstr "Ouvrir <b>fichier</b>"', t)
        m = re.search(r"^L(\d+) msgid \"See <a", t, re.M)                 # the Lutris fr.po:2870 shape stays
        self.assertTrue(m, t)
        self.assertIn("See <a", "\n".join(new_lines[int(m.group(1)) - 1:int(m.group(1)) + 2]))  # L is a real line
        self.assertIn('msgid "Saved %s"', t)                            # placeholders can fail at runtime
        self.assertIn("120 touched entries whose translation is unchanged plain text", t)
        self.assertIn("1 touched entries without a translation", t)
        self.assertIn("1 new fuzzy guesses", t); self.assertNotIn("Saved %d files", t)
        self.assertIn("1 entries now obsolete", t)
        self.assertLess(len(t), len(sh(repo, "git", "diff", "main..HEAD")) / 3)

    def test_falsifiers_left_as_a_diff(self):
        from unittest import mock
        # a hand edit to a catalog is small: reviewed as the plain diff it is
        _, small = self._files(OLD_PO, OLD_PO.replace("Ouvrir <b>fichier</b", "Ouvrir <b>fichier</b>"))
        self.assertFalse(C.should_digest(small[0]))
        self.assertEqual(C.digest_files(small, lambda p: OLD_PO, lambda p: NEW_PO), [])
        self.assertIn("@@ -", small[0]["text"])                          # still the raw diff
        # a big change to anything that isn't a catalog is code
        _, code = self._files(OLD_PO, NEW_PO, path="po/fr.py")
        self.assertEqual(C.digest_files(code, lambda p: OLD_PO, lambda p: NEW_PO), [])
        # the opt-out
        _, big = self._files(OLD_PO, NEW_PO)
        with mock.patch.dict(os.environ, {"CRUCIBLE_CATALOG_DIGEST": "0"}):
            self.assertEqual(C.digest_files(big, lambda p: OLD_PO, lambda p: NEW_PO), [])
        self.assertIn("#: app/ui.py", big[0]["text"])

    def test_new_catalog_is_all_edits(self):
        repo = make_repo({"README": "x\n"}, {"po/de.po": NEW_PO})
        files = D.parse(sh(repo, "git", "diff", "--unified=5", "main..HEAD"))
        self.assertTrue(files[0]["added"])
        C.digest_files(files, lambda p: self.fail("no old side for an added file"), lambda p: NEW_PO)
        self.assertIn("translations this change edits (old `-`, new `+`): 124", files[0]["text"])   # header + 123

    def test_threshold_boundary(self):
        # 199 changed lines stay a diff, 200 are digested (added + removed, as the diff counts them)
        def files(n):
            old = "\n".join(f'msgid "s{i}"\nmsgstr "t{i}"\n' for i in range(n)) + "\n"
            new = old.replace('msgstr "t', 'msgstr "u')
            return self._files(old, new)[1]
        self.assertFalse(C.should_digest(files(99)[0]))     # 99 removed + 99 added = 198
        self.assertTrue(C.should_digest(files(100)[0]))     # 200

    def test_cleared_translation_is_an_edit(self):
        old = OLD_PO
        new = OLD_PO.replace('msgstr "Enregistré %s"', 'msgstr ""').replace("app/ui.py:", "app/main.py:")
        _, files = self._files(old, new)
        C.digest_files(files, lambda p: old, lambda p: new)
        self.assertIn('- msgstr "Enregistré %s"', files[0]["text"])
        self.assertIn('+ msgstr ""', files[0]["text"])

    def test_template_lists_new_msgids(self):
        old = _po([(f"Label {i}", "", "") for i in range(120)])
        new = _po([(f"Label {i}", "", "") for i in range(120)] + [("Saved <b>%s</b>", "", "")], refs_at=9)
        _, files = self._files(old, new, path="po/app.pot")
        self.assertEqual(C.digest_files(files, lambda p: old, lambda p: new), ["po/app.pot"])
        t = files[0]["text"]
        self.assertIn("msgids new to this template: 1", t)
        self.assertIn('msgid "Saved <b>%s</b>"', t); self.assertNotIn('msgid "Label 3"', t)
        self.assertNotIn("msgstr", t.split("]\n", 2)[-1])                 # no empty msgstr rows in a template

    def test_long_string_not_cut(self):
        long_fr = "x" * 600 + " <a href='y'>lien<a>"
        old = OLD_PO.replace("Voir <a href='x'>docs<a>", long_fr)
        new = NEW_PO.replace("Voir <a href='x'>docs<a>", long_fr)
        _, files = self._files(old, new)
        C.digest_files(files, lambda p: old, lambda p: new)
        self.assertIn("lien<a>", files[0]["text"])

    def test_long_entries_never_overflow_a_chunk(self):
        # 25 paragraph-length edits made one ~92k block (> the 45k chunk), truncated and left uncovered
        entries = [(f"<b>{i}</b> " + "w" * 1200, f"<b>{i}</b " + "v" * 1200, "") for i in range(120)]
        old, new = _po(entries), _po([(m, s.replace("</b ", "</b> "), f) for m, s, f in entries])
        _, files = self._files(old, new)
        self.assertEqual(C.digest_files(files, lambda p: old, lambda p: new), ["po/fr.po"])
        chunks, uncovered = D.chunk(files)
        self.assertEqual(uncovered, []); self.assertNotIn("truncated", "".join(c["text"] for c in chunks))
        self.assertEqual(sum(c["text"].count("\nL") for c in chunks), 120)
        self.assertTrue(all(c["text"].count("translations this change edits") for c in chunks))  # title per chunk

    def test_absurd_string_cut_visibly(self):
        self.assertTrue(C._show("x" * 4005).endswith("…[5 more chars, open the file]"))
        self.assertEqual(C._show("a\nb"), "a\\nb")

    def test_template_header_edit_shows_both_sides(self):
        hdr = 'msgid ""\nmsgstr ""\n"POT-Creation-Date: {}\\n"\n\n'
        body = "".join(f'#: a.py:{{}}\nmsgid "L{i}"\nmsgstr ""\n\n' for i in range(120))
        old = hdr.format("2026-01-01") + body.format(*range(120))
        new = hdr.format("2026-11-08") + body.format(*range(5, 125))
        _, files = self._files(old, new, path="po/app.pot")
        C.digest_files(files, lambda p: old, lambda p: new)
        t = files[0]["text"]
        self.assertIn('- msgstr "POT-Creation-Date: 2026-01-01\\n"', t)
        self.assertIn('+ msgstr "POT-Creation-Date: 2026-11-08\\n"', t)

    def test_plural_rendered(self):
        old = _po(FILLER) + '\n#: a.py:1\nmsgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] "%d fichier"\nmsgstr[1] "%d fichier"\n'
        new = _po(FILLER, refs_at=3) + '\n#: a.py:1\nmsgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] "%d fichier"\nmsgstr[1] "%d fichiers"\n'
        _, files = self._files(old, new)
        C.digest_files(files, lambda p: old, lambda p: new)
        self.assertIn('msgid_plural "%d files"', files[0]["text"])
        self.assertIn('+ msgstr "%d fichiers"', files[0]["text"])

    def test_big_digest_is_split_into_chunks(self):
        entries = [(f"Open <b>file {i}</b>", f"Ouvrir <b>fichier {i}</b", "") for i in range(1500)]
        old, new = _po(entries), _po([(m, s + ">", f) for m, s, f in entries])
        _, files = self._files(old, new)
        C.digest_files(files, lambda p: old, lambda p: new)
        self.assertGreater(len(files[0]["text"]), 45000)
        chunks, uncovered = D.chunk(files)
        self.assertGreater(len(chunks), 1); self.assertEqual(uncovered, [])
        self.assertTrue(all(len(c["text"]) <= 45000 + 2000 for c in chunks), [len(c["text"]) for c in chunks])
        self.assertEqual(sum(c["text"].count("\nL") for c in chunks), 1500)   # every edited entry, once

    def test_run_review_verifies_the_default_base_unless_offline(self):
        # DRG-237 self-review CR-776b440f: the stale origin/HEAD check only helps if run_review asks for it
        from unittest import mock
        repo = make_repo({"a.txt": "1\n"})
        seen = []

        class Stop(Exception):
            pass

        def fake(r, verify=False, log=None):
            seen.append(verify)
            raise Stop
        with mock.patch.object(V, "default_base", fake):
            for kw in ({}, {"offline": True}, {"lens": True}):
                with self.assertRaises(Stop):
                    V.run_review(repo, None, skip_checks=True, log=lambda *_: None, **kw)
        self.assertEqual(seen, [True, False, False])

    def test_run_review_sends_the_digest(self):
        from unittest import mock
        repo = make_repo({"po/fr.po": OLD_PO, "app.py": "x = 1\n"}, {"po/fr.po": NEW_PO, "app.py": "x = 2\n"})
        prompts = []

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                prompts.append(prompt)
                return {"summary": "ok", "findings": []}, 0.01
            return {"keep": True, "severity": "low", "method": "read", "actions": "", "evidence": "", "confidence": "high"}, 0
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            r = U.read_json(os.path.join(d, "review.json"))
            report = V.report(r, {})
        sent = "\n".join(prompts)
        self.assertIn("is a gettext catalog", sent); self.assertNotIn("#: app/ui.py", sent)
        self.assertIn("+x = 2", sent)                                   # code next to it is still a diff
        self.assertEqual(r["coverage"]["digested"], ["po/fr.po"]); self.assertTrue(r["coverage"]["complete"])
        self.assertIn("catalogs read as a digest of their entries: po/fr.po", report)
        self.assertEqual(r["crucible_sha"], U.crucible_build())     # which build made it, not the PR head
        self.assertRegex(r["crucible_sha"], r"^([0-9a-f]{40}(-dirty)?|v\d+\.\d+\.\d+)$")
        self.assertNotEqual(r["crucible_sha"].split("-")[0], r["sha"])


class TestCIMatrix(unittest.TestCase):
    # three-mesh-bvh's real node.js.yml: #959 was GREEN locally on three 0.185 and failed CI on 0.159.0
    BVH_WF = ("jobs:\n  build:\n    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        node-version: [24.x]\n"
              "        three-version: [0.159.0, 0.168.0, latest]\n\n    steps:\n    - run: npm ci\n"
              "    - run: npm install three@${{ matrix.three-version }}\n    - run: npm test\n")

    def bvh_repo(self, installed="0.185.0", workflow=None):
        files = {"package.json": json.dumps({"peerDependencies": {"three": ">= 0.159.0"},
                                             "devDependencies": {"three": "^0.185.0", "@types/node": "^20"}}),
                 ".github/workflows/node.js.yml": workflow or self.BVH_WF, "src/a.js": "1\n"}
        if installed:
            files["node_modules/three/package.json"] = json.dumps({"name": "three", "version": installed})
        return make_repo(files)

    def test_matrix_axes_parsing(self):
        wf = ("strategy:\n  matrix:  # versions\n    django-version:\n      - '4.2'  # LTS\n      - \"5.0\"\n"
              "    os: [ubuntu-latest, macos-latest]\n    include:\n      - django-version: '3.2'\n"
              "    py: ${{ fromJSON(needs.x.outputs.py) }}\n    exp: [\"${{ inputs.v }}\", '1']\n"
              "  fail-fast: false\nother:\n  matrix: ${{ fromJSON(x) }}\n")
        self.assertEqual(R.matrix_axes(wf), {"django-version": ["4.2", "5.0"], "os": ["ubuntu-latest", "macos-latest"],
                                             "exp": ["1"]})
        # indentless block list (dash at the key's indent) and a flow list split over lines
        wf2 = ("    matrix:\n      three-version:\n      - 0.159.0\n      - latest\n      node: [\n        # oldest LTS first\n        18,  # old\n"
               "        20\n      ]\n      include:\n      - three-version: 0.150.0\n    steps: []\n")
        self.assertEqual(R.matrix_axes(wf2), {"three-version": ["0.159.0", "latest"], "node": ["18", "20"]})

    def test_bvh_959_warns_with_untested_versions(self):
        d = self.bvh_repo()
        it = R.ci_matrix(d, ["src/a.js"])
        self.assertEqual(it["status"], "warn", it)
        self.assertIn("three 0.159.0, three 0.168.0;", it["evidence"])
        self.assertIn("three 0.185.0", it["evidence"])
        self.assertIn("`npm install --no-save three@0.159.0`", it["evidence"])
        self.assertNotIn("waive", it["evidence"])  # warn items can't be waived (only fail items are)
        newest_first = self.BVH_WF.replace("[0.159.0, 0.168.0, latest]", "[latest, 0.168.0, 0.159.0]")
        self.assertIn("three@0.159.0`", R.ci_matrix(self.bvh_repo(workflow=newest_first), ["src/a.js"])["evidence"])
        self.assertNotIn("latest", it["evidence"])  # a floating value is the installed release
        sh(d, "git", "checkout", "-qb", "fix"); open(os.path.join(d, "src/a.js"), "w").write("2\n")
        sh(d, "git", "commit", "-qam", "x")
        rep = R.evaluate(d, "o__r", "main", [{"path": "src/a.js", "hunks": []}], offline=True)
        self.assertIn(("CI dependency matrix tried locally", "warn"), [(i["item"], i["status"]) for i in rep["items"]])
        no_install = R.ci_matrix(self.bvh_repo(installed=None), ["test/a.test.js"])  # tests ran on another machine
        self.assertEqual(no_install["status"], "warn")
        self.assertIn("no local install of three", no_install["evidence"])

    def test_falsifiers_stay_quiet(self):
        # the oldest version is the installed one and the rest float: nothing untested
        wf = self.BVH_WF.replace("[0.159.0, 0.168.0, latest]", "['0.159', latest]")
        self.assertEqual(R.ci_matrix(self.bvh_repo(installed="0.159.0", workflow=wf), ["src/a.js"])["status"], "pass")
        # docs-only change, runtime/os axes only (node-version, os: not declared dependencies), one-value axis
        self.assertEqual(R.ci_matrix(self.bvh_repo(), ["README.md"])["status"], "na")
        runtime = "jobs:\n  t:\n    strategy:\n      matrix:\n        node-version: [18, 20, 22]\n        os: [a, b]\n"
        self.assertEqual(R.ci_matrix(self.bvh_repo(workflow=runtime), ["src/a.js"])["status"], "na")
        # a runtime axis is never a package, even when a scoped package shares the name (@sentry/node, node: dep)
        sentry = make_repo({"package.json": json.dumps({"dependencies": {"@sentry/node": "^8", "node": "^20"}}),
                            "node_modules/node/package.json": json.dumps({"version": "20.1.0"}),
                            ".github/workflows/ci.yml": runtime})
        self.assertEqual(R.ci_matrix(sentry, ["src/a.js"])["status"], "na")
        one = self.BVH_WF.replace("[0.159.0, 0.168.0, latest]", "[0.159.0]")
        self.assertEqual(R.ci_matrix(self.bvh_repo(workflow=one), ["src/a.js"])["status"], "na")

    def test_matrix_axes_unterminated_flow_list(self):
        wf = "  matrix:\n    three-version: [0.159.0,\n  steps:\n    - run: x\n    matrix:\n      a: [1, 2]\n"
        self.assertEqual(R.matrix_axes(wf), {"a": ["1", "2"]})  # the broken list is dropped, the next block still read
        dedented = "  matrix:\n    py: ['3.10',\n# 3.11 is flaky upstream\n      '3.12']\n"  # a column-0 comment isn't the end
        self.assertEqual(R.matrix_axes(dedented), {"py": ["3.10", "3.12"]})

    def test_oldest_per_dependency(self):
        d = make_repo({"package.json": json.dumps({"devDependencies": {"three": "^0.185.0"}}),
                       "requirements.txt": "Django\n",
                       "node_modules/three/package.json": json.dumps({"version": "0.185.0"}),
                       ".github/workflows/ci.yml": "jobs:\n  t:\n    strategy:\n      matrix:\n"
                                                   "        three-version: [latest, 0.168.0, 0.159.0]\n"
                                                   "        django-version: ['3.10', '3.9']\n"})
        ev = R.ci_matrix(d, ["src/a.js"])["evidence"]
        self.assertIn("(`npm install --no-save three@0.159.0`; `pip install 'Django==3.9'`)", ev)  # 3.9 < 3.10
        self.assertIn("local checks used three 0.185.0", ev)

    @unittest.skipIf(sys.version_info < (3, 11), "pyproject is read with tomllib (3.11+)")
    def test_pyproject_dependency(self):
        d = make_repo({"pyproject.toml": "[project]\nname = 'x'\ndependencies = ['numpy>=1.24']\n"
                                         "[project.optional-dependencies]\ndev = ['pytest']\n",
                       ".github/workflows/ci.yml": "jobs:\n  t:\n    strategy:\n      matrix:\n"
                                                   "        numpy-version: ['1.24', '2.1']\n",
                       "x.py": "1\n"})
        self.assertEqual(set(R.declared_deps(d)), {"numpy", "pytest"})
        it = R.ci_matrix(d, ["x.py"])
        self.assertEqual(it["status"], "warn")
        self.assertIn("pip install 'numpy==1.24'", it["evidence"])

    def test_python_dependency_axis(self):
        d = make_repo({"requirements-dev.txt": "# dev\nDjango>=4.2\n-e .\n",
                       ".github/workflows/ci.yml": "jobs:\n  t:\n    strategy:\n      matrix:\n"
                                                   "        python-version: ['3.10', '3.13']\n"
                                                   "        django-version: ['4.2', '5.0']\n",
                       ".venv/lib/python3.13/site-packages/django-5.0.1.dist-info/METADATA": "x\n",
                       "app/views.py": "x = 1\n"})
        it = R.ci_matrix(d, ["app/views.py"])
        self.assertEqual(it["status"], "warn", it)
        self.assertIn("Django 4.2;", it["evidence"])
        self.assertNotIn("5.0;", it["evidence"])  # 5.0.1 installed covers 5.0
        self.assertIn("pip install 'Django==4.2'", it["evidence"])


class TestDraftSplit(unittest.TestCase):
    # shaped like a real draft: metadata preamble, Title/Body sections, then the author's notes after a rule
    NOTED = ("# PR draft (not opened, not pushed)\n\n> Before opening, file the issue at the bottom; see #999.\n\n"
             "## Title\n\n`fix(postgrest): send Date args as ISO 8601`\n\n## Body\n\n## 🔍 Description\n\n"
             "Fixes #42.\n\n```md\n## Explain it to me\n```\n\nTested with `npm test`.\n\n---\n\n"
             "## Explain it to me (Q&A prep)\n\n" + "- why? because. " * 300 + "\n\n## Issue to file first\n\nBody #7\n")

    def test_split_noted_draft(self):
        d = R.split_draft(self.NOTED)
        self.assertEqual(d["title"], "fix(postgrest): send Date args as ISO 8601")
        self.assertTrue(d["body"].startswith("## 🔍 Description"), d["body"][:40])
        self.assertIn("## Explain it to me\n```", d["body"])  # a heading inside a code fence is not a boundary
        self.assertTrue(d["body"].endswith("Tested with `npm test`."), d["body"][-40:])
        self.assertTrue(d["notes"].startswith("# PR draft (not opened, not pushed)"))  # preamble kept as notes
        self.assertIn("\n\n## Explain it to me (Q&A prep)", d["notes"])
        self.assertIn("## Title\n\n`fix(postgrest)", d["notes"])
        self.assertNotIn("## Body", d["notes"])
        self.assertNotIn("#999", d["body"])

    def test_leading_title_line_is_the_title(self):
        # the lanes' layout (heroic-6053): `TITLE: ...` first, then the body
        d = R.split_draft("TITLE: fix: keep the wine prefix\n\n## Summary\n\nFixes #6053.\n")
        self.assertEqual((d["title"], d["title_line"]), ("fix: keep the wine prefix", 1))
        self.assertEqual(d["body"], "## Summary\n\nFixes #6053.")
        self.assertNotIn("TITLE:", d["body"])
        self.assertEqual(R.split_draft("Body mentions TITLE: here\n")["title"], "")   # only a first-line marker counts

    def test_plain_drafts_unchanged(self):
        d = R.split_draft("# WebGPUBackend: Fix timestamps.\n\n**Description**\n\nFixes #1.\n")
        self.assertEqual((d["title"], d["notes"]), ("WebGPUBackend: Fix timestamps.", ""))
        self.assertEqual(d["body"], "\n**Description**\n\nFixes #1.\n".strip("\n"))
        self.assertEqual(R.split_draft("just a body\n\n## Out of scope\nfollow-up")["notes"], "")
        self.assertEqual(R.split_draft("body\n<!-- crucible: notes -->\nmine")["notes"], "mine")

    def test_nested_fences_and_notes_before_body(self):
        tilde = "# T\n\n~~~\n```\n~~~\n\n## Explain it to me\nprivate\n"
        self.assertEqual(R.split_draft(tilde)["notes"], "## Explain it to me\nprivate")
        four = "# T\n\n````md\n```md\n## Explain it to me\n```\n````\nreal body end\n"
        d = R.split_draft(four)
        self.assertEqual(d["notes"], "")
        self.assertTrue(d["body"].endswith("real body end"))
        pre = "# Draft\n\n> file the issue first\n\n## Body\nFixes #5.\n\n## Explain it to me\nx\n"
        d = R.split_draft(pre)
        self.assertEqual((d["title"], d["body"]), ("", "Fixes #5."))  # an H1 above `## Body` is a label, not the title
        self.assertEqual(d["notes"], "# Draft\n\n> file the issue first\n\n## Explain it to me\nx")  # preamble kept

    def test_body_heading_inside_notes_is_ignored(self):
        t = "# T\n\nReal body, Fixes #3.\n\n## Issue to file first\n\n## Title\nbug\n\n## Body\nissue text #9\n"
        d = R.split_draft(t)
        self.assertEqual((d["title"], d["body"]), ("T", "Real body, Fixes #3."))
        self.assertEqual(R.linked_issue(R.submitted_text(t)), 3)

    def test_notes_heading_must_open_the_heading(self):
        body = "# T\n\n## Handling the DO NOT SUBMIT lint marker\nx\n\n### Why not an issue to file later?\ny\n"
        self.assertEqual(R.split_draft(body)["notes"], "")
        d = R.split_draft("# T\n\nb\n\n## 📝 Explain it to me\nn\n")
        self.assertEqual((d["notes"], d["notes_line"]), ("## 📝 Explain it to me\nn", 5))

    def test_inline_triple_backticks_dont_open_a_fence(self):
        d = R.split_draft("# T\n\n```foo``` is now handled.\n\n## Explain it to me\nprivate\n")
        self.assertEqual(d["notes"], "## Explain it to me\nprivate")

    def test_preamble_above_title_without_body_heading(self):
        d = R.split_draft("# PR draft\n\n> file the issue first\n\n## Title\nfix: y\n\nBody.\n")
        self.assertEqual((d["title"], d["body"]), ("fix: y", "Body."))
        self.assertEqual(d["notes"], "# PR draft\n\n> file the issue first")

    def test_title_section_without_body_heading(self):
        d = R.split_draft("## Title\nfix: timestamps\n\n## Summary\nFixes #1.\n")
        self.assertEqual((d["title"], d["body"]), ("fix: timestamps", "## Summary\nFixes #1."))

    def test_heading_level_bounds_in_split_draft(self):
        # `#{1,4}` in BODY/TITLE/NOTES_HEAD_RX: levels 1 and 4 are headings, 5 and an indented bare word aren't
        # (off line 1: a leading `# Body` would also pass as a `# Title` line with the same body after it)
        for body, want in (("pre\n# Body\nx\n", "x"), ("#### Body\nx\n", "x"),
                           ("##### Body\nx\n", "##### Body\nx"), (" Body\nx\n", " Body\nx")):
            self.assertEqual(R.split_draft(body)["body"], want, body)
        for draft, want in (("# Title\nfix: y\n\nB.\n", "fix: y"), ("#### Title\nfix: y\n\nB.\n", "fix: y"),
                            ("##### Title\nfix: y\n\nB.\n", ""), (" Title\nfix: y\n\nB.\n", "")):
            self.assertEqual(R.split_draft(draft)["title"], want, draft)
        for head, notes in (("# Explain it to me", True), ("#### Explain it to me", True),
                            ("##### Explain it to me", False), (" Explain it to me", False)):
            self.assertEqual(R.split_draft(f"# T\n\nb\n\n{head}\nn\n")["notes"], f"{head}\nn" if notes else "", head)

    def test_heading_level_bounds_in_template_and_style(self):
        txt = "# One\n\n#### Four\n\n##### Five\n\n Zero\n"
        self.assertEqual(R.template_headings(make_repo({".github/PULL_REQUEST_TEMPLATE.md": txt}))[1], ["One", "Four"])
        self.assertEqual(S.HEADING_RX.findall(txt), ["One", "Four"])   # learn's common_headings and ai_tells read it

    def test_polish_drops_the_title_block_at_heading_levels_1_to_4_only(self):
        # style.polish strips the `#{1,4} Title` block it already put on top from the carried notes
        cases = (("# Title\nfix a\n\n## Body\nFixes #1.\n", None),
                 ("#### Title\nfix a\n\n## Body\nFixes #1.\n", None),
                 ("# fix a\n\nFixes #1.\n\n## Explain it to me\n##### Title\nfix a\n", "##### Title\nfix a"),
                 ("# fix a\n\nFixes #1.\n\n## Explain it to me\n Title\nfix a\n", " Title\nfix a"))
        orig = S.claude
        S.claude = lambda *a, **k: ({"title": "fix a", "body": "Fixes #1.", "removed": [], "kept_facts": []}, 0.0)
        try:
            for draft, kept in cases:
                d = make_repo({"a.js": "1\n"})
                open(os.path.join(d, "PR_DRAFT.md"), "w").write(draft)
                S.polish(d, "t__polish_hbound", log=lambda *_: None)
                txt = open(os.path.join(d, "PR_DRAFT.polished.md")).read()
                if kept is None:
                    self.assertNotIn("Title", txt.split("\n", 1)[1], draft)
                else:
                    self.assertIn(kept, txt, draft)
        finally:
            S.claude = orig

    def test_notes_dont_drive_findings(self):
        style = {"body": {"median_words": 60, "pct_with_emoji": 50, "pct_with_headings": 60,
                          "common_headings": ["description"]}}
        self.assertIn("length", {k for k, _ in S.ai_tells(self.NOTED, style)})  # the old behaviour
        self.assertEqual(S.ai_tells(R.submitted_text(self.NOTED), style), [])
        self.assertEqual(R.linked_issue(R.submitted_text(self.NOTED)), 42)

    def test_template_headings_allowed(self):
        style = {"body": {"median_words": 400, "pct_with_emoji": 50, "pct_with_headings": 40,
                          "common_headings": ["description", "breaking changes"]}}
        body = "## 🔍 Description\nx\n## 📸 Screenshots/Examples\nx\n## 🔄 Breaking changes\nno\n## 📋 Checklist\n- [x]\n" \
               "## 📝 Additional notes\nnone\n"
        self.assertIn("headings", {k for k, _ in S.ai_tells(body, style)})
        tpl = ["🔍 Description", "📸 Screenshots/Examples", "🔄 Breaking changes", "📋 Checklist", "📝 Additional notes"]
        self.assertEqual(S.ai_tells(body, style, tpl), [])
        self.assertEqual(S.norm_heading("🔄 Breaking changes:"), "breaking changes")
        # a template alone is no evidence that other headings are unusual
        self.assertEqual(S.ai_tells("## A\n## B\n## C\n", {}, ["Description"]), [])

    def test_style_check_uses_template_and_submitted_part(self):
        tpl = "## 🔍 Description\n\n## 📸 Screenshots\n\n## 🔄 Breaking changes\n\n## 📋 Checklist\n"
        d = make_repo({".github/PULL_REQUEST_TEMPLATE.md": tpl})
        style = {"body": {"median_words": 60, "pct_with_emoji": 50, "pct_with_headings": 60, "common_headings": ["testing"]}}
        draft = ("# Fix a\n\n## 🔍 Description\nFixes #1, tested with npm test.\n\n## 📸 Screenshots\nnone\n\n"
                 "## 🔄 Breaking changes\nnone\n\n## 📋 Checklist\n- [x] tests\n\n## Explain it to me\n" + "why " * 500)
        kinds = {x["title"] for x in S.check(d, "HEAD", [], "PR_DRAFT.md", R.submitted_text(draft), style)}
        self.assertEqual(kinds, set())
        self.assertTrue(S.check(d, "HEAD", [], "PR_DRAFT.md", draft, style))  # the raw file would be flagged

    def test_evaluate_reads_only_the_submitted_part(self):
        d = make_repo({"a.js": "1\n"}, {"a.js": "2\n"})
        open(os.path.join(d, "PR_DRAFT.md"), "w").write(
            "# Fix a\n\nShort body, tested with npm test.\n\n## Explain it to me\nsee #77 for history\n")
        base = U.git(d, "merge-base", "main", "HEAD")
        files = D.parse(U.git(d, "diff", f"{base}..HEAD"))
        out = R.evaluate(d, "t__evaluate", base, files, offline=True)
        self.assertIsNone(out["issue"])  # #77 is in the author's notes, not the PR
        self.assertIn({"item": "no open PR changes the same lines", "status": "na", "evidence": "offline"}, out["items"])
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write("# Fix a\n\nFixes #12.\n\n## Explain it to me\nsee #77\n")
        self.assertEqual(R.evaluate(d, "t__evaluate", base, files, offline=True)["issue"], 12)
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write("## Author notes\nx\n\n## Body\nFixes #1.\n")
        item = R.evaluate(d, "t__evaluate", base, files, offline=True)["items"][0]
        self.assertEqual(item["status"], "fail")
        self.assertIn("author-notes boundary at line 1", item["evidence"])

    def test_polish_keeps_notes_once(self):
        d = make_repo({"a.js": "1\n"})
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write("# Fix a\n\nThis PR introduces a fix.\n\n## Explain it to me\nwhy: because\n")
        seen, orig = [], S.claude

        def fake(prompt, *a, **k):
            seen.append(prompt)
            return {"title": "Fix a", "body": "Fix a.", "removed": [], "kept_facts": []}, 0.0
        S.claude = fake
        try:
            for _ in range(3):  # re-polishing must not duplicate the notes marker
                S.polish(d, "t__polish", log=lambda *_: None)
        finally:
            S.claude = orig
        txt = open(os.path.join(d, "PR_DRAFT.polished.md")).read()
        self.assertEqual(txt.count(R.NOTES_MARKER), 1, txt)
        self.assertTrue(txt.rstrip().endswith("## Explain it to me\nwhy: because"), txt)
        self.assertNotIn("why: because", seen[0])  # notes are never sent to be folded into the body
        self.assertEqual(R.split_draft(txt)["body"], "Fix a.")

    def test_polish_adds_no_bold_notes_and_no_second_title(self):
        # DRG-87, from work/next/bvh-947 (2026-11-11): a `# Title` / `# Body` draft came back with a bold
        # "**Note for reviewers**" section the author never wrote (gkjohnson bans notes sections), the old
        # `# Title` block repeated after the notes marker, and polish-notes saying "Fixes" became "Fix" while the
        # restored output kept "Fixes".
        d = make_repo({"a.js": "1\n"})
        open(os.path.join(d, "PR_DRAFT.md"), "w").write(
            "# Title\nWorkers: Copy the geometry buffers by default\n\n# Body\nFixes #947\n\n"
            "`generate()` now copies the position.\n\nThe copy takes 44 ms; **`transferBuffers: true`** avoids it.\n")
        seen, orig = [], S.claude

        def fake(prompt, *a, **k):
            seen.append(prompt)
            return {"title": "Workers: Copy geometry buffers by default",
                    "body": "Fix #947\n\n- Copy the position by default\n\n**Note for reviewers**\n"
                            "The copy takes 44 ms; **`transferBuffers: true`** avoids it.\n\n"
                            "**Risk:** none known.\n\n**Breaking: no more transfer by default**",
                    "removed": ['"Fixes" became "Fix"', "nothing else"], "kept_facts": ["44 ms"]}, 0.0
        S.claude = fake
        try:
            S.polish(d, "t__polish_bold", log=lambda *_: None)
        finally:
            S.claude = orig
        txt = open(os.path.join(d, "PR_DRAFT.polished.md")).read()
        self.assertNotIn("Note for reviewers", txt)
        self.assertIn("\nRisk: none known.", txt)                         # a bold lead-in loses only its bold
        self.assertIn("**`transferBuffers: true`**", txt)                # bold the author wrote mid-line stays
        self.assertIn("\nBreaking: no more transfer by default\n", txt)  # a bold-only fact keeps its words
        self.assertEqual(txt.count("Workers:"), 1, txt)                  # the new title, once, first
        self.assertTrue(txt.startswith("# Workers: Copy geometry buffers by default\n"), txt)
        self.assertNotIn(R.NOTES_MARKER, txt)                            # the title block was the only "note"
        self.assertNotIn("Note for reviewers", seen[0].split("House style:")[0])   # the prompt no longer asks for one
        notes = open(os.path.join(d, "PR_DRAFT.polish-notes.md")).read()
        self.assertIn("Fixes #947", notes)                               # the restore is listed ...
        self.assertNotIn('"Fixes" became "Fix"', notes)                  # ... and the undone change is not
        self.assertIn("Note for reviewers", notes)                       # the strip is listed for the author
        # a notes section the author did write is theirs to keep
        open(os.path.join(d, "PR_DRAFT.md"), "w").write("Fix a.\n\n**Note for reviewers**\nslow path.\n")
        S.claude = lambda *a, **k: ({"title": "Fix a", "body": "Fix a.\n\n**Note for reviewers**\nslow path.",
                                     "removed": [], "kept_facts": []}, 0.0)
        try:
            S.polish(d, "t__polish_bold", log=lambda *_: None)
        finally:
            S.claude = orig
        self.assertIn("**Note for reviewers**", open(os.path.join(d, "PR_DRAFT.polished.md")).read())
        # review42 (CR-d9727a93): polish passes the repo slug, so this repo's issue URL counts as "#947"
        open(os.path.join(d, "PR_DRAFT.md"), "w").write("Fixes #947\n\nCopy.\n")
        S.claude = lambda *a, **k: ({"title": "Copy", "body": "Copy; see https://github.com/o/r/issues/947 for the fix.",
                                     "removed": ['"Fixes" became "fix"'], "kept_facts": []}, 0.0)
        orig_slug, S.upstream_slug = S.upstream_slug, lambda *_: "o/r"
        try:
            S.polish(d, "t__polish_bold", log=lambda *_: None)
        finally:
            S.claude, S.upstream_slug = orig, orig_slug
        self.assertIn('"Fixes" became "fix" (the required line was put back',
                      open(os.path.join(d, "PR_DRAFT.polish-notes.md")).read())


    def test_strip_new_emphasis_let_through(self):
        # review37 on DRG-87 (CR-bb3b9165, CR-5fde51b7, CR-5e503f3f, CR-d77a3be8): what the strip must leave alone
        keep = lambda o, r, h=(): S.strip_new_emphasis(o, r, h)[0]
        # a heading the PR template requires, even if the author's draft lacked it
        self.assertIn("## Notes for reviewers", keep("Fixes a bug.\n", "## Summary\n\nFixes a bug.\n\n## Notes for reviewers\n\nnone",
                                                     ["Summary", "Notes for reviewers"]))
        self.assertNotIn("## Notes", keep("Fix a.\n", "## Notes\n\nFix a."))       # ... but not one nobody asked for
        # the author's bold moved to a line start, or its label punctuation changed
        self.assertIn("**`transferBuffers: true`** avoids", keep("The copy takes 44 ms; **`transferBuffers: true`** avoids it.",
                                                                "**`transferBuffers: true`** avoids the 44 ms copy."))
        self.assertIn("**Risk:** none", keep("The copy is slow. **Risk:** none known.", "**Risk:** none known."))
        self.assertIn("**Risk:** none", keep("**Risk.** none known.", "**Risk:** none known."))
        self.assertIn("**Breaking: no more transfer.**", keep("**Breaking: no more transfer**", "**Breaking: no more transfer.**"))
        # dunder identifiers are not bold
        self.assertEqual(keep("- `__init__` takes the args", "- __init__ now takes the args"), "- __init__ now takes the args")
        self.assertEqual(keep("Run `__main__`.", "__main__"), "__main__")
        # fenced code is never touched
        fenced = "```md\n**Risk:** none\n## Notes\n```"
        self.assertEqual(keep("x", fenced), fenced)
        # still stripped: new bold lead-ins and new bold-only lines
        self.assertEqual(keep("x", "**Risk:** none known."), "Risk: none known.")
        self.assertEqual(keep("x", "**Breaking change**"), "Breaking change")
        # review38 on DRG-87 (CR-b3bef7e8): a required section the rewrite wrote as a bold line keeps its label
        self.assertIn("**Notes for reviewers**", keep("x", "**Notes for reviewers**\nslow", ["Notes for reviewers"]))
        # CR-3bfffb4e: a fence closes only on the same char, at least as long, with nothing after it
        nested = "````md\n```\n**Risk:** y\n```\n**Risk:** z\n````"
        self.assertEqual(keep("x", nested), nested)
        self.assertEqual(keep("x", "```\n```python\n**Risk:** y\n```\n**Risk:** z"), "```\n```python\n**Risk:** y\n```\nRisk: z")
        self.assertEqual(keep("x", "````md\n```\n````\n**Risk:** y"), "````md\n```\n````\nRisk: y")
        # CR-66a3c1ef: a capitalised word in __ __ is bold, not a dunder
        self.assertNotIn("__Notes__", keep("x", "__Notes__\nslow"))
        self.assertEqual(keep("x", "__Risk__: none"), "Risk: none")
        # review39 (CR-de694dfa): a fence inside a nested list item is still code
        nested_li = "- a\n  - b\n\n    ```md\n    **Risk:** y\n    ```\n**Risk:** z"
        self.assertEqual(keep("x", nested_li), nested_li.replace("**Risk:** z", "Risk: z"))
        # CR-23314803: inline ```x``` opens no fence, so what follows is still checked
        self.assertEqual(keep("x", "```foo``` is handled.\n**Risk:** y"), "```foo``` is handled.\nRisk: y")

    def test_polish_notes_keep_bundled_removals(self):
        # CR-29cb8385: a removal entry that also names a restored line must not vanish from the notes
        u = S._reword_undone
        self.assertIs(u('"Fixes" became "Fix"', ["Fixes #947"]), True)
        self.assertIs(u('"Fixes #947"', ["Fixes #947"]), True)
        # CR-7c9d096d: a reword note quoting the whole restored line was undone in full too
        self.assertIs(u('"Fixes #947" became "Fix #947"', ["Fixes #947"]), True)
        self.assertIs(u('Reworded "Fixes #947" to "Fix #947"', ["Fixes #947"]), True)
        self.assertIs(u("Changed 'Fixes #947' to 'Fix #947'", ["- Fixes #947"]), True)
        # review39 (CR-7f278c8e): the reworded text is still in the body next to the put-back line, so it stands
        body = "Fixes #947\n\nCopy buffers by default; fixes #947.\n\nAdd copy."
        self.assertEqual(u('"Fixes #947" became "Copy buffers by default; fixes #947."', ["Fixes #947"], body), "partly")
        self.assertIs(u('"Fixes #947" became "Fix #947"', ["Fixes #947"], "Fixes #947\n\nAdd copy."), True)
        # review40 (CR-4ef64f32): "fix" in other prose is not the reword
        self.assertIs(u('"Fixes" became "Fix"', ["Fixes #947"], "Fixes #947\n\nThis fix copies the buffers."), True)
        self.assertEqual(u('"Fixes" became "Fix"', ["Fixes #947"], "Fixes #947\n\nFix #947 by copying."), "partly")
        # review41 (CR-db629bc8): this repo's issue URL and "#947" are the same issue
        self.assertEqual(u('"Fixes" became "Fix"', ["Fixes #947"], "Fixes #947\n\nFix https://github.com/o/r/issues/947 by copying.",
                           "o/r"), "partly")
        self.assertEqual(u('"Fixes #947" line and the sentence saying the fix is backported to 2.3', ["Fixes #947"]), "partly")
        self.assertIs(u('dropped the aside "Closes #120" and kept the retry loop', ["Closes #12"]), False)
        self.assertIs(u('dropped the note that the "related" cache path is gone', ["Related issue: #5"]), False)


class TestReviewLogic(unittest.TestCase):
    def test_honesty_caps(self):
        f = V.apply_honesty({"severity": "critical", "caused_by_this_change": False, "reachable_in_real_use": True})
        self.assertEqual(f["severity"], "low"); self.assertEqual(f["capped_from"], "critical")

    def test_dedupe_same_root_cause(self):
        a = {"file": "a.js", "line": 10, "title": "Off by one in loop bound", "severity": "important", "source": "review"}
        b = {"file": "a.js", "line": 11, "title": "Loop bound off by one", "severity": "critical", "source": "review"}
        out = V.dedupe([a, b])
        self.assertEqual(len(out), 1); self.assertEqual(out[0]["severity"], "critical")
        # the merged item keeps its own place and severity, not just its title
        self.assertEqual(out[0]["merged"], [{"title": "Off by one in loop bound", "file": "a.js", "line": 10,
                                             "severity": "important", "source": "review", "stage": "first"}])
        self.assertEqual(out[0]["also"], ["Off by one in loop bound"])

    def test_dedupe_records_every_merged_item_in_order_with_its_source(self):
        a = {"file": "a.js", "line": 10, "title": "Off by one in loop bound", "severity": "important", "source": "review"}
        b = {"file": "a.js", "line": 11, "title": "Loop bound off by one", "severity": "critical", "source": "review"}
        n = {"file": "a.js", "line": 12, "title": "Loop bound is off by one", "severity": "low", "source": "scanner"}
        out = V.dedupe([n, a, b])     # review items sort before scanner ones, so the scanner item merges last whatever the input order
        self.assertEqual(len(out), 1)
        self.assertEqual([(m["line"], m["severity"], m["source"]) for m in out[0]["merged"]],
                         [(10, "important", "review"), (12, "low", "scanner")])
        self.assertEqual(out[0]["also"], [m["title"] for m in out[0]["merged"]])

    def test_author_model_switch(self):
        d = make_repo({"a.js": "1\n"}, {"a.js": "2\n"},
                      msg="fix\n\nCo-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>")
        os.environ.pop("CRUCIBLE_REVIEW_MODEL", None); os.environ.pop("CRUCIBLE_VERIFY_MODEL", None)
        base = U.git(d, "merge-base", "main", "HEAD")
        rv, vf, au = V.choose_models(d, base)
        self.assertIn("claude-sonnet-5-5", au); self.assertNotEqual(rv, "claude-sonnet-5-5"); self.assertNotEqual(vf, rv)

    def test_verdict_requires_answers_coverage_and_checks(self):
        rev = {"status": "done", "findings": [{"id": "X", "severity": "medium"}], "coverage": {"complete": True},
               "checks": {"results": []}}
        self.assertEqual(V.verdict(rev, {})[0], "NOT_GREEN")
        self.assertEqual(V.verdict(rev, {"X": {"disposition": "deferred"}})[0], "GREEN")
        rev["coverage"]["complete"] = False
        self.assertEqual(V.verdict(rev, {"X": {"disposition": "deferred"}})[0], "NOT_GREEN")
        rev["coverage"]["complete"] = True
        rev["checks"]["results"] = [{"status": "fail"}]
        self.assertEqual(V.verdict(rev, {"X": {"disposition": "deferred"}})[0], "NOT_GREEN")
        rev["checks"]["results"] = [{"status": "fail", "on_base": "fail"}]   # pre-existing failure does not block
        self.assertEqual(V.verdict(rev, {"X": {"disposition": "deferred"}})[0], "GREEN")
        rev["findings"] = [{"id": "Y", "severity": "important"}]
        self.assertEqual(V.verdict(rev, {"Y": {"disposition": "deferred"}})[0], "NOT_GREEN")

    def test_carry_forward(self):
        d = make_repo({"a.js": "".join(f"line{i}\n" for i in range(1, 60))},
                      {"a.js": "".join(f"line{i}\n" for i in range(1, 60)).replace("line5\n", "LINE5\n")})
        proj = U.project_key(d)
        prev = U.git(d, "rev-parse", "HEAD")
        pd = U.review_dir(proj, prev)
        f_near = {"id": "CR-aaaa", "file": "a.js", "line": 40, "title": "t", "severity": "medium"}
        f_far = {"id": "CR-bbbb", "file": "a.js", "line": 6, "title": "u", "severity": "medium"}
        U.write_json(os.path.join(pd, "review.json"), {"status": "done", "findings": [f_near, f_far]})
        U.write_json(os.path.join(pd, "answers.json"), {"CR-aaaa": {"disposition": "refuted", "note": "n"},
                                                         "CR-bbbb": {"disposition": "refuted", "note": "n"}})
        U.write_json(os.path.join(U.project_dir(proj), "branches.json"), {"fix": [prev]})
        open(os.path.join(d, "a.js"), "a").write("")
        txt = open(os.path.join(d, "a.js")).read().replace("line7\n", "LINE7\n")
        open(os.path.join(d, "a.js"), "w").write(txt)
        sh(d, "git", "commit", "-qam", "touch line 7")
        new = U.git(d, "rev-parse", "HEAD")
        rec = {"findings": [dict(f_near), dict(f_far)]}
        V.carry_forward(d, proj, new, rec)
        ans = U.read_json(os.path.join(U.review_dir(proj, new), "answers.json"))
        self.assertIn("CR-aaaa", ans)          # line 40 untouched → carried
        self.assertNotIn("CR-bbbb", ans)       # line 6 is within 3 of touched line 7 → re-answer

    def test_carry_forward_same_id_needs_the_line_to_agree(self):
        """eval/NOTES 2026-12-06 id collisions: the id is file + title, so "Over-commented compared with this file"
        refuted at line 99 was carried to the same title at line 492 (other code). Three lines are inserted above
        line 40, so a same-id finding at 43 is the moved one and carries; the same id at line 55 doesn't."""
        src = "".join(f"line{i}\n" for i in range(1, 60))
        d = make_repo({"a.js": src}, {"a.js": src.replace("line5\n", "LINE5\n")})
        proj, prev = U.project_key(d), U.git(d, "rev-parse", "HEAD")
        pd = U.review_dir(proj, prev)
        old = {"id": "CR-cccc", "file": "a.js", "line": 40, "title": "Over-commented compared with this file", "severity": "low"}
        U.write_json(os.path.join(pd, "review.json"), {"status": "done", "findings": [old]})
        U.write_json(os.path.join(pd, "answers.json"), {"CR-cccc": {"disposition": "refuted", "note": "n"}})
        U.write_json(os.path.join(U.project_dir(proj), "branches.json"), {"fix": [prev]})
        open(os.path.join(d, "a.js"), "w").write(src.replace("line20\n", "line20\nx\ny\nz\n"))
        sh(d, "git", "commit", "-qam", "insert three lines above")
        new = U.git(d, "rev-parse", "HEAD")
        for line, carried in ((43, True), (55, False)):
            rd = U.review_dir(proj, new)
            if os.path.exists(os.path.join(rd, "answers.json")):
                os.remove(os.path.join(rd, "answers.json"))
            V.carry_forward(d, proj, new, {"findings": [dict(old, line=line)]})
            got = "CR-cccc" in (U.read_json(os.path.join(rd, "answers.json"), {}) or {})
            self.assertEqual(got, carried, line)

    def _absence_round(self, disposition, touch, recheck=None, judged=None):
        """An absence finding ("no test for the retry guard", anchored in test/a.test.js) answered `disposition` on
        one commit (verified there, or `judged`); the next commit edits `touch`; split_prev decides carry vs re-check
        and the re-check keeps it (verified, or `recheck` as its result).
        -> the answers carried to the new commit."""
        src = "".join(f"line{i}\n" for i in range(1, 60))
        d = make_repo({"a.js": src, "b.js": "b\n", "test/a.test.js": "t\n"}, {"a.js": src.replace("line40\n", "retry()\n")})
        proj, prev = U.project_key(d), U.git(d, "rev-parse", "HEAD")
        f = {"id": "CR-abs1", "file": "a.js", "line": 40, "title": "No test for the retry guard", "severity": "medium",
             "source": "review", "anchor_files": ["test/a.test.js"],
             "verification": judged or {"status": "verified"}}
        pd = U.review_dir(proj, prev)
        U.write_json(os.path.join(pd, "review.json"), {"status": "done", "findings": [f]})
        U.write_json(os.path.join(pd, "answers.json"), {"CR-abs1": {"disposition": disposition, "note": "n"}})
        U.write_json(os.path.join(U.project_dir(proj), "branches.json"), {"fix": [prev]})
        open(os.path.join(d, touch), "a").write("more\n")
        sh(d, "git", "commit", "-qam", "next round")
        new = U.git(d, "rev-parse", "HEAD")
        dtext = U.git(d, "diff", "-U0", "--no-color", f"{prev}..{new}")
        carried, touched = V.split_prev([f], D.changed_old_ranges(dtext), D.hunks_old_new(dtext), prev,
                                        changed=[touch], known=["a.js", "b.js", "test/a.test.js"])
        rec = {"findings": carried + [dict(t, verification=recheck or t["verification"]) for t in touched]}
        V.carry_forward(d, proj, new, rec)
        return U.read_json(os.path.join(U.review_dir(proj, new), "answers.json"), {}) or {}

    def test_fixed_absence_answer_not_carried_when_its_anchor_changed(self):
        """The peer reviewer 11-18 two-anchor falsifier: FIXED, then the test file changes but the re-check still finds the test
        missing -> re-answer, not a silent "fixed"."""
        self.assertNotIn("CR-abs1", self._absence_round("fixed", "test/a.test.js"))

    def test_fixed_absence_answer_carries_when_neither_anchor_changed(self):
        self.assertEqual(self._absence_round("fixed", "b.js")["CR-abs1"]["disposition"], "fixed")

    def test_deferred_absence_answer_carries_across_an_anchor_change(self):
        self.assertEqual(self._absence_round("deferred", "test/a.test.js")["CR-abs1"]["disposition"], "deferred")

    def test_fixed_absence_answer_after_a_re_check_that_cleared_or_failed(self):
        """review91 CR-ff3b7324: a re-check that said "doesn't hold" (disputed, or a transcribed answer with tiers)
        carries "fixed"; review92 CR-55695376: a failed call (no tiers) counts as holding, since its retry loses the flag."""
        for v in ({"status": "disputed"}, {"status": "unverified", "tiers": ["claude-haiku-5-5"]}):
            self.assertEqual(self._absence_round("fixed", "test/a.test.js", v)["CR-abs1"]["disposition"], "fixed")
        self.assertNotIn("CR-abs1", self._absence_round("fixed", "test/a.test.js", {"status": "unverified"}))

    def test_fixed_absence_answer_not_carried_when_a_never_judged_finding_is_retried(self):
        """DRG-285: its verifier call failed, so split_prev retries it; the anchor changed too, and the retry holds it.
        The retry branch ran before the anchor check, so the flag was never set and "fixed" carried."""
        failed = {"status": "unverified", "reason": "model call failed: You've hit your 5-hour limit"}
        self.assertNotIn("CR-abs1", self._absence_round("fixed", "test/a.test.js", judged=failed))
        self.assertEqual(self._absence_round("fixed", "b.js", judged=failed)["CR-abs1"]["disposition"], "fixed")

    def _draft_round(self, disposition, draft_changed, verification=None, line=3):
        """A finding on the PR draft answered `disposition`; the next round re-verified it (draft_changed) with result
        `verification`, or the draft was unedited and it carried. -> the answers carried to the new commit."""
        d = make_repo({"a.js": "a\n"}, {"a.js": "b\n"})
        proj, prev = U.project_key(d), U.git(d, "rev-parse", "HEAD")
        f = {"id": "CR-drf1", "file": "PR_DRAFT.md", "line": 3, "title": "Body claims 20% but table shows 12%",
             "severity": "low", "source": "review"}
        pd = U.review_dir(proj, prev)
        U.write_json(os.path.join(pd, "review.json"), {"status": "done", "findings": [f]})
        U.write_json(os.path.join(pd, "answers.json"), {"CR-drf1": {"disposition": disposition, "note": "n"}})
        U.write_json(os.path.join(U.project_dir(proj), "branches.json"), {"fix": [prev]})
        open(os.path.join(d, "a.js"), "a").write("c\n")
        sh(d, "git", "commit", "-qam", "next round")
        new = U.git(d, "rev-parse", "HEAD")
        f = dict(f, verification=verification or {"status": "verified"})
        f["line"] = line                       # a draft edit moves its lines; the untracked draft has no hunks to map them
        rec = {"findings": [dict(f, draft_changed=True) if draft_changed else f]}
        V.carry_forward(d, proj, new, rec)
        return U.read_json(os.path.join(U.review_dir(proj, new), "answers.json"), {}) or {}

    def test_fixed_draft_answer_not_carried_after_a_draft_edit(self):
        """COMMITMENTS 706: the draft was edited and the re-check still holds the finding, so the edit didn't fix it.
        A failed re-check counts as holding (review92 CR-55695376)."""
        self.assertNotIn("CR-drf1", self._draft_round("fixed", True))
        self.assertNotIn("CR-drf1", self._draft_round("fixed", True, {"status": "unverified"}))

    def test_draft_answers_carry_when_unedited_refuted_deferred_or_cleared(self):
        """Refuted and deferred carry as on an anchor change (review91 CR-d5694bea: any draft edit set draft_changed on
        every draft finding); so does "fixed" when the re-check said the finding doesn't hold (review91 CR-ff3b7324)."""
        self.assertEqual(self._draft_round("fixed", False)["CR-drf1"]["disposition"], "fixed")
        self.assertEqual(self._draft_round("refuted", False)["CR-drf1"]["disposition"], "refuted")
        self.assertEqual(self._draft_round("refuted", True)["CR-drf1"]["disposition"], "refuted")
        self.assertEqual(self._draft_round("deferred", True)["CR-drf1"]["disposition"], "deferred")
        self.assertEqual(self._draft_round("refuted", True, line=12)["CR-drf1"]["disposition"], "refuted")
        self.assertEqual(self._draft_round("fixed", True, {"status": "disputed"})["CR-drf1"]["disposition"], "fixed")
        said_no = {"status": "unverified", "tiers": ["claude-haiku-5-5"]}
        self.assertEqual(self._draft_round("fixed", True, said_no)["CR-drf1"]["disposition"], "fixed")


class TestStyle(unittest.TestCase):
    def test_median_and_density(self):
        self.assertEqual(S.median_int([10, 30, 20]), 20)
        self.assertEqual(S.median_int([]), None)
        self.assertEqual(S.comment_density("// a\nx\ny\n// b\n"), 50.0)
        self.assertEqual(S.comment_density("#include <x>\nint a;\n"), 0.0)

    def test_body_stats(self):
        st = S.body_stats(["Fixed #12.\n\nShort body here.", "Related issue: #9\n\n## Description\nx", "Fixed #3"])
        self.assertEqual(st["median_words"], 5)
        self.assertIn("fixed #N", st["issue_ref_forms"])
        self.assertIn("related issue: #N", st["issue_ref_forms"])

    def test_ai_tells(self):
        style = {"body": {"median_words": 40, "pct_with_emoji": 0, "pct_with_headings": 10, "common_headings": []}}
        bad = ("## Summary\n🚀 This PR introduces a robust, seamless fix. It's worth noting it leverages best practices.\n"
               "## Changes\n" + "\n".join(f"- item {i}" for i in range(15)) + "\n" + "word " * 200)
        kinds = {k for k, _ in S.ai_tells(bad, style)}
        self.assertTrue({"emoji", "boilerplate", "filler", "bullet bloat", "length", "headings"} <= kinds, kinds)
        good = "Fixes #123.\n\n`WebGLRenderer` leaked the shadow map on resize. Dispose it in `setSize()`.\n\nTested with `npm test`."
        self.assertEqual(S.ai_tells(good, style), [])

    def test_obvious_comment(self):
        self.assertTrue(S.OBVIOUS_COMMENT_RX.match("  // increment the counter"))
        self.assertFalse(S.OBVIOUS_COMMENT_RX.match("  // must run before the depth prepass: see #2213"))


class TestReindentedLines(unittest.TestCase):
    """three-mesh-bvh bvh-errors (2026-11-06): wrapping a worker body in `try {` re-indented a 2024 comment, and the
    house check flagged it as "Comment narrates the obvious"; the author refuted it with `git blame -w`. Lines that
    only re-add a removed line with new indentation are not the author's, so the style checks and the debug scanner
    skip them. Secrets and conflict markers are still checked on every added line."""
    BODY = ["// initialize the number of workers balanced for a binary tree",
            "const n = Math.pow( 2, Math.floor( Math.log2( maxWorkers ) ) );",
            "console.log( 'workers', n );",
            "const tokenHint = 'ghp_abcdefghijklmnopqrstuvwxyz0123';"] + [f"step{i}( n );" for i in range(8)]

    def files(self, wrapped_extra=()):
        base = "function run( maxWorkers ) {\n" + "".join(f"\t{l}\n" for l in self.BODY) + "}\n"
        new = ("function run( maxWorkers ) {\n\ttry {\n" + "".join(f"\t\t{l}\n" for l in self.BODY)
               + "".join(f"\t\t{l}\n" for l in wrapped_extra) + "\t} catch ( e ) {\n\t\treject( e );\n\t}\n}\n")
        d = make_repo({"src/worker.js": base}, {"src/worker.js": new})
        return d, D.parse(sh(d, "git", "diff", "main", "fix"))

    def test_authored_added_skips_reindented_lines(self):
        _d, files = self.files()
        got = [t.strip() for h in files[0]["hunks"] for _n, t in D.authored_added(h)]
        self.assertEqual(got, ["try {", "} catch ( e ) {", "reject( e );", "}"])

    def test_reindented_comment_and_debug_are_not_flagged(self):
        d, files = self.files()
        titles = {x["title"] for x in S.check(d, "main", files, "PR_DRAFT.md", "", {})}
        self.assertFalse(titles & {"Comment narrates the obvious", "Over-commented compared with this file"}, titles)
        hits = {h["title"] for h in D.scan(files)}
        self.assertNotIn("Debug statement left in", hits)
        self.assertIn("Possible secret in added line", hits)     # still caught on a re-indented line

    def test_new_lines_inside_the_wrapped_block_are_still_checked(self):
        extra = ["// initialize the retry counter", "console.log( 'done' );"] + [f"more{i}();" for i in range(8)]
        d, files = self.files(extra)
        found = {(x["title"], x["line"]) for x in S.check(d, "main", files, "PR_DRAFT.md", "", {})}
        self.assertIn(("Comment narrates the obvious", 15), found)
        self.assertIn(("Debug statement left in", 16), {(h["title"], h["line"]) for h in D.scan(files)})

    def test_a_line_removed_once_matches_one_readd(self):
        h = D.parse("diff --git a/a.js b/a.js\n--- a/a.js\n+++ b/a.js\n@@ -1,1 +1,2 @@\n"
                    "-console.log(x)\n+  console.log(x)\n+  console.log(x)\n")[0]["hunks"][0]
        self.assertEqual(D.authored_added(h), [(2, "  console.log(x)")])



class TestRealHomeGuard(unittest.TestCase):
    """2026-11-07 01:24: fixtures leaked into ~/.crucible because crucible was imported (with the real home) before
    this module set CRUCIBLE_HOME. The module now refuses to load in that order and loads normally otherwise."""
    def load(self, code):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = {**os.environ, "CRUCIBLE_HOME": tempfile.mkdtemp(prefix="crucible-guard-home-")}
        return subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True,
                              timeout=60)

    def test_refuses_when_crucible_was_imported_first(self):
        r = self.load("import crucible.util, tests.test_core")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refusing to write", r.stderr)

    def test_loads_when_imported_first(self):
        r = self.load("import tests.test_core")
        self.assertEqual((r.returncode, r.stderr), (0, ""))


class TestLearnedDataVersion(unittest.TestCase):
    """umu's style.json kept a Dependabot-polluted 879-word median after bug j was fixed, because nothing re-ran
    `learn`. Learned files are stamped with the `learn` version, and readiness says what an older file misses."""
    def write(self, project, fname, data):
        with open(os.path.join(U.project_dir(project), fname), "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))

    def bumped(self, affects):
        """LEARN_VERSION + 1 with a change that affects `affects`, restored on cleanup."""
        orig = (U.LEARN_VERSION, U.LEARN_CHANGES)
        self.addCleanup(lambda: (setattr(U, "LEARN_VERSION", orig[0]), setattr(U, "LEARN_CHANGES", orig[1])))
        U.LEARN_VERSION, U.LEARN_CHANGES = orig[0] + 1, {**orig[1], orig[0] + 1: ("a later fix", affects)}
        return orig[0]

    def test_not_learned(self):
        self.assertEqual(R.learned_data("lv__none")["status"], "na")

    def test_unstamped_files_may_be_missing_what_affects_them(self):
        self.write("lv__old", "meta.json", {"learned": "2026-11-04", "median_merged_pr_lines": 40})
        self.write("lv__old", "style.json", {"body": {"median_words": 879}})
        it = R.learned_data("lv__old")
        self.assertEqual(it["status"], "warn")
        meta, style = it["evidence"].split(" · ")
        self.assertTrue(meta.startswith("meta.json (unstamped, learned 2026-11-04) may be missing: "), meta)
        self.assertTrue(style.startswith("style.json (unstamped) may be missing: "), style)
        for what, affects in U.LEARN_CHANGES.values():
            self.assertEqual(what in meta, "meta.json" in affects)
            self.assertEqual(what in style, "style.json" in affects)
        self.assertIn("Re-run `crucible learn`", it["evidence"])

    def test_stamped_file_lists_only_later_changes_to_itself(self):
        cur = self.bumped(("style.json",))
        self.write("lv__v", "style.json", {"learn_version": cur, "learned": "2026-11-07"})
        self.write("lv__v", "meta.json", {"learn_version": cur})  # the bump doesn't touch meta.json: still current
        it = R.learned_data("lv__v")
        self.assertEqual(it["status"], "warn")
        self.assertTrue(it["evidence"].startswith(f"style.json (v{cur}, learned 2026-11-07) is missing: a later fix."),
                        it["evidence"])
        self.assertNotIn("meta.json", it["evidence"])
        for what, _ in U.LEARN_CHANGES.values():
            self.assertEqual(what in it["evidence"], what == "a later fix")

    def test_current_stamp_passes_and_a_bump_makes_it_stale(self):
        self.write("lv__cur", "style.json", {"learn_version": U.LEARN_VERSION})
        self.write("lv__cur", "meta.json", {"learn_version": U.LEARN_VERSION})
        self.assertEqual(R.learned_data("lv__cur")["status"], "pass")
        self.bumped(("meta.json", "style.json"))  # falsifier: the same files are stale after a later `learn` fix
        it = R.learned_data("lv__cur")
        self.assertEqual((it["status"], it["evidence"].count("a later fix")), ("warn", 2))

    def test_unreadable_or_odd_stamps_count_as_unstamped(self):
        self.write("lv__bad", "style.json", "{not json")
        self.write("lv__bad", "meta.json", {"learn_version": True})
        it = R.learned_data("lv__bad")
        self.assertEqual(it["status"], "warn")
        self.assertIn("meta.json (unstamped) may be missing", it["evidence"])
        self.assertIn("style.json (unstamped) may be missing", it["evidence"])

    def test_every_version_says_what_changed_and_where(self):
        self.assertEqual(sorted(U.LEARN_CHANGES), list(range(2, U.LEARN_VERSION + 1)))
        for what, affects in U.LEARN_CHANGES.values():
            self.assertTrue(what and affects and set(affects) <= {"meta.json", "style.json"})

    def test_run_learn_stamps_meta(self):
        from crucible import learn as L
        repo = make_repo({"a.py": "x = 1\n"})
        sh(repo, "git", "remote", "add", "origin", "https://github.com/o/lv.git")
        orig = (L.collect, L.docs_text)
        L.collect, L.docs_text = (lambda slug, n, log: ([], [], [(10, 4), (20, None)])), (lambda slug: "")
        try:
            meta = L.run_learn(repo, style=False, log=lambda *_: None)
        finally:
            L.collect, L.docs_text = orig
        self.assertEqual(meta["learn_version"], U.LEARN_VERSION)
        self.assertEqual(R.learned_data(U.project_key(repo))["status"], "pass")


class TestSizeNorm(unittest.TestCase):
    """90 stored upstream rounds warned or failed "size vs project norm", many on test lines: colyseus/schema's
    300-line drafts were 234 lines of tests, waived in every round with that reason. Size is judged outside tests."""
    @staticmethod
    def changed(path, n):
        return {"path": path, "hunks": [{"lines": [("+", "x", None, i) for i in range(n)]}]}

    def meta(self, project, **m):
        with open(os.path.join(U.project_dir(project), "meta.json"), "w") as fh:
            json.dump(m, fh)

    def test_test_lines_do_not_count_against_the_norm(self):
        self.meta("sz__new", median_merged_pr_lines=62, median_merged_pr_nontest_lines=45)
        files = [self.changed("src/ArraySchema.ts", 64), self.changed("test/ArraySchema.test.ts", 234)]
        it = R.size("sz__new", files)
        self.assertEqual(it["status"], "pass")  # old code: 298 > 3 x 62, fail
        self.assertEqual(it["evidence"], "64 changed lines outside tests vs median merged PR 45 (234 more in tests)")

    def test_source_heavy_change_still_fails(self):
        self.meta("sz__src", median_merged_pr_lines=62, median_merged_pr_nontest_lines=40)
        self.assertEqual(R.size("sz__src", [self.changed("src/a.ts", 121)])["status"], "fail")
        self.assertEqual(R.size("sz__src", [self.changed("src/a.ts", 61)])["status"], "warn")
        self.assertEqual(R.size("sz__src", [self.changed("src/a.ts", 60), self.changed("tests/t.py", 500)])["status"],
                         "pass")
        self.assertEqual(R.size("sz__src", [self.changed("src/a.ts", 60)])["evidence"],
                         "60 changed lines outside tests vs median merged PR 40")

    def test_old_meta_keeps_the_total_and_says_how_to_fix_it(self):
        self.meta("sz__old", median_merged_pr_lines=62, learn_version=3)
        it = R.size("sz__old", [self.changed("src/a.ts", 64), self.changed("test/a.test.ts", 234)])
        self.assertEqual(it["status"], "fail")
        self.assertEqual(it["evidence"], "298 changed lines vs median merged PR 62 (234 of them in tests; re-run "
                                         "`crucible learn` to judge the lines outside tests)")
        self.assertEqual(R.size("sz__old", [self.changed("src/a.ts", 64)])["evidence"],
                         "64 changed lines vs median merged PR 62")
        self.assertIn("outside test files", R.learned_data("sz__old")["evidence"])  # and readiness says it's stale

    def test_nontest_lines_from_the_pr_file_list(self):
        from crucible import learn as L
        listed = {"repos/o/r/pulls/1/files?per_page=100": [
            {"filename": "src/a.py", "changes": 10}, {"filename": "tests/test_a.py", "changes": 30},
            {"filename": "src/a.test.js", "changes": 5}],
            "repos/o/r/pulls/2/files?per_page=100": {"message": "Not Found"}}
        orig = L.gh_json
        L.gh_json = lambda path, check=False: listed.get(path)
        try:
            self.assertEqual(L.nontest_lines("o/r", 1, 45), 10)
            self.assertEqual(L.nontest_lines("o/r", 1, 145), 110)  # files past the first 100 count as non-test
            self.assertIsNone(L.nontest_lines("o/r", 2, 45))
            self.assertIsNone(L.nontest_lines("o/r", 3, 45))
        finally:
            L.gh_json = orig

    def test_size_norms(self):
        from crucible import learn as L
        self.assertEqual(L.size_norms([(10, 4), (20, 6), (30, None), (40, 8)]),
                         {"median_merged_pr_lines": 25, "p75_merged_pr_lines": 37, "median_merged_pr_nontest_lines": 6})
        # fewer than half the PRs listed their files: no non-test median, readiness falls back to the total
        self.assertIsNone(L.size_norms([(10, 4), (20, None), (30, None)])["median_merged_pr_nontest_lines"])
        self.assertEqual(L.size_norms([]), {"median_merged_pr_lines": None, "p75_merged_pr_lines": None,
                                            "median_merged_pr_nontest_lines": None})


class TestLearnStyleSources(unittest.TestCase):
    """Bug j: `learn` measured Dependabot PR bodies and quoted the contributor's own unpushed commit as house style."""
    def setUp(self):
        self.up = make_repo({"src/core.js": "// upstream comment\nconst a = 1;\n"})
        work = tempfile.mkdtemp(prefix="crucible-clone-")
        sh(work, "git", "clone", "-q", self.up, "c")
        self.c = os.path.join(work, "c")
        sh(self.c, "git", "config", "user.email", "t@t"); sh(self.c, "git", "config", "user.name", "t")
        sh(self.c, "git", "checkout", "-qb", "fix")
        open(os.path.join(self.c, "src", "core.js"), "w").write("// LOCAL UNPUSHED narration\nconst a = 2;\n")
        open(os.path.join(self.c, "src", "local_only.js"), "w").write("// LOCAL ONLY FILE\n")
        sh(self.c, "git", "add", "-A"); sh(self.c, "git", "commit", "-qm", "local work")
        self.prompts = []

        def pr(num, login, body, typ="User"):
            return {"number": num, "title": f"Fix thing {num}", "body": body, "merged_at": "2026-11-01T00:00:00Z",
                    "html_url": f"https://github.com/o/r/pull/{num}", "author_association": "CONTRIBUTOR",
                    "user": {"login": login, "type": typ}}
        self.pulls = [pr(1, "dependabot[bot]", "Bumps lodash. " + "release notes " * 400, "Bot"),
                      pr(2, "renovate", "Update dependency x. " + "changelog " * 400),
                      pr(3, "alice", "Fixes #5.\n\nShort human body."), pr(4, "bob", "Fixes #6.\n\nAnother short one.")]

        def fake_gh(path, check=False):
            return self.pulls if path.startswith("repos/o/r/pulls?") else []

        def fake_claude(prompt, *a, **k):
            self.prompts.append(prompt)
            return {"tone": "t", "comment_conventions": "c", "callouts": "x", "avoid": "y"}, 0.0
        self._orig = (S.gh_json, S.claude)
        S.gh_json, S.claude = fake_gh, fake_claude

    def tearDown(self):
        S.gh_json, S.claude = self._orig

    def test_bots_excluded_and_code_from_upstream_branch(self):
        m = S.learn_style(self.c, "o/r", "o__r_bugj", log=lambda *_: None)
        style_md = open(os.path.join(S.project_dir("o__r_bugj"), "STYLE.md")).read()
        self.assertIsNone(m["body"]["p75_words"])                      # 2 PRs: too few for a p75
        self.assertNotIn("p75", style_md)                              # so none is shown, nor its rule
        self.assertEqual(m["prs_sampled"], 2)
        self.assertLess(m["body"]["median_words"], 10)
        self.assertNotIn("Bumps lodash", " ".join(e["body"] for e in m["examples"]))
        self.assertEqual(m["code_ref"], "origin/main")
        self.assertIn("upstream comment", self.prompts[0])
        self.assertNotIn("LOCAL", self.prompts[0])
        self.assertEqual(m["comment_density_median"], 50.0)
        self.assertEqual(m["learn_version"], U.LEARN_VERSION)  # a fresh learn is never reported as stale
        self.assertEqual(R.learned_data("o__r_bugj")["status"], "pass")

    def test_length_baseline_from_outside_contributors(self):
        """three-mesh-bvh 2026-11-06: the repeat-author sample is the owner's own one-line PRs (median 17), so a
        183-word contributor body was a medium "length reads as generated"; outside contributors' median is 144.5."""
        def pr(num, login, assoc, n_words, typ="User"):
            return {"number": num, "title": f"T{num}", "body": "word " * n_words, "merged_at": "2026-11-01T00:00:00Z",
                    "html_url": f"https://github.com/o/r/pull/{num}", "author_association": assoc,
                    "user": {"login": login, "type": typ}}
        owner = [pr(i, "owner", "OWNER", 12) for i in range(1, 16)]
        outside = [pr(20 + i, f"c{i}", ("CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE")[i % 3], 140 + i) for i in range(6)]
        self.pulls = owner + outside + [pr(40, "dependabot[bot]", "CONTRIBUTOR", 900, "Bot"),
                                        pr(41, "x", "NONE", 900) | {"merged_at": None}]  # bot and unmerged: ignored
        m = S.learn_style(self.c, "o/r", "o__r_outside", log=lambda *_: None)
        self.assertEqual(m["body"]["median_words"], 12)  # the regulars' sample is unchanged
        self.assertEqual((m["body"]["outside_median_words"], m["body"]["outside_prs"]), (142, 6))
        style_md = open(os.path.join(S.project_dir("o__r_outside"), "STYLE.md")).read()
        self.assertIn("from outside contributors (6 merged PRs): median 142 words (p75 144, interpolated, exclusive)",
                      style_md)
        self.assertIn("median 12 words (p75 12, interpolated, exclusive)", style_md)   # every p75 names its rule
        self.assertEqual(S.ai_tells("word " * 183, m), [])
        tells = dict(S.ai_tells("word " * 400, m))  # falsifier: well past the outside norm still reads as long
        self.assertEqual(tells.get("length"), "400 words vs median 142 of 6 merged PRs from outside contributors")
        # fewer than 5 outside PRs: no outside baseline, the regulars' median is used as before
        self.pulls = owner + outside[:4]
        m = S.learn_style(self.c, "o/r", "o__r_outside", log=lambda *_: None)
        self.assertNotIn("outside_median_words", m["body"])
        self.assertEqual(dict(S.ai_tells("word " * 183, m)).get("length"), "183 words vs project median 12")

    def _metered(self, cost, fail=False):
        """A stand-in for util.claude: the budget is charged before the result is checked, as in the real call."""
        def fake(prompt, model, schema, cwd, budget=None, **k):
            budget.add(cost)
            if fail:
                raise U.Failed("model call failed (error_max_turns)")
            if "rules" in schema.get("properties", {}):
                return {"rules": [{"rule": "r", "why": "w", "sources": ["s"]}]}, cost
            return {"tone": "t", "comment_conventions": "c", "callouts": "x", "avoid": "y"}, cost
        return fake

    def test_style_call_cost_is_recorded(self):
        """11-07 exchange miss: the style call's cost was discarded, so 9 style calls went unmetered."""
        S.claude = self._metered(0.37)
        m = S.learn_style(self.c, "o/r", "o__r_cost", log=lambda *_: None)
        self.assertEqual(m["cost_usd"], 0.37)
        self.assertEqual(U.read_json(os.path.join(S.project_dir("o__r_cost"), "style.json"))["cost_usd"], 0.37)

    def test_failed_style_call_is_still_metered(self):
        S.claude = self._metered(0.12, fail=True)
        m = S.learn_style(self.c, "o/r", "o__r_cost_fail", log=lambda *_: None)
        self.assertIn("convention extraction failed", m["conventions"]["tone"])
        self.assertEqual(m["cost_usd"], 0.12)

    def test_run_learn_reports_rules_plus_style_spend(self):
        from crucible import learn as L
        S.claude = self._metered(0.37)
        orig = (L.collect, L.docs_text, L.claude, L.upstream_slug)
        L.collect = lambda slug, n, log: ([{"number": 1}], [{"pr": 1, "url": "u", "path": "", "body": "b"}], [(10, 4), (20, 9)])
        L.docs_text, L.claude, L.upstream_slug = (lambda slug: ""), self._metered(0.41), (lambda repo: "o/r")
        logs = []
        try:
            meta = L.run_learn(self.c, log=logs.append)
        finally:
            L.collect, L.docs_text, L.claude, L.upstream_slug = orig
        self.assertEqual(meta["total_cost_usd"], 0.78)
        self.assertIn("learn cost $0.78 (rules $0.41, style $0.37)", logs)
        d = S.project_dir(U.project_key(self.c))
        self.assertEqual(U.read_json(os.path.join(d, "meta.json"))["cost_usd"], 0.41)
        self.assertNotIn("total_cost_usd", U.read_json(os.path.join(d, "meta.json")))
        self.assertEqual(U.read_json(os.path.join(d, "style.json"))["cost_usd"], 0.37)

    def test_rules_md_names_the_nontest_median_only_when_known(self):
        from crucible import learn as L
        S.claude = self._metered(0.0)
        d = S.project_dir(U.project_key(self.c))
        orig = (L.collect, L.docs_text, L.claude, L.upstream_slug)
        L.docs_text, L.claude, L.upstream_slug = (lambda slug: ""), self._metered(0.0), (lambda repo: "o/r")
        try:
            for sizes, want in (([(10, 4), (20, 6)], "Median merged PR: 15 changed lines (5 outside tests)."),
                                ([(10, None), (20, None)], "Median merged PR: 15 changed lines.")):
                L.collect = lambda slug, n, log, s=sizes: ([{"number": 1}], [{"pr": 1, "url": "u", "path": "", "body": "b"}], s)
                L.run_learn(self.c, log=lambda *_: None)
                self.assertIn(want, open(os.path.join(d, "rules.md")).read())
        finally:
            L.collect, L.docs_text, L.claude, L.upstream_slug = orig

    def test_run_learn_spend_without_comments_or_a_rules_call(self):
        from crucible import learn as L
        S.claude = self._metered(0.37)
        orig = (L.collect, L.docs_text, L.upstream_slug)
        L.collect, L.docs_text, L.upstream_slug = (lambda slug, n, log: ([], [], [(10, 4)])), (lambda slug: ""), (lambda r: "o/r")
        logs = []
        try:
            meta = L.run_learn(self.c, log=logs.append)
            self.assertEqual(meta["total_cost_usd"], 0.37)
            self.assertIn("learn cost $0.37 (rules $0, style $0.37)", logs)
            self.assertNotIn("cost_usd", U.read_json(os.path.join(S.project_dir(U.project_key(self.c)), "meta.json")))
            self.assertEqual(L.run_learn(self.c, style=False, log=logs.append)["total_cost_usd"], 0)
        finally:
            L.collect, L.docs_text, L.upstream_slug = orig

    def test_failed_rules_call_reports_its_spend(self):
        from crucible import learn as L
        orig = (L.collect, L.docs_text, L.claude, L.upstream_slug)
        L.collect = lambda slug, n, log: ([{"number": 1}], [{"pr": 1, "url": "u", "path": "", "body": "b"}], [(10, 4)])
        L.docs_text, L.claude, L.upstream_slug = (lambda slug: ""), self._metered(0.41, fail=True), (lambda r: "o/r")
        try:
            with self.assertRaisesRegex(U.Failed, r"error_max_turns.*learn cost \$0\.41 spent on the rules call"):
                L.run_learn(self.c, log=lambda *_: None)
            L.claude = self._metered(0, fail=True)        # a timeout: no cost figure, so no "$0 spent" claim
            with self.assertRaises(U.Failed) as cm:
                L.run_learn(self.c, log=lambda *_: None)
            self.assertNotIn("learn cost", str(cm.exception))
        finally:
            L.collect, L.docs_text, L.claude, L.upstream_slug = orig

    def test_falls_back_to_head_without_a_base_branch(self):
        d = make_repo({"x.py": "# hi\nx = 1\n"})
        sh(d, "git", "branch", "-m", "main", "topic")
        ref, files, read = S.upstream_files(d)
        self.assertEqual((ref, files), ("HEAD", ["x.py"]))
        self.assertIn("# hi", read("x.py"))

    def test_collect_skips_bot_prs_and_bot_comments(self):
        from crucible import learn as L
        comments = [{"author_association": "MEMBER", "body": "Please add a test.", "user": {"login": "carol"}},
                    {"author_association": "MEMBER", "body": "Coverage report", "user": {"login": "codecov[bot]", "type": "Bot"}}]

        def fake_gh(path, check=False):
            if path.startswith("repos/o/r/pulls?"):
                return self.pulls
            if "/comments" in path and "issues/3/" in path:
                return comments
            return {"additions": 1, "deletions": 1} if re.match(r"repos/o/r/pulls/\d+$", path) else []
        orig = L.gh_json
        L.gh_json = fake_gh
        try:
            merged, got, sizes = L.collect("o/r", log=lambda *_: None)
        finally:
            L.gh_json = orig
        self.assertEqual([p["number"] for p in merged], [3, 4])
        self.assertEqual([c["body"] for c in got], ["Please add a test."])
        self.assertEqual(sizes, [(2, 2), (2, 2)])

    def test_non_utf8_source_does_not_crash(self):
        d = make_repo({"a.js": "x\n"})
        open(os.path.join(d, "a.js"), "wb").write(b"// caf\xe9\nconst x = 1;\n")
        sh(d, "git", "commit", "-qam", "latin-1")
        ref, _files, read = S.upstream_files(d)
        self.assertEqual(ref, "main")
        self.assertTrue(read("a.js").startswith("// caf\ufffd"))
        self.assertEqual(read("missing.js"), "")

    def test_non_ascii_path_is_listed_and_read(self):
        d = make_repo({"src/café.js": "// accent\nconst x = 1;\n"})
        sh(d, "git", "config", "core.quotepath", "true")   # git's default; a global false would hide the bug
        _ref, files, read = S.upstream_files(d)
        self.assertEqual(files, ["src/café.js"])
        self.assertIn("// accent", read("src/café.js"))

    def test_is_bot(self):
        self.assertTrue(U.is_bot({"login": "dependabot[bot]", "type": "Bot"}))
        self.assertTrue(U.is_bot({"login": "Renovate", "type": "User"}))
        self.assertTrue(U.is_bot("github-actions[bot]"))
        self.assertFalse(U.is_bot({"login": "alice", "type": "User"}))
        self.assertFalse(U.is_bot(None))


class TestPackaging(unittest.TestCase):
    """`pipx install git+…` must give a working `crucible`: the entry point resolves and the files it reads ship."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_guide_ships_inside_the_package(self):
        from crucible import assist
        self.assertTrue(os.path.isfile(assist.DOCS), assist.DOCS)
        self.assertEqual(os.path.dirname(os.path.dirname(assist.DOCS)), os.path.join(self.ROOT, "crucible"))

    def test_entry_point_and_package_data(self):
        import fnmatch, importlib
        try:
            import tomllib
        except ImportError:   # Python 3.10; CI's install step still covers the build there
            self.skipTest("tomllib needs Python 3.11+")
        cfg = tomllib.load(open(os.path.join(self.ROOT, "pyproject.toml"), "rb"))
        mod, fn = cfg["project"]["scripts"]["crucible"].split(":")
        self.assertTrue(callable(getattr(importlib.import_module(mod), fn)))
        self.assertEqual(cfg["project"]["dependencies"], [])
        from crucible import assist
        rel = os.path.relpath(assist.DOCS, os.path.join(self.ROOT, "crucible"))
        self.assertTrue(any(fnmatch.fnmatch(rel, g) for g in cfg["tool"]["setuptools"]["package-data"]["crucible"]), rel)

    def test_eval_outside_a_clone_says_why(self):
        from crucible import evalrun
        orig = evalrun.EVAL_DIR
        evalrun.EVAL_DIR = tempfile.mkdtemp(prefix="crucible-noeval-")
        try:
            with self.assertRaises(SystemExit) as cm:
                evalrun.run_eval(type("A", (), {"cases": None})())
            self.assertIn("git clone", str(cm.exception))
        finally:
            evalrun.EVAL_DIR = orig


class TestWaivers(unittest.TestCase):
    def test_waiver_unblocks_only_the_waived_failure(self):
        from crucible.review import ready_after_waivers
        ready = {"items": [{"item": "tests updated for behaviour change", "status": "fail"},
                           {"item": "issue linked", "status": "pass"}]}
        self.assertFalse(ready_after_waivers(ready, {}))
        self.assertTrue(ready_after_waivers(ready, {"tests updated for behaviour change": "no WebGPU backend test suite"}))
        ready["items"].append({"item": "no formatting-only churn", "status": "fail"})
        self.assertFalse(ready_after_waivers(ready, {"tests updated for behaviour change": "x"}))


class TestClaudeCall(unittest.TestCase):
    def test_prompt_is_sent_on_stdin_not_argv(self):
        # --allowedTools is variadic, so a trailing positional prompt was parsed as a tool name
        import json
        from unittest import mock
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"], seen["input"] = cmd, kw.get("input")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"structured_output": {"ok": True}}), "")

        with mock.patch.object(U.subprocess, "run", fake_run):
            out, _ = U.claude("PROMPT-TEXT", "m", {"type": "object"}, ".")
        self.assertEqual(out, {"ok": True})
        self.assertEqual(seen["input"], "PROMPT-TEXT")
        self.assertNotIn("PROMPT-TEXT", seen["cmd"])


    def test_verifier_can_run_python_tests_and_probes_without_bytecode(self):
        # 58 of 149 stored Python verifications had `python3 -m unittest` or `python3 -c` refused and fell back to
        # reading; the verifier gets the same reach on Python as `node:*` gives it on JS
        import json
        from unittest import mock
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"], seen["env"] = cmd, kw.get("env")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"structured_output": {"ok": True}}), "")

        with mock.patch.object(U.subprocess, "run", fake_run):
            U.claude("p", "m", {"type": "object"}, ".", tools=U.TOOLS_RUN)
        allowed = seen["cmd"][seen["cmd"].index("--allowedTools") + 1].split(",")
        for rule in ("Bash(python3 -m unittest:*)", "Bash(python3 -c:*)", "Bash(python -m unittest:*)",
                     "Bash(python3 -m pytest:*)", "Bash(node:*)"):
            self.assertIn(rule, allowed)
        self.assertFalse(any(r.startswith(("Bash(python3:", "Bash(rm", "Bash(git commit", "Bash(git push"))
                             for r in allowed), allowed)   # runners only, never a bare interpreter or a write verb
        self.assertEqual(seen["env"]["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertNotIn("python3 -c", ",".join(U.TOOLS_READ))   # reviewers and tool-less calls stay read-only
        self.assertIn("python3 -m unittest", V.verify_prompt(
            {"title": "t", "file": "a.py", "line": 1, "severity": "low", "wrong_if": "w"}, "code"))

    def test_prose_answer_without_structured_output_is_typed(self):
        # bug l: the CLI reports subtype "success" with the verdict in `result` when every StructuredOutput call
        # was rejected; callers need that text, not just a generic failure
        import json
        from unittest import mock
        payload = {"subtype": "success", "is_error": False, "result": "Verdict: the claim does not hold."}

        def fake_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

        with mock.patch.object(U.subprocess, "run", fake_run):
            with self.assertRaises(U.NoStructuredOutput) as cm:
                U.claude("p", "m", {"type": "object"}, ".")
        self.assertEqual(cm.exception.text, "Verdict: the claim does not hold.")
        for bad in ({"subtype": "error_max_turns", "is_error": True, "result": "x"}, {"subtype": "success", "result": ""}):
            payload = bad
            with mock.patch.object(U.subprocess, "run", fake_run):
                with self.assertRaises(U.Failed) as cm:
                    U.claude("p", "m", {"type": "object"}, ".")
            self.assertNotIsInstance(cm.exception, U.NoStructuredOutput)


class TestVerifierSalvage(unittest.TestCase):
    """Bug l: the verifier's StructuredOutput call was rejected ("must have required property 'confidence'") and the
    finding came back unverified although the prose held a clear verdict (5 of 415 verifications, 2026-11-04)."""
    F = {"title": "off by one", "file": "a.js", "line": 3, "severity": "medium", "wrong_if": "x"}

    def run_tiered(self, fake, tiers, cache=None):
        from unittest import mock
        env = {"CRUCIBLE_CACHE": cache, "CRUCIBLE_CACHE_VERIFY": "1"} if cache else {"CRUCIBLE_CACHE_VERIFY": "0"}
        with mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, env):
            return V.verify_tiered(self.F, "code", ".", None, tiers)

    def test_prose_verdict_is_transcribed_not_left_unverified(self):
        calls = []

        def fake(prompt, model, schema, cwd, budget=None, tools=None, **kw):
            calls.append((model, tools))
            if model == "strong":
                raise U.NoStructuredOutput("model call failed (success): ...", "**Verdict: claim falsified.** I ran it.")
            self.assertIn("claim falsified", prompt)
            return {"keep": False, "severity": "medium", "confidence": "high", "method": "executed",
                    "actions": "ran it", "evidence": "falsified"}, 0.001
        v, trail = self.run_tiered(fake, ["strong"])
        self.assertFalse(v["keep"])
        self.assertEqual(calls, [("strong", V.TOOLS_RUN), (V.SALVAGE_MODEL, None)])   # transcription runs no tools
        self.assertTrue(trail[0]["salvaged"])
        self.assertEqual(v["confidence"], "medium")       # second-hand: never high

    def test_salvaged_cheap_verdict_escalates_and_is_not_cached(self):
        calls = []

        def fake(prompt, model, schema, cwd, budget=None, tools=None, **kw):
            calls.append(model)
            if model == "cheap":
                raise U.NoStructuredOutput("x", "Verdict: claim falsified.")
            return {"keep": False, "severity": "low", "confidence": "high", "method": "read",
                    "actions": "a", "evidence": "e"}, 0
        with tempfile.TemporaryDirectory() as d:
            self.run_tiered(fake, ["cheap", "strong"], cache=d)
            self.assertEqual(calls, ["cheap", V.SALVAGE_MODEL, "strong"])   # a transcription is never final
            calls.clear()
            self.run_tiered(fake, ["cheap", "strong"], cache=d)
            self.assertEqual(calls[0], "cheap")                              # not replayed from the cache
            self.assertTrue(os.listdir(d))                                   # the first-hand verdict was cached

    def test_a_failed_transcription_fails_closed(self):
        def fake(prompt, model, *a, **kw):
            if model == "strong":
                raise U.NoStructuredOutput("x", "Verdict: holds.")
            raise U.Failed("model call timed out after 300s")
        with self.assertRaises(U.Failed):            # run_review keeps the finding as "unverified"
            self.run_tiered(fake, ["strong"])

    def test_other_failures_still_fail_closed(self):
        def fake(*a, **kw):
            raise U.Failed("model call timed out after 1500s")
        with self.assertRaises(U.Failed):
            self.run_tiered(fake, ["strong"])

    def test_report_marks_transcribed_verdicts(self):
        tiers = [{"model": "cheap", "salvaged": True}, {"model": "strong"}]
        self.assertEqual(V.transcribed_note({"tiers": tiers}), "")          # the strong tier decided it first-hand
        self.assertIn("transcribed", V.transcribed_note({"tiers": tiers[:1]}))
        self.assertEqual(V.transcribed_note({"status": "unverified", "reason": "x"}), "")
        f = dict(self.F, id="CR-1", problem="p", fix="x", verification={
            "status": "dropped", "method": "read", "actions": "a", "evidence": "falsified", "tiers": tiers[:1]})
        rev = {"repo": "o__r", "sha": "a" * 40, "status": "done", "readiness": {"items": []}, "findings": [],
               "dropped": [f], "coverage": {"reviewed": 1, "files": 1, "missing": [], "complete": True}, "review_model": "r",
               "verify_model": "v", "base_ref": "main", "base": "b" * 40, "cost_usd": 0, "checks": {}}
        self.assertIn("(`a.js:3`) (transcribed from the verifier's prose): falsified", V.report(rev, {}))

    def test_short_fields_come_before_free_text(self):
        keys = list(V.VERIFY_SCHEMA["properties"])
        self.assertLess(keys.index("confidence"), keys.index("evidence"))
        self.assertEqual(keys[-1], "evidence")
        self.assertEqual(set(V.VERIFY_SCHEMA["required"]), set(keys))


class TestRealUseBugs(unittest.TestCase):
    """Regression tests for bugs found while reviewing real upstream PRs (real-use bugs a–e)."""

    def test_a_bare_pr_number_is_not_an_issue_link(self):
        self.assertIsNone(R.linked_issue("This overlaps #2693 and #2694."))
        self.assertEqual(R.linked_issue("Closes #2823\n\nOverlaps #2693."), 2823)
        self.assertEqual(R.linked_issue("Related issue: #34697"), 34697)
        self.assertEqual(R.linked_issue("see https://github.com/o/r/issues/77"), 77)
        self.assertIsNone(R.linked_issue("Closes #(issue_number)"))

    def test_a_placeholder_is_reported(self):
        for t in ("Closes #(issue_number)", "Fixes #ISSUE", "Related issue: #XXXX", "closes #<n>"):
            self.assertIsNotNone(R.issue_placeholder(t), t)
        self.assertIsNone(R.issue_placeholder("Closes #12"))

    def test_b_monorepo_checks_use_the_touched_package(self):
        from crucible import checks as C
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "package.json"), "w").write('{"name":"root","scripts":{"test":"nx run-many -t test"}}')
            open(os.path.join(d, "nx.json"), "w").write("{}")
            pk = os.path.join(d, "packages", "core", "postgrest-js")
            os.makedirs(os.path.join(pk, "src"))
            open(os.path.join(pk, "package.json"), "w").write('{"name":"pg","scripts":{"test":"jest","lint":"eslint ."}}')
            det = C.detect(d, "x", ["packages/core/postgrest-js/src/PostgrestClient.ts"])
            self.assertEqual({c["cwd"] for c in det["checks"]}, {"packages/core/postgrest-js"})
            self.assertEqual(sorted(c["name"].split()[-1] for c in det["checks"]), ["lint", "test"])
            self.assertEqual(C.detect(d, "x", ["README.md"])["checks"][0].get("cwd"), None)  # falls back to the root

    def test_c_polish_keeps_issue_link_lines(self):
        body, restored = S.keep_required_lines("Closes #12\n\nFixes the thing.", "Fixes the thing, cleanly.")
        self.assertEqual(restored, ["Closes #12"])
        self.assertTrue(body.startswith("Closes #12\n\n"))
        body, restored = S.keep_required_lines("Text.\n\nRelated issue: #5", "Text, better.")
        self.assertTrue(body.endswith("Related issue: #5"))
        self.assertEqual(S.keep_required_lines("Closes #1\nx", "Closes #1\ny")[1], [])

    def test_c_polish_keeps_reworded_link_paragraph_once(self):
        # DRG-259 (pathtracer-sheen): a paragraph opening "Related to #1010:" that the rewrite reworded but kept
        # with the same link must not be appended again
        url = "https://github.com/o/r/pull/1010#issuecomment-7"
        orig = f"Title line\n\nRelated to #1010: sheen from the list in {url}. Same pattern as #1018.\n\nTested."
        new = f"Related to #1010: sheen, from the list in {url}. This follows #1018.\n\nTested."
        body, restored = S.keep_required_lines(orig, new)
        self.assertEqual((body, restored), (new, []))
        self.assertEqual(S.keep_required_lines(orig, new.replace(f"{url}.", f"{url}, as before."))[1], [])
        # the rewrite dropped the URL: the original goes back
        self.assertEqual(S.keep_required_lines(orig, "Related to #1010: sheen.\n\nTested.")[1], [orig.split("\n")[2]])
        # a closing paragraph reworded to a non-closing one still loses "Fixes": put it back
        fx = "Fixes #12: the parser crashed on empty input, so it now returns early."
        self.assertEqual(S.keep_required_lines(fx, "Related to #12: the parser no longer crashes on empty input.")[1], [fx])
        self.assertEqual(S.keep_required_lines(fx, "Fixes #12. The parser returned early on empty input.")[1], [])
        # cut down to a bare link (review71 CR-e5460416): the sentence goes back in the link's place
        self.assertEqual(S.keep_required_lines(fx + "\n\nTested.", "Fixes #12\n\nTested."), (fx + "\n\nTested.", [fx]))

    def test_d_polished_draft_is_not_judged_implicitly(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "PR_DRAFT.polished.md"), "w").write("# P\n\npolished")
            self.assertEqual(R.find_draft(d), (None, ""))
            open(os.path.join(d, "PR_DRAFT.md"), "w").write("# T\n\nmine")
            self.assertTrue(R.find_draft(d)[0].endswith("PR_DRAFT.md"))
            self.assertTrue(R.find_draft(d, os.path.join(d, "PR_DRAFT.polished.md"))[0].endswith("polished.md"))

    def test_e_cache_key_ignores_volatile_check_output(self):
        a = {"results": [{"cmd": "npm test", "status": "pass", "tail": "done in 1.2s"}]}
        b = {"results": [{"cmd": "npm test", "status": "pass", "tail": "done in 3.9s"}]}
        self.assertEqual(V.facts_key(a), V.facts_key(b))
        self.assertNotEqual(V.facts_key(a), V.facts_key({"results": [{"cmd": "npm test", "status": "fail"}]}))


class TestTiers(unittest.TestCase):
    def test_tier_selection(self):
        os.environ.pop("CRUCIBLE_VERIFY_CHEAP", None)
        self.assertEqual(V.verify_tiers("claude-sonnet-5-5"), ["claude-haiku-5-5", "claude-sonnet-5-5"])
        self.assertEqual(V.verify_tiers("claude-sonnet-5-5", no_tiers=True), ["claude-sonnet-5-5"])
        os.environ["CRUCIBLE_VERIFY_CHEAP"] = "none"
        try:
            self.assertEqual(V.verify_tiers("claude-sonnet-5-5"), ["claude-sonnet-5-5"])
        finally:
            os.environ.pop("CRUCIBLE_VERIFY_CHEAP")

    def test_escalation_rules(self):
        self.assertTrue(V.needs_escalation({"keep": True, "severity": "important", "confidence": "high"}))
        self.assertTrue(V.needs_escalation({"keep": False, "severity": "low", "confidence": "medium"}))
        self.assertFalse(V.needs_escalation({"keep": False, "severity": "important", "confidence": "high"}))
        self.assertFalse(V.needs_escalation({"keep": True, "severity": "low", "confidence": "high"}))


class TestIncremental(unittest.TestCase):
    def test_split_prev_carries_untouched_and_reverifies_touched(self):
        prev = [{"source": "review", "file": "a.js", "line": 6, "title": "off by one"},
                {"source": "review", "file": "b.js", "line": 5, "title": "lastN(0)"},
                {"source": "review", "file": "a.js", "line": 40, "title": "far below"},
                {"source": "style", "file": "PR_DRAFT.md", "line": 1, "title": "length"}]
        # a.js: lines 6..6 replaced, and 2 lines added at 20 → line 40 moves to 42
        diff = ("diff --git a/a.js b/a.js\n--- a/a.js\n+++ b/a.js\n@@ -6 +6 @@\n-x\n+y\n@@ -20,0 +21,2 @@\n+p\n+q\n")
        ranges, hunks = D.changed_old_ranges(diff), D.hunks_old_new(diff)
        carried, touched = V.split_prev(prev, ranges, hunks, "f" * 40)
        self.assertEqual([f["title"] for f in touched], ["off by one"])
        self.assertEqual({f["title"]: f["line"] for f in carried}, {"lastN(0)": 5, "far below": 42})
        self.assertTrue(all(f["carried_from"] == "f" * 10 for f in carried))
        # an edited draft: a finding on it is re-verified under either label; one on the code still carries
        prev2 = [{"source": "review", "file": "/t/body.md", "line": 3, "title": "stale figure", "draft_changed": True},
                 {"source": "review", "file": "b.js", "line": 5, "title": "lastN(0)"}]
        carried, touched = V.split_prev(prev2, {}, {}, "f" * 40, draft_files={"PR_DRAFT.md", "/t/body.md"})
        self.assertEqual([(f["title"], f["line"], f["draft_changed"]) for f in touched], [("stale figure", 3, True)])
        self.assertEqual([f["title"] for f in carried], ["lastN(0)"])
        # unedited (no draft_files): it carries, and an earlier round's draft_changed doesn't ride along
        carried, _ = V.split_prev(prev2, {}, {}, "f" * 40)
        self.assertNotIn("draft_changed", carried[0])

    def test_absence_finding_reverified_when_its_anchor_changes(self):
        # ROADMAP item 1 (the peer reviewer exchange 2026-11-05): "no test for X" cites X, but the fix lands in a test file, so
        # its own lines never change. It is re-verified when its anchor changed, and carried otherwise.
        prev = [{"source": "review", "file": "r.py", "line": 9, "title": "Guard is subtle", "anchor_files": ["t.py"]},
                {"source": "review", "file": "r.py", "line": 9, "title": "Docs gap", "anchor_files": ["README.md"]},
                {"source": "review", "file": "r.py", "line": 9, "title": "No test for the new recheck guard"},
                {"source": "review", "file": "r.py", "line": 9, "title": "Off-by-one in the guard"}]
        carried, touched = V.split_prev(prev, {}, {}, "f" * 40, changed=["t.py"], known=["t.py", "README.md", "r.py"])
        self.assertEqual({f["title"]: f["anchor_changed"] for f in touched},
                         {"Guard is subtle": ["t.py"], "No test for the new recheck guard": ["t.py"]})
        self.assertEqual(sorted(f["title"] for f in carried), ["Docs gap", "Off-by-one in the guard"])
        # nothing changed since: every finding carries, absence or not
        carried, touched = V.split_prev(prev, {}, {}, "f" * 40, changed=[])
        self.assertEqual((len(carried), touched), (4, []))
        # an earlier round's anchor_changed doesn't ride along into this round's re-verify
        old = [dict(prev[3], anchor_changed=["t.py"], line=9)]
        ranges = D.changed_old_ranges("diff --git a/r.py b/r.py\n--- a/r.py\n+++ b/r.py\n@@ -9 +9 @@\n-x\n+y\n")
        _, touched = V.split_prev(old, ranges, {}, "f" * 40, changed=["r.py"])
        self.assertNotIn("anchor_changed", touched[0])
        # a never-judged one (failed call, retries left) keeps the flag, and its failures on the old code don't count
        failed = dict(prev[2], verification={"status": "unverified", "reason": "model call failed", "attempts": 2})
        _, touched = V.split_prev([failed], {}, {}, "f" * 40, changed=["t.py"], known=["t.py", "r.py"])
        self.assertEqual((touched[0]["anchor_changed"], touched[0]["verification"]["attempts"]), (["t.py"], 0))

    def test_anchor_hits_tolerate_a_wrong_guess(self):
        known = {"tests/test_core.py", "crucible/review.py", "crucible/util.py", "CHANGELOG.md"}
        # a real anchor must change itself; an edit next to it (crucible/util.py) costs no re-verify
        self.assertEqual(V.anchor_hits(["tests/test_core.py"], {"tests/test_core.py", "README.md"}, known),
                         ["tests/test_core.py"])
        self.assertEqual(V.anchor_hits(["crucible/review.py"], {"crucible/util.py"}, known), [])
        self.assertEqual(V.anchor_hits(["CHANGELOG.md"], {"tests/x/t.py"}, known), [])
        # an imagined test file: any change in its directory counts, also next to a real anchor (CR-398406d7)
        self.assertEqual(V.anchor_hits(["tests/test_review.py"], {"tests/test_core.py", "README.md"}, known),
                         ["tests/test_core.py"])
        self.assertEqual(V.anchor_hits(["tests/test_review.py", "CHANGELOG.md"], {"tests/test_core.py"}, known),
                         ["tests/test_core.py"])
        # an imagined file at the root or in a directory that doesn't exist: any change counts
        self.assertEqual(V.anchor_hits(["test_review.py"], {"crucible/util.py"}, known), ["crucible/util.py"])
        self.assertEqual(V.anchor_hits(["spec/review.spec.js"], {"crucible/util.py"}, known), ["crucible/util.py"])
        self.assertEqual(V.absence_anchor({"title": "x", "anchor_files": ["./tests/test_core.py"]}), ["tests/test_core.py"])

    def test_absence_rx_falsifiers(self):
        # real titles from ~/.crucible/reviews (2026-11-04/05): these say something is missing ...
        for t in ["No test for the new recheck guard on transcribed verdicts", "No CHANGELOG entry for a user-visible "
                  "behaviour change", "Report line, cache behaviour and failure of the salvage call are untested",
                  "Skinned-tangent exclusion from the copy path isn't covered", "Tests don't cover the ordering the fix "
                  "depends on", "The perf test never exercises untracked paths", "New scoring rule only partly tested",
                  "Missing comment on why the normalisation replaces with a space"]:
            self.assertIsNotNone(V.absence_anchor({"title": t}), t)
        # ... and these are about code that is there, so their cited lines decide
        for t in ["New trailing \\b in TESTED_RX stops matching plurals", "README overstates the guarantee of the clean "
                  "re-run", "Garbled changelog sentence from a bad merge of two clauses", "Wall-clock assertion in a "
                  "unit test", "New test only fails without the fix under git's default quotepath",
                  "Docstring says both diffs have 3 context lines, but ours is parsed with --unified=5"]:
            self.assertIsNone(V.absence_anchor({"title": t}), t)
        # one title per word, optional s and bound of ABSENCE_RX, so dropping any of them fails (2026-11-27 mutation
        # pass: 16 of 55 killed before these). Real titles from ~/.crucible/reviews unless marked (made up).
        for t in ["Collection-setter reorder has no test", "Array/Set paths named in the comment have no tests",
                  "New ValueError from public `branch_path` is missing from the changelog",
                  "TwoSum comparison lacks an attribution comment, and the 'why' is dense",
                  "Retry path lacking tests",  # (made up)
                  "New prompt and spend path without a CHANGELOG line or eval/cost evidence",
                  "Changelog entry omits the test count the previous entries carry",
                  "No StateView/@view coverage for the new sort fallback and restate paths",  # a 16-char gap
                  "No falsifier for the docs/ exemption leaking into agent or prompt files",
                  "New flag has no documentation", "No README line for the new env var",  # (made up)
                  "No release-notes entry for the removed option",  # (made up)
                  "Large new logic with no comments",
                  "Full eval shows false blocking rising from 0 to 1, with no note or rerun",
                  "Comment stripping in the signature is untested", "Detached-superproject fallback is not tested",
                  "Copy matrix never covers SharedArrayBuffer-backed geometry",
                  "Reaper test does not cover the reaper itself being signalled",
                  "Sub-worker failure path (WorkerPool onerror) is not covered by the new test",
                  "Retry claim in the test comment isn't exercised end-to-end",
                  "Benchmark numbers don't exercise the changed code and imply a speedup that is noise",
                  "Error paths aren't tested", "Suite doesn't exercise the Windows branch",  # (made up)
                  "Fixture setup does not test the cleanup path", "Return value is never asserted",  # (made up)
                  "New exit code is not documented", "Fallback isn't  covered",  # (made up; two spaces)
                  "No case for the Windows separator fix, in tests"]:  # (made up) a 40-char gap, the bound
            self.assertIsNotNone(V.absence_anchor({"title": t}), t)
        for t in ["Mono test runner leaks a thread on timeout",  # (made up) "no" inside a word
                  "API.md not regenerated for the changed docs and new option",  # "no" as a prefix
                  "Returns early with no lock when the latest version is cached",  # (made up) "test" inside a word
                  "New tests were inserted above the class docstring, so it is no longer a docstring",
                  "Lock order is not testable from the public API", "Global state makes the parser untestable",  # (made up)
                  "Test note ties the master failures to having no network, which is true only for the existing tests",
                  "Generator version bumps no longer excuse a hand-edit warning; the comment above still says they do",
                  "Returns no value. The comment above it says it returns the count",  # (made up)
                  "No case for the Windows separator fixes in tests"]:  # (made up) a 41-char gap, one past the bound
            self.assertIsNone(V.absence_anchor({"title": t}), t)
        self.assertEqual(V.absence_anchor({"title": "x", "anchor_files": ["t.py", "", 3]}), ["t.py"])

    def test_previous_review_same_base_complete_and_still_present(self):
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home"); repo = os.path.join(d, "r"); os.makedirs(repo)
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True,
                                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")).stdout.decode().strip()
            g("init", "-q", "-b", "main"); open(os.path.join(repo, "f"), "w").write("1"); g("add", "f"); g("commit", "-qm", "b")
            base = g("rev-parse", "HEAD"); g("checkout", "-qb", "x")
            open(os.path.join(repo, "f"), "w").write("2"); g("commit", "-qam", "c1"); c1 = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f"), "w").write("3"); g("commit", "-qam", "c2"); c2 = g("rev-parse", "HEAD")
            old = (V.HOME, U.HOME)
            V.HOME = U.HOME = home
            try:
                proj = "r"
                os.makedirs(os.path.join(home, "projects", proj)); os.makedirs(os.path.join(home, "reviews", proj, c1))
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"x": [c1]})
                rev = {"status": "done", "base": base, "coverage": {"complete": True}}
                U.write_json(os.path.join(home, "reviews", proj, c1, "review.json"), rev)
                self.assertEqual(V.previous_review(repo, proj, c2, base)[0], c1)
                self.assertEqual(V.previous_review(repo, proj, c2, "0" * 40), (None, None))       # base moved
                U.write_json(os.path.join(home, "reviews", proj, c1, "review.json"), dict(rev, coverage={"complete": False}))
                self.assertEqual(V.previous_review(repo, proj, c2, base), (None, None))          # incomplete
                U.write_json(os.path.join(home, "reviews", proj, c1, "review.json"), rev)
                # c1 amended (branch x reset to c1 first) is no ancestor of c1', but has the same merge-base: still the previous round
                g("checkout", "-qB", "x", c1); open(os.path.join(repo, "f"), "w").write("1a"); g("commit", "-q", "--amend", "-am", "c1'")
                c1a = g("rev-parse", "HEAD")
                self.assertFalse(V.is_ancestor(repo, c1, c1a))
                self.assertEqual(V.previous_review(repo, proj, c1a, base)[0], c1)
                # a commit that no longer exists (garbage-collected) can't be diffed against
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"x": ["f" * 40, c1]})
                os.makedirs(os.path.join(home, "reviews", proj, "f" * 40))
                U.write_json(os.path.join(home, "reviews", proj, "f" * 40, "review.json"), rev)
                self.assertEqual(V.previous_review(repo, proj, c1a, base)[0], c1)
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"x": ["f" * 40]})
                self.assertEqual(V.previous_review(repo, proj, c1a, base), (None, None))
                # the branch name reused for an unrelated change (no changed file in common): start over
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"x": [c1]})
                g("checkout", "-qB", "x", base); open(os.path.join(repo, "other"), "w").write("o"); g("add", "other")
                g("commit", "-qm", "unrelated"); u = g("rev-parse", "HEAD")
                self.assertEqual(V.previous_review(repo, proj, u, base), (None, None))
            finally:
                V.HOME, U.HOME = old


    def test_previous_review_detached_heads_dont_share_history(self):
        # the independent bench reviewed several PRs' heads in one checkout, detached: all recorded under "HEAD"
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home"); repo = os.path.join(d, "r"); os.makedirs(repo)
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True,
                                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")).stdout.decode().strip()
            g("init", "-q", "-b", "main"); open(os.path.join(repo, "f"), "w").write("1"); g("add", "f"); g("commit", "-qm", "b")
            base = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f"), "w").write("pr1"); g("commit", "-qam", "pr1"); a = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f"), "w").write("pr1 round 2"); g("commit", "-qam", "pr1 r2"); a2 = g("rev-parse", "HEAD")
            g("checkout", "-q", "--detach", base)
            open(os.path.join(repo, "f"), "w").write("pr2"); g("commit", "-qam", "pr2"); b = g("rev-parse", "HEAD")
            old = (V.HOME, U.HOME)
            V.HOME = U.HOME = home
            try:
                proj = "r"
                os.makedirs(os.path.join(home, "projects", proj)); os.makedirs(os.path.join(home, "reviews", proj, a))
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"HEAD": [a]})
                U.write_json(os.path.join(home, "reviews", proj, a, "review.json"),
                             {"status": "done", "base": base, "coverage": {"complete": True}})
                # another PR's head: same base, same file changed. On a branch this would read as an amend
                self.assertEqual(g("rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
                self.assertEqual(V.previous_review(repo, proj, b, base), (None, None))
                self.assertEqual(V.branch_history(repo, proj, b), [])
                # a later commit on top of the reviewed detached head is still its next round
                g("checkout", "-q", "--detach", a2)
                self.assertEqual(V.previous_review(repo, proj, a2, base)[0], a)
                # the same history on a named branch keeps the amend rule (unchanged behaviour)
                g("checkout", "-qb", "y", b)
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"y": [a]})
                self.assertEqual(V.previous_review(repo, proj, b, base)[0], a)
            finally:
                V.HOME, U.HOME = old

    def test_carry_forward_ignores_other_detached_heads(self):
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home"); repo = os.path.join(d, "r"); os.makedirs(repo)
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True,
                                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")).stdout.decode().strip()
            g("init", "-q", "-b", "main"); open(os.path.join(repo, "f"), "w").write("1\n2\n3\n"); open(os.path.join(repo, "g"), "w").write("g\n")
            g("add", "f", "g"); g("commit", "-qm", "b"); base = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f"), "w").write("1\nX\n3\n"); g("commit", "-qam", "pr1"); a = g("rev-parse", "HEAD")
            g("checkout", "-q", "--detach", base)
            open(os.path.join(repo, "f"), "w").write("1\nX\n3\n"); open(os.path.join(repo, "g"), "w").write("h\n")
            g("commit", "-qam", "pr2"); b = g("rev-parse", "HEAD")
            old = (V.HOME, U.HOME)
            V.HOME = U.HOME = home
            try:
                proj = "r"
                os.makedirs(os.path.join(home, "projects", proj)); os.makedirs(os.path.join(home, "reviews", proj, a))
                fnd = {"id": "f-2-x", "file": "f", "line": 2, "title": "t", "severity": "low"}
                U.write_json(os.path.join(home, "projects", proj, "branches.json"), {"HEAD": [a]})
                U.write_json(os.path.join(home, "reviews", proj, a, "review.json"), {"findings": [fnd]})
                U.write_json(os.path.join(home, "reviews", proj, a, "answers.json"), {"f-2-x": {"answer": "wontfix: pr1's reason"}})
                record = {"findings": [dict(fnd)]}
                V.carry_forward(repo, proj, b, record)
                self.assertNotIn("carried_answers", record)
                self.assertFalse(os.path.exists(os.path.join(home, "reviews", proj, b, "answers.json")))
            finally:
                V.HOME, U.HOME = old

    def test_waivers_are_per_commit_on_a_detached_head(self):
        with tempfile.TemporaryDirectory() as repo:
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True,
                                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")).stdout.decode().strip()
            g("init", "-q", "-b", "main"); open(os.path.join(repo, "f"), "w").write("1"); g("add", "f"); g("commit", "-qm", "b")
            self.assertEqual(V.waiver_key(repo), "main")
            base = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f"), "w").write("2"); g("commit", "-qam", "pr1"); a = g("rev-parse", "HEAD")
            g("checkout", "-q", "--detach", a)
            self.assertEqual(V.waiver_key(repo), "HEAD@" + a)
            g("checkout", "-q", "--detach", base); open(os.path.join(repo, "f"), "w").write("3"); g("commit", "-qam", "pr2")
            self.assertEqual(V.waiver_key(repo), "HEAD@" + g("rev-parse", "HEAD"))
            self.assertNotEqual(V.waiver_key(repo), "HEAD@" + a)

    def test_waive_on_one_detached_head_does_not_apply_to_another(self):
        import argparse, contextlib, io
        from crucible import cli
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home"); repo = os.path.join(d, "r"); os.makedirs(repo)
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True,
                                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")).stdout.decode().strip()
            g("init", "-q", "-b", "main"); open(os.path.join(repo, "f"), "w").write("1"); g("add", "f"); g("commit", "-qm", "b")
            base = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f"), "w").write("2"); g("commit", "-qam", "pr1"); a = g("rev-parse", "HEAD")
            g("checkout", "-q", "--detach", base); open(os.path.join(repo, "f"), "w").write("3"); g("commit", "-qam", "pr2")
            b = g("rev-parse", "HEAD")
            old = (V.HOME, U.HOME)
            V.HOME = U.HOME = home
            try:
                proj = U.project_key(repo)
                for sha in (a, b):
                    os.makedirs(os.path.join(home, "reviews", proj, sha))
                    U.write_json(os.path.join(home, "reviews", proj, sha, "review.json"),
                                 {"status": "done", "findings": [], "readiness": {"items": [{"item": "issue linked", "status": "fail"}]}})
                g("checkout", "-q", "--detach", a)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    cli.cmd_waive(argparse.Namespace(repo=repo, item="issue linked", reason="no tracker used in this project"))
                self.assertIn(f"detached commit {a[:10]}", out.getvalue())
                self.assertIn("issue linked", V.load_waivers(proj, V.waiver_key(repo)))      # what cmd_status reads
                g("checkout", "-q", "--detach", b)
                self.assertEqual(V.load_waivers(proj, V.waiver_key(repo)), {})
            finally:
                V.HOME, U.HOME = old

class TestEvalScoring(unittest.TestCase):
    def test_hits_and_scores(self):
        from crucible import evalrun as E
        exp = {"kind": "bug", "file": "src/a.js", "lines": [10], "keywords": ["off-by-one"]}
        self.assertTrue(E.hits({"file": "src/a.js", "line": 11, "title": "x", "problem": ""}, exp))
        self.assertFalse(E.hits({"file": "src/a.js", "line": 12, "title": "no tests for mean()", "problem": ""}, exp))
        self.assertTrue(E.hits({"file": "src/a.js", "line": 40, "title": "an off-by-one", "problem": ""}, exp))
        self.assertFalse(E.hits({"file": "src/b.js", "line": 10, "title": "off-by-one", "problem": ""}, exp))
        rev = {"status": "done", "cost_usd": 0.2, "dropped": [],
               "findings": [{"severity": "medium", "file": "src/a.js", "line": 10, "title": "x", "problem": ""}]}
        s = E.score_case(rev, exp)
        self.assertEqual((s["caught"], s["caught_any_severity"]), (False, True))
        s = E.score_case(dict(rev, findings=[dict(rev["findings"][0], severity="important")]), {"kind": "clean"})
        self.assertEqual(s["false_blocking"], 1)

    def test_a_review_cut_short_by_a_failed_call_is_an_error_not_a_miss(self):
        # 12-04: a 5-hour limit made 8 of 43 cases "done" reviews with 0 findings, scored as $0 misses
        from crucible import evalrun as E
        bug = {"kind": "bug", "file": "users/db.py", "lines": [3], "keywords": ["injection"]}
        limit = "model call failed (success): You've hit your individual spend limit · your 5-hour limit resets 7:30am"
        rev = {"status": "done", "cost_usd": 0.0, "findings": [], "dropped": [],
               "coverage": {"files": 1, "reviewed": 0, "missing": ["users/db.py"], "complete": False,
                            "chunks": [{"files": ["users/db.py"], "status": "failed", "reason": limit}]}}
        s = E.score_case(rev, bug)
        self.assertFalse(s["ok"])
        self.assertIn("users/db.py", s["error"])
        self.assertIn("spend limit", s["error"])
        self.assertEqual(E.summarize([dict(s, case="c", kind="bug", split="build")])["errors"], 1)
        self.assertFalse(E.score_case(rev, {"kind": "clean"})["ok"])    # nor a clean pass
        # a pass the budget refused or held for nits is a failed chunk too, but the budget is the setting: it scores
        from crucible import review as V
        from crucible.util import BUDGET_EXHAUSTED
        for why in (V.HELD_PASS_REASON, BUDGET_EXHAUSTED):
            held = dict(rev, coverage={"files": 2, "reviewed": 1, "missing": ["b.py"], "complete": False,
                                       "chunks": [{"files": ["users/db.py"], "status": "reviewed"},
                                                  {"files": ["b.py"], "status": "failed", "reason": why}]})
            self.assertTrue(E.score_case(held, bug)["ok"], why)
        cut = dict(rev, coverage={"files": 1, "reviewed": 1, "missing": [], "complete": True,
                                  "chunks": [{"files": ["users/db.py"], "status": "reviewed"}]})
        self.assertTrue(E.score_case(cut, bug)["ok"])
        sw = {"passes": 0, "of": 1, "failed": 1}
        self.assertFalse(E.score_case(dict(cut, nit_sweep=dict(sw, errors=[limit])), bug)["ok"])
        self.assertTrue(E.score_case(dict(cut, bug_sweep=dict(sw, errors=[BUDGET_EXHAUSTED])), bug)["ok"])
        self.assertFalse(E.score_case(dict(cut, nit_sweep=sw), bug)["ok"])      # stored before `errors`: no reason
        self.assertTrue(E.score_case(dict(cut, nit_sweep={"passes": 1, "of": 1, "failed": 0, "errors": []}), bug)["ok"])
        # a second-seat pass: `stopped` is the budget's, `failed` a call that failed
        s = E.score_case(dict(cut, seats={"passes": 1, "of": 2, "failed": 1, "stopped": 0, "errors": [limit]}), bug)
        self.assertFalse(s["ok"])
        self.assertIn("second seat failed 1 of 2", s["error"]); self.assertIn("spend limit", s["error"])
        s = E.score_case(dict(cut, seats={"passes": 1, "of": 2, "failed": 1, "stopped": 0}), bug)   # stored before `errors`
        self.assertIn("no reason recorded", s["error"])
        s = E.score_case(dict(cut, nit_sweep={"passes": 0, "of": 1, "failed": 1, "errors": [limit]}), bug)
        self.assertIn("nit_sweep failed 1 of 1", s["error"])
        self.assertTrue(E.score_case(dict(cut, seats={"passes": 1, "of": 2, "failed": 0, "stopped": 1}), bug)["ok"])
        # a finding the verifier never settled because of a limit; one it answered ("tiers") is a real outcome
        f = {"severity": "important", "file": "users/db.py", "line": 3, "title": "SQL injection", "problem": ""}
        held = dict(cut, findings=[dict(f, verification={"status": "unverified", "reason": limit})])
        self.assertFalse(E.score_case(held, bug)["ok"])
        other = dict(cut, findings=[dict(f, verification={"status": "unverified", "reason": "timed out after 1800 s"})])
        self.assertTrue(E.score_case(other, bug)["ok"])

    def test_nit_issues_count_verified_also_at_sites(self):
        from crucible import evalrun as E
        exp = {"kind": "nit", "issues": [{"name": n, "file": f"{n}.py", "lines": [5], "keywords": [".tmp"]}
                                         for n in ("a", "b", "c")]}
        nit = {"severity": "low", "file": "a.py", "line": 5, "title": "x", "problem": "", "also_at": ["b.py:5", "zzz"]}
        s = E.score_case({"status": "done", "findings": [], "dropped": [], "nits": [nit]}, exp)
        self.assertEqual(s["issues_found"], ["a", "b"])
        bug = {"kind": "bug", "file": "b.py", "lines": [5], "keywords": []}
        self.assertEqual(E.score_case({"status": "done", "findings": [], "dropped": [], "nits": [nit]}, bug)["nit_hits"], 1)
        # a blocking finding at the lockfile whose verified site is the manifest catches a bug labelled there
        lock = {"severity": "important", "file": "s/package-lock.json", "line": 9, "title": "x", "problem": "",
                "also_at": ["s/package.json:12"]}
        bug = {"kind": "bug", "file": "s/package.json", "lines": [12], "keywords": []}
        s = E.score_case({"status": "done", "findings": [lock], "dropped": []}, bug)
        self.assertEqual((s["caught"], s["caught_any_severity"], s["extra_blocking"]), (True, True, 0))
        s = E.score_case({"status": "done", "findings": [dict(lock, also_at=[])], "dropped": []}, bug)
        self.assertEqual((s["caught"], s["extra_blocking"]), (False, 1))

    def test_cases_are_well_formed(self):
        from crucible import evalrun as E
        cases = E.load_cases()
        self.assertGreaterEqual(len(cases), 16)
        for name, d, exp in cases:
            self.assertIn(exp["kind"], ("bug", "clean", "nit"), name)
            self.assertTrue(os.path.isdir(os.path.join(d, "base")) and os.path.isdir(os.path.join(d, "change")), name)
            self.assertIn(E.case_split(exp), E.SPLITS, name)
            if exp["kind"] == "bug":
                self.assertTrue(exp["file"] and exp["lines"] and exp["keywords"], name)
                self.assertTrue(os.path.exists(os.path.join(d, "change", exp["file"])), name)
            if exp["kind"] == "nit":
                self.assertTrue(exp.get("issues"), name)
                for i in exp["issues"]:
                    self.assertTrue(i["name"] and i["lines"] and i["keywords"], name)
                    self.assertTrue(os.path.exists(os.path.join(d, "change", i["file"])), name)
        held = [(n, e["kind"]) for n, d, e in E.load_cases(split="holdout")]
        self.assertIn(("py-fix-reintroduces-hang", "bug"), held)
        self.assertIn(("clean-py-bounded-shutdown", "clean"), held)
        self.assertEqual(len(E.load_cases(split="build")) + len(held), len(cases))

    def test_reintroduced_hang_case_scores_the_callee_not_a_neighbour(self):
        """gamescope #2516 round 2, as a held-out case: the credited finding must name the clear()/join that still
        waits without a bound, not just sit in pool.py."""
        from crucible import evalrun as E
        exp = {n: e for n, d, e in E.load_cases(["py-fix-reintroduces-hang"])}["py-fix-reintroduces-hang"]
        line = open(os.path.join(E.EVAL_DIR, "cases", "py-fix-reintroduces-hang", "change", exp["file"])) \
            .read().split("\n")[exp["lines"][0] - 1]
        self.assertEqual(line.strip(), "self.jobs.clear()")
        self.assertTrue(E.hits({"file": "workers/pool.py", "line": 25, "title": "shutdown can still hang",
                                "problem": "clear() closes each job with an unbounded join() before the deadline"}, exp))
        self.assertFalse(E.hits({"file": "workers/pool.py", "line": 7, "title": "magic number for the timeout",
                                 "problem": "5.0 should be configurable"}, exp))
        # a reviewer that follows the call and anchors on the join itself has found the same bug
        self.assertTrue(E.hits({"file": "workers/jobs.py", "line": 15, "title": "x", "problem": ""}, exp))
        self.assertTrue(E.hits({"file": "workers/jobs.py", "line": 40, "title": "close() joins without a timeout",
                                "problem": ""}, exp))
        self.assertFalse(E.hits({"file": "workers/jobs.py", "line": 25, "title": "pending() is O(n)", "problem": ""}, exp))
        self.assertEqual(open(os.path.join(E.EVAL_DIR, "cases", "py-fix-reintroduces-hang", "change", "workers",
                                           "jobs.py")).read().split("\n")[14].strip(), "self._thread.join()")

    def test_measured_slowdown_case_exercises_measured_note(self):
        """pathtracer iridescence review1 (DRG-282): a code-anchored finding that quotes the draft's samples/s row must
        get the measured note, so the case tests the verifier rule rather than the reviewer alone."""
        from crucible import evalrun as E, review as R
        name = "js-measured-slowdown"
        d, exp = {n: (d, e) for n, d, e in E.load_cases([name])}[name]
        src = open(os.path.join(d, "change", exp["file"])).read().split("\n")
        self.assertEqual([src[n - 1].strip() for n in exp["lines"]], ["${ ifFeature( 'FILM', /* wgsl */`"] * 2)
        draft = open(os.path.join(d, "draft.md")).read()
        self.assertEqual(draft.split("\n")[exp["also"][0]["lines"][0] - 1], "| megakernel, no film | 20.7 | 11.4 |")
        f = {"file": "src/kernel.js", "line": 17, "severity": "medium", "title": "Megakernel samples/s drop 45% with no film",
             "problem": "The draft measures 20.7 -> 11.4 samples/s when no material uses film."}
        self.assertTrue(E.hits(f, exp))
        self.assertIn("20.7 | 11.4", R.measured_note(f, ("PR_DRAFT.md", draft)))
        s = E.score_case({"status": "done", "findings": [f], "dropped": []}, exp)
        self.assertEqual((s["caught"], s["caught_any_severity"]), (False, True))   # medium: the non-blocking column
        self.assertFalse(E.hits({"file": "src/kernel.js", "line": 8, "title": "ifFeature closure is rebuilt per call",
                                 "problem": "hoist it"}, exp))
        # naming the unit or another regression is not naming the slowdown (self-review review102)
        self.assertFalse(E.hits({"file": "PR_DRAFT.md", "line": 7, "title": "Table has no wavefront-with-film row",
                                 "problem": "no samples/s or throughput for wavefront with film"}, exp))
        self.assertFalse(E.hits({"file": "src/kernel.js", "line": 25, "title": "film rendering regresses",
                                 "problem": "the mix weight is applied twice"}, exp))

    def test_split_filter_and_bad_split(self):
        from crucible import evalrun as E
        orig = E.EVAL_DIR
        E.EVAL_DIR = tempfile.mkdtemp(prefix="crucible-evalsplit-")
        try:
            for name, extra in (("a", {}), ("b", {"split": "holdout"}), ("c", {"split": "build"})):
                os.makedirs(os.path.join(E.EVAL_DIR, "cases", name))
                json.dump({"kind": "clean", **extra}, open(os.path.join(E.EVAL_DIR, "cases", name, "expected.json"), "w"))
            self.assertEqual([n for n, d, e in E.load_cases(split="build")], ["a", "c"])
            self.assertEqual([n for n, d, e in E.load_cases(split="holdout")], ["b"])
            self.assertEqual(len(E.load_cases()), 3)
            for bad in ("test", "", None, "Holdout"):   # only a missing key defaults; "" or null is a typo
                json.dump({"kind": "clean", "split": bad}, open(os.path.join(E.EVAL_DIR, "cases", "c", "expected.json"), "w"))
                with self.assertRaises(SystemExit, msg=repr(bad)) as cm:
                    E.load_cases()
                self.assertIn("split must be one of build, holdout", str(cm.exception))
        finally:
            shutil.rmtree(E.EVAL_DIR, ignore_errors=True)
            E.EVAL_DIR = orig

    def test_crashed_case_stays_in_its_split(self):
        """a held-out case whose run raises must show as an error on the held-out line, not vanish into build."""
        from crucible import evalrun as E
        orig, orig_run = E.EVAL_DIR, E.run_case
        E.EVAL_DIR = tempfile.mkdtemp(prefix="crucible-evalcrash-")
        try:
            for name, exp in (("h", {"kind": "bug", "split": "holdout", "file": "a", "lines": [1], "keywords": ["x"]}),
                              ("b", {"kind": "clean"})):
                os.makedirs(os.path.join(E.EVAL_DIR, "cases", name))
                json.dump(exp, open(os.path.join(E.EVAL_DIR, "cases", name, "expected.json"), "w"))

            def fake(name, d, exp, args, cache):
                if name == "h":
                    raise subprocess.TimeoutExpired("review", 3600)
                return {"case": name, "kind": "clean", "split": "build", "ok": True, "false_blocking": 0, "blocking": 0,
                        "kept": 0, "dropped": 0, "cost": 0}
            E.run_case = fake
            args = type("A", (), {"cases": None, "split": None, "cache": None, "review_model": None, "verify_model": None,
                                  "cheap_model": None, "no_tiers": False, "budget": 1, "jobs": 2, "no_write": True,
                                  "label": None})()
            out = []
            s = E.run_eval(args, log=out.append)
            self.assertEqual(s["by_split"]["holdout"]["errors"], 1)
            self.assertEqual(s["by_split"]["build"]["errors"], 0)
            self.assertIn("  holdout: recall n/a (no bug cases), false blocking n/a (no clean cases), 1 errored (not scored)", out)
            self.assertTrue(any(l.startswith("recall ") and l.endswith(" · 1 case(s) errored, not scored: re-run them "
                                                                   "with --cases") for l in out), out)
            # --no-write leaves RESULTS.md and history alone but keeps the per-case output in last-run.json
            self.assertFalse(os.path.exists(os.path.join(E.EVAL_DIR, "RESULTS.md")))
            self.assertFalse(os.path.exists(os.path.join(E.EVAL_DIR, "history.jsonl")))
            kept = json.load(open(os.path.join(E.EVAL_DIR, "last-run.json")))
            self.assertEqual(sorted(r["case"] for r in kept), ["b", "h"])
            # run_eval's own wiring: --cases and --split runs are partial (history only), a plain run writes RESULTS.md
            args.no_write = False
            for cases, split, subset in ((["b"], None, True), (None, "build", False)):
                args.cases, args.split = cases, split
                E.run_eval(args, log=out.append)
                self.assertFalse(os.path.exists(os.path.join(E.EVAL_DIR, "RESULTS.md")))
                row = json.loads(open(os.path.join(E.EVAL_DIR, "history.jsonl")).read().split("\n")[-2])
                self.assertEqual((row["settings"]["subset"], row["settings"]["split"]), (subset, split or "all"))
            args.cases, args.split = None, None
            E.run_eval(args, log=out.append)
            md = open(os.path.join(E.EVAL_DIR, "RESULTS.md")).read()
            self.assertIn("| 1, subset |", md)
            self.assertIn("| 1, build only |", md)
            self.assertIn("| 2 |", md)
        finally:
            shutil.rmtree(E.EVAL_DIR, ignore_errors=True)
            E.EVAL_DIR, E.run_case = orig, orig_run

    def test_holdout_recall_reported_apart_from_build(self):
        from crucible import evalrun as E
        res = [{"case": "b1", "kind": "bug", "split": "build", "ok": True, "caught": True, "caught_any_severity": True,
                "true_dropped": 0, "extra_blocking": 0},
               {"case": "b2", "kind": "bug", "split": "build", "ok": True, "caught": True, "caught_any_severity": True,
                "true_dropped": 0, "extra_blocking": 0},
               {"case": "h1", "kind": "bug", "split": "holdout", "ok": True, "caught": False,
                "caught_any_severity": True, "true_dropped": 1, "extra_blocking": 0},
               {"case": "hc", "kind": "clean", "split": "holdout", "ok": True, "false_blocking": 2}]
        s = E.summarize(res)
        self.assertEqual(s["recall"], 0.667)                    # the headline still pools every case
        self.assertEqual((s["by_split"]["build"]["recall"], s["by_split"]["build"]["false_blocking"]), (1.0, None))
        ho = s["by_split"]["holdout"]
        self.assertEqual((ho["recall"], ho["caught"], ho["bug_cases"], ho["false_blocking"]), (0.0, 0, 1, 2))
        self.assertEqual(E._fmt_split("holdout", ho), "holdout: recall 0.0 (0/1 bug cases), false blocking 2 on 1 clean cases")
        self.assertIn("recall n/a (no bug cases)", E._fmt_split("holdout", E.summarize(res[3:])["by_split"]["holdout"]))
        self.assertNotIn("holdout", E.summarize(res[:2])["by_split"])
        # rows written before splits existed have no by_split; RESULTS.md must still render them
        orig = E.EVAL_DIR
        E.EVAL_DIR = tempfile.mkdtemp(prefix="crucible-evalres-")
        try:
            old = {"at": "2026-11-06T01:25", "label": "old", "recall": 0.917, "recall_any_severity": 1.0,
                   "false_blocking": 0, "true_dropped": 3}
            open(os.path.join(E.EVAL_DIR, "history.jsonl"), "w").write(json.dumps(old) + "\n")
            E.write_results("new", {"cases": 4}, s, [dict(r, kept=1, dropped=0, blocking=1, cost=0) for r in res])
            md = open(os.path.join(E.EVAL_DIR, "RESULTS.md")).read()
            self.assertIn("  - holdout: recall 0.0 (0/1 bug cases), false blocking 2 on 1 clean cases", md)
            self.assertIn("| h1 | bug | holdout | caught (non-blocking) |", md)
            self.assertIn("| new | 4 | 1.0 (2/2) | 0.0 (0/1) |", md)
            self.assertIn("| old | ? | 0.917 | – |", md)
            # a partial run appends its row but leaves the full run's RESULTS.md alone
            E.write_results("ho", {"cases": 2, "split": "holdout"}, E.summarize(res[2:]), res[2:], partial=True)
            self.assertEqual(open(os.path.join(E.EVAL_DIR, "RESULTS.md")).read(), md)
            E.write_results("full2", {"cases": 4}, s, [dict(r, kept=1, dropped=0, blocking=1, cost=0) for r in res])
            md = open(os.path.join(E.EVAL_DIR, "RESULTS.md")).read()
            self.assertIn("| ho | 2, holdout only | – | 0.0 (0/1) |", md)
        finally:
            shutil.rmtree(E.EVAL_DIR, ignore_errors=True)
            E.EVAL_DIR = orig


class TestMapLine(unittest.TestCase):
    def test_insert_delete_and_replace_hunks(self):
        self.assertEqual(D.map_line([(20, 0, 21, 2)], 20), 20)   # insertion after line 20 leaves line 20 alone
        self.assertEqual(D.map_line([(20, 0, 21, 2)], 21), 23)
        self.assertEqual(D.map_line([(6, 2, 5, 0)], 10), 8)      # deleting lines 6-7 moves later lines up by 2
        self.assertIsNone(D.map_line([(6, 2, 5, 0)], 6))
        self.assertEqual(D.map_line([(6, 1, 6, 3)], 9), 11)      # 1 line replaced by 3
        self.assertEqual(D.map_line([(6, 1, 6, 3)], 5), 5)


class TestSelfReviewFixes(unittest.TestCase):
    def test_issue_and_required_line_patterns_agree(self):
        for line in ("Closes #12", "Related issue: #34697", "Related to #5", "Refs #9", "Issue: #3", "**Fixes** #4",
                     "Resolves https://github.com/o/r/issues/8"):
            self.assertTrue(S.REQUIRED_LINE_RX.match(line), line)
            self.assertIsNotNone(R.linked_issue(line), line)

    def test_linked_issues_order_and_dedupe(self):
        self.assertEqual(R.linked_issues("Refs #2693. Closes #2823. Fixes #2823."), [2693, 2823])


class TestResolveIssue(unittest.TestCase):
    def test_skips_prs_and_trusts_unknown(self):
        orig = (R.gh_json, R.upstream_slug)
        data = {2693: {"pull_request": {}}, 2823: {"state": "open"}}
        R.gh_json = lambda path: data.get(int(path.rsplit("/", 1)[1]))
        R.upstream_slug = lambda repo: "o/r"
        try:
            self.assertEqual(R.resolve_issue(".", [2693, 2823]), (2823, [2693]))
            self.assertEqual(R.resolve_issue(".", [2693]), (None, [2693]))
            self.assertEqual(R.resolve_issue(".", [999]), (999, []))      # gh can't tell: trust the link
            R.upstream_slug = lambda repo: None
            self.assertEqual(R.resolve_issue(".", [2693]), (2693, []))    # no GitHub remote: first link
        finally:
            R.gh_json, R.upstream_slug = orig

    def test_bare_issue_url_line_survives_polish(self):
        body, restored = S.keep_required_lines("Fix x.\n\nhttps://github.com/o/r/issues/8", "Fix x, tidier.")
        self.assertEqual(restored, ["https://github.com/o/r/issues/8"])

    def test_recheck_prompt_differs_from_first_verification(self):
        f = {"title": "t", "file": "a.js", "line": 1, "severity": "low", "wrong_if": "w"}
        self.assertNotEqual(V.verify_prompt(f, "code"), V.verify_prompt(f, "code", "files changed since: b.js"))


class TestQuotedDiffPaths(unittest.TestCase):
    """git C-quotes non-ASCII names and tab-terminates names with spaces; parse must return the real path."""
    def test_real_git_diff_paths(self):
        d = make_repo({"café.py": "a\n", "a b.py": "a\n", 'q"t.py': "a\n", "keep.png": "x"},
                      {"café.py": "b\n", "a b.py": "b\n", 'q"t.py': "b\n", "新.py": "n\n", "keep.png": None,
                       "d e.png": "\x00\x01"})
        out = subprocess.run(["git", "-c", "core.quotepath=true", "diff", "main", "fix"], cwd=d,
                             capture_output=True, text=True).stdout
        files = {f["path"]: f for f in D.parse(out)}
        self.assertEqual(set(files), {"café.py", "a b.py", 'q"t.py', "新.py", "keep.png", "d e.png"})
        self.assertEqual(files["café.py"]["old_path"], "café.py")
        self.assertEqual(files["a b.py"]["old_path"], "a b.py")
        self.assertTrue(files["新.py"]["added"])
        self.assertTrue(files["keep.png"]["deleted"])
        self.assertEqual(files["café.py"]["hunks"][0]["lines"][-1][:2], ("+", "b"))

    def test_binary_names_with_and_and_deleted_binaries(self):
        """self-review de472ed (verifier side finding): ' and ' inside a binary name split the path wrongly."""
        d = make_repo({"p and q.png": "\x00a", "gone.bin": "\x00z"},
                      {"p and q.png": "\x00b", "gone.bin": None, "p and b/q.png": "\x00n"})
        files = {f["path"]: f for f in D.parse(sh(d, "git", "diff", "main", "fix"))}
        self.assertEqual(set(files), {"p and q.png", "gone.bin", "p and b/q.png"})
        self.assertTrue(files["gone.bin"]["deleted"] and files["gone.bin"]["binary"])
        self.assertTrue(files["p and b/q.png"]["added"] and not files["p and q.png"]["added"])

    def test_quoted_header_fallback_and_binary_line(self):
        self.assertEqual(D.parse('diff --git "a/caf\\303\\251 x" "b/caf\\303\\251 x"\nold mode 100644\nnew mode 100755')[0]["path"],
                         "café x")
        self.assertEqual(D.parse('diff --git "a/x\\303\\251.png" "b/x\\303\\251.png"\n'
                                 'Binary files /dev/null and "b/x\\303\\251.png" differ')[0]["path"], "xé.png")
        self.assertEqual(D._git_path('"b/t\\tab\\\\x"', "b/"), "t\tab\\x")


class TestRequiredLineReworded(unittest.TestCase):
    """DRG-79 (bvh-947, 2026-11-10): the rewrite turned "Fixes #947" into "Fix #947" and the restore added a second line."""
    def test_reworded_link_line_is_replaced_not_duplicated(self):
        body, restored = S.keep_required_lines("Fixes #947\n\nWorker errors now reject.",
                                               "Worker errors now reject the promise.\n\nFix #947")
        self.assertEqual(restored, ["Fixes #947"])
        self.assertEqual(body, "Worker errors now reject the promise.\n\nFixes #947")

    def test_reworded_bold_and_url_forms(self):
        body, _ = S.keep_required_lines("Text.\n\nCloses #5", "Better text.\n\n**Resolves:** #5.")
        self.assertEqual(body.count("#5"), 1)
        self.assertTrue(body.endswith("Closes #5"))
        body, _ = S.keep_required_lines("Text.\n\nhttps://github.com/o/r/issues/8",
                                        "Better.\n\n- Part of [#8](https://github.com/o/r/issues/8)")
        self.assertEqual(body, "Better.\n\nhttps://github.com/o/r/issues/8")

    def test_sentence_mentioning_the_issue_keeps_its_text(self):
        body, restored = S.keep_required_lines("Fixes #947\n\nx", "This fixes #947 by rejecting worker errors.")
        self.assertEqual(restored, ["Fixes #947"])
        self.assertIn("by rejecting worker errors", body)
        self.assertTrue(body.startswith("Fixes #947\n\n"))

    def test_negations_and_contrasts_are_not_link_lines(self):
        """self-review de472ed: a short line that says something else about the issue must survive."""
        for line in ["Unrelated to #947", "Does not fix #947.", "Not fixing #947", "Reverts #947", "Follow-up to #947",
                     "Duplicate of #947", "Fixes: #12, #13 is separate"]:
            self.assertFalse(S._is_link_line(line), line)
        for line in ["Fix #947", "**Resolves:** #947.", "- Part of [#8](https://github.com/o/r/issues/8)",
                     "Closes #1 and #2", "#947", "Related to: #5", "See also https://github.com/o/r/issues/8"]:
            self.assertTrue(S._is_link_line(line), line)
        body, _ = S.keep_required_lines("Related to #947\n\nbody", "Body text.\n\nDoes not fix #947.")
        self.assertIn("Does not fix #947.", body)
        self.assertTrue(body.startswith("Related to #947\n\n"))  # it was first in the original

    def test_this_repos_url_and_hash_form_are_the_same_issue(self):
        """self-review 3a4ab90: "Closes <url of #12>" reworded to "Closes #12" must not come back as a second line."""
        body, _ = S.keep_required_lines("Closes https://github.com/o/r/issues/12\n\nBody.", "Body, better.\n\nCloses #12",
                                        slug="O/r")
        self.assertEqual(body, "Body, better.\n\nCloses https://github.com/o/r/issues/12")

    def test_link_line_match_is_linear(self):
        import time
        t = time.time()
        for line in ["Fix https://x" + "#1" * 5000 + " !", "Fix " + "#1 " * 5000 + "x", "Fix [" + "a" * 5000]:
            self.assertFalse(S._is_link_line(line))
        self.assertLess(time.time() - t, 1.0)

    def test_another_repos_issue_with_the_same_number_is_kept(self):
        body, _ = S.keep_required_lines("Closes #12\n\nBody.\n\nSee also https://github.com/other/repo/issues/12",
                                        "Body, polished.\n\nSee also https://github.com/other/repo/issues/12")
        self.assertIn("other/repo/issues/12", body)
        self.assertTrue(body.startswith("Closes #12\n\n"))

    def test_other_issue_and_verbatim_lines_untouched(self):
        body, _ = S.keep_required_lines("Closes #1\nFixes #2\n\nx", "Closes #1\n\nFix #3\n\ny")
        self.assertIn("Fix #3", body)
        self.assertEqual(body.count("Closes #1"), 1)
        self.assertTrue(body.endswith("Fixes #2"))


class TestRequiredLinesNegative(unittest.TestCase):
    def test_prose_mentioning_an_issue_is_not_required(self):
        self.assertEqual(S.keep_required_lines("As discussed in https://github.com/o/r/issues/8 we fix x.", "We fix x.")[1], [])
        self.assertEqual(S.keep_required_lines("This overlaps #12.", "Overlap noted.")[1], [])


class TestUnclaimedPR(unittest.TestCase):
    def test_linked_pr_only_warns(self):
        orig = (R.gh_json, R.upstream_slug)
        R.gh_json = lambda path: {"pull_request": {"url": "x"}, "state": "open"}
        R.upstream_slug = lambda repo: "o/r"
        try:
            it = R.unclaimed(".", 5, "me")
            self.assertEqual(it["status"], "warn")
            self.assertIn("pull request", it["evidence"])
        finally:
            R.gh_json, R.upstream_slug = orig


class TestClaimOwner(unittest.TestCase):
    """The claim checks skipped a hard-coded maintainer handle, so for anyone else their own assignment on the issue
    failed "issue still unclaimed". They now skip the person running crucible."""

    def test_own_assignment_passes_and_someone_elses_fails(self):
        issue = {"state": "open", "assignees": [{"login": "alice"}]}
        orig = (R.gh_json, R.upstream_slug, os.environ.pop("CRUCIBLE_GH_USER", None))
        R.gh_json = lambda path, check=False: {"login": "alice"} if path == "user" else [] if "timeline" in path else issue
        R.upstream_slug = lambda repo: "o/r"
        try:
            self.assertEqual(R.current_login(), "alice")
            self.assertEqual(R.unclaimed(".", 5, R.current_login())["status"], "pass")
            os.environ["CRUCIBLE_GH_USER"] = "bob"                 # the override wins over gh
            self.assertEqual(R.current_login(), "bob")
            it = R.unclaimed(".", 5, R.current_login())
            self.assertEqual(it["status"], "fail")
            self.assertIn("assigned to ['alice']", it["evidence"])
            os.environ.pop("CRUCIBLE_GH_USER")
            R.gh_json = lambda path, check=False: None             # gh not logged in: nobody is skipped
            self.assertIsNone(R.current_login())
        finally:
            R.gh_json, R.upstream_slug = orig[0], orig[1]
            if orig[2] is not None:
                os.environ["CRUCIBLE_GH_USER"] = orig[2]
            else:
                os.environ.pop("CRUCIBLE_GH_USER", None)

    def test_login_case_and_unknown_login_hint(self):
        issue = {"state": "open", "assignees": [{"login": "alice"}]}
        orig = (R.gh_json, R.upstream_slug)
        R.gh_json = lambda path, check=False: [] if "timeline" in path else issue
        R.upstream_slug = lambda repo: "o/r"
        try:
            self.assertEqual(R.unclaimed(".", 5, "Alice")["status"], "pass")      # logins are case-insensitive
            it = R.unclaimed(".", 5, None)                                       # nobody known: say how to fix it
            self.assertEqual(it["status"], "fail")
            self.assertIn("CRUCIBLE_GH_USER", it["evidence"])
            self.assertNotIn("CRUCIBLE_GH_USER", R.unclaimed(".", 5, "bob")["evidence"])
        finally:
            R.gh_json, R.upstream_slug = orig

    def test_gh_not_installed_is_a_failed_call(self):
        # a stranger without gh: the review used to end in "FileNotFoundError: gh" (self-review, dropped as pre-existing)
        from unittest import mock

        for exc in (FileNotFoundError("gh"), subprocess.TimeoutExpired(["gh"], 120)):
            def no_gh(*a, **k):
                raise exc
            with mock.patch.object(U.subprocess, "run", no_gh):
                self.assertIsNone(U.gh_json("user"))
                with self.assertRaises(U.Failed):
                    U.gh_json("user", check=True)

    def test_missing_gh_is_an_unknown_login(self):
        from unittest import mock
        env = os.environ.pop("CRUCIBLE_GH_USER", None)

        def no_gh(*a, **k):
            raise FileNotFoundError("gh")
        try:
            with mock.patch.object(U.subprocess, "run", no_gh):
                self.assertIsNone(R.current_login())
        finally:
            if env is not None:
                os.environ["CRUCIBLE_GH_USER"] = env

    def _moved_base_fixture(self):
        """An upstream repo, a clone whose branch `fix` changes a.py off upstream/main, and a helper that lands a
        commit on upstream's main AFTER the clone's last fetch (so origin/main in the clone is stale)."""
        up = make_repo({"a.py": "x = 1\n", "b.py": "y = 1\n"})
        clone = tempfile.mkdtemp(prefix="crucible-clone-")
        subprocess.run(["git", "clone", "-q", up, clone], check=True)
        sh(clone, "git", "config", "user.email", "t@t"); sh(clone, "git", "config", "user.name", "t")
        sh(clone, "git", "checkout", "-qb", "fix")
        open(os.path.join(clone, "a.py"), "w").write("x = 2\n")
        sh(clone, "git", "commit", "-qam", "fix")
        base = sh(clone, "git", "merge-base", "origin/main", "HEAD")

        def land(path, text):
            open(os.path.join(up, path), "w").write(text)
            sh(up, "git", "commit", "-qam", f"upstream edits {path}")
            return sh(up, "git", "rev-parse", "HEAD")
        return up, clone, base, land

    def test_base_moved_fires_when_upstream_changed_a_touched_file_after_the_fetch(self):
        up, clone, base, land = self._moved_base_fixture()
        before = sh(clone, "git", "rev-parse", "origin/main")
        tip = land("a.py", "x = 3\n")
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("a.py", r["evidence"]); self.assertIn(tip[:10], r["evidence"]); self.assertIn("1 commit", r["evidence"])
        # the fetch is by URL: the clone's tracking ref and FETCH_HEAD are untouched
        self.assertEqual(sh(clone, "git", "rev-parse", "origin/main"), before)
        self.assertFalse(os.path.exists(os.path.join(clone, ".git", "FETCH_HEAD")))

    def test_base_moved_passes_when_unchanged_or_moved_elsewhere(self):
        up, clone, base, land = self._moved_base_fixture()
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "pass", r); self.assertIn("still at the merge-base", r["evidence"])
        land("b.py", "y = 2\n")                                  # moved, but not in a file the change touches
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "pass", r); self.assertIn("none in the files", r["evidence"])

    def test_base_moved_marks_merged_commit_replay(self):
        # 11-12 pyinfra: the head's commit is already on upstream (same patch, new SHA), so it's a replay, not "moved"
        up, clone, base, land = self._moved_base_fixture()
        land("a.py", "x = 2\n")                                  # upstream merges the same change
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "na", r); self.assertIn("replay", r["evidence"])
        open(os.path.join(clone, "b.py"), "w").write("y = 9\n")  # one commit not upstream: back to the overlap check
        sh(clone, "git", "commit", "-qam", "more")
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "warn", r); self.assertIn("a.py", r["evidence"])

    def test_base_moved_rewritten_unreachable_and_local_bases(self):
        up, clone, base, land = self._moved_base_fixture()
        sh(up, "git", "commit", "-q", "--amend", "-m", "rewritten")       # force-pushed base: merge-base gone from it
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "warn", r); self.assertIn("rewritten", r["evidence"])
        self.assertEqual(R.base_moved(clone, "main", base)["status"], "na")      # local ref / SHA: na
        self.assertEqual(R.base_moved(clone, None, base)["status"], "na")
        r = R.base_moved(clone, "origin/gone", base)
        self.assertEqual(r["status"], "warn", r); self.assertIn("no branch", r["evidence"])
        sh(clone, "git", "remote", "set-url", "origin", os.path.join(up, "missing"))
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "warn", r); self.assertIn("could not reach", r["evidence"])

    def test_base_moved_meets_renamed_and_quoted_paths(self):
        # self-review CR-8dec074c: upstream edits the old name of a file the change renamed, and a non-ASCII name
        # (C-quoted by `git diff --name-only` without -z); both used to read as "none in the files"
        up = make_repo({"old.py": "x = 1\n", "café.py": "c = 1\n", "b.py": "y = 1\n"})
        clone = tempfile.mkdtemp(prefix="crucible-clone-")
        subprocess.run(["git", "clone", "-q", up, clone], check=True)
        sh(clone, "git", "config", "user.email", "t@t"); sh(clone, "git", "config", "user.name", "t")
        sh(clone, "git", "checkout", "-qb", "fix")
        sh(clone, "git", "mv", "old.py", "new.py")
        open(os.path.join(clone, "café.py"), "w").write("c = 2\n")
        sh(clone, "git", "commit", "-qam", "rename + edit")
        base = sh(clone, "git", "merge-base", "origin/main", "HEAD")
        for path, text in (("old.py", "x = 3\n"), ("café.py", "c = 3\n")):
            open(os.path.join(up, path), "w").write(text)
        sh(up, "git", "commit", "-qam", "upstream edits")
        r = R.base_moved(clone, "origin/main", base)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("old.py", r["evidence"]); self.assertIn("café.py", r["evidence"]); self.assertIn("2 of them", r["evidence"])

    def test_base_moved_slashed_branch_and_unfetchable_tip(self):
        up, clone, base, land = self._moved_base_fixture()
        sh(up, "git", "branch", "feature/x", "main"); sh(clone, "git", "fetch", "-q", "origin")
        self.assertEqual(R.base_moved(clone, "origin/feature/x", base)["status"], "pass")
        # self-review CR-bc4e60e6: ls-remote sees a tip the fetch can't bring (a push between the two calls, a drop)
        orig = R._remote_git
        R._remote_git = lambda repo, *a: ("f" * 40 + "\trefs/heads/main") if a[0] == "ls-remote" else None
        try:
            r = R.base_moved(clone, "origin/main", base)
        finally:
            R._remote_git = orig
        self.assertEqual(r["status"], "warn", r); self.assertIn("couldn't be fetched", r["evidence"])

    def test_remote_git_runs_without_a_controlling_terminal(self):
        # self-review CR-3f1c7fbd: ssh prompts on /dev/tty despite GIT_TERMINAL_PROMPT=0; a new session has no tty
        seen = {}
        orig = R.subprocess.run
        R.subprocess.run = lambda *a, **k: seen.update(k) or subprocess.CompletedProcess(a, 0, "", "")
        try:
            R._remote_git(".", "ls-remote", "origin")
        finally:
            R.subprocess.run = orig
        self.assertTrue(seen.get("start_new_session")); self.assertEqual(seen["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_evaluate_runs_base_moved_with_the_base_ref_unless_offline(self):
        up, clone, base, land = self._moved_base_fixture()
        land("a.py", "x = 3\n")
        files = [{"path": "a.py", "hunks": []}]
        orig = (R.unclaimed, R.overlapping_prs, R.resolve_issue)
        R.unclaimed = lambda repo, issue, me=None: R._item("issue still unclaimed", "pass", "")
        R.overlapping_prs = lambda repo, files, me=None: R._item("no open PR changes the same lines", "pass", "")
        R.resolve_issue = lambda repo, numbers: (None, [])
        try:
            item = lambda res: next(i for i in res["items"] if i["item"].startswith("base branch"))
            self.assertEqual(item(R.evaluate(clone, "o__r", base, files, me="t", base_ref="origin/main"))["status"], "warn")
            self.assertEqual(item(R.evaluate(clone, "o__r", base, files, offline=True, base_ref="origin/main"))["status"], "na")
        finally:
            R.unclaimed, R.overlapping_prs, R.resolve_issue = orig

    def test_evaluate_passes_the_login_to_both_claim_checks(self):
        # self-review CR-a8ea6b56: the wiring from evaluate() to the two checks had no test
        seen, env = {}, os.environ.pop("CRUCIBLE_GH_USER", None)
        orig = (R.gh_json, R.upstream_slug, R.unclaimed, R.overlapping_prs, R.resolve_issue)
        R.gh_json = lambda path, check=False: {"login": "alice"} if path == "user" else None

        def stub(key, name):
            def check(repo, arg, me=None):
                seen[key] = me
                return R._item(name, "pass", "")
            return check
        R.unclaimed = stub("unclaimed", "issue still unclaimed")
        R.overlapping_prs = stub("overlap", "no open PR changes the same lines")
        R.resolve_issue = lambda repo, numbers: (None, [])
        try:
            with tempfile.TemporaryDirectory() as d:
                subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
                subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                                "--allow-empty", "-m", "base"], check=True)
                R.upstream_slug = lambda repo: "o/r"
                R.evaluate(d, "o__r", "main", [])
                self.assertEqual(seen, {"unclaimed": "alice", "overlap": "alice"})
                seen.clear()
                R.upstream_slug = lambda repo: None               # no GitHub remote: no login lookup at all
                R.gh_json = lambda path, check=False: self.fail(f"unexpected gh call {path}")
                R.evaluate(d, "o__r", "main", [])
                self.assertEqual(seen, {"unclaimed": None, "overlap": None})
        finally:
            R.gh_json, R.upstream_slug, R.unclaimed, R.overlapping_prs, R.resolve_issue = orig
            if env is not None:
                os.environ["CRUCIBLE_GH_USER"] = env

    def test_offline_makes_no_login_call(self):
        calls = []
        orig = R.gh_json
        R.gh_json = lambda path, check=False: calls.append(path)
        try:
            with tempfile.TemporaryDirectory() as d:
                subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
                subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                                "--allow-empty", "-m", "base"], check=True)
                R.evaluate(d, "o__r", "main", [], offline=True)
            self.assertEqual(calls, [])
        finally:
            R.gh_json = orig


class TestOverlappingPRs(unittest.TestCase):
    """Real-use bug k: the competing-PR check only looked at PRs that reference the linked issue, so it missed
    Heroic #5776, which fixes a neighbouring issue in the same comparators."""

    @staticmethod
    def our_diff(changed_at=380):
        """A real --unified=5 diff, as review.py makes it: base lines changed_at..changed_at+1 replaced, a new file,
        and a lockfile. The hunk header spans 5 context lines each side; only the 2 changed lines may count."""
        base = [f"l{i}\n" for i in range(1, 501)]
        new = base[:changed_at - 1] + ["x\n", "y\n", "z\n"] + base[changed_at + 1:]
        d = make_repo({"src/Library.tsx": "".join(base), "pnpm-lock.yaml": "a\n"},
                      {"src/Library.tsx": "".join(new), "pnpm-lock.yaml": "b\n", "src/new_helper.ts": "export {}\n"})
        return D.parse(U.git(d, "diff", "--unified=5", "main..HEAD"))

    def setUp(self):
        self.OURS = self.our_diff()
        self.assertEqual(sorted(f["path"] for f in self.OURS), ["pnpm-lock.yaml", "src/Library.tsx", "src/new_helper.ts"])

    def stub(self, pages, patches):
        calls = []

        def gh(*args):
            calls.append(args)
            if args[0] == "graphql":
                after = next((a.split("=", 1)[1] for a in args if a.startswith("after=")), None)
                return pages.get(after)
            n = int(args[0].split("/pulls/")[1].split("/")[0])
            return patches.get(n)
        orig = (R.gh_json, R.upstream_slug)
        R.gh_json, R.upstream_slug = gh, (lambda repo: "o/r")
        self.addCleanup(lambda: setattr(R, "gh_json", orig[0]) or setattr(R, "upstream_slug", orig[1]))
        return calls

    @staticmethod
    def page(nodes, total, cursor=None):
        return {"data": {"repository": {"pullRequests": {
            "totalCount": total, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor},
            "nodes": [{"number": n, "url": f"u/{n}", "isDraft": False, "author": {"login": who, "__typename": typ},
                       "files": {"nodes": [{"path": p} for p in paths]}} for n, who, typ, paths in nodes]}}}}

    def test_focused_line_overlap_ranks_first_and_noise_is_filtered(self):
        giant = ["src/Library.tsx"] + [f"src/f{i}.ts" for i in range(60)]
        self.stub({None: self.page([(6045, "a", "User", giant),
                                    (7001, "dependabot", "Bot", ["src/Library.tsx"]),
                                    (7002, "me", "User", ["src/Library.tsx"]),
                                    (7003, "b", "User", ["src/Library.tsx", "x.ts"]),     # same file, far away
                                    (7004, "c", "User", ["pnpm-lock.yaml"])], 105, "c1"),
                   "c1": self.page([(5776, "d", "User", ["src/Library.tsx", "src/Console.tsx"])], 105)},
                  {6045: [{"filename": "src/Library.tsx", "patch": "@@ -378,6 +378,6 @@ x"}],
                   7003: [{"filename": "src/Library.tsx", "patch": "@@ -10,7 +10,8 @@ y\n@@ -900,6 +901,6 @@"}],
                   5776: [{"filename": "src/Library.tsx", "patch": "@@ -375,11 +375,12 @@ sort"}]})
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(it["status"], "warn")
        ev = it["evidence"]
        self.assertTrue(ev.startswith("#5776 by d (1 of its 2 files)"), ev)   # the focused PR leads
        self.assertIn("#6045", ev)
        self.assertLess(ev.index("#5776"), ev.index("#6045"))
        for skipped in ("#7001", "#7002", "#7004"):                          # bot, our own PR, lockfile only
            self.assertNotIn(skipped, ev)
        self.assertIn("1 touch the same files elsewhere (#7003)", ev)
        self.assertIn("checked 6 of 105 open PRs", ev)

    def test_margin_is_their_3_context_lines_not_our_unified_5(self):
        # we change base 380-381; a PR hunk covering 371-376 is 4 lines away. Our --unified=5 header (375-386)
        # would have met it; only our changed lines may count.
        self.stub({None: self.page([(7006, "f", "User", ["src/Library.tsx"])], 1)},
                  {7006: [{"filename": "src/Library.tsx", "patch": "@@ -371,6 +371,6 @@"}]})
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
        self.stub({None: self.page([(7006, "f", "User", ["src/Library.tsx"])], 1)},
                  {7006: [{"filename": "src/Library.tsx", "patch": "@@ -372,9 +372,9 @@"}]})   # 372-380
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "warn")

    def test_pure_insertion_anchors_on_the_next_base_line(self):
        hunk = D.parse("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -12,0 +13,2 @@\n+a\n+b\n")[0]["hunks"]
        self.assertEqual(R._changed_old_lines(hunk), {13})

    def test_patchless_shared_file_is_not_compared_not_distant(self):
        self.stub({None: self.page([(7007, "g", "User", ["src/Library.tsx"])], 1)},
                  {7007: [{"filename": "src/Library.tsx"}]})                    # too large: GitHub sends no patch
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(it["status"], "warn")
        self.assertIn("1 couldn't be compared, no readable patch (#7007)", it["evidence"])
        self.assertNotIn("elsewhere", it["evidence"])
        self.stub({None: self.page([(7008, "h", "User", ["src/Library.tsx"])], 1)},
                  {7008: [{"filename": "other.ts", "patch": "@@ -1,3 +1,3 @@"}]})   # path past the REST page
        self.assertIn("couldn't be compared", R.overlapping_prs(".", self.OURS, "me")["evidence"])
        self.stub({None: self.page([(7009, "i", "User", ["src/Library.tsx"])], 1)},
                  {7009: [{"filename": "src/Library.tsx", "status": "renamed", "changes": 0}]})  # pure rename
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
        self.stub({None: self.page([(7010, "j", "User", ["src/Library.tsx"])], 1)},
                  {7010: [{"filename": "src/Library.tsx", "status": "modified", "changes": 0}]})  # binary looks so
        self.assertIn("couldn't be compared", R.overlapping_prs(".", self.OURS, "me")["evidence"])

    def test_candidates_past_the_cap_are_reported_not_compared(self):
        n = R.OVERLAP_CANDIDATES + 3
        far = {k: [{"filename": "src/Library.tsx", "patch": "@@ -10,6 +10,6 @@"}] for k in range(1, n + 1)}
        calls = self.stub({None: self.page([(k, "u", "User", ["src/Library.tsx"]) for k in range(1, n + 1)], n)}, far)
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(it["status"], "warn")                              # 3 PRs were never compared
        self.assertIn(f"{R.OVERLAP_CANDIDATES} touch the same files elsewhere", it["evidence"])
        self.assertIn(f"3 more share a file but weren't compared line by line (#{n - 2}, #{n - 1}, #{n})", it["evidence"])
        self.assertEqual(sum(1 for c in calls if c[0] != "graphql"), R.OVERLAP_CANDIDATES)

    def test_graphql_variables_are_sent_as_strings(self):
        calls = self.stub({None: self.page([], 0)}, {})
        R.open_prs("2048/true")
        args = calls[0]
        self.assertIn("owner=2048", args)
        self.assertEqual(args[args.index("owner=2048") - 1], "-f")
        self.assertEqual(args[args.index("name=true") - 1], "-f")

    def test_pass_when_only_distant_hunks_and_new_file_collision_counts(self):
        self.stub({None: self.page([(7003, "b", "User", ["src/Library.tsx"])], 1)},
                  {7003: [{"filename": "src/Library.tsx", "patch": "@@ -900,6 +901,6 @@"}]})
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
        self.stub({None: self.page([(7005, "e", "User", ["src/new_helper.ts"])], 1)},
                  {7005: [{"filename": "src/new_helper.ts", "patch": "@@ -0,0 +1,40 @@"}]})
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(it["status"], "warn")
        self.assertIn("#7005", it["evidence"])

    def test_own_pr_is_skipped_case_insensitively_and_unknown_login_says_so(self):
        # self-review CR-85a28de2: the unknown-login hint was only on the unclaimed check
        self.stub({None: self.page([(7005, "Alice", "User", ["src/new_helper.ts"])], 1)},
                  {7005: [{"filename": "src/new_helper.ts", "patch": "@@ -0,0 +1,40 @@"}]})
        self.assertEqual(R.overlapping_prs(".", self.OURS, "alice")["status"], "pass")
        it = R.overlapping_prs(".", self.OURS, None)
        self.assertEqual(it["status"], "warn")
        self.assertIn("CRUCIBLE_GH_USER", it["evidence"])
        self.assertNotIn("CRUCIBLE_GH_USER", R.overlapping_prs(".", self.OURS, "bob")["evidence"])

    def test_unreadable_api_warns_and_pages_are_capped(self):
        calls = self.stub({}, {})
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual((it["status"], it["evidence"]), ("warn", "could not list open PRs on o/r"))
        self.assertEqual(len(calls), 2)                                     # one retry, then give up
        calls = self.stub({None: self.page([], 999, "c1"), "c1": self.page([], 999, "c2"),
                           "c2": self.page([], 999, "c3"), "c3": self.page([], 999, "c4")}, {})
        prs, total = R.open_prs("o/r")
        self.assertEqual((prs, total, len(calls)), ([], 999, R.OPEN_PR_PAGES))
        calls = self.stub({None: self.page([(7003, "b", "User", ["src/Library.tsx"])], 1)}, {})  # files call fails
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(it["status"], "warn")
        # An API failure (gamescope, 2026-11-06: REST quota out) is not a fact about the PR's patch
        self.assertIn("1 couldn't be fetched, the GitHub API call failed", it["evidence"])
        self.assertNotIn("no readable patch", it["evidence"])

    def test_patches_are_cached_by_head_sha(self):
        """Review rounds on a busy repo (gamescope: 151 open PRs, 70 sharing a file) used to refetch the same 20
        patches over REST every round. A PR's diff is fixed by its head SHA, so only a moved head is refetched."""
        def page(heads):
            pg = self.page([(n, "u", "User", ["src/Library.tsx"]) for n in sorted(heads)], len(heads))
            for node in pg["data"]["repository"]["pullRequests"]["nodes"]:
                node["headRefOid"] = heads[node["number"]]
            return pg
        near = [{"filename": "src/Library.tsx", "patch": "@@ -378,6 +378,6 @@"}]
        far = [{"filename": "src/Library.tsx", "patch": "@@ -10,6 +10,6 @@"}]
        rest = lambda calls: sorted(int(c[0].split("/pulls/")[1].split("/")[0]) for c in calls if c[0] != "graphql")
        calls = self.stub({None: page({8001: "a1", 8002: "b1"})}, {8001: far, 8002: far})
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
        self.assertEqual(rest(calls), [8001, 8002])
        calls = self.stub({None: page({8001: "a1", 8002: "b1"})}, {8001: near, 8002: near})  # same heads
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")   # cached hunks, not refetched
        self.assertEqual(rest(calls), [])
        calls = self.stub({None: page({8001: "a1", 8002: "b2"})}, {8001: near, 8002: near})  # 8002 pushed again
        it = R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(rest(calls), [8002])
        self.assertTrue(it["evidence"].startswith("#8002 by u"), it["evidence"])
        # A failed fetch is never cached: the next round asks again
        calls = self.stub({None: page({8003: "c1"})}, {})
        self.assertIn("couldn't be fetched", R.overlapping_prs(".", self.OURS, "me")["evidence"])
        calls = self.stub({None: page({8003: "c1"})}, {8003: far})
        self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
        self.assertEqual(rest(calls), [8003])
        # The cache is per repository
        calls = self.stub({None: page({8001: "a1"})}, {8001: far})
        orig = R.upstream_slug
        R.upstream_slug = lambda repo: "other/r"
        try:
            R.overlapping_prs(".", self.OURS, "me")
        finally:
            R.upstream_slug = orig
        self.assertEqual(rest(calls), [8001])

    def test_hunk_cache_expires_and_tolerates_bad_or_unwritable_files(self):
        far = [{"filename": "src/Library.tsx", "patch": "@@ -10,6 +10,6 @@"}]
        pg = self.page([(8101, "u", "User", ["src/Library.tsx"])], 1)
        pg["data"]["repository"]["pullRequests"]["nodes"][0]["headRefOid"] = "h1"
        rest = lambda calls: sum(1 for c in calls if c[0] != "graphql")
        calls = self.stub({None: pg}, {8101: far})
        R.overlapping_prs(".", self.OURS, "me")
        path = R._hunk_cache_path("o/r", 8101)
        entry = U.read_json(path)
        bad = [{**entry, "at": entry["at"] - R.HUNK_CACHE_TTL - 1}, {**entry, "at": "yesterday"}, [],   # expired,
               {**entry, "hunks": {"src/Library.tsx": 5}}, {**entry, "hunks": {"src/Library.tsx": [[7]]}}]  # edited
        for damaged in bad:
            U.write_json(path, damaged)
            calls = self.stub({None: pg}, {8101: far})
            self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
            self.assertEqual(rest(calls), 1)
        calls = self.stub({None: pg}, {8101: far})                      # the refetch refreshed the entry
        R.overlapping_prs(".", self.OURS, "me")
        self.assertEqual(rest(calls), 0)
        # An unwritable cache (here a file where the directory should be) degrades to fetching, never fails
        orig = R.util.HOME
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "cache"), "w").close()
            R.util.HOME = d
            try:
                calls = self.stub({None: pg}, {8101: far})
                self.assertEqual(R.overlapping_prs(".", self.OURS, "me")["status"], "pass")
                self.assertEqual(rest(calls), 1)
            finally:
                R.util.HOME = orig

    def test_only_shared_files_is_na(self):
        self.stub({}, {})
        lock = [f for f in self.OURS if f["path"] == "pnpm-lock.yaml"]
        self.assertEqual(R.overlapping_prs(".", lock, "me")["status"], "na")


class TestRunReviewIncremental(unittest.TestCase):
    """run_review end to end with a stubbed model: round 1 full, round 2 incremental; a carried finding whose cited
    lines didn't change is re-checked against the later changes and dropped when the cheap verifier is sure."""

    def test_two_rounds(self):
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")   # the user's git config can't change the fixture
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); w("src/b.js", "export const b = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("src/a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length]; }\n")
            w("src/b.js", "export const b = 1;\nexport function g() { return 2; }\n")
            g("commit", "-qam", "add f and g")
            calls = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                calls.append((model, "findings" in schema["properties"], "changed since then" in prompt))
                if "findings" in schema["properties"]:
                    found = [] if "src/a.js" not in prompt else [
                        {"severity": "important", "file": "src/a.js", "line": 2, "title": "f reads past the end",
                         "problem": "xs[xs.length]", "caused_by_this_change": True, "reachable_in_real_use": True,
                         "wrong_if": "index < length", "fix": "length - 1"}]
                    if "src/b.js" in prompt and "export function g" in prompt:
                        found.append({"severity": "medium", "file": "src/b.js", "line": 2, "title": "g returns a constant",
                                      "problem": "callers expect the input back", "caused_by_this_change": True,
                                      "reachable_in_real_use": True, "wrong_if": "callers want 2", "fix": "return x"})
                    return {"summary": "s", "findings": found}, 0.01
                if "changed since then" in prompt:      # the re-check of the carried b.js finding: its caller changed
                    return {"keep": False, "severity": "medium", "method": "read", "actions": "read caller",
                            "evidence": "test/g.test.js now expects 2", "confidence": "high"}, 0.001
                return {"keep": True, "severity": "important" if "past the end" in prompt else "medium", "method": "read",
                        "actions": "read", "evidence": "seen", "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            try:
                d1 = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
                r1 = U.read_json(os.path.join(d1, "review.json"))
                self.assertEqual(r1["status"], "done", r1.get("reason"))
                self.assertEqual(sorted(f["file"] for f in r1["findings"]), ["src/a.js", "src/b.js"])
                # round 2: fix f in a.js and add a test for g in another file; b.js itself is untouched
                w("src/a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length - 1]; }\n")
                os.makedirs(os.path.join(repo, "test")); w("test/g.test.js", "import { g } from '../src/b.js';\n")
                g("add", "-A"); g("commit", "-qm", "fix f, test g")
                calls.clear()
                d2 = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
                r2 = U.read_json(os.path.join(d2, "review.json"))
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                self.assertEqual(r2["incremental"]["carried"], 1)            # g returns a constant (b.js untouched)
                self.assertEqual(r2["incremental"]["reverified"], 1)         # f reads past the end (a.js touched)
                self.assertTrue(any(c[2] for c in calls))                    # the re-check saw the later changes
                kept_titles = {f["title"] for f in r2["findings"]}
                self.assertNotIn("g returns a constant", kept_titles)        # dropped by the re-check
                self.assertIn("g returns a constant", {f["title"] for f in r2["dropped"]})
                self.assertTrue(r2["coverage"]["complete"])
                self.assertEqual(r2["incremental"]["prior_dropped"], [])     # round 1 dropped nothing
                # round 3: the author edits g, the line round 2's verifier dropped: stamped later_touched
                w("src/b.js", "export const b = 1;\nexport function g(x) { return x; }\n")
                g("commit", "-qam", "g returns its input")
                d3 = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
                r3 = U.read_json(os.path.join(d3, "review.json"))
                self.assertEqual(r3["status"], "done", r3.get("reason"))
                self.assertEqual([(p["title"], p["file"], p["later_touched"]) for p in r3["incremental"]["prior_dropped"]],
                                 [("g returns a constant", "src/b.js", True)])
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]


class TestBugSweepIncremental(unittest.TestCase):
    """Self-review round 1: on an incremental round the bug sweep is told about the re-verified findings too, as the
    nit sweep is, so it doesn't pay to raise them again."""

    def test_reverified_finding_is_listed(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("a.js", "export const a = 1;\n"); g("add", "-A"); g("commit", "-qm", "base")
            g("checkout", "-qb", "x"); w("a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length]; }\n")
            g("commit", "-qam", "add f")
            sweeps, rnd = [], [1]

            def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
                if kw.get("kind") == "bug_sweep":
                    sweeps.append(prompt)
                    return {"findings": []}, 0.0
                if kw.get("kind") == "nit_sweep":
                    return {"nits": []}, 0.0
                if "findings" in schema["properties"]:
                    found = [{"severity": "important", "file": "a.js", "line": 2, "title": "f reads past the end",
                              "problem": "xs[xs.length]", "caused_by_this_change": True, "reachable_in_real_use": True,
                              "wrong_if": "index < length", "fix": "length - 1"}] if rnd[0] == 1 else []
                    return {"summary": "s", "findings": found, "nits": []}, 0.01
                return {"keep": True, "severity": "important", "method": "read", "actions": "read", "evidence": "seen",
                        "confidence": "high"}, 0.001
            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake), \
                    mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c"), "CRUCIBLE_BUG_SWEEP": "1"}):
                V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None, nits=True)
                rnd[0] = 2
                w("a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length] ?? null; }\n")
                g("commit", "-qam", "touch f")
                d2 = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None, nits=True)
                r2 = U.read_json(os.path.join(d2, "review.json"))
            self.assertEqual(r2["incremental"]["reverified"], 1)
            self.assertEqual(len(sweeps), 2)
            self.assertIn("a.js:2 f reads past the end", sweeps[1])          # listed although round 2 didn't raise it


class TestLaterTouched(unittest.TestCase):
    """later_touched: a previous round's verifier drop is stamped with whether the change since touched its line."""

    def test_stamps(self):
        drop = lambda fid, line, file="a.py", **kw: dict({"id": fid, "source": "review", "file": file, "line": line,
                                                          "title": fid, "severity": "medium",
                                                          "verification": {"status": "dropped", "method": "read"}}, **kw)
        ranges = {"a.py": [(20, 22)]}
        out = V.later_touched([drop("near", 25), drop("far", 26), drop("inside", 21), drop("other", 21, "b.py"),
                               drop("ruled", 21, verification={"status": "dropped", "method": "rule"}),
                               drop("scan", 21, source="scanner"), drop("noline", None),
                               drop("was-high", 40, proposed_severity="important")], ranges, ["a.py"])
        self.assertEqual({p["id"]: p["later_touched"] for p in out},
                         {"near": True, "far": False, "inside": True, "other": False, "noline": True, "was-high": False})
        self.assertEqual(next(p for p in out if p["id"] == "was-high")["severity"], "important")
        self.assertEqual(V.later_touched([drop("x", 5)], {}, []), [dict(id="x", file="a.py", line=5, title="x",
                                                                       severity="medium", later_touched=False)])


class TestRunReviewAmended(unittest.TestCase):
    """Round 2 after `git commit --amend`: the reviewed commit is no ancestor of HEAD any more, but with the same
    merge-base only the files changed between the rounds are reviewed again (38 of 57 upstream reviews were full
    re-reviews of an amend)."""

    def test_recheck_of_a_carried_finding_is_scoped_to_the_whole_pr(self):
        """colyseus #1000 replay: the re-check read "caused by this change" as "since the last round" and dropped a
        true finding on a line round 1's commit added. Both re-check prompts now say the PR is base..HEAD."""
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); w("src/b.js", "export const b = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            base = g("rev-parse", "main")
            w("src/a.js", "export const a = 2;\n"); w("src/b.js", "export const b = 1;\nexport function g() { return 2; }\n")
            g("commit", "-qam", "change")
            verify = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    found = [{"severity": "medium", "file": "src/b.js", "line": 2, "title": "g returns a constant",
                              "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True,
                              "wrong_if": "w", "fix": "f"}] if "export function g" in prompt else []
                    return {"summary": "s", "findings": found}, 0.01
                verify.append(prompt)
                return {"keep": True, "severity": "medium", "method": "read", "actions": "read", "evidence": "seen",
                        "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"), os.environ.get("CRUCIBLE_VERIFY_CHEAP"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            os.environ["CRUCIBLE_VERIFY_CHEAP"] = "cheap-model"
            V.claude = fake
            try:
                V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
                w("src/a.js", "export const a = 3;\n")
                g("commit", "-q", "--amend", "-am", "change")
                verify.clear()
                d2 = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
                self.assertEqual((U.read_json(os.path.join(d2, "review.json")).get("incremental") or {}).get("carried"), 1)
                rechecks = [p for p in verify if "its cited lines are unchanged" in p]
                self.assertEqual(len(rechecks), 1)
                self.assertIn(f"the whole PR ({base[:10]}..HEAD)", rechecks[0])
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                for k, v in (("CRUCIBLE_CACHE", olds[3]), ("CRUCIBLE_VERIFY_CHEAP", olds[4])):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_amended_big_catalog_raw_diff_stays_out_of_the_pass(self):
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "po"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            po = lambda first: "".join(f'msgid "s{i}"\nmsgstr "{first if i == 0 else f"t{i}"}"\n\n' for i in range(150))
            g("init", "-q", "-b", "main"); w("a.js", "export const a = 1;\n"); w("po/fr.po", "")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("a.js", "export const a = 2;\n"); w("po/fr.po", po("t0")); g("add", "-A"); g("commit", "-qm", "c")
            passes = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    passes.append(prompt)
                    return {"summary": "s", "findings": []}, 0.01
                return {"keep": True, "severity": "low", "method": "read", "actions": "r", "evidence": "e",
                        "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            try:
                V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
                w("a.js", "export const a = 3;\n"); w("po/fr.po", po("u0"))
                g("commit", "-q", "--amend", "-am", "c")
                passes.clear()
                d2 = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
                self.assertTrue((U.read_json(os.path.join(d2, "review.json")).get("incremental") or {}).get("amended"))
                prompt = "\n".join(passes)
                self.assertIn('+msgstr "u0"', prompt)                 # the small inter-diff is reviewed raw
                self.assertIn("+export const a = 3;", prompt)
                self.assertNotIn('msgstr "t140"', prompt)             # but the catalog's 300-line base diff isn't context
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_absence_recheck_is_scoped_to_the_whole_pr(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            g("init", "-q"); open(os.path.join(d, "t.js"), "w").write("1\n"); g("add", "-A"); g("commit", "-qm", "a")
            prev = g("rev-parse", "HEAD")
            open(os.path.join(d, "t.js"), "w").write("2\n"); g("commit", "-qam", "b")
            text = V.anchor_since(d, prev, {"anchor_changed": ["t.js"]}, "f" * 40)
            self.assertIn("the whole PR (ffffffffff..HEAD)", text)
            self.assertIn("+2", text)


    def test_edited_draft_reverifies_its_findings_in_an_incremental_round(self):
        # self-review review83: the draft is untracked, so no git range touches it; an edited draft used to keep the
        # old round's verdict (CR-03066f09 quoted figures the draft no longer had). Unedited, it still carries.
        with tempfile.TemporaryDirectory() as d:
            repo, home, draft = os.path.join(d, "r"), os.path.join(d, "home"), os.path.join(d, "body.md")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(p, "w").write(t)
            g("init", "-q", "-b", "main"); w(os.path.join(repo, "a.js"), "export const a = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w(os.path.join(repo, "a.js"), "export const a = 2;\n"); g("commit", "-qam", "a is 2")
            w(draft, "Sets a to 2. Costs $0.63.\n")
            label = V.draft_label(repo, draft)
            verified = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", **kw):
                if "findings" in schema["properties"]:
                    found = [{"severity": "medium", "file": label, "line": 1, "title": "Draft quotes a stale cost",
                              "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True,
                              "wrong_if": "the cost is current", "fix": "f"}] if "$0.63" in prompt else []
                    return {"summary": "s", "findings": found}, 0.01
                if "Draft quotes a stale cost" in prompt:
                    verified.append(prompt)
                return {"keep": True, "severity": "medium", "method": "read", "actions": "read", "evidence": "seen",
                        "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            run = lambda: U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True,
                                                                no_tiers=True, draft=draft, log=lambda *_: None),
                                                   "review.json"))
            try:
                r1 = run()
                self.assertEqual(r1["status"], "done", r1.get("reason"))
                self.assertEqual(len(verified), 1)
                f1 = next(f for f in r1["findings"] if f["title"] == "Draft quotes a stale cost")
                U.write_json(os.path.join(U.review_dir(U.project_key(repo), r1["sha"]), "answers.json"),
                             {f1["id"]: {"disposition": "fixed", "note": "cost updated"}})
                # round 2: a new commit and an edited draft: the draft finding is verified again, not carried
                w(os.path.join(repo, "a.js"), "export const a = 3;\n"); g("commit", "-qam", "a is 3")
                w(draft, "Sets a to 3. Costs $0.57 (was $0.63).\n")
                verified.clear()
                r2 = run()
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                self.assertEqual((r2.get("incremental") or {}).get("from"), r1["sha"])
                f2 = next(f for f in r2["findings"] if f["title"] == "Draft quotes a stale cost")
                self.assertTrue(f2.get("draft_changed"))
                self.assertNotIn("carried_from", f2)
                self.assertEqual(len(verified), 1)
                self.assertIn("Costs $0.57", verified[0])                  # it read the draft as it is now
                # COMMITMENTS 706: round 1's "fixed" was about the old wording; the re-check still holds it
                ans2 = U.read_json(os.path.join(U.review_dir(U.project_key(repo), r2["sha"]), "answers.json"), {}) or {}
                self.assertNotIn(f2["id"], ans2)
                # round 3: a new commit, the draft untouched: carried as before
                w(os.path.join(repo, "a.js"), "export const a = 4;\n"); g("commit", "-qam", "a is 4")
                verified.clear()
                r3 = run()
                f3 = next(f for f in r3["findings"] if f["title"] == "Draft quotes a stale cost")
                self.assertEqual((f3.get("carried_from"), f3.get("draft_changed")), (r2["sha"][:10], None))
                self.assertEqual(verified, [])
                # round 4: the draft is gone: its finding is verified again (here, against the file still on disk)
                w(os.path.join(repo, "a.js"), "export const a = 5;\n"); g("commit", "-qam", "a is 5")
                verified.clear()
                r4 = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True,
                                                           log=lambda *_: None), "review.json"))
                self.assertEqual((r4.get("incremental") or {}).get("from"), r3["sha"])
                f4 = next(f for f in r4["findings"] if f["title"] == "Draft quotes a stale cost")
                self.assertTrue(f4.get("draft_changed"))
                self.assertEqual(len(verified), 1)
            finally:
                V.HOME, U.HOME, V.claude = olds[:3]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_drop_on_an_edited_draft_is_not_carried(self):
        # self-review review85: a round's drop on the draft isn't carried into a round whose draft changed (the pass
        # may raise it again on the new text); on an unedited draft it still is
        with tempfile.TemporaryDirectory() as d:
            repo, home, draft = os.path.join(d, "r"), os.path.join(d, "home"), os.path.join(d, "body.md")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(p, "w").write(t)
            g("init", "-q", "-b", "main"); w(os.path.join(repo, "a.js"), "export const a = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            label = V.draft_label(repo, draft)

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", **kw):
                if "findings" in schema["properties"]:
                    found = [{"severity": "medium", "file": label, "line": 1, "title": "Draft overstates the gain",
                              "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True,
                              "wrong_if": "the gain is measured", "fix": "f"}] if "doubles speed" in prompt else []
                    return {"summary": "s", "findings": found}, 0.01
                return {"keep": False, "severity": "medium", "method": "read", "actions": "read",
                        "evidence": "measured in bench.md:3", "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake

            def round_(n, text):
                w(os.path.join(repo, "a.js"), f"export const a = {n};\n"); g("commit", "-qam", f"a is {n}")
                w(draft, text)
                return U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True,
                                                             draft=draft, log=lambda *_: None), "review.json"))
            drops = lambda r: [f.get("carried_from") for f in r.get("dropped") or [] if f["title"] == "Draft overstates the gain"]
            try:
                r1 = round_(2, "Sets a to 2; doubles speed.\n")
                self.assertEqual(drops(r1), [None])
                r2 = round_(3, "Sets a to 2; doubles speed.\n")         # draft unedited: the drop carries
                self.assertEqual((r2.get("incremental") or {}).get("from"), r1["sha"])
                self.assertIn(r1["sha"][:10], drops(r2))                  # (the pass re-raises it too: a fresh drop)
                r3 = round_(4, "Sets a to 4.\n")                         # edited: not carried, and not raised again
                self.assertEqual(((r3.get("incremental") or {}).get("from"), drops(r3)), (r2["sha"], []))
            finally:
                V.HOME, U.HOME, V.claude = olds[:3]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_carried_finding_from_a_record_without_stage_gets_one(self):
        # self-review review103/104: carried, re-verified and carried-dropped items skip dedupe, so a round before
        # `stage` left them without it. Round 2 touches a.js (its finding re-verifies) and c.js (b.js's finding carries,
        # b.js's drop carries).
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()

            def w(p, t):
                with open(os.path.join(repo, p), "w") as fh:
                    fh.write(t)
            g("init", "-q", "-b", "main")
            for n in "abc":
                w(f"{n}.js", f"export const {n} = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            titles = {"a.js": "a is exported mutable", "b.js": "b is exported mutable", "b.js ": "b shadows a global"}

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    found = [{"severity": "medium", "file": f.strip(), "line": 1, "title": t, "problem": "p",
                              "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "f"}
                             for f, t in titles.items() if f.strip() in prompt]
                    return {"summary": "s", "findings": found}, 0.01
                return {"keep": "shadows" not in prompt, "severity": "medium", "method": "read", "actions": "read",
                        "evidence": "a.js:1", "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            run = lambda: V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
            pick = lambda r, key: sorted((f["title"], f.get("stage"), bool(f.get("carried_from"))) for f in r.get(key) or []
                                         if f["title"] in titles.values())
            try:
                w("a.js", "export const a = 2;\n"); w("b.js", "export const b = 2;\n"); g("commit", "-qam", "a b")
                p1 = os.path.join(run(), "review.json")
                r1 = U.read_json(p1)
                self.assertEqual(pick(r1, "findings"), [("a is exported mutable", "first", False),
                                                        ("b is exported mutable", "first", False)])
                self.assertEqual(pick(r1, "dropped"), [("b shadows a global", "first", False)])
                for f in r1["findings"] + r1["dropped"]:
                    f.pop("stage", None)                               # a record written before 3bfbaeb
                with open(p1, "w") as fh:
                    fh.write(json.dumps(r1))
                w("a.js", "export const a = 3;\n"); w("c.js", "export const c = 2;\n"); g("commit", "-qam", "a c")
                r2 = U.read_json(os.path.join(run(), "review.json"))
                self.assertEqual((r2.get("incremental") or {}).get("from"), r1["sha"])
                self.assertEqual(r2["incremental"]["reverified"], 1)
                self.assertEqual(pick(r2, "findings"), [("a is exported mutable", "first", False),     # re-verified
                                                        ("b is exported mutable", "first", True)])     # carried
                self.assertEqual([x for x in pick(r2, "dropped") if x[2]],                              # carried drop
                                 [("b shadows a global", "first", True)])                # (a re-raise is a fresh one)
            finally:
                V.HOME, U.HOME, V.claude = olds[:3]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_amend_is_incremental(self):
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); w("src/b.js", "export const b = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("src/a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length]; }\n")
            w("src/b.js", "export const b = 1;\nexport function g() { return 2; }\n")
            g("commit", "-qam", "add f and g")
            passes = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    passes.append(prompt)
                    found = [{"severity": "medium", "file": "src/b.js", "line": 2, "title": "g returns a constant",
                              "problem": "callers expect the input back", "caused_by_this_change": True,
                              "reachable_in_real_use": True, "wrong_if": "callers want 2", "fix": "return x"}] \
                        if "export function g" in prompt else []
                    return {"summary": "s", "findings": found}, 0.01
                return {"keep": True, "severity": "medium", "method": "read", "actions": "read", "evidence": "seen",
                        "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            try:
                d1 = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
                r1 = U.read_json(os.path.join(d1, "review.json"))
                self.assertEqual(r1["status"], "done", r1.get("reason"))
                self.assertNotIn("RE-REVIEW", passes[0])                    # a first round has no inter-diff
                # round 2: amend a.js only; the round-1 commit leaves HEAD's history
                w("src/a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length - 1]; }\n")
                g("commit", "-q", "--amend", "-am", "add f and g")
                passes.clear()
                d2 = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
                r2 = U.read_json(os.path.join(d2, "review.json"))
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                inc = r2.get("incremental") or {}
                self.assertEqual((inc.get("from"), inc.get("files"), inc.get("amended")), (r1["sha"], ["src/a.js"], True))
                self.assertEqual(len(passes), 1)
                self.assertNotIn("export function g", passes[0])           # b.js's diff isn't sent again
                # DRG-63: the pass says its diff is the inter-diff of an amend, and carries a.js's whole change
                self.assertIn(f"INTER-DIFF {r1['sha'][:10]}..HEAD", passes[0])
                self.assertIn("amended or rebased", passes[0])
                self.assertIn("@@ -1 +1,2 @@", passes[0])                  # base..HEAD hunk of a.js, not the inter-diff's
                self.assertEqual(inc.get("carried"), 1)                     # b.js untouched by the amend
                self.assertIn("g returns a constant", {f["title"] for f in r2["findings"]})
                self.assertTrue(r2["coverage"]["complete"])
                # --full still reviews everything
                passes.clear()
                d3 = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, full=True, force=True,
                                  log=lambda *_: None)
                self.assertNotIn("incremental", U.read_json(os.path.join(d3, "review.json")))
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]


class TestRunReviewTranscribed(unittest.TestCase):
    """Bug l end to end: when the verifier answers in prose, a transcribed "holds" is kept as verified (and marked),
    a transcribed "does not hold" keeps the finding as unverified with that prose, and a transcribed re-check of a
    carried finding neither drops it nor marks it re-checked."""

    def test_transcribed_verdicts_never_drop(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); w("src/b.js", "export const b = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("src/a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length]; }\n")
            w("src/b.js", "export const b = 1;\nexport function g() { return 2; }\n")
            g("commit", "-qam", "add f and g")

            def finding(path, title):
                return {"severity": "medium", "file": path, "line": 2, "title": title, "problem": "p",
                        "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}

            transcribed = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    return {"summary": "s", "findings": [finding(p, t) for p, t in
                            (("src/a.js", "f reads past the end"), ("src/b.js", "g returns a constant")) if p in prompt]}, 0
                if "Transcribe that verdict" in prompt:      # the salvage call: transcribe the prose it was given
                    transcribed.append(re.search(r"Claim: (.*?) \(at", prompt).group(1))
                    holds = "HOLDS" in prompt
                    return {"keep": holds, "severity": "medium", "confidence": "high", "method": "read",
                            "actions": "a", "evidence": "prose says " + ("it holds" if holds else "falsified")}, 0
                raise U.NoStructuredOutput("x", "Verdict: HOLDS" if "past the end" in prompt else "Verdict: falsified")

            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c"),
                                                           "CRUCIBLE_VERIFY_CHEAP": "cheap", "CRUCIBLE_VERIFY_MODEL": "strong"}):
                r = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True,
                                                          log=lambda *_: None), "review.json"))
                self.assertEqual(r["status"], "done", r.get("reason"))
                self.assertEqual(r["dropped"], [])
                by = {f["title"]: f["verification"] for f in r["findings"]}
                self.assertEqual(by["f reads past the end"]["status"], "verified")
                self.assertIn("transcribed", V.transcribed_note(by["f reads past the end"]))
                self.assertEqual(by["g returns a constant"]["status"], "unverified")
                self.assertIn("prose says falsified", by["g returns a constant"]["reason"])
                # round 2 touches only a.js: the b.js finding is carried and re-checked, and that re-check is transcribed
                w("src/a.js", "export const a = 1;\nexport function f(xs) { return xs[xs.length - 1]; }\n")
                g("commit", "-qam", "fix f")
                transcribed.clear()
                r2 = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True,
                                                           log=lambda *_: None), "review.json"))
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                carried = [f for f in r2["findings"] if f["title"] == "g returns a constant"]
                self.assertEqual(len(carried), 1)
                self.assertIn("g returns a constant", transcribed)           # the re-check ran and was transcribed
                self.assertNotIn("rechecked", carried[0])
                self.assertEqual(carried[0]["verification"]["status"], "unverified")
                self.assertEqual(r2["dropped"], [])


class TestRunReviewUnsureNo(unittest.TestCase):
    """DRG-310: the last tier's "no" at low confidence ("I could not check: the code is in another repo") is a doubt.
    The finding is kept as disputed at the verifier's severity, capped below blocking and left out of lens.json; a
    medium or high "no" still drops it."""

    def test_low_confidence_no_is_kept_disputed(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main")
            for n in "abcde":
                w(f"src/{n}.js", f"export const {n} = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            for n in "abcde":
                w(f"src/{n}.js", f"export const {n} = 1;\nexport function f{n}() {{ return 2; }}\n")
            g("commit", "-qam", "add fns")
            conf = {"src/a.js": "low", "src/b.js": "medium", "src/c.js": "high", "src/d.js": "low", "src/e.js": "low"}
            sev = {"src/d.js": "important", "src/e.js": "important"}     # unsure noes that kept the proposed severity
            keep, prompts, review_round = {}, {}, [1]

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    return {"summary": "s", "findings": [] if review_round[0] > 1 else [
                        {"severity": "important", "file": p, "line": 2, "title": f"claim on {p}", "problem": "p",
                         "caused_by_this_change": p != "src/e.js", "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}
                        for p in conf if p in prompt]}, 0
                p = re.search(r"\(at (src/\w\.js):", prompt).group(1)
                prompts[p] = prompt
                return {"keep": keep.get(p, False), "severity": sev.get(p, "low"), "confidence": conf[p], "method": "read",
                        "actions": "a", "evidence": f"no at {conf[p]}"}, 0

            def review():
                return U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True,
                                                             log=lambda *_: None), "review.json"))

            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c"),
                                                           "CRUCIBLE_VERIFY_CHEAP": "none", "CRUCIBLE_VERIFY_MODEL": "strong"}):
                r = review()
                self.assertEqual(r["status"], "done", r.get("reason"))
                by = {f["file"]: f for f in r["findings"]}
                self.assertEqual({p: (f["severity"], f["verification"]["status"]) for p, f in by.items()},
                                 {"src/a.js": ("low", "disputed"), "src/d.js": ("medium", "disputed"),
                                  "src/e.js": ("low", "disputed")})
                self.assertEqual(by["src/a.js"]["verification"]["evidence"], "no at low")
                self.assertEqual(by["src/d.js"]["capped_from"], "important")     # a doubt never blocks the verdict
                # the honesty cap goes first and wins: its reason, and the proposed severity, are what the report shows
                self.assertEqual((by["src/e.js"]["capped_from"], by["src/e.js"]["non_blocking"]),
                                 ("important", "not caused by this change"))
                self.assertEqual(V.verdict(r, {})[1], [])                       # nothing blocking
                self.assertIn("- capped to medium: the verifier doubted it", V.report(r, {}))
                self.assertEqual(sorted(f["file"] for f in r["dropped"]), ["src/b.js", "src/c.js"])
                self.assertEqual(V.lens_findings(r, repo)["findings"], [])    # kept out of lens.json, as disputed nits are
                # round 2 touches d.js: it is re-verified at the severity the doubt capped, and a sure keep leaves no cap
                w("src/d.js", "export const d = 1;\nexport function fd() { return 3; }\n")
                g("commit", "-qam", "touch d")
                review_round[0], conf["src/d.js"], keep["src/d.js"] = 2, "high", True
                prompts.clear()
                r2 = review()
            self.assertEqual(r2["status"], "done", r2.get("reason"))
            self.assertIn("proposed severity important", prompts["src/d.js"])
            d2 = next(f for f in r2["findings"] if f["file"] == "src/d.js")
            self.assertEqual((d2["severity"], d2["verification"]["status"]), ("important", "verified"))
            self.assertNotIn("capped_from", d2)
            self.assertNotIn("non_blocking", d2)

    def test_new_code_undoes_only_a_doubt_cap(self):
        doubted = {"severity": "medium", "capped_from": "important", "non_blocking": V.DOUBT_CAP,
                   "verification": {"status": "disputed", "unsure": True}}
        self.assertEqual(V.new_code(doubted), {"severity": "important", "verification": doubted["verification"]})
        honest = {"severity": "low", "capped_from": "important", "non_blocking": "not caused by this change",
                  "verification": {"status": "verified"}}
        self.assertEqual(V.new_code(honest), honest)
        # unsure, but the honesty cap won in that round: it stays, so a failed re-verify can't make it blocking
        both = dict(honest, caused_by_this_change=False, verification={"status": "disputed", "unsure": True})
        self.assertEqual(V.new_code(both), both)


class TestRunReviewAbsenceAnchor(unittest.TestCase):
    """ROADMAP item 1, the bug-l self-review case: "no test for the guard" cites the guard, its test lands in the test
    file, the guard's lines don't change. The old line-based carry kept the finding (and with one verify tier never
    re-checked it). Now it is re-verified with the test file's diff in front of the verifier, and dropped; a later
    round that leaves its anchor alone carries the remaining finding without a verify call."""

    def test_landed_test_drops_the_absence_finding(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "tests"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); g("config", "core.quotepath", "true")    # git's default; hides nothing
            w("guard.py", "def ok(v):\n    return True\n"); w("tests/test_ü.py", "# tests\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("guard.py", "def ok(v):\n    return not v.get('salvaged')\n"); g("commit", "-qam", "guard")
            verify_prompts = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    if "BOOM" in prompt:
                        raise U.Failed("model call failed")
                    if "def ok" not in prompt:
                        return {"summary": "only the test file changed", "findings": []}, 0
                    return {"summary": "adds the salvaged guard, untested", "findings": [
                        {"severity": "low", "file": "guard.py", "line": 2, "title": "No test for the salvaged guard",
                         "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "a test",
                         "fix": "add one", "anchor_files": ["tests/test_ü.py"]},
                        {"severity": "low", "file": "guard.py", "line": 1, "title": "ok() is a vague name",
                         "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w",
                         "fix": "rename"}]}, 0
                verify_prompts.append(prompt)
                landed = "test_salvaged_guard" in prompt          # the verifier was shown the landed test
                return {"keep": not landed, "severity": "low", "confidence": "high", "method": "read", "actions": "a",
                        "evidence": "tests/test_ü.py:2 covers it" if landed else "no test"}, 0

            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
                run = lambda: U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True,
                                                                    no_tiers=True, log=lambda *_: None), "review.json"))
                r1 = run()
                self.assertEqual(r1["status"], "done", r1.get("reason"))
                self.assertEqual(len(r1["findings"]), 2)
                # round 2: the test lands; guard.py is untouched
                w("tests/test_ü.py", "# tests\ndef test_salvaged_guard(): assert not ok({'salvaged': True})\n")
                g("commit", "-qam", "test the guard"); verify_prompts.clear()
                r2 = run()
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                self.assertEqual([f["title"] for f in r2["findings"]], ["ok() is a vague name"])
                gone = [f for f in r2["dropped"] if f["title"] == "No test for the salvaged guard"]
                self.assertEqual(len(gone), 1)
                self.assertEqual(gone[0]["anchor_changed"], ["tests/test_ü.py"])
                self.assertEqual(len(verify_prompts), 1)            # only the absence finding; the naming one carried
                self.assertEqual((r2["incremental"]["carried"], r2["incremental"]["reverified"]), (1, 1))
                self.assertEqual(r2["summary"], "only the test file changed")   # not round 1's "untested"
                # round 3: a change outside the anchor: nothing to re-verify, the naming finding still carries
                w("README.md", "docs\n"); g("add", "-A"); g("commit", "-qm", "docs"); verify_prompts.clear()
                r3 = run()
                self.assertEqual([f["title"] for f in r3["findings"]], ["ok() is a vague name"])
                self.assertEqual(verify_prompts, [])
                self.assertNotIn("untested", r3["summary"])
                g("commit", "-q", "--allow-empty", "-m", "empty")       # nothing to review: say so, don't go blank
                self.assertIn("No code changed since", run()["summary"])
                w("boom.py", "BOOM = 1\n"); g("add", "-A"); g("commit", "-qm", "boom")   # code changed, its pass failed
                r5 = run()
                self.assertEqual(r5["summary"],
                         "The review pass failed for boom.py (model call failed), so this review is incomplete; a plain re-run retries it.")
                self.assertFalse(r5["coverage"]["complete"])

    def test_fixed_answer_not_carried_when_the_anchor_changed_and_the_recheck_holds(self):
        """The peer reviewer's two-anchor falsifier through run_review: the absence finding is answered FIXED, the next commit edits
        its anchor file without adding the test, the re-check keeps it -> unanswered again; the naming finding, whose
        anchors didn't change, keeps its answer."""
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "tests"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main")
            w("guard.py", "def ok(v):\n    return True\n"); w("tests/test_guard.py", "# tests\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("guard.py", "def ok(v):\n    return not v.get('salvaged')\n"); g("commit", "-qam", "guard")

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    return {"summary": "s", "findings": [
                        {"severity": "low", "file": "guard.py", "line": 2, "title": "No test for the salvaged guard",
                         "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "a test",
                         "fix": "add one", "anchor_files": ["tests/test_guard.py"]},
                        {"severity": "low", "file": "guard.py", "line": 1, "title": "ok() is a vague name",
                         "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w",
                         "fix": "rename"}]}, 0
                return {"keep": True, "severity": "low", "confidence": "high", "method": "read", "actions": "a",
                        "evidence": "still no test of the salvaged path"}, 0

            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
                run = lambda: V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
                d1 = run()
                ids = {f["title"]: f["id"] for f in U.read_json(os.path.join(d1, "review.json"))["findings"]}
                U.write_json(os.path.join(d1, "answers.json"), {
                    ids["No test for the salvaged guard"]: {"disposition": "fixed", "note": "test added"},
                    ids["ok() is a vague name"]: {"disposition": "refuted", "note": "the repo's name"}})
                w("tests/test_guard.py", "# tests\ndef test_ok(): assert ok({})\n")    # touches the anchor, not the path
                g("commit", "-qam", "a test, but not of the salvaged path")
                d2 = run()
                r2, a2 = U.read_json(os.path.join(d2, "review.json")), U.read_json(os.path.join(d2, "answers.json"), {}) or {}
                held = [f for f in r2["findings"] if f["title"] == "No test for the salvaged guard"]
                self.assertEqual(held[0]["anchor_changed"], ["tests/test_guard.py"])
                self.assertNotIn(held[0]["id"], a2)                  # FIXED was not carried
                self.assertEqual(r2["carried_answers"], [ids["ok() is a vague name"]])
                self.assertEqual(a2[ids["ok() is a vague name"]]["disposition"], "refuted")


class TestEvalFixtureJunk(unittest.TestCase):
    def test_build_repo_skips_pycache(self):
        # a local pytest run left base/tests/__pycache__/*.pyc in an eval fixture; the case crashed reading it as text
        from crucible import evalrun as E
        with tempfile.TemporaryDirectory() as d:
            case = os.path.join(d, "case")
            for side in ("base", "change"):
                os.makedirs(os.path.join(case, side, "tests", "__pycache__"))
                open(os.path.join(case, side, "a.py"), "w").write(f"x = '{side}'\n")
                open(os.path.join(case, side, "tests", "__pycache__", "t.cpython-314.pyc"), "wb").write(b"\x00\xb4\xff")
                open(os.path.join(case, side, "stray.pyc"), "wb").write(b"\xb4")
            out = os.path.join(d, "out"); os.makedirs(out)
            repo = E.build_repo(case, {"message": "m"}, out)        # _git sets its own identity and config
            self.assertEqual(E._git_ls(repo), ["a.py"])


class TestEvalTwoCommitCase(unittest.TestCase):
    def test_change2_is_a_second_commit_on_top_of_change(self):
        from crucible import evalrun as E
        with tempfile.TemporaryDirectory() as d:
            case = os.path.join(d, "case")
            for side, text in (("base", "x = 0\n"), ("change", "x = 1\n"), ("change2", "x = 1\n")):
                os.makedirs(os.path.join(case, side))
                open(os.path.join(case, side, "a.py"), "w").write(text)
            open(os.path.join(case, "change2", "README.md"), "w").write("docs\n")
            out = os.path.join(d, "out"); os.makedirs(out)
            repo = E.build_repo(case, {"message": "m1", "message2": "m2"}, out)
            log = subprocess.run(["git", "-C", repo, "log", "--format=%s", "main..HEAD"], capture_output=True, text=True)
            self.assertEqual(log.stdout.split(), ["m2", "m1"])
            last = subprocess.run(["git", "-C", repo, "show", "--name-only", "--format=", "HEAD"], capture_output=True, text=True)
            self.assertEqual(last.stdout.split(), ["README.md"])                 # the planted change is not HEAD's own
            self.assertEqual(sorted(E._git_ls(repo)), ["README.md", "a.py"])


class TestEvalDraftCase(unittest.TestCase):
    """An eval case can carry the PR description (draft.md), so verifier rules that read the draft get eval cases."""

    def _case(self, d, draft):
        case = os.path.join(d, "case")
        for side in ("base", "change"):
            os.makedirs(os.path.join(case, side))
            open(os.path.join(case, side, "a.py"), "w").write(f"x = '{side}'\n")
        if draft is not None:
            open(os.path.join(case, "draft.md"), "w").write(draft)
        return case

    def _run(self, E, case):
        """run_case with the review subprocess stubbed (git still runs); returns the review command it built."""
        from types import SimpleNamespace
        from unittest import mock
        seen, real = {}, subprocess.run
        def side(*a, **kw):
            if "review" in a[0]:
                seen["cmd"] = a[0]
                return SimpleNamespace(returncode=1, stdout="", stderr="stub")
            return real(*a, **kw)
        args = SimpleNamespace(review_model=None, verify_model=None, cheap_model=None, no_tiers=False, budget=1.0)
        with mock.patch.object(E.subprocess, "run", side_effect=side):
            E.run_case("case", case, {"kind": "clean", "message": "m"}, args, None)
        return seen

    def test_draft_is_untracked_pr_draft_and_passed_to_review(self):
        from crucible import evalrun as E
        with tempfile.TemporaryDirectory() as d:
            case = self._case(d, "Fix x.\n\n| run | samples/s |\n|---|---|\n| main | 20.8 |\n| here | 14.8 |\nkey __SECRET_AWS__\n")
            out = os.path.join(d, "out"); os.makedirs(out)
            repo = E.build_repo(case, {"message": "m"}, out)
            self.assertEqual(E._git_ls(repo), ["a.py"])                     # not committed: the diff is the change only
            text = open(os.path.join(repo, "PR_DRAFT.md")).read()
            self.assertIn("| here | 14.8 |", text)
            self.assertNotIn("__SECRET_AWS__", text)                         # substituted like the fixture trees
            seen = self._run(E, case)
            i = seen["cmd"].index("--draft")
            self.assertEqual(os.path.basename(seen["cmd"][i + 1]), "PR_DRAFT.md")

    def test_no_draft_no_flag(self):
        from crucible import evalrun as E
        with tempfile.TemporaryDirectory() as d:
            case = self._case(d, None)
            out = os.path.join(d, "out"); os.makedirs(out)
            repo = E.build_repo(case, {"message": "m"}, out)
            self.assertFalse(os.path.exists(os.path.join(repo, "PR_DRAFT.md")))
            seen = self._run(E, case)
            self.assertNotIn("--draft", seen["cmd"])


class TestVerifyFailedRetried(unittest.TestCase):
    """A finding left unverified because its verifier call failed (supavisor #1142 review2 hit the 5-hour limit) is
    re-verified by a plain re-run of the same commit and on the next commit, instead of staying unverified for good.
    A transcribed "does not hold" was an answer, so it is neither retried nor re-verified just for being unverified."""

    def test_stale_inputs_and_split_prev(self):
        inp = {"base": "b1", "draft": None, "draft_sha": None}
        failed = {"severity": "low", "file": "a.js", "line": 1, "title": "t", "source": "review",
                  "verification": {"status": "unverified", "reason": "model call failed (success): You've hit your 5-hour limit"}}
        salvaged = dict(failed, verification={"status": "unverified", "reason": "its prose says no", "tiers": [{"model": "m"}]})
        done = {"status": "done", "inputs": dict(inp)}
        self.assertIn("1 finding(s) weren't verified (model call failed (success): You've hit your 5-hour limit)",
                      V.stale_inputs(dict(done, findings=[failed, salvaged]), inp))
        self.assertIsNone(V.stale_inputs(dict(done, findings=[salvaged]), inp))
        carried, touched = V.split_prev([failed, salvaged], {}, {}, "f" * 40)
        self.assertEqual([f["verification"].get("tiers") for f in touched], [None])
        self.assertEqual(len(carried), 1)
        self.assertEqual(carried[0]["verification"]["reason"], "its prose says no")
        spent = dict(failed, verification=dict(failed["verification"], attempts=V.VERIFY_ATTEMPTS))
        self.assertIsNone(V.stale_inputs(dict(done, findings=[spent]), inp))      # gave up: reused as is
        self.assertEqual([len(x) for x in V.split_prev([spent], {}, {}, "f" * 40)], [1, 0])

    def test_recurring_failure_stops_after_the_cap(self):
        repo = make_repo({"a.js": "export const a = 1;\n"}, {"a.js": "export const a = 1;\nexport const f = (xs) => xs[xs.length];\n"})
        verifies = []

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                return {"summary": "s", "findings": [{"severity": "low", "file": "a.js", "line": 2, "title": "f reads past the end",
                        "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w",
                        "fix": "x"}]}, 0.01
            verifies.append(1)
            raise U.Failed("model call failed (error_max_structured_output_retries): None")
        home = tempfile.mkdtemp(prefix="crucible-home-")
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = fake
        try:
            for _ in range(V.VERIFY_ATTEMPTS + 2):
                d = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
            self.assertEqual(len(verifies), V.VERIFY_ATTEMPTS)    # then reused, not paid for again
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(r["findings"][0]["verification"]["attempts"], V.VERIFY_ATTEMPTS)
            self.assertIn("1 failed 3+ times and won't be retried by a plain re-run (--force does)", r["summary"])
            V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, force=True, log=lambda *_: None)
            self.assertEqual(len(verifies), V.VERIFY_ATTEMPTS + 1)
            # a later commit elsewhere: the capped finding is carried with no call, the tiered re-check included
            open(os.path.join(repo, "b.js"), "w").write("export const b = 1;\n")
            sh(repo, "git", "add", "b.js"); sh(repo, "git", "commit", "-qm", "add b")
            n = len(verifies)
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual((r["incremental"]["carried"], r["incremental"]["reverified"]), (1, 0))
            self.assertEqual(len(verifies), n)
            # a commit that changes its code is new code to judge, so the cap doesn't stop that re-verification
            open(os.path.join(repo, "a.js"), "w").write("export const a = 1;\nexport const f = (xs) => xs[xs.length + 0];\n")
            sh(repo, "git", "commit", "-qam", "edit f")
            d = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
            self.assertEqual(len(verifies), n + 1)
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(r["incremental"]["reverified"], 1)
            self.assertEqual(r["findings"][0]["verification"]["attempts"], 1)   # its own budget, not the old code's
            V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
            self.assertEqual(len(verifies), n + 2)                  # so a plain re-run retries it
            for _ in range(V.VERIFY_ATTEMPTS):                      # ...until that budget is spent too
                V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
            self.assertEqual(len(verifies), n + V.VERIFY_ATTEMPTS)
        finally:
            V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_rerun_and_next_commit_reverify(self):
        repo = make_repo({"a.js": "export const a = 1;\n", "b.js": "export const b = 1;\n"},
                         {"a.js": "export const a = 1;\nexport const f = (xs) => xs[xs.length];\n"})
        limited, verifies = [True], []

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                hit = "+++ b/a.js" in prompt
                return {"summary": "Reads past the end. The only finding is low." if hit else "s",
                        "findings": [{"severity": "medium", "file": "a.js", "line": 2,
                        "title": "f reads past the end", "problem": "p", "caused_by_this_change": True,
                        "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}] if hit else []}, 0.01
            verifies.append(prompt)
            if limited[0]:
                raise U.Failed("model call failed (success): You've hit your 5-hour limit")
            return {"keep": True, "severity": "medium", "method": "read", "actions": "a", "evidence": "holds",
                    "confidence": "high"}, 0.01
        home = tempfile.mkdtemp(prefix="crucible-home-")
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = fake
        run = lambda logs: V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=logs.append)
        status = lambda d: [f["verification"]["status"] for f in U.read_json(os.path.join(d, "review.json"))["findings"]]
        try:
            logs = []
            d = run(logs)
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(status(d), ["unverified"])
            self.assertTrue(r["summary"].startswith("1 finding(s) couldn't be verified (model call failed (success): "
                                                    "You've hit your 5-hour limit); they are kept as unverified: a plain "
                                                    "re-run retries 1."), r["summary"])
            # crucible's note leads as written; the reviewer's stale tally follows the kept finding (DRG-105)
            self.assertTrue(r["summary"].endswith("re-run retries 1. Reads past the end. 1 finding kept (1 medium)."), r["summary"])
            self.assertTrue(any("verification FAILED for 1 finding(s)" in l for l in logs), logs)
            limited[0] = False
            logs, n = [], len(verifies)
            run(logs)                                               # a plain re-run of the same commit retries it
            self.assertTrue(any("re-reviewing this commit: 1 finding(s) weren't verified" in l for l in logs), logs)
            self.assertEqual(len(verifies), n + 1)
            self.assertEqual(status(d), ["verified"])
            logs, n = [], len(verifies)
            run(logs)                                               # now settled: reused, no model call
            self.assertTrue(any("already reviewed this commit" in l for l in logs), logs)
            self.assertEqual(len(verifies), n)

            # next commit: a fresh branch whose first round fails verification, then a commit that leaves a.js alone
            # re-verifies the unverified finding instead of carrying it
            sh(repo, "git", "checkout", "-qb", "fix2", "main")       # other code, so no cached verdict answers it
            open(os.path.join(repo, "a.js"), "w").write("export const a = 1;\nexport const f = (ys) => ys[ys.length];\n")
            sh(repo, "git", "commit", "-qam", "again")
            limited[0] = True
            d1 = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, fresh=True, log=lambda *_: None)
            self.assertEqual(status(d1), ["unverified"])
            limited[0] = False
            open(os.path.join(repo, "b.js"), "w").write("export const b = 2;\n")
            sh(repo, "git", "commit", "-qam", "touch b only")
            n = len(verifies)
            d2 = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=lambda *_: None)
            r2 = U.read_json(os.path.join(d2, "review.json"))
            self.assertEqual(r2["incremental"]["from"][:10], U.read_json(os.path.join(d1, "review.json"))["sha"][:10])
            self.assertEqual((r2["incremental"]["carried"], r2["incremental"]["reverified"]), (0, 1))
            self.assertEqual(len(verifies), n + 1)
            self.assertEqual(status(d2), ["verified"])
        finally:
            V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]


class TestNoExec(unittest.TestCase):
    """ROADMAP (independent bench, 2026-11-09): --skip-checks still let the verifier run node/pytest/python probes; in
    a sandbox that refused them, all 59 attempts were blocked. --no-exec (or CRUCIBLE_NO_EXEC=1) gives the verifier
    the read-only tool set and a prompt that doesn't ask it to run anything."""
    F = {"title": "off by one", "file": "a.js", "line": 3, "severity": "medium", "wrong_if": "x"}

    def test_read_only_tools_and_prompt(self):
        from unittest import mock
        calls = []

        def fake(prompt, model, schema, cwd, budget=None, tools=None, **kw):
            calls.append((prompt, tools))
            return {"keep": True, "severity": "medium", "confidence": "high", "method": "executed",
                    "actions": "ran node -e", "evidence": "e"}, 0
        with mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE_VERIFY": "0"}):
            v, _ = V.verify_tiered(self.F, "code", ".", None, ["strong"], no_exec=True)
            V.verify_tiered(self.F, "code", ".", None, ["strong"])
        (ro_prompt, ro_tools), (prompt, tools) = calls
        self.assertEqual(ro_tools, U.TOOLS_READ)
        runners = ("node", "npm", "npx", "python", "pytest")
        self.assertFalse([t for t in ro_tools if any(r in t for r in runners)])
        self.assertEqual(tools, U.TOOLS_RUN)                       # default unchanged
        for r in ("node -e", "python3 -c", "npm test"):
            self.assertNotIn(r, ro_prompt)
            self.assertIn(r, prompt)
        self.assertIn("--no-exec", ro_prompt)
        self.assertEqual(v["method"], "read")                       # it had no runner: an "executed" claim is wrong
        # the default prompt is byte-identical to before the flag, so cached verdicts still match
        self.assertEqual(V.verify_prompt(self.F, "code"), V.verify_prompt(self.F, "code", no_exec=False))

    def test_read_only_verdict_isnt_reused_for_an_executing_run(self):
        inp = {"base": "b", "draft": None, "draft_sha": None}
        ro = {"status": "done", "inputs": dict(inp, no_exec=True)}
        self.assertEqual(V.stale_inputs(ro, inp), "its verification was read-only (--no-exec)")
        self.assertIsNone(V.stale_inputs(ro, dict(inp, no_exec=True)))
        # an executed verdict may stand in for a --no-exec run: nothing runs now either way
        self.assertIsNone(V.stale_inputs({"status": "done", "inputs": dict(inp)}, dict(inp, no_exec=True)))

    def test_review_end_to_end(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            open(os.path.join(repo, "a.py"), "w").write("x = 1\n")
            g("init", "-q", "-b", "main"); g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            open(os.path.join(repo, "a.py"), "w").write("x = 2\n"); g("commit", "-qam", "change")
            verify_tools = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    return {"summary": "s", "findings": [
                        {"severity": "low", "file": "a.py", "line": 1, "title": "magic number", "problem": "p",
                         "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "f"}]}, 0
                verify_tools.append(tools)
                return {"keep": True, "severity": "low", "confidence": "high", "method": "read", "actions": "a",
                        "evidence": "e"}, 0
            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), \
                    mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c"), "CRUCIBLE_NO_EXEC": "1"}):
                with mock.patch.object(V.checks_mod, "run_all", side_effect=AssertionError("checks ran")):
                    rd = V.run_review(repo, "main", offline=True, no_tiers=True, log=lambda *_: None)   # implies skip
                r = U.read_json(os.path.join(rd, "review.json"))
                self.assertEqual(r["status"], "done", r.get("reason"))
                self.assertTrue(r["no_exec"])
                self.assertTrue(r["inputs"]["no_exec"])
                self.assertEqual(verify_tools, [U.TOOLS_READ])
                self.assertEqual(r["checks"]["note"], "skipped by --no-exec")
                self.assertIn("execution off (--no-exec)", V.report(r, {}))
                # round 2 executes: the read-only round isn't its incremental base, so its verdict isn't carried
                open(os.path.join(repo, "a.py"), "a").write("y = 3\n"); g("commit", "-qam", "more")
                verify_tools.clear()
                with mock.patch.dict(os.environ, {"CRUCIBLE_NO_EXEC": "0"}), \
                        mock.patch.object(V.checks_mod, "run_all", return_value={"results": []}):
                    r2 = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, no_tiers=True,
                                                               log=lambda *_: None), "review.json"))
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                self.assertNotIn("incremental", r2)
                self.assertNotIn("no_exec", r2)
                self.assertEqual(verify_tools, [U.TOOLS_RUN])
                # round 3 is read-only again: an executed round may be its base (nothing runs now either way)
                open(os.path.join(repo, "a.py"), "a").write("z = 4\n"); g("commit", "-qam", "again")
                verify_tools.clear()
                r3 = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, no_tiers=True,
                                                           log=lambda *_: None), "review.json"))
                self.assertEqual(r3["status"], "done", r3.get("reason"))
                self.assertTrue(r3["no_exec"])
                self.assertEqual(r3["incremental"]["from"], r2["sha"])
                self.assertEqual(r3["incremental"]["reverified"], 1)        # the touched finding, read-only
                self.assertEqual(verify_tools, [U.TOOLS_READ])
                # round 4: a read-only round may build on a read-only one (CRUCIBLE_NO_EXEC=1 set for good)
                open(os.path.join(repo, "a.py"), "a").write("w = 5\n"); g("commit", "-qam", "once more")
                verify_tools.clear()
                r4 = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, no_tiers=True,
                                                           log=lambda *_: None), "review.json"))
                self.assertEqual(r4["status"], "done", r4.get("reason"))
                self.assertEqual(r4["incremental"]["from"], r3["sha"])
                self.assertEqual(verify_tools, [U.TOOLS_READ])

    def test_cli_flag_reaches_run_review(self):
        from unittest import mock
        from crucible import cli
        seen = []
        with mock.patch("crucible.review.run_review", lambda *a, **kw: seen.append(kw["no_exec"])), \
                mock.patch.object(cli, "cmd_status", lambda a: 0), mock.patch.object(U, "claude_cli_path", lambda: "/bin/claude"):
            cli.main(["review", ".", "--no-exec"]); cli.main(["review", "."])
        self.assertEqual(seen, [True, False])


class TestClaudeCliMissing(unittest.TestCase):
    """A fresh install without Claude Code used to run the project's checks, then end in 'Review FAILED:
    FileNotFoundError: ... 'claude''. The model commands now stop first with what to install."""

    def test_model_commands_stop_before_any_work(self):
        from unittest import mock
        from crucible import cli
        ran = []
        with mock.patch("crucible.review.run_review", lambda *a, **kw: ran.append(1)), \
                mock.patch.object(U, "claude_cli_path", lambda: None), mock.patch("sys.stderr"):
            for argv in (["review", "."], ["learn", "."], ["prep", "."], ["polish", "."], ["reply", "https://github.com/o/r/pull/1"],
                         ["eval"], ["anchor-replay", "--clones", "/c"], ["model-replay", "--clones", "/c"]):
                with self.assertRaises(SystemExit) as e:
                    cli.main(argv)
                self.assertIn("Claude Code CLI", str(e.exception.code), argv)
        self.assertEqual(ran, [])

    def test_offline_commands_do_not_need_it(self):
        from unittest import mock
        from crucible import cli
        with mock.patch.object(U, "claude_cli_path", lambda: None), mock.patch.object(cli, "cmd_stats", lambda a: None):
            cli.main(["stats"])            # no exit: stats reads stored reviews only

    def test_missing_binary_in_a_model_call_is_a_clear_failure(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"PATH": tempfile.mkdtemp()}), self.assertRaises(U.Failed) as e:
            U.claude("p", U.MODELS["haiku"], {"type": "object"}, tempfile.gettempdir(), tools=None)
        self.assertIn("Claude Code CLI", str(e.exception))


class TestRerunSameCommit(unittest.TestCase):
    """Real-use bug i: a rerun on the same commit reused the verdict even when the untracked PR_DRAFT.md (or the
    base) had changed, and --fresh without --force did too. The verdict is reused only for identical inputs."""

    def test_stale_inputs(self):
        inp = {"base": "b1", "draft": "/r/PR_DRAFT.md", "draft_sha": "h1"}
        done = {"status": "done", "inputs": dict(inp)}
        self.assertIsNone(V.stale_inputs(done, inp))
        self.assertEqual(V.stale_inputs(None, inp), "")
        self.assertEqual(V.stale_inputs(dict(done, status="failed"), inp), "")
        self.assertEqual(V.stale_inputs(done, dict(inp, draft_sha="h2")), "the draft changed since its last review")
        self.assertEqual(V.stale_inputs(done, dict(inp, base="b2")), "the base changed since its last review")
        self.assertIn("didn't record", V.stale_inputs({"status": "done"}, inp))   # written before inputs existed
        # DRG-11 o: a pass that hit a usage limit was cached, and the next run said "already reviewed this commit"
        limit = dict(done, coverage={"complete": False, "chunks": [
            {"files": ["a.js"], "status": "failed", "reason": "model call failed: Claude usage limit reached"}]})
        self.assertIn("usage limit reached", V.stale_inputs(limit, inp))
        too_big = dict(done, coverage={"complete": False, "chunks": [{"files": ["a.js"], "status": "reviewed"}]})
        self.assertIsNone(V.stale_inputs(too_big, inp))                            # nothing a re-run would change
        bare = dict(done, coverage={"chunks": [{"files": ["a.js"], "status": "failed", "reason": ""}]})
        self.assertEqual(V.stale_inputs(bare, inp), "its review pass failed (no reason recorded)")

    def test_one_failed_chunk_of_two(self):
        # the failure leads the summary, the good chunk's summary follows, and a re-run redoes only the failed chunk
        repo = make_repo({"a.js": "export const a = 1;\n", "b.js": "export const b = 1;\n"},
                         {"a.js": "export const a = 2;\n", "b.js": "export const b = 2;\n"})
        calls = []

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                calls.append("b.js" if "+++ b/b.js" in prompt else "a.js")
                if calls[-1] == "b.js" and len(calls) < 3:
                    raise U.Failed("model call failed: usage limit")
                return {"summary": "a looks fine", "findings": []}, 0.01
            return {"keep": True, "severity": "low", "method": "read", "actions": "", "evidence": "", "confidence": "high"}, 0
        home = tempfile.mkdtemp(prefix="crucible-home-")
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"), V.diff_mod.chunk)
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = fake
        V.diff_mod.chunk = lambda files, max_chars=45000: olds[4](files, max_chars=150)  # one chunk per file
        try:
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(sorted(calls), ["a.js", "b.js"])
            self.assertTrue(r["summary"].startswith("The review pass failed for b.js (model call failed: usage limit)"), r)
            self.assertTrue(r["summary"].endswith("a looks fine"), r["summary"])
            V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            self.assertEqual(calls[2:], ["b.js"])                   # a.js's pass came from the cache
            self.assertTrue(U.read_json(os.path.join(d, "review.json"))["coverage"]["complete"])
        finally:
            V.HOME, U.HOME, V.claude, V.diff_mod.chunk = olds[0], olds[1], olds[2], olds[4]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_notes_only_edit_keeps_the_hash(self):
        repo = make_repo({"a.js": "x\n"})
        p = os.path.join(repo, "PR_DRAFT.md")
        open(p, "w").write("Body.\n\n<!-- crucible: notes -->\nmine\n")
        h1 = V.review_inputs(repo, "b")["draft_sha"]
        open(p, "w").write("Body.\n\n<!-- crucible: notes -->\nmine, edited\n")
        self.assertEqual(V.review_inputs(repo, "b")["draft_sha"], h1)
        open(p, "w").write("Body, edited.\n\n<!-- crucible: notes -->\nmine, edited\n")
        self.assertNotEqual(V.review_inputs(repo, "b")["draft_sha"], h1)

    def test_keep_draft_skips_reviews_without_a_draft(self):
        repo, d = make_repo({"a.js": "x\n"}), tempfile.mkdtemp()
        self.assertIsNone(V.keep_draft(d, repo, None, V.review_inputs(repo, "b")))
        self.assertFalse(os.path.exists(os.path.join(d, "drafts")))

    def test_keep_draft_rewrites_a_truncated_copy_and_skips_a_draft_edited_since_hashing(self):
        repo, d = make_repo({"a.js": "x\n"}), tempfile.mkdtemp()
        p = os.path.join(repo, "PR_DRAFT.md")
        open(p, "w").write("Fixes #3 by clamping.\n")
        inputs = V.review_inputs(repo, "b")
        out = os.path.join(d, "drafts", inputs["draft_sha"] + ".md")
        os.makedirs(os.path.dirname(out))
        open(out, "w").write("Fixes #3")                             # left by a write cut short
        self.assertEqual(V.keep_draft(d, repo, None, inputs), out)
        self.assertEqual(open(out).read(), "Fixes #3 by clamping.\n")
        self.assertEqual(os.listdir(os.path.dirname(out)), [os.path.basename(out)])   # no .tmp left behind
        open(p, "w").write("Fixes #3 by clamping, edited.\n")
        os.remove(out)
        self.assertIsNone(V.keep_draft(d, repo, None, inputs))      # not the text that was hashed
        self.assertFalse(os.path.exists(out))

    def test_kept_draft_copy_replays_under_a_non_utf8_locale(self):
        # the locale codec is fixed at startup, so an ASCII one needs its own interpreter
        repo, d = tempfile.mkdtemp(), tempfile.mkdtemp()
        body = "Corrige l'\u00e9tiquette \u0641\u0627\u0631\u0633\u06cc.\n".encode("utf-8")
        open(os.path.join(repo, "PR_DRAFT.md"), "wb").write(body)
        code = ("import sys\nfrom crucible import readiness, review, modelreplay\n"
                "p, text = readiness.find_draft(sys.argv[1])\n"
                "sha = review.draft_hash(text)\n"
                "out = review.keep_draft(sys.argv[2], sys.argv[1], None, {'draft': p, 'draft_sha': sha})\n"
                "print(out == modelreplay.draft_still_matches({'inputs': {'draft_sha': sha}, 'draft_copy': out}))\n")
        r = self._ascii_locale_run(code, repo, d)
        self.assertEqual(r.stdout.strip(), "True", r.stderr)
        (copy,) = os.listdir(os.path.join(d, "drafts"))
        self.assertEqual(open(os.path.join(d, "drafts", copy), "rb").read(), body)

    def test_polish_writes_a_utf8_draft_under_a_non_utf8_locale(self):
        repo = make_repo({"a.js": "1\n"})
        notes = "a \u2192 b, \u6f22\u5b57"
        open(os.path.join(repo, "PR_DRAFT.md"), "wb").write(f"# Fix a\n\nFixes a.\n\n{R.NOTES_MARKER}\n\n{notes}\n".encode("utf-8"))
        code = ("import sys\nfrom crucible import style as S\n"
                "S.claude = lambda prompt, *a, **k: ({'title': 'Fix a', 'body': 'Fixes a \\u2192 b.', 'removed': [], 'kept_facts': []}, 0.0)"
                " if 'house \\u21d2 style' in prompt else sys.exit('STYLE.md not in the prompt')\n"
                "S.polish(sys.argv[1], 't__polish_utf8', log=lambda *_: None)\n")
        open(os.path.join(S.project_dir("t__polish_utf8"), "STYLE.md"), "w", encoding="utf-8").write("- house \u21d2 style\n")
        r = self._ascii_locale_run(code, repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        txt = open(os.path.join(repo, "PR_DRAFT.polished.md"), encoding="utf-8").read()
        self.assertIn("Fixes a \u2192 b.", txt)
        self.assertTrue(txt.rstrip().endswith(notes), txt)

    def test_project_rules_keep_rule_lines_past_the_head(self):
        repo = tempfile.mkdtemp()
        head = "# Guide\n" + "Some background prose about the project layout.\n" * 120      # > RULES_HEAD chars
        rule = "- **Path arguments:** Always validate with `path.isAbsolute()` before any filesystem operation."
        prose = "The cache layer was added in 2024 to speed up scans."
        open(os.path.join(repo, "CLAUDE.md"), "w").write(head + "\n## Security\n" + prose + "\n" + rule + "\n")
        txt = V.project_rules_text(repo, "t__none")
        self.assertIn(rule, txt)
        self.assertNotIn(prose, txt)
        self.assertIn(head[:V.RULES_HEAD], txt)

    def test_project_rules_keep_rule_lines_short_guide_unchanged(self):
        text = "# Guide\n- Never commit secrets.\nPlain prose.\n"
        self.assertEqual(V.rules_excerpt(text), text)
        long = "x" * (V.RULES_HEAD + 10) + "\n" + "- Always run lint.\n" * 1000
        out = V.rules_excerpt(long)
        self.assertLessEqual(len(out), V.RULES_HEAD + V.RULES_TAIL + 100)    # the tail is capped
        self.assertIn("- Always run lint.", out)

    def test_project_rules_keep_rule_lines_cut_on_a_line_start(self):
        head = "y" * (V.RULES_HEAD - 1) + "\n"                   # char RULES_HEAD starts a fresh line
        out = V.rules_excerpt(head + "- Never pass a raw path to fs.\nprose\n")
        self.assertIn("- Never pass a raw path to fs.", out)
        cut = "- Always validate paths; "                          # the head ends inside this rule line
        mid = V.rules_excerpt("y" * (V.RULES_HEAD - len(cut)) + cut + "never trust input.\n- Must keep.\n")
        self.assertNotIn("\nnever trust input.", mid)             # its rest (a rule word in it) is not repeated
        self.assertIn("- Must keep.", mid)

    def _ascii_locale_run(self, code, *args, path=None):
        env = {**os.environ, "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0",
               "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}
        if path:
            env["PATH"] = path + os.pathsep + env["PATH"]
        return subprocess.run([sys.executable, "-X", "utf8=0", "-c", code, *args], env=env, capture_output=True, text=True)

    def test_model_call_speaks_utf8_under_a_non_utf8_locale(self):
        bindir = tempfile.mkdtemp()
        seen = os.path.join(bindir, "stdin")
        stub = os.path.join(bindir, "claude")
        out = '{"subtype":"success","structured_output":{"t":"a \u2192 b"},"total_cost_usd":0}'
        open(stub, "wb").write(f"#!/bin/sh\ncat > {shlex.quote(seen)}\nprintf '%s' '{out}'\n".encode("utf-8"))
        os.chmod(stub, 0o755)
        code = ("import sys\nfrom crucible import util as U\n"
                "out, _ = U.claude('draft: a \\u2192 b', 'm', {}, sys.argv[1], tools=None)\n"
                "sys.exit(0 if out == {'t': 'a \\u2192 b'} else repr(out))\n")
        r = self._ascii_locale_run(code, bindir, path=bindir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(open(seen, "rb").read(), "draft: a \u2192 b".encode("utf-8"))

    def test_prep_writes_utf8_under_a_non_utf8_locale(self):
        repo, d = make_repo({"a.js": "1\n"}), tempfile.mkdtemp()
        open(os.path.join(repo, "PR_DRAFT.md"), "w", encoding="utf-8").write("# Fix a\n\nFixes a \u2192 b.\n")
        code = ("import sys\nfrom crucible import assist as A\n"
                "A.load = lambda repo: ('t__prep', 'f' * 40, sys.argv[2], None, {})\n"
                "A.claude = lambda *a, **k: ({'explain': ['a \\u2192 b, \\u6f22\\u5b57'], 'questions': []}, 0.0)\n"
                "A.run_prep(sys.argv[1], log=lambda *_: None)\n")
        r = self._ascii_locale_run(code, repo, d)
        self.assertEqual(r.returncode, 0, r.stderr)
        for p in (os.path.join(repo, "PREP.md"), os.path.join(d, "PREP.md")):
            self.assertIn("- a \u2192 b, \u6f22\u5b57", open(p, encoding="utf-8").read())

    def test_git_diff_and_contributing_decode_as_utf8_under_a_non_utf8_locale(self):
        repo = make_repo({"a.js": "1\n", "CONTRIBUTING.md": "Use a → b.\n"}, {"a.js": "// a → b\n"})
        code = ("import sys\nfrom crucible import util as U, review as V\n"
                "d = U.git(sys.argv[1], 'diff', 'main...HEAD')\n"
                "r = V.project_rules_text(sys.argv[1], 't__none')\n"
                "sys.exit(0 if '// a \\u2192 b' in d and 'Use a \\u2192 b.' in r else repr((d, r)))\n")
        r = self._ascii_locale_run(code, repo)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_git_diff_and_contributing_survive_a_latin1_byte(self):
        repo = make_repo({"a.js": "1\n"}, {"b.js": "2\n"})
        open(os.path.join(repo, "a.js"), "wb").write(b"// caf\xe9\n")
        open(os.path.join(repo, "CONTRIBUTING.md"), "wb").write(b"Caf\xe9 rules.\n")
        sh(repo, "git", "commit", "-qam", "latin1")
        self.assertIn("// caf\ufffd", U.git(repo, "diff", "main...HEAD"))
        self.assertIn("Caf\ufffd rules.", V.project_rules_text(repo, "t__none"))

    def test_learned_project_files_round_trip_under_a_non_utf8_locale(self):
        # rules.md, STYLE.md and memory.md quote PR bodies and model output; each goes into every review prompt
        up = make_repo({"a.js": "// c\nconst a = 1;\n"})
        work = tempfile.mkdtemp(prefix="crucible-clone-")
        sh(work, "git", "clone", "-q", up, "c")
        code = r"""import sys, types
from crucible import learn as L, style as S, review as V, cli as C
repo, proj = sys.argv[1], 't__learned_utf8'
L.upstream_slug, L.project_key, L.docs_text = (lambda r: 'o/r'), (lambda r: proj), (lambda slug: '')
L.collect = lambda slug, n, log: ([{}], [{'pr': 1, 'url': 'u', 'path': None, 'body': 'b'}], [(10, 10)])
L.claude = lambda *a, **k: ({'rules': [{'rule': 'r \u2192 s', 'why': 'w', 'sources': ['u']}]}, 0.0)
L.run_learn(repo, style=False, log=lambda *_: None)
pr = lambda n: {'number': n, 'title': 'T', 'body': 'Fixes #5 \u2192 \u6f22\u5b57.', 'merged_at': '2026-11-01T00:00:00Z',
                'html_url': 'u', 'author_association': 'CONTRIBUTOR', 'user': {'login': 'a%d' % n, 'type': 'User'}}
S.gh_json = lambda path, check=False: [pr(3), pr(4)] if path.startswith('repos/o/r/pulls?') else []
S.claude = lambda *a, **k: ({'tone': 't', 'comment_conventions': 'c', 'callouts': 'x', 'avoid': 'y'}, 0.0)
S.learn_style(repo, 'o/r', proj, log=lambda *_: None)
C.cmd_remember(types.SimpleNamespace(project=proj, lesson='m \u2192 n'))
got = ['r \u2192 s' in V.project_rules_text(repo, proj), '\u6f22\u5b57' in V.style_text(proj), 'm \u2192 n' in V.memory_text(proj)]
sys.exit(0 if all(got) else repr(got))
"""
        r = self._ascii_locale_run(code, os.path.join(work, "c"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_unreadable_draft_is_a_clean_failure(self):
        repo = make_repo({"a.js": "x\n"})
        with self.assertRaises(U.Failed):
            V.review_inputs(repo, "b", draft=repo)                   # a directory: open() raises IsADirectoryError

    def test_draft_edit_and_fresh_rereview(self):
        repo = make_repo({"a.js": "export const a = 1;\n"}, {"a.js": "export const a = 2;\n"})
        home = tempfile.mkdtemp(prefix="crucible-home-")
        seen = []

        def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
            if "findings" in schema["properties"]:
                seen.append(prompt)
                return {"summary": "s", "findings": []}, 0.01
            return {"keep": True, "severity": "low", "method": "read", "actions": "", "evidence": "", "confidence": "high"}, 0
        draft = os.path.join(repo, "PR_DRAFT.md")
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = fake
        run = lambda **kw: V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None, **kw)
        try:
            open(draft, "w").write("Bumps a to 2.\n")
            d = run()
            self.assertEqual(U.read_json(os.path.join(d, "review.json"))["status"], "done")
            self.assertEqual(len(seen), 1)
            first_sha = U.read_json(os.path.join(d, "review.json"))["inputs"]["draft_sha"]
            run()                                                   # same inputs: the verdict is reused, no model call
            self.assertEqual(len(seen), 1)
            open(draft, "w").write("Bumps a to 2 because the spec says so.\n")
            run()                                                   # same commit, edited draft: judged again
            self.assertEqual(len(seen), 2)
            self.assertIn("because the spec says so", seen[-1])
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(r["inputs"]["draft_sha"], V.review_inputs(repo, r["base"])["draft_sha"])
            kept = sorted(os.listdir(os.path.join(d, "drafts")))    # both judged versions stay replayable
            self.assertEqual(kept, sorted({h + ".md" for h in (r["inputs"]["draft_sha"], first_sha)}))
            self.assertEqual(open(os.path.join(d, r["draft_copy"])).read(), "Bumps a to 2 because the spec says so.\n")
            run(fresh=True)                                         # --fresh alone redoes it and skips the cache
            self.assertEqual(len(seen), 3)
            shutil.rmtree(os.path.join(d, "drafts"))
            open(os.path.join(d, "drafts"), "w").close()            # a file in the way: keep_draft raises OSError
            logs = []
            V.run_review(repo, "main", offline=True, skip_checks=True, fresh=True, log=logs.append)
            r = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(r["status"], "done")                   # a replay aid never fails the review
            self.assertNotIn("draft_copy", r)
            self.assertTrue(any("couldn't keep a copy of the draft" in l for l in logs), logs)
            os.remove(os.path.join(d, "drafts"))
            def unencodable(*a):                                    # a fresh error per call: a kept instance's traceback
                raise UnicodeEncodeError("ascii", "\ufffd", 0, 1, "x")   # would hold the review's lock file open
            with _mock.patch.object(V, "keep_draft", side_effect=unencodable):
                V.run_review(repo, "main", offline=True, skip_checks=True, fresh=True, log=logs.append)
            self.assertEqual(U.read_json(os.path.join(d, "review.json"))["status"], "done")
            rp = os.path.join(d, "review.json")
            r = U.read_json(rp); r.pop("inputs"); U.write_json(rp, r)
            run()                                                   # a review from before inputs were recorded: redone
            self.assertEqual(U.read_json(rp)["status"], "done")
            self.assertIn("inputs", U.read_json(rp))
            r = U.read_json(rp); r["status"] = "failed"; U.write_json(rp, r)
            n = len(seen)
            run()                                                   # a failed review is retried, not reused
            self.assertEqual(U.read_json(rp)["status"], "done")
            self.assertEqual(len(seen), n)                          # ...from the cache, so no new model call
            limited = [True]

            def limit(prompt, model, schema, cwd, *a, **kw):
                if "findings" in schema["properties"] and limited[0]:
                    raise U.Failed("model call failed: Claude usage limit reached, resets 5am")
                return fake(prompt, model, schema, cwd, *a, **kw)
            V.claude = limit
            logs = []
            V.run_review(repo, "main", offline=True, skip_checks=True, fresh=True, log=logs.append)  # hits the limit
            self.assertTrue(any("review pass FAILED for 1 file(s): model call failed: Claude usage" in l for l in logs), logs)
            r = U.read_json(rp)
            self.assertFalse(r["coverage"]["complete"], r)
            self.assertIn("usage limit reached", r["summary"])      # the reason is shown, not just "incomplete"
            limited[0] = False
            logs = []
            V.run_review(repo, "main", offline=True, skip_checks=True, log=logs.append)   # a plain re-run retries it
            self.assertTrue(any("re-reviewing this commit: its review pass failed" in l for l in logs), logs)
            self.assertTrue(U.read_json(rp)["coverage"]["complete"])
        finally:
            V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]



class TestUntrackedScratchFiles(unittest.TestCase):
    """Bug h (Heroic): a lint that globs the working tree crashed on an untracked scratch .cjs in the repo root,
    and the PR was reported as failing lint. Bug f: the base worktree's node_modules symlink hit EEXIST."""

    LINT = ("import os, sys\n"
            "bad = [p for p in sorted(os.listdir('.')) if p.endswith('.cjs') and 'BROKEN' in open(p).read()]\n"
            "print('\\n'.join(f'{p}: Parsing error' for p in bad)); sys.exit(1 if bad else 0)\n")

    def _repo(self, extra=None):
        from crucible import checks as C  # noqa: F401
        d = make_repo({"lint.py": self.LINT, "a.cjs": "ok\n", **(extra or {})}, {"a.cjs": "ok, changed\n"})
        os.makedirs(os.path.join(_TMP_HOME, "projects", "x"), exist_ok=True)
        open(os.path.join(_TMP_HOME, "projects", "x", "config.json"), "w").write(
            '{"checks": [{"name": "lint", "cmd": "%s lint.py"}]}' % sys.executable)
        return d

    def test_failure_on_untracked_file_is_rejudged_on_a_clean_checkout(self):
        from crucible import checks as C
        d = self._repo()
        open(os.path.join(d, "capture.cjs"), "w").write("BROKEN\n")
        res = C.run_all(d, "x", log=lambda *a: None)["results"][0]
        self.assertEqual(res["status"], "pass")
        self.assertEqual(res["untracked"], ["capture.cjs"])
        self.assertEqual(res["in_working_tree"], "fail")
        self.assertIn("failed in the working tree only", C.facts({"results": [res]}))
        self.assertEqual(sh(d, "git", "worktree", "list").count("\n"), 0)  # the throwaway worktree is gone

    def test_a_real_failure_still_fails(self):
        from crucible import checks as C
        d = self._repo()
        open(os.path.join(d, "a.cjs"), "w").write("BROKEN\n"); sh(d, "git", "commit", "-qam", "break")
        open(os.path.join(d, "capture.cjs"), "w").write("BROKEN\n")
        res = C.run_all(d, "x", log=lambda *a: None)["results"][0]
        self.assertEqual(res["status"], "fail")
        self.assertIn("a.cjs: Parsing error", res["tail"])
        self.assertNotIn("capture.cjs", res["tail"])  # the clean run's output replaces the working-tree one
        self.assertIn("capture.cjs", res["working_tree_tail"])
        fx = C.facts({"results": [res]})
        self.assertIn("on a clean checkout of HEAD", fx)
        # both outputs: the working-tree tail first, then the clean checkout's
        self.assertLess(fx.index("capture.cjs: Parsing error"), fx.index("Clean checkout"))
        self.assertIn("a.cjs: Parsing error", fx[fx.index("Clean checkout"):])

    def test_failure_not_naming_untracked_files_is_not_rerun(self):
        from crucible import checks as C
        d = self._repo()
        open(os.path.join(d, "a.cjs"), "w").write("BROKEN\n"); sh(d, "git", "commit", "-qam", "break")
        open(os.path.join(d, "notes.txt"), "w").write("scratch\n")
        res = C.run_all(d, "x", log=lambda *a: None)["results"][0]
        self.assertEqual(res["status"], "fail")
        self.assertNotIn("untracked", res)

    def test_mentioned_matches_whole_paths_only(self):
        from crucible import checks as C
        out = "src/a.cjs: error\nfoo.cjs.map ok\n"
        self.assertEqual(C.mentioned(out, ["src/a.cjs", "a.cjs", "foo.cjs", "b.cjs"]), ["src/a.cjs"])
        self.assertEqual(C.mentioned("/r/cap.cjs\n  1:1 error", ["cap.cjs"], "/r"), ["cap.cjs"])  # eslint: absolute
        self.assertEqual(C.mentioned("x.cjs: error", ["pk/x.cjs"], "/r", "pk"), ["pk/x.cjs"])  # relative to cwd
        self.assertEqual(C.mentioned("/other/cap.cjs", ["cap.cjs"], "/r"), [])
        self.assertEqual(C.mentioned("./cap.cjs: SyntaxError", ["cap.cjs"], "/r"), ["cap.cjs"])
        self.assertEqual(C.mentioned("at file:///r/cap.mjs:3:1", ["cap.mjs"], "/r"), ["cap.mjs"])
        self.assertEqual(C.mentioned("see cap.cjs.", ["cap.cjs"]), ["cap.cjs"])  # end of a sentence
        self.assertEqual(C.mentioned("/r/my scratch.js: error", ["my scratch.js"], "/r"), ["my scratch.js"])
        self.assertEqual(C.mentioned("app/[id]/page.tsx:1 x", ["app/[id]/page.tsx", "[id]/page.tsx"]), ["app/[id]/page.tsx"])
        self.assertEqual(C.mentioned("./my scratch.js: e", ["my scratch.js"], "/r"), ["my scratch.js"])
        self.assertEqual(C.mentioned("at file:///r/my scratch.js:3", ["my scratch.js"], "/r"), ["my scratch.js"])
        self.assertEqual(C.mentioned("/my repo/pk/x.js:1", ["pk/x.js"], "/my repo", "pk"), ["pk/x.js"])
        self.assertEqual(C.mentioned("/other/r/cap.cjs", ["cap.cjs"], "/r"), [])  # another tree's /r/
        for out in ("/other/./cap.cjs", "../cap.cjs", "/r2/cap.cjs", "src/./cap.cjs"):
            self.assertEqual(C.mentioned(out, ["cap.cjs"], "/r"), [], out)
        self.assertEqual(C.mentioned("/r/./cap.cjs: e", ["cap.cjs"], "/r"), ["cap.cjs"])

    def test_mentioned_is_linear(self):
        import time
        from crucible import checks as C
        paths = [f"scratch/f{i}.js" for i in range(20000)]
        out = "\n".join(f"src/mod{i}.ts:1:1 error" for i in range(50000))
        for repo in ("/r", "/home/u/My Projects/app"):  # a space in the repo path must not force a scan per file
            t = time.monotonic()
            self.assertEqual(C.mentioned(out + f"\n{repo}/scratch/f7.js: x", paths, repo), ["scratch/f7.js"])
            self.assertLess(time.monotonic() - t, 2)

    def test_f_existing_node_modules_in_the_worktree_is_left_alone(self):
        from crucible import checks as C
        d = self._repo({"node_modules/.keep": ""})
        os.makedirs(os.path.join(d, "node_modules", "pkg"))  # installed deps (untracked inside a tracked dir)
        res = C.run_in_worktree(d, "HEAD", {"cmd": "test -f node_modules/.keep && test ! -L node_modules"})
        self.assertEqual(res["status"], "pass")


class TestDescriptionHeuristics(unittest.TestCase):
    """Real-use bugs g (Heroic: the template's comment, checklist and title counted as body length) and
    m (three.js: "Checked with `npm run build-docs`" was not accepted as testing evidence)."""
    TPL = ("<!--\n    Describe your PR below this comment\n    AI disclosure: say how AI was used, if it was, in a few"
           " words and examples of what to write here\n-->\n\n---\n\nUse the following Checklist if you have"
           " changed something on the Backend or Frontend:\n\n"
           "- [ ] Tested the feature and it's working on a current and clean install.\n"
           "- [ ] Tested the main App features and they are still working on a current and clean install.\n"
           "- [ ] Created / Updated Tests (If necessary)\n- [ ] Created / Updated documentation (If necessary)\n")
    STYLE = {"body": {"median_words": 40, "pct_with_emoji": 0, "pct_with_headings": 100, "common_headings": []}}
    TITLE = "fix: Sort the library the same way in desktop and console mode"

    def draft(self, prose_words):
        filled = self.TPL.replace("- [ ] Tested the feature", "- [x] Tested the feature")
        body = filled.replace("-->\n", "-->\n\nCloses #5967\n\n" + "word " * prose_words + "\n", 1)
        return self.TITLE + "\n\n" + body

    def test_g_template_comment_checklist_and_title_are_not_length(self):
        text = self.draft(100)
        self.assertGreater(S.words(text), 190)  # what used to be measured: > max(2.5*40, 40+150)
        self.assertEqual(S.body_words(text, self.TPL, self.TITLE), 102)  # "Closes #5967" + the prose
        self.assertNotIn("length", {k for k, _ in S.ai_tells(text, self.STYLE, (), self.TPL, self.TITLE)})

    def test_g_long_prose_is_still_flagged(self):
        text = self.draft(200)
        self.assertIn("length", {k for k, _ in S.ai_tells(text, self.STYLE, (), self.TPL, self.TITLE)})

    def test_g_edited_template_line_counts(self):
        # a checklist line the author rewrote is their own text, not the template's
        text = self.TITLE + "\n\n- [x] Tested the feature on a clean Flatpak install and on the AppImage\n"
        self.assertEqual(S.body_words(text, self.TPL, self.TITLE), 13)

    def test_g_check_reads_the_repo_template(self):
        d = make_repo({".github/pull_request_template.md": self.TPL})
        text = self.draft(120) + "\nTested in the running app.\n"
        self.assertEqual(S.check(d, "HEAD", [], "PR_DRAFT.md", text, self.STYLE, title=self.TITLE), [])
        # without the template the checklist and comment count again, and the draft reads as too long
        self.assertIn("PR description: length reads as generated",
                      [f["title"] for f in S.check(make_repo({"a.txt": "x"}), "HEAD", [], "PR_DRAFT.md", text, self.STYLE)])

    def test_outside_baseline_replays_real_reviews(self):
        """Stored upstream length findings, replayed on the outside-contributor medians measured 2026-11-06."""
        def tells(w, med, outside):
            return {k for k, _ in S.ai_tells("word " * w, {"body": {"median_words": med, "outside_median_words": outside,
                                                                    "outside_prs": 14}})}
        self.assertNotIn("length", tells(183, 17, 144))  # three-mesh-bvh, was flagged medium
        self.assertNotIn("length", tells(182, 26, 54))   # MangoHud, was flagged
        self.assertIn("length", tells(327, 19, 20))      # colyseus: its outside contributors are terse too
        self.assertIn("length", tells(1258, 74, 182))    # three.js: still far too long
        self.assertNotIn("length", tells(300, 0, 0))     # an empty-bodied project gives no baseline, as before

    def test_m_backticked_build_or_test_command_is_evidence(self):
        for line in ("No code changes. Checked with `npm run build-docs`: both entries show up.",
                     "Ran `cargo test -p core` locally: 212 passed.",
                     "`python3 -m unittest` passes.",
                     "Reproduced on 5.0.44 and confirmed fixed.",
                     "Screenshots attached.",  # prefixes match, as before the change
                     "`npm run build-docs` shows both entries.",  # only the command branch matches these two
                     "`$ make check` is green here.",
                     "Built with `cd docs && make html`.", "`CI=1 npm run lint` is clean.",  # chained / env prefix
                     "`make build; make test` is green.", "`cat out.json | python3 -m json.tool` parses.",
                     "`false || cargo build --release` works.", "`sudo make install` works."):
            self.assertTrue(S.has_testing_evidence(line), line)
        # file and tool names, prose between two spans, and spans whose parts aren't commands
        for line in ("Bumps `yarn.lock` for the new dep.", "Updated `Cargo.toml` to pick up the new dep.",
                     "Adds a `python` binding for the parser.", "The `parse()` helper drops a token.",
                     "Moved `a` go through `b`.", "`int | None` is accepted.", "`a || b` short-circuits."):
            self.assertFalse(S.has_testing_evidence(line), line)

    def test_m_results_told_in_prose_are_evidence(self):
        # bvh-981 PR_DRAFT.md was flagged "no testing evidence" (DRG-105)
        for line in ("The new Workers test builds a torus: on master it fails (array length 180000 instead of 90000), "
                     "here both pass along with the rest of Workers (29/29).",
                     "It fails on main and passes with the change.", "All three cases now pass.",
                     "12/12 pass on the branch.", "Against trunk this throws a RangeError."):
            self.assertTrue(S.has_testing_evidence(line), line)
        for line in ("Rebased against main.", "Pass `transferBuffers: true` to keep the old behaviour.",
                     "Bumps the version to 1/2.", "On master the helper is private.",
                     "It passes the raw buffer to the worker instead of a copy.", "They pass through unchanged.",
                     "Refactor the loader (1/2).", "Split the loader (2/2).",
                     "Rendering fails on main thread when the canvas is detached.",
                     "The recursion fails on the base case when n is 0.", "Add tests for the cache key (2/2).",
                     "Pass the abort signal through to fetch (2/2).",
                     "Make it pass on Windows (2/2)."):
            self.assertFalse(S.has_testing_evidence(line), line)

    def test_m_no_evidence_is_still_flagged(self):
        d = make_repo({"a.txt": "x"})
        text = "Fixes #12.\n\nThe `parse()` helper dropped the last `token` of a line, so use `split()` instead."
        titles = [f["title"] for f in S.check(d, "HEAD", [], "PR_DRAFT.md", text, {})]
        self.assertIn("PR description: no testing evidence", titles)


class TestRouting(unittest.TestCase):
    """Cost routing by change type and the offline replay that gates each rule."""

    def test_change_kind(self):
        for paths in (["README.md"], ["docs/guide.rst", "CHANGELOG"], ["packages/x/README.md", "LICENSE"], ["README.txt", "docs/api.adoc"],
                      ["docs/guides/getting-started.md"], ["docs/user-guide/index.md"], ["doc/prompt-engineering.rst"],
                      ["docs/prompts/system.md"]):   # inside a docs tree, prompt-named prose is documentation
            self.assertEqual(RT.change_kind(paths), "docs", paths)
        # falsifiers: any code file makes it code; nothing changed is not "docs"; docs-looking names that aren't
        for paths in (["README.md", "src/a.js"], [], ["src/docstring.py"], ["docs.js"], ["src/readme_parser.py"],
                      ["assets/logo.png"], ["requirements.txt"], ["CMakeLists.txt"], ["docs/conf.py"],
                      ["docs/examples/demo.py"], ["CLAUDE.md"], ["sub/AGENTS.md"], ["crucible/guides/answering.md"],
                      ["prompts/review.md"], [".github/copilot-instructions.md"], ["improve-prompt.md"],
                      ["SYSTEM_PROMPT.md"], [".claude/skills/x/SKILL.md"], [".claude/commands/x.md"],
                      ["system_prompts/review.md"], ["prompt_templates/a.md"], [".github/instructions/py.md"],
                      ["userguide/x.md"], ["docs/CLAUDE.md"], ["docs/.claude/commands/x.md"],
                      # deliberately conservative: a substring match on the directory errs toward the full pass
                      ["prompt_toolkit/README.md"], ["guidelines/CONTRIBUTING.md"]):
            self.assertEqual(RT.change_kind(paths), "code", paths)

    def test_enabled(self):
        old = os.environ.get("CRUCIBLE_ROUTE")
        try:
            for val, want in (("1", True), ("true", True), ("YES", True), ("", False), ("0", False), ("false", False),
                              ("off", False), ("no", False)):
                os.environ["CRUCIBLE_ROUTE"] = val
                self.assertEqual(RT.enabled(None), want, val)
            os.environ["CRUCIBLE_ROUTE"] = "1"
            self.assertFalse(RT.enabled(False))                   # an explicit argument wins
            os.environ.pop("CRUCIBLE_ROUTE")
            self.assertFalse(RT.enabled(None))
            self.assertTrue(RT.enabled(True))
        finally:
            if old is None:
                os.environ.pop("CRUCIBLE_ROUTE", None)
            else:
                os.environ["CRUCIBLE_ROUTE"] = old

    def test_route(self):
        tiers = ["claude-haiku-5-5", "claude-sonnet-5-5"]
        self.assertEqual(RT.route("code", "claude-opus-5-5", tiers), ("claude-opus-5-5", tiers))
        self.assertEqual(RT.route("docs", "claude-opus-5-5", tiers), ("claude-sonnet-5-5", tiers[:1]))
        # the mid model wrote the change: keep the independent reviewer, still one verification tier
        self.assertEqual(RT.route("docs", "claude-opus-5-5", tiers, ["claude-sonnet-5-5"]),
                         ("claude-opus-5-5", tiers[:1]))

    @staticmethod
    def _store(root, repo, sha, started, findings=(), dropped=(), files=("src/a.js",), answers=None, **extra):
        d = os.path.join(root, repo, sha)
        os.makedirs(d)
        U.write_json(os.path.join(d, "review.json"), dict(
            {"repo": repo, "sha": sha, "base": "b0", "status": "done", "started": started, "inputs": {"draft": "D"},
             "coverage": {"chunks": [{"files": list(files)}]}, "cost_usd": 1.0, "cost_review_usd": 0.7,
             "cost_verify_usd": 0.3, "findings": list(findings), "dropped": list(dropped)}, **extra))
        if answers:
            U.write_json(os.path.join(d, "answers.json"), answers)

    @staticmethod
    def _f(fid, sev, title, cheap, strong=None, **kw):
        tiers = [dict(model="haiku", **cheap)] + ([dict(model="sonnet", **strong)] if strong else [])
        return dict({"id": fid, "source": "review", "severity": sev, "title": title, "file": "src/a.js",
                     "verification": {"tiers": tiers}}, **kw)

    def test_replay_counts_losses_once_at_their_worst(self):
        with tempfile.TemporaryDirectory() as root:
            low_lost = self._f("CR-1", "low", "ruff claim is false", {"keep": False, "severity": "low"},
                               {"keep": True, "severity": "low"})
            med_down = self._f("CR-2", "medium", "cost grows", {"keep": True, "severity": "low"},
                               {"keep": True, "severity": "medium"})
            med_lost = self._f("CR-2", "medium", "cost grows", {"keep": False, "severity": "low"},
                               {"keep": True, "severity": "medium"})
            extra = self._f("CR-3", "low", "noise", {"keep": True, "severity": "low"}, {"keep": False, "severity": "low"})
            not_low = self._f("CR-4", "important", "proposed important", {"keep": True, "severity": "low"},
                              {"keep": False, "severity": "low"})        # dropped: its proposal is known, not low
            settled = self._f("CR-5", "low", "cheap tier was sure", {"keep": True, "severity": "low"})
            self._store(root, "o__p", "s1", "2026-11-05T01", [low_lost, med_down, settled], [extra, not_low])
            self._store(root, "o__p", "s2", "2026-11-05T02", [med_lost], answers={"CR-2": {"disposition": "fixed"}})
            self._store(root, "o__p", "s3", "2026-11-05T03", files=["README.md"])
            self._store(root, "o__p", "s5", "2026-11-05T05", cost_usd=0.25,     # an amend re-reviewed incrementally
                        incremental={"from": "s3", "files": ["src/a.js"], "amended": True})
            self._store(root, "JROtto5__crucible", "s4", "2026-11-05T04",
                        [self._f("CR-9", "important", "self", {"keep": False, "severity": "low"},
                                 {"keep": True, "severity": "important"})])
            r = RT.replay(root)
            self.assertEqual(r["reviews"], 4)                     # crucible's own reviews are left out by default
            lc = r["low_cheap"]
            self.assertEqual(lc["decided"], 3)                    # CR-1, "cost grows" (2 sightings), CR-3
            self.assertEqual(lc["sightings"], 4)
            self.assertEqual(dict(lc["lost"]), {"low": 1, "medium": 1})   # the medium counts once, as lost
            self.assertEqual(dict(lc["downgraded"]), {})
            self.assertEqual(lc["extra_kept"], 1)
            self.assertEqual([t for _, _, t in lc["lost_fixed"]], ["cost grows"])
            self.assertFalse(RT.safe(lc["lost"], lc["downgraded"]))
            self.assertEqual((r["docs"]["reviews"], r["repeat_full"]["reviews"]), (1, 2))
            self.assertEqual(r["amend_incremental"], {"reviews": 1, "cost": 0.25})
            self.assertEqual(r["raw"], 6)
            self.assertEqual(r["dropped"], 2)
            text = RT.replay_report(r)
            self.assertIn("Fails the bar: stays off", text)
            self.assertIn("lost and later fixed by the author: [medium] cost grows", text)
            self.assertIn("Refuted share would go 33% → 50%", text)   # (2 dropped - 1 extra kept + 2 lost) of 6
            self.assertIn("Amended commits re-reviewed incrementally: 1 ($0.25)", text)
            self.assertEqual(RT.replay(root, include_self=True)["low_cheap"]["lost"]["important"], 1)

    def test_replay_counts_a_carried_finding_in_the_round_that_judged_it(self):
        """11-07 exchange: the raw refuted share read 63% because each incremental round re-lists the previous round's
        dropped findings unjudged, and refuted findings ride along forever. Counted where judged it was 50%."""
        with tempfile.TemporaryDirectory() as root:
            refuted = self._f("CR-1", "low", "noise", {"keep": False, "severity": "low"}, {"keep": False, "severity": "low"})
            real = self._f("CR-2", "low", "real", {"keep": True, "severity": "low"}, {"keep": True, "severity": "low"})
            self._store(root, "o__p", "aaaaaaaaaaaa", "2026-11-05T01", [real], [refuted])
            self._store(root, "o__p", "bbbbbbbbbbbb", "2026-11-05T02", [dict(real, carried_from="aaaaaaaaaa")],
                        [dict(refuted, carried_from="aaaaaaaaaa")], incremental={"from": "aaaaaaaaaaaa"})
            # round 3: the refuted one carried again; the real one re-verified (its old carried_from is stale)
            self._store(root, "o__p", "cccccccccccc", "2026-11-05T03",
                        [dict(real, carried_from="aaaaaaaaaa", reverified_from="bbbbbbbbbb")],
                        [dict(refuted, carried_from="bbbbbbbbbb")], incremental={"from": "bbbbbbbbbbbb"})
            r = RT.replay(root)
            self.assertEqual((r["raw"], r["dropped"]), (3, 1))   # round 1: both; round 3: the re-verified one
            self.assertEqual(r["low_cheap"]["sightings"], 3)
            self.assertEqual(r["low_cheap"]["decided"], 2)
            self.assertIn("3 model findings, 1 refuted by verification (33%)", RT.replay_report(r))
            med = self._f("CR-3", "medium", "real medium", {"keep": True, "severity": "medium"})
            self._store(root, "o__q", "dddddddddddd", "2026-11-05T04", [med])
            self._store(root, "o__q", "eeeeeeeeeeee", "2026-11-05T05", [dict(med, carried_from="dddddddddd")],
                        files=["README.md"], incremental={"from": "dddddddddddd", "files": ["README.md"]})
            r = RT.replay(root)
            self.assertEqual(r["docs"]["reviews"], 1)
            self.assertEqual(dict(r["docs"]["at_risk"]), {})     # the docs round only carried the code finding
            # falsifier: a full (non-incremental) round re-judges everything, so nothing in it is a carried copy
            self.assertFalse(RT.carried_here(dict(refuted, carried_from="bbbbbbbbbb"), {"incremental": None}))

    def test_safe_bar(self):
        self.assertTrue(RT.safe({"low": 3}))
        self.assertFalse(RT.safe({"medium": 1}))
        self.assertFalse(RT.safe({}, {"medium": 1}))
        self.assertFalse(RT.safe({"important": 1}))

    def test_run_review_routes_a_docs_round(self):
        for paths, kind in ((("README.md", "docs/use.md"), "docs"), (("README.md", "src/a.py"), "code")):
            with tempfile.TemporaryDirectory() as d:
                repo, home = os.path.join(d, "r"), os.path.join(d, "home")
                env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                           GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
                g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
                os.makedirs(os.path.join(repo, "docs")); os.makedirs(os.path.join(repo, "src"))
                g("init", "-q", "-b", "main")
                for p in paths:
                    open(os.path.join(repo, p), "w").write("old\n")
                g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
                for p in paths:
                    open(os.path.join(repo, p), "w").write("old\nnew line\n")
                g("commit", "-qam", "change")
                calls = []

                def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                    calls.append((model, "findings" in schema["properties"]))
                    if "findings" in schema["properties"]:
                        return {"summary": "s", "findings": [
                            {"severity": "low", "file": paths[0], "line": 2, "title": "unclear sentence", "problem": "p",
                             "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "f"}]}, 0.01
                    # unsure: without routing this escalates to the strong tier
                    return {"keep": True, "severity": "low", "method": "read", "actions": "a", "evidence": "e",
                            "confidence": "medium"}, 0.001

                olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
                V.HOME = U.HOME = home
                os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
                V.claude = fake
                try:
                    r = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True, route=True,
                                                              author="claude-haiku-5-5", log=lambda *_: None), "review.json"))
                finally:
                    V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                    if olds[3] is None:
                        os.environ.pop("CRUCIBLE_CACHE", None)
                    else:
                        os.environ["CRUCIBLE_CACHE"] = olds[3]
                self.assertEqual(r["status"], "done", r.get("reason"))
                self.assertEqual(r["route"]["kind"], kind)
                reviewers = [m for m, is_review in calls if is_review]
                verifiers = [m for m, is_review in calls if not is_review]
                f = r["findings"][0]
                self.assertEqual(f["proposed_severity"], "low")
                self.assertEqual(f["verification"]["tiers"][0]["cost"], 0.001)
                if kind == "docs":
                    self.assertEqual((reviewers, verifiers), (["claude-sonnet-5-5"], ["claude-haiku-5-5"]))
                    self.assertEqual(r["review_model"], "claude-sonnet-5-5")
                else:                                         # code keeps the full pipeline
                    self.assertEqual(reviewers, ["claude-opus-5-5"])
                    self.assertEqual(verifiers, ["claude-haiku-5-5", "claude-sonnet-5-5"])


    def test_routed_docs_round_still_rechecks_carried_findings(self):
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            os.makedirs(os.path.join(repo, "src"))
            g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); w("README.md", "# r\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("src/a.js", "export const a = 1;\nexport const b = () => 2;\n"); g("commit", "-qam", "add b")
            calls = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                recheck = "changed since then" in prompt
                calls.append((model, "findings" in schema["properties"], recheck))
                if "findings" in schema["properties"]:
                    return {"summary": "s", "findings": [] if "src/a.js" not in prompt else [
                        {"severity": "medium", "file": "src/a.js", "line": 2, "title": "b is undocumented in the README",
                         "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w",
                         "fix": "f"}]}, 0.01
                return {"keep": not recheck, "severity": "medium", "method": "read", "actions": "a",
                        "evidence": "README now documents b" if recheck else "e", "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            try:
                V.run_review(repo, "main", offline=True, skip_checks=True, route=True, log=lambda *_: None)
                w("README.md", "# r\n\n`b()` returns 2.\n"); g("commit", "-qam", "document b")   # docs-only round
                calls.clear()
                r = U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True, route=True,
                                                          log=lambda *_: None), "review.json"))
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]
            self.assertEqual(r["status"], "done", r.get("reason"))
            self.assertEqual(r["route"]["kind"], "docs")
            self.assertEqual(r["incremental"]["carried"], 1)
            self.assertIn(("claude-haiku-5-5", False, True), calls)            # the carried finding was re-checked
            self.assertEqual([f["title"] for f in r["dropped"]], ["b is undocumented in the README"])

class TestStats(unittest.TestCase):
    """`crucible stats`: one unique finding however many rounds showed it; latest answer wins."""
    @staticmethod
    def _store(root, repo, sha, findings=(), dropped=(), answers=None, cost=1.0):
        d = os.path.join(root, repo, sha)
        os.makedirs(d)
        U.write_json(os.path.join(d, "review.json"), {"repo": repo, "sha": sha, "status": "done", "cost_usd": cost,
                                                      "findings": list(findings), "dropped": list(dropped)})
        if answers:
            U.write_json(os.path.join(d, "answers.json"), answers)

    @staticmethod
    def _f(fid, title, sev="low", source="review"):
        return {"id": fid, "title": title, "severity": sev, "source": source, "file": "a.js", "line": 1}

    def test_dedupes_carried_ids_and_amended_rereviews(self):
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            # round 1: two findings + one dropped; a scanner finding never counts
            self._store(root, "o__p", "s1", [self._f("CR-1", "Off-by-one in loop", "medium"),
                                             self._f("CR-2", "No test for clamp"), self._f("SC-1", "TODO", source="scanner")],
                        [self._f("CR-3", "Style nit")], answers={"CR-1": {"disposition": "fixed", "at": "2026-11-05T04"}})
            # round 2 (incremental): CR-1 carried with its id; its answer here is older than round 1's, so it loses
            # (answers are re-dated when edited by hand); CR-3 now kept
            self._store(root, "o__p", "s2", [self._f("CR-1", "Off-by-one in loop", "medium"), self._f("CR-3", "Style nit")],
                        answers={"CR-1": {"disposition": "refuted", "at": "2026-11-05T02"}})
            # round 3 (amended commit, full re-review): same title, new id, title differs only in case/punctuation
            self._store(root, "o__p", "s3", [self._f("CR-9", "no test for clamp.")],
                        answers={"CR-9": {"disposition": "deferred", "at": "2026-11-05T03"}})
            # the same title in another project is a different finding; always dropped there
            self._store(root, "o__q", "t1", dropped=[self._f("CR-5", "No test for clamp")])
            self._store(root, "JROtto5__crucible", "c1", [self._f("CR-7", "self")])
            self._store(root, "o__p", "s4", [self._f("CR-8", "x")])
            self._store(root, "o__my__lib", "m1", dropped=[self._f("CR-6", "y")])   # a repo name with "__"
            os.remove(os.path.join(root, "o__p", "s4", "review.json"))     # an unfinished review dir is ignored
            s = ST.collect(root)
            o = s["overall"]
            self.assertEqual((o["unique"], o["kept"], o["dropped"]), (5, 3, 2))
            self.assertEqual((o["fixed"], o["deferred"], o["refuted"], o["unanswered"]), (1, 1, 0, 1))
            self.assertEqual(dict(o["kept_by_severity"]), {"medium": 1, "low": 2})
            self.assertEqual((o["reviews"], o["cost"]), (5, 5.0))
            self.assertEqual(sorted(s["projects"]), ["o__my__lib", "o__p", "o__q"])
            self.assertEqual(ST.held_up(o), (2, 2))
            self.assertIsNone(ST.held_up(s["projects"]["o__q"]))
            self.assertEqual(ST.collect(root, include_self=True)["overall"]["unique"], 6)
            self.assertEqual(list(ST.collect(root, project="o/q")["projects"]), ["o__q"])
            text = ST.report(s)
            self.assertIn("o/p", text)
            self.assertIn("2/2 (100%)", text)
            self.assertIn("verification kept 3 (60%) and dropped 2", text)
            self.assertIn("o/my__lib ", text)
            self.assertIn("1 of 3 kept are unanswered", text)
            self.assertEqual(json.loads(ST.to_json(s))["overall"]["kept_by_severity"], {"medium": 1, "low": 2})

    def test_dropped_then_touched_counts_each_drop_once(self):
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            self._store(root, "o__p", "s1", dropped=[self._f("CR-1", "a"), self._f("CR-2", "b")])
            self.assertIn("Dropped then touched: not recorded", ST.report(ST.collect(root)))
            stamp = lambda fid, hit: {"id": fid, "file": "a.js", "line": 1, "title": fid, "later_touched": hit}
            # round 2 sees both drops untouched (they carry); round 3 sees CR-1 touched: one drop, touched once
            for sha, pd in (("s2", [stamp("CR-1", False), stamp("CR-2", False)]), ("s3", [stamp("CR-1", True)])):
                self._store(root, "o__p", sha, dropped=[self._f("CR-2", "b")])
                rp = os.path.join(root, "o__p", sha, "review.json")
                U.write_json(rp, dict(U.read_json(rp), incremental={"from": "s1", "prior_dropped": pd}))
            o = ST.collect(root)["overall"]
            self.assertEqual((o["prior_dropped"], o["later_touched"]), (2, 1))
            self.assertIn("Dropped then touched: 1 of 2 verifier drops", ST.report(ST.collect(root)))
            self.assertIn("too few to quote", ST.report(ST.collect(root)))
            self.assertEqual(json.loads(ST.to_json(ST.collect(root)))["overall"]["later_touched"], 1)
            quotable = ST.later_touched_line({"prior_dropped": ST.QUOTE_N, "later_touched": 3})
            self.assertIn(f"3 of {ST.QUOTE_N} verifier drops", quotable)
            self.assertNotIn("too few", quotable)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as home:
            self._store(os.path.join(home, "reviews"), "o__p", "s1", [self._f("CR-1", "t")])
            out = subprocess.run([sys.executable, "-m", "crucible", "stats", "--json"], capture_output=True, text=True,
                                 env=dict(os.environ, CRUCIBLE_HOME=home), cwd=os.path.dirname(os.path.dirname(__file__)))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout)["overall"]["unique"], 1)


class TestStatsWindow(unittest.TestCase):
    """The peer reviewer exchange 2026-11-07: a query over a store that stopped being written returns zero rows, and "0 reviews"
    reads as a quiet day. `stats --since` reports what it read and says "no data" instead of printing zeros."""
    @staticmethod
    def _store(root, sha, finished, findings=(), answers=None, cost=1.0, repo="o__p"):
        TestStats._store(root, repo, sha, findings, answers=answers, cost=cost)
        p = os.path.join(root, repo, sha, "review.json")
        rev = U.read_json(p)
        rev.update(finished or {})
        U.write_json(p, rev)

    def test_window_counts_only_rounds_in_it_and_keeps_older_answers(self):
        from crucible import stats as ST
        f = TestStats._f
        with tempfile.TemporaryDirectory() as root:
            # CR-1 raised and answered before the window, carried into it: it counts, with its old answer
            self._store(root, "s1", {"finished": "2026-11-06T10:00:00"}, [f("CR-1", "a")],
                        answers={"CR-1": {"disposition": "fixed", "at": "2026-11-06T11"}})
            self._store(root, "s2", {"finished": "2026-11-07T06:00:00"}, [f("CR-1", "a"), f("CR-2", "b")], cost=2.0)
            self._store(root, "s3", {"started": "2026-11-07T09:00:00"}, [f("CR-3", "c")], cost=0.5)  # no "finished"
            self._store(root, "s0", None, [f("CR-0", "z")])                                         # legacy, undated
            s = ST.collect(root, since="2026-11-07T05:15:00")
            o, w = s["overall"], s["window"]
            self.assertEqual((o["reviews"], o["cost"], o["unique"], o["fixed"], o["unanswered"]), (2, 2.5, 3, 1, 2))
            self.assertEqual(w, {"since": "2026-11-07T05:15:00", "until": None, "project": None, "stored": 4, "undated": 1,
                                 "newest": "2026-11-07T09:00:00", "in_window": 2, "builds": {"unstamped": 2}, "verdicts": {"none": 2},
                                 "no_work": [], "partial": [], "unreadable": [],
                                 "failed": {"started": None, "rows": [], "unreadable": 0}})
            self.assertEqual(ST.collect(root)["overall"]["reviews"], 4)                  # no window: everything
            text = ST.report(s)
            self.assertIn("Window: reviews finished since 2026-11-07 05:15:00: 2 of 4.", text)
            self.assertIn("Read 4 finished reviews, 1 undated; the newest is from 2026-11-07 09:00.", text)
            self.assertIn("Held up: 1/1 = 100% (Wilson 95% 21%-100%; n=1 < 60, too few to quote", text)
            self.assertIn("Cost per held-up finding: $2.50", text)
            j = json.loads(ST.to_json(s))
            self.assertTrue(j["answered"])
            self.assertEqual((j["held_up"]["held"], j["held_up"]["answered"], j["held_up"]["quotable"]), (1, 1, False))

    def test_cost_and_wall_time_tail_next_to_the_mean(self):
        """The peer reviewer 12-13: a median (or the table's mean) alone reads healthy while the tail is the problem. stats prints
        cost and wall time per review as median, p90 and max, names the max review, never quotes a p90 under 10
        reviews, and counts a review without both times apart instead of as 0 s."""
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            for i in range(9):          # nine 2-minute $0.40 reviews
                self._store(root, f"s{i}", {"started": f"2026-12-12T0{i}:00:00", "finished": f"2026-12-12T0{i}:02:00"},
                            cost=0.40)
            text = ST.report(ST.collect(root))
            self.assertIn("p90 not quoted (n=9 < 10)", text)
            self._store(root, "big", {"started": "2026-12-12T10:00:00", "finished": "2026-12-12T10:30:05"}, cost=4.80)
            self._store(root, "old", {"finished": "2026-12-12T11:00:00"}, cost=0.40)         # no start time
            s = ST.collect(root)
            sp = s["spread"]
            self.assertEqual((sp["cost_usd"]["n"], sp["cost_usd"]["median"], sp["cost_usd"]["max"]), (11, 0.40, 4.80))
            self.assertEqual(sp["cost_usd"]["p90"], 0.40)              # nearest rank: the 10th of 11
            self.assertEqual(sp["cost_usd"]["max_at"], "o/p @ big")
            self.assertEqual((sp["wall_s"]["n"], sp["wall_s"]["median"], sp["wall_s"]["max"]), (10, 120.0, 1805.0))
            self.assertEqual(sp["wall_untimed"], 1)
            text = ST.report(s)
            self.assertIn("Per review (n=11; the $/rev column is the mean): cost median $0.40, p90 $0.40, max $4.80 "
                          "(o/p @ big); wall time median 2m00s, p90 2m00s, max 30m05s (o/p @ big); 1 without a "
                          "usable start and finish time left out of wall time.", text)
            self.assertIn("  $0.80  ", text)                           # the mean column: twice the median here
            self.assertEqual(json.loads(ST.to_json(s))["spread"]["cost_usd"]["max"], 4.8)
        self.assertEqual(ST._tail([]), {"n": 0})
        self.assertEqual(ST._seconds({"started": "x", "finished": "2026-12-12T10:00:00"}), None)

    def test_stats_counts_the_stored_verdict(self):
        """Check-ins to the peer reviewer quoted GREEN by reading review.json by hand; stats now counts the stored `verdict` per
        window, and a review without the field (stored before 377bc85, or holding junk) is counted apart, never as
        GREEN or NOT_GREEN."""
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            for sha, v in (("g1", "GREEN"), ("g2", "GREEN"), ("n1", "NOT_GREEN"), ("old", None), ("junk", 7)):
                self._store(root, sha, dict({"finished": "2026-12-13T08:00:00"}, **({"verdict": v} if v else {})))
            self._store(root, "early", {"finished": "2026-12-12T08:00:00", "verdict": "NOT_GREEN"})
            s = ST.collect(root, since="2026-12-13")
            self.assertEqual(s["window"]["verdicts"], {"GREEN": 2, "NOT_GREEN": 1, "none": 2})
            self.assertIn("Stored verdict: 2 GREEN, 1 NOT_GREEN, 2 without the field", ST.report(s))
            self.assertEqual(json.loads(ST.to_json(s))["window"]["verdicts"]["GREEN"], 2)
            # stats reads only done reviews, and a done review never stores FAILED (failures are on the Failed line),
            # so a FAILED value here is junk and counts as "without", like any other value
            self._store(root, "f1", {"finished": "2026-12-13T09:00:00", "verdict": "FAILED"})
            self.assertIn("1 NOT_GREEN, 3 without", ST.report(ST.collect(root, since="2026-12-13")))

    def test_failed_reviews_survive_a_later_round_and_show_in_stats(self):
        """review.json keeps only a commit's last round, so a failure retried to `done` vanished from the store (the peer reviewer
        12-12 asked for FAILED per ET day; 1,138 stored reviews all read `done`). failures.jsonl only grows: a failed
        round stays counted after the retry, the window splits it like any review, and before the record starts the
        count is "not recorded", never 0."""
        from crucible import stats as ST
        from crucible.util import record_review_outcome
        f = TestStats._f
        with tempfile.TemporaryDirectory() as home:
            root = os.path.join(home, "reviews")
            os.makedirs(root)
            self._store(root, "s1", {"finished": "2026-12-12T00:10:00"}, [f("CR-1", "a")], cost=1.0)
            self.assertIn("Failed: not recorded", ST.report(ST.collect(root)))
            record_review_outcome(home, "o__p", "s1", {"status": "failed", "reason": "empty diff"})
            record_review_outcome(home, "o__p", "s1", {"status": "done"})          # the retry: no new line, nothing erased
            record_review_outcome(home, "o__crucible", "s9", {"status": "failed", "reason": "self"})
            lines = [json.loads(x) for x in open(os.path.join(root, "failures.jsonl"))]
            self.assertEqual(len(lines), 3)                                         # started + two failures
            self.assertIn("started", lines[0])
            text = ST.report(ST.collect(root))
            self.assertIn('Failed: 1 review (record since', text)
            self.assertIn('e.g. "empty diff"', text)
            self.assertIn("are not recorded.", text)                                # no --since: earlier ones unknown
            self.assertIn("Failed: 2 reviews", ST.report(ST.collect(root, include_self=True)))
            later = ST.collect(root, since="2999-01-01T00:00:00")
            self.assertTrue(ST.report(later).startswith("No data"))
            self.assertIn("Failed: 0 reviews (record since", ST.report(later))        # a real zero once the record covers it
            self.assertNotIn("not recorded", ST.report(later))

    def test_unreadable_records_are_counted_skips_not_a_crash(self):
        """The peer reviewer 12-12: one bad item in a loop is a logged skip, never a stop. A review.json holding a list, or a
        failures.jsonl line holding a number, raised and stopped `stats`; a cut-short review.json was dropped silently,
        so a store of broken records printed "No data ... nothing was stored". Each is now skipped and counted."""
        from crucible import stats as ST
        f = TestStats._f
        with tempfile.TemporaryDirectory() as root:
            self._store(root, "s1", {"finished": "2026-12-12T00:10:00"}, [f("CR-1", "a")], cost=1.0)
            self.assertIn("Unreadable records: none", ST.report(ST.collect(root)))
            for sha, body in (("s2", "[1]"), ("s3", '{"status": "done",'), ("s4", "")):
                os.makedirs(os.path.join(root, "o__p", sha))
                with open(os.path.join(root, "o__p", sha, "review.json"), "w") as fh:
                    fh.write(body)
            with open(os.path.join(root, "o__p", "s1", "answers.json"), "w") as fh:
                fh.write('{"CR-1": "fixed"}')                     # an object, but an answer that isn't one: skipped
            with open(os.path.join(root, U.FAILURES), "w") as fh:
                fh.write('{"started": "2026-12-12T00:00:00"}\n5\n{"repo": "o__p", "sha": "s9", "time": "2026-12-12T01:00:00",'
                         ' "reason": "limit"}\n\n')
            s = ST.collect(root)
            self.assertEqual((s["overall"]["reviews"], s["overall"]["unique"], s["overall"]["unanswered"]), (1, 1, 1))
            self.assertEqual(sorted(s["window"]["unreadable"]),
                             [os.path.join("o__p", x, "review.json") for x in ("s2", "s3", "s4")])
            self.assertEqual(s["window"]["failed"]["unreadable"], 1)          # the blank line is not counted
            text = ST.report(s)
            self.assertIn("Failed: 1 review", text)
            self.assertIn("Unreadable records: 3 files, e.g. o__p/s2/review.json; 1 failure line. Skipped", text)
            with open(os.path.join(root, "o__p", "s1", "answers.json"), "w") as fh:
                fh.write("[]")                                    # not an object: the whole file is counted
            self.assertIn(os.path.join("o__p", "s1", "answers.json"), ST.collect(root)["window"]["unreadable"])
            os.remove(os.path.join(root, "o__p", "s1", "review.json"))
            empty = ST.collect(root)
            self.assertTrue(ST.report(empty).startswith("No data"))            # only broken records left: say so
            self.assertIn("Unreadable records: 3 files", ST.report(empty))
            self.assertEqual(json.loads(ST.to_json(empty))["window"]["unreadable"][0], os.path.join("o__p", "s2", "review.json"))
            # self-review CR-ed856072: files are scoped by their project folder, like any review
            for repo in ("x__y", "me__crucible"):
                os.makedirs(os.path.join(root, repo, "s1"))
                with open(os.path.join(root, repo, "s1", "review.json"), "w") as fh:
                    fh.write("[]")
            self.assertEqual(len(ST.collect(root, project="o/p")["window"]["unreadable"]), 3)
            self.assertEqual(ST.collect(root, project="x/y")["window"]["unreadable"], [os.path.join("x__y", "s1", "review.json")])
            self.assertEqual(len(ST.collect(root)["window"]["unreadable"]), 4)                  # no me__crucible
            self.assertEqual(len(ST.collect(root, include_self=True)["window"]["unreadable"]), 5)
            self.assertEqual(ST.collect(root, project="x/y")["window"]["failed"]["unreadable"], 1)  # no project: every scope
            # never a crash on failures.jsonl: a bad byte inside a string is replaced and its row kept; a line that is not
            # JSON at all is counted unreadable; a non-string repo/time is compared as text and kept as written in the row
            with open(os.path.join(root, U.FAILURES), "ab") as fh:
                fh.write(b'{"repo": "o__p", "time": "\xff"}\n\xff\xfe\n{"repo": 5, "time": 7, "reason": "x"}\n')
            w = ST.collect(root)["window"]
            self.assertEqual(w["failed"]["unreadable"], 2)
            self.assertEqual([(r["repo"], r["time"]) for r in w["failed"]["rows"][1:]], [("o__p", "\ufffd"), (5, 7)])

    def test_run_review_records_a_failed_round_that_a_retry_does_not_erase(self):
        """Self-review CR-b1f76d57: the hook in run_review, end to end. A round that raises mid-review ends `failed`;
        a --force retry of the same commit ends `done` and rewrites review.json, but failures.jsonl keeps the failed
        round."""
        from unittest import mock
        from crucible import stats as ST
        repo = make_repo({"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
        parse, state = V.diff_mod.parse, {"fail": True}

        def flaky_parse(text):
            if state["fail"]:
                raise RuntimeError("disk read cut short")
            return parse(text)

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                return {"summary": "ok", "findings": []}, 0.01
            return {"keep": True, "severity": "low", "method": "read", "actions": "", "evidence": "", "confidence": "high"}, 0
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                mock.patch.object(V, "claude", fake), mock.patch.object(V.diff_mod, "parse", flaky_parse), \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            self.assertEqual(U.read_json(os.path.join(d, "review.json"))["reason"], "RuntimeError: disk read cut short")
            state["fail"] = False
            d2 = V.run_review(repo, "main", force=True, fresh=True, offline=True, skip_checks=True, log=lambda *_: None)
            self.assertEqual(d2, d)
            self.assertEqual(U.read_json(os.path.join(d, "review.json"))["status"], "done")
        rows = [json.loads(x) for x in open(os.path.join(home, "reviews", U.FAILURES))]
        self.assertEqual(len([r for r in rows if "started" not in r]), 1)
        self.assertIn("Failed: 1 review", ST.report(ST.collect(os.path.join(home, "reviews"))))
        shutil.rmtree(home, ignore_errors=True)

    def test_stored_review_carries_its_verdict(self):
        """Check-in 2026-12-12 18:00 ET: review.json had no verdict field, so check-ins cited a SHA chain. The stored
        record now carries the verdict `crucible answer` would print at that moment: FAILED for a failed round, and
        for a done one the same verdict() rule (here GREEN: no findings, full coverage)."""
        from unittest import mock
        repo = make_repo({"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
        parse, state = V.diff_mod.parse, {"fail": True}

        def flaky_parse(text):
            if state["fail"]:
                raise RuntimeError("cut short")
            return parse(text)

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                return {"summary": "ok", "findings": []}, 0.01
            return {"keep": True, "severity": "low", "method": "read", "actions": "", "evidence": "", "confidence": "high"}, 0
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                mock.patch.object(V, "claude", fake), mock.patch.object(V.diff_mod, "parse", flaky_parse), \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            self.assertEqual(U.read_json(os.path.join(d, "review.json"))["verdict"], "FAILED")
            state["fail"] = False
            V.run_review(repo, "main", force=True, fresh=True, offline=True, skip_checks=True, log=lambda *_: None)
            rev = U.read_json(os.path.join(d, "review.json"))
            self.assertEqual(rev["verdict"], V.verdict(rev, {})[0])
            self.assertEqual(rev["verdict"], "GREEN")
        shutil.rmtree(home, ignore_errors=True)

    def test_stored_verdict_counts_carried_answers_and_survives_a_bad_record(self):
        """Self-review CR-485af4f7: the stored verdict is computed after carry_forward, so a refuted answer carried
        into the next round makes that round's stored verdict GREEN (it is NOT_GREEN while unanswered). And when
        verdict() raises on a record, the review is still written, with no `verdict` and a log line."""
        from unittest import mock
        repo = make_repo({"app.py": "x = 1\n", "b.py": "y = 1\n"}, {"app.py": "x = 2\n"})

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                return {"summary": "s", "findings": [
                    {"severity": "low", "file": "app.py", "line": 1, "title": "x is a magic number", "problem": "p",
                     "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "name it"}]}, 0
            return {"keep": True, "severity": "low", "method": "read", "actions": "a", "evidence": "e", "confidence": "high"}, 0
        home, logs = tempfile.mkdtemp(prefix="crucible-home-"), []
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake), \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
            run = lambda **kw: V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True, log=logs.append, **kw)
            d1 = run()
            r1 = U.read_json(os.path.join(d1, "review.json"))
            self.assertEqual((len(r1["findings"]), r1["verdict"]), (1, "NOT_GREEN"))
            U.write_json(os.path.join(d1, "answers.json"), {r1["findings"][0]["id"]: {"disposition": "refuted", "note": "n"}})
            open(os.path.join(repo, "b.py"), "w").write("y = 2\n")             # elsewhere: app.py's line is untouched
            sh(repo, "git", "commit", "-qam", "b")
            d2 = run()
            r2 = U.read_json(os.path.join(d2, "review.json"))
            self.assertEqual(r2["carried_answers"], [r1["findings"][0]["id"]])
            self.assertEqual(r2["verdict"], "GREEN")
            with mock.patch.object(V, "verdict", side_effect=KeyError("coverage")):
                d3 = run(force=True, fresh=True)
            r3 = U.read_json(os.path.join(d3, "review.json"))
            self.assertEqual(r3["status"], "done")
            self.assertNotIn("verdict", r3)
            self.assertTrue(any("couldn't compute the stored verdict: KeyError" in str(x) for x in logs))
        shutil.rmtree(home, ignore_errors=True)

    def test_failed_line_window_before_the_record_and_a_row_without_reason(self):
        """Self-review CR-fb84dc3c: a window that ends at or before the record's start is unknown, not "Failed: 0";
        one that straddles it counts and says what's missing. CR-cfe520e9: a row with no reason still prints."""
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, U.FAILURES), "w") as fh:
                fh.write('{"started": "2026-12-12T00:10:00"}\n{"repo": "o__p", "sha": "s1", "time": "2026-12-12T05:00:00"}\n')
            line = lambda **kw: ST.failed_line(ST.collect(root, **kw)["window"])
            self.assertEqual(line(since="2026-12-11T00:00:00", until="2026-12-12T00:00:00"),
                             "Failed: not recorded (this window ends before the failure record starts, 2026-12-12 00:10).")
            self.assertTrue(line(until="2026-12-12T00:10:00").startswith("Failed: not recorded"))   # ends at the start
            straddle = line(since="2026-12-11T00:00:00", until="2026-12-13T00:00:00")
            self.assertTrue(straddle.startswith('Failed: 1 review (record since 2026-12-12 00:10, e.g. "?").'), straddle)
            self.assertIn("Failures before 2026-12-12 00:10 are not recorded.", straddle)
            self.assertNotIn("not recorded", line(since="2026-12-12T00:10:00", until="2026-12-13T00:00:00"))

    def test_an_unwritable_failure_record_does_not_fail_the_review(self):
        """Self-review CR-d87d6cb4: the failure record is written after review.json; an OSError there (here
        failures.jsonl is a directory) is logged, and run_review still updates the branch history and returns."""
        from unittest import mock
        repo = make_repo({"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})

        def broken_parse(text):
            raise RuntimeError("parse failed")

        def fake(prompt, model, schema, cwd, *a, **kw):
            if "findings" in schema["properties"]:
                return {"summary": "ok", "findings": []}, 0.01
            return {"keep": True, "severity": "low", "method": "read", "actions": "", "evidence": "", "confidence": "high"}, 0
        home, logged = tempfile.mkdtemp(prefix="crucible-home-"), []
        os.makedirs(os.path.join(home, "reviews", U.FAILURES))
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                mock.patch.object(V, "claude", fake), mock.patch.object(V.diff_mod, "parse", broken_parse), \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=logged.append)
            self.assertEqual(U.read_json(os.path.join(d, "review.json"))["status"], "failed")
            self.assertTrue(U.read_json(os.path.join(U.project_dir(os.path.basename(os.path.dirname(d))), "branches.json")))
        self.assertTrue(any("couldn't append to the failure record" in str(x) for x in logged))
        shutil.rmtree(home, ignore_errors=True)

    def test_until_splits_days_exactly(self):
        """The peer reviewer 12-10 asked for per-day rows; differencing two --since windows was off by findings repeated across
        days. --since D --until D+1 is exactly day D: back-to-back days share no review, and undated ones are out."""
        from crucible import stats as ST
        f = TestStats._f
        with tempfile.TemporaryDirectory() as root:
            self._store(root, "s1", {"finished": "2026-12-08T23:59:59"}, [f("CR-1", "a")], cost=1.0)
            self._store(root, "s2", {"finished": "2026-12-09T00:00:00"}, [f("CR-1", "a"), f("CR-2", "b")], cost=2.0)
            self._store(root, "s3", {"finished": "2026-12-09T18:00:00"}, [f("CR-3", "c")], cost=4.0)
            self._store(root, "s4", {"finished": "2026-12-10T00:00:00"}, [f("CR-4", "d")], cost=8.0)
            self._store(root, "s0", None, [f("CR-0", "z")])                                         # undated
            day = ST.collect(root, since="2026-12-09T00:00:00", until="2026-12-10T00:00:00")
            o, w = day["overall"], day["window"]
            self.assertEqual((o["reviews"], o["cost"], o["unique"]), (2, 6.0, 3))       # s2 + s3; CR-1 counts here too
            self.assertEqual((w["since"], w["until"], w["in_window"], w["stored"]),
                             ("2026-12-09T00:00:00", "2026-12-10T00:00:00", 2, 5))
            days = [ST.collect(root, since=a, until=b)["overall"]["reviews"]
                    for a, b in (("2026-12-08", "2026-12-09"), ("2026-12-09", "2026-12-10"), ("2026-12-10", "2026-12-11"))]
            self.assertEqual(days, [1, 2, 1])                                     # every dated review once, none twice
            self.assertEqual(ST.collect(root, until="2026-12-09T00:00:00")["overall"]["reviews"], 1)   # undated out
            text = ST.report(day)
            self.assertIn("Window: reviews finished since 2026-12-09 00:00:00 and before 2026-12-10 00:00:00: 2 of 5.",
                          text)
            self.assertIn("Window: reviews finished before 2026-12-09 00:00:00: 1 of 5.",
                          ST.report(ST.collect(root, until="2026-12-09T00:00:00")))
            empty = ST.collect(root, until="2026-12-01")
            self.assertTrue(ST.report(empty).startswith("No data: no finished review before 2026-12-01."), ST.report(empty))
            self.assertFalse(json.loads(ST.to_json(empty))["answered"])
            self.assertEqual(day["metered"]["reviews"], ST.collect(root, since="2026-12-09", until="2026-12-10",
                                                                   metered_only=True)["overall"]["reviews"])

    def test_answers_on_style_findings_are_shown_not_dropped(self):
        """ZERO-CHECK 12-11: a refuted style finding was left out of stats silently. It stays out of the held
        figure but gets its own footer line; model findings' counts are unchanged."""
        from crucible import stats as ST
        f = TestStats._f
        with tempfile.TemporaryDirectory() as root:
            self._store(root, "s1", {"finished": "2026-12-10T20:00:00"},
                        [f("CR-1", "a"), f("ST-1", "trailing space", source="style"), f("SC-1", "todo", source="scanner")],
                        answers={"ST-1": {"disposition": "refuted", "at": "2026-12-10T20:08"},
                                 "CR-1": {"disposition": "fixed", "at": "2026-12-10T20:09"}})
            s = ST.collect(root, since="2026-12-10", until="2026-12-11")
            o = s["overall"]
            self.assertEqual((o["unique"], o["fixed"], o["refuted"]), (1, 1, 0))      # model figures unchanged
            self.assertEqual(o["other_answers"], {"style": {"refuted": 1}})
            text = ST.report(s)
            self.assertIn("Answers on non-model findings, not in the held figure: style refuted 1.", text)
            self.assertEqual(json.loads(ST.to_json(s))["overall"]["other_answers"], {"style": {"refuted": 1}})
            quiet = ST.collect(root, since="2026-12-10", until="2026-12-11", project="nope")
            self.assertTrue(ST.report(quiet).startswith("No data"))

    def test_answers_on_rule_and_unsourced_findings_and_none_line(self):
        """Self-review CR-77806e89 on df77bdd: the footer's other branches. A review-source finding verified by a
        rule counts as "rule", a finding with no source as "?", and a window whose only answers are on model
        findings prints the "none in this window" line."""
        from crucible import stats as ST
        f = TestStats._f
        with tempfile.TemporaryDirectory() as root:
            rule = dict(f("RU-1", "pinned version"), verification={"method": "rule"})
            bare = f("NS-1", "no source")
            del bare["source"]
            self._store(root, "s1", {"finished": "2026-12-10T20:00:00"}, [f("CR-1", "a"), rule, bare],
                        answers={"RU-1": {"disposition": "deferred", "at": "2026-12-10T20:08"},
                                 "NS-1": {"disposition": "fixed", "at": "2026-12-10T20:09"}})
            o = ST.collect(root, since="2026-12-10", until="2026-12-11")["overall"]
            self.assertEqual(o["unique"], 1)                                         # only CR-1 is the reviewer's
            self.assertEqual(o["other_answers"], {"?": {"fixed": 1}, "rule": {"deferred": 1}})
            self.assertIn("not in the held figure: ? fixed 1; rule deferred 1.", ST.other_answers_line(o))
            self._store(root, "s2", {"finished": "2026-12-11T20:00:00"}, [f("CR-2", "b")],
                        answers={"CR-2": {"disposition": "fixed", "at": "2026-12-11T20:09"}})
            day2 = ST.collect(root, since="2026-12-11", until="2026-12-12")
            self.assertEqual(day2["overall"]["other_answers"], {})
            self.assertIn("Answers on non-model findings (style/scanner/rule): none in this window; not in the held "
                          "figure.", ST.report(day2))

    def test_empty_window_is_no_data_not_zero(self):
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            self._store(root, "s1", {"finished": "2026-11-06T10:00:00"}, [TestStats._f("CR-1", "a")])
            s = ST.collect(root, since="2026-11-08")
            text = ST.report(s)
            self.assertTrue(text.startswith("No data: no finished review since 2026-11-08."), text)
            self.assertIn("the newest is from 2026-11-06 10:00", text)
            self.assertNotIn("overall", text)                         # no table of zeros
            j = json.loads(ST.to_json(s))
            self.assertEqual((j["answered"], j["overall"], j["window"]["in_window"]), (False, None, 0))
            # an empty store says so too
            self.assertIn("newest is from never", ST.report(ST.collect(os.path.join(root, "none"))))
            # a --project that matches nothing names the project, not the whole store
            text = ST.report(ST.collect(root, project="o/typo"))
            self.assertTrue(text.startswith("No data: no finished review of o/typo stored. Read 0 finished reviews of o/typo;"), text)
            self.assertIn("nothing here was reviewed", text)
            self.assertIn("Read 1 finished review of o/p; the newest", ST.report(ST.collect(root, project="o/p")))

    def test_quote_bar_boundary(self):
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            for i in range(60):
                self._store(root, f"s{i}", {"finished": "2026-11-07T06:00:00"}, [TestStats._f(f"CR-{i}", f"t{i}")],
                            answers={f"CR-{i}": {"disposition": "fixed" if i % 5 else "refuted", "at": "x"}})
            s = ST.collect(root)
            self.assertNotIn("too few to quote", ST.report(s))                 # n = 60: quotable
            self.assertTrue(json.loads(ST.to_json(s))["held_up"]["quotable"])
            os.remove(os.path.join(root, "o__p", "s0", "review.json"))         # n = 59: not
            s = ST.collect(root)
            self.assertIn("n=59 < 60, too few to quote", ST.report(s))
            self.assertFalse(json.loads(ST.to_json(s))["held_up"]["quotable"])

    def test_wilson(self):
        from crucible import stats as ST
        lo, hi = ST.wilson(53, 64)                       # the 11-07 exchange note's figure: 83% is really 72-90%
        self.assertEqual((round(lo, 2), round(hi, 2)), (0.72, 0.90))
        self.assertIsNone(ST.wilson(0, 0))
        self.assertEqual(ST.wilson(5, 5)[1], 1.0)
        self.assertEqual(ST.wilson(0, 5)[0], 0.0)

    def test_cli_since(self):
        with tempfile.TemporaryDirectory() as home:
            self._store(os.path.join(home, "reviews"), "s1", {"finished": "2026-11-06T10:00:00"}, [TestStats._f("CR-1", "t")])
            run = lambda *a: subprocess.run([sys.executable, "-m", "crucible", "stats", *a], capture_output=True,
                                            text=True, env=dict(os.environ, CRUCIBLE_HOME=home),
                                            cwd=os.path.dirname(os.path.dirname(__file__)))
            out = run("--since", "2026-11-06 09:30", "--json")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout)["window"]["since"], "2026-11-06T09:30:00")
            self.assertEqual(json.loads(out.stdout)["overall"]["unique"], 1)
            self.assertEqual(run("--since", "2026-11-07").stdout.split(":")[0], "No data")
            bad = run("--since", "yesterday")
            self.assertEqual(bad.returncode, 2)
            self.assertIn("not a date or date-time", bad.stderr)
            self.assertIn("without a zone", run("--since", "2026-11-07T05:00+00:00").stderr)
            out = run("--since", "2026-11-06", "--until", "2026-11-07", "--json")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout)["window"]["until"], "2026-11-07T00:00:00")
            self.assertEqual(json.loads(out.stdout)["overall"]["unique"], 1)
            self.assertEqual(run("--until", "2026-11-06 10:00").stdout.split(":")[0], "No data")   # finished at it: out
            bad = run("--since", "2026-11-07", "--until", "2026-11-07")
            self.assertEqual(bad.returncode, 1)
            self.assertIn("must be after --since", bad.stderr)




class TestDraftCitation(unittest.TestCase):
    """gamescope #2516: with `--draft PR_BODY.md`, description findings cited PR_DRAFT.md:1, the verifier was shown
    "(file not present at this commit)", and 4 verifiers refuted findings because "PR_DRAFT.md does not exist"."""

    def test_label(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.join(d, "r"); os.makedirs(os.path.join(repo, "notes"))
            self.assertEqual(V.draft_label(repo, None), "PR_DRAFT.md")
            self.assertEqual(V.draft_label(repo, os.path.join(repo, "PR_DRAFT.md")), "PR_DRAFT.md")
            self.assertEqual(V.draft_label(repo, os.path.join(repo, "notes", "body.md")), os.path.join("notes", "body.md"))
            out = os.path.join(d, "elsewhere.md")                       # outside the repo: absolute, so it can be opened
            self.assertEqual(V.draft_label(repo, out), out)
            self.assertEqual(V.draft_label(repo, os.path.join(d, "r..md")), os.path.join(d, "r..md"))

    def test_cite_draft(self):
        repo = make_repo({"CHANGELOG.md": "# Changelog\n", "src/a.c": "int a;\n"})
        self.assertEqual(V.cite_draft({"file": "PR_DRAFT.md"}, "PR_BODY.md", repo)["file"], "PR_BODY.md")
        self.assertEqual(V.cite_draft({"file": "body.md"}, "/x/body.md", repo)["file"], "/x/body.md")
        self.assertEqual(V.cite_draft({"file": "src/a.c"}, "PR_BODY.md", repo)["file"], "src/a.c")
        self.assertEqual(V.cite_draft({"file": "PR_DRAFT.md"}, "PR_DRAFT.md", repo)["file"], "PR_DRAFT.md")
        # a real file that shares the draft's name keeps its finding, also when it's tracked but not on disk
        self.assertEqual(V.cite_draft({"file": "CHANGELOG.md"}, "/x/CHANGELOG.md", repo)["file"], "CHANGELOG.md")
        self.assertEqual(V.cite_draft({"file": "NEWS.md"}, "/x/NEWS.md", repo, {"NEWS.md"})["file"], "NEWS.md")

    def test_draft_file_line(self):
        plain = "Fixes #7\n\nbody line\n"
        self.assertEqual(R.draft_file_line(plain, 3), 3)
        layout = "## Title\n\nset a to 2\n\n## Body\n\nFixes #7\n\nbody line\n\n## Explain it to me\n\nnote\n"
        sub = R.submitted_text(layout).split("\n")
        raw = layout.split("\n")
        for n, t in enumerate(sub, 1):                  # every submitted line maps to the same text in the file
            if t:
                self.assertEqual(raw[R.draft_file_line(layout, n) - 1].strip("` "), t, n)
        h1 = "# Title here\n\n\nFirst body line\n"
        self.assertEqual(R.draft_file_line(h1, 1), 1)
        self.assertEqual(R.draft_file_line(h1, 3), 4)

    def test_region_reads_the_untracked_draft(self):
        repo = make_repo({"a.c": "int a;\n"})
        self.assertEqual(V.region(repo, "HEAD", "PR_BODY.md", 1), "(file not present at this commit)")
        got = V.region(repo, "HEAD", "PR_BODY.md", 1, draft=("PR_BODY.md", "Fixes #1\n\nbody"))
        self.assertIn("    1  Fixes #1", got)
        self.assertIn("int a;", V.region(repo, "HEAD", "a.c", 1, draft=("PR_BODY.md", "x")))

    def test_prompt_wording_unchanged_for_the_default_draft(self):
        # the review cache is keyed on the prompt: the default must not invalidate every cached pass
        ch = {"files": ["a.c"], "text": "diff"}
        p = V.review_prompt("o__r", "a" * 40, "b" * 40, ch, "", "", "", "", ["a.c"])
        self.assertIn('Use file "PR_DRAFT.md" for description findings', p)
        self.assertIn('Use file "PR_BODY.md"', V.review_prompt("o__r", "a" * 40, "b" * 40, ch, "", "", "", "", ["a.c"],
                                                                draft_file="PR_BODY.md"))

    def test_run_review_cites_the_real_draft(self):
        repo = make_repo({"src/a.js": "export const a = 1;\n"}, {"src/a.js": "export const a = 2;\n"})
        open(os.path.join(repo, "PR_BODY.md"), "w").write("## Title\n\nset a to 2\n\n## Body\n\nFixes #7\n\n"
                                                          "Changes a to 2. Tested: npm test\n\n"
                                                          "## Explain it to me\n\nPRIVATE NOTE\n")
        prompts = {"review": [], "verify": []}

        def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
            if "findings" in schema["properties"]:
                prompts["review"].append(prompt)
                return {"summary": "s", "findings": [
                    {"severity": "low", "file": "PR_DRAFT.md", "line": 1, "title": "body doesn't say why a is 2",
                     "problem": "no reason given", "caused_by_this_change": True, "reachable_in_real_use": True,
                     "wrong_if": "the body explains it", "fix": "say why"}]}, 0.01
            prompts["verify"].append(prompt)
            return {"keep": True, "severity": "low", "method": "read", "actions": "read", "evidence": "seen",
                    "confidence": "high"}, 0.001

        home = tempfile.mkdtemp(prefix="crucible-home-")
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = fake
        try:
            out = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True,
                               draft=os.path.join(repo, "PR_BODY.md"), log=lambda *_: None)
            r = U.read_json(os.path.join(out, "review.json"))
            self.assertEqual(r["status"], "done", r.get("reason"))
            self.assertIn('Use file "PR_BODY.md"', prompts["review"][0])
            files = {f["file"] for f in r["findings"] if f["title"] == "body doesn't say why a is 2"}
            self.assertEqual(files, {"PR_BODY.md"})
            self.assertTrue(prompts["verify"])
            # the reviewer's line 1 (the title) is cited at the file's own line 3, shown with the file's numbering,
            # without the author's notes
            self.assertEqual({f["line"] for f in r["findings"] if f["file"] == "PR_BODY.md" and f["source"] == "review"}, {3})
            self.assertRegex(prompts["verify"][0], r"(?m)^\s*3  set a to 2$")
            self.assertRegex(prompts["verify"][0], r"(?m)^\s*7  Fixes #7$")
            self.assertNotIn("PRIVATE NOTE", prompts["verify"][0])
            self.assertNotIn("file not present", prompts["verify"][0])
            # Lutris #7004: the verifier judged a newer PR_BODY.v2.md instead of the reviewed draft
            self.assertIn("exactly the text of PR_BODY.md", prompts["verify"][0])
            # round 2 changes only code: the carried description finding's re-check is held to the draft too
            open(os.path.join(repo, "src/a.js"), "w").write("export const a = 3;\n")
            sh(repo, "git", "commit", "-qam", "a is 3")
            prompts["verify"].clear()
            out = V.run_review(repo, "main", offline=True, skip_checks=True,
                               draft=os.path.join(repo, "PR_BODY.md"), log=lambda *_: None)
            r = U.read_json(os.path.join(out, "review.json"))
            self.assertEqual(r["status"], "done", r.get("reason"))
            rechecks = [p for p in prompts["verify"] if "changed since then" in p and "PR_BODY.md:" in p]
            self.assertTrue(rechecks, prompts["verify"])
            self.assertTrue(all("exactly the text of PR_BODY.md" in p for p in rechecks))
        finally:
            V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]


class TestMeasuredInDraft(unittest.TestCase):
    """pathtracer-iridescence review1 (2026-11-27, DRG-260): the verifier dropped "megakernel samples/s drop ~29%"
    as implausible from reading the code, though the draft's own table measured it (20.8 -> 14.8). The sheen guard's
    "throughput drops 33%" went the same way. A perf finding quoting the draft's numbers gets those lines and the rule
    that code-reading can't refute a measurement; everything else keeps its prompt byte for byte."""
    DRAFT = ("PR_DRAFT.md",
             "Related to #1010.\n\nSamples/s, median of 3:\n\n| | main | this PR |\n|---|---|---|\n"
             "| megakernel, no iridescence | 20.7 | 11.4 |\n| megakernel, iridescence | 20.9 | 20.8 |\n\n"
             "It's 14.8 with only the film blocks guarded. See GLTFShadingModel.js:259.\n")
    F = {"title": "Megakernel samples/s drop ~29% in the common no-iridescence case", "file": "src/a.js", "line": 259,
         "severity": "medium", "wrong_if": "w",
         "problem": "The PR's own numbers show the megakernel going from 20.8 to 14.8 samples/s."}

    def test_perf_claim_gets_the_whole_table_and_the_rule(self):
        got = V.measured_lines(self.F, self.DRAFT)
        self.assertIn("| megakernel, no iridescence | 20.7 | 11.4 |", got)    # the row beside the matched one
        self.assertIn("| | main | this PR |", got)
        self.assertTrue(any("14.8" in ln for ln in got))
        self.assertNotIn("Related to #1010.", got)
        note = V.measured_note(self.F, self.DRAFT)
        p = V.verify_prompt(self.F, "code", measured=note)
        self.assertIn("not refuted by reading code", p)
        self.assertLess(p.index("not refuted"), p.index("Code around the cited line at HEAD:"))
        self.assertRegex(p, r"(?m)^Do the falsification test")      # still dedented

    def test_unchanged_without_a_match(self):
        base = V.verify_prompt(self.F, "code")
        self.assertEqual(base, V.verify_prompt(self.F, "code", measured=V.measured_note(self.F, None)))
        for f in (dict(self.F, title="Null check missing on the 20.8 path"),          # not about performance
                  dict(self.F, title="Megakernel is slower", problem="no numbers"),  # quotes no number
                  dict(self.F, problem="drops from 50.1 to 40.2"),                   # numbers the draft doesn't have
                  dict(self.F, file="PR_DRAFT.md"),                                  # about the description itself
                  dict(self.F, title="Only the random test can catch a regression")):
            self.assertEqual(V.measured_lines(f, self.DRAFT), [], f["title"])
        # issue and line references are not measurements
        self.assertEqual(V.measured_lines(dict(self.F, problem="see #1010 and GLTFShadingModel.js:259"), self.DRAFT), [])

    def test_note_changes_the_cache_key(self):      # verify_tiered keys the verdict cache on the prompt
        a = V.verify_prompt(self.F, "code")
        b = V.verify_prompt(self.F, "code", measured=V.measured_note(self.F, self.DRAFT))
        self.assertNotEqual(a, b)

    def test_a_long_table_keeps_the_quoted_row(self):
        """review81 of e681d65: the cap cut the table from the bottom, so a quoted row 10 never reached the verifier."""
        rows = "".join(f"| scene {i} | {i}0.5 | {i}1.5 |\n" for i in range(1, 11))
        draft = ("PR_DRAFT.md", "Numbers:\n\n| scene | main | this PR |\n|---|---|---|\n" + rows + "\nThat's all.\n")
        f = dict(self.F, title="Scene 10 throughput drops", problem="row 10 goes from 100.5 to 101.5 samples/s")
        got = V.measured_lines(f, draft)
        self.assertEqual(len(got), V.MEASURED_MAX_LINES)
        self.assertIn("| scene 10 | 100.5 | 101.5 |", got)
        self.assertEqual(got[:2], ["| scene | main | this PR |", "|---|---|---|"])     # header first, then neighbours
        self.assertIn("| scene 9 | 90.5 | 91.5 |", got)
        self.assertNotIn("| scene 1 | 10.5 | 11.5 |", got)

    def test_numbers_with_a_unit_attached(self):
        take = {"frame time 16.7ms -> 22.1ms": ["16.7", "22.1"], "60fps": ["60"], "2.5x slower": ["2.5"],
                "uses 45MB": ["45"], "drops 33%": ["33"], "| 97.5 | 32.5 |": ["97.5", "32.5"], "120 ms": ["120"],
                "60FPS -> 45FPS": ["60", "45"], "2.5X": ["2.5"], "4.5GB/s -> 3.1GB/s": ["4.5", "3.1"],
                "14.8/s": ["14.8"], "16.7ms/frame": ["16.7"], "| fps | 60 | 45 | -25% |": ["60", "45", "25"],
                "-29%": ["29"], "throughput -33%": ["33"], "40-52": ["40"]}
        for text, want in take.items():
            self.assertEqual(V._MEASURE_NUM.findall(text), want, text)
        for text in ("file2.js", "v1.2", "GLTFShadingModel.js:259", "#1010", "12abc", "16.7msx", "0x1F", "12/src", "ui-100", "v2-25"):
            self.assertEqual(V._MEASURE_NUM.findall(text), [], text)
        draft = ("PR_DRAFT.md", "| | main | PR |\n|---|---|---|\n| frame | 16.7ms | 22.1ms |\n")
        f = dict(self.F, title="Performance regression in the frame loop", problem="16.7ms -> 22.1ms per frame")
        self.assertIn("| frame | 16.7ms | 22.1ms |", V.measured_lines(f, draft))
        self.assertTrue(V.measured_lines(dict(f, title="Frame loop takes 22.1ms"), draft))

    def test_line_references_are_not_measurements(self):
        draft = ("PR_DRAFT.md", "The loop at line 120 was rewritten.\n\n| | main | PR |\n|---|---|---|\n| fps | 60 | 52 |\n")
        f = dict(self.F, title="Slower frame loop", problem="see line 120 and lines 40-52")
        self.assertEqual(V.measured_lines(f, draft), [])
        for text, num in (("parsing long lines 2.5x slower", "2.5x"), ("long lines 10x slower", "10x"),
                          ("lines 40% slower", "40%"), ("lines 120 ms slower", "120"), ("lines 10-20% slower", "10-20%"),
                          ("lines 10-20x slower", "10-20x"), ("lines 64KB", "64KB"),
                          ("Throughput drops on long lines\n120 ms -> 180 ms", "120")):
            self.assertIn(num, V._LINE_REF.sub(" ", text), text)
        self.assertEqual(V._LINE_REF.sub("", "at line 120. Then lines 40-52, l 7"), "at . Then , l 7")
        for text in ("Hot loop at line 120 – 33% slower", "line 120 - the loop now allocates", "lines 40-52 - now allocates"):
            self.assertEqual(V._MEASURE_NUM.findall(V._LINE_REF.sub(" ", text)), ["33"] if "33" in text else [], text)
        self.assertEqual(V._MEASURE_NUM.findall(V._LINE_REF.sub(" ", "lines 10 - 20% slower")), ["20"])   # accepted
        self.assertEqual(V.measured_lines(dict(self.F, title="Slower loop at line 120 - the rewrite", problem="x"),
                                          ("PR_DRAFT.md", "The loop at line 120 was rewritten.")), [])

    def _wiring(self, batch):
        """run_review hands the note (cut at the author's notes) to the per-finding verifier, and keeps such a
        finding out of the batched arm."""
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("a.js", "export const a = 1;\n"); g("add", "-A"); g("commit", "-qm", "base")
            g("checkout", "-qb", "x"); w("a.js", "export const a = 2;\n"); g("commit", "-qam", "a is 2")
            draft = os.path.join(d, "PR_DRAFT.md")
            open(draft, "w").write("Fixes #1\n\n| | main | PR |\n|---|---|---|\n| samples/s | 20.8 | 14.8 |\n\n"
                                   "## Explain it to me\n\nIt was 14.8 on the other box too.\n")

            def finding(title, problem):
                return {"severity": "medium", "file": "a.js", "line": 1, "title": title, "problem": problem,
                        "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                return {"summary": "s", "findings": [finding("Megakernel samples/s drop", "20.8 -> 14.8"),
                                                     finding("Null check missing", "a is undefined")]}, 0
            seen, batched = {}, []

            def fake_verify(f, code, repo_, budget, tiers, *a, measured="", **kw):
                seen[f["title"]] = measured
                return {"keep": True, "severity": f["severity"], "confidence": "high", "method": "read",
                        "actions": "a", "evidence": "e"}, []

            def fake_batched(items, *a, **kw):
                batched.extend(f["title"] for f, _ in items)
                return [(f, {"keep": True, "severity": f["severity"], "confidence": "high", "method": "read",
                             "actions": "a", "evidence": "e"}, None) for f, _ in items]
            envs = {"CRUCIBLE_CACHE": os.path.join(home, "c")}
            if batch:
                envs["CRUCIBLE_VERIFY_BATCH"] = "1"
            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), mock.patch.object(V, "verify_tiered", fake_verify), \
                    mock.patch.object(V, "verify_batched", fake_batched), mock.patch.dict(os.environ, envs):
                out = V.run_review(repo, "main", offline=True, skip_checks=True, draft=draft, log=lambda *_: None)
                self.assertEqual(U.read_json(os.path.join(out, "review.json"))["status"], "done")
        return seen, batched

    def test_run_review_passes_the_note(self):
        seen, batched = self._wiring(batch=False)
        self.assertIn("| samples/s | 20.8 | 14.8 |", seen["Megakernel samples/s drop"])
        self.assertNotIn("other box", seen["Megakernel samples/s drop"])      # the author's notes aren't submitted
        self.assertEqual(seen["Null check missing"], "")
        self.assertEqual(batched, [])

    def test_batched_arm_leaves_a_measured_claim_to_the_per_finding_check(self):
        seen, batched = self._wiring(batch=True)
        self.assertEqual(batched, ["Null check missing"])
        self.assertIn("| samples/s | 20.8 | 14.8 |", seen["Megakernel samples/s drop"])


class TestDraftScope(unittest.TestCase):
    """Lutris #7004 (2026-11-07): the review judged a stale PR_DRAFT.md; the verifier found the newer PR_BODY.v2.md,
    judged that instead and dropped a true finding. The verifier is held to the judged draft, and readiness says when
    a newer body file sits next to it."""
    F = {"title": "t", "file": "a.py", "line": 3, "severity": "low", "wrong_if": "w"}

    def test_verifier_scope_only_for_description_findings(self):
        self.assertEqual(V.verify_prompt(self.F, "code"), V.verify_prompt(self.F, "code", draft_label="PR_DRAFT.md"))
        d = dict(self.F, file="PR_DRAFT.md")
        self.assertIn("exactly the text of PR_DRAFT.md", V.verify_prompt(d, "code", draft_label="PR_DRAFT.md"))
        self.assertNotIn("exactly the text", V.verify_prompt(d, "code"))
        # still a dedented prompt: the inserted text must not break the template's layout
        self.assertRegex(V.verify_prompt(d, "code", draft_label="PR_DRAFT.md"), r"(?m)^Do the falsification test")

    def _repo(self):
        repo = make_repo({"a.py": "a = 1\n"}, {"a.py": "a = 2\n"})
        draft = os.path.join(repo, "PR_DRAFT.md")
        open(draft, "w").write("Fixes #1\n\nold design\n")
        os.utime(draft, (1_700_000_000, 1_700_000_000))
        return repo, draft

    def test_newer_body_file_warns(self):
        repo, draft = self._repo()
        open(os.path.join(repo, "PR_BODY.v2.md"), "w").write("new design\n")
        open(os.path.join(repo, "PR_DRAFT.polished.md"), "w").write("polish proposal\n")  # polish output: never a rival
        open(os.path.join(repo, "PR_DRAFT.polish-notes.md"), "w").write("polish notes\n")
        it = R.newer_draft(repo, draft)
        self.assertEqual(it["status"], "warn", it)
        self.assertIn("PR_BODY.v2.md", it["evidence"])
        self.assertIn("--draft PR_BODY.v2.md", it["evidence"])
        self.assertNotIn("polish", it["evidence"])
        self.assertNotIn("more)", it["evidence"])
        open(os.path.join(repo, "PR_DRAFT_v3.md"), "w").write("newest design\n")
        self.assertIn("(and 1 more)", R.newer_draft(repo, draft)["evidence"])

    def test_body_file_names(self):
        for n in ("PR_BODY.md", "PR_BODY.v2.md", "PR_BODY_v2.md", "PR_DRAFT2.md", "pr-body-final.md",
                  "PULL_REQUEST_DESCRIPTION.md", "PR_DESC.md"):
            self.assertTrue(R.BODY_FILE_RX.match(n), n)
        for n in ("PREP.md", "NOTES.md", "PR_BODY.txt", "pr_bodycheck.md", "PRIVATE.md", "PROPOSAL.md"):
            self.assertFalse(R.BODY_FILE_RX.match(n), n)

    def test_copy_of_the_judged_body_passes(self):
        # open-pr.sh submits PR_BODY.md, written out of the reviewed draft: same text, re-wrapped, is not a rival
        repo, draft = self._repo()
        open(os.path.join(repo, "PR_BODY.md"), "w").write("Fixes #1\n\nold\n   design\n")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "pass", R.newer_draft(repo, draft))
        open(os.path.join(repo, "PR_BODY.md"), "w").write("old design, edited after the review\n")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "warn")
        # a cut-down body is not what was reviewed either (it dropped the Fixes line)
        open(os.path.join(repo, "PR_BODY.md"), "w").write("old design\n")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "warn")
        # the body without the draft's title line is a copy (the title is submitted separately)
        open(draft, "w").write("## Title\n\nFix a\n\n## Body\n\nFixes #1\n\nold design\n\n## Explain it to me\n\nnotes\n")
        os.utime(draft, (1_700_000_000, 1_700_000_000))
        open(os.path.join(repo, "PR_BODY.md"), "w").write("Fixes #1\n\nold design\n")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "pass", R.newer_draft(repo, draft))
        open(os.path.join(repo, "PR_BODY.md"), "w").write("notes\n")        # text from the private notes only
        self.assertEqual(R.newer_draft(repo, draft)["status"], "warn")
        # a byte-for-byte copy of drafts with a heading title or a notes section
        for text in ("# Fix a\n\nFixes #1\n\nold design\n", "Fixes #1\n\nbody\n\n## Explain it to me\n\nnotes\n",
                     open(draft).read()):
            open(draft, "w").write(text)
            os.utime(draft, (1_700_000_000, 1_700_000_000))
            open(os.path.join(repo, "PR_BODY.md"), "w").write(text)
            self.assertEqual(R.newer_draft(repo, draft)["status"], "pass", text)

    def test_copy_out_of_a_title_line_draft_passes(self):
        # heroic-6053: PR_DRAFT.md starts `TITLE: ...`; PR_BODY.md is the rest of it. A copy, not a rival
        repo, draft = self._repo()
        open(draft, "w").write("TITLE: fix: open the dialog\n\n<!-- describe -->\nFixes #1\n\nold design\n")
        os.utime(draft, (1_700_000_000, 1_700_000_000))
        open(os.path.join(repo, "PR_BODY.md"), "w").write("<!-- describe -->\nFixes #1\n\nold design\n")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "pass", R.newer_draft(repo, draft))
        open(os.path.join(repo, "PR_BODY.md"), "w").write("<!-- describe -->\nFixes #1\n\nnew design\n")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "warn")

    def test_older_tracked_or_unrelated_files_pass(self):
        repo, draft = self._repo()
        for n in ("PR_BODY.md", "NOTES.md", "PREP.md", "pr_template_notes.md"):
            open(os.path.join(repo, n), "w").write("x\n")
        os.utime(os.path.join(repo, "PR_BODY.md"), (1_600_000_000, 1_600_000_000))   # older than the draft
        os.makedirs(os.path.join(repo, "docs"))
        open(os.path.join(repo, "PULL_REQUEST_DESCRIPTION.md"), "w").write("tracked\n")
        sh(repo, "git", "add", "PULL_REQUEST_DESCRIPTION.md"); sh(repo, "git", "commit", "-qm", "tracked doc")
        self.assertEqual(R.newer_draft(repo, draft)["status"], "pass", R.newer_draft(repo, draft))
        self.assertEqual(R.newer_draft(repo, None)["status"], "na")

    def test_draft_kept_outside_the_repo(self):
        # the lanes keep drafts in a work dir next to the clone: look beside the draft too
        repo, _ = self._repo()
        work = tempfile.mkdtemp(prefix="crucible-work-")
        draft = os.path.join(work, "PR_DRAFT.md")
        open(draft, "w").write("x\n")
        os.utime(draft, (1_700_000_000, 1_700_000_000))
        open(os.path.join(work, "PR_BODY.v2.md"), "w").write("y\n")
        it = R.newer_draft(repo, draft)
        self.assertEqual(it["status"], "warn", it)
        self.assertIn(os.path.join(work, "PR_BODY.v2.md"), it["evidence"])
        # explicitly judging the newest file is fine
        self.assertEqual(R.newer_draft(repo, os.path.join(work, "PR_BODY.v2.md"))["status"], "pass")

    def test_listed_in_readiness(self):
        repo, draft = self._repo()
        open(os.path.join(repo, "PR_BODY.v2.md"), "w").write("new\n")
        files = [{"path": "a.py", "hunks": [], "added": 1, "removed": 1}]
        items = {i["item"]: i for i in R.evaluate(repo, "o__r", "main", files, draft=draft, offline=True)["items"]}
        self.assertEqual(items["judged draft is the newest PR body"]["status"], "warn")


class TestAIAttribution(unittest.TestCase):
    """DRG-11 bug n (bvh-errors, 2026-11-06 1900): `polish` appended "🤖 Generated with [Claude Code](...)" to a draft
    that had no such line, and reported it only as a leftover emoji. Rule 6: no AI attribution upstream."""
    FOOTER = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"

    def test_lines_detected(self):
        for line in (self.FOOTER, "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>",
                     "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>",
                     "Generated by ChatGPT", "_Written with Cursor_"):
            self.assertEqual(S.attribution_lines(f"Fix x.\n\n{line}\n"), [line], line)

    def test_human_text_not_flagged(self):
        for text in ("Co-authored-by: Jane Doe <jane@example.com>", "Fixes the code generated by the shader compiler.",
                     "The cursor was generated with the wrong offset.", "Uses the Gemini API client from #12.",
                     "Tested with `npm test` (generated with the default fixtures).",
                     "Requires the [Claude Code](https://claude.com/claude-code) CLI.",
                     "See https://claude.ai/code for setup."):
            self.assertEqual(S.attribution_lines(text), [], text)

    def test_polish_drops_attribution_it_added(self):
        d = make_repo({"a.js": "1\n"})
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write("# Fix a\n\nFixes #3.\n\nThe worker swallowed errors.\n")
        orig, logs = S.claude, []
        S.claude = lambda *a, **k: ({"title": "Fix a", "body": f"Fixes #3.\n\nWorker errors now reject.\n\n{self.FOOTER}\n",
                                     "removed": [], "kept_facts": []}, 0.0)
        try:
            S.polish(d, "t__polish_attr", log=logs.append)
        finally:
            S.claude = orig
        txt = open(os.path.join(d, "PR_DRAFT.polished.md")).read()
        self.assertNotIn("Generated with", txt)
        self.assertEqual(txt, "# Fix a\n\nFixes #3.\n\nWorker errors now reject.\n")
        self.assertIn("AI attribution added by the rewrite", open(os.path.join(d, "PR_DRAFT.polish-notes.md")).read())
        self.assertTrue(any("dropped AI attribution" in l for l in logs), logs)
        # the summary judges the text that was written, which no longer has the footer (or its emoji)
        self.assertIn("remaining tells: none", logs[-1])

    def test_polish_prompt_forbids_adding_attribution(self):
        """DRG-69: the guard strips a footer the rewrite added, but the prompt should not invite one either."""
        d = make_repo({"a.js": "1\n"})
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write("# Fix a\n\nThe worker swallowed errors.\n")
        orig, seen = S.claude, []
        def fake(prompt, *a, **k):
            seen.append(prompt)
            return {"title": "Fix a", "body": "Worker errors now reject.\n", "removed": [], "kept_facts": []}, 0.0
        S.claude = fake
        try:
            S.polish(d, "t__polish_prompt", log=lambda *_: None)
        finally:
            S.claude = orig
        flat = " ".join(seen[0].split())
        self.assertIn('Do not add any AI or tool attribution (no "Generated with ..." footer', flat)
        self.assertIn("keep such a line only if the original has it", flat)

    def test_polish_matches_the_upstream_issue_url_to_hash_form(self):
        """self-review b6c5466: polish() must pass the upstream slug, or a reworded URL line comes back twice."""
        d = make_repo({"a.js": "1\n"})
        sh(d, "git", "remote", "add", "upstream", "https://github.com/o/r.git")
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write("# Fix a\n\nThe worker swallowed errors.\n\nCloses https://github.com/o/r/issues/12\n")
        orig = S.claude
        S.claude = lambda *a, **k: ({"title": "Fix a", "body": "Worker errors now reject.\n\nCloses #12\n",
                                     "removed": [], "kept_facts": []}, 0.0)
        try:
            S.polish(d, "t__polish_slug", log=lambda *_: None)
        finally:
            S.claude = orig
        self.assertEqual(open(os.path.join(d, "PR_DRAFT.polished.md")).read(),
                         "# Fix a\n\nWorker errors now reject.\n\nCloses https://github.com/o/r/issues/12\n")

    def test_polish_keeps_disclosure_the_author_wrote(self):
        # a project that asks for AI disclosure gets the author's own line back; polish only removes what it invented
        body, removed = S.strip_new_attribution("Fix.\n\nCo-authored-by: Claude <noreply@anthropic.com>",
                                                "Fix, tidier.\n\nCo-authored-by: Claude <noreply@anthropic.com>")
        self.assertEqual(removed, [])
        self.assertIn("Co-authored-by: Claude", body)

    def test_disclosure_lines_detected(self):
        # DRG-202: the forms projects require (GitPython's agent line and trailer, Assisted-by, Janus's Authorship line)
        for line in ("I am a Claude (Opus 5.5) agent working through the contributor's account.",
                     "Agent-Model: claude-opus-5-5", "Assisted-by: Claude Opus 5.5", "I'm an AI assistant.",
                     "Written with AI assistance (Claude); tested as described above.", self.FOOTER):
            self.assertTrue(S._is_disclosure(line), line)
        for line in ("Co-authored-by: Jane Doe <jane@example.com>", "I am a maintainer of the agent pool.",
                     "I am adding a test for the bot.", "The agent model is unchanged.",
                     "Uses the Gemini API client from #12.", "x" * 150 + " AI-assisted " + "y" * 60,
                     # review73: prose about an AI feature or tool, not about how the PR was written
                     "Add AI-assisted code completion to the editor.", "Test vectors generated with OpenAI tiktoken.",
                     "I'm an AI/ML engineer at X; this fixes our loader.", "Fix x, with AI-assisted completion now cached.",
                     "AI-assisted code completion is now cached.",
                     "I am an AI-safety researcher working on the model loader.", "I'm an AI-first founder; this fixes the bot.",
                     # review77 CR-602cf956: a tool-name compound is prose, only a version/model suffix is not
                     "I am a Gemini-API maintainer; this fixes the model loader.", "I am a Cursor-IDE user; fix the bot.",
                     "I am an OpenAI-API user and the model fails"):
            self.assertFalse(S._is_disclosure(line), line)
        for line in ("AI-assisted: yes", "This PR was AI-assisted.", "AI assistance was used for the tests.",
                     "- AI-assisted (Claude Opus 5.5)", "This change was generated with Claude Code.",
                     # review74: hyphenated self-descriptions and the bare form
                     "I am a Claude-based coding agent.", "I am an AI-powered agent.", "I am an AI.",
                     "Disclosure: this PR was produced by Claude.",
                     # review76 CR-ab9a082d: a named tool keeps its version/model suffix
                     "I am a Claude-4 agent.", "I am a Claude-Opus agent.",
                     "I am a claude-opus-5-5 agent working through the contributor's account.",
                     # review78 CR-96dd489f: each allowed model-name suffix
                     "I am a Claude-Code agent.", "I am a Claude-Sonnet assistant.", "I am a Claude-Haiku bot.",
                     "I am a Claude-Fable agent.",
                     # known over-match, accepted (style.py): a model-named self-description; only restores the author's line
                     "I am a Claude-Code maintainer of the bot."):
            self.assertTrue(S._is_disclosure(line), line)

    def test_keep_disclosure_lines(self):
        agent = "I am a Claude (Opus 5.5) agent working through the contributor's account."
        orig = f"{agent}\n\nFix x.\n\nAgent-Model: claude-opus-5-5"
        # dropped: the opener goes back on top, the trailer at the end
        self.assertEqual(S.keep_disclosure_lines(orig, "Fix x, tidier."),
                         (f"{agent}\n\nFix x, tidier.\n\nAgent-Model: claude-opus-5-5", [agent, "Agent-Model: claude-opus-5-5"]))
        # reworded: the author's words go back in the reworded line's place, once
        body, back = S.keep_disclosure_lines(orig, "Fix x, tidier.\n\nWritten by a Claude agent.\n\nAgent-Model: claude-opus-5-5")
        self.assertEqual((body, back), (f"Fix x, tidier.\n\n{agent}\n\nAgent-Model: claude-opus-5-5", [agent]))
        self.assertEqual(S.keep_disclosure_lines(orig, orig), (orig, []))
        self.assertEqual(S.keep_disclosure_lines("Fix x.", "Fix x.\n\nAssisted-by: Claude"), ("Fix x.\n\nAssisted-by: Claude", []))

    def test_keep_disclosure_lines_never_overwrites_merged_facts(self):
        # review73 CR-0b2ed64f: the rewrite merged the disclosure with a test result; overwriting that line lost it
        orig = "Written by a Claude agent.\n\nTested with pytest -k remote."
        body, back = S.keep_disclosure_lines(orig, "Written by a Claude agent; tested with pytest -k remote.")
        self.assertEqual((body, back), ("Written by a Claude agent.\n\nWritten by a Claude agent; tested with pytest -k remote.",
                                        ["Written by a Claude agent."]))
        # review74: a longer pure reword (no fact beyond the disclosure) is still replaced, so there is one disclosure
        agent = "I am a Claude (Opus 5.5) agent working through the contributor's account."
        for reword in ("This PR was written by a Claude agent.", "I'm an AI agent acting via the contributor's account.",
                       "Written by a Claude-based agent operating in the contributor's name.",
                       "Disclosure: this PR was produced by Claude via the contributor's GitHub account."):
            self.assertEqual(S.keep_disclosure_lines(f"{agent}\n\nFix x.", f"{reword}\n\nFix x, tidier."),
                             (f"{agent}\n\nFix x, tidier.", [agent]), reword)
        # each missing line replaces the reworded line closest to it, not the first disclosure-shaped one
        a, t = "Assisted-by: Claude Opus 5.5", "Agent-Model: claude-opus-5-5"
        body, back = S.keep_disclosure_lines(f"Fix x.\n\n{a}\n{t}", "Fix x.\n\nAgent-Model: opus-5-5\nAssisted-by: Claude, Opus 5.5")
        self.assertEqual((body, back), (f"Fix x.\n\n{t}\n{a}", [a, t]))

    def test_polish_keeps_a_required_disclosure_it_reworded(self):
        """DRG-202 (GitPython, lane 2026-11-23_0700): the rewrite turned the CONTRIBUTING-required agent line into
        "Written by a Claude agent", which strip_new_attribution then filed as attribution the rewrite added, so the
        polished body had no disclosure at all. It must come back verbatim, and nothing is reported as added."""
        agent = "I am a Claude (Opus 5.5) agent working through the contributor's account."
        d = make_repo({"a.py": "1\n"})
        with open(os.path.join(d, "PR_DRAFT.md"), "w") as fh:
            fh.write(f"# fix(remote): skip pruned refs\n\n{agent}\n\nStill comparing fetch parsing with Git.\n")
        orig, logs = S.claude, []
        S.claude = lambda *a, **k: ({"title": "fix(remote): skip pruned refs",
                                     "body": "Written by a Claude agent.\n\nThis continues the fetch parsing comparison.\n",
                                     "removed": [f'"{agent}" became "Written by a Claude agent."'], "kept_facts": []}, 0.0)
        try:
            S.polish(d, "t__polish_disclosure", log=logs.append)
        finally:
            S.claude = orig
        self.assertEqual(open(os.path.join(d, "PR_DRAFT.polished.md")).read(),
                         f"# fix(remote): skip pruned refs\n\n{agent}\n\nThis continues the fetch parsing comparison.\n")
        notes = open(os.path.join(d, "PR_DRAFT.polish-notes.md")).read()
        self.assertNotIn("added by the rewrite", notes)
        self.assertNotIn("- removed:", notes)  # the reword was undone, so it isn't reported as a removal
        self.assertIn(f"put back verbatim (the rewrite had changed or dropped it): {agent}", notes)

    def test_review_flags_draft_attribution_at_its_line(self):
        found = S.check(".", "HEAD", [], "PR_DRAFT.md", f"Fix a\n\nBody.\n\n{self.FOOTER}", {}, title="Fix a")
        f = [x for x in found if "attribution" in x["title"]]
        self.assertEqual(len(f), 1, found)
        self.assertEqual((f[0]["severity"], f[0]["line"]), ("medium", 5))
        self.assertFalse([x for x in found if "emoji" in x["title"]], found)  # the footer's 🤖 is the same finding
        self.assertFalse([x for x in S.check(".", "HEAD", [], "PR_DRAFT.md", "Fix a\n\nBody.", {}) if "attribution" in x["title"]])

    def test_readiness_warns_on_commit_trailer(self):
        d = make_repo({"a.js": "1\n"}, {"a.js": "2\n"},
                      msg="Fix a\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
        base = U.git(d, "merge-base", "main", "HEAD")
        item = R.commit_attribution(d, base)
        self.assertEqual(item["status"], "warn")
        self.assertIn("noreply@anthropic.com", item["evidence"])
        self.assertIn("no AI tool attribution in commits", [i["item"] for i in R.evaluate(d, "t__attr", base, [], offline=True)["items"]])
        clean = make_repo({"a.js": "1\n"}, {"a.js": "2\n"}, msg="Fix a\n\nCo-authored-by: Jane <j@example.com>")
        self.assertEqual(R.commit_attribution(clean, U.git(clean, "merge-base", "main", "HEAD"))["status"], "pass")

    def test_run_review_cites_the_footer_at_the_draft_files_line(self):
        repo = make_repo({"src/a.js": "export const a = 1;\n"}, {"src/a.js": "export const a = 2;\n"})
        open(os.path.join(repo, "PR_BODY.md"), "w").write("## Title\n\nset a to 2\n\n## Body\n\nFixes #7\n\n"
                                                          f"Tested: npm test\n\n{self.FOOTER}\n")
        home = tempfile.mkdtemp(prefix="crucible-home-")
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = lambda *a, **k: ({"summary": "s", "findings": []}, 0.0)
        try:
            out = V.run_review(repo, "main", offline=True, skip_checks=True, no_tiers=True,
                               draft=os.path.join(repo, "PR_BODY.md"), log=lambda *_: None)
            r = U.read_json(os.path.join(out, "review.json"))
            f = [x for x in r["findings"] if "attribution" in x["title"]]
            self.assertEqual([(x["file"], x["line"]) for x in f], [("PR_BODY.md", 11)], r["findings"])
        finally:
            V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]


class TestAnchorReplay(unittest.TestCase):
    """`crucible anchor-replay`: today's verifier prompt vs the same prompt plus the reviewer's argument."""
    F = {"id": "CR-1", "title": "Off by one", "file": "a.py", "line": 2, "severity": "low", "source": "review",
         "wrong_if": "the loop stops at len-1", "problem": "PERSUASIVE ARGUMENT", "fix": "use <="}

    def test_prompt_withholds_the_argument_unless_asked(self):
        plain = V.verify_prompt(self.F, "CODE")
        self.assertNotIn("PERSUASIVE ARGUMENT", plain)
        withp = V.verify_prompt(self.F, "CODE", argument=True)
        self.assertIn("Problem: PERSUASIVE ARGUMENT", withp)
        self.assertLess(withp.index("PERSUASIVE"), withp.index("Code around the cited line"))
        # the default prompt is unchanged by the flag, so verdicts cached before it still match
        self.assertEqual(withp.replace(withp[withp.index("The reviewer's argument"):withp.index("Code around")], ""), plain)

    def _store(self, root, repo, sha, findings, answers, started):
        d = os.path.join(root, repo, sha)
        os.makedirs(d)
        U.write_json(os.path.join(d, "review.json"), {"repo": repo, "sha": sha, "status": "done", "started": started,
                                                      "findings": findings, "inputs": {"draft": "/x/PR_BODY.md"}})
        U.write_json(os.path.join(d, "answers.json"), answers)

    def test_answered_takes_the_earliest_round_and_skips_the_rest(self):
        from crucible import anchoring as A
        f2 = dict(self.F, id="CR-2", file="PR_BODY.md")
        sc = dict(self.F, id="SC-1", source="scanner")
        with tempfile.TemporaryDirectory() as root:
            self._store(root, "o__p", "s2", [self.F], {"CR-1": {"disposition": "fixed"}}, "2026-11-06")
            self._store(root, "o__p", "s1", [self.F, f2, sc, dict(self.F, id="CR-3")],
                        {"CR-1": {"disposition": "fixed"}, "CR-2": {"disposition": "refuted"},
                         "SC-1": {"disposition": "refuted"}}, "2026-11-05")
            self._store(root, "JROtto5__crucible", "c1", [self.F], {"CR-1": {"disposition": "refuted"}}, "2026-11-05")
            es = A.answered(root)
            self.assertEqual([(e["finding"]["id"], e["sha"]) for e in es], [("CR-1", "s1"), ("CR-2", "s1")])
            self.assertEqual([A.on_draft(e) for e in es], [False, True])     # the draft's text isn't stored
            self.assertEqual(len(A.answered(root, include_self=True)), 3)

    def test_sample_is_even_and_deterministic(self):
        from crucible import anchoring as A
        es = [{"disposition": "refuted", "n": i} for i in range(3)] + [{"disposition": "fixed", "n": i} for i in range(10)]
        s = A.sample(es, 2)
        self.assertEqual([(e["disposition"], e["n"]) for e in s], [("refuted", 0), ("refuted", 1), ("fixed", 0), ("fixed", 5)])
        self.assertEqual(len(A.sample(es, 0)), 13)

    def test_tally_counts_false_alarms_kept_and_real_dropped(self):
        from crucible import anchoring as A
        es = [{"repo": "o__p", "disposition": d, "finding": dict(self.F, id=i)}
              for d, i in (("refuted", "R"), ("fixed", "F"), ("deferred", "D"))]

        def verify(r, argument):        # with the argument the verifier is anchored: keeps everything
            if r["finding"]["id"] == "D" and not argument:
                raise U.Failed("usage limit")
            return (True if argument else r["finding"]["id"] == "F"), 0.25
        t = A.tally(A.judge(es, verify, jobs=2))
        # paired: D failed in one arm, so it is left out of both and the arms compare the same two findings
        self.assertEqual({k: t["with"][k] for k in ("false_alarms_kept", "refuted", "real_dropped", "real", "failed")},
                         {"false_alarms_kept": 1, "refuted": 1, "real_dropped": 0, "real": 1, "failed": 0})
        self.assertEqual({k: t["without"][k] for k in ("false_alarms_kept", "refuted", "real_dropped", "real", "failed")},
                         {"false_alarms_kept": 0, "refuted": 1, "real_dropped": 0, "real": 1, "failed": 1})
        self.assertEqual(t["excluded"], 1)
        self.assertAlmostEqual(t["with"]["cost"], 0.75)
        self.assertIn("R [refuted] without: dropped, with: kept", A.report(A.judge(es, verify), {}))

    def test_budget_stops_are_counted_apart_from_failed_calls(self):
        from crucible import anchoring as A
        es = [{"repo": "o__p", "disposition": "fixed", "finding": dict(self.F, id=i)} for i in ("A", "B", "C")]

        def verify(r, argument):        # A: a real failure; B: the run's --budget ran out; C: judged
            if r["finding"]["id"] == "A" and argument:
                raise U.Failed("usage limit")
            if r["finding"]["id"] == "B" and argument:
                raise U.Failed("budget exhausted")
            return True, 0.1
        rows = A.judge(es, verify, jobs=1)
        t = A.tally(rows)
        self.assertEqual((t["with"]["failed"], t["with"]["budget"], t["without"]["budget"]), (2, 1, 0))
        out = A.report(rows, {})
        self.assertIn("failed calls 2 (1 stopped by --budget)", out)
        self.assertNotIn("stopped by --budget", out.split("- without")[1].split("\n")[0])

    def test_sample_is_taken_from_replayable_findings_only(self):
        from unittest import mock
        from crucible import anchoring as A
        repo = shutil.move(make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"}), tempfile.mkdtemp())   # don't walk all of /tmp
        sha = sh(repo, "git", "rev-parse", "HEAD")
        with tempfile.TemporaryDirectory() as root:
            # "o__a" sorts first and its commit is in no clone: sampling first would spend the one slot on it
            self._store(root, "o__a", "e" * 40, [self.F], {"CR-1": {"disposition": "refuted"}}, "2026-11-05")
            self._store(root, "o__p", sha, [self.F], {"CR-1": {"disposition": "refuted"}}, "2026-11-05")
            with mock.patch.object(V, "verify_tiered", lambda *a, **k: ({"keep": False}, [])):
                rows, skipped = A.run(root, [os.path.dirname(repo)], per_class=1)
        self.assertEqual([r["repo"] for r in rows], ["o__p"])
        self.assertEqual(skipped["no local clone has the commit"], 1)

    def test_cli_passes_its_flags_through(self):
        from unittest import mock
        from crucible import anchoring as A, cli
        with mock.patch.object(A, "run", return_value=([], {})) as run, mock.patch("builtins.print"), \
                mock.patch.object(U, "claude_cli_path", lambda: "/bin/claude"):
            cli.main(["anchor-replay", "--clones", "/c1", "/c2", "--per-class", "2", "--jobs", "3", "--budget", "1.5"])
        self.assertEqual(run.call_args.args, (os.path.join(U.HOME, "reviews"), ["/c1", "/c2"], 2, 3, 1.5, False, 1))
        with mock.patch.object(A, "run", return_value=([], {})) as run, mock.patch("builtins.print"), \
                mock.patch.object(U, "claude_cli_path", lambda: "/bin/claude"):
            cli.main(["anchor-replay", "--clones", "/c1", "--votes", "2"])
        self.assertEqual(run.call_args.args[-1], 2)
        for bad in ("0", "-1", "two"):
            with mock.patch.object(A, "run") as run, mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                cli.main(["anchor-replay", "--clones", "/c1", "--votes", bad])
            run.assert_not_called()

    def test_two_votes_keep_only_what_both_keep(self):
        """2026-11-07: a plain re-verify dropped 5 of 10 author-refuted findings the first verification had kept. With
        --votes 2 a finding survives an arm only if both fresh verdicts keep it, and the report shows the first vote
        alone and how often the votes split, so the gain over one vote is read off the same run."""
        from crucible import anchoring as A
        es = [{"repo": "o__p", "disposition": d, "finding": dict(self.F, id=i)}
              for d, i in (("refuted", "R"), ("fixed", "F"), ("refuted", "X"))]
        calls = {}

        def verify(r, argument):        # R: keep then drop (noise); F: always kept; X: second vote fails
            i = r["finding"]["id"]
            n = calls[(i, argument)] = calls.get((i, argument), 0) + 1
            if i == "X" and n == 2:
                raise U.Failed("usage limit")
            return (n == 1 if i == "R" else True), 0.1
        rows = A.judge(es, verify, jobs=3, votes=2)
        self.assertEqual(calls, {("R", False): 2, ("R", True): 2, ("F", False): 2, ("F", True): 2,
                                 ("X", False): 2, ("X", True): 2})
        by = {r["finding"]["id"]: r["arms"]["without"] for r in rows}
        self.assertEqual((by["R"]["keep"], by["R"]["votes"]), (False, [True, False]))
        self.assertEqual((by["X"]["keep"], by["X"]["votes"]), (None, [True]))
        self.assertAlmostEqual(by["X"]["cost"], 0.1)        # the vote that ran is still paid for
        t = A.tally(rows)
        self.assertEqual(t["excluded"], 1)
        s = t["without"]
        self.assertEqual((s["false_alarms_kept"], s["refuted"], s["real_dropped"], s["real"], s["split"]), (0, 1, 0, 1, 1))
        self.assertEqual(s["first"], {"false_alarms_kept": 1, "refuted": 1, "real_dropped": 0, "real": 1})
        text = A.report(rows, {}, votes=2)
        self.assertIn("2 votes per arm", text)
        self.assertIn("first vote alone: false alarms still kept 1/1, real findings dropped 0/1; votes split on 1/2", text)
        self.assertNotIn("first vote alone", A.report(A.judge(es[:2], lambda r, a: (True, 0)), {}))

    def test_checkout_of_a_partial_clone_fetches_into_the_temp_repo_only(self):
        from crucible import anchoring as A
        up = make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
        sha = sh(up, "git", "rev-parse", "HEAD")
        with tempfile.TemporaryDirectory() as tmp:
            clone = os.path.join(tmp, "clone")
            sh(tmp, "git", "-c", "uploadpack.allowFilter=true", "clone", "-q", "--no-checkout", "--filter=blob:none",
               "file://" + up, clone)
            sh(up, "git", "config", "uploadpack.allowFilter", "true")
            before = sh(clone, "git", "count-objects", "-v")
            tree = A.checkout(clone, sha, os.path.join(tmp, "t"))
            with open(os.path.join(tree, "a.py")) as fh:
                self.assertEqual(fh.read(), "x = 2\n")
            self.assertEqual(sh(tree, "git", "config", "remote.origin.promisor"), "true")
            self.assertEqual(sh(clone, "git", "count-objects", "-v"), before)     # the blob landed in the temp repo

    def test_commit_lookup_never_fetches_from_a_promisor_remote(self):
        from unittest import mock
        from crucible import anchoring as A
        with mock.patch.object(A.subprocess, "run", return_value=mock.Mock(returncode=1)) as run:
            self.assertFalse(A.has_commit("/clone", "abc"))
        self.assertEqual(run.call_args.kwargs["env"].get("GIT_NO_LAZY_FETCH"), "1")

    def test_run_checks_out_the_reviewed_commit_without_touching_the_clone(self):
        from unittest import mock
        from crucible import anchoring as A
        repo = shutil.move(make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\ny = 3\n"}), tempfile.mkdtemp())
        sha = sh(repo, "git", "rev-parse", "HEAD")
        sh(repo, "git", "commit", "-q", "--amend", "-m", "amended")     # the reviewed round is reachable from no ref
        sh(repo, "git", "checkout", "-q", "main")
        before = sh(repo, "git", "worktree", "list") + sh(repo, "git", "status", "--porcelain")
        seen = []

        def fake_verify(f, code, tree, budget, tiers, fresh=False, argument=False, **kw):
            with open(os.path.join(tree, "a.py")) as fh:
                text = fh.read()
            seen.append((text, code.count("y = 3"), argument, fresh,
                         os.environ["CRUCIBLE_CACHE"].startswith(tempfile.gettempdir())))
            return {"keep": argument}, [{"cost": 0.1}]
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            self._store(root, "o__p", sha, [self.F, dict(self.F, id="CR-2", file="PR_BODY.md")],
                        {"CR-1": {"disposition": "refuted"}, "CR-2": {"disposition": "fixed"}}, "2026-11-05")
            self._store(root, "o__q", "f" * 40, [dict(self.F, id="CR-9")], {"CR-9": {"disposition": "fixed"}}, "2026-11-05")
            os.environ.pop("CRUCIBLE_CACHE", None)
            with mock.patch.object(V, "verify_tiered", fake_verify):
                rows, skipped = A.run(root, [os.path.dirname(repo), other])
            self.assertNotIn("CRUCIBLE_CACHE", os.environ)
        self.assertEqual(skipped, {"on the PR draft (its text isn't stored)": 1, "no local clone has the commit": 1,
                                   "the commit couldn't be checked out": 0})
        self.assertEqual(sorted(seen), [("x = 2\ny = 3\n", 1, False, True, True), ("x = 2\ny = 3\n", 1, True, True, True)])
        self.assertEqual(sh(repo, "git", "worktree", "list") + sh(repo, "git", "status", "--porcelain"), before)
        self.assertEqual(A.tally(rows)["with"]["false_alarms_kept"], 1)


class TestCheckExitStatus(unittest.TestCase):
    """DRG-114: a learned check `nose2 2>&1 | tail -5; nose2 other` reported pass while the suite failed."""

    def run_cmd(self, cmd):
        from crucible import checks as C
        with tempfile.TemporaryDirectory() as d:
            return C._run(cmd, d, 30)

    @unittest.skipUnless(shutil.which("bash"), "pipefail needs bash")
    def test_failing_command_piped_to_tail_fails(self):
        res = self.run_cmd("sh -c 'echo boom; exit 3' | tail -5")
        self.assertEqual((res["status"], res["code"]), ("fail", 3))
        self.assertIn("boom", res["tail"])

    def test_failure_before_a_semicolon_is_not_hidden_by_a_later_pass(self):
        res = self.run_cmd("rm -f nothing; sh -c 'exit 2'; true")
        self.assertEqual((res["status"], res["code"]), ("fail", 2))

    def test_passing_pipelines_and_guarded_failures_still_pass(self):
        self.assertEqual(self.run_cmd("printf 'a\\nb\\n' | tail -1; true")["status"], "pass")
        self.assertEqual(self.run_cmd("false || echo tolerated")["status"], "pass")
        self.assertEqual(self.run_cmd("cd . && test -d .")["status"], "pass")

    @unittest.skipUnless(shutil.which("bash"), "pipefail needs bash")
    def test_the_lutris_shape_fails(self):
        res = self.run_cmd("rm -f x; sh -c 'echo 25 errors; exit 1' 2>&1 | tail -5; true")
        self.assertEqual((res["status"], res["code"]), ("fail", 1))

    @unittest.skipUnless(shutil.which("bash"), "pipefail needs bash")
    def test_head_cutting_off_a_long_producer_fails_with_a_hint(self):
        res = self.run_cmd("seq 1 200000 | head -1")
        self.assertEqual((res["status"], res["code"]), ("fail", 141))
        self.assertIn("SIGPIPE", res["tail"])
        self.assertEqual(self.run_cmd("seq 1 10 | head -1")["status"], "pass")      # head read it all

    def test_without_bash_errexit_still_applies(self):
        from unittest import mock
        from crucible import checks as C
        with mock.patch.object(C.shutil, "which", return_value=None):
            args, use_shell = C._shell("false; true")
        self.assertTrue(use_shell)
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run(args, shell=True, cwd=d)
        self.assertNotEqual(r.returncode, 0)


class TestLengthLeftToHouseCheck(unittest.TestCase):
    """2026-11-08: 45 model findings on upstream reviews complained about the PR body's length, and the verifier
    dropped 36 of them. The measured check (style.ai_tells) owns length; the reviewer is no longer asked to judge it,
    and a model finding that is only about length is dropped by rule, without a verifier call."""

    # real titles from stored upstream reviews: 10 dropped by the verifier, 1 refuted, 1 fixed (all low)
    REAL = ["PR body is about twice the project's median length", "Description is well above the project's usual length",
            "PR body is well above the project's length norm", "PR description is about 3× longer than the project norm",
            "PR body is longer than the project norm", "PR description is about 3x the project's median length",
            "PR body is about 3x the project's usual length", "Description is about 3x the project's median length",
            "PR body is far longer than the project norm", "PR description is several times the project's length norm",
            "PR body is about 15x this project's median length", "PR body is far longer than project norm"]
    # real titles that say something more, plus ones that only look like length: these are verified as usual
    KEEP = ["Description still has a PROOF_LINE placeholder, says nothing on how it was tested, and is long for t",
            "PR body is long prose instead of the project's short bullet style",
            "PR description is long and uses a table, which the project's PRs don't",
            "PR body is ~300 words with a table, against a project norm of ~19 words",
            "Description is ~150 words against a project median of 19 (p75 50)",
            "PR title/body longer than project norm; title names only `start`",
            "PR body uses first person and is long for this project",
            "Commit has no body and title is far over house length",
            "Description breaks the project's heading norm", "PR body is below the median", "Description overstates the fix",
            "PR body claims 3x speedup without numbers", "Description says the loop is too long",
            # self-review round 1: content claims that only share words with a length complaint
            "Description misstates the long-standing project behaviour", "Body says the project is long-lived",
            "Description says the timeout is longer than the usual 30 s", "PR body: the median is computed wrong",
            "Description is wrong: the loop is longer than usual"]

    def _f(self, title, file="PR_DRAFT.md", source="review", severity="low"):
        return {"title": title, "file": file, "source": source, "severity": severity}

    def test_titles(self):
        for t in self.REAL:
            self.assertTrue(V.length_only(self._f(t), "PR_DRAFT.md"), t)
        for t in self.KEEP:
            self.assertFalse(V.length_only(self._f(t), "PR_DRAFT.md"), t)

    def test_only_model_findings_on_the_judged_draft(self):
        t = self.REAL[0]
        self.assertFalse(V.length_only(self._f(t, source="style"), "PR_DRAFT.md"))   # the measured check itself
        self.assertFalse(V.length_only(self._f(t, file="src/a.js"), "PR_DRAFT.md"))
        self.assertFalse(V.length_only(self._f(t, file="PR_BODY.md"), "PR_DRAFT.md"))
        self.assertFalse(V.length_only(self._f(t), None))
        self.assertTrue(V.length_only(self._f(t, file="/w/PR_DRAFT.md"), "/w/PR_DRAFT.md"))
        self.assertFalse(V.length_only(self._f(t, severity="medium"), "PR_DRAFT.md"))    # above low: verified

    def test_prompt_leaves_length_to_the_check(self):
        args = ("o__r", "a" * 40, "b" * 40, {"files": ["a.py"], "text": "diff"}, "", "", "", "", ["a.py"])
        p = V.review_prompt(*args)
        self.assertNotIn("length far from the project norm", p)
        self.assertRegex(p, r"generated-\s+sounding prose\. Don't report the description's length")
        # nothing learned: the length check can't judge, so the reviewer still does
        p = V.review_prompt(*args, length_measured=False)
        self.assertIn("Also flag length far from the project norm.", p)
        self.assertNotIn("Don't report the description's length", p)
        self.assertTrue(V.length_measured({"body": {"median_words": 40}}))
        self.assertTrue(V.length_measured({"body": {"outside_median_words": 40}}))
        for sj in (None, {}, {"body": {}}, {"body": {"median_words": None}}):
            self.assertFalse(V.length_measured(sj), sj)

    def test_end_to_end_no_verifier_call(self):
        r, verified, report = self._run(learned=True)
        self.assertEqual(verified, ["PR body is long and uses a table"])
        self.assertEqual([f["title"] for f in r["findings"] if f["source"] == "review"], ["PR body is long and uses a table"])
        ruled = [f for f in r["dropped"] if f["verification"].get("method") == "rule"]
        self.assertEqual([f["title"] for f in ruled], ["PR body is about 3x the project's median length"])
        self.assertEqual(ruled[0]["verification"]["status"], "dropped")
        self.assertIn("not sent to the verifier", report)

    def test_end_to_end_not_learned_verifies_as_before(self):
        r, verified, _ = self._run(learned=False)
        self.assertEqual(sorted(verified), ["PR body is about 3x the project's median length", "PR body is long and uses a table"])
        self.assertFalse([f for f in r["dropped"] if f["verification"].get("method") == "rule"])

    def _run(self, learned):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(repo)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("a.js", "export const a = 1;\n"); g("add", "-A"); g("commit", "-qm", "base")
            g("checkout", "-qb", "x"); w("a.js", "export const a = 2;\n"); g("commit", "-qam", "a is 2")
            draft = os.path.join(d, "PR_DRAFT.md")
            open(draft, "w").write("Fixes #1\n\nSets a to 2. Tested with `npm test`.\n")

            def finding(path, title):
                return {"severity": "low", "file": path, "line": 1, "title": title, "problem": "p",
                        "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}
            verified = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    return {"summary": "s", "findings": [finding(draft, "PR body is about 3x the project's median length"),
                                                         finding(draft, "PR body is long and uses a table")]}, 0
                verified.append(re.search(r"Claim: (.*?) \(at", prompt).group(1))
                return {"keep": True, "severity": "low", "confidence": "high", "method": "read", "actions": "a",
                        "evidence": "e"}, 0

            with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), \
                    mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
                if learned:
                    pd = U.project_dir(V.project_key(repo))
                    os.makedirs(pd, exist_ok=True)
                    json.dump({"body": {"median_words": 40}}, open(os.path.join(pd, "style.json"), "w"))
                out = V.run_review(repo, "main", offline=True, skip_checks=True, draft=draft, log=lambda *_: None)
                r = U.read_json(os.path.join(out, "review.json"))
            self.assertEqual(r["status"], "done", r.get("reason"))
            return r, verified, V.report(r, {})

    def _store_rule_drop(self, root):
        p = os.path.join(root, "o__p", "s1")
        os.makedirs(p)
        mk = lambda i, v: {"id": i, "source": "review", "severity": "low", "title": "t", "file": "a.js", "verification": v}
        json.dump({"repo": "r", "base": "b", "started": "2026-11-08T01", "status": "done", "cost_usd": 0.1,
                   "inputs": {}, "files": ["a.js"], "findings": [],
                   "dropped": [mk("CR-1", {"status": "dropped", "method": "rule", "evidence": "e"}),
                               mk("CR-2", {"status": "dropped", "method": "read", "evidence": "e"})]},
                  open(os.path.join(p, "review.json"), "w"))

    def test_routing_replay_does_not_count_a_rule_drop_as_refuted(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_rule_drop(root)
            self.assertEqual((RT.replay(root)["raw"], RT.replay(root)["dropped"]), (1, 1))

    def test_stats_does_not_count_a_rule_drop(self):
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            self._store_rule_drop(root)
            o = ST.collect(root)["overall"]
            self.assertEqual((o["unique"], o["dropped"]), (1, 1))   # only the verifier's drop is counted

    def test_stats_counts_window_reviews_by_build(self):
        # 2026-11-14 check-in: a figure must say which crucible build made it (the peer reviewer's v2.5/v2.8 label mix-up)
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            for i, (sha, at) in enumerate([("aaaaaaa111", "2026-11-14T01:00"), ("aaaaaaa111", "2026-11-14T02:00"),
                                           ("bbbbbbb222", "2026-11-14T03:00"), (None, "2026-11-14T04:00"),
                                           ("ccccccc333", "2026-11-13T01:00")]):
                d = os.path.join(root, "o__r", f"run{i}")
                os.makedirs(d)
                rev = {"status": "done", "repo": "o__r", "finished": at, "findings": []}
                if sha:
                    rev["crucible_sha"] = sha
                with open(os.path.join(d, "review.json"), "w") as f:
                    json.dump(rev, f)
            w = ST.collect(root, since="2026-11-14T00:00")["window"]
            self.assertEqual(w["builds"], {"aaaaaaa111": 2, "bbbbbbb222": 1, "unstamped": 1})   # 11-13 one is out
            self.assertEqual(ST.builds_line(w), "Built by (crucible_sha): aaaaaaa 2, bbbbbbb 1; unstamped 1.")
            self.assertEqual(ST.builds_line({"builds": {"unstamped": 3}}),
                             "Built by (crucible_sha): none stamped; unstamped 3.")


class TestBodyWordsSkipsFoldedCode(unittest.TestCase):
    """three-mesh-bvh #958 (2026-11-07): the length check counted 383 words and raised a medium; the author refuted
    it, since 155 words were visible prose and the rest a benchmark script folded in <details>."""

    def test_fenced_code_and_details_dont_count(self):
        prose = "Packs the geometry with strided writes."
        self.assertEqual(S.body_words(prose), 6)
        code = "```js\n" + "const a = b + c; // " * 50 + "\n```\n"
        self.assertEqual(S.body_words(prose + "\n\n" + code), 6)
        self.assertEqual(S.body_words(prose + "\n\n~~~\n" + "x y z\n" * 30 + "~~~\n"), 6)
        folded = "<details><summary>Benchmark script</summary>\n\n" + "word " * 200 + "\n</details>\n"
        self.assertEqual(S.body_words(prose + "\n\n" + folded), 8)            # the summary is still read
        self.assertEqual(S.body_words(prose + "\n<DETAILS>\n" + "word " * 50 + "\n</DETAILS>\nAfter."), 7)
        self.assertEqual(S.body_words(prose + " Uses `npm test` too."), 10)   # inline code is prose

    def test_unclosed_blocks_still_count(self):
        # falsifiers: nothing is dropped unless the block is closed
        self.assertEqual(S.body_words("```js\nx y z\n"), 4)
        self.assertEqual(S.body_words("<details>\nx y z\n"), 4)
        # an unclosed fence isn't closed by a later opener: the prose between them still counts
        self.assertEqual(S.body_words("```\nx\n\nprose here\n\n```js\ny\n"), 5)
        # an unclosed outer <details> around a closed inner one: only the inner block folds
        self.assertEqual(S.body_words("<details>\nprose prose\n<details>\nhidden hidden\n</details>\nafter after\n"), 5)

    def test_nested_and_sequential_blocks(self):
        self.assertEqual(S.body_words("a <details>x x</details> mid mid <details>y y</details> end"), 4)
        nested = "Intro.\n<details><summary>Outer</summary>\nx x\n<details><summary>Inner</summary>\ny y\n</details>\nz z\n</details>\nEnd."
        self.assertEqual(S.body_words(nested), 3)                     # Intro, Outer, End
        self.assertEqual(S.body_words("Intro.\n````md\n```js\ncode code\n```\nmore more\n````\nEnd."), 2)
        self.assertEqual(S.body_words("Intro.\n```\n~~~\ncode\n```\nEnd."), 2)   # ~~~ doesn't close ```
        # self-review round 3: tags quoted as inline code are prose, and fold nothing between them
        self.assertEqual(S.body_words("Wraps it in `<details>` so the long log folds; closes with `</details>`."), 12)
        # self-review round 4: a real fold still folds next to, or around, a quoted tag
        self.assertEqual(S.body_words("Mentions `<details>` here.\n<details>\nhidden hidden\n</details>\nEnd."), 4)
        self.assertEqual(S.body_words("<details><summary>S</summary>use `<details>` here x x x x</details>"), 1)
        self.assertEqual(S.body_words("<details><summary>Use `<b>` tags</summary>\nx x\n</details>"), 3)

    def test_folded_code_no_longer_trips_the_length_check(self):
        style = {"body": {"outside_median_words": 144, "outside_prs": 14}}
        body = "word " * 150 + "\n\n<details><summary>Benchmark</summary>\n\n```js\n" + "a b c d\n" * 60 + "```\n</details>\n"
        self.assertFalse([k for k, _ in S.ai_tells(body, style) if k == "length"])
        self.assertTrue([k for k, _ in S.ai_tells("word " * 400, style) if k == "length"])



class TestTokenMetering(unittest.TestCase):
    """The peer reviewer exchange 2026-11-09: the shared headline is tokens per held-up finding. Each model call's usage is kept
    per model, summed into review.json (review passes vs verification), and `stats` prints tokens per review and per
    held-up finding. A review without complete counts is "not recorded", never 0."""

    @staticmethod
    def _run(payloads):
        from unittest import mock
        it = iter(payloads)

        def fake_run(cmd, **kw):
            p = next(it)
            if p == "timeout":
                raise subprocess.TimeoutExpired(cmd, 1)
            return subprocess.CompletedProcess(cmd, 0, p if isinstance(p, str) else json.dumps(p), "")
        b = U.Budget(None)
        with mock.patch.object(U.subprocess, "run", fake_run):
            for _ in payloads:
                try:
                    U.claude("p", "req-model", {"type": "object"}, ".", b)
                except U.Failed:
                    pass
        return b

    def test_claude_meters_usage_per_model(self):
        ok = {"structured_output": {}, "total_cost_usd": 0.1}
        b = self._run([
            # modelUsage wins over usage and keeps every model the CLI used
            dict(ok, usage={"input_tokens": 999}, modelUsage={
                "opus": {"inputTokens": 10, "outputTokens": 5, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 20},
                "haiku": {"inputTokens": 1, "outputTokens": 2}}),
            # top-level usage only: filed under the requested model
            dict(ok, usage={"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 0,
                            "cache_creation_input_tokens": 7}),
            # a failed call that still reports usage is metered (its tokens were spent)
            {"is_error": True, "subtype": "error_max_turns", "modelUsage": {"opus": {"outputTokens": 1}}},
            ok,                       # no usage at all
            "not json",               # unreadable output
            "[]",                     # JSON, but not an object: Failed, not an AttributeError
            "timeout",
        ])
        tokens, unmetered, _ = b.token_snapshot()
        self.assertEqual(tokens, {
            "opus": {"input": 10, "output": 6, "cache_read": 100, "cache_creation": 20},
            "haiku": {"input": 1, "output": 2, "cache_read": 0, "cache_creation": 0},
            "req-model": {"input": 3, "output": 4, "cache_read": 0, "cache_creation": 7}})
        self.assertEqual(unmetered, 4)
        self.assertAlmostEqual(b.spent, 0.3)
        s = U.token_summary(tokens, unmetered)
        self.assertEqual((s["total"], s["input"], s["output"], s["cache_read"], s["cache_creation"]),
                         (153, 14, 12, 100, 27))
        self.assertEqual(s["unmetered_calls"], 4)

    def test_fable_limit_falls_back_to_opus_for_that_call(self):
        """ReviewBench run 3: Fable 5.2 answered "You've hit your monthly spend limit" while Opus worked on the same
        account. That call alone moves to Opus and the budget notes it; other failures and other models don't move."""
        from unittest import mock
        fable, opus = U.MODELS["fable"], U.MODELS["opus"]
        limit = {"is_error": False, "subtype": "success", "result": "You've hit your monthly spend limit"}
        ok = {"structured_output": {"x": 1}, "total_cost_usd": 0.2}

        def run(payloads, model, env=None):
            seen, it = [], iter(payloads)

            def fake_run(cmd, **kw):
                seen.append(cmd[cmd.index("--model") + 1])
                return subprocess.CompletedProcess(cmd, 0, json.dumps(next(it)), "")
            b = U.Budget(None)
            with mock.patch.object(U.subprocess, "run", fake_run), mock.patch.dict(os.environ, env or {}):
                if env is None:
                    os.environ.pop("CRUCIBLE_FABLE_FALLBACK", None)
                try:
                    out = U.claude("p", model, {"type": "object"}, ".", b, kind="review")
                except U.Failed as e:
                    out = e
            return out, seen, b

        out, seen, b = run([limit, ok], fable)
        self.assertEqual(out, ({"x": 1}, 0.2)); self.assertEqual(seen, [fable, opus])
        self.assertEqual(b.fallback_snapshot(), [{"kind": "review", "from": fable, "to": opus,
                                                  "reason": "model call failed (success): You've hit your monthly spend limit"}])
        # a limit on Opus itself, or a non-limit failure on Fable: no retry
        for model, first in ((opus, limit), (fable, {"is_error": True, "subtype": "error_max_turns"})):
            out, seen, b = run([first, ok], model)
            self.assertIsInstance(out, U.Failed); self.assertEqual(seen, [model]); self.assertEqual(b.fallback_snapshot(), [])
        # the fallback limited too: the second failure is the one raised
        out, seen, _ = run([limit, limit], fable)
        self.assertIsInstance(out, U.Failed); self.assertEqual(seen, [fable, opus])
        # switched off, or pointed at another model by short name
        out, seen, _ = run([limit, ok], fable, {"CRUCIBLE_FABLE_FALLBACK": "off"})
        self.assertIsInstance(out, U.Failed); self.assertEqual(seen, [fable])
        # an older Claude Code that refuses Fable outright (GitHub #2, CLI 2.1.285/2.1.286): that call moves to Opus too
        old_cli = {"is_error": True, "subtype": "success",
                   "result": "API Error: 400 Claude Code 2.1.285 does not support this model; version 2.1.290 or newer is required"}
        out, seen, b = run([old_cli, ok], fable)
        self.assertEqual(out, ({"x": 1}, 0.2)); self.assertEqual(seen, [fable, opus])
        self.assertEqual(len(b.fallback_snapshot()), 1)
        out, seen, _ = run([limit, ok], fable, {"CRUCIBLE_FABLE_FALLBACK": "sonnet"})
        self.assertEqual(seen, [fable, U.MODELS["sonnet"]])
        # SubBudget/HeldBudget views note it on the parent
        b = U.Budget(5.0)
        V.HeldBudget(V.SubBudget(b, 1.0), 0.1).note_fallback("verify", fable, opus, "spend limit")
        self.assertEqual(len(b.fallback_snapshot()), 1)
        self.assertEqual(V.token_fields(b, None)["model_fallbacks"][0]["kind"], "verify")

    def test_tool_less_calls_run_uncached(self):
        """A one-request call never re-reads its cache, so it runs with prompt caching off; tool loops keep it, and
        CRUCIBLE_NO_TOOLS_CACHE=1 turns it back on for tool-less calls."""
        from unittest import mock
        seen = []

        def fake_run(cmd, **kw):
            seen.append(kw["env"].get("DISABLE_PROMPT_CACHING"))
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"structured_output": {}, "total_cost_usd": 0}), "")

        with mock.patch.object(U.subprocess, "run", fake_run), \
                mock.patch.dict(os.environ, {"DISABLE_PROMPT_CACHING": ""}):
            os.environ.pop("DISABLE_PROMPT_CACHING")
            os.environ.pop("CRUCIBLE_NO_TOOLS_CACHE", None)
            U.claude("p", "m", {"type": "object"}, ".", tools=None)
            U.claude("p", "m", {"type": "object"}, ".", tools=[])
            U.claude("p", "m", {"type": "object"}, ".")                      # default: read tools
            U.claude("p", "m", {"type": "object"}, ".", tools=U.TOOLS_RUN)
            os.environ["CRUCIBLE_NO_TOOLS_CACHE"] = "1"
            U.claude("p", "m", {"type": "object"}, ".", tools=None)
        self.assertEqual(seen, ["1", "1", None, None, None])

    def _stream(self, root, result=None):
        """A stream-json stdout as the CLI writes it (shape checked on Claude Code 2.1.325)."""
        ev = [{"type": "system", "subtype": "init"},
              {"type": "assistant", "message": {"content": [
                  {"type": "text", "text": "looking"},
                  {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(root, "src", "a.cs"),
                                                                 "offset": 80, "limit": 20}},
                  {"type": "tool_use", "name": "Grep", "input": {"pattern": "CreateCredential\\(",
                                                                 "path": os.path.join(root, "pkg")}}]}},
              {"type": "user", "message": {"content": [{"type": "tool_result", "content": "secret file text"}]}},
              {"type": "assistant", "message": {"content": [
                  {"type": "tool_use", "name": "Bash", "input": {"command": f"git grep -n ao.js {root}/packages"}},
                  {"type": "tool_use", "name": "Read", "input": {"file_path": "/home/someone/.bashrc"}},
                  {"type": "tool_use", "name": "Glob", "input": {"pattern": "**/*.entity.ts"}},
                  {"type": "tool_use", "name": "StructuredOutput", "input": {"findings": []}}]}},
              result or {"type": "result", "subtype": "success", "structured_output": {"findings": []},
                         "total_cost_usd": 0.25}]
        return "\n".join(json.dumps(e) for e in ev) + "\n"

    def test_tool_trace_parsed_from_stream_json(self):
        """A stream-json run keeps what the model read and searched, paths relative to the checkout and no path
        outside it; the result event is what --output-format json printed whole."""
        root = os.path.realpath(tempfile.mkdtemp())
        d, trace, n = U.parse_cli_output(self._stream(root), root)
        self.assertEqual(n, 5)
        self.assertEqual(d["structured_output"], {"findings": []})
        self.assertEqual(d["total_cost_usd"], 0.25)
        self.assertEqual(trace, [
            {"tool": "Read", "arg": os.path.join("src", "a.cs"), "lines": "80+20"},
            {"tool": "Grep", "arg": "CreateCredential\\(", "path": "pkg"},
            {"tool": "Bash", "arg": "git grep -n ao.js packages"},
            {"tool": "Read", "arg": ".../.bashrc"},
            {"tool": "Glob", "arg": "**/*.entity.ts"}])
        self.assertNotIn("secret file text", json.dumps(trace))      # tool results are never kept
        self.assertNotIn("someone", json.dumps(trace))
        # plain json output (one object) still parses, with no trace; no result event at all is a failure
        self.assertEqual(U.parse_cli_output('{"structured_output": {}, "total_cost_usd": 0}'),
                         ({"structured_output": {}, "total_cost_usd": 0}, [], 0))
        with self.assertRaises(ValueError):
            U.parse_cli_output('{"type": "system"}\n{"type": "assistant", "message": {"content": []}}\n')
        with self.assertRaises(ValueError):
            U.parse_cli_output("not json")

    def test_tool_trace_cap_and_arg_length(self):
        ev = [{"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Grep", "input": {"pattern": "x" * 500}}] * (U.TRACE_MAX_CALLS + 7)}},
              {"type": "result", "structured_output": {}}]
        _, trace, n = U.parse_cli_output("\n".join(json.dumps(e) for e in ev), "/nonexistent")
        self.assertEqual(len(trace), U.TRACE_MAX_CALLS)
        self.assertEqual(n, U.TRACE_MAX_CALLS + 7)
        self.assertEqual(len(trace[0]["arg"]), U.TRACE_ARG_CHARS)
        # a cut trace says so, with the real count; a whole one doesn't (self-review review113)
        b = U.Budget(None)
        b.note_trace("review", "m", trace, n, "pass 1: a.py")
        b.note_trace("verify", "m", trace[:2], 2)
        t = b.trace_snapshot()
        self.assertEqual((t[0]["n_calls"], t[0].get("truncated"), t[0]["label"]), (n, True, "pass 1: a.py"))
        self.assertEqual((t[1]["n_calls"], "truncated" in t[1], "label" in t[1]), (2, False, False))

    def test_tool_trace_keeps_no_home_or_outside_file_path(self):
        """A tool's file path outside the checkout is cut to a basename (a relative path that climbs out, ~/x); in free
        text (a Glob pattern, a shell command) home directories fold to ~ and other absolute paths stay; a sibling
        directory sharing the checkout's prefix is not mistaken for the checkout (self-review review113, review114)."""
        base = os.path.realpath(tempfile.mkdtemp())
        root = os.path.join(base, "repo")
        os.makedirs(root)
        home = os.path.expanduser("~")
        cases = [
            ("Read", {"file_path": "../../etc/passwd"}, {"tool": "Read", "arg": ".../passwd"}),
            ("Read", {"file_path": "~/.ssh/config"}, {"tool": "Read", "arg": ".../config"}),
            ("Read", {"file_path": "src/../src/a.py"}, {"tool": "Read", "arg": os.path.join("src", "a.py")}),
            ("Glob", {"pattern": "/home/alice/secret/**/*.py"}, {"tool": "Glob", "arg": "~/secret/**/*.py"}),
            ("Grep", {"pattern": "x", "path": "/Users/bob/notes"}, {"tool": "Grep", "arg": "x", "path": ".../notes"}),
            ("Bash", {"command": f"cat {home}/notes.txt /Users/bob/x"}, {"tool": "Bash", "arg": "cat ~/notes.txt ~/x"}),
            ("Bash", {"command": f"ls {root} {root}/src {root}x"}, {"tool": "Bash", "arg": f"ls . src {root}x"}),
            ("Bash", {"command": "cat /etc/hosts"}, {"tool": "Bash", "arg": "cat /etc/hosts"}),       # not private
            ("WebFetch", {"url": "file:///home/carol/a"}, {"tool": "WebFetch", "arg": '{"url": "file://~/a"}'}),
        ]
        for name, inp, want in cases:
            with self.subTest(name=name, inp=inp):
                self.assertEqual(U.trace_entry(name, inp, root), want)

    def test_timed_out_call_keeps_what_it_read(self):
        """A call cut by its timeout still leaves the tool calls it made before the cut, marked timed_out."""
        from unittest import mock
        root = os.path.realpath(tempfile.mkdtemp())
        part = self._stream(root).splitlines()[:2]          # init + the first assistant turn, no result

        def fake_run(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1, output="\n".join(part).encode())

        b = U.Budget(None)
        with mock.patch.object(U.subprocess, "run", fake_run), mock.patch.dict(os.environ, {"CRUCIBLE_TOOL_TRACE": "1"}):
            with self.assertRaisesRegex(U.Failed, "timed out"):
                U.claude("p", "m", {"type": "object"}, root, budget=b, kind="verify", label="a.py:3 x")
        t = b.trace_snapshot()
        self.assertEqual([(x["kind"], x["n_calls"], x.get("timed_out"), x["label"]) for x in t],
                         [("verify", 2, True, "a.py:3 x")])
        self.assertEqual(t[0]["calls"][0], {"tool": "Read", "arg": os.path.join("src", "a.cs"), "lines": "80+20"})

    def test_tool_calls_stream_and_land_in_review_json_fields(self):
        """Calls with tools run with stream-json --verbose and leave their trace on the budget (and so in
        review.json's tool_trace); tool-less calls and CRUCIBLE_TOOL_TRACE=0 keep plain json and record nothing."""
        from unittest import mock
        root = os.path.realpath(tempfile.mkdtemp())
        cmds = []

        def fake_run(cmd, **kw):
            cmds.append(cmd)
            fmt = cmd[cmd.index("--output-format") + 1]
            out = self._stream(root) if fmt == "stream-json" else json.dumps(
                {"structured_output": {"findings": []}, "total_cost_usd": 0.1})
            return subprocess.CompletedProcess(cmd, 0, out, "")

        b = U.Budget(5.0)
        with mock.patch.object(U.subprocess, "run", fake_run), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRUCIBLE_TOOL_TRACE", None)
            out, cost = U.claude("p", "m", {"type": "object"}, root, budget=b, kind="review", label="pass 1: a.cs")
            self.assertEqual((out, cost), ({"findings": []}, 0.25))
            U.claude("p", "m", {"type": "object"}, root, budget=b, tools=None, kind="salvage")
            os.environ["CRUCIBLE_TOOL_TRACE"] = "0"
            U.claude("p", "m", {"type": "object"}, root, budget=b, kind="verify")
        self.assertIn("--verbose", cmds[0])
        self.assertEqual(cmds[0][cmds[0].index("--output-format") + 1], "stream-json")
        for c in cmds[1:]:
            self.assertEqual(c[c.index("--output-format") + 1], "json")
            self.assertNotIn("--verbose", c)
        t = V.token_fields(b, None)["tool_trace"]
        self.assertEqual([(x["kind"], x["model"], len(x["calls"]), x["label"]) for x in t],
                         [("review", "m", 5, "pass 1: a.cs")])
        self.assertAlmostEqual(b.spent, 0.45)
        # the CLI's failure text still surfaces when a stream run ends without a result event
        with mock.patch.object(U.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
                cmd, 1, '{"type": "system"}\n', "boom")), mock.patch.dict(os.environ, {"CRUCIBLE_TOOL_TRACE": "1"}):
            with self.assertRaisesRegex(U.Failed, "boom"):
                U.claude("p", "m", {"type": "object"}, root)

    def test_tool_trace_label_reaches_every_tools_call_site(self):
        """Each review-path call with tools names what it is about: a pass's files (first seat, second seat, nit and
        bug sweeps) or the claims a verifier call judges (one, a batch, a nit batch). Removing `label=` from any call
        site fails here (self-review review114)."""
        from unittest import mock
        f = lambda t, ln: {"severity": "medium", "file": "a.py", "line": ln, "title": t, "problem": "p",
                           "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "x",
                           "id": t}
        seen = {}

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            seen.setdefault(kw.get("kind"), []).append(kw.get("label"))
            props = schema.get("properties", {})
            if "verdicts" in props:
                return {"verdicts": []}, 0.0
            if "nits" in props:
                return {"nits": []}, 0.0
            if "findings" in props:
                return {"summary": "", "findings": []}, 0.0
            return {"keep": True, "severity": "medium", "method": "read", "actions": "a", "evidence": "e",
                    "confidence": "high"}, 0.0
        chs = [{"files": ["a.py", "b.py"], "text": "D1"}]
        home = tempfile.mkdtemp(prefix="crucible-home-")
        args = (chs, [], ".", "m", V.SubBudget(U.Budget(5.0), 1.0), "o__r", "a" * 40, "b" * 40, "", ["a.py"], [""])
        with mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}), mock.patch.object(V, "claude", fake):
            V.nit_sweep(*args, fresh=True, log=lambda *_: None)
            V.bug_sweep(*args, fresh=True, log=lambda *_: None)
            V.second_seat([(chs[0], "", "")], lambda ch, d, s: (ch["text"], ch["text"]), "m", U.Budget(None), ".",
                          fresh=True, log=lambda *_: None)
            V.verify_tiered(f("div by zero", 3), "code", ".", U.Budget(None), ["m"], fresh=True)
            V.verify_batched([(f("div by zero", 3), "c"), (f("leak", 9), "c")], ".", U.Budget(None), "m", fresh=True)
            V.verify_nits([f("typo", 4), f("name", 5)], ["c", "c"], ".", U.Budget(None), "m", fresh=True)
        self.assertEqual(seen["nit_sweep"], ["nit sweep: a.py, b.py"])
        self.assertEqual(seen["bug_sweep"], ["sweep: a.py, b.py"])
        self.assertEqual(seen["seat2"], ["seat2 pass 1: a.py, b.py"])
        self.assertEqual(seen["verify"][0], "a.py:3 div by zero")
        self.assertEqual(seen["verify"][1], "a.py:3 div by zero; a.py:9 leak")
        self.assertEqual(seen["verify_nits"], ["a.py:4 typo; a.py:5 name"])

    def test_review_and_verify_split(self):
        b = U.Budget(None)
        b.meter({"m": {"input": 1, "output": 1, "cache_read": 0, "cache_creation": 0}})   # before the passes
        before = b.token_snapshot()
        b.meter({"m": {"input": 10, "output": 5, "cache_read": 0, "cache_creation": 0}})
        b.meter(None)
        b.cached_call()
        after = b.token_snapshot()
        b.meter({"v": {"input": 2, "output": 2, "cache_read": 4, "cache_creation": 0}})
        b.cached_call(); b.cached_call()
        t = V.token_fields(b, (before, after))
        self.assertEqual((t["tokens_review"]["total"], t["tokens_review"]["unmetered_calls"]), (15, 1))
        self.assertEqual((t["tokens_review"]["cached_calls"], t["tokens_verify"]["cached_calls"]), (1, 2))
        self.assertEqual(t["tokens_review"]["by_model"], {"m": {"input": 10, "output": 5, "cache_read": 0, "cache_creation": 0}})
        self.assertEqual((t["tokens_verify"]["total"], t["tokens_verify"]["unmetered_calls"]), (10, 0))
        self.assertEqual(set(t["tokens_verify"]["by_model"]), {"m", "v"})
        # failed before the passes: everything is on the verify side, nothing is lost
        t = V.token_fields(b, None)
        self.assertEqual((t["tokens_review"]["total"], t["tokens_verify"]["total"]), (0, 25))
        rev = {"tokens_review": {"total": 1500, "unmetered_calls": 0}, "tokens_verify": {"total": 25, "unmetered_calls": 1}}
        self.assertEqual(V.tokens_note(rev), " · at least 1,525 tokens (review 1,500, verify 25; 1 call(s) without a token count)")
        self.assertEqual(V.tokens_note({"cost_usd": 1}), "")

    def test_tokens_and_cost_per_call_kind(self):
        # The peer reviewer 11-10 "caching off for one-shot calls that never re-read": the A/B needs the cache-write vs read
        # split per call kind, which review/verify-by-model metering could not give (salvage hid in "verify")
        from unittest import mock
        u = {"structured_output": {}, "total_cost_usd": 0.25,
             "modelUsage": {"m": {"inputTokens": 1, "outputTokens": 2, "cacheReadInputTokens": 30,
                                  "cacheCreationInputTokens": 40}}}
        outs = iter([json.dumps(u), json.dumps(u), json.dumps(u), "not json"])
        b = U.Budget(None)
        with mock.patch.object(U.subprocess, "run",
                               lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, next(outs), "")):
            U.claude("p", "m", {}, ".", b, kind="review")
            U.claude("p", "m", {}, ".", b, kind="review")
            U.claude("p", "m", {}, ".", b, tools=None, kind="salvage")
            with self.assertRaises(U.Failed):
                U.claude("p", "m", {}, ".", b, tools=None, kind="salvage")
        b.cached_call("review")
        k = b.kind_snapshot()
        self.assertEqual(sorted(k), ["review", "salvage"])
        self.assertEqual((k["review"]["calls"], k["review"]["cost_usd"], k["review"]["cache_creation"],
                          k["review"]["cache_read"], k["review"]["no_tools"], k["review"]["cached_calls"]),
                         (2, 0.5, 80, 60, False, 1))
        self.assertEqual((k["salvage"]["calls"], k["salvage"]["unmetered_calls"], k["salvage"]["no_tools"],
                          k["salvage"]["output"]), (2, 1, True, 2))
        # the per-kind counts add up to the per-model ones: nothing is metered twice or dropped
        tokens, unmetered, cached = b.token_snapshot()
        self.assertEqual(sum(v["cache_creation"] for v in k.values()), tokens["m"]["cache_creation"])
        self.assertEqual((unmetered, cached), (1, 1))
        self.assertEqual(V.token_fields(b, None)["tokens_by_kind"], k)

    def test_verify_kind_by_role(self):
        # self-review CR-14ebebac: the last tier was always "verify", so the cheap tier run alone (a routed docs round,
        # the re-check of carried findings) was counted as strong-tier spend
        from unittest import mock
        cheap, strong = U.MODELS["haiku"], "strong-model"
        # self-review CR-696d3f81: pin the cheap tier, so an ambient CRUCIBLE_VERIFY_CHEAP can't change the result
        with mock.patch.dict(os.environ, {"CRUCIBLE_VERIFY_CHEAP": cheap}):
            self.assertEqual([V.verify_kind(m, i, [cheap, strong]) for i, m in enumerate([cheap, strong])],
                             ["verify_cheap", "verify"])
            self.assertEqual(V.verify_kind(cheap, 0, [cheap]), "verify_cheap")
            self.assertEqual(V.verify_kind(strong, 0, [strong]), "verify")
            # CR-95987648: --no-tiers with the strong verifier set to the cheap model is still cheap-tier spend
            self.assertEqual([V.verify_kind(m, 0, V.verify_tiers(cheap, no_tiers=True)) for m in V.verify_tiers(cheap, True)],
                             ["verify_cheap"])
        with mock.patch.dict(os.environ, {"CRUCIBLE_VERIFY_CHEAP": "none"}):
            self.assertEqual(V.verify_kind(cheap, 0, [cheap]), "verify")      # tiering off: one strong tier

    def test_verify_tiered_labels_salvage_tiers_and_cache_hits(self):
        # self-review CR-eb6a290e / CR-32bc6c82: the labels are set at the call sites, so test them there
        from unittest import mock
        cheap, strong = U.MODELS["haiku"], "strong-model"

        def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
            budget.meter({model: {"input": 1, "output": 1, "cache_read": 0, "cache_creation": 5}}, kind, bool(tools), 0.01)
            if model == cheap and tools:
                raise U.NoStructuredOutput("prose", "the claim holds, I think")
            if not tools:                                          # the salvage transcription
                return {"keep": True, "severity": "medium", "method": "read", "actions": "", "evidence": "",
                        "confidence": "low"}, 0.0
            return {"keep": True, "severity": "medium", "method": "read", "actions": "a", "evidence": "e",
                    "confidence": "high"}, 0.01
        f = {"id": "CR-1", "file": "a.js", "line": 1, "severity": "medium", "title": "t", "problem": "p", "wrong_if": "w",
             "fix": "x", "caused_by_this_change": True, "reachable_in_real_use": True}
        old = V.claude
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": d, "CRUCIBLE_VERIFY_CHEAP": cheap}):
            V.claude = fake
            try:
                b = U.Budget(None)
                V.verify_tiered(f, "code", d, b, [cheap, strong])
                k = b.kind_snapshot()
                self.assertEqual({n: (v["calls"], v["no_tools"]) for n, v in k.items()},
                                 {"verify_cheap": (1, False), "salvage": (1, True), "verify": (1, False)})
                # again: the salvaged cheap verdict is not cached (the real verifier is retried), the strong one is
                b = U.Budget(None)
                V.verify_tiered(f, "code", d, b, [cheap, strong])
                k = b.kind_snapshot()
                self.assertEqual((k["verify"]["calls"], k["verify"]["cached_calls"]), (0, 1))
                self.assertEqual((k["verify_cheap"]["calls"], k["salvage"]["calls"]), (1, 1))
                # the cheap tier alone (re-check of a carried finding) is cheap-tier spend
                b = U.Budget(None)
                V.verify_tiered(dict(f, title="other"), "code", d, b, [cheap])
                self.assertEqual(sorted(b.kind_snapshot()), ["salvage", "verify_cheap"])
            finally:
                V.claude = old

    def test_stats_by_call_kind(self):
        from crucible import stats as ST
        f = TestStats._f

        def tok(total):
            return {"total": total, "input": total, "output": 0, "cache_read": 0, "cache_creation": 0,
                    "by_model": {}, "unmetered_calls": 0}

        def kind(calls, cost, write, read, no_tools=False):
            return {"calls": calls, "no_tools": no_tools, "cost_usd": cost, "unmetered_calls": 0, "cached_calls": 0,
                    "input": 0, "output": 0, "cache_read": read, "cache_creation": write}
        with tempfile.TemporaryDirectory() as root:
            for sha in ("s1", "s2", "s3"):
                TestStats._store(root, "o__p", sha, [f("CR-" + sha, sha)])
                p = os.path.join(root, "o__p", sha, "review.json")
                rev = U.read_json(p)
                rev.update(tokens_review=tok(10), tokens_verify=tok(10))
                if sha != "s3":                         # s3 was metered before per-kind metering
                    rev["tokens_by_kind"] = {"review": kind(2, 0.5, 100, 900),
                                             "salvage": kind(1, 0.01, 50, 0, no_tools=True)}
                U.write_json(p, rev)
            t = ST.tokens(ST.collect(root))
            self.assertEqual(t["by_kind_reviews"], 2)
            self.assertEqual(t["by_kind"]["review"]["cache_read"], 1800)
            self.assertEqual((t["by_kind"]["salvage"]["calls"], t["by_kind"]["salvage"]["no_tools"]), (2, True))
            text = ST.report(ST.collect(root))
            self.assertIn("By call kind (2 of 3 metered reviews): review 4 calls $1.00, cache write 200 / read 1,800; "
                          "salvage (no tools) 2 calls $0.02, cache write 100 / read 0.", text)
            self.assertEqual(json.loads(ST.to_json(ST.collect(root)))["tokens"]["by_kind"]["review"]["calls"], 4)
            # self-review CR-d3bb9ba2: the rows in --json carry by_kind too, rounded like every other cost
            for sha, c in (("s1", 0.1), ("s2", 0.2)):
                p = os.path.join(root, "o__p", sha, "review.json")
                rev = U.read_json(p); rev["tokens_by_kind"]["review"]["cost_usd"] = c; U.write_json(p, rev)
            self.assertEqual(json.loads(ST.to_json(ST.collect(root)))["overall"]["by_kind"]["review"]["cost_usd"], 0.3)
            # no review with the field: no line at all, rather than a row of zeros
            for sha in ("s1", "s2"):
                p = os.path.join(root, "o__p", sha, "review.json")
                rev = U.read_json(p); rev.pop("tokens_by_kind"); U.write_json(p, rev)
            self.assertNotIn("By call kind", ST.report(ST.collect(root)))

    def test_cache_hits_are_counted(self):
        # self-review CR-ce3e4b57: a hit makes no call, and the review that paid for it may be gone (a --force re-run
        # overwrites the same commit's review.json), so a review with hits looked fully metered at too few tokens
        old = os.environ.get("CRUCIBLE_CACHE")
        with tempfile.TemporaryDirectory() as d:
            os.environ["CRUCIBLE_CACHE"] = d
            try:
                b = U.Budget(None)
                V.cache_put("k", {"keep": True})
                self.assertEqual(V.cache_hit("k", b), {"keep": True})
                self.assertIsNone(V.cache_hit("missing", b))
                self.assertEqual(b.token_snapshot(), ({}, 0, 1))
            finally:
                if old is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = old

    def test_stats_tokens_per_held_up_on_metered_reviews_only(self):
        from crucible import stats as ST
        f = TestStats._f

        def tok(total, unm=0):
            return {"total": total, "input": total, "output": 0, "cache_read": 0, "cache_creation": 0,
                    "by_model": {}, "unmetered_calls": unm}
        with tempfile.TemporaryDirectory() as root:
            # legacy review: a held-up finding but no tokens; it must not dilute the ratio
            TestStats._store(root, "o__p", "s0", [f("CR-0", "old")], answers={"CR-0": {"disposition": "fixed", "at": "1"}})
            self.assertIn("Tokens: not recorded", ST.report(ST.collect(root)))
            self.assertEqual(json.loads(ST.to_json(ST.collect(root)))["tokens"], {"answered": False, "reason": "not recorded"})
            TestStats._store(root, "o__p", "s1", [f("CR-1", "a"), f("CR-2", "b"), f("CR-3", "c")],
                             answers={"CR-1": {"disposition": "fixed", "at": "1"}, "CR-2": {"disposition": "refuted", "at": "1"}})
            for sha, t in (("s1", (9000, 1000)), ("s2", (1000, 1000)), ("s3", (5000, 0)), ("s4", (0, 0))):
                if sha != "s1":
                    TestStats._store(root, "o__p", sha, [f("CR-4" + sha, "d" + sha)],
                                     answers={"CR-4s2": {"disposition": "deferred", "at": "1"}} if sha == "s2" else None)
                p = os.path.join(root, "o__p", sha, "review.json")
                rev = U.read_json(p)
                rev.update(tokens_review=tok(t[0]), tokens_verify=tok(t[1], unm=1 if sha == "s3" else 0))
                if sha == "s4":                       # a --force re-run served from the cache
                    rev["tokens_review"]["cached_calls"] = 1
                U.write_json(p, rev)
            s = ST.collect(root)
            t = ST.tokens(s)
            # s0 has no tokens, s3 had an unmetered call, s4 a cache hit: 2 of 5 metered, 12,000 tokens,
            # held up CR-1 + CR-4s2
            self.assertEqual((t["metered_reviews"], t["reviews"], t["total"], t["review"], t["verify"]), (2, 5, 12000, 10000, 2000))
            self.assertEqual((t["per_review"], t["held_up"], t["per_held_up"]), (6000, {"held": 2, "answered": 3}, 6000))
            self.assertEqual(ST.held_up(s["overall"]), (3, 4))      # the overall precision still counts every review
            text = ST.report(s)
            self.assertIn("Tokens (2 of 5 reviews metered): 6,000 per review", text)
            self.assertIn("Tokens per held-up finding: 6,000 (2/3 held up in the metered reviews", text)
            self.assertIn("too few to quote", text)
            self.assertEqual(json.loads(ST.to_json(s))["tokens"]["per_held_up"], 6000)
            self.assertEqual(ST.collect(root, project="o/q")["metered"]["metered_reviews"], 0)

    def test_stats_counts_done_reviews_with_no_model_work_apart(self):
        # 12-04 check-in (c): a 5-hour limit left "done" reviews whose every review pass failed; they found nothing
        # because nothing was reviewed, so stats names them on their own line and keeps them out of the tokens
        from crucible import stats as ST
        from crucible.review import HELD_PASS_REASON

        def tok(total):
            return {"total": total, "input": total, "output": 0, "cache_read": 0, "cache_creation": 0, "by_model": {}}
        limit = "You've hit your individual spend limit"
        with tempfile.TemporaryDirectory() as root:
            for sha, chunks, total in (
                    ("ok", [{"files": ["a.py"], "status": "failed", "reason": limit},
                            {"files": ["b.py"], "status": "reviewed"}], 9000),       # one pass came back: real work
                    ("lim", [{"files": ["a.py"], "status": "failed", "reason": limit}], 10),
                    ("bud", [{"files": ["a.py"], "status": "failed", "reason": U.BUDGET_EXHAUSTED},
                             {"files": ["b.py"], "status": "failed", "reason": HELD_PASS_REASON}], 0),
                    ("inc", [], 3000)):                      # an incremental round with no changed code: no pass
                TestStats._store(root, "o__p", sha)
                p = os.path.join(root, "o__p", sha, "review.json")
                rev = U.read_json(p)
                rev.update(coverage={"files": 2, "reviewed": 2, "chunks": chunks},
                           tokens_review=tok(total), tokens_verify=tok(0))
                U.write_json(p, rev)
            s = ST.collect(root)
            self.assertEqual(sorted(s["window"]["no_work"]), [limit, "budget"])
            text = ST.report(s)
            self.assertIn("Done with no model work: 2 of 4 reviews (1 on a failed call, e.g. \"You've hit your "
                          "individual spend limit\"; 1 refused by the budget).", text)
            t = ST.tokens(s)                                 # the two no-work reviews are out of the token mean
            self.assertEqual((t["metered_reviews"], t["total"], t["per_review"]), (2, 12000, 6000))
            self.assertEqual(json.loads(ST.to_json(s))["window"]["no_work"], s["window"]["no_work"])
            self.assertTrue(ST.no_work_line({"no_work": [], "in_window": 1}).startswith(
                "Done with no model work: 0 of 1 reviews"))

    def test_stats_counts_partial_input(self):
        """The peer reviewer 12-10 "count every skip": reviews that ran without part of their input get their own line."""
        from crucible import stats as ST
        with tempfile.TemporaryDirectory() as root:
            for sha, cov in (("full", {"files": 2, "reviewed": 2, "complete": True, "missing": [], "chunks": []}),
                             ("miss", {"files": 3, "reviewed": 1, "complete": False, "missing": ["b.py", "c.py"],
                                       "chunks": []}),
                             ("cut", {"files": 1, "reviewed": 1, "complete": False, "missing": [], "chunks": []}),
                             ("none", {"files": 1, "reviewed": 0, "complete": False, "missing": ["d.py"],  # no work:
                                       "chunks": [{"files": ["d.py"], "status": "failed", "reason": "limit"}]}),
                             ("old", None)):                 # a record with no coverage flag: not counted
                TestStats._store(root, "o__p", sha)
                p = os.path.join(root, "o__p", sha, "review.json")
                rev = U.read_json(p)
                rev.pop("coverage", None)
                if cov:
                    rev["coverage"] = cov
                U.write_json(p, rev)
            s = ST.collect(root)
            self.assertEqual(sorted(s["window"]["partial"]), [[], ["b.py", "c.py"]])
            self.assertEqual(s["window"]["no_work"], ["limit"])    # counted on its own line, not as partial
            self.assertIn("Partial input: 2 of 4 reviews with model work (coverage incomplete; 2 changed files never "
                          "reviewed). Their findings stay in the held figure.", ST.report(s))
            self.assertEqual(json.loads(ST.to_json(s))["window"]["partial"], s["window"]["partial"])
            self.assertEqual(ST.partial_line({"partial": [], "no_work": ["limit"], "in_window": 3}),  # 1 no-work review
                             "Partial input: 0 of 2 reviews with model work (each one read every changed file it was "
                             "given).")

    def test_run_review_stores_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            open(os.path.join(repo, "src/a.js"), "w").write("export const a = 1;\n")
            g("init", "-q", "-b", "main"); g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            open(os.path.join(repo, "src/a.js"), "w").write("export const a = 1;\nexport const f = xs => xs[xs.length];\n")
            g("commit", "-qam", "f")

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                review = "findings" in schema["properties"]
                budget.add(0.01)
                budget.note_trace(kind, model, [{"tool": "Read", "arg": "src/a.js"}], 1, label)   # as _claude_once does
                budget.meter({model: {"input": 100 if review else 7, "output": 10, "cache_read": 0, "cache_creation": 0}},
                             kind, bool(tools), 0.01)
                if review:
                    return {"summary": "s", "findings": [
                        {"severity": "medium", "file": "src/a.js", "line": 2, "title": "f reads past the end",
                         "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True,
                         "wrong_if": "w", "fix": "x"}]}, 0.01
                return {"keep": True, "severity": "medium", "method": "read", "actions": "a", "evidence": "e",
                        "confidence": "high"}, 0.01

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            V.claude = fake
            try:
                out = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
                rev = U.read_json(os.path.join(out, "review.json"))
                self.assertEqual(rev["status"], "done", rev.get("reason"))
                self.assertEqual(rev["tokens_review"]["total"], 110)
                self.assertEqual(rev["tokens_verify"]["total"], 17)   # one confident cheap-tier verdict, no escalation
                kinds = rev["tokens_by_kind"]
                self.assertEqual(sorted(kinds), ["review", "verify_cheap"])
                self.assertEqual((kinds["review"]["calls"], kinds["review"]["input"], kinds["review"]["cost_usd"]),
                                 (1, 100, 0.01))
                self.assertEqual((kinds["verify_cheap"]["calls"], kinds["verify_cheap"]["no_tools"]), (1, False))
                self.assertEqual(rev["tokens_review"]["unmetered_calls"] + rev["tokens_verify"]["unmetered_calls"], 0)
                self.assertIn("tokens (review 110, verify", V.report(rev, {}))
                self.assertEqual([(t["kind"], t["label"]) for t in rev["tool_trace"]],
                                 [("review", "pass 1: src/a.js"), ("verify_cheap", "src/a.js:2 f reads past the end")])
                from crucible import stats as ST
                self.assertTrue(ST.metered(rev))
                # a forced re-run of the same commit is served from the cache and overwrites the review that paid:
                # 0 tokens, so it must not count as metered
                out = V.run_review(repo, "main", force=True, offline=True, skip_checks=True, log=lambda *_: None)
                rev = U.read_json(os.path.join(out, "review.json"))
                self.assertEqual(rev["status"], "done", rev.get("reason"))
                self.assertEqual((rev["tokens_review"]["total"], rev["tokens_verify"]["total"]), (0, 0))
                self.assertEqual((rev["tokens_review"]["cached_calls"], rev["tokens_verify"]["cached_calls"]), (1, 1))
                self.assertFalse(ST.metered(rev))
                self.assertIn("2 served from cache", V.report(rev, {}))
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                if olds[3] is None:
                    os.environ.pop("CRUCIBLE_CACHE", None)
                else:
                    os.environ["CRUCIBLE_CACHE"] = olds[3]


class TestModelReplay(unittest.TestCase):
    """`crucible model-replay`: reviewer models re-review stored full rounds, scored by the author's answers."""
    L = {"id": "CR-a", "file": "a.py", "line": 10, "severity": "medium", "source": "review",
         "title": "Cache key ignores the draft", "wrong_if": "the key includes the draft hash"}

    def _store(self, root, repo, sha, rev, answers=None, mtime=None):
        d = os.path.join(root, repo, sha)
        os.makedirs(d)
        U.write_json(os.path.join(d, "review.json"), dict({"repo": repo, "sha": sha, "base": "b" + sha, "status": "done",
                                                           "review_model": "claude-opus-5-5", "findings": [],
                                                           "coverage": {"complete": True}}, **rev))
        if answers is not None:
            p = os.path.join(d, "answers.json")
            U.write_json(p, answers)
            if mtime:
                os.utime(p, (mtime, mtime))

    def test_match_needs_same_file_and_nearby_line_or_shared_wording(self):
        from crucible import modelreplay as M
        reworded = dict(self.L, line=12, title="Draft edits don't invalidate the verdict", wrong_if="x")
        far_same_words = dict(self.L, line=22)
        far_other_words = dict(self.L, line=22, title="Unrelated thing", wrong_if="nothing alike")
        self.assertIsNotNone(M.score(self.L, reworded))           # within LINE_NEAR: wording may differ
        self.assertIsNotNone(M.score(self.L, far_same_words))     # beyond it, the wording has to overlap
        self.assertIsNone(M.score(self.L, far_other_words))
        self.assertIsNone(M.score(self.L, dict(self.L, file="b.py")))
        self.assertIsNone(M.score(self.L, dict(self.L, line=10 + M.LINE_FAR + 1)))
        # one-to-one, the best pair first: the exact copy takes the label, the reworded one is left unmatched
        self.assertEqual(M.match([self.L], [reworded, dict(self.L)]), {0: 1})
        self.assertEqual(M.match([self.L, dict(self.L, line=40, title="Other")], [dict(self.L)]), {0: 0})

    def test_rounds_label_full_rounds_by_answers_from_any_round_of_the_repo(self):
        from crucible import modelreplay as M
        draft_f = dict(self.L, id="CR-d", file="PR_DRAFT.md")
        other = dict(self.L, id="CR-u", title="Never answered")
        with tempfile.TemporaryDirectory() as root:
            # the full round raised CR-a; the author answered it on the later incremental round
            self._store(root, "o__p", "s1", {"started": "2026-11-05", "findings": [self.L, draft_f, other],
                                             "inputs": {"draft": "/w/PR_DRAFT.md"}}, {}, mtime=1000)
            self._store(root, "o__p", "s2", {"started": "2026-11-06", "findings": [self.L],
                                             "incremental": {"from": "s1"}},
                        {"CR-a": {"disposition": "fixed"}, "CR-d": {"disposition": "refuted"}}, mtime=2000)
            self._store(root, "o__q", "q1", {"started": "2026-11-07", "findings": [self.L], "review_model": "claude-sonnet-5-5"},
                        {"CR-a": {"disposition": "refuted"}})
            self._store(root, "JROtto5__crucible", "c1", {"started": "2026-11-08", "findings": [self.L]},
                        {"CR-a": {"disposition": "refuted"}})
            self._store(root, "o__p", "s0", {"started": "2026-11-04", "findings": [self.L], "coverage": {"complete": False}})
            self._store(root, "o__p", "s9", {"started": "2026-11-03", "findings": [self.L], "coverage": None})
            # incomplete but with nothing answered: not a candidate either way, so not counted
            self._store(root, "o__p", "s8", {"started": "2026-11-02", "findings": [other], "coverage": None})
            sk = {}
            got = M.rounds(root, "claude-opus-5-5", skipped=sk)
            self.assertEqual(sk, {M.INCOMPLETE: 2})
            # incremental, sonnet-reviewed, incomplete and self rounds are left out
            self.assertEqual([(r["repo"], r["sha"]) for r in got], [("o__p", "s1")])
            self.assertEqual([(f["id"], f["disposition"]) for f in got[0]["labelled"]], [("CR-a", "fixed")])  # draft out
            self.assertEqual([r["sha"] for r in M.rounds(root, "claude-opus-5-5", include_self=True)], ["c1", "s1"])
            # a later answer to the same id wins
            self._store(root, "o__p", "s3", {"started": "2026-11-09", "findings": [], "incremental": {"from": "s2"}},
                        {"CR-a": {"disposition": "refuted"}}, mtime=3000)
            self.assertEqual(M.rounds(root, "claude-opus-5-5")[0]["labelled"][0]["disposition"], "refuted")

    def test_pick_takes_each_projects_newest_in_turn(self):
        from crucible import modelreplay as M
        c = [{"repo": r, "started": t} for r, t in (("a", "9"), ("a", "8"), ("a", "7"), ("b", "6"), ("c", "5"))]
        self.assertEqual([(r["repo"], r["started"]) for r in M.pick(c, 4)], [("a", "9"), ("b", "6"), ("c", "5"), ("a", "8")])

    def test_score_arm_counts_raw_and_kept_and_lists_the_rest(self):
        from crucible import modelreplay as M
        held = dict(self.L, disposition="fixed")
        refuted = dict(self.L, id="CR-r", file="b.py", title="Leaks a handle", disposition="refuted")
        missed = dict(self.L, id="CR-m", file="c.py", title="Missing await", disposition="deferred")
        r = {"labelled": [held, refuted, missed], "inputs": {"draft": "/w/PR_DRAFT.md"}}
        review = {"findings": [dict(self.L, title="Draft change keeps old verdict"), dict(self.L, file="z.py", title="New"),
                               dict(self.L, file="PR_DRAFT.md", title="Too long")],
                  "dropped": [dict(refuted)], "cost_usd": 0.5,
                  "tokens_review": {"total": 100}, "tokens_verify": {"total": 20}}
        s = M.score_arm(r, review)
        self.assertEqual((s["held"], s["refuted"], s["found_held"], s["kept_held"]), (2, 1, 1, 1))
        self.assertEqual((s["found_refuted"], s["kept_refuted"]), (1, 0))      # raised, then dropped by verification
        self.assertEqual((s["kept"], s["raw"], s["tokens"]), (2, 3, 120))      # the draft finding isn't counted
        self.assertEqual([f["file"] for f in s["unlabelled"]], ["z.py"])
        self.assertEqual([f["id"] for f in s["missed_held"]], ["CR-m"])
        rows = [dict(r, repo="o__p", sha="s" * 12, arms={"claude-opus-5-5": s, "claude-sonnet-5-5": s})]
        out = M.report(rows, {"an arm failed": 1}, ["claude-opus-5-5", "claude-sonnet-5-5"])
        self.assertIn("held-up findings re-found 1/2 raw, kept 1/2", out)
        self.assertIn("$ per held-up finding kept $0.50", out)
        self.assertIn("skipped 1: an arm failed", out)
        self.assertIn("c.py:10 [medium] Missing await", out)

    def test_run_arm_reviews_a_throwaway_checkout_read_only_in_a_throwaway_home(self):
        from crucible import modelreplay as M
        with tempfile.TemporaryDirectory() as tmp:
            clone = os.path.join(tmp, "clone")
            os.makedirs(clone)
            for cmd in (["init", "-q"], ["remote", "add", "upstream", "https://github.com/o/p.git"]):
                U.git(clone, *cmd)
            with open(os.path.join(clone, "a.py"), "w") as fh:
                fh.write("x = 1\n")
            U.git(clone, "add", "a.py")
            U.git(clone, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
            sha = U.git(clone, "rev-parse", "HEAD").strip()
            proj = os.path.join(U.HOME, "projects", "o__p")
            os.makedirs(proj, exist_ok=True)
            with open(os.path.join(proj, "rules.md"), "w") as fh:
                fh.write("learned")
            seen = {}

            def fake_run(cmd, *a, env=None, **kw):
                if "crucible" not in cmd:                              # git calls go through
                    return real(cmd, *a, env=env, **kw)
                seen.update(cmd=cmd, env=env)
                tree = cmd[cmd.index("review") + 1]
                seen["key"] = U.project_key(tree)
                seen["rules"] = os.path.exists(os.path.join(env["CRUCIBLE_HOME"], "projects", "o__p", "rules.md"))
                d = os.path.join(env["CRUCIBLE_HOME"], "reviews", "o__p", sha)
                os.makedirs(d)
                U.write_json(os.path.join(d, "review.json"), {"status": seen.get("status", "done"), "findings": [],
                                                              "coverage": {"complete": True},
                                                              "review_model": seen.get("ran", env["CRUCIBLE_REVIEW_MODEL"])})
                return subprocess.CompletedProcess(cmd, 1, "", "")

            r = {"repo": "o__p", "sha": sha, "base": sha, "inputs": {"draft": "/gone/PR_DRAFT.md", "draft_sha": "x"}}
            real = M.subprocess.run
            M.subprocess.run = fake_run
            try:
                os.environ["CRUCIBLE_VERIFY_MODEL"] = "pinned"
                os.environ["CRUCIBLE_ROUTE"] = "1"
                rev = M.run_arm(clone, r, "claude-sonnet-5-5", os.path.join(tmp, "w"))
                self.assertEqual(rev["status"], "done")
                for flag in ("--no-exec", "--offline", "--full", "--fresh", "--force"):
                    self.assertIn(flag, seen["cmd"])
                self.assertNotIn("--draft", seen["cmd"])                # the stored draft is gone
                self.assertEqual(seen["env"]["CRUCIBLE_REVIEW_MODEL"], "claude-sonnet-5-5")
                self.assertNotIn("CRUCIBLE_VERIFY_MODEL", seen["env"])  # the arm's own verifier pick
                self.assertNotIn("CRUCIBLE_ROUTE", seen["env"])         # routing could swap the reviewer
                self.assertNotEqual(seen["env"]["CRUCIBLE_HOME"], U.HOME)
                self.assertEqual(seen["key"], "o__p")                   # so the learned rules apply
                self.assertTrue(seen["rules"])
                seen["ran"] = "claude-sonnet-5-5"                        # e.g. routed to another reviewer
                with self.assertRaises(U.Failed):
                    M.run_arm(clone, r, "claude-opus-5-5", os.path.join(tmp, "w3"))
                seen.pop("ran")
                seen["status"] = "running"
                with self.assertRaises(U.Failed):
                    M.run_arm(clone, r, "claude-opus-5-5", os.path.join(tmp, "w2"))
                # a partial clone whose origin is a fork: checkout() copies that origin, upstream must still win
                U.git(clone, "remote", "add", "origin", "https://github.com/me/p.git")
                U.git(clone, "config", "remote.origin.promisor", "true")
                tree, home = M._prepare(clone, r, os.path.join(tmp, "w4"), "a/b")
                self.assertEqual(U.project_key(tree), "o__p")
                self.assertEqual(os.path.dirname(tree), os.path.join(tmp, "w4"))   # "a/b" didn't nest a directory
                with self.assertRaises(U.Failed):                                 # wrong project: fail before paying
                    M._prepare(clone, dict(r, repo="x__y"), os.path.join(tmp, "w5"), "opus")
            finally:
                M.subprocess.run = real
                os.environ.pop("CRUCIBLE_VERIFY_MODEL", None)
                os.environ.pop("CRUCIBLE_ROUTE", None)
                shutil.rmtree(proj, ignore_errors=True)
            self.assertFalse(os.path.exists(os.path.join(U.HOME, "reviews", "o__p")))

    def test_report_takes_any_model_id_and_counts_a_repeated_arm_once(self):
        from crucible import modelreplay as M
        a = M.score_arm({"labelled": [dict(self.L, disposition="fixed")], "inputs": {}}, {"findings": [dict(self.L)]})
        rows = [{"repo": "o__p", "sha": "s" * 12, "arms": {"claude-opus-5-5": a, "nodash": a}}]
        out = M.report(rows, {}, ["claude-opus-5-5", "nodash", "nodash"])
        self.assertIn("opus 1/0/0", out)
        self.assertIn("nodash 1/0/0", out)
        self.assertEqual(out.count("- review nodash: held-up findings re-found 1/1 raw"), 1)
        self.assertIn("favours it", out)                         # the label bias is stated in the report

    def test_draft_is_passed_only_while_its_text_has_the_stored_hash(self):
        from crucible import modelreplay as M
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "PR_DRAFT.md")
            with open(path, "w") as fh:
                fh.write("Fixes #3.\n")
            want = hashlib.sha256(R.submitted_text("Fixes #3.\n").encode()).hexdigest()[:16]
            self.assertEqual(M.draft_still_matches({"inputs": {"draft": path, "draft_sha": want}}), path)
            self.assertIsNone(M.draft_still_matches({"inputs": {"draft": path, "draft_sha": "0" * 16}}))
            copy = os.path.join(tmp, "drafts", want + ".md")
            os.makedirs(os.path.dirname(copy))
            with open(copy, "w") as fh:
                fh.write("Fixes #3.\n")
            with open(path, "w") as fh:
                fh.write("Fixes #3 and #4.\n")                     # edited after the round
            r = {"inputs": {"draft": path, "draft_sha": want}, "draft_copy": copy}
            self.assertEqual(M.draft_still_matches(r), copy)        # the kept copy is the judged text
            os.remove(path)
            self.assertEqual(M.draft_still_matches(r), copy)
            with open(copy, "w") as fh:
                fh.write("tampered\n")
            self.assertIsNone(M.draft_still_matches(r))

    def test_rounds_carry_the_kept_draft_copy(self):
        from crucible import modelreplay as M
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, "o__p", "s" * 40)
            os.makedirs(d)
            U.write_json(os.path.join(d, "review.json"), {
                "status": "done", "review_model": "m", "sha": "s" * 40, "base": "b", "coverage": {"complete": True},
                "inputs": {"draft": None, "draft_sha": "h"}, "draft_copy": os.path.join("drafts", "h.md"),
                "findings": [dict(self.L, id="F1", source="review")]})
            U.write_json(os.path.join(d, "answers.json"), {"F1": {"disposition": "fixed"}})
            got = M.rounds(root, "m")
            self.assertEqual(len(got), 1, got)
            self.assertEqual(got[0]["draft_copy"], os.path.join(d, "drafts", "h.md"))

    def test_run_pairs_arms_and_leaves_out_a_round_any_arm_failed(self):
        from crucible import modelreplay as M
        rounds = [{"repo": r, "sha": s, "base": "b", "started": t, "inputs": {}, "labelled": [dict(self.L, disposition="fixed")]}
                  for r, s, t in (("o__a", "a1", "3"), ("o__b", "b1", "2"), ("o__c", "c1", "1"))]
        calls = []

        def fake_arm(clone, r, model, tmp, budget=None, log=None):
            calls.append((r["sha"], model))
            if r["sha"] == "b1" and model == "claude-sonnet-5-5":
                raise U.Failed("review incomplete")
            return {"findings": [dict(self.L)], "cost_usd": 0.1}

        saved = (M.rounds, M.anchoring.find_clones, M.anchoring.has_commit, M.run_arm)
        def fake_rounds(root, model, inc=False, skipped=None):
            skipped[M.INCOMPLETE] = 2
            return rounds
        M.rounds = fake_rounds
        M.anchoring.find_clones = lambda dirs: ["/clone"]
        M.anchoring.has_commit = lambda c, sha: sha != "c1"
        M.run_arm = fake_arm
        shutil.rmtree(M.ARMS, ignore_errors=True)
        try:
            rows, skipped, _ = M.run("/r", ["/c"], ["claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5-5"], n=5,
                                     log=lambda m: None)
        finally:
            M.rounds, M.anchoring.find_clones, M.anchoring.has_commit, M.run_arm = saved
            shutil.rmtree(M.ARMS, ignore_errors=True)
        self.assertEqual([r["sha"] for r in rows], ["a1"])
        self.assertEqual(sorted(rows[0]["arms"]), ["claude-opus-5-5", "claude-sonnet-5-5"])
        self.assertEqual(skipped, {"no local clone has the commit and its base": 1, "an arm failed": 1,
                                   "excluded (--exclude)": 0, M.INCOMPLETE: 2})
        self.assertIn("skipped 2: stored round's coverage incomplete", M.report(rows, skipped, ["claude-opus-5-5"]))
        self.assertEqual(sum(1 for sha, m in calls if sha == "a1"), 2)      # the repeated opus arm ran once

    def test_run_reuses_kept_arms_so_a_bigger_sample_pays_only_for_new_rounds(self):
        from crucible import modelreplay as M
        mk = lambda repo, sha, t: {"repo": repo, "sha": sha, "base": "b" + sha, "started": t, "inputs": {},
                                   "labelled": [dict(self.L, disposition="fixed")]}
        stored = [mk("o__a", "a1", "3"), mk("o__b", "b1", "2")]
        calls = []

        def fake_arm(clone, r, model, tmp, budget=None, log=None):
            calls.append((r["sha"], model))
            if r["sha"] == "c1" and model == "claude-sonnet-5-5":
                raise U.Failed("usage limit")
            return {"findings": [dict(self.L)], "cost_usd": 0.25, "review_model": model}

        saved = (M.rounds, M.anchoring.find_clones, M.anchoring.has_commit, M.run_arm, M.pipeline_version)
        M.rounds = lambda root, model, inc=False, skipped=None: list(stored)
        M.anchoring.find_clones = lambda dirs: ["/clone"]
        M.anchoring.has_commit = lambda c, sha: True
        M.run_arm = fake_arm
        models = ["claude-opus-5-5", "claude-sonnet-5-5"]
        go = lambda n, **kw: M.run("/r", ["/c"], models, n=n, budget=0.8, log=lambda m: None, **kw)
        shutil.rmtree(M.ARMS, ignore_errors=True)
        try:
            rows, _, spent = go(1)
            self.assertEqual([r["sha"] for r in rows], ["a1"])
            self.assertEqual((len(calls), spent), (2, 0.5))
            # a newer round lands; the next, bigger run keeps a1 (both arms kept), runs only what it adds
            stored.insert(0, mk("o__c", "c1", "4"))
            calls.clear()
            rows, skipped, spent = go(3)
            self.assertEqual([r["sha"] for r in rows], ["a1", "b1"])            # c1's sonnet arm failed
            self.assertNotIn(("a1", "claude-opus-5-5"), calls)
            self.assertEqual(sorted(calls), sorted([("c1", "claude-opus-5-5"), ("c1", "claude-sonnet-5-5"),
                                                    ("b1", "claude-opus-5-5"), ("b1", "claude-sonnet-5-5")]))
            self.assertTrue(all(a["reused"] for a in rows[0]["arms"].values()))
            self.assertFalse(any(a["reused"] for a in rows[1]["arms"].values()))
            out = M.report(rows, skipped, models, spent)
            self.assertIn("2 of 4 arms reused from an earlier run", out)
            # c1's opus arm was paid for though its round was left out: b1 $0.50 + c1 opus $0.25
            self.assertIn("this run spent $0.75 on the arms it ran", out)
            # c1's opus arm was kept; the retry runs only sonnet
            calls.clear()
            M.run_arm = lambda clone, r, model, tmp, budget=None, log=None: (
                calls.append((r["sha"], model)) or {"findings": [], "cost_usd": 0.1, "review_model": model})
            rows, _, _ = go(3)
            self.assertEqual(calls, [("c1", "claude-sonnet-5-5")])
            self.assertEqual(len(rows), 3)
            # another budget is another run: nothing reused
            calls.clear()
            M.run("/r", ["/c"], models, n=1, budget=2.0, log=lambda m: None)
            self.assertEqual(len(calls), 2)
            # a changed review pipeline (a prompt edit) doesn't reuse arms made by the old one
            calls.clear()
            M.pipeline_version = lambda: "other"
            go(1)
            self.assertEqual(len(calls), 2)
            M.pipeline_version = saved[4]
            # nor does a changed prompt input of the project (learned rules, STYLE.md, memory, style.json)
            go(3)                                        # c1 was re-run under "other": settle it on the real version
            proj = os.path.join(U.HOME, "projects", "o__a")
            os.makedirs(proj, exist_ok=True)
            try:
                for f in M.PROJECT_INPUTS:
                    with open(os.path.join(proj, f), "w") as fh:
                        fh.write("new " + f)
                    calls.clear()
                    go(3)
                    self.assertEqual(sorted(calls), [("a1", "claude-opus-5-5"), ("a1", "claude-sonnet-5-5")], f)
                # files every review or waiver rewrites aren't prompt inputs: they don't cost the kept arms
                for f in ("branches.json", "waivers.json", "meta.json"):
                    U.write_json(os.path.join(proj, f), {"touched": f})
                calls.clear()
                go(3)
                self.assertEqual(calls, [])
            finally:
                shutil.rmtree(proj, ignore_errors=True)
            # --fresh re-runs; --exclude leaves a round out and counts it
            calls.clear()
            rows, skipped, _ = go(3, fresh=True, exclude=("a1",))
            self.assertEqual(sorted({s for s, _ in calls}), ["b1", "c1"])
            self.assertEqual(skipped["excluded (--exclude)"], 1)
            self.assertNotIn("reused", M.report(rows, skipped, models))
        finally:
            M.rounds, M.anchoring.find_clones, M.anchoring.has_commit, M.run_arm, M.pipeline_version = saved
            shutil.rmtree(M.ARMS, ignore_errors=True)
        self.assertTrue(M.ARMS.startswith(U.HOME))                          # never the real ~/.crucible in tests

    def test_pick_prefers_replayed_rounds_but_keeps_one_project_at_a_time(self):
        from crucible import modelreplay as M
        c = [{"repo": r, "sha": s, "started": t}
             for r, s, t in (("A", "a1", "9"), ("A", "a2", "8"), ("B", "b1", "7"), ("C", "c1", "6"), ("A", "a3", "5"),
                             ("D", "d1", "4"))]
        got = lambda n, prefer: [r["sha"] for r in M.pick(c, n, prefer)]
        # all replayed: the same balanced sample as without a cache, not the newest three (a1, a2, b1)
        every = {(r["repo"], r["sha"]) for r in c}
        self.assertEqual(got(3, every), ["a1", "b1", "c1"])
        # an older replayed round wins within its project, and projects with one come first
        self.assertEqual(got(2, {("A", "a3"), ("D", "d1")}), ["a3", "d1"])
        self.assertEqual(got(4, {("D", "d1")}), ["d1", "a1", "b1", "c1"])

    def test_pipeline_version_follows_what_review_runs(self):
        from crucible import modelreplay as M
        real = os.path.dirname(M.__file__)
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "crucible")
            shutil.copytree(real, pkg, ignore=shutil.ignore_patterns("__pycache__"))
            files = M.pipeline_files(pkg)
            for f in ("review.py", "cli.py", "util.py", "readiness.py", "style.py", "catalog.py"):
                self.assertIn(f, files)
            for f in ("modelreplay.py", "assist.py", "learn.py", "stats.py", "__init__.py"):
                self.assertNotIn(f, files)
            v = M.pipeline_version(pkg)
            self.assertEqual((len(v), v), (16, M.pipeline_version(pkg)))

            def edited(rel, text="\n# edit\n"):
                with open(os.path.join(pkg, rel), "a") as fh:
                    fh.write(text)
                return M.pipeline_version(pkg)
            self.assertEqual(edited("modelreplay.py"), v)          # the replay, polish/prep and stats: arms stay
            self.assertEqual(edited("assist.py"), v)
            self.assertEqual(edited("stats.py"), v)
            v2 = edited("review.py")                              # a prompt edit
            self.assertNotEqual(v2, v)
            guide = sorted(os.listdir(os.path.join(pkg, "guides")))[0]
            v3 = edited(os.path.join("guides", guide))
            self.assertNotEqual(v3, v2)
            # a module review starts importing (lazily, indented) joins the hash
            self.assertEqual(edited("learn.py"), v3)
            v4 = edited("review.py", "\ndef _late():\n    from . import learn\n")
            self.assertIn("learn.py", M.pipeline_files(pkg))
            self.assertNotEqual(edited("learn.py"), v4)
            # a parenthesised name list over several lines, with a comment
            self.assertNotIn("assist.py", M.pipeline_files(pkg))
            edited("review.py", "\nfrom . import (\n    diff,  # x\n    assist as a,\n)\n")
            self.assertIn("assist.py", M.pipeline_files(pkg))

    def test_a_billed_arm_that_is_rejected_still_counts_in_spend(self):
        from crucible import modelreplay as M
        saved = (M._prepare, M.subprocess.run, M.read_json)
        M._prepare = lambda clone, r, tmp, label: ("/tree", "/home")
        M.subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "")
        M.read_json = lambda p, d=None: {"status": "done", "findings": [], "coverage": {"complete": False},
                                         "review_model": "nodash", "cost_usd": 0.4}
        try:
            with self.assertRaises(U.Failed) as cm:
                M.run_arm("/c", {"repo": "o__p", "sha": "s" * 12, "base": "b", "inputs": {}}, "nodash", "/t")
            self.assertEqual(cm.exception.cost, 0.4)
        finally:
            M._prepare, M.subprocess.run, M.read_json = saved
        rnd = {"repo": "o__p", "sha": "s1", "base": "b", "started": "1", "inputs": {},
               "labelled": [dict(self.L, disposition="fixed")]}

        def billed_then_rejected(clone, r, model, tmp, budget=None, log=None):
            ex = U.Failed("review incomplete")
            ex.cost = 0.4
            raise ex
        saved = (M.rounds, M.anchoring.find_clones, M.anchoring.has_commit, M.run_arm)
        M.rounds = lambda root, model, inc=False, skipped=None: [rnd]
        M.anchoring.find_clones = lambda dirs: ["/clone"]
        M.anchoring.has_commit = lambda c, sha: True
        M.run_arm = billed_then_rejected
        try:
            rows, skipped, spent = M.run("/r", ["/c"], ["nodash"], n=1, fresh=True, log=lambda m: None)
        finally:
            M.rounds, M.anchoring.find_clones, M.anchoring.has_commit, M.run_arm = saved
        self.assertEqual((rows, skipped["an arm failed"], spent), ([], 1, 0.4))

    def test_model_replay_cli_validates_exclude_and_passes_fresh(self):
        from crucible import cli, modelreplay as M
        import argparse, contextlib, io
        from unittest import mock
        self.assertEqual(cli._sha_prefix("ABCDEF0"), "abcdef0")
        for bad in ("a1", "abc123", "zzzzzzz", "a" * 41):
            with self.assertRaises(argparse.ArgumentTypeError):
                cli._sha_prefix(bad)
        seen = {}

        def fake_run(root, clones, models, n, budget, inc, log=None, fresh=False, exclude=()):
            seen.update(fresh=fresh, exclude=exclude, models=models)
            return [], {}, 0.0
        real = M.run
        M.run = fake_run
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out, mock.patch.object(U, "claude_cli_path", lambda: "/bin/claude"):
                cli.main(["model-replay", "--clones", "/x", "--fresh", "--exclude", "E72B878703", "--models", "opus"])
        finally:
            M.run = real
        self.assertEqual(seen, {"fresh": True, "exclude": ["e72b878703"], "models": ["claude-opus-5-5"]})
        self.assertIn("this run spent $0.00", out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["model-replay", "--clones", "/x", "--exclude", "a1"])

    def test_shape_counts_production_lines_outside_tests_and_docs(self):
        from crucible import modelreplay as M
        with tempfile.TemporaryDirectory() as clone:
            U.git(clone, "init", "-q")

            def commit(files):
                for f, body in files.items():
                    with open(os.path.join(clone, *f.split("/")), "w") as fh:
                        fh.write(body)
                U.git(clone, "add", "-A")
                U.git(clone, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
                return U.git(clone, "rev-parse", "HEAD").strip()
            os.makedirs(os.path.join(clone, "tests"))
            os.makedirs(os.path.join(clone, "src"))
            base = commit({"README.md": "a\n", "src/a.py": "x = 1\n"})
            docs = commit({"README.md": "a\nb\nc\n"})
            self.assertEqual(M.shape(clone, base, docs), {"kind": "docs/PR text", "prod_files": 0, "prod_lines": 0,
                                                          "size": None})
            tests = commit({"tests/test_a.py": "def test(): pass\n" * 80})
            # no production files, so no size bucket: "<=50" would mix it in with small code changes
            self.assertEqual((M.shape(clone, docs, tests)["kind"], M.shape(clone, docs, tests)["size"]), ("tests only", None))
            one = commit({"src/a.py": "x = 2\n", "tests/test_a.py": "t\n" * 300, "src/b b.py": "y\n" * 60})
            got = M.shape(clone, tests, one)
            # 2 lines in a.py (1 out, 1 in) + 60 in "b b.py"; the 300+ test lines don't count
            self.assertEqual((got["kind"], got["prod_files"], got["prod_lines"], got["size"]), ("multi-file", 2, 62, "51-200"))
            single = commit({"src/a.py": "z\n" * 250})
            self.assertEqual((M.shape(clone, one, single)["kind"], M.shape(clone, one, single)["size"]), ("single-file", ">200"))
            self.assertEqual(M.shape(clone, single, single)["kind"], "no files")
            self.assertIsNone(M.shape(clone, "0" * 40, single))      # unreadable diff: no shape, not an empty one

    def test_report_breaks_arms_down_by_change_shape_and_marks_small_buckets(self):
        from crucible import modelreplay as M
        held = dict(self.L, disposition="fixed")
        refuted = dict(self.L, id="CR-r", file="b.py", title="Leaks a handle", disposition="refuted")
        hit = M.score_arm({"labelled": [held], "inputs": {}}, {"findings": [dict(self.L)], "cost_usd": 0.4})
        miss = M.score_arm({"labelled": [held], "inputs": {}}, {"findings": [], "cost_usd": 0.1})
        alarm = M.score_arm({"labelled": [refuted], "inputs": {}}, {"findings": [dict(refuted)], "cost_usd": 0.3})
        mk = lambda sha, kind, lines, size, o, s: {"repo": "o__p", "sha": sha * 12, "arms": {
            "claude-opus-5-5": o, "claude-sonnet-5-5": s},
            "shape": {"kind": kind, "prod_files": 1, "prod_lines": lines, "size": size}}
        rows = [mk("a", "single-file", 12, "<=50", hit, miss), mk("b", "multi-file", 300, ">200", hit, hit),
                mk("c", "single-file", 40, "<=50", alarm, alarm)]
        out = M.report(rows, {}, ["claude-opus-5-5", "claude-sonnet-5-5"])
        self.assertIn("kind single-file: 2 round(s) too few (n=2): opus 1/1, 1/1, $0.70, $0.70; "
                      "sonnet 0/1, 1/1, $0.40, n/a", out)
        self.assertIn("kind multi-file: 1 round(s) too few (n=1): opus 1/1, 0/0, $0.40, $0.40", out)
        self.assertIn("production lines <=50: 2 round(s)", out)
        self.assertNotIn("production lines 51-200", out)          # empty buckets aren't printed
        tests_only = mk("d", "tests only", 0, None, hit, hit)
        out = M.report(rows + [tests_only], {}, ["claude-opus-5-5"])
        self.assertIn("kind tests only: 1 round(s)", out)
        self.assertIn("production lines <=50: 2 round(s)", out)  # the tests-only round has no size row
        self.assertIn("(held 1, refuted 0; multi-file, 300 production lines)", out)
        big = [mk(str(i % 10), "multi-file", 300, ">200", hit, hit) for i in range(M.TOO_FEW)]
        self.assertIn(f"kind multi-file: {M.TOO_FEW} round(s) n={M.TOO_FEW}:", M.report(big, {}, ["claude-opus-5-5"]))
        self.assertNotIn("By change shape", M.report([dict(r, shape=None) for r in rows], {}, ["claude-opus-5-5"]))

    def test_incomplete_review_is_a_failed_arm_not_a_clean_zero(self):
        from crucible import modelreplay as M
        saved = (M._prepare, M.subprocess.run, M.read_json)
        M._prepare = lambda clone, r, tmp, label: ("/tree", "/home")
        M.subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "")
        M.read_json = lambda p, d=None: {"status": "done", "findings": [], "coverage": {"complete": False},
                                         "review_model": "nodash"}
        try:
            with self.assertRaises(U.Failed):
                M.run_arm("/c", {"repo": "o__p", "sha": "s" * 12, "base": "b", "inputs": {}}, "nodash", "/t")
            M.read_json = lambda p, d=None: {"status": "done", "findings": [], "review_model": "nodash"}
            with self.assertRaises(U.Failed):                   # no coverage record: not known to be complete
                M.run_arm("/c", {"repo": "o__p", "sha": "s" * 12, "base": "b", "inputs": {}}, "nodash", "/t")
        finally:
            M._prepare, M.subprocess.run, M.read_json = saved


class TestMigrationOrder(unittest.TestCase):
    """The peer reviewer escape 2026-11-10: a new migration numbered below one already applied ran out of order on replay."""

    def _files(self, repo):
        return D.parse(sh(repo, "git", "diff", "main...HEAD"))

    def test_lower_version_fails_and_names_both_files(self):
        repo = make_repo({"supabase/migrations/20261101000000_a.sql": "x", "supabase/migrations/20261105000000_b.sql": "y"},
                         {"supabase/migrations/20261103000000_new.sql": "z"})
        r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
        self.assertEqual(r["status"], "fail", r)
        self.assertIn("20261103000000_new.sql", r["evidence"]); self.assertIn("20261105000000_b.sql", r["evidence"])

    def test_newer_version_passes_and_other_layouts(self):
        repo = make_repo({"db/migrate/001_a.rb": "x", "app/migrations/0001_initial.py": "x", "app/migrations/__init__.py": ""},
                         {"db/migrate/002_b.rb": "y", "app/migrations/0002_more.py": "y"})
        r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
        self.assertEqual(r["status"], "pass", r); self.assertIn("2 new migration", r["evidence"])

    def test_reused_version_warns_and_other_widths_are_ignored(self):
        repo = make_repo({"migrations/0003_a.sql": "x", "migrations/20260101000000_old.sql": "x"},
                         {"migrations/0003_b.sql": "y"})
        r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
        self.assertEqual(r["status"], "warn", r); self.assertIn("reuses version 0003", r["evidence"])

    def test_tracking_ref_ahead_of_merge_base_counts(self):
        repo = make_repo({"migrations/V1__init.sql": "x"}, {"migrations/V2__mine.sql": "y"})
        base = sh(repo, "git", "rev-parse", "main")
        sh(repo, "git", "checkout", "-q", "main")
        open(os.path.join(repo, "migrations/V3__theirs.sql"), "w").write("z")
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "upstream")
        sh(repo, "git", "checkout", "-q", "fix")
        files = D.parse(sh(repo, "git", "diff", f"{base}..HEAD"))
        self.assertEqual(R.migration_order(repo, base, files)["status"], "pass")
        r = R.migration_order(repo, base, files, "main")
        self.assertEqual(r["status"], "fail", r); self.assertIn("V3__theirs.sql", r["evidence"])

    def test_no_migration_is_na(self):
        repo = make_repo({"a.py": "x"}, {"b.py": "y", "docs/migrations.md": "z"})
        self.assertEqual(R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))["status"], "na")

    def test_laravel_dates_compare_whole_and_flyway_dotted(self):
        # self-review CR-ff896901: the year alone was the version, so every new Laravel migration "reused" 2026
        repo = make_repo({"database/migrations/2026_11_05_000000_b.php": "x", "db/migration/V1_2__b.sql": "x"},
                         {"database/migrations/2026_11_06_000000_c.php": "y", "db/migration/V1_10__c.sql": "y"})
        r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
        self.assertEqual(r["status"], "pass", r)
        for old, new in (("V1_10__b.sql", "V1_2__new.sql"), ("V2__b.sql", "V1_5__new.sql"), ("V10__b.sql", "V9__new.sql")):
            repo = make_repo({f"db/migration/{old}": "x"}, {f"db/migration/{new}": "y"})   # re-review CR-1a8e7f82
            r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
            self.assertEqual(r["status"], "fail", (old, new, r))
        repo = make_repo({"database/migrations/2026_11_05_000000_b.php": "x"},
                         {"database/migrations/2026_11_03_000000_new.php": "y"})
        r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
        self.assertEqual(r["status"], "fail", r); self.assertIn("2026_11_03_000000", r["evidence"])

    def test_prisma_folder_versions(self):
        repo = make_repo({"prisma/migrations/20261105000000_b/migration.sql": "x"},
                         {"prisma/migrations/20261103000000_new/migration.sql": "y"})
        r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
        self.assertEqual(r["status"], "fail", r); self.assertIn("20261105000000_b", r["evidence"])
        repo = make_repo({"prisma/migrations/20261105000000_b/migration.sql": "x"},
                         {"prisma/migrations/20261106000000_new/migration.sql": "y"})
        self.assertEqual(R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))["status"], "pass")

    def test_padded_equal_versions_and_prisma_reuse_warn(self):
        # re-review CR-b6425b18 / CR-18937888: V1 == V1_0 is a reuse; a numbered note beside Prisma folders isn't one
        for base_files, new in (({"db/migration/V1__a.sql": "x"}, "db/migration/V1_0__b.sql"),
                                ({"prisma/migrations/20261105000000_a/migration.sql": "x"},
                                 "prisma/migrations/20261105000000_b/migration.sql")):
            repo = make_repo(base_files, {new: "y"})
            r = R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))
            self.assertEqual(r["status"], "warn", (new, r)); self.assertIn("reuses version", r["evidence"])
        repo = make_repo({"prisma/migrations/20261201000000_readme.md": "x", "prisma/migrations/20261101000000_a/migration.sql": "x"},
                         {"prisma/migrations/20261105000000_b/migration.sql": "y"})
        self.assertEqual(R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))["status"], "pass")

    def test_numbered_docs_and_notes_are_not_migrations(self):
        # self-review CR-07179453: a numbered guide in docs/migrations/ gave a hard fail
        repo = make_repo({"docs/migrations/0005-v3-notes.md": "x", "scripts/migrate/12_users.txt": "x"},
                         {"docs/migrations/0004-upgrade-guide.md": "y", "scripts/migrate/04_orgs.txt": "y"})
        self.assertEqual(R.migration_order(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))["status"], "na")



class TestSinceNote(unittest.TestCase):
    """DRG-63: an incremental pass labels its diff as the inter-diff and carries the whole change as context."""

    def test_plain_follow_up_commit(self):
        ch = {"files": ["a.py", "b.py"], "text": "x"}
        note = V.since_note("1" * 40, False, ch, {"a.py": "WHOLE-A", "c.py": "WHOLE-C"}, "2" * 40)
        self.assertIn("INTER-DIFF 1111111111..HEAD", note)
        self.assertIn("(2222222222..HEAD)", note)
        self.assertIn("WHOLE-A", note)
        self.assertNotIn("WHOLE-C", note)                   # only this pass's files
        self.assertNotIn("amended", note)

    def test_context_is_capped_and_missing_is_said(self):
        ch = {"files": ["a.py"], "text": "x"}
        note = V.since_note("1" * 40, True, ch, {"a.py": "z" * (V.SINCE_CONTEXT_CHARS + 500)}, "2" * 40)
        self.assertIn("amended or rebased", note)
        self.assertIn("a.py: whole-change diff truncated", note)
        self.assertLess(note.count("z"), V.SINCE_CONTEXT_CHARS + 100)
        self.assertIn("(not available)", V.since_note("1" * 40, False, ch, {}, "2" * 40))

    def test_big_first_file_leaves_room_for_the_next(self):
        ch = {"files": ["big.py", "small.py"], "text": "x"}
        texts = {"big.py": "z" * (V.SINCE_CONTEXT_CHARS * 2), "small.py": "SMALL-WHOLE"}
        note = V.since_note("1" * 40, False, ch, texts, "2" * 40)
        self.assertIn("SMALL-WHOLE", note)
        self.assertIn("big.py: whole-change diff truncated", note)
        self.assertLessEqual(note.count("z"), V.SINCE_CONTEXT_CHARS)

    def test_small_file_whole_and_big_file_gets_the_rest(self):
        ch = {"files": ["big.py", "small.py"], "text": "x"}
        texts = {"big.py": "z" * (V.SINCE_CONTEXT_CHARS * 2), "small.py": "s" * 3000}
        note = V.since_note("1" * 40, False, ch, texts, "2" * 40)
        self.assertEqual(note.count("s" * 3000), 1)
        self.assertEqual(note.count("z"), V.SINCE_CONTEXT_CHARS - 3000)     # not an even 10k split

    def test_many_file_pass_names_files_instead_of_stubs(self):
        # 300 files: an even split would give 66 chars each, plus 300 truncation markers past the cap
        files = [f"pkg/m{i:03d}.py" for i in range(300)]
        texts = {p: "q" * 900 for p in files}
        note = V.since_note("1" * 40, False, {"files": files, "text": "x"}, texts, "2" * 40)
        self.assertLess(len(note), V.SINCE_CONTEXT_CHARS + V.SINCE_NAMES_CHARS + 1500)
        self.assertNotIn("truncated", note)
        self.assertEqual(note.count("q" * 900), V.SINCE_CONTEXT_CHARS // 900)  # whole files while they fit
        self.assertIn(f"whole change not shown for {300 - V.SINCE_CONTEXT_CHARS // 900} file(s)", note)

    def test_split_file_context_goes_with_every_pass(self):
        # every pass is its own model call, so a later pass can't see context sent with an earlier one
        texts = {"big.py": "BIG-WHOLE"}
        for text in ("x", "y"):
            self.assertIn("BIG-WHOLE", V.since_note("1" * 40, False, {"files": ["big.py"], "text": text}, texts, "2" * 40))

    def test_big_catalog_stays_out_of_the_context(self):
        def po(name, n):
            body = "".join(f'+msgid "s{i}"\n+msgstr "t{i}"\n' for i in range(n))
            return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
                    f"@@ -0,0 +1,{2 * n} @@\n{body}")
        files = D.parse(po("fr.po", 150) + po("de.po", 5)
                        + "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n")
        self.assertEqual(sorted(V.since_texts(files, [])), ["a.py", "de.po"])   # 300 lines digest; 10 don't
        self.assertEqual(sorted(V.since_texts(files, ["de.po"])), ["a.py"])      # digested in the inter-diff
        old = os.environ.get("CRUCIBLE_CATALOG_DIGEST")
        os.environ["CRUCIBLE_CATALOG_DIGEST"] = "0"                             # raw diffs everywhere, as asked
        try:
            self.assertEqual(sorted(V.since_texts(files, [])), ["a.py", "de.po", "fr.po"])
        finally:
            if old is None:
                os.environ.pop("CRUCIBLE_CATALOG_DIGEST", None)
            else:
                os.environ["CRUCIBLE_CATALOG_DIGEST"] = old

    def test_full_review_prompt_has_no_since_block(self):
        ch = {"files": ["a.py"], "text": "diff"}
        args = ("o__r", "a" * 40, "b" * 40, ch, "rules", "mem", "facts", "log", ["a.py"])
        self.assertNotIn("RE-REVIEW", V.review_prompt(*args))
        self.assertIn("This pass covers: a.py\n\n        Diff for this pass:", V.review_prompt(*args))


class TestSymbolCollisions(unittest.TestCase):
    """The peer reviewer escape #1 (idea only): two changes each GREEN on their own redefined the same SQL function."""

    FN = "CREATE OR REPLACE FUNCTION public.add_user(n text) RETURNS void AS $$ select 1 $$ LANGUAGE sql;\n"

    def setUp(self):
        home = tempfile.mkdtemp()
        orig = (U.HOME, R.gh_json, R.upstream_slug)
        U.HOME, R.upstream_slug = home, (lambda repo: None)
        R.gh_json = lambda *a: self.fail(f"unexpected gh call {a}")
        self.addCleanup(lambda: (setattr(U, "HOME", orig[0]), setattr(R, "gh_json", orig[1]),
                                 setattr(R, "upstream_slug", orig[2])))

    @staticmethod
    def _files(repo, rng="main...HEAD"):
        return D.parse(sh(repo, "git", "diff", rng))

    def test_same_sql_function_on_the_tracking_ref_fails_and_names_the_commit(self):
        repo = make_repo({"db/migrations/001_init.sql": "select 1;\n"},
                         {"db/migrations/002_mine.sql": self.FN})
        base = sh(repo, "git", "rev-parse", "main")
        sh(repo, "git", "checkout", "-q", "main")
        open(os.path.join(repo, "db/migrations/002_theirs.sql"), "w").write(
            'create function "add_user"(n text) returns void as $$ select 2 $$ language sql;\n')
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "theirs: add_user v2")
        sh(repo, "git", "checkout", "-q", "fix")
        files = self._files(repo, f"{base}..HEAD")
        self.assertEqual(R.symbol_collisions(repo, base, files, offline=True)["status"], "pass")
        r = R.symbol_collisions(repo, base, files, offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)
        self.assertIn("SQL function add_user", r["evidence"]); self.assertIn("theirs: add_user v2", r["evidence"])

    def test_other_open_pr_defining_the_same_symbol_warns_from_the_cache(self):
        repo = make_repo({"app/util.py": "x = 1\n"}, {"app/util.py": "x = 1\n\n\ndef load_config(path):\n    return path\n"})
        R.upstream_slug = lambda repo: "o/r"
        page = {"data": {"repository": {"pullRequests": {"totalCount": 2, "pageInfo": {"hasNextPage": False},
                "nodes": [{"number": n, "url": f"https://github.com/o/r/pull/{n}", "isDraft": False, "headRefOid": h,
                           "author": {"login": who, "__typename": "User"}, "files": {"nodes": [{"path": p}]}}
                          for n, h, who, p in ((41, "abc", "ann", "app/util.py"), (42, "def", "me", "app/util.py"))]}}}}
        R.gh_json = lambda *a: page if a[0] == "graphql" else self.fail(f"cache miss {a}")
        os.makedirs(os.path.dirname(R._defs_cache_path("o/r", 41)))
        U.write_json(R._defs_cache_path("o/r", 41), {"head": "abc", "at": time.time(), "got": {
            "defs": [["file", "app/util.py", "load_config", None]], "unread": [], "cut": False}})
        r = R.symbol_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), me="me")
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("#41 by ann (https://github.com/o/r/pull/41): load_config in app/util.py", r["evidence"])
        self.assertNotIn("#42", r["evidence"])                                  # our own PR

    def test_other_pr_patch_is_read_and_cached(self):
        repo = make_repo({"q.sql": "select 1;\n"}, {"q.sql": "select 1;\n" + self.FN})
        R.upstream_slug = lambda repo: "o/r"
        page = {"data": {"repository": {"pullRequests": {"totalCount": 1, "pageInfo": {"hasNextPage": False},
                "nodes": [{"number": 7, "url": "u/7", "isDraft": False, "headRefOid": "h7",
                           "author": {"login": "bo", "__typename": "User"}, "files": {"nodes": [{"path": "other.sql"}]}}]}}}}
        R.gh_json = lambda *a: page if a[0] == "graphql" else [
            {"filename": "other.sql", "patch": "@@ -0,0 +1 @@\n+CREATE VIEW add_user AS select 1;\n"
                                               "+  CREATE   FUNCTION ADD_USER(t TEXT) returns int"}]
        r = R.symbol_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), me="me")
        self.assertEqual(r["status"], "warn", r); self.assertIn("#7 by bo", r["evidence"])
        self.assertEqual(U.read_json(R._defs_cache_path("o/r", 7))["head"], "h7")

    def test_no_definitions_is_na(self):
        repo = make_repo({"README.md": "a\n"}, {"README.md": "a\nCREATE FUNCTION foo_bar() is how you do it\n",
                                                 "docs/x.md": "def load_config(): docs\n"})
        r = R.symbol_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), offline=True)
        self.assertEqual(r["status"], "na", r)

    def test_falsifiers_call_sites_comments_and_noise_are_not_definitions(self):
        for path, line in (("a.sql", "-- CREATE OR REPLACE FUNCTION add_user()"),
                           ("a.sql", "/* CREATE FUNCTION add_user() */"),
                           ("a.sql", "select add_user('x');"),
                           ("a.py", "    def load_config(self):"),             # a method, not top level
                           ("a.py", "load_config(path)"),
                           ("a.py", "def __init__(self):"),
                           ("a.py", "def run():"),                             # under 4 characters
                           ("a.rb", "  def initialize(x)"),
                           ("a.rb", "  def perform"),                          # a method: its class isn't on the line
                           ("a.sql", "CREATE TRIGGER set_updated_at"),         # its table is on a later line
                           ("a.js", "  function inner() {}"),
                           ("a.js", "const helper = () => 1"),                 # not exported
                           ("a.txt", "def load_config():"),
                           ("notes.md", "CREATE OR REPLACE FUNCTION add_user()")):
            self.assertEqual(R._definitions(path, line), [], (path, line))
        for path, line, label in (("m/a.go", "func (s *Server) Handle(w int) {", "Server.Handle in package m"),
                                  ("a.ts", "export default async function loadConfig() {", "loadConfig in a.ts"),
                                  ("a.rb", "def self.load_config", "load_config in a.rb"),
                                  ("x.sql", "CREATE MATERIALIZED VIEW IF NOT EXISTS stats.daily AS", "SQL view stats.daily")):
            self.assertEqual([lb for _, lb in R._definitions(path, line)], [label], (path, line))

    def test_triggers_on_other_tables_and_overloads_are_different_symbols(self):
        # self-review CR-59ca34df: set_updated_at on every table, and add_user(text) vs add_user(int), are not collisions
        key = lambda line: R._definitions("m.sql", line)[0][0]
        self.assertFalse(R._collides(key("CREATE TRIGGER set_updated_at BEFORE UPDATE ON users"),
                                     key("CREATE TRIGGER set_updated_at BEFORE UPDATE ON orders")))
        self.assertTrue(R._collides(key("CREATE TRIGGER set_updated_at BEFORE UPDATE ON users"),
                                    key('create trigger "set_updated_at" before update on public.users')))
        self.assertFalse(R._collides(key("CREATE FUNCTION add_user(n text) RETURNS void"),
                                     key("CREATE FUNCTION add_user(n int) RETURNS void")))
        self.assertTrue(R._collides(key("CREATE FUNCTION add_user(n text, OUT id int) RETURNS"),
                                    key("CREATE OR REPLACE FUNCTION public.add_user(text) RETURNS")))
        self.assertTrue(R._collides(key("CREATE FUNCTION add_user("),                   # args on later lines: unknown
                                    key("CREATE FUNCTION add_user(n int) RETURNS void")))
        repo = make_repo({"db/migrations/001.sql": "select 1;\n"},
                         {"db/migrations/002_a.sql": "CREATE TRIGGER set_updated_at BEFORE UPDATE ON users\n"})
        base = sh(repo, "git", "rev-parse", "main")
        sh(repo, "git", "checkout", "-q", "main")
        open(os.path.join(repo, "db/migrations/002_b.sql"), "w").write(
            "CREATE TRIGGER set_updated_at BEFORE UPDATE ON orders\n")
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "orders trigger")
        sh(repo, "git", "checkout", "-q", "fix")
        r = R.symbol_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "pass", r)
        # self-review CR-bc8a4140 / CR-d2db059f: a landed trigger on the same table names its commit, and an
        # upper-case extension on the tracking ref is still read
        sh(repo, "git", "checkout", "-q", "main")
        open(os.path.join(repo, "db/migrations/003_C.SQL"), "w").write(
            "create trigger SET_UPDATED_AT after insert on public.users\n")
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "users trigger upstream")
        sh(repo, "git", "checkout", "-q", "fix")
        r = R.symbol_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)
        self.assertIn("SQL trigger set_updated_at on users (in ", r["evidence"])
        self.assertIn("users trigger upstream", r["evidence"])

    def test_go_collides_per_package_not_across_packages(self):
        repo = make_repo({"svc/a.go": "package svc\n", "web/a.go": "package web\n"},
                         {"svc/b.go": "package svc\n\nfunc LoadConfig() {}\n"})
        base = sh(repo, "git", "rev-parse", "main")
        sh(repo, "git", "checkout", "-q", "main")
        open(os.path.join(repo, "web/c.go"), "w").write("package web\n\nfunc LoadConfig() {}\n")
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "web config")
        files = self._files(repo, f"{base}..fix")
        self.assertEqual(R.symbol_collisions(repo, base, files, offline=True, base_ref="main")["status"], "pass")
        open(os.path.join(repo, "svc/c.go"), "w").write("package svc\n\nfunc LoadConfig() {}\n")
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "svc config")
        r = R.symbol_collisions(repo, base, files, offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r); self.assertIn("LoadConfig in package svc", r["evidence"])

    def _one_pr(self, files_payload, head="h9", path="other.sql"):
        R.upstream_slug = lambda repo: "o/r"
        page = {"data": {"repository": {"pullRequests": {"totalCount": 1, "pageInfo": {"hasNextPage": False},
                "nodes": [{"number": 9, "url": "u/9", "isDraft": False, "headRefOid": head,
                           "author": {"login": "cy", "__typename": "User"}, "files": {"nodes": [{"path": path}]}}]}}}}
        calls = []
        R.gh_json = lambda *a: page if a[0] == "graphql" else (calls.append(a) or files_payload)
        return calls

    def test_patchless_or_truncated_pr_warns_instead_of_passing(self):
        # self-review CR-281932b9: a file sent without a patch, or a PR past one page of files, isn't "no definitions"
        repo = make_repo({"q.sql": "select 1;\n"}, {"q.sql": "select 1;\n" + self.FN})
        base, files = sh(repo, "git", "rev-parse", "main"), self._files(repo)
        self._one_pr([{"filename": "other.sql", "changes": 9000}])
        r = R.symbol_collisions(repo, base, files, me="me")
        self.assertEqual(r["status"], "warn", r); self.assertIn("couldn't be read in full", r["evidence"])
        self._one_pr([{"filename": f"f{i}.txt", "patch": "@@ -1 +1 @@\n+x", "changes": 1} for i in range(100)],
                     head="h10")
        self.assertEqual(R.symbol_collisions(repo, base, files, me="me")["status"], "warn")
        self._one_pr([{"filename": "other.sql", "patch": "@@ -0,0 +1 @@\n+select 2;", "changes": 1}], head="h11")
        self.assertEqual(R.symbol_collisions(repo, base, files, me="me")["status"], "pass")

    def test_stale_or_corrupt_cache_is_refetched(self):
        repo = make_repo({"q.sql": "select 1;\n"}, {"q.sql": "select 1;\n" + self.FN})
        base, files = sh(repo, "git", "rev-parse", "main"), self._files(repo)
        path = R._defs_cache_path("o/r", 9)
        os.makedirs(os.path.dirname(path))
        hit = {"defs": [["sql", "function", "add_user", None]], "unread": [], "cut": False}
        for cached in ({"head": "old", "at": time.time(), "got": hit},                    # the PR moved
                       {"head": "h9", "at": time.time() - R.HUNK_CACHE_TTL - 1, "got": hit},
                       {"head": "h9", "at": time.time(), "got": {"defs": [["sql", "x"]], "unread": [], "cut": False}}):
            U.write_json(path, cached)
            calls = self._one_pr([{"filename": "other.sql", "patch": "@@ -0,0 +1 @@\n+select 2;", "changes": 1}])
            self.assertEqual(R.symbol_collisions(repo, base, files, me="me")["status"], "pass", cached)
            self.assertEqual(len(calls), 1, cached)

    def test_evaluate_wires_the_base_ref_and_offline(self):
        repo = make_repo({"db/migrations/001_init.sql": "select 1;\n"}, {"db/migrations/002_mine.sql": self.FN})
        base = sh(repo, "git", "rev-parse", "main")
        sh(repo, "git", "checkout", "-q", "main")
        open(os.path.join(repo, "db/migrations/002_theirs.sql"), "w").write(self.FN)
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "theirs")
        sh(repo, "git", "checkout", "-q", "fix")
        item = lambda res: next(i for i in res["items"] if i["item"] == "no other change redefines the same symbols")
        files = self._files(repo, f"{base}..HEAD")
        res = R.evaluate(repo, "o__r", base, files, offline=True, base_ref="main")
        self.assertEqual(item(res)["status"], "fail"); self.assertFalse(res["ready"])
        self.assertIn("open PRs not checked (offline)", item(res)["evidence"])
        self.assertEqual(item(R.evaluate(repo, "o__r", base, files, offline=True))["status"], "pass")


class TestGeneratedOutputs(unittest.TestCase):
    """The peer reviewer escape #3 (idea only): a hand edit to a generated file passed review and was overwritten by the next
    codegen run; an input changed without its generated output."""

    GO_HDR = "// Code generated by protoc-gen-go. DO NOT EDIT.\n// source: api/user.proto\n\npackage api\n"

    @staticmethod
    def _files(repo, rng="main...HEAD"):
        return D.parse(sh(repo, "git", "diff", rng))

    def _run(self, repo):
        return R.generated_outputs(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo))

    def test_hand_edited_pb_go_without_its_proto_warns(self):
        repo = make_repo({"api/user.proto": "message User { string name = 1; }\n",
                          "api/user.pb.go": self.GO_HDR + "type User struct{ Name string }\n"},
                         {"api/user.pb.go": self.GO_HDR + "type User struct{ Name string; Age int }\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("api/user.pb.go", r["evidence"]); self.assertIn("api/user.proto", r["evidence"])
        self.assertIn("Move any hand edit into the input, then regenerate", r["evidence"])

    def test_proto_and_output_changed_together_pass(self):
        repo = make_repo({"api/user.proto": "message User { string name = 1; }\n",
                          "api/user.pb.go": self.GO_HDR + "type User struct{ Name string }\n"},
                         {"api/user.proto": "message User { string name = 1; int32 age = 2; }\n",
                          "api/user.pb.go": self.GO_HDR + "type User struct{ Name string; Age int32 }\n"})
        self.assertEqual(self._run(repo)["status"], "pass")

    def test_proto_changed_without_its_output_warns_and_names_the_generate_command(self):
        repo = make_repo({"api/user.proto": "message User { string name = 1; }\n",
                          "api/user.pb.go": self.GO_HDR + "type User struct{ Name string }\n",
                          "Makefile": "generate:\n\tprotoc --go_out=. api/*.proto\n"},
                         {"api/user.proto": "message User { string name = 1; int32 age = 2; }\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("api/user.proto changed but api/user.pb.go did not", r["evidence"])
        self.assertIn("`make generate`", r["evidence"])

    def test_sqlc_source_header_maps_output_to_its_query_file(self):
        hdr = "// Code generated by sqlc. DO NOT EDIT.\n// source: queries.sql\n\npackage db\n"
        repo = make_repo({"db/queries.sql": "-- name: GetUser :one\nselect 1;\n", "db/queries.sql.go": hdr + "x\n"},
                         {"db/queries.sql.go": hdr + "y\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r); self.assertIn("db/queries.sql", r["evidence"])

    def test_linguist_generated_attribute_and_npm_script(self):
        repo = make_repo({".gitattributes": "src/schema.ts linguist-generated=true\n", "schema.graphql": "type Q { a: Int }\n",
                          "src/schema.ts": "export type Q = { a: number }\n",
                          "package.json": '{"scripts": {"test": "jest", "codegen": "graphql-codegen"}}'},
                         {"src/schema.ts": "export type Q = { a: number; b: string }\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("linguist-generated", r["evidence"]); self.assertIn("`npm run codegen`", r["evidence"])

    def test_openapi_client_edited_without_the_spec_warns(self):
        hdr = "/* Generated by OpenAPI Generator. Do not edit the class manually. */\n"
        repo = make_repo({"openapi.yaml": "openapi: 3.0.0\n", "src/client/api.ts": hdr + "export const a = 1\n"},
                         {"src/client/api.ts": hdr + "export const a = 2\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r); self.assertIn("openapi.yaml", r["evidence"])

    def test_two_ci_jobs_writing_the_same_generated_file_warn(self):
        wf = ("on: push\njobs:\n  gen:\n    runs-on: x\n    steps:\n      - run: tool > src/types.gen.ts\n"
              "  docs:\n    runs-on: x\n    steps:\n      - run: other --output src/types.gen.ts\n")
        repo = make_repo({".github/workflows/ci.yml": wf, "src/types.gen.ts": "a\n"}, {"src/types.gen.ts": "b\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("ci.yml:gen", r["evidence"]); self.assertIn("ci.yml:docs", r["evidence"])
        self.assertIn("Keep one job writing it", r["evidence"]); self.assertNotIn("regenerate", r["evidence"])

    def test_artifact_upload_and_download_are_not_competing_writers(self):
        wf = ("on: push\njobs:\n  build:\n    steps:\n      - uses: actions/upload-artifact@v4\n        with:\n"
              "          path: src/types.gen.ts\n  test:\n    steps:\n      - uses: actions/download-artifact@v4\n"
              "        with:\n          path: src/types.gen.ts\n")
        repo = make_repo({".github/workflows/ci.yml": wf, "src/types.gen.ts": "a\n"}, {"src/types.gen.ts": "b\n"})
        self.assertEqual(self._run(repo)["status"], "pass")

    def test_regenerated_after_an_imported_proto_changed_is_not_a_hand_edit(self):
        repo = make_repo({"api/common.proto": "message Id { string v = 1; }\n", "api/user.proto": "import \"common.proto\";\n",
                          "api/user.pb.go": self.GO_HDR + "type User struct{ Id string }\n"},
                         {"api/common.proto": "message Id { int64 v = 1; }\n",
                          "api/user.pb.go": self.GO_HDR + "type User struct{ Id int64 }\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "pass", r); self.assertIn("api/common.proto changed, which may be why", r["evidence"])

    def test_a_package_json_bump_or_a_far_away_sql_file_does_not_excuse_a_hand_edit(self):
        for extra in ({"package.json": '{"version": "2"}\n'}, {"db/migrations/0002_x.sql": "select 2;\n"},
                      {"Makefile": "all:\n\ttrue\n"}, {"package.json": '{"description": "a protocol handler"}\n'},
                      {"go.mod": "module x\nrequire golang.org/x/net v0.30.0\nrequire google.golang.org/grpc v1.70.0\n"}):
            repo = make_repo({"api/user.proto": "message User {}\n", "api/user.pb.go": self.GO_HDR + "a\n",
                              "package.json": '{"version": "1"}\n', "Makefile": "x:\n\ttrue\n"},
                             {"api/user.pb.go": self.GO_HDR + "b\n", **extra})
            r = self._run(repo)
            self.assertEqual(r["status"], "warn", (extra, r))

    def test_sqlc_output_regenerated_after_its_sibling_schema_changed_passes(self):
        hdr = "// Code generated by sqlc. DO NOT EDIT.\n// source: query.sql\n\npackage db\n"
        repo = make_repo({"db/query/query.sql": "select 1;\n", "db/schema/schema.sql": "create table u(a int);\n",
                          "db/query/query.sql.go": hdr + "a\n"},
                         {"db/schema/schema.sql": "create table u(a bigint);\n", "db/query/query.sql.go": hdr + "b\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "pass", r); self.assertIn("db/schema/schema.sql changed, which may be why", r["evidence"])

    def test_root_migration_excuses_a_regenerated_sqlc_output_but_not_a_protobuf_one(self):
        hdr = "// Code generated by sqlc. DO NOT EDIT.\n// source: queries.sql\n\npackage db\n"
        repo = make_repo({"migrations/0001_init.sql": "create table u(a int);\n", "internal/db/queries.sql": "select 1;\n",
                          "internal/db/queries.sql.go": hdr + "a\n"},
                         {"migrations/0002_b.sql": "alter table u add b int;\n", "internal/db/queries.sql.go": hdr + "b\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "pass", r); self.assertIn("migrations/0002_b.sql changed, which may be why", r["evidence"])

    def test_a_generator_version_bump_excuses_regenerated_output(self):
        repo = make_repo({"api/user.proto": "message User {}\n", "api/user.pb.go": self.GO_HDR + "a\n",
                          "go.mod": "module x\nrequire google.golang.org/protobuf v1.30.0\n"},
                         {"api/user.pb.go": self.GO_HDR + "b\n", "go.mod": "module x\nrequire google.golang.org/protobuf v1.34.0\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "pass", r); self.assertIn("go.mod changed, which may be why", r["evidence"])

    def test_grpcio_tools_bump_excuses_a_regenerated_pb2(self):
        repo = make_repo({"proto/user.proto": "message User {}\n", "proto/user_pb2.py": "# @generated\na = 1\n",
                          "requirements.txt": "grpcio-tools==1.60.0\n"},
                         {"proto/user_pb2.py": "# @generated\na = 2\n", "requirements.txt": "grpcio-tools==1.66.0\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "pass", r); self.assertIn("requirements.txt changed, which may be why", r["evidence"])

    def test_hand_edit_and_stale_output_together_give_one_fix(self):
        repo = make_repo({"api/user.proto": "message User {}\n", "api/user.pb.go": self.GO_HDR + "a\n",
                          "web/ui.proto": "message Ui {}\n",
                          "web/ui.pb.go": "// Code generated by protoc-gen-go. DO NOT EDIT.\n// source: web/ui.proto\n"},
                         {"api/user.pb.go": self.GO_HDR + "b\n", "web/ui.proto": "message Ui { int32 a = 1; }\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("api/user.pb.go", r["evidence"]); self.assertIn("web/ui.proto changed but web/ui.pb.go", r["evidence"])
        self.assertEqual(r["evidence"].count("regenerate with"), 1, r["evidence"])

    def test_a_long_single_line_file_is_read_only_up_to_the_byte_budget(self):
        heads = {}
        repo = make_repo({"big.min.js": "x" * 200000})
        self.assertEqual(len(R._head(repo, "big.min.js", heads)), R.GEN_HEAD_BYTES)

    def test_sqlc_query_changed_without_its_go_output_warns(self):
        hdr = "// Code generated by sqlc. DO NOT EDIT.\n// source: queries.sql\n\npackage db\n"
        repo = make_repo({"db/queries.sql": "-- name: GetUser :one\nselect 1;\n", "db/queries.sql.go": hdr + "x\n"},
                         {"db/queries.sql": "-- name: GetUser :one\nselect 2;\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("db/queries.sql changed but db/queries.sql.go did not", r["evidence"])

    def test_output_with_another_stem_found_through_its_source_header(self):
        hdr = "// Code generated by protoc-gen-go-grpc. DO NOT EDIT.\n// source: api/user.proto\n\npackage api\n"
        repo = make_repo({"api/user.proto": "service U {}\n", "api/user_service.pb.go": hdr + "x\n"},
                         {"api/user.proto": "service U { rpc Get(A) returns (B); }\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r); self.assertIn("api/user_service.pb.go did not", r["evidence"])

    def test_openapi_spec_changed_without_its_client_warns(self):
        hdr = "/* Generated by OpenAPI Generator. Do not edit the class manually. */\n"
        repo = make_repo({"openapi.yaml": "openapi: 3.0.0\n", "src/client/api.ts": hdr + "export const a = 1\n"},
                         {"openapi.yaml": "openapi: 3.0.0\npaths: {}\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("openapi.yaml changed but src/client/api.ts did not", r["evidence"])

    def test_plain_config_yaml_next_to_a_generated_file_is_not_an_input(self):
        repo = make_repo({"conf/app.yaml": "a: 1\n", "conf/app.pb.go": self.GO_HDR + "x\n"}, {"conf/app.yaml": "a: 2\n"})
        self.assertEqual(self._run(repo)["status"], "na")

    def test_new_generated_file_with_no_identified_input_passes(self):
        repo = make_repo({"a.py": "x = 1\n"}, {"gen/out.generated.ts": "// @generated\nexport {}\n"})
        self.assertEqual(self._run(repo)["status"], "pass")

    def test_prose_lockfiles_vendor_and_plain_config_are_na(self):
        repo = make_repo({"README.md": "x\n", "package-lock.json": "{}\n", "vendor/lib/x.pb.go": "a\n",
                          "config.yaml": "a: 1\n", "src/app.py": "x = 1\n"},
                         {"README.md": "The docs are generated from the code; do not edit them by hand.\n",
                          "package-lock.json": '{"a": 1}\n', "vendor/lib/x.pb.go": "b\n", "config.yaml": "a: 2\n",
                          "src/app.py": "# this value is generated at runtime\nx = 2\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "na", r)

    def test_a_json_file_with_the_same_stem_elsewhere_is_not_an_input(self):
        repo = make_repo({"conf/settings.json": "{}\n", "web/settings.generated.ts": "export {}\n"},
                         {"web/settings.generated.ts": "export const a = 1\n"})
        r = self._run(repo)
        self.assertEqual(r["status"], "pass", r); self.assertIn("input not identified", r["evidence"])

    def test_evaluate_includes_the_item(self):
        repo = make_repo({"a.js": "1\n"}, {"a.js": "2\n"})
        base = sh(repo, "git", "rev-parse", "main")
        items = R.evaluate(repo, "t__gen", base, self._files(repo), offline=True)["items"]
        self.assertIn({"item": "generated files regenerated with their inputs", "status": "na",
                       "evidence": "no generated file or generator input in the change"}, items)


class TestCountCollisions(unittest.TestCase):
    """A test asserts a bare count(*) of a shared table; another change adds rows to that table in its own migration.
    Each is green alone; together the number is off. Fixtures written from scratch."""

    SEED = "CREATE TABLE app.kinds (id int, kind text);\nINSERT INTO app.kinds VALUES (1, 'a'), (2, 'b');\n"
    GATE = ('#!/bin/sh\nset -e\nn=$(psql -tAc "select count(*) from app.kinds")\n'
            '[ "$n" -eq 2 ] || { echo "expected 2 kinds, got $n"; exit 1; }\n')

    def setUp(self):
        home = tempfile.mkdtemp()
        orig = (U.HOME, R.gh_json, R.upstream_slug)
        U.HOME, R.upstream_slug = home, (lambda repo: None)
        R.gh_json = lambda *a: self.fail(f"unexpected gh call {a}")
        self.addCleanup(lambda: (setattr(U, "HOME", orig[0]), setattr(R, "gh_json", orig[1]),
                                 setattr(R, "upstream_slug", orig[2])))

    @staticmethod
    def _files(repo, rng="main...HEAD"):
        return D.parse(sh(repo, "git", "diff", rng))

    def _landed(self, mine, theirs_path, theirs_text):
        repo = make_repo({"db/migrations/001_seed.sql": self.SEED}, mine)
        base = sh(repo, "git", "rev-parse", "main")
        sh(repo, "git", "checkout", "-q", "main")
        os.makedirs(os.path.join(repo, os.path.dirname(theirs_path)), exist_ok=True)
        open(os.path.join(repo, theirs_path), "w").write(theirs_text)
        sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "theirs: more kinds")
        sh(repo, "git", "checkout", "-q", "fix")
        return repo, base

    def test_gate_script_count_vs_rows_landed_on_the_tracking_ref_fails(self):
        repo, base = self._landed({"ci/gate_kinds.sh": self.GATE}, "db/migrations/002_more.sql",
                                  "insert into kinds (id, kind) values (3, 'c'), (4, 'd');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)
        self.assertIn("app.kinds gets rows from db/migrations/002_more.sql", r["evidence"])
        self.assertIn("theirs: more kinds", r["evidence"]); self.assertIn("measure the count", r["evidence"])

    def test_combined_string_literal_in_a_python_test_counts(self):
        test = ('def test_counts(db):\n    got = db.one("select count(*) from app.kinds")\n'
                '    assert f"0/0/{got}" == "0/0/2"\n')
        repo, base = self._landed({"tests/test_kinds.py": test}, "db/seeds/kinds.sql",
                                  "DELETE FROM app.kinds WHERE id = 2;\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)

    def test_open_pr_writing_the_table_warns_and_is_cached(self):
        repo = make_repo({"db/migrations/001_seed.sql": self.SEED}, {"ci/gate_kinds.sh": self.GATE})
        R.upstream_slug = lambda repo: "o/r"
        page = {"data": {"repository": {"pullRequests": {"totalCount": 2, "pageInfo": {"hasNextPage": False},
                "nodes": [{"number": n, "url": f"https://github.com/o/r/pull/{n}", "isDraft": False, "headRefOid": h,
                           "author": {"login": who, "__typename": "User"}, "files": {"nodes": [{"path": p}]}}
                          for n, h, who, p in ((51, "h51", "ann", "db/migrations/003_x.sql"),
                                               (52, "h52", "bo", "src/app.py"))]}}}}
        R.gh_json = lambda *a: page if a[0] == "graphql" else (
            [{"filename": "db/migrations/003_x.sql", "patch": "@@ -0,0 +1 @@\n+INSERT INTO \"app\".\"kinds\" VALUES (9, 'z');"}]
            if "/51/" in a[0] else self.fail(f"unexpected fetch {a}"))
        r = R.count_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), me="me")
        self.assertEqual(r["status"], "warn", r)
        self.assertIn("#51 by ann (https://github.com/o/r/pull/51) writes rows to app.kinds", r["evidence"])
        self.assertNotIn("#52", r["evidence"])                            # touched no SQL: never fetched
        self.assertEqual(U.read_json(os.path.join(U.HOME, "cache", "pr-writes", "o__r", "51.json"))["head"], "h51")

    def test_falsifiers(self):
        cases = {
            "filtered to own keys": "n=$(psql -tAc \"select count(*) from app.kinds where kind = 'mine'\")\n[ \"$n\" -eq 1 ] || exit 1\n",
            "filtered on the next line": "n=$(psql -tAc \"select count(*) from app.kinds\n where id in (1, 2)\")\n[ \"$n\" -eq 2 ] || exit 1\n",
            "other table": "n=$(psql -tAc \"select count(*) from app.colors\")\n[ \"$n\" -eq 2 ] || exit 1\n",
            "local temp table": "psql -c \"create temp table kinds (id int)\"\nn=$(psql -tAc \"select count(*) from kinds\")\n[ \"$n\" -eq 0 ] || exit 1\n",
            "no asserted number": "psql -tAc \"select count(*) from app.kinds\" > counts.txt\n",
            "lower bound": "n=$(psql -tAc \"select count(*) from app.kinds\")\n[ \"$n\" -gt 0 ] || exit 1\n",
            "non-empty check": "n=$(psql -tAc \"select count(*) from app.kinds\")\n[ \"$n\" -ne 0 ] || exit 1\n",
            "empty check": "n=$(psql -tAc \"select count(*) from app.kinds\")\n[ -z \"$n\" ] && exit 1\n",
        }
        files = {label: ("ci/gate_kinds.sh", g) for label, g in cases.items()}
        files["python != 0"] = ("tests/test_kinds.py", 'def test_k(db):\n    got = db.one("select count(*) from app.kinds")\n'
                                '    if got != 0:\n        return\n    raise AssertionError("empty")\n')
        files["shell != \"0\""] = ("ci/gate_kinds.sh", 'n=$(psql -tAc "select count(*) from app.kinds")\n[ "$n" != "0" ] || exit 1\n')
        files["python != 0.0"] = ("tests/test_kinds.py", 'def test_k(db):\n    got = db.one("select count(*) from app.kinds")\n'
                                  '    if got != 0.0:\n        return\n    raise AssertionError("empty")\n')
        files["js !== 0"] = ("tests/kinds.test.js", 'test("k", async () => {\n  const got = await one("select count(*) from app.kinds");\n'
                             '  expect(got !== 0).toBe(true);\n});\n')
        for label, (path, gate) in files.items():
            with self.subTest(label):
                repo, base = self._landed({path: gate}, "db/migrations/002_more.sql",
                                          "insert into app.kinds values (3, 'c');\n")
                r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
                self.assertIn(r["status"], ("na", "pass"), r)

    def test_table_the_test_file_creates_outside_the_diff_is_local(self):
        gate = "psql -c \"create temp table kinds (id int)\"\n"
        repo = make_repo({"db/migrations/001_seed.sql": self.SEED, "ci/gate_kinds.sh": gate},
                         {"ci/gate_kinds.sh": gate + "n=$(psql -tAc \"select count(*) from kinds\")\n[ \"$n\" -eq 0 ] || exit 1\n"})
        r = R.count_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), offline=True)
        self.assertEqual(r["status"], "na", r)

    def test_system_catalog_counts_are_ignored(self):
        repo = make_repo({"a.py": "x = 1\n"}, {"tests/test_conn.py":
                         'def test_conns(db):\n    assert db.one("select count(*) from pg_stat_activity") == 1\n'})
        r = R.count_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), offline=True)
        self.assertEqual(r["status"], "na", r)

    def test_fail_unless_exactly_n_counts(self):
        cases = (("-ne 2", "ci/gate_kinds.sh", 'n=$(psql -tAc "select count(*) from app.kinds")\n[ "$n" -ne 2 ] && exit 1\n'),
                 ("python != 2", "tests/test_kinds.py", 'def test_k(db):\n    got = db.one("select count(*) from app.kinds")\n'
                  '    if got != 2:\n        raise AssertionError(got)\n'),
                 ("combined 0/0/$n", "ci/gate_kinds.sh",
                  'n=$(psql -tAc "select count(*) from app.kinds")\n[ "0/0/$n" != "0/0/2" ] && exit 1\n'))
        for label, path, gate in cases:
            with self.subTest(label):
                repo, base = self._landed({path: gate}, "db/migrations/002_more.sql", "insert into app.kinds values (3, 'c');\n")
                r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
                self.assertEqual(r["status"], "fail", r)

    def test_sql_named_with_a_gate_word_outside_gate_dirs_is_a_writer(self):
        # deliberate (see _sql_writer_file): db/check_kinds.sql inserting rows counts as a writer
        repo, base = self._landed({"ci/gate_kinds.sh": self.GATE}, "db/check_kinds.sql",
                                  "insert into app.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)

    def test_rspec_eq_without_parentheses_counts(self):
        spec = 'it "seeds" do\n  n = conn.select_value("select count(*) from app.kinds")\n  expect(n).to eq 2\nend\n'
        repo, base = self._landed({"spec/kinds_spec.rb": spec}, "db/migrations/002_more.sql",
                                  "insert into app.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)

    def test_gate_sql_seeding_its_own_rows_is_not_a_writer(self):
        repo, base = self._landed({"ci/gate_kinds.sh": self.GATE}, "ci/check_kinds.sql",
                                  "insert into app.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "pass", r)

    def test_writer_named_like_a_test_word_still_counts(self):
        repo, base = self._landed({"ci/gate_kinds.sh": self.GATE}, "db/migrations/002_latest_kinds.sql",
                                  "insert into app.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)

    def test_same_named_temp_table_does_not_hide_a_qualified_count(self):
        gate = "psql -c \"create temp table kinds (id int)\"\n" + self.GATE
        repo, base = self._landed({"ci/gate_kinds.sh": gate}, "db/migrations/002_more.sql",
                                  "insert into app.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "fail", r)

    def _pr_page(self, n=61, head="h61", path="db/migrations/004_y.sql"):
        return {"data": {"repository": {"pullRequests": {"totalCount": 1, "pageInfo": {"hasNextPage": False},
                "nodes": [{"number": n, "url": f"u/{n}", "isDraft": False, "headRefOid": head,
                           "author": {"login": "cy", "__typename": "User"}, "files": {"nodes": [{"path": path}]}}]}}}}

    def test_open_pr_paths_cache_hit_fetch_failure_and_patchless(self):
        repo = make_repo({"db/migrations/001_seed.sql": self.SEED}, {"ci/gate_kinds.sh": self.GATE})
        base = sh(repo, "git", "rev-parse", "main")
        R.upstream_slug = lambda repo: "o/r"
        page = self._pr_page()
        os.makedirs(os.path.join(U.HOME, "cache", "pr-writes", "o__r"))
        U.write_json(os.path.join(U.HOME, "cache", "pr-writes", "o__r", "61.json"),
                     {"head": "h61", "at": time.time(), "got": {"tables": ["app.kinds"], "unread": [], "cut": False}})
        R.gh_json = lambda *a: page if a[0] == "graphql" else self.fail(f"cache miss {a}")
        r = R.count_collisions(repo, base, self._files(repo), me="me")
        self.assertEqual(r["status"], "warn", r); self.assertIn("#61 by cy", r["evidence"])
        page = self._pr_page(head="h62")                                          # new head: re-fetch, which fails
        R.gh_json = lambda *a: page if a[0] == "graphql" else None
        r = R.count_collisions(repo, base, self._files(repo), me="me")
        self.assertEqual(r["status"], "warn", r); self.assertIn("1 couldn't be fetched", r["evidence"])
        page = self._pr_page(head="h63")                                          # a SQL file sent without a patch
        R.gh_json = lambda *a: page if a[0] == "graphql" else [{"filename": "db/migrations/004_y.sql", "changes": 900}]
        r = R.count_collisions(repo, base, self._files(repo), me="me")
        self.assertEqual(r["status"], "warn", r); self.assertIn("couldn't be read in full (#61)", r["evidence"])

    def test_same_name_in_another_schema_does_not_count(self):
        repo, base = self._landed({"ci/gate_kinds.sh": self.GATE}, "db/migrations/002_more.sql",
                                  "insert into audit.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "pass", r)

    def test_rows_written_by_a_test_fixture_do_not_count(self):
        repo, base = self._landed({"ci/gate_kinds.sh": self.GATE}, "tests/fixtures/kinds.sql",
                                  "insert into app.kinds values (3, 'c');\n")
        r = R.count_collisions(repo, base, self._files(repo, f"{base}..HEAD"), offline=True, base_ref="main")
        self.assertEqual(r["status"], "pass", r)

    def test_count_in_non_test_code_is_na(self):
        repo = make_repo({"a.py": "x = 1\n"}, {"src/report.py": 'q = "select count(*) from app.kinds"\nassert q\nLIMIT = 2\n'})
        r = R.count_collisions(repo, sh(repo, "git", "rev-parse", "main"), self._files(repo), offline=True)
        self.assertEqual(r["status"], "na", r)

    def test_wired_into_evaluate(self):
        repo = make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
        names = [i["item"] for i in R.evaluate(repo, "p", sh(repo, "git", "rev-parse", "main"),
                                                 self._files(repo), offline=True)["items"]]
        self.assertIn("no other change moves a table a test counts", names)




class TestNitTier(unittest.TestCase):
    """--nits: a verified non-blocking tier kept apart from the findings (ReviewBench 2026-11-11, low recall 27%)."""

    @staticmethod
    def _f(title, line, severity="low", file="a.py"):
        return {"severity": severity, "file": file, "line": line, "title": title, "problem": "p",
                "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}

    def _run(self, nits_out, verdicts=None, nits=True, env=None, fail_batch=False, budget=None, findings=1, verify_cost=0.0,
             review_cost=0.0, verify_error=None, passes=1, repo_files=None, sweep_out=(), sweep_cost=0.0,
             sites_hold=(), finding_sites=None, blocking=1, bug_out=(), bug_cost=0.0, finding_problem=None):
        """-> (review.json, calls). `passes` > 1 splits the diff into that many review passes. The fake reviewer returns
        `findings` findings, the first `blocking` of them important and the rest medium, and `nits_out` as nits; the nit
        verifier answers `verdicts` (index -> (keep, confidence)), default keep/high for every nit."""
        from unittest import mock
        repo = make_repo(*(repo_files or ({"a.py": "x = 1\n"},
                                          {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30))})))
        calls = []

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            calls.append({"kind": kw.get("kind"), "model": model, "schema": schema, "prompt": prompt})
            if budget and budget.exhausted():                 # what the real claude() does
                raise U.Failed("budget exhausted")
            if kw.get("kind") == "bug_sweep":
                if budget is not None:
                    budget.add(bug_cost)
                return {"findings": [dict(f) for f in bug_out]}, bug_cost
            if "findings" in schema["properties"]:
                first = dict(self._f("division by zero in f", 1, "important"),
                             **({"problem": finding_problem} if finding_problem is not None else {}),
                             **({"also_at": list(finding_sites)} if finding_sites else {}))
                out = {"summary": "s", "findings": [first] +
                       [self._f(w, 3 + 2 * i, "important" if i < blocking - 1 else "medium") for i, w in
                        enumerate(["unclosed socket in g", "README flag renamed", "retry loop never sleeps", "lock held across await", "token logged at info", "timeout default changed", "empty list crashes max"][:findings - 1])]}
                if "nits" in schema["properties"]:
                    out["nits"] = nits_out
                if budget is not None:
                    budget.add(review_cost)
                return out, 0.1
            if kw.get("kind") == "nit_sweep":
                if budget is not None:
                    budget.add(sweep_cost)
                return {"nits": list(sweep_out)}, sweep_cost
            if "verdicts" in schema["properties"]:
                if fail_batch:
                    raise U.Failed("usage limit")
                budget.add(0.05)                                 # what the real claude() does with the CLI's cost
                n = prompt.count("Falsification test:")
                vs = verdicts or {}
                held = {"sites_hold": list(sites_hold)} if "sites_hold" in str(schema) else {}
                return {"verdicts": [{"index": i, "keep": vs.get(i, (True, "high"))[0], "severity": "low",
                                      "confidence": vs.get(i, (True, "high"))[1], "evidence": f"e{i}", **held}
                                     for i in range(n) if vs.get(i, (True, "high")) is not None]}, 0.05
            if budget is not None:
                budget.add(verify_cost)
            if verify_error:
                raise U.Failed(verify_error)
            return {"keep": True, "severity": "important", "method": "read", "actions": "", "evidence": "e",
                    "confidence": "high", **({"sites_hold": list(sites_hold)} if "sites_hold" in str(schema) else {})}, 0.02
        home = tempfile.mkdtemp(prefix="crucible-home-")
        real_chunk = V.diff_mod.chunk

        def chunk(files, *a, **kw):
            chunks, unc = real_chunk(files, *a, **kw)
            return [dict(c, text=c["text"] + f"\n# pass {i}") for c in chunks for i in range(passes)], unc
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake), \
                mock.patch.object(V.diff_mod, "chunk", chunk), \
                mock.patch.dict(os.environ, dict({"CRUCIBLE_CACHE": os.path.join(home, "c")}, **(env or {}))):
            d = V.run_review(repo, "main", budget_usd=budget, offline=True, skip_checks=True, log=lambda *_: None,
                             nits=nits)
            return U.read_json(os.path.join(d, "review.json")), calls

    def test_callers_outside_the_diff_reach_the_prompt_only_with_nits(self):
        files = ({"a.py": "def rebuild_index(x, y):\n    return x\n", "b.py": "from a import rebuild_index\nrebuild_index(1, 2)\n"},
                 {"a.py": "def rebuild_index(x):\n    return x\n"})
        for nits, want in ((True, True), (None, False)):
            _r, calls = self._run([], nits=nits, repo_files=files)
            prompt = next(c["prompt"] for c in calls if c["kind"] == "review")
            self.assertEqual("Contracts this change altered" in prompt, want, nits)
            self.assertEqual("b.py:2: rebuild_index(1, 2)" in prompt, want, nits)

    def test_off_by_default_prompt_schema_and_record_unchanged(self):
        r, calls = self._run([self._f("a nit", 2)], nits=None)
        review = [c for c in calls if c["kind"] == "review"]
        self.assertIs(review[0]["schema"], V.FINDINGS_SCHEMA)
        self.assertNotIn("Second tier", review[0]["prompt"])
        self.assertNotIn("verify_nits", [c["kind"] for c in calls])
        self.assertNotIn("nits", r); self.assertNotIn("nits", r["inputs"])
        self.assertNotIn("## Nits", V.report(r, {}))

    def test_twenty_nits_per_pass(self):
        """ReviewBench run 2: the cap of 10 never bound; the prompt's own number set the reviewer's sights."""
        words = ("socket cache parser retry docstring README timeout locale tempfile mutex enum regex cursor buffer "
                 "signal header cookie session pager encoder decoder schema").split()
        r, calls = self._run([self._f(f"{w} {w[::-1]} {w.upper()}x", i + 2) for i, w in enumerate(words)])
        self.assertEqual(V.NITS_SCHEMA["maxItems"], 20)
        self.assertIn("at most 20", next(c["prompt"] for c in calls if c["kind"] == "review"))
        self.assertEqual(len(r["nits"]) + len(r["nits_dropped"]), 20)    # anything past 20 is cut

    def test_house_comment_checks_become_nits(self):
        """ReviewBench run 2: the house-style comment checks were 70 of the 72 false maintainability findings."""
        from unittest import mock
        import crucible.style as S
        house = [S._f("low", "a.py", 3 + i, t, "d", "x", "w") for i, t in enumerate(
            ["Over-commented compared with this file", "Comment narrates the obvious", "Large new logic with no comments",
             "Over-commented again elsewhere in the file"])]
        with mock.patch.object(V.style_mod, "check", lambda *a, **k: [dict(f) for f in house]):
            r, calls = self._run([self._f("a reviewer nit", 20)], verdicts={0: (True, "high"), 1: (False, "high")})
            self.assertFalse([f for f in r["findings"] if f.get("source") == "style"])
            nit_prompt = next(c["prompt"] for c in calls if c["kind"] == "verify_nits")
            self.assertEqual(nit_prompt.count("Falsification test:"), 1 + V.HOUSE_NITS_MAX)
            self.assertLess(nit_prompt.index("a reviewer nit"), nit_prompt.index("Over-commented"))
            self.assertEqual([f["title"] for f in r["nits"]], ["a reviewer nit", "Comment narrates the obvious",
                                                               "Large new logic with no comments"])
            r, _ = self._run([], nits=None)                          # without --nits: findings, as before
            self.assertEqual(sum(f.get("source") == "style" for f in r["findings"]), 4)

    def test_also_at_sites_filtered_then_kept_only_when_the_verifier_confirms_them(self):
        """ReviewBench run 4 kept "all six publish workflows" as one finding at one workflow: one golden site of six.
        Other sites go in also_at; only a changed file's real line survives the $0 filter, only a confirmed one stays."""
        files = ({"a.py": "x = 1\n", "b.py": "y = 1\n", "c.py": "z = 1\n"},
                 {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30)), "b.py": "y = 2\nw = 3\n"})
        nit = dict(self._f("same trigger narrowed", 2),
                   also_at=["b.py:2", "./b.py:2", "`b.py:1`", "c.py:1", "b.py:99", "a.py:2", "nonsense", 7])
        r, calls = self._run([nit], repo_files=files, sites_hold=["b.py:2", "c.py:1"])
        v = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIs(v["schema"], V.NIT_VERDICTS_SITES_SCHEMA)
        self.assertIn("The same flaw is also claimed at: b.py:2, b.py:1.", v["prompt"])
        self.assertEqual(r["nits"][0]["also_at"], ["b.py:2"])        # c.py isn't changed: never sent, never kept
        r, _ = self._run([nit], repo_files=files, sites_hold=[])
        self.assertNotIn("also_at", r["nits"][0])                     # the nit stands; unconfirmed sites go

    def test_finding_sites_end_to_end_through_review(self):
        """The finding tier: the $0 filter on cands, the verifier's schema and sites_hold, the fail-closed branch, and
        report.md for a finding and a nit."""
        files = ({"a.py": "x = 1\n", "b.py": "y = 1\n"},
                 {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30)), "b.py": "y = 2\nw = 3\n"})
        sites = ["b.py:2", "b.py:1", "c.py:1", "b.py:50"]
        r, calls = self._run([dict(self._f("a nit", 3), also_at=["b.py:1"])], repo_files=files, finding_sites=sites,
                             sites_hold=["b.py:2", "b.py:1"])
        fv = [c for c in calls if c["kind"] in ("verify", "verify_cheap")]
        self.assertTrue(fv and all(c["schema"] is V.VERIFY_SITES_SCHEMA for c in fv))
        self.assertIn("also claimed at: b.py:2, b.py:1.", fv[0]["prompt"])          # c.py and b.py:50 never sent
        f = next(f for f in r["findings"] if f["line"] == 1)
        self.assertEqual(f["also_at"], ["b.py:2", "b.py:1"])
        md = V.report(r, {})
        self.assertIn("- also at (verified): `b.py:2`, `b.py:1`", md)
        self.assertIn("Also at: `b.py:1`.", md)
        self.assertNotIn("Also at:", V.report(dict(r, nits=[{k: v for k, v in r["nits"][0].items() if k != "also_at"}]), {}))
        r, _ = self._run([], repo_files=files, finding_sites=sites, sites_hold=["b.py:2"], verify_error="usage limit")
        f = next(f for f in r["findings"] if f["line"] == 1)
        self.assertEqual(f["verification"]["status"], "unverified")
        self.assertNotIn("also_at", f)                                               # kept, but no unchecked site

    def test_verifiers_judge_causation_against_the_whole_range(self):
        """ReviewBench run 5: 29 dropped claims cited a line the PR adds, refuted as "not caused by this change" after
        the verifier read only `git show HEAD` or upstream main. Both verifiers now get the range, and which cited
        lines it adds."""
        r, calls = self._run([self._f("a nit", 3), self._f("a nit on an old line", 99)])
        scope = V.CHANGE_SCOPE.format(base=r["base"][:12])
        fv = next(c for c in calls if c["kind"] in ("verify", "verify_cheap"))
        self.assertIn(scope, fv["prompt"])
        self.assertIn(f"git diff {r['base'][:12]} HEAD", fv["prompt"])
        self.assertIn("The cited line a.py:1 is one this range adds or rewrites.", fv["prompt"])
        self.assertLess(fv["prompt"].index(scope), fv["prompt"].index("Claim: "))
        nv = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIn(scope, nv["prompt"])
        self.assertIn("(at a.py:3, a line this change adds, proposed severity low)", nv["prompt"])
        self.assertIn("(at a.py:99, proposed severity low)", nv["prompt"])

    def test_scope_sits_right_before_the_real_claim_whatever_since_holds(self):
        """A `since` text can hold diff lines, so a "Claim:" line in it must not attract the scope line (the first
        version put it on the first "Claim:" line by regex). The rendered layout is pinned with and without scope."""
        f = self._f("the real claim", 3)
        since = "Changes since abc:\n Claim: an old line in a diff\n"
        p = V.verify_prompt(f, "    1  x = 2\n 2  y = 3", since, scope="SCOPE LINE")
        lines = p.split("\n")
        i = next(n for n, l in enumerate(lines) if l.strip() == "SCOPE LINE")
        self.assertEqual(p.count("SCOPE LINE"), 1)
        self.assertEqual(lines[i + 1].strip(), "Claim: the real claim (at a.py:3, proposed severity low)")
        self.assertEqual(len(lines[i]) - len(lines[i].lstrip()), len(lines[i + 1]) - len(lines[i + 1].lstrip()))
        self.assertEqual(p.replace(lines[i] + "\n", "", 1), V.verify_prompt(f, "    1  x = 2\n 2  y = 3", since))

    def test_no_base_leaves_the_verifier_prompts_as_they_were(self):
        f = self._f("t", 3)
        self.assertEqual(V.change_scope(""), "")
        self.assertEqual(V.verify_prompt(f, "code"), V.verify_prompt(f, "code", scope=""))
        self.assertNotIn("merge-base", V.verify_prompt(f, "code"))
        self.assertEqual(V.nit_verify_prompt([(f, "code")]), V.nit_verify_prompt([(f, "code")], "", {"a.py": {3}}))
        self.assertNotIn("a line this change adds", V.nit_verify_prompt([(f, "code")]))
        self.assertNotIn("is one this range adds", V.change_scope("abc", f, {"a.py": {4}, "b.py": {3}}))
        self.assertIn("a.py:3 is one this range adds", V.change_scope("abc", f, {"a.py": {3}}))

    def test_nit_verifier_is_told_which_refutations_settle_only_style(self):
        # R6: a rule-quoting security nit dropped as "consistent with existing convention", and a stub made harmful
        # by the change dropped as "predates this change" (eval/NOTES 2026-11-20 has the A/B).
        # The note sits after the checking rules and before the scope line and the claims; the finding verifier's
        # prompt doesn't get it.
        f = self._f("new fs call takes the raw user path", 3)
        p = V.nit_verify_prompt([(f, "code")], "abc", {"a.py": {3}})
        note = textwrap.dedent(V.NIT_REFUTATIONS_NOTE)
        self.assertEqual(p.count(note), 1)
        for words in ('"Other code already does the same" disproves a claim about\nconsistency or style only',
                      "a rule the project wrote down", "whether the code this change adds follows it",
                      "even when its neighbours break it too", '"That code predates\nthis change"',
                      "makes old code\nreachable or harmful"):
            self.assertIn(words, note)
        self.assertLess(p.index("merely brief"), p.index(note))
        self.assertLess(p.index(note), p.index("Do not modify files"))
        self.assertLess(p.index("Do not modify files"), p.index(V.change_scope("abc")))
        self.assertLess(p.index(V.change_scope("abc")), p.index("[0] new fs call"))
        self.assertNotIn("Other code already does the same", V.verify_prompt(f, "code"))

    def test_swept_nit_sites_are_filtered_like_the_reviewers(self):
        files = ({"a.py": "x = 1\n", "b.py": "y = 1\n"},
                 {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30)), "b.py": "y = 2\nw = 3\n"})
        swept = dict(self._f("swept: same flaw", 5), also_at=["b.py:2", "a.py:5", "c.py:1", "b.py:9"])
        r, calls = self._run([], repo_files=files, sweep_out=[swept], sites_hold=["b.py:2"], budget=5.0)
        v = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIn("The same flaw is also claimed at: b.py:2.", v["prompt"])      # own site, c.py, b.py:9 gone
        self.assertEqual(next(f for f in r["nits"] if f["title"] == "swept: same flaw")["also_at"], ["b.py:2"])

    def test_finding_sites_go_through_the_verifier_and_fail_closed(self):
        from unittest import mock
        f = {"severity": "medium", "file": "a.yml", "line": 8, "title": "t", "wrong_if": "w", "also_at": ["b.yml:8"]}
        seen = []

        def fake(prompt, model, schema, *a, **kw):
            seen.append((schema, prompt))
            return {"keep": True, "severity": "medium", "method": "read", "actions": "", "evidence": "e",
                    "confidence": "high", "sites_hold": ["b.yml:8", "z.yml:1"]}, 0.0
        with mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE_VERIFY": "0"}):
            v, _ = V.verify_tiered(f, "code", ".", U.Budget(None), ["m"])
        self.assertIs(seen[0][0], V.VERIFY_SITES_SCHEMA)
        self.assertIn("also claimed at: b.yml:8", seen[0][1])
        self.assertEqual(V.sites_from_verdict(dict(f), v)["also_at"], ["b.yml:8"])   # only sites it was asked about
        for bad in (None, dict(v, keep=False), dict(v, salvaged=True), {k: x for k, x in v.items() if k != "sites_hold"}):
            self.assertNotIn("also_at", V.sites_from_verdict(dict(f), bad))
        self.assertEqual(V.sites_note({"title": "t"}), "")

    def test_clean_sites(self):
        f = {"file": "a.py", "line": 3, "also_at": ["a.py:3", "a.py:4-6", " ./b/c.py:10 ", "b/c.py:10", "b/c.py:11",
                                                    "d.py:1", "b/c.py:0", "b/c.py", None]}
        self.assertEqual(V.clean_sites(f, {"a.py": 5, "b/c.py": 10})["also_at"], ["a.py:4", "b/c.py:10"])
        self.assertNotIn("also_at", V.clean_sites({"file": "a.py", "line": 1, "also_at": ["x.py:1"]}, {"a.py": 5}))
        many = {"file": "a.py", "line": 1, "also_at": [f"a.py:{i}" for i in range(2, 30)]}
        self.assertEqual(len(V.clean_sites(many, {"a.py": 40})["also_at"]), V.MAX_SITES)

    def test_expr_sites(self):
        """ReviewBench run 6: `baseUrl = url.origin` found in two routes, missed in a third that repeats it."""
        text = {"r/login.ts": [(27, "  const x = 1;"), (28, "  const baseUrl = url.origin;"), (29, "  output_dir = 2")],
                "r/setup.ts": [(10, "import a"), (55, "  const baseUrl = url.origin;"), (56, "  const baseUrl = url.origin;")],
                "r/meta.ts": [(4, "  return baseUrl = url.origin")],
                "r/far.ts": [(9, "  // nothing here"), (12, "  output_dir = 3")]}
        f = {"file": "r/login.ts", "line": 28, "title": "routes use `baseUrl = url.origin`",
             "problem": "`output_dir` and `r/setup.ts:55` and `getPublicOrigin()` and `url.origin` too"}
        out = V.expr_sites(f, text)
        self.assertEqual(out["also_at"], ["r/meta.ts:4", "r/setup.ts:55"])          # first line per other file
        self.assertEqual(out["expr_sites"], out["also_at"])
        self.assertNotIn("also_at", f)                                              # f itself untouched
        # a bare name, a path and an expression not on the item's own line sweep nothing
        for quote in ("`output_dir`", "`r/setup.ts:55`", "`getPublicOrigin()`"):
            g = dict(f, title="t", problem=quote)
            self.assertIs(V.expr_sites(g, text), g, quote)
        g = dict(f, line=200)
        self.assertIs(V.expr_sites(g, text), g)                                     # own line not added: unchanged
        # files f already names are skipped; room is MAX_SITES minus its own also_at
        out = V.expr_sites(dict(f, also_at=["r/setup.ts:56"]), text)
        self.assertEqual(out["also_at"], ["r/setup.ts:56", "r/meta.ts:4"])
        full = dict(f, also_at=[f"r/far.ts:{i}" for i in range(V.MAX_SITES)])
        self.assertIs(V.expr_sites(full, text), full)
        # another item quoting the same expression within EXPR_NEAR already reports that site; a different one doesn't
        same = {"file": "r/setup.ts", "line": 60, "title": "`baseUrl = url.origin` here too", "problem": ""}
        other = {"file": "r/setup.ts", "line": 50, "title": "`setup_state` overwritten", "problem": "`step: 1`"}
        self.assertEqual(V.expr_sites(f, text, [f, same])["also_at"], ["r/meta.ts:4"])
        self.assertEqual(V.expr_sites(f, text, [f, other])["also_at"], ["r/meta.ts:4", "r/setup.ts:55"])
        # in more than EXPR_MAX_FILES other files: too common to be one flaw
        common = {f"r/m{i}.ts": [(1, "  const baseUrl = url.origin;")] for i in range(V.EXPR_MAX_FILES + 1)}
        g = dict(f, problem="")
        self.assertIs(V.expr_sites(g, dict(common, **{"r/login.ts": text["r/login.ts"]})), g)
        three = {k: v for k, v in list(common.items())[:V.EXPR_MAX_FILES]}
        self.assertEqual(len(V.expr_sites(g, dict(three, **{"r/login.ts": text["r/login.ts"]}))["also_at"]),
                         V.EXPR_MAX_FILES)

    def test_expr_sites_quantifier_bounds_are_pinned(self):
        """EXPR_RX's {8,80} and EXPR_PATH's \\w{1,5} extension, at the bound and one past, through expr_sites."""
        def swept(expr):
            text = {"a.py": [(10, f"  {expr}")], "b.py": [(5, f"  {expr}")]}
            f = {"file": "a.py", "line": 10, "title": f"`{expr}`", "problem": ""}
            return V.expr_sites(f, text).get("also_at") == ["b.py:5"]
        pad = lambda n: "q = u." + "x" * (n - 6)                                  # an expression n chars long
        for n, want in ((7, False), (8, True), (80, True), (81, False)):
            self.assertEqual(swept(pad(n)), want, n)
        # a file name with a 1- to 5-char extension is a path, not an expression; a 6-char one, or none, is not a path
        for expr, want in (("src/main.c", False), ("src/a.jsonc", False), ("src/a.config", True), ("self.db.", True)):
            self.assertEqual(swept(expr), want, expr)

    def test_expr_sites_window_and_one_claim_per_site(self):
        for off, want in ((3, True), (-3, True), (4, False), (-4, False)):
            text = {"a.py": [(10 + off, "base = url.origin")], "b.py": [(5, "base = url.origin")]}
            f = {"file": "a.py", "line": 10, "title": "`base = url.origin`", "problem": ""}
            self.assertEqual("also_at" in V.expr_sites(f, text), want, off)
        text = {"a.py": [(10, "base = url.origin")], "b.py": [(20, "base = url.origin")],
                "c.py": [(30, "base = url.origin")]}
        a = {"file": "a.py", "line": 10, "title": "`base = url.origin`", "problem": ""}
        b = {"file": "b.py", "line": 20, "title": "`base = url.origin` again", "problem": ""}
        out = V.sweep_expr_sites([a, b], text, [a, b])
        self.assertEqual([x.get("also_at") for x in out], [["c.py:30"], None])     # c.py claimed once
        listed = dict(b, also_at=["c.py:31"])                                     # a reviewer's site 1 line off
        self.assertIs(V.sweep_expr_sites([a], text, [a, listed])[0], a)
        # a different expression near a claimed site is a different flaw: both are swept
        text = {"a.py": [(10, "base = url.origin")], "e.py": [(5, "p = os.path.join(root)")],
                "d.py": [(20, "base = url.origin"), (25, "p = os.path.join(root)")]}
        e = {"file": "e.py", "line": 5, "title": "`os.path.join(root)`", "problem": ""}
        self.assertEqual([x.get("also_at") for x in V.sweep_expr_sites([a, e], text, [a, e])],
                         [["d.py:20"], ["d.py:25"]])
        # one item quoting two expressions: another item covering only the first doesn't block the second's site
        text = {"a.py": [(10, "base = url.origin; p = os.path.join(root)")], "x.py": [(20, "p = os.path.join(root)")],
                "y.py": [(1, "base = url.origin")]}
        two = {"file": "a.py", "line": 10, "title": "`base = url.origin`", "problem": "and `os.path.join(root)`"}
        g = {"file": "x.py", "line": 22, "title": "`base = url.origin` here", "problem": ""}
        self.assertEqual(V.sweep_expr_sites([two], text, [two, g])[0]["also_at"], ["x.py:20", "y.py:1"])
        # only the expression on the reported line is claimed: the other one's later line stays open to its own item
        apart = {"a.py": [(10, "base = url.origin; p = os.path.join(root)")], "h.py": [(3, "p = os.path.join(root)")],
                 "w.py": [(10, "base = url.origin"), (15, "p = os.path.join(root)")]}
        h = {"file": "h.py", "line": 3, "title": "`os.path.join(root)`", "problem": ""}
        self.assertEqual([x.get("also_at") for x in V.sweep_expr_sites([two, h], apart, [two, h])],
                         [["w.py:10"], ["w.py:15"]])
        # a reviewer's listed site claims only the expressions on its own line
        lister = {"file": "z.py", "line": 1, "title": "`base = url.origin`", "problem": "`os.path.join(root)`",
                  "also_at": ["x.py:20"]}
        self.assertEqual(V.sweep_expr_sites([a], dict(text, **{"x.py": [(20, "p = os.path.join(root)"),
                                                                        (25, "base = url.origin")]}),
                                            [a, lister])[0]["also_at"], ["x.py:25", "y.py:1"])

    def test_expr_sites_end_to_end_only_with_nits_and_only_when_held(self):
        files = ({"a.py": "x = 1\n", "b.py": "y = 1\n"},
                 {"a.py": "x = 2\nbase = req.origin\n" + "".join(f"y{i} = {i}\n" for i in range(30)),
                  "b.py": "y = 2\nw = 3\nbase = req.origin\n"})
        nit = dict(self._f("internal origin", 2), problem="uses `base = req.origin` behind a proxy")
        r, calls = self._run([nit], repo_files=files, sites_hold=["b.py:3"])
        v = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIn("The same flaw is also claimed at: b.py:3.", v["prompt"])
        self.assertEqual(r["nits"][0]["also_at"], ["b.py:3"])
        self.assertEqual(r["nits"][0]["expr_sites"], ["b.py:3"])
        r, _ = self._run([nit], repo_files=files, sites_hold=[])
        self.assertNotIn("also_at", r["nits"][0])                    # swept, not held: not reported
        self.assertEqual(r["nits"][0]["expr_sites"], ["b.py:3"])     # but countable
        _, calls = self._run([nit], repo_files=files, nits=None)
        self.assertTrue(all("also claimed" not in c["prompt"] for c in calls))

    def test_expr_sites_reach_findings_and_swept_nits(self):
        files = ({"a.py": "x = 1\n", "b.py": "y = 1\n"},
                 {"a.py": "base = req.origin\n" + "".join(f"y{i} = {i}\n" for i in range(30)),
                  "b.py": "y = 2\nbase = req.origin\n"})
        from unittest import mock
        real = self._f

        def quoting(title, line, severity="low", file="a.py"):
            f = real(title, line, severity, file)
            return dict(f, problem="uses `base = req.origin`") if title == "division by zero in f" else f
        with mock.patch.object(self, "_f", quoting):
            r, calls = self._run([], repo_files=files, sites_hold=["b.py:2"])
        f = next(f for f in r["findings"] if f["line"] == 1)
        self.assertEqual((f["also_at"], f["expr_sites"]), (["b.py:2"], ["b.py:2"]))
        self.assertTrue(any("also claimed at: b.py:2." in c["prompt"] for c in calls
                            if c["kind"] in ("verify", "verify_cheap")))
        swept = dict(self._f("swept: internal origin", 1), problem="`base = req.origin` again")
        r, calls = self._run([], repo_files=files, sweep_out=[swept], sites_hold=["b.py:2"],
                             budget=5.0)
        nit = next((n for n in r.get("nits") or [] if n["title"].startswith("swept")), None)
        self.assertIsNotNone(nit, [c["kind"] for c in calls])
        self.assertEqual(nit.get("expr_sites"), ["b.py:2"])

    def test_first_changed_lines(self):
        from crucible import diff as D
        raw = ("diff --git a/p.json b/p.json\n--- a/p.json\n+++ b/p.json\n@@ -12,4 +12,5 @@\n a\n b\n+c\n d\n e\n"
               "diff --git a/q.toml b/q.toml\n--- a/q.toml\n+++ b/q.toml\n@@ -3,4 +3,3 @@\n a\n b\n-c\n d\n"
               "diff --git a/r.txt b/r.txt\ndeleted file mode 100644\n--- a/r.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n")
        self.assertEqual(V.first_changed_lines(D.parse(raw)), {"p.json": 14, "q.toml": 5})

    def test_manifest_sites(self):
        """ReviewBench runs 5 and 6: a lockfile/manifest mismatch at the lockfile, the high issue in the manifest."""
        first = {"server/package.json": 17, "server/package-lock.json": 13, "Cargo.toml": 4}
        f = {"file": "server/package-lock.json", "line": 13, "title": "Lockfile lists bcryptjs",
             "problem": "server/package.json doesn't declare them"}
        out = V.manifest_sites(f, first)
        self.assertEqual((out["also_at"], out["manifest_site"]), (["server/package.json:17"], "server/package.json:17"))
        self.assertNotIn("also_at", f)
        self.assertEqual(V.manifest_sites(dict(f, problem="", fix="add them to package.json"), first)["also_at"],
                         ["server/package.json:17"])
        self.assertEqual(V.manifest_sites({"file": "Cargo.lock", "line": 1, "title": "Cargo.toml pins 1.2"},
                                          first)["also_at"], ["Cargo.toml:4"])
        for g in (dict(f, problem="the integrity hash is stale"),               # doesn't name the manifest
                  dict(f, file="package-lock.json"),                            # root lockfile: manifest not changed
                  dict(f, file="server/package.json"),                          # not a lockfile
                  dict(f, also_at=["server/package.json:3"]),                   # already names it
                  dict(f, also_at=[f"a.py:{i}" for i in range(V.MAX_SITES)])):  # no room
            self.assertIs(V.manifest_sites(g, first), g)
        # "Gemfile" inside "Gemfile.lock" is the lockfile naming itself; only the manifest on its own counts
        gem = {"file": "Gemfile.lock", "line": 3, "title": "Gemfile.lock pins nokogiri 1.13", "problem": ""}
        self.assertIs(V.manifest_sites(gem, {"Gemfile": 2}), gem)
        self.assertEqual(V.manifest_sites(dict(gem, problem="the Gemfile doesn't list it"), {"Gemfile": 2})["also_at"],
                         ["Gemfile:2"])
        self.assertEqual(V.manifest_sites(dict(f, problem="`server/package.json` lacks them"), first)["also_at"],
                         ["server/package.json:17"])
        self.assertEqual(V.manifest_sites(dict(f, also_at=["x.js:2"]), first)["also_at"],
                         ["x.js:2", "server/package.json:17"])

    def test_manifest_sites_end_to_end(self):
        lock = '{\n  "packages": {\n    "": {\n      "dependencies": {\n        "a": "1"\n      }\n    }\n  }\n}\n'
        files = ({"s/package.json": '{\n  "dependencies": {\n    "a": "1"\n  }\n}\n', "s/package-lock.json": lock},
                 {"s/package.json": '{\n  "dependencies": {\n    "a": "1",\n    "b": "2"\n  }\n}\n',
                  "s/package-lock.json": lock.replace('"a": "1"', '"a": "1",\n        "c": "3"')})
        nit = dict(self._f("lockfile lists c", 6, file="s/package-lock.json"),
                   problem="s/package.json doesn't declare c")
        r, calls = self._run([nit], repo_files=files, sites_hold=["s/package.json:3"])
        v = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIn("The same flaw is also claimed at: s/package.json:3.", v["prompt"])
        self.assertEqual((r["nits"][0]["also_at"], r["nits"][0]["manifest_site"]),
                         (["s/package.json:3"], "s/package.json:3"))
        r, _ = self._run([nit], repo_files=files, sites_hold=[])
        self.assertNotIn("also_at", r["nits"][0])                    # not held: not reported, still countable
        self.assertEqual(r["nits"][0]["manifest_site"], "s/package.json:3")
        _, calls = self._run([nit], repo_files=files, nits=None)
        self.assertTrue(all("also claimed" not in c["prompt"] for c in calls))

    def test_name_sites(self):
        """ReviewBench runs 4 and 6 (apilix): the flaw kept at the store's save effect, which names the action whose
        reducer case the change adds there; the high issues sit at the components that dispatch it."""
        text = {"src/store.tsx": [(444, "    case 'SWITCH_WORKSPACE': {"), (668, "    return () => clearTimeout(t);")],
                "src/Switcher.tsx": [(40, "import { useApp } from '../store';"),
                                     (47, "    dispatch({ type: 'SWITCH_WORKSPACE', payload: { workspace, data } });")],
                "src/Manager.tsx": [(68, "    dispatch({ type: 'SWITCH_WORKSPACE', payload });")],
                "src/types.ts": [(442, "  | { type: 'SWITCH_WORKSPACE'; payload: Payload }")],       # declares it
                "WORKSPACES.md": [(9, "`SWITCH_WORKSPACE('x')` swaps the data")]}                     # a doc
        f = {"file": "src/store.tsx", "line": 668, "title": "Edits just before a switch are lost",
             "problem": "the cleanup cancels the pending save when SWITCH_WORKSPACE replaces the data"}
        out = V.name_sites(f, text)
        self.assertEqual((out["also_at"], out["name_sites"]), (["src/Manager.tsx:68", "src/Switcher.tsx:47"],) * 2)
        self.assertNotIn("also_at", f)
        self.assertEqual(V.name_sites(dict(f, problem="calls `syncNow` then `syncNow(1)`"),
                                      dict(text, **{"src/store.tsx": [(5, "function syncNow() {")],
                                                    "src/a.ts": [(3, "  await syncNow(1);")]}))["also_at"], ["src/a.ts:3"])
        self.assertEqual(V.name_sites(dict(f, also_at=["src/Manager.tsx:70"]), text)["also_at"],
                         ["src/Manager.tsx:70", "src/Switcher.tsx:47"])          # a file it already names: skipped
        many = dict(text, **{f"src/c{i}.tsx": [(1, "dispatch({ type: 'SWITCH_WORKSPACE' })")] for i in range(2)})
        for g, t in ((dict(f, problem="SWITCH_WORKSPACE, CREATE_WORKSPACE, DUPLICATE_WORKSPACE, HYDRATE_WORKSPACE"), text),
                     (dict(f, problem="the pending save is cancelled"), text),           # names nothing
                     (dict(f, problem="the `workspace` is replaced"), text),            # a plain word, not a name
                     (dict(f, file="src/other.tsx"), text),                             # own file doesn't add the name
                     (dict(f, problem="the `clearTimeout` in the `useEffect` cleanup cancels it"),   # only called there
                      dict(text, **{"src/store.tsx": [(668, "  useEffect(() => { return () => clearTimeout(t); })")],
                                    "src/a.tsx": [(3, "  useEffect(() => clearTimeout(h));")]})),
                     (f, many),                                                         # in 5 other files: too common
                     (dict(f, also_at=[f"a.py:{i}" for i in range(V.MAX_SITES)]), text)):  # no room
            self.assertIs(V.name_sites(g, t), g)

    def test_name_sites_call_lines(self):
        """A call site is judged on the name, not the line's first word (self-review round 1)."""
        for line in ("    dispatch({ type: 'SWITCH_WORKSPACE', payload })", "      type: 'SWITCH_WORKSPACE',",
                     "  const r = await SWITCH_WORKSPACE(1);", "return run(\"SWITCH_WORKSPACE\")"):
            self.assertTrue(V._calls("SWITCH_WORKSPACE", line), line)
        for line in ("  if (SWITCH_WORKSPACE(x)) {", "  if SWITCH_WORKSPACE(x) {",     # calls that open a block
                     "    with SWITCH_WORKSPACE(x) as f:", "  SWITCH_WORKSPACE(x).then(function () {",
                     "  } catch SWITCH_WORKSPACE(e) {"):
            self.assertTrue(V._calls("SWITCH_WORKSPACE", line), line)
        for line in ("  | { type: 'SWITCH_WORKSPACE'; payload }", "    case 'SWITCH_WORKSPACE': {",
                     "export async function SWITCH_WORKSPACE(x) {", "    public function SWITCH_WORKSPACE(): void",
                     "const SWITCH_WORKSPACE = (x) => 1", "import { SWITCH_WORKSPACE } from './a';",
                     "  return SWITCH_WORKSPACE;",                                    # named, but not called
                     "  public void SWITCH_WORKSPACE(int x) {", "  async SWITCH_WORKSPACE(x: number) {",  # methods
                     "func (s *Store) SWITCH_WORKSPACE(x int) {", "  private SWITCH_WORKSPACE(): Promise<void> {",
                     "SWITCH_WORKSPACE = 'switch'", "  SWITCH_WORKSPACE: (s, a) => ({ ...s }),",   # constants, keys
                     "\tSWITCH_WORKSPACE Action = iota", "  SWITCH_WORKSPACE = 'SWITCH_WORKSPACE',",
                     "  static readonly SWITCH_WORKSPACE = 'sw';"):
            self.assertFalse(V._calls("SWITCH_WORKSPACE", line), line)
        # what counts as the item's own file defining the name (self-review round 4: constants, enum members, keys)
        for line in ("SWITCH_WORKSPACE = 'switch'", "  SWITCH_WORKSPACE: (s, a) => ({ ...s }),", "    case 'SWITCH_WORKSPACE': {",
                     "\tSWITCH_WORKSPACE Action = iota", "  SWITCH_WORKSPACE = 'SWITCH_WORKSPACE',", "SWITCH_WORKSPACE: str = 'x'"):
            self.assertTrue(V._defines("SWITCH_WORKSPACE", line), line)
        for line in ("  dispatch({ type: 'SWITCH_WORKSPACE' })", "  if SWITCH_WORKSPACE == x:", "  clearTimeout(t);"):
            self.assertFalse(V._defines("SWITCH_WORKSPACE", line), line)

    def test_name_sites_end_to_end_only_with_nits_and_only_when_held(self):
        files = ({"store.js": "a = 1\n", "ui.js": "b = 1\n"},
                 {"store.js": "a = 1\nfunction FLUSH_SAVE() {}\n" + "".join(f"y{i} = {i}\n" for i in range(30)),
                  "ui.js": "b = 1\nc = 2\nrun('FLUSH_SAVE')\n"})
        nit = dict(self._f("pending save lost", 2, file="store.js"), problem="nothing calls FLUSH_SAVE before a switch")
        r, calls = self._run([nit], repo_files=files, sites_hold=["ui.js:3"])
        v = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIn("The same flaw is also claimed at: ui.js:3.", v["prompt"])
        self.assertEqual((r["nits"][0]["also_at"], r["nits"][0]["name_sites"]), (["ui.js:3"], ["ui.js:3"]))
        r, _ = self._run([nit], repo_files=files, sites_hold=[])
        self.assertNotIn("also_at", r["nits"][0])                    # swept, not held: not reported
        self.assertEqual(r["nits"][0]["name_sites"], ["ui.js:3"])    # but countable
        _, calls = self._run([nit], repo_files=files, nits=None)
        self.assertTrue(all("also claimed" not in c["prompt"] for c in calls))

    def test_no_also_at_leaves_verifier_prompts_and_schemas_as_before(self):
        r, calls = self._run([self._f("a nit", 2)])
        v = next(c for c in calls if c["kind"] == "verify_nits")
        self.assertIs(v["schema"], V.NIT_VERDICTS_SCHEMA)
        self.assertNotIn("also claimed", v["prompt"])
        fv = [c for c in calls if c["kind"] in ("verify", "verify_cheap")]
        self.assertTrue(fv and all(c["schema"] is V.VERIFY_SCHEMA for c in fv))
        self.assertTrue(all("also claimed" not in c["prompt"] for c in fv))

    def test_security_hardening_goes_to_nits(self):
        r, calls = self._run([self._f("a nit", 2)])
        prompt = next(c["prompt"] for c in calls if c["kind"] == "review")
        self.assertIn("Security hardening gaps that miss the findings' bar", prompt)
        self.assertIn('"also_at" as "path:line"', prompt)
        _, calls = self._run([self._f("a nit", 2)], nits=None)
        self.assertNotIn("hardening", calls[0]["prompt"])           # the findings' bar and the base prompt stay

    def test_reliability_goes_to_nits(self):
        r, calls = self._run([self._f("a nit", 2)])
        prompt = next(c["prompt"] for c in calls if c["kind"] == "review")
        self.assertIn("Reliability gaps, the same way", prompt)
        for shape in ("a failure the code hides", "a resource with no end", "its setup doesn't provide",
                      "can run twice"):
            self.assertIn(shape, prompt)
        _, calls = self._run([self._f("a nit", 2)], nits=None)
        self.assertNotIn("Reliability gaps", calls[0]["prompt"])    # the no-nits prompt is unchanged

    def test_content_files_go_to_nits(self):
        _, calls = self._run([self._f("a nit", 2)])
        prompt = next(c["prompt"] for c in calls if c["kind"] == "review")
        self.assertIn("Files that another program or an AI agent reads are code too", prompt)
        for shape in ("opened one way and closed another", "wrong for where the", "doesn't match the code it documents",
                      "breaks a trigger"):
            self.assertIn(shape, prompt)
        _, calls = self._run([self._f("a nit", 2)], nits=None)
        self.assertNotIn("Files that another program", calls[0]["prompt"])

    def test_maintainability_goes_to_nits(self):
        r, calls = self._run([self._f("a nit", 2)], verdicts={0: (True, "high")})
        prompt = next(c["prompt"] for c in calls if c["kind"] == "review")
        self.assertIn("Maintainability, when it is concrete and checkable", prompt)
        self.assertIn("name the existing one's file and line", prompt)
        nit_prompt = next(c["prompt"] for c in calls if c["kind"] == "verify_nits")
        self.assertIn("needs a search of the checkout for its uses", nit_prompt)
        _, calls = self._run([self._f("a nit", 2)], nits=None)
        self.assertNotIn("Maintainability, when", calls[0]["prompt"])   # off without --nits

    def test_env_turns_it_on(self):
        r, _ = self._run([self._f("a nit", 2)], nits=None, env={"CRUCIBLE_NITS": "1"})
        self.assertEqual([f["title"] for f in r["nits"]], ["a nit"])

    def test_verified_nits_kept_apart_and_never_in_the_verdict(self):
        nits = [self._f("missing docstring on new public f", 2), self._f("magic number 30", 5, "medium"),
                self._f("comment contradicts loop bound", 8), self._f("speculative concern", 11)]
        r, calls = self._run(nits, verdicts={2: (True, "low"), 3: (False, "high")}, env={"CRUCIBLE_NITS_DROP": "any"})
        self.assertEqual(sorted(f["title"] for f in r["nits"]), ["magic number 30", "missing docstring on new public f"])
        self.assertEqual({f["verification"]["status"] for f in r["nits"]}, {"verified"})
        self.assertEqual(len(r["nits_dropped"]), 2)              # a low-confidence keep is not a keep
        self.assertTrue(all(f["id"].startswith("NIT-") for f in r["nits"]))
        self.assertEqual([f["title"] for f in r["findings"]], ["division by zero in f"])
        _, blocking, unanswered = V.verdict(r, {})
        self.assertEqual([f["title"] for f in unanswered], ["division by zero in f"])   # nits are never "unanswered"
        self.assertEqual(V.verdict(r, {r["findings"][0]["id"]: {"disposition": "fixed", "note": "n"}})[0], "GREEN")
        nit_calls = [c for c in calls if c["kind"] == "verify_nits"]
        self.assertEqual(len(nit_calls), 1)                      # one batch, on the mid model
        self.assertEqual(nit_calls[0]["model"], U.MODELS["sonnet"])
        self.assertIn("## Nits (non-blocking", V.report(r, {}))
        self.assertGreater(r["cost_nits_usd"], 0)

    def test_only_a_sure_refutation_drops_a_nit_by_default(self):
        """ReviewBench run 4: nits refuted at medium confidence held 15 missed golden issues and 2 false ones."""
        nits = [self._f("a", 2), self._f("b", 5), self._f("c", 8), self._f("d", 11)]
        verdicts = {0: (True, "high"), 1: (False, "medium"), 2: (True, "low"), 3: (False, "high")}
        r, _ = self._run(nits, verdicts=verdicts)
        st = {f["title"]: f["verification"]["status"] for f in r["nits"]}
        self.assertEqual(st, {"a": "verified", "b": "disputed", "c": "disputed"})
        self.assertEqual([f["title"] for f in r["nits_dropped"]], ["d"])
        self.assertTrue(all(f["severity"] == "low" for f in r["nits"] if f["title"] in ("b", "c")))
        self.assertIn("(disputed", V.report(r, {}))
        r, _ = self._run(nits, verdicts=verdicts, env={"CRUCIBLE_NITS_DROP": "any"})
        self.assertEqual([f["title"] for f in r["nits"]], ["a"])
        self.assertTrue(V.nits_drop_any(lens=True))
        with unittest.mock.patch.dict(os.environ, {"CRUCIBLE_NITS_DROP": "sure"}):
            self.assertFalse(V.nits_drop_any(lens=True))

    def test_disputed_nits_stay_out_of_lens_json(self):
        rec = {"findings": [], "nits": [
            dict(self._f("sure", 2), id="NIT-1", verification={"status": "verified"}),
            dict(self._f("doubted", 5), id="NIT-2", verification={"status": "disputed"})]}
        out = V.lens_findings(rec, make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n" + "y = 1\n" * 10}), nits=True)
        rows = out["findings"] if isinstance(out, dict) else out
        self.assertEqual([r.get("title") for r in rows], ["sure"])

    def test_nit_repeating_a_finding_or_another_nit_is_left_out(self):
        r, calls = self._run([self._f("division by zero in f", 1), self._f("magic number 30", 5),
                              self._f("magic number 30", 5)])
        self.assertEqual([f["title"] for f in r["nits"]], ["magic number 30"])
        self.assertEqual(calls[-1]["prompt"].count("Falsification test:"), 1)

    TEN = ["unclosed file handle", "docstring says seconds", "README flag renamed", "retry loop never sleeps",
           "empty list crashes max", "error swallowed silently", "timeout default changed", "unused import added",
           "lock held across await", "log leaks token"]

    def test_nits_are_batched(self):
        r, calls = self._run([self._f(w, i + 2) for i, w in enumerate(self.TEN)])
        self.assertEqual(len(r["nits"]), 10)
        self.assertEqual(sum(c["kind"] == "verify_nits" for c in calls), 1)
        with unittest.mock.patch.object(V, "NIT_BATCH", 4):
            r, calls = self._run([self._f(w, i + 2) for i, w in enumerate(self.TEN[:9])])
        self.assertEqual(sum(c["kind"] == "verify_nits" for c in calls), 3)
        self.assertEqual([c["prompt"].count("Falsification test:") for c in calls if c["kind"] == "verify_nits"], [4, 4, 1])
        self.assertEqual(len(r["nits"]), 9)

    def test_failed_or_missing_verdict_drops_the_nit(self):
        r, _ = self._run([self._f("a nit", 2), self._f("another unrelated thing", 9)], fail_batch=True)
        self.assertEqual(r["nits"], [])
        self.assertEqual({f["verification"]["status"] for f in r["nits_dropped"]}, {"unverified"})
        self.assertEqual(len(r["findings"]), 1)                  # the findings don't depend on the nit tier
        r, _ = self._run([self._f("a nit", 2), self._f("another unrelated thing", 9)], verdicts={1: None})
        self.assertEqual([f["title"] for f in r["nits"]], ["a nit"])

    def test_medium_confidence_keep_is_kept_unless_the_floor_is_raised(self):
        nits = [self._f("missing docstring on new public f", 2), self._f("doc comment mentions old behaviour", 5)]
        r, _ = self._run(nits, verdicts={1: (True, "medium")})
        self.assertEqual(len(r["nits"]), 2)
        r, _ = self._run(nits, verdicts={1: (True, "medium")},
                         env={"CRUCIBLE_NITS_MIN_CONFIDENCE": "high", "CRUCIBLE_NITS_DROP": "any"})
        self.assertEqual([f["title"] for f in r["nits"]], ["missing docstring on new public f"])
        self.assertEqual(r["nits_dropped"][0]["verification"]["confidence"], "medium")

    def test_nit_cap_stops_spending(self):
        r, calls = self._run([self._f("a nit", 2)], env={"CRUCIBLE_NITS_MAX_USD": "0"})
        self.assertNotIn("verify_nits", [c["kind"] for c in calls])
        self.assertEqual(r["nits"], []); self.assertEqual(r["cost_nits_usd"], 0)

    def test_capped_review_still_verifies_its_nits(self):
        """ReviewBench run 2: PRs 1 and 13 spent their $5 on findings and dropped every nit unverified."""
        nits = [self._f("missing docstring on new public f", 2), self._f("magic number 30", 5)]
        from unittest import mock
        seen = []
        real = V.Budget

        def spy(limit):
            b = real(limit); seen.append(b); return b
        with mock.patch.object(V, "Budget", spy):
            # 8 findings at $0.15 each would spend $1.20 of a $1.30 budget after the $0.10 review pass
            r, calls = self._run(nits, budget=1.3, findings=8, verify_cost=0.15)
        b = seen[0]
        self.assertEqual(sorted(f["title"] for f in r["nits"]), ["magic number 30", "missing docstring on new public f"])
        self.assertEqual(r["nits_reserve_usd"], 0.195)           # 15% of $1.30, under one batch's estimate and the cap
        self.assertIn("verify_nits", [c["kind"] for c in calls])
        unv = [f for f in r["findings"] if f["verification"]["status"] == "unverified"]
        self.assertTrue(unv)                                     # the hold cut finding verification, fail closed
        self.assertEqual({f["verification"]["reason"] for f in unv}, {V.HELD_REASON})
        self.assertEqual({f["verification"]["attempts"] for f in unv}, {0})   # held, not tried: a re-run retries it
        self.assertTrue(all(V.verify_retryable(f) for f in unv))
        self.assertEqual({f["severity"] for f in unv}, {"medium"})
        self.assertEqual(len(r["findings"]), 8)                  # nothing dropped for want of budget
        imp = next(f for f in r["findings"] if f["title"] == "division by zero in f")
        self.assertEqual(imp["verification"]["status"], "verified")   # blocking severity: verified first
        self.assertLessEqual(b.spent, 1.3 + 1e-9)

    def test_a_slow_blocking_finding_still_claims_the_budget_first(self):
        """DRG-124: the sort only queued it first; when its region read was slow the 7 mediums spent the budget."""
        from unittest import mock
        real = V.region

        def slow(repo, sha, file, line, *a, **kw):
            if line == 1:
                time.sleep(0.3)
            return real(repo, sha, file, line, *a, **kw)
        with mock.patch.object(V, "region", slow):
            r, _ = self._run([self._f("a nit", 2)], budget=1.3, findings=8, verify_cost=0.15)
        imp = next(f for f in r["findings"] if f["title"] == "division by zero in f")
        self.assertEqual(imp["verification"]["status"], "verified")
        self.assertEqual({f["severity"] for f in r["findings"] if f["verification"]["status"] == "unverified"}, {"medium"})

    def test_a_blocking_finding_escalating_late_still_reaches_the_strong_tier(self):
        """DRG-124, the shape users hit: the cheap tier answers fast, the step to the strong tier is slow."""
        import threading
        from unittest import mock
        real_prompt, real_esc, mine = V.verify_prompt, V.needs_escalation, {}

        def prompt(f, *a, **kw):
            if f["line"] == 1:
                mine["t"] = threading.get_ident()
            elif mine.get("t") == threading.get_ident():  # the pool reuses the thread for a later medium
                del mine["t"]
            return real_prompt(f, *a, **kw)

        def esc(v):
            if mine.get("t") == threading.get_ident():
                time.sleep(0.3)
            return real_esc(v)
        with mock.patch.object(V, "verify_prompt", prompt), mock.patch.object(V, "needs_escalation", esc):
            r, _ = self._run([self._f("a nit", 2)], budget=1.3, findings=8, verify_cost=0.15)
        imp = next(f for f in r["findings"] if f["title"] == "division by zero in f")
        self.assertEqual(imp["verification"]["status"], "verified")
        self.assertEqual(len(imp["verification"]["tiers"]), 2)               # cheap, then strong
        self.assertEqual({f["severity"] for f in r["findings"] if f["verification"]["status"] == "unverified"}, {"medium"})

    def test_only_non_blocking_findings_are_held(self):
        # the review pass leaves $0.02 of $0.30, under the $0.045 hold: the medium finding is held (kept, unverified),
        # the important one is verified anyway, and the nit still gets verified
        r, calls = self._run([self._f("a nit", 2)], budget=0.3, findings=2, review_cost=0.28)
        status = {f["title"]: f["verification"]["status"] for f in r["findings"]}
        self.assertEqual(status, {"division by zero in f": "verified", "unclosed socket in g": "unverified"})
        self.assertEqual([f["verification"].get("reason") for f in r["findings"]], [None, V.HELD_REASON])
        self.assertEqual([f["title"] for f in r["nits"]], ["a nit"])

    def test_pickrate_big_change_small_budget_verifies_every_blocking_finding(self):
        """R6 (Pickrate): 8 important findings shipped unverified, "held for nit verification", though the budget
        covered them. The reserve only holds back non-blocking work."""
        # $1.30: the review pass spends $1.00, $0.195 is the nit reserve. 8 blocking findings, two tiers each at
        # $0.015, fit the $0.30 left but not the $0.105 above the reserve
        r, calls = self._run([self._f("a nit", 2)], budget=1.3, findings=8, blocking=8, review_cost=1.0,
                             verify_cost=0.015)
        self.assertEqual({f["severity"] for f in r["findings"]}, {"important"})
        self.assertEqual([f["title"] for f in r["findings"] if f["verification"]["status"] != "verified"], [])
        self.assertNotIn(V.HELD_REASON, [f["verification"].get("reason") for f in r["findings"]])
        self.assertEqual([f["title"] for f in r["nits"]], ["a nit"])    # $0.06 left still covers the nit batch

    def test_review_passes_stop_at_the_nit_reserve(self):
        """ReviewBench run 2, PR 1: 24 review passes spent $4.91 of $5 before any verification, so 0 nits."""
        # $1 budget, $0.15 held for nits from the start; each pass costs $0.30. Passes 1-3 run (pass 3 starts with
        # $0.25 above the hold), and passes 4-5 find nothing above it
        r, calls = self._run([self._f("a nit", 2)], budget=1.0, review_cost=0.30, passes=5)
        st = [c["status"] for c in r["coverage"]["chunks"]]
        self.assertEqual(st, ["reviewed"] * 3 + ["failed"] * 2)
        self.assertEqual({c["reason"] for c in r["coverage"]["chunks"][3:]}, {V.HELD_PASS_REASON})
        self.assertIn("bigger --budget", r["summary"])
        self.assertIn("verify_nits", [c["kind"] for c in calls])
        self.assertEqual([f["title"] for f in r["nits"]], ["a nit"])
        fc = r["budget_forecast"]                     # said before any pass ran, not only in the summary afterwards
        self.assertEqual((fc["passes"], fc["limit_usd"], fc["hold_usd"]), (5, 1.0, 0.15))
        # the same review without --nits holds nothing back: every pass runs
        r, _ = self._run([], nits=None, budget=1.0, review_cost=0.30, passes=5)
        self.assertEqual([c["status"] for c in r["coverage"]["chunks"]].count("reviewed"), 4)

    def test_budget_forecast_leaves_out_cached_passes(self):
        """review166: a --force re-run whose passes all hit the cache makes no review call, so it must not warn."""
        from unittest import mock
        real_fc, real_get, seen = V.budget_forecast, V.cache_get, []

        def fc(n, *a, **kw):
            seen.append(n)
            return real_fc(n, *a, **kw)
        # every pass looks cached when the forecast counts; the passes themselves then miss as usual
        with mock.patch.object(V, "budget_forecast", fc), \
                mock.patch.object(V, "cache_get", lambda k: {} if not seen else real_get(k)):
            r, _ = self._run([self._f("a nit", 2)], budget=1.0, review_cost=0.30, passes=5)
        self.assertEqual(seen, [0])
        self.assertNotIn("budget_forecast", r)
        r, _ = self._run([self._f("a nit", 2)], budget=1.0, review_cost=0.30, passes=5, env={"CRUCIBLE_PASS_USD_EST": ""})
        self.assertEqual(r["budget_forecast"]["passes"], 5)       # the same review uncached does warn

    def test_budget_forecast_before_the_passes(self):
        """The 11-18 Pickrate review (86 files, --budget 6) learned only at the end that 14 files went unreviewed."""
        from unittest import mock
        with mock.patch.dict(os.environ, {"CRUCIBLE_PASS_USD_EST": ""}):
            # R8 mississippi's shape: 24 passes, --budget 5 with --nits, $0.75 held; 6 passes ran
            fc = V.budget_forecast(24, "claude-opus-5-5", 5.0, 0.75, nits=True)
            self.assertEqual((fc["passes_usd"], fc["covers"], fc["rate_from"]), (14.4, 7, "p75 opus pass with --nits"))
            self.assertEqual(fc["suggest_budget"], 15.5)          # 14.40 + 0.75 held, up to the next $0.50
            line = V.forecast_line(fc)
            self.assertIn("24 review passes at about $0.60 each", line)
            self.assertIn("less $0.75 held for nits: expect about 7 to run", line)
            self.assertIn("--budget 15.5 would cover", line)
            self.assertEqual(V.budget_forecast(24, "claude-opus-5-5", 5.0)["rate_from"], "p75 opus pass")
            # a small budget's hold grows with the suggestion: at $5.00 the hold is $0.75 and 16 x $0.30 = $4.80
            # doesn't fit in the $4.25 left (review166), so the suggestion steps up to where it does
            fc = V.budget_forecast(16, "claude-sonnet-5-5", 1.0, V.nits_reserve_usd(1.0), nits=True)
            self.assertEqual(fc["suggest_budget"], 6.0)         # at $5.50 the $0.75 hold leaves $4.75
            self.assertGreaterEqual(6.0 - V.nits_reserve_usd(6.0), fc["passes_usd"])
            for n, lim in ((5, 1.0), (7, 2.0), (12, 3.0), (30, 6.0)):     # the suggestion always covers, with nits
                fc = V.budget_forecast(n, "claude-opus-5-5", lim, V.nits_reserve_usd(lim), nits=True)
                self.assertGreaterEqual(fc["suggest_budget"] - V.nits_reserve_usd(fc["suggest_budget"]), fc["passes_usd"])
            self.assertEqual(V.budget_forecast(5, "claude-opus-5-5", 1.0)["suggest_budget"], 3.0)   # no hold: 5 x $0.54
            self.assertIsNone(V.budget_forecast(24, "claude-opus-5-5", None))      # no limit: nothing to say
            self.assertIsNone(V.budget_forecast(1, "claude-opus-5-5", 0.1))        # one pass always runs
            self.assertIsNone(V.budget_forecast(5, "claude-sonnet-5-5", 1.2))      # 5 x $0.22 fits
            self.assertEqual(V.budget_forecast(5, "claude-sonnet-5-5", 0.7)["covers"], 3)
            self.assertEqual(V.budget_forecast(5, "claude-opus-5-5", 0.1)["covers"], 1)   # at least the first pass
            self.assertEqual(V.budget_forecast(9, "claude-opus-5-5", 4.8)["covers"], 8)   # never all of them
            self.assertEqual(V.budget_forecast(9, "claude-fable-5-2", 3.0)["rate_from"],
                             "p75 opus pass, no rate for this model")
        with mock.patch.dict(os.environ, {"CRUCIBLE_PASS_USD_EST": "0.05"}):
            self.assertIsNone(V.budget_forecast(24, "claude-opus-5-5", 5.0, 0.75))
        with mock.patch.dict(os.environ, {"CRUCIBLE_PASS_USD_EST": "x"}):     # unparsable: the measured rate
            self.assertEqual(V.budget_forecast(24, "claude-opus-5-5", 5.0)["rate_usd"], 0.54)

    def test_a_call_that_ran_and_failed_keeps_its_reason_at_the_hold_edge(self):
        # $1 budget, $0.15 held: two calls run, spend $0.45 each and time out. That leaves $0.10, past the hold line
        # but not the budget's end, and the medium finding's real failure must not be relabelled as held
        r, _ = self._run([self._f("a nit", 2)], budget=1.0, findings=2, verify_cost=0.45, verify_error="timed out")
        self.assertEqual([(f["verification"]["reason"], f["verification"]["attempts"]) for f in r["findings"]],
                         [("timed out", 1), ("timed out", 1)])

    def test_no_reserve_without_a_limit_or_nits(self):
        self.assertEqual(V.nits_reserve_usd(None, 30), 0.0)
        self.assertEqual(V.nits_reserve_usd(5.0, 0), 0.0)
        self.assertEqual(V.nits_reserve_usd(5.0, 13), 0.4)         # two batches
        self.assertEqual(V.nits_reserve_usd(5.0, 100), 0.75)       # the nit cap
        self.assertEqual(V.nits_reserve_usd(1.0, 100), 0.15)       # 15% of a small budget
        with unittest.mock.patch.dict(os.environ, {"CRUCIBLE_NITS_MAX_USD": "0"}):
            self.assertEqual(V.nits_reserve_usd(5.0, 10), 0.0)
        r, _ = self._run([self._f("a nit", 2)])
        self.assertNotIn("nits_reserve_usd", r)
        r, _ = self._run([self._f("a nit", 2)], nits=None, budget=1.0)
        self.assertNotIn("nits_reserve_usd", r)

    def test_parallel_passes_keep_chunk_order_and_the_budget(self):
        """Passes 2..n run in parallel: results land in chunk order though early passes finish last, every call gets a
        reserved slot of at least the floor, and the slots are all given back."""
        from unittest import mock
        repo = make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
        caps, shares = [], []
        real_share = V.ShareBudget

        class Share(real_share):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                shares.append(self)

        lock, inflight, peak = __import__("threading").Lock(), [0], [0]

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            n = int(re.search(r"# pass (\d+)", prompt).group(1))
            if kw.get("kind") != "review":
                return {"nits": []}, 0.0
            caps.append((n, budget.remaining() if budget is not None else None))
            with lock:
                inflight[0] += 1; peak[0] = max(peak[0], inflight[0])
            time.sleep(0.05 * (6 - n))              # pass 2 finishes last
            with lock:
                inflight[0] -= 1
            if budget is not None:
                budget.add(0.40)
            return {"summary": f"s{n}", "findings": [self._f(f"bug in pass {n}", n, "medium")], "nits": []}, 0.40
        real_chunk = V.diff_mod.chunk

        def chunk(files, *a, **kw):
            chunks, unc = real_chunk(files, *a, **kw)
            return [dict(chunks[0], files=[f"p{i}.py"], text=chunks[0]["text"] + f"\n# pass {i}")
                    for i in range(1, 6)], unc
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake), \
                mock.patch.object(V.diff_mod, "chunk", chunk), mock.patch.object(V, "ShareBudget", Share), \
                mock.patch.object(V, "verify_tiered", lambda f, *a, **kw: ({"keep": True, "severity": f["severity"],
                    "method": "read", "actions": "", "evidence": "e", "confidence": "high"}, [])), \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c"), "CRUCIBLE_PASS_JOBS": "3"}):
            d = V.run_review(repo, "main", budget_usd=6.0, offline=True, skip_checks=True, log=lambda *_: None, nits=True)
            r = U.read_json(os.path.join(d, "review.json"))
        self.assertEqual([c["files"] for c in r["coverage"]["chunks"]], [[f"p{i}.py"] for i in range(1, 6)])
        self.assertEqual([c["status"] for c in r["coverage"]["chunks"]], ["reviewed"] * 5)
        self.assertEqual(len(shares), 1)
        self.assertEqual((shares[0].active, round(shares[0].out, 9)), (0, 0))
        later = [c for n, c in caps if n > 1]
        self.assertEqual(len(later), 4)
        self.assertTrue(all(c >= V.PASS_SLOT_FLOOR_USD for c in later), caps)
        self.assertGreater(peak[0], 1)                             # the passes really overlapped

    def test_share_budget(self):
        """Slots reserve their cap: the caps in flight never add up to more than what is left (crucible review of
        8ba7507: a cap read as remaining/n let a 4th call start with caps of 0.889 out against 0.667 left)."""
        parent = U.Budget(1.0)
        share = V.ShareBudget(parent, 3)
        with unittest.mock.patch.object(V, "PASS_SLOT_FLOOR_USD", 0.0):
            self._share_budget_slots(parent, share)
        with unittest.mock.patch.dict(os.environ, {"CRUCIBLE_PASS_JOBS": "x"}):
            self.assertEqual(V.pass_jobs(), 3)
        with unittest.mock.patch.dict(os.environ, {"CRUCIBLE_PASS_JOBS": "3"}):
            self.assertEqual([V.pass_jobs(x) for x in (None, 5.0, 2.5, 0.4)], [3, 3, 2, 1])

    def _share_budget_slots(self, parent, share):
        a, b, c = share.slot(), share.slot(), share.slot()
        self.assertAlmostEqual(sum(x.remaining() for x in (a, b, c)), 1.0)
        a.add(0.3); a.release()                      # the first call ends having spent 0.3 of its 0.333
        d = share.slot()
        out = sum(x.cap for x in (b, c, d))
        self.assertLessEqual(out, parent.remaining() + 1e-9)
        self.assertAlmostEqual(d.remaining(), parent.remaining() - b.cap - c.cap)
        for x in (b, c, d):
            x.release()
        self.assertEqual((share.active, round(share.out, 9)), (0, 0))
        self.assertIsNone(V.ShareBudget(U.Budget(None), 3).slot().remaining())
        # a slot never shows more than its cap, nor more than the budget has left; a second release is a no-op
        s = V.ShareBudget(U.Budget(1.0), 2).slot()
        s.add(0.4)
        self.assertAlmostEqual(s.remaining(), 0.1)
        s.release(); s.release()
        self.assertEqual(s.share.active, 0)
        # a slot never shows more than the budget has left, though its cap is larger
        parent2 = U.Budget(1.0)
        s2 = V.ShareBudget(parent2, 2).slot()                     # cap 0.5
        parent2.add(0.8)                                          # spent elsewhere (verification)
        self.assertAlmostEqual(s2.remaining(), 0.2)
        s2.release()
        # with calls=2 and n=3, two calls split all of it
        sh = V.ShareBudget(U.Budget(1.0), 3, calls=2)
        self.assertAlmostEqual(sh.slot().cap, 0.5)
        # a skipped call (a cache hit) leaves one fewer to share with
        sk = V.ShareBudget(U.Budget(1.0), 2, calls=3)
        sk.skip()
        sk.slot().release()
        self.assertAlmostEqual(sk.slot().cap, 1.0 - 0.0)            # 2 calls left minus 1 taken: alone
        # the last call to come takes all that is left, not 1/n of it
        tail = V.ShareBudget(U.Budget(1.7), 3, calls=1).slot()
        self.assertAlmostEqual(tail.cap, 1.7)

    def test_a_slot_under_the_floor_waits_for_a_release(self):
        import threading as th
        parent = U.Budget(3.0)
        share = V.ShareBudget(parent, 3)
        a, b, c = share.slot(), share.slot(), share.slot()          # $1 each
        a.add(0.9); a.release()
        got = []
        t = th.Thread(target=lambda: got.append(share.slot()), daemon=True)
        t.start(); t.join(0.2)
        self.assertEqual(got, [])                                   # (2.1 - 2.0) / 1 = 0.10 < $1: waits
        b.add(0.2); b.release()
        t.join(0.2)
        self.assertEqual(got, [])                                   # (1.9 - 1.0) / 2 = 0.45: still waits
        c.release()                                                 # nothing running: it takes its share
        t.join(2)
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0].cap, 1.9 / 3)
        got[0].release()

    def test_share_budget_under_threads_never_overspends(self):
        import concurrent.futures as cf, random
        for seed in range(20):
            rnd = random.Random(seed)
            parent = U.Budget(2.0)
            share = V.ShareBudget(parent, 3)

            def call(_):
                s = share.slot()
                try:
                    cap = s.remaining()
                    time.sleep(rnd.random() / 500)
                    s.add(min(cap, rnd.uniform(0.2, 0.9)))
                finally:
                    s.release()
            with unittest.mock.patch.object(V, "PASS_SLOT_FLOOR_USD", 0.0), cf.ThreadPoolExecutor(3) as ex:
                list(ex.map(call, range(8)))
            self.assertLessEqual(parent.spent, 2.0 + 1e-9)

    def test_held_budget(self):
        parent = U.Budget(1.0)
        held = V.HeldBudget(parent, 0.3)
        self.assertAlmostEqual(held.remaining(), 0.7)
        held.add(0.6)
        self.assertAlmostEqual(parent.spent, 0.6); self.assertAlmostEqual(held.remaining(), 0.1)
        held.add(0.15)
        self.assertTrue(held.exhausted()); self.assertFalse(parent.exhausted())
        self.assertIsNone(V.HeldBudget(U.Budget(None), 0.3).remaining())
        self.assertFalse(V.HeldBudget(U.Budget(None), 0.3).exhausted())

    def test_sub_budget(self):
        parent = U.Budget(1.0)
        sub = V.SubBudget(parent, 0.3)
        self.assertAlmostEqual(sub.remaining(), 0.3)
        sub.add(0.2)
        self.assertAlmostEqual(parent.spent, 0.2); self.assertAlmostEqual(sub.remaining(), 0.1)
        parent.add(0.75)
        self.assertAlmostEqual(sub.remaining(), 0.05)            # whichever runs out first
        sub.add(0.1)
        self.assertTrue(sub.exhausted())
        self.assertAlmostEqual(V.SubBudget(U.Budget(None), 0.5).remaining(), 0.5)

    def test_nit_sweep_runs_when_budget_remains_and_its_nits_are_verified(self):
        first = [self._f("magic number 30", 5)]
        swept = [self._f("magic number 30", 5), self._f("off by one in range end", 9), self._f("stale docstring", 2)]
        r, calls = self._run(first, budget=5.0, sweep_out=swept, sweep_cost=0.2)
        sw = [c for c in calls if c["kind"] == "nit_sweep"]
        self.assertEqual(len(sw), 1)
        self.assertEqual(sw[0]["model"], r["review_model"])
        self.assertIn("a.py:5 magic number 30", sw[0]["prompt"])      # told what was already raised
        self.assertIn("a.py:1 division by zero in f", sw[0]["prompt"])
        self.assertEqual(r["nit_sweep"], {"passes": 1, "of": 1, "failed": 0, "errors": [], "cost_usd": 0.2, "nits": 2})
        self.assertEqual(sorted(f["title"] for f in r["nits"]),
                         ["magic number 30", "off by one in range end", "stale docstring"])
        self.assertEqual(sorted(f["title"] for f in r["nits"] if f.get("sweep")), ["off by one in range end", "stale docstring"])
        self.assertTrue(all(f["verification"]["status"] == "verified" for f in r["nits"]))
        self.assertLess(calls.index(sw[0]), [c["kind"] for c in calls].index("verify_nits"))
        self.assertEqual([f["title"] for f in r["findings"]], ["division by zero in f"])
        self.assertIn("Nit sweep: second look at 1 of 1 pass(es), 2 new nit(s)", V.report(r, {}))

    def test_nit_sweep_skips(self):
        nits = [self._f("magic number 30", 5)]
        r, calls = self._run(nits, sweep_out=[self._f("x", 9)])        # auto: no --budget, no sweep
        self.assertNotIn("nit_sweep", [c["kind"] for c in calls])
        self.assertIn("no --budget", r["nit_sweep"]["skipped"])
        self.assertIn("Nit sweep skipped: no --budget", V.report(r, {}))
        r, calls = self._run(nits, sweep_out=[self._f("off by one", 9)], env={"CRUCIBLE_NITS_SWEEP": "1"})
        self.assertIn("nit_sweep", [c["kind"] for c in calls])
        self.assertIn("off by one", [f["title"] for f in r["nits"]])
        r, calls = self._run(nits, budget=5.0, env={"CRUCIBLE_NITS_SWEEP": "0"})
        self.assertNotIn("nit_sweep", [c["kind"] for c in calls]); self.assertIn("off", r["nit_sweep"]["skipped"])
        r, calls = self._run(nits, budget=1.0, review_cost=0.6)       # spent over half the budget already
        self.assertNotIn("nit_sweep", [c["kind"] for c in calls]); self.assertIn("over 50%", r["nit_sweep"]["skipped"])
        r, calls = self._run(nits, budget=0.5)                        # too little left after the nit reserve
        self.assertNotIn("nit_sweep", [c["kind"] for c in calls]); self.assertIn("under $0.30", r["nit_sweep"]["skipped"])
        r, calls = self._run([], nits=None, budget=5.0)               # without --nits: nothing, not even the key
        self.assertNotIn("nit_sweep", r); self.assertNotIn("nit_sweep", [c["kind"] for c in calls])

    def test_nit_sweep_stops_at_its_cap(self):
        # 4 passes, each sweep call $0.30: the $0.75 cap stops it after 3 (the third starts with $0.15 left)
        r, calls = self._run([self._f("magic number 30", 5)], budget=5.0, passes=4, sweep_cost=0.3)
        self.assertEqual(sum(c["kind"] == "nit_sweep" for c in calls), 3)
        self.assertEqual((r["nit_sweep"]["passes"], r["nit_sweep"]["of"]), (3, 4))
        self.assertAlmostEqual(r["nit_sweep"]["cost_usd"], 0.9)
        self.assertEqual(r["nit_sweep"]["nits"], 0)

    def test_nit_sweep_failed_pass_cached_pass_and_cost_booking(self):
        from unittest import mock
        r, calls = self._run([self._f("magic number 30", 5)], budget=5.0, passes=2, sweep_cost=0.2,
                             sweep_out=[self._f("off by one in range end", 9, "important")])
        self.assertEqual(r["nit_sweep"]["passes"], 2)
        self.assertEqual({f["severity"] for f in r["nits"] if f.get("sweep")}, {"low"})   # verifier's; proposed coerced
        self.assertEqual({f["proposed_severity"] for f in r["nits"] if f.get("sweep")}, {"medium"})
        self.assertAlmostEqual(r["cost_review_usd"], 0.2 + 0.4)  # two review passes ($0.10 each) + the sweep's $0.40
        # a sweep pass that fails is counted and skipped and the next pass still runs; a re-run takes the cache
        sw = V.SubBudget(U.Budget(5.0), 0.75)
        out = {"nits": [self._f("off by one", 9)]}
        chs = [{"files": ["a.py"], "text": "D1"}, {"files": ["a.py"], "text": "D2"}]
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}):
            seen = []

            def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
                seen.append(prompt)
                if len(seen) == 1:                             # pass 1 fails once
                    raise U.Failed("overloaded")
                return out, 0.1
            with mock.patch.object(V, "claude", fake):
                got, st = V.nit_sweep(chs, [], ".", "m", sw, "o__r", "a" * 40, "b" * 40, "", ["a.py"], ["", ""],
                                      log=lambda *_: None)
                self.assertEqual((st["passes"], st["failed"], len(got)), (1, 1, 1))
                self.assertEqual(st["errors"], ["overloaded"])   # eval tells a limit from a budget cut by it
                got, st = V.nit_sweep(chs, [], ".", "m", sw, "o__r", "a" * 40, "b" * 40, "", ["a.py"], ["", ""],
                                      log=lambda *_: None)
                self.assertEqual(len(seen), 3)                    # pass 2 came from the cache, pass 1 was retried
                self.assertEqual((st["passes"], st["failed"], st["errors"]), (2, 0, []))
                self.assertEqual([f["title"] for f in got], ["off by one", "off by one"])   # the cached pass's too
                self.assertTrue(all(f["sweep"] and f["source"] == "nit" for f in got))
                V.nit_sweep(chs, [], ".", "m", sw, "o__r", "a" * 40, "b" * 40, "", ["a.py"], ["", ""], fresh=True,
                            log=lambda *_: None)
                self.assertEqual(len(seen), 5)                    # --fresh bypasses the cache

    def test_bug_sweep_failed_pass_keeps_its_reason(self):
        from unittest import mock
        sw = V.SubBudget(U.Budget(5.0), 0.75)
        chs = [{"files": ["a.py"], "text": "D1"}, {"files": ["a.py"], "text": "D2"}]
        home = tempfile.mkdtemp(prefix="crucible-home-")
        limit = "model call failed (success): You've hit your 5-hour limit"

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            if "D1" in prompt:
                raise U.Failed(limit)
            return {"findings": [self._f("off by one", 9, "important")]}, 0.1
        with mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}), \
                mock.patch.object(V, "claude", fake):
            got, st = V.bug_sweep(chs, [], ".", "m", sw, "o__r", "a" * 40, "b" * 40, "", ["a.py"], ["", ""],
                                  log=lambda *_: None)
        self.assertEqual((st["passes"], st["failed"], st["errors"], len(got)), (1, 1, [limit], 1))

    def test_bug_sweep_runs_when_budget_remains_and_its_findings_are_verified(self):
        """TRAIN-60: 9 of 13 missed high items were bugs the first pass never raised (another flaw at a flagged line, or
        code the diff only reaches). The bug sweep is a second review call; its findings are verified one by one."""
        files = ({"a.py": "x = 1\n", "s.py": "".join(f"s{i} = {i}\n" for i in range(9))},
                 {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30))})
        bug = self._f("schema still requires the removed field", 7, "important", file="s.py")
        r, calls = self._run([], budget=5.0, bug_out=[bug, self._f("off by one in range end", 9, "important")],
                             bug_cost=0.2, repo_files=files)
        bs = [c for c in calls if c["kind"] == "bug_sweep"]
        self.assertEqual(len(bs), 1)
        self.assertEqual(bs[0]["model"], r["review_model"])
        self.assertIs(bs[0]["schema"], V.BUG_SWEEP_SCHEMA)
        self.assertIn("a.py:1 division by zero in f", bs[0]["prompt"])          # told what was already raised
        self.assertIn("A place already flagged can hold a second, different bug", bs[0]["prompt"])
        self.assertEqual(r["bug_sweep"], {"passes": 1, "of": 1, "failed": 0, "errors": [], "cost_usd": 0.2, "findings": 2})
        self.assertFalse([f for f in r["findings"] if f.get("bug_sweep")])     # never a finding: the verdict stays
        swept = {f["title"]: f for f in r["nits"] if f.get("bug_sweep")}
        self.assertEqual(sorted(swept), ["off by one in range end", "schema still requires the removed field"])
        self.assertEqual(swept["schema still requires the removed field"]["file"], "s.py")   # outside the diff: kept
        self.assertTrue(all(f["verification"]["status"] == "verified" for f in swept.values()))
        self.assertEqual({(f["severity"], f["verified_severity"]) for f in swept.values()}, {("medium", "important")})
        self.assertTrue(all(f["id"].startswith("NIT-") for f in swept.values()))
        kinds = [c["kind"] for c in calls]
        self.assertLess(kinds.index("bug_sweep"), kinds.index("verify"))
        self.assertAlmostEqual(r["cost_review_usd"], 0.1 + 0.2)             # the review pass + the sweep
        self.assertIn("Bug sweep: second look at 1 of 1 pass(es), 2 new finding(s)", V.report(r, {}))
        # the nit sweep that follows is told about the bug sweep's findings too
        ns = next(c for c in calls if c["kind"] == "nit_sweep")
        self.assertIn("a.py:9 off by one in range end", ns["prompt"])

    def test_bug_sweep_skips(self):
        out = [self._f("off by one", 9, "important")]
        r, calls = self._run([], bug_out=out)                                # auto: no --budget, no sweep
        self.assertNotIn("bug_sweep", [c["kind"] for c in calls]); self.assertIn("no --budget", r["bug_sweep"]["skipped"])
        self.assertIn("Bug sweep skipped: no --budget", V.report(r, {}))
        r, calls = self._run([], bug_out=out, env={"CRUCIBLE_BUG_SWEEP": "1"})
        self.assertIn("off by one", [f["title"] for f in r["nits"]])
        r, _ = self._run([], bug_out=[self._f("division by zero in f", 1, "important")] + out,
                         env={"CRUCIBLE_BUG_SWEEP": "1"})
        self.assertEqual(r["bug_sweep"]["findings"], 1)        # a restated raised finding is merged, not counted
        r, calls = self._run([], budget=5.0, bug_out=out, env={"CRUCIBLE_BUG_SWEEP": "0"})
        self.assertNotIn("bug_sweep", [c["kind"] for c in calls]); self.assertIn("off", r["bug_sweep"]["skipped"])
        r, calls = self._run([], budget=5.0, bug_out=out, env={"CRUCIBLE_BUG_SWEEP_USD": "0.1"})
        self.assertIn("under $0.30", r["bug_sweep"]["skipped"])
        r, calls = self._run([], budget=1.0, review_cost=0.6, bug_out=out)   # the passes spent over half already
        self.assertNotIn("bug_sweep", [c["kind"] for c in calls]); self.assertIn("over 50%", r["bug_sweep"]["skipped"])
        r, calls = self._run([], budget=0.3, bug_out=out)                    # too little left after the nit reserve
        self.assertIn("left after the nit reserve", r["bug_sweep"]["skipped"])
        r, calls = self._run([], nits=None, budget=5.0, bug_out=out)         # without --nits: nothing, not even the key
        self.assertNotIn("bug_sweep", r); self.assertNotIn("bug_sweep", [c["kind"] for c in calls])
        self.assertNotIn("Bug sweep", V.report(r, {}))

    def test_bug_sweep_stops_at_its_cap_and_caches(self):
        # 4 passes, each sweep call $0.25: the $0.60 cap stops it after 3 (the third starts with $0.10 left)
        r, calls = self._run([], budget=5.0, passes=4, bug_cost=0.25)
        self.assertEqual(sum(c["kind"] == "bug_sweep" for c in calls), 3)
        self.assertEqual((r["bug_sweep"]["passes"], r["bug_sweep"]["of"]), (3, 4))
        from unittest import mock
        sw = V.SubBudget(U.Budget(5.0), 0.6)
        chs = [{"files": ["a.py"], "text": "D1"}, {"files": ["a.py"], "text": "D2"}]
        home = tempfile.mkdtemp(prefix="crucible-home-")
        seen = []

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            seen.append(kw.get("kind"))
            if len(seen) == 1:
                raise U.Failed("overloaded")
            return {"findings": [self._f("off by one", 9, "critical")] * 7}, 0.1
        with mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}), mock.patch.object(V, "claude", fake):
            got, st = V.bug_sweep(chs, [], ".", "m", sw, "o__r", "a" * 40, "b" * 40, "", ["a.py"], ["", ""],
                                  log=lambda *_: None)
            self.assertEqual((st["passes"], st["failed"], len(got)), (1, 1, V.BUG_SWEEP_MAX))   # extra ones cut
            self.assertTrue(all(f["bug_sweep"] and f["source"] == "review" for f in got))
            got, st = V.bug_sweep(chs, [], ".", "m", sw, "o__r", "a" * 40, "b" * 40, "", ["a.py"], ["", ""],
                                  log=lambda *_: None)
            self.assertEqual((len(seen), st["passes"]), (3, 2))                  # pass 2 cached, pass 1 retried
            self.assertEqual(set(seen), {"bug_sweep"})

    def test_bug_sweep_leaves_findings_and_verdict_as_without_it(self):
        """Eval 11-24 (d733daf): two sweep findings kept as important on clean cases (false blocking 2), and a sweep
        restatement of py-race's caught bug replaced the first pass's finding in dedupe and was refuted."""
        on, _ = self._run([], budget=5.0, findings=3, blocking=2,
                          bug_out=[self._f("division by zero in function f", 1, "critical"),   # a restatement, more severe
                                   self._f("breaks every existing caller", 20, "critical")])
        off, _ = self._run([], budget=5.0, findings=3, blocking=2, env={"CRUCIBLE_BUG_SWEEP": "0"})
        key = lambda r: [(f["title"], f["severity"], f["verification"]["status"]) for f in r["findings"]]
        self.assertEqual(key(on), key(off))
        self.assertEqual(V.verdict(on, {})[0], V.verdict(off, {})[0])
        f = next(f for f in on["findings"] if f["line"] == 1)
        self.assertEqual(f["title"], "division by zero in f")                 # the first pass's wording stays
        self.assertEqual([m["title"] for m in f["merged"]], ["division by zero in function f"])
        self.assertEqual(f["severity"], "important")                          # verifier's grade of the first pass's item
        self.assertEqual([f["title"] for f in on["nits"] if f.get("bug_sweep")], ["breaks every existing caller"])
        # a sweep finding the verifier refutes is a dropped nit, not a dropped finding
        r, _ = self._run([], budget=5.0, bug_out=[self._f("breaks every existing caller", 20, "critical")],
                         verify_error=None, env={})
        self.assertFalse([f for f in r["dropped"] if f.get("bug_sweep")])

    def test_stage_names_the_step_that_raised_each_finding(self):
        """11-30 FOCUS item 1: stage 1's reads could not say which step raised a credited item."""
        r = {"source": "review"}
        cases = [(r, "first"), (dict(r, seat=1), "first"), (dict(r, seat=2), "seat2"), (dict(r, bug_sweep=True), "sweep"),
                 ({"source": "nit"}, "nit"), ({"source": "nit", "sweep": True}, "nit_sweep"),
                 ({"source": "nit", "house": True}, "house"), ({"source": "scanner"}, "scanner"),
                 ({"source": "style"}, "style"), (dict(r, stage="seat2"), "seat2")]    # a set stage wins (carried)
        for f, want in cases:
            self.assertEqual(V.stage_of(f), want, f)
            self.assertIn(want, V.STAGES)
        # every raise is recorded on the kept item: the first pass's wording stays, the sweep's raise is in `stages`
        a = {"file": "a.py", "line": 3, "title": "race on counter increment", "severity": "important", "source": "review"}
        b = dict(a, title="race on the counter increment", severity="critical", bug_sweep=True)
        c = {"file": "a.py", "line": 40, "title": "unrelated leak", "severity": "low", "source": "review"}
        out = V.dedupe([dict(b), dict(a), dict(c), dict(a, line=4)])          # a second first-pass raise adds no stage
        self.assertEqual([(f["title"], f["stage"], f.get("stages")) for f in out],
                         [(a["title"], "first", ["first", "sweep"]), (c["title"], "first", None)])
        self.assertEqual([m["stage"] for m in out[0]["merged"]], ["first", "sweep"])
        # nit_pool re-sources nits as "review" for its dedupe; their stage survives it
        nits = V.nit_pool([dict(a, source="nit", house=True), dict(c, source="nit", sweep=True)], [], "PR_DRAFT.md", False)
        self.assertEqual([(f["source"], f["stage"]) for f in nits], [("nit", "house"), ("nit", "nit_sweep")])

    def test_stage_reaches_review_json_with_the_merged_sweep_raise(self):
        on, _ = self._run([], budget=5.0, findings=3, blocking=2,
                          bug_out=[self._f("division by zero in function f", 1, "critical"),   # a restatement
                                   self._f("breaks every existing caller", 20, "critical")])
        items = on["findings"] + on["nits"] + on["dropped"]
        self.assertTrue(items and all(f.get("stage") in V.STAGES for f in items))
        f = next(f for f in on["findings"] if f["line"] == 1)
        self.assertEqual((f["stage"], f["stages"]), ("first", ["first", "sweep"]))
        self.assertEqual([f["stage"] for f in on["nits"] if f.get("bug_sweep")], ["sweep"])

    def test_dedupe_keeps_the_first_pass_wording(self):
        a = {"file": "a.py", "line": 3, "title": "race on counter increment", "severity": "important", "source": "review"}
        b = dict(a, title="race on the counter increment", severity="critical", bug_sweep=True)
        out = V.dedupe([dict(b), dict(a)])
        self.assertEqual([(f["title"], f["severity"]) for f in out], [("race on counter increment", "critical")])
        self.assertNotIn("bug_sweep", out[0])

    def test_bug_sweep_leaves_the_raised_findings_verification(self):
        """Self-review round 1: at a small budget the sweep took what verified the first pass's blocking findings."""
        r, calls = self._run([], budget=1.5, passes=2, review_cost=0.25, bug_cost=0.3, findings=4, blocking=2)
        # 2 passes x 4 findings = 8 to verify, + 5 of the sweep's own, at $0.10: $1.30 kept back, + the $0.225 nit hold
        self.assertNotIn("bug_sweep", [c["kind"] for c in calls])
        self.assertIn("the raised findings' verification", r["bug_sweep"]["skipped"])
        self.assertTrue(all(f["verification"]["status"] == "verified" for f in r["findings"] if f["severity"] in U.BLOCKING))
        r, calls = self._run([], budget=2.0, passes=2, review_cost=0.1, bug_cost=0.3, findings=4, blocking=2)
        self.assertIn("the raised findings' verification", r["bug_sweep"]["skipped"])   # $1.80 - $0.30 - $1.30 < $0.30
        r, calls = self._run([], budget=5.0, passes=2, review_cost=0.25, bug_cost=0.3, findings=4, blocking=2)
        self.assertEqual(sum(c["kind"] == "bug_sweep" for c in calls), 2)    # a $5 budget leaves room
        self.assertTrue(all(f["verification"]["status"] == "verified" for f in r["findings"] if f["severity"] in U.BLOCKING))

    def test_bug_sweep_spend_does_not_switch_the_nit_sweep_off(self):
        """Self-review round 3: passes at $2.20 of $5, then a $0.35 bug sweep; the nit sweep's 50% rule reads $2.20."""
        r, calls = self._run([], budget=5.0, review_cost=2.2, bug_cost=0.35)
        kinds = [c["kind"] for c in calls]
        self.assertIn("bug_sweep", kinds); self.assertIn("nit_sweep", kinds)
        r, calls = self._run([], budget=5.0, review_cost=2.6, bug_cost=0.35)   # the passes alone spent over half
        self.assertNotIn("nit_sweep", [c["kind"] for c in calls]); self.assertIn("over 50%", r["nit_sweep"]["skipped"])

    def test_bug_sweep_prompt_lists_only_its_files(self):
        ch = {"files": ["a.py"], "text": "DIFF"}
        raised = [self._f("in a", 3), self._f("in b", 4, file="b.py")]
        p = V.bug_sweep_prompt("o__r", "a" * 40, "b" * 40, ch, [f for f in raised if f["file"] == "a.py"], "RULES",
                               ["a.py", "b.py"], "CALLERS NOTE")
        self.assertIn("a.py:3 in a", p); self.assertNotIn("in b", p)
        for want in ("DIFF", "CALLERS NOTE", "RULES", "golden file", "still names a moved or renamed file",
                     "in a file the diff doesn't show", "Severity definitions"):
            self.assertIn(want, p)
        self.assertIn("(nothing)", V.bug_sweep_prompt("o__r", "a" * 40, "b" * 40, ch, [], "", ["a.py"]))

    def test_text_sites(self):
        """TRAIN-60 dougborg #31 and Nixbug #0: the finding named the missed place in its own text, not in also_at.
        Falsifiers both ways: a place named in a same/also/still sentence is a site; a bare reference is not."""
        tracked = {"pkg/tools/items.py", "pkg/tools/inventory.py", "src/lib/schemas.ts", "a/util.py", "b/util.py",
                   ".github/ci.yml"}
        nl = lambda p: 900
        f = {"file": "pkg/tools/inventory.py", "line": 43, "problem":
             "The existing `_search_items_impl` (items.py:126) is decorated. The same gap exists in the variant branch "
             "of `_update_item_impl` (items.py:541). See inventory.py:44 too.", "fix": "Decorate it, as items.py:805 does."}
        out = V.text_sites(f, tracked, nl)
        self.assertEqual(out["also_at"], ["pkg/tools/items.py:541"])        # not :126/:805 (no cue), not :44 (own place)
        self.assertEqual(out["text_sites"], ["pkg/tools/items.py:541"])
        self.assertNotIn("also_at", f)                                       # f itself untouched
        g = {"file": "src/x.ts", "line": 129, "problem": "src/lib/schemas.ts:153 still has `ownerName: cleanString()`."}
        self.assertEqual(V.text_sites(g, tracked, nl)["also_at"], ["src/lib/schemas.ts:153"])   # outside the diff
        for problem in ("util.py:5 also does this.",                          # two tracked files end with it
                        "missing.py:5 also does this.",                       # not tracked
                        "The same flaw at src/lib/schemas.ts:0.",             # no line 0
                        "Nothing to see at src/lib/schemas.ts:153 here.",     # no cue word
                        "Still wrong in PR_DRAFT.md:3."):
            self.assertNotIn("also_at", V.text_sites({"file": "z.py", "line": 1, "problem": problem}, tracked, nl), problem)
        self.assertNotIn("also_at", V.text_sites({"file": "z.py", "line": 1, "problem": "same at schemas.ts:999"},
                                                 tracked, lambda p: 200))     # past the end of the file
        self.assertEqual(V.text_sites({"file": "z.py", "line": 1, "problem": "same in ./.github/ci.yml:4"}, tracked,
                                      nl)["also_at"], [".github/ci.yml:4"])
        listed = {"file": "z.py", "line": 1, "also_at": ["src/lib/schemas.ts:152"], "problem": "same at schemas.ts:153"}
        self.assertNotIn("text_sites", V.text_sites(listed, tracked, nl))   # already a site (within 3 lines)
        many = {"file": "z.py", "line": 1, "also_at": [f"q.py:{i}" for i in range(V.MAX_SITES)],
                "problem": "same at schemas.ts:153"}
        self.assertNotIn("text_sites", V.text_sites(many, tracked, nl))     # no room left
        wrong_if = {"file": "z.py", "line": 1, "problem": "p", "wrong_if": "the same holds at schemas.ts:153"}
        self.assertNotIn("also_at", V.text_sites(wrong_if, tracked, nl))    # only the problem and fix are read

    def test_text_sites_reach_the_verifier_and_stay_only_when_held(self):
        files = ({"a.py": "x = 1\n", "s.py": "".join(f"s{i} = {i}\n" for i in range(9))},
                 {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30))})
        prob = "s.py:4 still divides by the count. The helper at s.py:8 is fine."
        r, calls = self._run([], repo_files=files, finding_problem=prob, sites_hold=["s.py:4"])
        f = next(x for x in r["findings"] if x["title"] == "division by zero in f")
        self.assertEqual((f["also_at"], f["text_sites"]), (["s.py:4"], ["s.py:4"]))
        vp = next(c["prompt"] for c in calls if c["kind"] in ("verify", "verify_cheap"))
        self.assertIn("The same flaw is also claimed at: s.py:4.", vp)
        r, _ = self._run([], repo_files=files, finding_problem=prob, sites_hold=[])
        self.assertNotIn("also_at", next(x for x in r["findings"] if x["title"] == "division by zero in f"))
        r, calls = self._run([], nits=None, repo_files=files, finding_problem=prob, sites_hold=["s.py:4"])
        f = next(x for x in r["findings"] if x["title"] == "division by zero in f")
        self.assertNotIn("also_at", f); self.assertNotIn("text_sites", f)   # without --nits: unchanged

    def test_sweep_prompt_lists_only_its_files_and_caps_the_list(self):
        ch = {"files": ["a.py"], "text": "DIFF"}
        raised = [self._f(f"t{i}", i) for i in range(V.SWEEP_RAISED_MAX + 5)]
        p = V.sweep_prompt("o__r", "a" * 40, "b" * 40, ch, raised, "RULES", ["a.py", "b.py"], "DOCS NOTE")
        self.assertIn("... and 5 more", p); self.assertIn("DIFF", p); self.assertIn("DOCS NOTE", p)
        self.assertIn("Maintainability, when it is concrete", p)       # the same nit categories as the first pass
        self.assertIn("(nothing)", V.sweep_prompt("o__r", "a" * 40, "b" * 40, ch, [], "", ["a.py"]))

    def test_a_review_without_nits_is_redone_for_nits_not_the_reverse(self):
        prev = {"status": "done", "inputs": {"base": "b", "draft": None, "draft_sha": None}, "findings": []}
        self.assertIn("--nits", V.stale_inputs(prev, V.review_inputs(".", "b", nits=True) | {"draft": None, "draft_sha": None}))
        prev["inputs"]["nits"] = True
        self.assertIsNone(V.stale_inputs(prev, {"base": "b", "draft": None, "draft_sha": None}))

    def test_eval_scores_nits_separately(self):
        from crucible import evalrun as E
        rev = {"status": "done", "findings": [], "dropped": [], "cost_usd": 1,
               "nits": [{"severity": "low", "file": "a.py", "line": 3, "title": "off by one", "problem": ""}],
               "nits_dropped": [{}], "cost_nits_usd": 0.2}
        s = E.score_case(rev, {"kind": "bug", "file": "a.py", "lines": [3], "keywords": []})
        self.assertEqual((s["nits"], s["nits_dropped"], s["nit_hits"], s["caught"]), (1, 1, 1, False))
        self.assertEqual(s["nit_list"], [{"severity": "low", "file": "a.py", "line": 3, "title": "off by one",
                                          "confidence": None}])
        self.assertNotIn("nits", E.score_case({k: v for k, v in rev.items() if k != "nits"},
                                              {"kind": "clean"}))

    def test_eval_nit_case_counts_planted_issues_apart_from_recall(self):
        from crucible import evalrun as E
        exp = {"kind": "nit", "issues": [{"name": "dead", "file": "a.py", "lines": [9], "keywords": ["unused"]},
                                         {"name": "dup", "file": "b.py", "lines": [4], "keywords": ["copied"]},
                                         {"name": "debug", "file": "b.py", "lines": [20], "keywords": ["print"]}]}
        rev = {"status": "done", "cost_usd": 1, "dropped": [],
               "findings": [{"severity": "important", "file": "b.py", "line": 5, "title": "x", "problem": ""}],
               "nits": [{"severity": "low", "file": "a.py", "line": 30, "title": "legacy_export is unused", "problem": ""}]}
        s = E.score_case(rev, exp)
        self.assertEqual((s["issues"], s["issues_found"], s["false_blocking"]), (3, ["dead", "dup"], 1))
        s.update(case="n", kind="nit", split="build")
        summ = E.summarize([s, {"case": "c", "kind": "clean", "split": "build", "ok": True, "false_blocking": 0}])
        self.assertEqual((summ["nit_issues"], summ["nit_issues_found"], summ["false_blocking_on_nit_cases"]), (3, 2, 1))
        self.assertEqual(summ["false_blocking"], 0)                      # a nit case's blocking stays out of clean
        self.assertIsNone(summ["recall"])
        self.assertEqual(E._nit_res(s), "2/3 issues (dead, dup), 1 false blocking")

    def test_eval_skips_nit_cases_without_nits(self):
        from types import SimpleNamespace
        from unittest import mock
        from crucible import evalrun as E
        args = SimpleNamespace(cases=["nit-py-maintainability"], split=None, nits=False)
        logs = []
        with self.assertRaises(SystemExit):                      # nothing left to run
            E.run_eval(args, log=logs.append)
        self.assertIn("they need --nits", logs[0])
        ran = []
        stub = lambda n, d, e, a, c: ran.append(n) or {"case": n, "kind": e["kind"], "split": "build", "ok": True,
                                                       "false_blocking": 0}
        with mock.patch.object(E, "run_case", stub):
            E.run_eval(SimpleNamespace(cases=["nit-py-maintainability", "clean-py-docs"], split=None, nits=False, cache=None,
                                       review_model=None, verify_model=None, cheap_model=None, no_tiers=False,
                                       budget=1.5, jobs=1, no_write=True, label=None), log=logs.append)
        self.assertEqual(ran, ["clean-py-docs"])                  # the clean case still runs
        with tempfile.TemporaryDirectory() as t, mock.patch.object(E, "EVAL_DIR", t):
            os.makedirs(os.path.join(t, "cases", "n"))
            json.dump({"kind": "nit", "issues": []}, open(os.path.join(t, "cases", "n", "expected.json"), "w"))
            with self.assertRaises(SystemExit):
                E.load_cases()


class TestReviewBenchAdapter(unittest.TestCase):
    def _mod(self, env=None):
        import importlib.util
        from unittest import mock
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bench", "reviewbench", "to_findings.py")
        with mock.patch.dict(os.environ, env or {}):
            spec = importlib.util.spec_from_file_location("rb_to_findings", p)
            m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    @staticmethod
    def _f(sev, line, title="t"):
        return {"severity": sev, "file": "./src/a.py", "line": line, "title": title, "problem": "p"}

    def test_no_cap_by_default_and_most_severe_first(self):
        m = self._mod()
        rev = {"findings": [self._f("low", i + 1) for i in range(100)] + [self._f("critical", 500)]}
        out = m.to_findings(rev)
        self.assertEqual(len(out), 101)                          # the first run capped at 60
        self.assertEqual(out[0]["start_line"], 500); self.assertTrue(out[0]["message"].startswith("[critical]"))
        self.assertEqual(out[1]["file"], "src/a.py")

    def test_nits_follow_findings_of_the_same_severity_and_a_cap_drops_them_first(self):
        m = self._mod()
        rev = {"findings": [self._f("low", 1, "finding"), self._f("important", 2, "finding")],
               "nits": [self._f("medium", 3, "nit"), self._f("low", 4, "nit")]}
        self.assertEqual([o["start_line"] for o in m.to_findings(rev)], [2, 3, 1, 4])
        self.assertEqual([o["start_line"] for o in m.to_findings(rev, cap=3)], [2, 3, 1])
        self.assertEqual(len(self._mod({"RB_CONFIG_MAX_FINDINGS": "2"}).to_findings(rev)), 2)

    def test_also_at_sites_become_rows_at_their_own_lines(self):
        m = self._mod()
        f = dict(self._f("medium", 8, "filter narrowed"), file=".github/w1.yml",
                 also_at=[".github/w2.yml:8", ".github/w3.yml:9", "src/a.py:3", "bad"])
        rev = {"findings": [f], "nits": [self._f("low", 3, "Filter  Narrowed")]}
        out = m.to_findings(rev)
        self.assertEqual([(o["file"], o["start_line"]) for o in out],
                         [(".github/w1.yml", 8), (".github/w2.yml", 8), (".github/w3.yml", 9), ("src/a.py", 3)])
        self.assertTrue(out[1]["message"].startswith("[medium] filter narrowed (same flaw as .github/w1.yml:8): p"))
        # another flaw at a site is a second row (run 6: "tabs dropped on switch" where "pending save cancelled" held);
        # an item there that lists this one's place among its sites reports the same flaw
        rev = {"findings": [f], "nits": [self._f("low", 3, "own nit")]}
        self.assertEqual([(o["file"], o["start_line"]) for o in m.to_findings(rev)][-2:], [("src/a.py", 3), ("src/a.py", 3)])
        rev = {"findings": [f], "nits": [dict(self._f("low", 3, "own nit"), also_at=[".github/w1.yml:8"])]}
        self.assertEqual(len(m.to_findings(rev)), 4)

    def test_a_limit_failure_fails_the_pr(self):
        """Run 3 scored PR 13 (every pass refused) as a finished review with 0 recall. A failure reason naming an account
        limit anywhere in review.json now exits 3 (rerun); a call that fell back to another model did run."""
        m = self._mod()
        lim = "model call failed (success): You've hit your monthly spend limit"
        self.assertTrue(m.limit_reasons({"coverage": {"chunks": [{"status": "failed", "reason": lim}]}}))
        self.assertTrue(m.limit_reasons({"findings": [{"verification": {"status": "unverified", "reason": lim}}]}))
        self.assertTrue(m.limit_reasons({"status": "failed", "reason": "Failed: model call failed: Claude usage limit reached"}))
        self.assertEqual(m.LIMIT_RX.pattern, U.LIMIT_RX.pattern)               # the two copies agree
        # a salvaged verdict's reason is the verifier's prose: on quota code it can say "usage limit" and still ran
        salv = {"status": "unverified", "reason": "its prose says the claim does not hold: check_quota enforces the usage limit"}
        self.assertEqual(m.limit_reasons({"findings": [{"verification": salv}]}), [])
        self.assertEqual(m.limit_reasons({"model_fallbacks": [{"reason": lim}], "findings": [{"title": "spend limit"}],
                                          "coverage": {"chunks": [{"status": "failed", "reason": "file too big"}]}}), [])
        import io, tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "reviews", "r", "h1"))
            pr = os.path.join(t, "pr.json"); json.dump({"repo": "https://github.com/o/r"}, open(pr, "w"))
            env = {"RB_HEAD": "h1", "RB_PR_JSON": pr, "RB_PR_NUMBER": "1", "RB_BASE": "b", "RB_NWO": "o/r"}
            ok = {"status": "done", "findings": [self._f("low", 1)], "coverage": {"chunks": [{"status": "reviewed"}]}}
            for rev, rc in ((ok, 0), (dict(ok, coverage={"chunks": [{"status": "failed", "reason": lim}]}), 3),
                            # R4's first launch: no credential, every pass failed, findings left by the cheap tier
                            (dict(ok, coverage={"chunks": [{"status": "failed", "reason": "model call failed: Not logged in"}]}), 3),
                            (dict(ok, status="failed", reason="boom"), 3)):
                json.dump(rev, open(os.path.join(t, "reviews", "r", "h1", "review.json"), "w"))
                with mock.patch.dict(os.environ, env), mock.patch("sys.stdout", io.StringIO()) as out, \
                        mock.patch("sys.stderr", io.StringIO()):
                    self.assertEqual(m.main(t), rc)
                self.assertEqual(len(json.loads(out.getvalue())["findings"]), 1)    # findings still written

    def test_pr_text_and_lineless_findings_left_out(self):
        m = self._mod()
        rev = {"findings": [dict(self._f("low", 1), file="PR_DRAFT.md"), dict(self._f("low", 1), line=None)],
               "nits": [dict(self._f("low", 0))]}
        self.assertEqual(m.to_findings(rev), [])


class TestCodeReviewBaselineAdapter(unittest.TestCase):
    """bench/reviewbench/coderev/cr_to_findings.py on trimmed real 2.1.319 output: ok.* is a /code-review high run on a
    planted-bug fixture (7 findings), limit.* a run an account refused, which the CLI reports as subtype "success"."""
    FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "coderev")

    def setUp(self):
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bench", "reviewbench", "coderev",
                         "cr_to_findings.py")
        spec = importlib.util.spec_from_file_location("cr_to_findings", p)
        self.m = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.m)
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t)

    def _stage(self, name, at_output_file=True, result=None):
        """Copy fixture <name> into a temp dir; the transcript sits at the notification's output_file, or (False) only
        where the CLI's config dir keeps it. result: fields to overwrite on the result record."""
        agent = os.path.join(self.t, "agent.jsonl") if at_output_file else os.path.join(
            self.t, "cfg", "projects", "-work-repo", "sess", "subagents", "agent-TASK1.jsonl")
        os.makedirs(os.path.dirname(agent), exist_ok=True)
        shutil.copy(os.path.join(self.FX, f"{name}.agent.jsonl"), agent)
        lines = []
        for ln in open(os.path.join(self.FX, f"{name}.stream.jsonl")):
            d = json.loads(ln.replace("@TRANSCRIPT@", agent if at_output_file else "/gone/agent.jsonl"))
            if d.get("type") == "result" and result:
                d.update(result)
            lines.append(json.dumps(d))
        stream = os.path.join(self.t, "stream.jsonl")
        open(stream, "w").write("not json\n" + "\n".join(lines) + "\n")
        return stream, os.path.join(self.t, "cfg")

    def test_findings_come_from_the_subagent_json_block_not_the_prose(self):
        out, rev, why = self.m.convert(*self._stage("ok"), model="claude-opus-5-5")
        self.assertIsNone(why)
        self.assertEqual([(r["file"], r["start_line"]) for r in out],
                         [("pager.py", 3), ("pager.py", 4), ("pager.py", 15), ("pager.py", 19), ("pager.py", 19),
                          ("pager.py", 1), ("pager.py", 15)])
        self.assertTrue(out[0]["message"].startswith("[important] The docstring now says pages are 1-based"))
        self.assertIn(": page(list(range(10)), 1, 3)", out[0]["message"])     # summary, then the failure scenario
        self.assertEqual(rev["cost_usd"], 0.0845034); self.assertEqual(rev["review_model"], "claude-opus-5-5")
        self.assertEqual(rev["model_fallbacks"], []); self.assertEqual(rev["status"], "done")
        # arm_reach joins a judged candidate to its review item by the message prefix "[severity] title"
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays"))
        self.addCleanup(sys.path.pop, 0)
        from stage1 import item_of
        self.assertIs(item_of(out[3]["message"], rev["findings"]), rev["findings"][3])
        self.assertEqual(rev["findings"][3]["stage"], "code-review")

    def test_transcript_is_found_in_the_config_dir_when_output_file_is_gone(self):
        out, _, why = self.m.convert(*self._stage("ok", at_output_file=False))
        self.assertIsNone(why); self.assertEqual(len(out), 7)

    def test_a_refused_call_reported_as_success_is_a_rerun(self):
        out, rev, why = self.m.convert(*self._stage("limit"), model="claude-fable-5-2")
        self.assertEqual(out, []); self.assertIn("account limit", why); self.assertEqual(rev["status"], "failed")

    def test_a_finished_review_whose_prose_names_a_limit_is_not_a_refusal(self):
        for text in ("1. `q.py:9`: the usage limit is checked after the write", "spend limit off by one; hit your daily limit"):
            out, rev, why = self.m.convert(*self._stage("ok", result={"result": text}))
            self.assertIsNone(why, text); self.assertEqual(len(out), 7)
        # the same prose on a run that errored, or that no model was paid for, is a refusal
        self.assertIn("account limit", self.m.convert(*self._stage("ok", result={"result": "usage limit", "is_error": True}))[2])
        self.assertIn("account limit", self.m.convert(*self._stage(
            "ok", result={"result": "usage limit", "total_cost_usd": 0, "modelUsage": {}}))[2])

    def test_limit_rx_is_crucibles(self):
        from crucible import util
        self.assertEqual((self.m.LIMIT_RX.pattern, self.m.LIMIT_RX.flags), (util.LIMIT_RX.pattern, util.LIMIT_RX.flags))

    def test_no_block_is_a_rerun_but_a_budget_cut_scores(self):
        stream, cfg = self._stage("ok")
        os.remove(os.path.join(self.t, "agent.jsonl"))          # the parent's prose holds no json block
        self.assertIn("no findings block", self.m.convert(stream, cfg)[2])
        stream, cfg = self._stage("ok", result={"subtype": "error_max_budget_usd", "is_error": True})
        os.remove(os.path.join(self.t, "agent.jsonl"))
        out, rev, why = self.m.convert(stream, cfg)
        self.assertIsNone(why); self.assertEqual(out, []); self.assertTrue(rev["budget_cut"])
        stream, cfg = self._stage("ok", result={"subtype": "error_during_execution", "is_error": True})
        self.assertIn("error_during_execution", self.m.convert(stream, cfg)[2])

    def test_another_model_doing_the_paid_work_is_a_fallback(self):
        _, rev, _ = self.m.convert(*self._stage("ok"), model="claude-fable-5-2")
        self.assertEqual(rev["model_fallbacks"], [{"requested": "claude-fable-5-2", "used": ["claude-opus-5-5"]}])

    def test_token_fields_are_crucibles(self):
        from crucible import util
        self.assertEqual(self.m.TOKEN_FIELDS, util.TOKEN_FIELDS)

    def test_tokens_come_from_model_usage_and_turns_from_the_transcript(self):
        mu = {"claude-fable-5-2": {"costUSD": 0.5, "inputTokens": 40, "outputTokens": 9000, "cacheReadInputTokens": 700000,
                                   "cacheCreationInputTokens": 60000, "webSearchRequests": 0},
              "claude-haiku-5-5": {"costUSD": 0.01, "inputTokens": 5, "outputTokens": 100}}
        stream, cfg = self._stage("ok", result={"modelUsage": mu, "num_turns": 3})
        rec = lambda mid, content, model="claude-fable-5-2": json.dumps({"type": "assistant", "message": {
            "id": mid, "model": model, "content": content, "usage": {"output_tokens": 999999}}})
        with open(os.path.join(self.t, "agent.jsonl"), "a") as fh:     # one message split over two records, then two more
            fh.write("\n".join([rec("m1", [{"type": "text", "text": "x"}]),
                                rec("m1", [{"type": "tool_use", "name": "Read", "input": {}}]),
                                rec("m2", [{"type": "tool_use", "name": "Grep", "input": {}},
                                           {"type": "tool_use", "name": "Read", "input": {}}]),
                                rec("m3", [{"type": "text", "text": "limit"}], model="<synthetic>"),
                                json.dumps({"type": "user", "message": {"content": [{"type": "tool_result"}]}})]) + "\n")
        out, rev, why = self.m.convert(stream, cfg)
        self.assertIsNone(why); self.assertEqual(len(out), 7)          # the findings don't move
        t = rev["tokens"]
        self.assertEqual((t["input"], t["output"], t["cache_read"], t["cache_creation"]), (45, 9100, 700000, 60000))
        self.assertEqual(t["by_model"]["claude-haiku-5-5"], {"input": 5, "output": 100, "cache_read": 0, "cache_creation": 0})
        # the fixture's own message (no id) + m1 + m2; the synthetic one and the repeated usage don't count
        self.assertEqual((t["num_turns"], t["subagent_turns"], t["tool_calls"]), (3, 3, {"Grep": 1, "Read": 2}))
        # a refused run still writes the block, empty
        _, rev, _ = self.m.convert(*self._stage("limit"))
        self.assertEqual((rev["tokens"]["output"], rev["tokens"]["by_model"], rev["tokens"]["tool_calls"]), (0, {}, {}))

    def test_pass_vs_builtin_pairs_runs_and_lists_missing_tokens(self):
        import contextlib, importlib.util, io
        rb = os.path.join(self.t, "rb")
        for name, keys in (("heldout50", ["sealed_1"]), ("final84", [])):
            os.makedirs(os.path.join(rb, "corpus", name)); json.dump({"keys": keys}, open(os.path.join(rb, "corpus", name, "SEAL.json"), "w"))

        def put(run, key, doc):
            d = os.path.join(rb, f".try-agent-{run}", "out", key); os.makedirs(d, exist_ok=True)
            json.dump(doc, open(os.path.join(d, "review.json"), "w"))
        put("cp", "o_r_1-a", {"tokens_by_kind": {"review": {"output": 30000, "cache_read": 1200000, "cache_creation": 110000,
                                                            "input": 30, "cost_usd": 0.9}},
                              "tool_trace": [{"kind": "review", "n_calls": 40}, {"kind": "verify", "n_calls": 9}]})
        put("cp", "o_r_2-b", {"tokens_by_kind": {"review": {"output": 10000, "cost_usd": 0.5}}, "tool_trace": []})
        stream, cfg = self._stage("ok", result={"modelUsage": {"f": {"outputTokens": 10000, "cacheReadInputTokens": 400000}}})
        put("cr", "o_r_1-a", {**self.m.convert(stream, cfg)[1], "cost_usd": 0.45})
        put("cr", "o_r_2-b", {"cost_usd": 0.4, "findings": []})          # converted before the tokens block
        for i, bad in enumerate(({"unmetered_calls": 1}, {"cached_calls": 1})):   # a timed-out or cached pass: unknown, not low
            put("cp", f"o_r_{3 + i}-c", {"tokens_by_kind": {"review": {"calls": 1, "output": 0, **bad}}})
            put("cr", f"o_r_{3 + i}-c", {**self.m.convert(stream, cfg)[1], "cost_usd": 0.45})
        good = self.m.convert(stream, cfg)[1]
        for i, bad in enumerate(({"status": "failed"}, {"tokens": {**good["tokens"], "subagent_turns": 0}},
                                 {"tokens": {**good["tokens"], "output": 0, "cache_read": 0}})):
            put("cp", f"o_r_{5 + i}-d", {"tokens_by_kind": {"review": {"output": 5, "cost_usd": 0.1}}})
            put("cr", f"o_r_{5 + i}-d", {**good, **bad})
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays", "pass_vs_builtin.py")
        buf = io.StringIO()
        with _mock.patch.dict(os.environ, {"RB": rb}):
            spec = importlib.util.spec_from_file_location("pvb", p); pvb = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(pvb)
            with contextlib.redirect_stdout(buf):
                self.assertEqual(pvb.main(["cp", "cr"]), 0)
        s = buf.getvalue()
        self.assertIn("1 paired of 7 common PRs", s); self.assertIn("missing tokens: o_r_2-b (cr)", s)
        for k in ("o_r_5-d", "o_r_6-d", "o_r_7-d"):          # failed, no transcript, no token counts
            self.assertIn(f"missing tokens: {k} (cr)", s)
        self.assertIn("missing tokens: o_r_3-c (cp)", s); self.assertIn("missing tokens: o_r_4-c (cp)", s)
        self.assertIn("40 / 0", s)                     # the review pass's tool calls only; the fixture's transcript has none
        self.assertIn("ratio output: 3.00x", s); self.assertIn("ratio cache_read: 3.00x", s)
        put("cr", "sealed_1", {"tokens": {}})
        with _mock.patch.dict(os.environ, {"RB": rb}):
            spec.loader.exec_module(pvb)
            with self.assertRaises(SystemExit) as e, contextlib.redirect_stdout(io.StringIO()):
                pvb.main(["cp", "cr"])
        self.assertIn("sealed", str(e.exception))

    def test_rows_normalise_paths_and_drop_unanchored_items(self):
        rows = self.m.rows([{"file": "/work/repo/src/a.py", "line": 2, "summary": "s", "failure_scenario": "f"},
                            {"file": "./b.py", "line": 1, "summary": "s"}, {"file": "c.py", "line": 0},
                            {"file": "", "line": 3}, {"file": "d.py", "line": True}, "junk"])
        self.assertEqual([(r["file"], r["message"]) for r in rows], [("src/a.py", "[important] s: f"),
                                                                       ("b.py", "[important] s")])

    def test_main_writes_findings_and_review_json_and_exits_3_on_a_limit(self):
        import contextlib, io
        pr = os.path.join(self.t, "pr.json"); json.dump({"title": "t", "body": ""}, open(pr, "w"))
        env = {"RB_PR_JSON": pr, "RB_NWO": "o/r", "RB_PR_NUMBER": "7", "RB_BASE": "b", "RB_HEAD": "h",
               "RB_CONFIG_MODEL": "claude-opus-5-5"}
        keep = os.path.join(self.t, "review.json")
        for name, rc, n in (("ok", 0, 7), ("limit", 3, 0)):
            stream, cfg = self._stage(name)
            buf, err = io.StringIO(), io.StringIO()
            with _mock.patch.dict(os.environ, env), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                self.assertEqual(self.m.main([stream, cfg, keep]), rc)
            doc = json.loads(buf.getvalue())
            self.assertEqual((doc["pr"]["pr_number"], doc["agent"], len(doc["findings"])), (7, "claude-code-review", n))
            self.assertEqual(len(json.load(open(keep))["findings"]), n)
            self.assertRegex(err.getvalue(), r"kept [0-9]+ of [0-9]+ findings")   # rb-run-set.sh's progress grep


class TestDocRefs(unittest.TestCase):
    """--nits: docs and comments outside the diff that name what the change touched (ReviewBench run 3: docs 25.0)."""
    BASE = {
        "pkg/api.py": 'def fetch_items(url, timeout=10):\n    """Fetch items."""\n    return [url, timeout]\n\n\n'
                      'class Client:\n    def connect(self, host):\n        return host\n',
        "pkg/cli.py": 'import os\ndef run_cli(argv):\n    r = os.environ.get("PKG_RETRY_LIMIT")\n'
                      '    if "--max-retries" in argv:\n        pass\n',
        "pkg/other.py": "# uses fetch_items with the default timeout\nfrom .api import fetch_items\nfetch_items('u')\n",
        "README.md": "# pkg\nCall `fetch_items(url, timeout=10)`. Use `--max-retries` or PKG_RETRY_LIMIT.\n",
        "docs/usage.md": "The client's connect(host) method opens a socket.\n",
        "CHANGELOG.md": "- 1.0: fetch_items gains timeout\n",
    }

    def _repo(self, extra=None):
        new = dict(self.BASE)
        new["pkg/api.py"] = new["pkg/api.py"].replace("timeout", "deadline").replace("return host", "return host.strip()")
        new["pkg/cli.py"] = new["pkg/cli.py"].replace("PKG_RETRY_LIMIT", "PKG_RETRIES").replace("--max-retries", "--retries")
        new.update(extra or {})
        d = make_repo(self.BASE, new)
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        return d, files, (lambda p: V.git_blob(d, "HEAD", p))

    def test_touched_names(self):
        from crucible import docrefs
        _d, files, rd = self._repo()
        names = docrefs.touched_names(files, rd)
        self.assertIn("definition", names["fetch_items"])        # signature changed
        self.assertIn("changes inside", names["connect"])        # same hunk, a second function: body changed
        self.assertIn("--max-retries", names)
        self.assertIn("PKG_RETRY_LIMIT", names)
        self.assertIn("run_cli", names)                          # encloses the edited lines
        self.assertIn("timeout", names)                          # a renamed parameter: docs quote the old name
        self.assertNotIn("url", names)                           # unchanged (and short)

    def test_params_with_a_new_default_count_unchanged_ones_dont(self):
        from crucible import docrefs
        self.assertEqual(docrefs._params("def f(self, x: int = 4, *args, timeout: float=1.0, **kw) -> None:"),
                         {"self": "", "x": "4", "args": "", "timeout": "1.0", "kw": ""})
        d = make_repo({"m.py": "def send_mail(to, retries=3, verbose=False):\n    pass\n"},
                      {"m.py": "def send_mail(to, retries=5, verbose=False):\n    pass\n"})
        names = docrefs.touched_names(D.parse(sh(d, "git", "diff", "main..fix") + "\n"), lambda p: V.git_blob(d, "HEAD", p))
        self.assertIn("retries", names)
        self.assertNotIn("verbose", names)
        self.assertNotIn("PKG_RETRIES", names)                   # only removed lines name a flag or variable

    def test_mentions_docs_and_comments_not_history_or_calls(self):
        from crucible import docrefs
        d, files, rd = self._repo()
        lines, names = docrefs.mentions(d, files, rd)
        text = "\n".join(lines)
        self.assertIn("README.md:2:", text)
        self.assertIn("docs/usage.md:1:", text)
        self.assertIn("pkg/other.py:1:", text)                  # a comment in other code
        self.assertNotIn("pkg/other.py:3:", text)               # a call site is not prose
        self.assertNotIn("CHANGELOG.md", text)                  # old entries describe old behaviour on purpose
        note = docrefs.note(lines, names)
        self.assertIn("OUTSIDE this diff", note)
        self.assertEqual(docrefs.note([], names), "")

    def test_comments_in_mts_and_vue_files_are_searched(self):
        from crucible import docrefs
        d, files, rd = self._repo({"web/client.mts": "// fetch_items retries on 503\n",
                                   "web/List.vue": "<script>\n// calls fetch_items with the default timeout\n</script>\n"})
        text = "\n".join(docrefs.mentions(d, files, rd)[0])
        self.assertIn("web/client.mts:1:", text)
        self.assertIn("web/List.vue:2:", text)

    def test_lines_the_change_added_are_left_out(self):
        from crucible import docrefs
        d, files, rd = self._repo({"README.md": "# pkg\nCall `fetch_items(url, deadline=10)`.\n"})
        added = {f["path"]: {n for h in f["hunks"] for k, _t, _o, n in h["lines"] if k == "+"} for f in files}
        lines, _ = docrefs.mentions(d, files, rd, added)
        self.assertFalse([l for l in lines if l.startswith("README.md")], lines)

    def test_a_common_name_is_counted_not_listed(self):
        from crucible import docrefs
        many = "".join(f"connect step {i}\n" for i in range(docrefs.MAX_PER_NAME + 1))
        d, files, rd = self._repo({"docs/many.md": many})
        lines, _ = docrefs.mentions(d, files, rd)
        self.assertFalse([l for l in lines if l.startswith("docs/many.md")])
        self.assertIn("connect (", lines[-1])

    def test_prompt_gets_the_list_only_with_nits(self):
        ch = {"files": ["a.py"], "text": "diff"}
        args = ("o__r", "a" * 40, "b" * 40, ch, "", "", "", "", ["a.py"])
        base = V.review_prompt(*args)
        self.assertEqual(base, V.review_prompt(*args, docs="LIST"))   # cached passes without --nits stay valid
        with_nits = V.review_prompt(*args, nits=True, docs="Docs and comments OUTSIDE this diff: x")
        self.assertTrue(with_nits.rstrip().endswith("OUTSIDE this diff: x"))
        self.assertIn("Docs the change left behind", with_nits)

    def test_where_it_sits_paragraph_only_with_nits(self):
        ch = {"files": ["a.py"], "text": "diff"}
        args = ("o__r", "a" * 40, "b" * 40, ch, "", "", "", "", ["a.py"])
        self.assertNotIn("Where a finding or nit sits", V.review_prompt(*args))
        p = V.review_prompt(*args, nits=True)
        i = p.index("so a later round re-checks it there.")
        self.assertLess(i, p.index("Where a finding or nit sits"))     # right after the base anchoring rule
        self.assertLess(p.index("Where a finding or nit sits"), p.index('Second tier, "nits"'))
        self.assertIn("in addition to, not instead of, a nit on doc text", p)

    def test_docstring_body_lines_and_block_comments_count(self):
        from crucible import docrefs
        d, files, rd = self._repo({
            "pkg/doc.py": 'def flush():\n    """Send all.\n\n    Uses fetch_items for each one.\n    """\n    x = fetch_items\n',
            "pkg/doc.ts": "/**\n Calls fetch_items once.\n */\nconst y = fetch_items;\n"})
        lines, _ = docrefs.mentions(d, files, rd)
        text = "\n".join(lines)
        self.assertIn("pkg/doc.py:4:", text)                    # inside the docstring, no comment marker
        self.assertIn("pkg/doc.ts:2:", text)                    # inside a block comment
        self.assertNotIn("pkg/doc.py:6:", text)                 # code after the docstring closed
        self.assertNotIn("pkg/doc.ts:4:", text)

    def test_prose_spans_are_not_opened_by_a_delimiter_in_a_string_or_line_comment(self):
        from crucible import docrefs
        self.assertEqual(docrefs._py_prose("TRIPLE = '\"\"\"'\ndef send():\n    x = fetch_items(url)\n"), set())
        self.assertEqual(docrefs._py_prose('def f():\n    """one line"""\n    fetch_items()\n'), set())
        self.assertEqual(docrefs._py_prose('def f(:\n    """\n'), set())          # untokenizable: nothing, not all
        self.assertEqual(docrefs._block_prose("// see /* the old way\nfetch_items(a)\n"), set())
        self.assertEqual(docrefs._block_prose('app.use("/api/*", h)\nfetch_items()\n'), set())
        self.assertEqual(docrefs._block_prose("/**\n * fetch_items\n */\ncode()\n"), {2, 3})
        self.assertEqual(docrefs._block_prose('const p = s.replace(/\\/*$/, "");\nfetch_items()\n'), set())   # a regex
        self.assertEqual(docrefs._block_prose("const t = `\n  src/*.js\n`;\nfetch_items()\n"), set())      # a template
        self.assertEqual(docrefs._block_prose("  /* one line */\nfetch_items()\n"), set())
        self.assertEqual(docrefs._block_prose("const ignore = `\n/*\n!/src\n`;\nfetch_items()\n"), set())  # never closed

    def test_a_class_base_is_not_a_parameter(self):
        from crucible import docrefs
        d = make_repo({"m.py": "class Mailbox(BaseStore, metaclass=ABCMeta):\n    pass\n"},
                      {"m.py": "class Mailbox(RedisStore, metaclass=Other):\n    pass\n"})
        names = docrefs.touched_names(D.parse(sh(d, "git", "diff", "main..fix") + "\n"), lambda p: V.git_blob(d, "HEAD", p))
        self.assertIn("Mailbox", names)
        self.assertNotIn("BaseStore", names)
        self.assertNotIn("metaclass", names)

    def test_incremental_round_leaves_out_lines_the_whole_change_added(self):
        # round 2 reviews only the inter-diff, but the README line the PR added in round 1 is still the PR's own
        base = {"m.py": "def send_mail(to, retries=3):\n    pass\n", "README.md": "# m\n"}
        d = make_repo(base, {"m.py": "def send_mail(to, retries=4):\n    pass\n",
                             "README.md": "# m\nsend_mail retries 4 times.\n"})
        sha1 = sh(d, "git", "rev-parse", "HEAD")
        open(os.path.join(d, "m.py"), "w").write("def send_mail(to, retries=5):\n    pass\n")
        sh(d, "git", "commit", "-qam", "five")
        delta = D.parse(sh(d, "git", "diff", f"{sha1}..HEAD") + "\n")
        whole = D.parse(sh(d, "git", "diff", "main..HEAD") + "\n")
        ch = {"files": ["m.py"]}
        self.assertIn("README.md:2:", V.docs_note(d, "HEAD", delta, ch))          # without the whole change: listed
        self.assertEqual(V.docs_note(d, "HEAD", delta, ch, whole), "")          # with it: the PR's own line

    def test_docs_note_never_stops_a_review(self):
        d = tempfile.mkdtemp(prefix="crucible-nogit-")
        self.assertEqual(V.docs_note(d, "HEAD", [{"path": "a.py", "hunks": None}], {"files": ["a.py"]}), "")


class TestCallSites(unittest.TestCase):
    """--nits: call sites outside the diff of a definition whose contract changed (run 3: api-architecture 25.0)."""
    BASE = {
        "pkg/api.py": "class Client:\n    def __init__(self, host, port=80):\n        self.host = host\n\n"
                      "    def ping(self, path):\n        return path\n\n\n"
                      "def fetch_items(url, timeout=10, *, retries=3):\n    return [url, timeout]\n\n\n"
                      "def parse_row(row,\n              sep=\",\"):\n    return row.split(sep)\n\n\n"
                      "def old_helper(value):\n    return value\n",
        "pkg/use.py": "from pkg.api import fetch_items, old_helper, Client\n# fetch_items(url, timeout=5) in a comment\n"
                      "r = fetch_items('u', timeout=5)\nc = Client('h', 8080)\nold_helper(1)\nparse_row('a,b', ';')\n",
        "web.ts": "export function formatDate(d: Date, locale: string = 'en'): string {\n  return '';\n}\n"
                  "export const loadUser = async (id: string, opts?: Opts) => {\n  return id;\n};\n"
                  "export function Badge({ runner, title, className }: Props) {\n  return runner;\n}\n",
        "main.ts": "import { formatDate, loadUser, Badge } from './web';\nformatDate(new Date(), 'fr');\nloadUser('1');\n"
                   "Badge({ runner: 1, title: 'x' });\n",
    }

    def _repo(self, extra=None):
        new = dict(self.BASE)
        new["pkg/api.py"] = (new["pkg/api.py"].replace("host, port=80", "host, *, port=80")
                             .replace("url, timeout=10, *, retries=3", "url, deadline=10, *, retries=3, verbose=False")
                             .replace('sep=","', 'sep="\\t"').replace("def ping(self, path)", "def ping(self, path, extra=None)")
                             .replace("\n\n\ndef old_helper(value):\n    return value\n", "\n"))
        new["web.ts"] = (new["web.ts"].replace("d: Date, locale: string = 'en'", "locale: string, d: Date")
                         .replace("opts?: Opts)", "opts?: Opts, extra?: number)")
                         .replace("{ runner, title, className }", "{ runner, className, iconOnly = false }"))
        new.update(extra or {})
        d = make_repo(self.BASE, new)
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        return d, files

    def _contracts(self, d, files):
        from crucible import callsites
        return callsites.changed_contracts(files, lambda p: V.git_blob(d, "main", p), lambda p: V.git_blob(d, "fix", p))

    def test_breaking_changes_are_found_compatible_ones_are_not(self):
        d, files = self._repo()
        c = {n: why for n, (_p, why) in self._contracts(d, files).items()}
        self.assertIn("timeout removed or renamed", c["fetch_items"])
        self.assertIn("keyword-only", c["Client"])                  # __init__ is filed under its class
        self.assertIn('default of sep ","', c["parse_row"])         # a multi-line definition
        self.assertEqual(c["old_helper"], "removed or renamed")
        self.assertIn("positional order d, locale -> locale, d", c["formatDate"])
        self.assertIn("no longer reads title", c["Badge"])          # an options key dropped; one added is fine
        self.assertNotIn("iconOnly", c["Badge"])
        self.assertNotIn("ping", c)                                 # an optional parameter appended
        self.assertNotIn("loadUser", c)

    def test_param_lists(self):
        from crucible import callsites
        self.assertEqual(callsites._param_list("self, a: int = 4, *args, b=f(1, 2), **kw"),
                         [("a", "pos", "4", None), ("args", "star", None, None), ("b", "kw", "f(1, 2)", None),
                          ("kw", "star", None, None)])
        self.assertEqual(callsites._param_list("{ a, b = 2, ...rest }: P, x?: number")[0][3], {"a", "b", "rest"})
        self.assertEqual(callsites._param_list("x?: number")[0][2], "?")
        self.assertEqual(callsites.breaks(("a, b=1", "int"), ("a, b=1", "str"), ".py"), ["return int -> str"])
        self.assertEqual(callsites.breaks(("a", ""), ("a", "int"), ".py"), [])         # an annotation added
        self.assertEqual(callsites.breaks(("a", ""), ("a, b=2", ""), ".py"), [])
        self.assertEqual(callsites.breaks(("a, b", ""), ("a, b=2", ""), ".py"), [])    # a parameter made optional
        self.assertTrue(callsites.breaks(("a int", ""), ("a int, b int", ""), ".go"))  # no model: any change counts

    def test_a_name_inside_a_keyword_or_receiver_is_still_found(self):
        from crucible import callsites
        self.assertEqual(callsites.signatures("async def sync(a, b):\n    pass\n", "x.py"), {"sync": [("a, b", "")]})
        self.assertIn("sync", callsites.signatures("async function sync(a, b) {\n}\n", "x.js"))
        self.assertEqual(callsites.signatures("func (s *Server) Serve(l net.Listener) error {\n}\n", "x.go"),
                         {"Serve": [("l net.Listener", "error")]})

    def test_split_top_comparisons_and_arrows_are_not_brackets(self):
        from crucible import callsites
        self.assertEqual(callsites._split_top("a = x < 3, b, cc"), ["a = x < 3", "b", "cc"])
        self.assertEqual(callsites._split_top("a=x<3, b, cc"), ["a=x<3", "b", "cc"])        # unspaced: no ">" closes it
        self.assertEqual(callsites._split_top("m: Map<K, V>, f = () => 1, g"), ["m: Map<K, V>", "f = () => 1", "g"])
        self.assertEqual(callsites.breaks(("a = x < 3, b, cc", ""), ("a = x < 3, b, cc", "int"), ".py"), [])

    def test_a_line_with_a_common_and_a_rare_name_is_still_listed(self):
        from crucible import callsites
        d = make_repo({"a.py": "def rebuild_index(x):\n    return x\n\n\ndef shard_map(x):\n    return x\n",
                       "b.py": "from a import rebuild_index, shard_map\n" + "rebuild_index(1)\n" * 9})
        lines, _ = callsites.sites(d, {"rebuild_index": ("a.py", "r"), "shard_map": ("a.py", "r")})
        self.assertIn("b.py:1: from a import rebuild_index, shard_map  [rebuild_index, shard_map]", lines)
        self.assertIn("rebuild_index (10 lines)", lines[-1])

    def test_sites_list_callers_and_imports_not_defs_comments_or_the_prs_own_lines(self):
        from crucible import callsites
        d, files = self._repo({"pkg/new.py": "from pkg.api import fetch_items\nfetch_items('u', deadline=1)\n"})
        added = {f["path"]: {n for h in f["hunks"] for k, _t, _o, n in h["lines"] if k == "+"} for f in files}
        lines, names = callsites.sites(d, self._contracts(d, files), added)
        text = "\n".join(lines)
        for want in ("pkg/use.py:1:", "pkg/use.py:3:", "pkg/use.py:4:", "pkg/use.py:5:", "pkg/use.py:6:",
                     "main.ts:1:", "main.ts:2:", "main.ts:4:"):
            self.assertIn(want, text)
        self.assertNotIn("pkg/use.py:2:", text)                 # a comment
        self.assertNotIn("pkg/api.py", text)                    # the definitions themselves
        self.assertNotIn("pkg/new.py", text)                    # the PR added that caller
        self.assertIn("[fetch_items, old_helper, Client]", text)  # one import line, every name it carries
        note = callsites.note(lines, names)
        self.assertIn("OUTSIDE this diff", note)
        self.assertIn("fetch_items in pkg/api.py", note)
        self.assertEqual(callsites.note([], names), "")

    def test_a_common_name_and_a_moved_function(self):
        from crucible import callsites
        d = make_repo({"a.py": "def install(x):\n    return x\n\n\ndef rebuild_index(x):\n    return x\n",
                       "b.py": "", "c.py": "from a import rebuild_index\nrebuild_index(1)\n"},
                      {"a.py": "", "b.py": "def rebuild_index(x):\n    return x\n"})
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        c = self._contracts(d, files)
        self.assertNotIn("install", c)                           # every pkg.install( would be listed
        self.assertIn("moved to b.py", c["rebuild_index"][1])
        lines, _ = callsites.sites(d, c)
        self.assertIn("c.py:1:", "\n".join(lines))

    def test_a_new_optional_parameter_no_real_call_passes_is_listed(self):
        # run 4 / gimmes #468: check_staleness gained volume_floor=10 and the CLI's call, whose threshold comes from
        # the config, never passes it; only the tests do
        from crucible import callsites
        base = {"stale.py": "def check_staleness(markets, data, threshold=5):\n    return markets\n",
                "cli.py": "from stale import check_staleness\nkept = check_staleness(\n    ms, d,\n"
                          "    threshold=cfg.scanner.cycles,\n)\n",
                "tests/test_stale.py": "from stale import check_staleness\ncheck_staleness([], {}, volume_floor=3)\n"}
        new = dict(base, **{"stale.py": "def check_staleness(markets, data, threshold=5, *, volume_floor: int = 10):\n"
                                        "    return markets\n"})
        d = make_repo(base, new)
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        knobs = {}
        self.assertEqual(callsites.changed_contracts(files, lambda p: V.git_blob(d, "main", p),
                                                     lambda p: V.git_blob(d, "fix", p), knobs), {})
        self.assertEqual(knobs, {"check_staleness": ("stale.py", [("volume_floor", "10", None)], set())})
        sh(d, "git", "checkout", "-q", "fix")
        lines, names = callsites.unpassed(d, knobs)
        self.assertEqual(lines, ["cli.py:2: kept = check_staleness(  [check_staleness]"])   # not the test's call
        self.assertEqual(names, {"check_staleness": ("stale.py", [("volume_floor", "10")])})
        note = V.callers_note(d, "main", "fix", files, {"files": ["stale.py"]})
        self.assertIn("check_staleness in stale.py gained volume_floor (default 10)", note)
        self.assertIn("cli.py:2:", note)
        self.assertEqual(callsites.knobs_note([], {}), "")

    def test_a_new_optional_parameter_a_real_call_passes_is_not_listed(self):
        from crucible import callsites
        knobs = {"fetch_page": ("api.py", [("limit", "10", 1)], set())}
        for call, listed in (("fetch_page(u, limit=5)", False),           # by keyword
                             ("fetch_page(u, 5)", False),                 # by position
                             ("fetch_page(*args)", False),                # a spread: can't tell, so trusted
                             ("fetch_page(u, retry=2)", True),            # another keyword only
                             ("fetch_page(u)", True)):
            d = make_repo({"api.py": "def fetch_page(url, limit=10, retry=1):\n    return url\n",
                           "use.py": f"# fetch_page(u) in a comment\nr = {call}\n"})
            lines, _ = callsites.unpassed(d, knobs)
            self.assertEqual(bool(lines), listed, call)
        d = make_repo({"api.py": "def fetch_page(url, limit=10):\n    return url\n",
                       "tests/test_api.py": "fetch_page(u)\n"})
        self.assertEqual(callsites.unpassed(d, knobs), ([], {}))           # no real call at all: nothing to wire
        self.assertEqual(callsites.new_optional(("a, b", ""), ("a, b, c=1, *rest, d?: number", "")),
                         [("c", "1", 2), ("d", "?", None)])
        self.assertEqual(callsites.new_optional(("a", ""), ("a, b", "")), [])  # new required: breaks() lists it
        d = make_repo({"lib.py": "def fetch_report(a, timeout=5, retries=3):\n    return a\n"},
                      {"lib.py": "def fetch_report(a, wait=5, retries=3, limit=10):\n    return a\n"})
        knobs2 = {}
        callsites.changed_contracts(D.parse(sh(d, "git", "diff", "main..fix") + "\n"), lambda p: V.git_blob(d, "main", p),
                                    lambda p: V.git_blob(d, "fix", p), knobs2)
        self.assertEqual(knobs2, {"fetch_report": ("lib.py", [("limit", "10", 3)], {"timeout"})})  # wait: a rename
        rename = {"fetch_report": ("lib.py", [("wait", "5", 1)], {"timeout"})}
        for call, listed in (("fetch_report(1, timeout=9)", False),     # broken, not defaulted: breaks() lists it
                             ("fetch_report(1)", True)):
            d = make_repo({"lib.py": "def fetch_report(a, wait=5):\n    return a\n", "app.py": f"{call}\n"})
            self.assertEqual(bool(callsites.unpassed(d, rename)[0]), listed, call)
        d = make_repo({"api.py": 'def fetch_page(url, limit=10):\n    """Fetch one page.\n\n'
                                 '    page = fetch_page(u, limit=5)\n    """\n    return url\n',
                       "use.py": "r = fetch_page(u)\n"})
        lines, _ = callsites.unpassed(d, knobs)                            # the docstring's example is no call
        self.assertEqual(lines, ["use.py:1: r = fetch_page(u)  [fetch_page]"])

    def test_a_new_optional_parameter_in_typescript(self):
        from crucible import callsites
        self.assertEqual(callsites.new_optional(("url: string", ""), ("url: string, limit?: number", "")),
                         [("limit", "?", 1)])
        knobs = {"fetchPage": ("api.ts", [("limit", "?", 1)], set())}
        for call, listed in (("fetchPage<Row>(u)", True), ("fetchPage(u, 5)", False), ("fetchPage(...args)", False),
                             ("fetchPage(\n  `${base}/x`,\n  { limit },\n)", False)):
            d = make_repo({"api.ts": "export function fetchPage(url: string, limit?: number) {\n  return url;\n}\n",
                           "use.ts": f"import {{ fetchPage }} from './api';\nconst r = {call};\n"})
            lines, _ = callsites.unpassed(d, knobs)
            self.assertEqual(bool(lines), listed, call)

    def test_unpassed_splits_each_file_once(self):
        # self-review: re-splitting the file for every hit made 20000 calls take 5 s
        from crucible import callsites
        from unittest import mock
        d = make_repo({"m.py": "".join(f"x{i} = fetch_page(i)\n" for i in range(500))})
        seen = []
        real = callsites._call_args
        with mock.patch.object(callsites, "_call_args", side_effect=lambda ls, *a: seen.append(id(ls)) or real(ls, *a)):
            callsites.unpassed(d, {"fetch_page": ("api.py", [("limit", "10", 1)], set())})
        self.assertEqual((len(seen), len(set(seen))), (500, 1))

    def test_callers_note_whole_change_and_never_stops_a_review(self):
        d, files = self._repo()
        note = V.callers_note(d, "main", "fix", files, {"files": ["pkg/api.py"]})
        self.assertIn("pkg/use.py:3:", note)
        self.assertNotIn("main.ts", note)                        # web.ts is another pass's file
        from unittest import mock
        with mock.patch.object(V.callsites, "sites", side_effect=OSError("git grep failed")):
            self.assertEqual(V.callers_note(d, "main", "fix", files, {"files": ["pkg/api.py"]}), "")

    def test_a_ruby_body_edit_is_not_a_contract_change(self):
        from crucible import callsites
        old = "class A\n  def compute_total(a, b)\n    x = 1\n  end\nend\n"
        self.assertEqual(callsites.signatures(old, "a.rb"), {"compute_total": [("a, b", "")]})
        d = make_repo({"a.rb": old}, {"a.rb": old.replace("x = 1", "x = 2")})
        self.assertEqual(self._contracts(d, D.parse(sh(d, "git", "diff", "main..fix") + "\n")), {})
        self.assertEqual(callsites.signatures("def f(a) -> Dict[\n    str, int]:\n    pass\n", "a.py")["f"],
                         [("a", "Dict[ str, int]")])                         # a multi-line return annotation
        self.assertEqual(callsites.signatures("def compute_total(a) # note\n  1\nend\n", "a.rb")["compute_total"],
                         [("a", "")])

    def test_multi_line_imports_and_names_past_the_cap(self):
        from crucible import callsites
        d = make_repo({"a.py": "def rebuild_index(x):\n    return x\n",
                       "b.py": "from a import (\n    other,\n    rebuild_index,\n)\n",
                       "c.ts": "import {\n  rebuild_index as ri,\n} from './a';\n"})
        # nine changed contracts, and only the shortest name has callers: it is still searched and listed
        names = {f"long_name_{i:02d}_without_callers": ("a.py", "r") for i in range(callsites.MAX_NAMES)}
        lines, picked = callsites.sites(d, dict(names, rebuild_index=("a.py", "removed or renamed")))
        self.assertIn("b.py:3: rebuild_index,  [rebuild_index]", lines)
        self.assertIn("c.ts:2: rebuild_index as ri,  [rebuild_index]", lines)
        self.assertNotIn("b.py:2", "\n".join(lines))
        self.assertEqual(list(picked), ["rebuild_index"])
        # more names with callers than the cap: the shortest are named, not dropped
        many = "".join(f"def caller_fn_{i:02d}(x):\n    return x\n" for i in range(callsites.MAX_NAMES + 1))
        d2 = make_repo({"a.py": many, "b.py": "".join(f"caller_fn_{i:02d}(1)\n" for i in range(callsites.MAX_NAMES + 1))})
        lines, picked = callsites.sites(d2, {f"caller_fn_{i:02d}": ("a.py", "r") for i in range(callsites.MAX_NAMES + 1)})
        self.assertEqual(len(picked), callsites.MAX_NAMES + 1)                 # 8 listed, the 9th named
        self.assertEqual(lines[-1], f"(more changed contracts with callers, not listed: caller_fn_{callsites.MAX_NAMES:02d})")

    def test_search_is_bounded_and_common_names_take_no_slot(self):
        import time
        from unittest import mock
        from crucible import callsites
        names = {f"contract_{i:03d}": ("a.py", "r") for i in range(300)}
        hits = [("b.py", k, f"contract_{k % 300:03d}(1) + contract_{(k + 1) % 300:03d}(2)") for k in range(1, 40001)]
        with mock.patch.object(callsites, "_grep", return_value=hits), \
                mock.patch.object(callsites, "_in_prose", return_value=set()):
            t0 = time.monotonic()
            lines, picked = callsites.sites("/nonexistent", names)
            self.assertLess(time.monotonic() - t0, 5)                 # was 43 s before names were looked up per line
        # every searched name has > MAX_PER_NAME sites: counted, and still named in the note's header
        self.assertTrue(any(l.startswith("(too many to list; search them: contract_000") for l in lines))
        self.assertEqual(lines[-1], "(changed contracts not searched for callers: contract_064, contract_065, contract_066,"
                         " contract_067, contract_068, contract_069, contract_070, contract_071, contract_072, contract_073,"
                         " contract_074, contract_075, contract_076, contract_077, contract_078, contract_079, contract_080,"
                         " contract_081, contract_082, contract_083 and 216 more)")
        self.assertIn("contract_000 in a.py: r", callsites.note(lines, picked))
        self.assertNotIn("HEAD: .", callsites.note(lines, picked))
        d = make_repo({"b.py": "noisy_name(1)\n" * 9 + "quiet_name(1)\n"})
        lines, picked = callsites.sites(d, {"noisy_name": ("a.py", "r"), "quiet_name": ("a.py", "r")})
        self.assertEqual(list(picked), ["quiet_name", "noisy_name"])
        self.assertIn("b.py:10: quiet_name(1)  [quiet_name]", lines)

    def test_a_counted_only_result_still_names_its_contract(self):
        from crucible import callsites
        d = make_repo({"b.py": "noisy_name(1)\n" * 9})
        lines, names = callsites.sites(d, {"noisy_name": ("a.py", "removed or renamed")})
        self.assertEqual(lines, ["(too many to list; search them: noisy_name (9 lines))"])
        self.assertIn("HEAD: noisy_name in a.py: removed or renamed.", callsites.note(lines, names))

    def test_the_line_cap_says_how_many_it_cut(self):
        from crucible import callsites
        names = {f"helper_fn_{i}": ("a.py", "r") for i in range(5)}
        body = "".join(f"helper_fn_{i}({j})\n" for i in range(5) for j in range(7))
        lines, _ = callsites.sites(make_repo({"b.py": body}), names)
        self.assertEqual(lines[callsites.MAX_LINES], f"({35 - callsites.MAX_LINES} more lines not listed)")



class TestReportSummary(unittest.TestCase):
    """The reviewer's summary predates verification; its finding tally gives way to the kept list (DRG-105)."""

    def test_stale_tally_sentence_replaced_by_kept_findings(self):
        kept = [{"severity": "low"}, {"severity": "medium"}]
        out = V.reviewer_summary(["The one-line fix is correct. The style matches the file (tabs, padded blocks). "
                                  "The only finding is a low-severity PR description format point."], kept)
        self.assertEqual(out, "The one-line fix is correct. The style matches the file (tabs, padded blocks). "
                              "2 findings kept (1 medium, 1 low).")
        self.assertEqual(V.reviewer_summary(["Correct.", "No issues found beyond style."], []), "Correct. No findings kept.")
        self.assertEqual(V.reviewer_summary(["Two findings are medium."], kept[:1]), "1 finding kept (1 low).")
        self.assertEqual(V.reviewer_summary(["The only issue is a low-severity PR description format point."], kept[1:]),
                         "1 finding kept (1 medium).")
        # a pass summary without a full stop stays apart from the next pass's tally
        self.assertEqual(V.reviewer_summary(["a looks fine", "The only finding is low."], kept[1:]),
                         "a looks fine 1 finding kept (1 medium).")

    def test_summary_without_a_tally_is_untouched(self):
        for text in ("The parser drops one token per line, so `split()` is the right call.",
                     "The finding at line 42 is the only real risk.", "The main finding is that the parser has no test.",
                     "It fixes one issue in the parser.", "The issue at line 42 is the only real risk.",
                     "At line 42 the issue is a missing null check.", "The original issue was a low-memory crash on Android.",
                     ""):
            self.assertEqual(V.reviewer_summary([text] if text else [], [{"severity": "low"}]), text)

class TestLensMode(unittest.TestCase):
    """--lens (2026-11-17, for use as one lens inside another reviewer): code findings only, stable ids, no draft or
    temp paths; the small tier caps small changes; ai_attribution: expected silences attribution items."""

    def _repo(self, d, body_lines=2):
        repo = os.path.join(d, "r")
        os.makedirs(os.path.join(repo, "src"))
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
        w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
        g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); g("add", "-A"); g("commit", "-qm", "base")
        g("checkout", "-qb", "x")
        w("src/a.js", "export const a = 1;\n" + "".join(f"export const v{i} = {i};\n" for i in range(body_lines)) +
          "export function f(xs) { console.log(xs); return xs[xs.length]; }\n")
        g("commit", "-qam", "add f\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
        draft = os.path.join(d, "scratch", "PR_DRAFT.md")
        os.makedirs(os.path.dirname(draft)); open(draft, "w").write("Fix f\n\n🤖 Generated with Claude Code\n")
        return repo, draft

    def _run(self, d, repo, logs=None, **kw):
        home, prompts, budgets = os.path.join(d, "home"), [], []

        def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
            prompts.append(prompt); budgets.append(budget.limit if budget is not None else None)
            if "findings" in schema["properties"]:
                return {"summary": "s", "findings": [
                    {"severity": "important", "file": "src/a.js", "line": 3, "title": "f reads past the end",
                     "problem": "xs[xs.length]", "caused_by_this_change": True, "reachable_in_real_use": True,
                     "wrong_if": "the index is\n  below length", "fix": "length - 1"},
                    {"severity": "low", "file": "PR_DRAFT.md", "line": 1, "title": "PR description: no testing evidence",
                     "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True,
                     "wrong_if": "w", "fix": "x"},
                    {"severity": "low", "file": "/tmp/scratch/PR_DRAFT.md", "line": 1, "title": "body too long",
                     "problem": "p", "caused_by_this_change": True, "reachable_in_real_use": True,
                     "wrong_if": "w", "fix": "x"}]}, 0.01
            return {"keep": True, "severity": "important" if "past the end" in prompt else "low", "method": "read",
                    "actions": "read", "evidence": "seen", "confidence": "high"}, 0.001
        olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"))
        V.HOME = U.HOME = home
        os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
        V.claude = fake
        try:
            dd = V.run_review(repo, "main", skip_checks=True, log=logs.append if logs is not None else lambda *_: None, **kw)
            return dd, prompts, budgets
        finally:
            V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
            if olds[3] is None:
                os.environ.pop("CRUCIBLE_CACHE", None)
            else:
                os.environ["CRUCIBLE_CACHE"] = olds[3]

    def test_lens_keeps_code_findings_only_with_stable_ids(self):
        with tempfile.TemporaryDirectory() as d:
            repo, draft = self._repo(d)
            dd, prompts, _ = self._run(d, repo, draft=draft, lens=True)
            lj = U.read_json(os.path.join(dd, "lens.json"))
            self.assertEqual(lj["status"], "done", lj.get("reason"))
            files = [f["file"] for f in lj["findings"]]
            self.assertEqual(files, ["src/a.js"])                       # no draft, temp or debug-scanner rows
            f = lj["findings"][0]
            self.assertTrue(re.fullmatch(r"CL-[0-9a-f]{12}", f["id"]))
            self.assertEqual(f["id"], V.lens_id({"file": "src/a.js", "line": 3, "title": "f  reads past the END"}))
            self.assertEqual(f["wrong_if"], "the index is below length")  # one line
            self.assertNotIn("Fix f", prompts[0])                       # the draft is never shown to the reviewer
            self.assertIn("one lens inside another reviewer", prompts[0])
            self.assertNotIn("House style.", prompts[0])

    def test_lens_json_fails_when_no_changed_file_was_reviewed(self):
        """GitHub #2: every pass failed (an old CLI refused the model), yet lens.json said done with 0 rows and the CLI
        exited 0, the same as a clean change. Now it is failed, with the coverage and the pass's reason."""
        why = "model call failed: API Error: 400 Claude Code 2.1.285 does not support this model"
        rec = {"status": "done", "findings": [], "coverage": {
            "files": 3, "reviewed": 0, "missing": ["a.js", "b.js", "c.js"], "complete": False,
            "chunks": [{"files": ["a.js", "b.js", "c.js"], "status": "failed", "reason": why}]}}
        lj = V.lens_findings(rec, "/repo")
        self.assertEqual(lj["status"], "failed")
        self.assertIn("no changed file was reviewed", lj["reason"]); self.assertIn("2.1.285", lj["reason"])
        self.assertEqual((lj["files"], lj["reviewed"], lj["missing"], lj["failed_reason"]), (3, 0, 3, why))
        # an incremental round: an untouched file is carried as reviewed, but the changed file's only pass failed
        inc = {"status": "done", "findings": [], "coverage": {
            "files": 3, "reviewed": 2, "missing": ["b.js"], "complete": False,
            "chunks": [{"files": ["b.js"], "status": "failed", "reason": why}]}}
        self.assertEqual(V.lens_findings(inc, "/repo")["status"], "failed")
        # a partly reviewed change stays done but says what it missed
        rec["coverage"].update(reviewed=2, missing=["c.js"],
                               chunks=[{"files": ["a.js", "b.js"], "status": "reviewed"},
                                       {"files": ["c.js"], "status": "failed", "reason": why}])
        lj = V.lens_findings(rec, "/repo")
        self.assertEqual((lj["status"], lj["complete"], lj["reviewed"], lj["missing"]), ("done", False, 2, 1))
        # a change with no code files to review (docs only) is a clean done
        lj = V.lens_findings({"status": "done", "findings": [], "coverage": {"files": 0, "reviewed": 0,
                                                                            "missing": [], "complete": True}}, "/repo")
        self.assertEqual((lj["status"], lj["failed_reason"]), ("done", None))

    def test_a_plain_rounds_draft_finding_never_reaches_lens_json(self):
        with tempfile.TemporaryDirectory() as d:
            repo, _ = self._repo(d)
            open(os.path.join(repo, "PR_BODY.md"), "w").write("Fix f\n")
            rows = V.lens_findings({"findings": [
                {"file": "PR_BODY.md", "line": 1, "title": "missing testing evidence", "source": "review"},
                {"file": "src/a.js", "line": 3, "title": "Debug statement left in", "source": "scanner"},
                {"file": "src/a.js", "line": 3, "title": "f reads past the end", "source": "review"}]},
                repo, tracked={"src/a.js"})["findings"]
            self.assertEqual([r["title"] for r in rows], ["f reads past the end"])

    def test_lens_and_plain_reviews_dont_reuse_each_other(self):
        self.assertEqual(V.stale_inputs({"status": "done", "inputs": {"base": "b", "draft": None, "draft_sha": None}},
                                        {"base": "b", "draft": None, "draft_sha": None, "lens": True}),
                         "lens mode on since its last review")

    def test_small_tier_caps_the_budget_and_skips_the_sweep(self):
        with tempfile.TemporaryDirectory() as d:
            repo, _ = self._repo(d)
            dd, _, budgets = self._run(d, repo, lens=True, budget_usd=5.0, nits=True)
            rec = U.read_json(os.path.join(dd, "review.json"))
            self.assertEqual(rec["small_tier"]["budget_usd"], V.SMALL_BUDGET_USD)
            self.assertEqual(rec["nit_sweep"], {"skipped": "small tier"})
            self.assertTrue(all(b == V.SMALL_BUDGET_USD for b in budgets))

    def test_small_tier_leaves_big_changes_alone(self):
        with tempfile.TemporaryDirectory() as d:
            repo, _ = self._repo(d, body_lines=V.SMALL_LINES + 5)
            dd, _, budgets = self._run(d, repo, lens=True, budget_usd=5.0)
            rec = U.read_json(os.path.join(dd, "review.json"))
            self.assertNotIn("small_tier", rec)
            self.assertEqual(budgets[0], 5.0)

    def test_author_flag_takes_several_models_by_family_or_id(self):
        self.assertEqual(V.parse_authors("opus, sonnet"), {"claude-opus-5-5", "claude-sonnet-5-5"})
        self.assertEqual(V.parse_authors("Claude-Opus-5-5"), {"claude-opus-5-5"})
        self.assertEqual(V.parse_authors("Fable claude-x-9"), {"claude-fable-5-2", "claude-x-9"})
        self.assertEqual(V.parse_authors(None), set())
        self.assertEqual(V.unknown_authors(V.parse_authors("opsu,sonnet,claude-x-9")), ["opsu"])
        with tempfile.TemporaryDirectory() as d:
            repo, _ = self._repo(d)
            base = sh(repo, "git", "merge-base", "main", "HEAD")
            with _mock.patch.dict(os.environ, {"CRUCIBLE_REVIEW_MODEL": "", "CRUCIBLE_VERIFY_MODEL": ""}):
                rv, vf, au = V.choose_models(repo, base, "opus,sonnet")
            self.assertEqual((rv, au), ("claude-fable-5-2", ["claude-opus-5-5", "claude-sonnet-5-5"]))

    def test_a_rerun_with_a_new_author_rereviews(self):
        """The thin-checkout note says to pass --author; on the same commit that must not return the cached verdict."""
        prev = {"status": "done", "inputs": V.review_inputs(".", "b", lens=True)}
        self.assertIsNone(V.stale_inputs(prev, V.review_inputs(".", "b", lens=True)))
        self.assertIn("--author", V.stale_inputs(prev, V.review_inputs(".", "b", lens=True, author="opus")))
        prev["inputs"] = V.review_inputs(".", "b", lens=True, author="sonnet,opus")
        self.assertIsNone(V.stale_inputs(prev, V.review_inputs(".", "b", lens=True, author="opus sonnet")))

    def test_thin_checkout_is_recorded_with_what_it_lacks(self):
        """A scratch repo of the base tree and the head tree (as the peer reviewer builds for its crucible lens) has no PR
        trailers or draft. The review says so; --author and a draft clear it; a base with history records nothing."""
        with tempfile.TemporaryDirectory() as d:
            repo, draft = self._repo(d)       # base is the repo's root commit; the trailer names no model family
            logs = []
            dd, _, _ = self._run(d, repo, logs=logs, lens=True)
            self.assertEqual(len([m for m in logs if "thin checkout" in m]), 1)
            thin = U.read_json(os.path.join(dd, "review.json"))["thin_repo"]
            self.assertEqual(thin["commits"], 1)
            self.assertEqual(len(thin["missing"]), 1); self.assertIn("--author", thin["missing"][0])
            # a plain round without a draft also misses the PR description
            dd, _, _ = self._run(d, repo, author="opus")
            self.assertEqual([m.split(" (")[0] for m in U.read_json(os.path.join(dd, "review.json"))["thin_repo"]["missing"]],
                             ["PR description"])
            # --author and --draft together: nothing missing, nothing recorded
            logs = []
            dd, _, _ = self._run(d, repo, logs=logs, author="opus", draft=draft)
            self.assertNotIn("thin_repo", U.read_json(os.path.join(dd, "review.json")))
            self.assertEqual([m for m in logs if "thin checkout" in m or "not a model family" in m], [])
            logs = []
            self._run(d, repo, logs=logs, author="opsu", draft=draft)     # a typo gets a note, and isn't an author gap
            self.assertEqual(len([m for m in logs if "--author opsu is not a model family" in m]), 1)
        with tempfile.TemporaryDirectory() as d:
            repo, _ = self._repo(d)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
            g("checkout", "-q", "main"); open(os.path.join(repo, "src", "b.js"), "w").write("export const b = 0;\n")
            g("add", "-A"); g("commit", "-qm", "b"); g("checkout", "-q", "x"); g("rebase", "-q", "main")
            logs = []
            dd, _, _ = self._run(d, repo, logs=logs, lens=True)     # same change and no author, but the base has a parent
            self.assertNotIn("thin_repo", U.read_json(os.path.join(dd, "review.json")))
            self.assertEqual([m for m in logs if "thin checkout" in m], [])

    def test_small_tier_flag_and_env(self):
        self.assertFalse(V.small_tier_enabled(None, False))
        self.assertTrue(V.small_tier_enabled(None, True))
        self.assertFalse(V.small_tier_enabled(False, True))
        with _mock.patch.dict(os.environ, {"CRUCIBLE_SMALL_TIER": "1"}):
            self.assertTrue(V.small_tier_enabled(None, False))
        with _mock.patch.dict(os.environ, {"CRUCIBLE_SMALL_TIER": "0"}):
            self.assertFalse(V.small_tier_enabled(None, True))

    def test_attribution_expected_silences_style_and_readiness(self):
        text = "Fix f\n\n🤖 Generated with Claude Code\n"
        hits = [f for f in S.check(".", "HEAD", [], "PR_DRAFT.md", text, {}) if "attribution" in f["title"]]
        self.assertEqual(len(hits), 1)
        self.assertEqual([f for f in S.check(".", "HEAD", [], "PR_DRAFT.md", text, {}, attribution_ok=True)
                          if "attribution" in f["title"]], [])
        with _mock.patch.dict(os.environ, {"CRUCIBLE_AI_ATTRIBUTION": "expected"}):
            self.assertTrue(U.attribution_expected())
        with tempfile.TemporaryDirectory() as d:
            repo, _ = self._repo(d)
            base = sh(repo, "git", "merge-base", "main", "HEAD")
            self.assertEqual(R.commit_attribution(repo, base)["status"], "warn")
            with _mock.patch.dict(os.environ, {"CRUCIBLE_AI_ATTRIBUTION": "expected"}):
                self.assertEqual(R.commit_attribution(repo, base)["status"], "na")
        proj = "o__attr"
        os.makedirs(U.project_dir(proj), exist_ok=True)
        U.write_json(os.path.join(U.project_dir(proj), "config.json"), {"ai_attribution": "expected"})
        with _mock.patch.dict(os.environ, {"CRUCIBLE_AI_ATTRIBUTION": ""}):
            self.assertTrue(U.attribution_expected(proj))
            self.assertFalse(U.attribution_expected("o__other"))


class TestDemo(unittest.TestCase):
    """`crucible demo`: the README's quickstart quotes a recorded review of this exact repo."""

    def test_demo_repo_matches_the_readme(self):
        from crucible import demo
        d = demo.make(os.path.join(tempfile.mkdtemp(), "crucible-demo"))
        self.assertEqual(sh(d, "git", "rev-parse", "--abbrev-ref", "HEAD"), demo.BRANCH)
        head = sh(d, "git", "rev-parse", "HEAD")
        self.assertEqual(sh(d, "git", "merge-base", "main", "HEAD"), sh(d, "git", "rev-parse", "main"))
        readme = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md"), encoding="utf-8").read()
        base = sh(d, "git", "rev-parse", "main")
        self.assertIn(f"HEAD {head[:10]} vs main (merge-base {base[:10]})", readme)   # same commits on every machine
        self.assertEqual(sh(d, "git", "status", "--porcelain", "--untracked-files=no"), "")
        self.assertTrue(os.path.isfile(os.path.join(d, "PR_DRAFT.md")))
        r = subprocess.run([sys.executable, "-B", "-m", "unittest", "-q"], cwd=d, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)                 # its own test passes...
        r = subprocess.run([sys.executable, "-B", "-c", "from shelf import page_count; print(page_count(list(range(45))))"],
                           cwd=d, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "2")                     # ...and the planted bug is there (3 pages needed)

    def test_same_commits_whatever_the_git_environment(self):
        from unittest import mock
        from crucible import demo
        clean = sh(demo.make(os.path.join(tempfile.mkdtemp(), "a")), "git", "rev-parse", "HEAD")
        hooks, template, attrs = tempfile.mkdtemp(), tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "attributes")
        os.makedirs(os.path.join(template, "info"))
        for a in (attrs, os.path.join(template, "info", "attributes")):     # a clean filter rewrites every blob
            with open(a, "w") as f:
                f.write("* filter=shout\n")
        for h, body in (("prepare-commit-msg", 'echo "Ticket: X-1" >> "$1"'), ("post-checkout", "exit 1")):
            with open(os.path.join(hooks, h), "w") as f:
                f.write(f"#!/bin/sh\n{body}\n")
            os.chmod(os.path.join(hooks, h), 0o755)
        env = {"GIT_AUTHOR_NAME": "someone", "GIT_COMMITTER_EMAIL": "x@y.z", "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
               "GIT_DIR": os.path.join(tempfile.mkdtemp(), "elsewhere"), "GIT_CONFIG_COUNT": "7",
               "GIT_CONFIG_KEY_0": "init.defaultObjectFormat", "GIT_CONFIG_VALUE_0": "sha256",
               "GIT_CONFIG_KEY_1": "i18n.commitEncoding", "GIT_CONFIG_VALUE_1": "ISO-8859-1",
               "GIT_CONFIG_KEY_2": "core.hooksPath", "GIT_CONFIG_VALUE_2": hooks,
               "GIT_CONFIG_KEY_3": "core.autocrlf", "GIT_CONFIG_VALUE_3": "true",
               "GIT_CONFIG_KEY_4": "init.templateDir", "GIT_CONFIG_VALUE_4": template,
               "GIT_CONFIG_KEY_5": "core.attributesFile", "GIT_CONFIG_VALUE_5": attrs,
               "GIT_CONFIG_KEY_6": "filter.shout.clean", "GIT_CONFIG_VALUE_6": "tr a-z A-Z"}
        with mock.patch.dict(os.environ, env):
            d = demo.make(os.path.join(tempfile.mkdtemp(), "b"))
        self.assertEqual(sh(d, "git", "rev-parse", "HEAD"), clean)

    def test_refuses_a_non_empty_dir(self):
        from crucible import cli
        d = tempfile.mkdtemp()
        open(os.path.join(d, "x"), "w").close()
        with self.assertRaises(SystemExit) as e:
            cli.main(["demo", d])
        self.assertIn("not empty", str(e.exception.code))


class TestAction(unittest.TestCase):
    """The GitHub Action's two scripts: the dry-run stand-in for `claude -p` and the comment builder."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _load(self, name, path):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader(name, os.path.join(self.ROOT, "action", path))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        loader.exec_module(m)
        return m

    def test_dry_run_answers_every_schema_crucible_sends(self):
        fake = self._load("claude_dry_run", "claude-dry-run")
        diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -3,2 +3,3 @@ def f():\n     a = 1\n-    b = 2\n+    b = 3\n"
        r = fake.answer(V.FINDINGS_SCHEMA, diff)
        self.assertEqual([(f["file"], f["line"], f["severity"]) for f in r["findings"]], [("x.py", 4, "low")])
        for schema in (V.FINDINGS_SCHEMA, V.VERIFY_SCHEMA, V.VERIFY_SITES_SCHEMA, V.NIT_VERDICTS_SCHEMA, V.SWEEP_SCHEMA):
            out = fake.answer(schema, diff)
            self.assertTrue(set(schema.get("required", [])) <= set(out), schema.get("required"))
        self.assertTrue(fake.answer(V.VERIFY_SCHEMA, "")["keep"])
        self.assertEqual(fake.answer(V.FINDINGS_SCHEMA, "no diff here")["findings"], [])

    def test_dry_run_review_end_to_end(self):
        """The real subprocess path (util.claude) against the stand-in: a finding is raised, verified and reported."""
        from crucible import demo
        from unittest import mock
        b = tempfile.mkdtemp()
        shutil.copy(os.path.join(self.ROOT, "action", "claude-dry-run"), os.path.join(b, "claude"))
        os.chmod(os.path.join(b, "claude"), 0o755)
        d = demo.make(os.path.join(tempfile.mkdtemp(), "demo"))
        with mock.patch.dict(os.environ, {"PATH": b + os.pathsep + os.environ["PATH"], "CRUCIBLE_HOME": tempfile.mkdtemp()}):
            out = U.read_json(os.path.join(V.run_review(d, "main", offline=True, no_exec=True, log=lambda *_: None),
                                           "review.json"))
        self.assertEqual(out["status"], "done", out.get("reason"))
        self.assertEqual([(f["file"], f["title"]) for f in out["findings"]], [("shelf.py", "[dry run] placeholder finding")])
        self.assertEqual(out["coverage"]["reviewed"], out["coverage"]["files"])

    def test_comment_post_updates_its_own_comment_and_skips_a_stale_run(self):
        c = self._load("action_comment_post", "comment.py")
        calls = []
        pages = [[{"id": 1, "body": "unrelated", "user": {"type": "Bot"}},
                  {"id": 2, "body": c.MARKER + " quoted by a person", "user": {"type": "User"}}],
                 [{"id": 3, "body": c.MARKER + " old report", "user": {"type": "Bot"}}]]

        def gh(*args, data=None):
            calls.append((args[0], args[1:], data))
            if args[0].endswith("/pulls/7"):
                return {"head": {"sha": "new"}}
            if "comments?" in args[0]:
                return pages
            return {"html_url": "https://github.com/o/r/pull/7#issuecomment-9"}
        c.gh = gh
        self.assertEqual(c.post("B", "o/r", "7", head="new"), "https://github.com/o/r/pull/7#issuecomment-9")
        self.assertEqual(calls[-1], ("repos/o/r/issues/comments/3", ("-X", "PATCH"), {"body": "B"}))
        pages[1].clear()                                             # no bot comment with the marker: create one
        c.post("B", "o/r", "7")
        self.assertEqual(calls[-1], ("repos/o/r/issues/7/comments", ("-X", "POST"), {"body": "B"}))
        calls.clear()
        self.assertEqual(c.post("B", "o/r", "7", head="old"), "")    # a newer push is being reviewed
        self.assertEqual([a for a, _, _ in calls], ["repos/o/r/pulls/7"])

    def test_comment_body(self):
        c = self._load("action_comment", "comment.py")
        report = "# crucible · o/r @ abc\n\n**Verdict: NOT_GREEN**\n\nkey sk-ant-SECRET123 quoted\n(report: /home/runner/x/report.md)\n"
        body = c.build(report, "0123456789abcdef", dry_run=True, secrets=["sk-ant-SECRET123", "", "short"],
                       verdict="NOT_GREEN")
        self.assertTrue(body.startswith(c.MARKER))                   # how a later run finds the comment to update
        self.assertIn("`0123456789`: **NOT_GREEN** (dry run", body)
        self.assertNotIn("SECRET123", body)
        self.assertNotIn("/home/runner", body)
        merged = c.build(report, "a" * 40, reviewed="b" * 40)
        self.assertIn("`aaaaaaaaaa` (reviewed as its merge into the base, `bbbbbbbbbb`", merged)
        self.assertNotIn("merge into", c.build(report, "a" * 40, reviewed="a" * 40))
        big = c.build("x" * 200000, "0" * 40)
        self.assertLessEqual(len(big), c.LIMIT)
        self.assertIn("[cut:", big)
        self.assertTrue(big.rstrip().endswith("</details>"))


class TestDoctor(unittest.TestCase):
    """`crucible doctor` on a machine described by fakes: what's missing, and the exit code."""
    HELP = "Usage: claude [options]\n" + " ".join(["--json-schema", "--setting-sources", "--strict-mcp-config",
                                                  "--no-session-persistence", "--effort", "--max-budget-usd",
                                                  "--permission-mode"])

    def _run(self, answers):
        def run(cmd, env=None, timeout=30):
            return answers.get(" ".join(cmd), (127, ""))
        return run

    def _rows(self, answers, have=("git", "claude", "gh"), env=None):
        from crucible import doctor
        return {w: (s, d) for s, w, d in doctor.check(run=self._run(answers), which=lambda p: f"/bin/{p}" if p in have else None,
                                                     env=env or {}, home=tempfile.mkdtemp())}

    GOOD = {"git --version": (0, "git version 2.56.0"), "git config user.name": (0, "A\n"),
            "git config user.email": (0, "a@b.c\n"), "claude --version": (0, "2.1.337 (Claude Code)\n"),
            "claude auth status": (0, '{"loggedIn": true, "authMethod": "claude.ai"}'), "gh auth status": (0, "")}

    def test_everything_present(self):
        rows = self._rows(dict(self.GOOD, **{"claude --help": (0, self.HELP)}))
        self.assertEqual({w for w, (s, _) in rows.items() if s != "ok"}, set(), rows)
        self.assertIn("2.1.337", rows["Claude Code CLI"][1])

    def test_cli_that_misprices_fable_is_a_warning(self):
        """2.1.319 runs Fable at a quarter to half of its list price (eval/NOTES 2026-12-06), so reported cost and
        --budget run low; 2.1.321 is the first at list. Either side of both floors, and the Action's 2.1.325 pin."""
        for ver, state, says in (("2.1.289", "warn", "move to Opus"), ("2.1.290", "warn", "--budget"),
                                 ("2.1.319", "warn", "--budget"), ("2.1.321", "ok", None),
                                 ("2.1.325", "ok", None), ("2.2.0", "ok", None)):
            with self.subTest(ver=ver):
                rows = self._rows(dict(self.GOOD, **{"claude --help": (0, self.HELP),
                                                     "claude --version": (0, f"{ver} (Claude Code)")}))
                self.assertEqual(rows["Claude Code CLI"][0], state, rows["Claude Code CLI"])
                if says:
                    self.assertIn(says, rows["Claude Code CLI"][1])
                else:
                    self.assertNotIn("Fable", rows["Claude Code CLI"][1])

    def test_fresh_container(self):
        """What the clean python:3.12-slim + pipx install looked like: no claude, no gh, no git identity."""
        rows = self._rows({"git --version": (0, "git version 2.47.3")}, have=("git",))
        self.assertEqual(rows["Claude Code CLI"][0], "fail")
        self.assertIn("docs.claude.com", rows["Claude Code CLI"][1])
        self.assertNotIn("Claude login", rows)                     # nothing to ask without the CLI
        self.assertEqual((rows["gh"][0], rows["git identity"][0]), ("warn", "warn"))

    def test_old_cli_and_logged_out(self):
        rows = self._rows(dict(self.GOOD, **{"claude --version": (0, "2.0.10 (Claude Code)"),
                                             "claude --help": (0, "--effort --permission-mode"),
                                             "claude auth status": (1, '{"loggedIn": false}')}))
        self.assertEqual(rows["Claude Code CLI"][0], "fail")
        self.assertIn("--json-schema", rows["Claude Code CLI"][1])
        self.assertEqual(rows["Claude login"][0], "fail")

    def test_api_key_counts_as_logged_in_and_old_fable_is_a_warning(self):
        rows = self._rows(dict(self.GOOD, **{"claude --help": (0, self.HELP), "claude --version": (0, "2.1.200"),
                                             "claude auth status": (1, '{"loggedIn": false}')}),
                          env={"ANTHROPIC_API_KEY": "sk-x"})
        self.assertEqual(rows["Claude login"], ("ok", "ANTHROPIC_API_KEY is set"))
        self.assertEqual(rows["Claude Code CLI"][0], "warn")
        self.assertIn("Fable", rows["Claude Code CLI"][1])

    def test_auth_status_without_json_is_unknown_not_a_failure(self):
        rows = self._rows(dict(self.GOOD, **{"claude --help": (0, self.HELP), "claude auth status": (1, "unknown command")}))
        self.assertEqual(rows["Claude login"][0], "warn")

    def test_cli_exit_code(self):
        from unittest import mock
        from crucible import cli, doctor
        with mock.patch.object(doctor, "check", lambda: [("ok", "python", "3.12")]), mock.patch("builtins.print"):
            cli.main(["doctor"])                                     # no exit: nothing failed
        with mock.patch.object(doctor, "check", lambda: [("fail", "git", "missing")]), mock.patch("builtins.print"), \
                self.assertRaises(SystemExit) as e:
            cli.main(["doctor"])
        self.assertEqual(e.exception.code, 1)

    def test_cli_live(self):
        from unittest import mock
        from crucible import cli, doctor
        seen, out = [], []
        for check, live, exits in (([("ok", "a", "")], [("ok", "m", "")], False),       # all good
                                   ([("ok", "a", "")], [("fail", "m", "no access")], True),
                                   ([("fail", "a", "")], [("ok", "m", "")], True)):      # live is skipped then
            with mock.patch.object(doctor, "check", lambda c=check: c), \
                    mock.patch.object(doctor, "live", lambda models, r=live: seen.append(models) or r), \
                    mock.patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
                if exits:
                    with self.assertRaises(SystemExit):
                        cli.main(["doctor", "--live"])
                else:
                    cli.main(["doctor", "--live"])
        self.assertEqual(len(seen), 2)
        self.assertIn("--live skipped", out[-1])

    def test_live_rows_and_models(self):
        from unittest import mock
        from crucible import doctor
        calls = []

        def call(p, m, s, cwd):
            calls.append(m)
            if m == "bad":
                raise U.Failed("model call failed: no access")
            return {"ok": True}, 0.001
        rows = doctor.live(["good", "bad"], call=call)
        self.assertEqual([r[0] for r in rows], ["ok", "fail"])
        self.assertEqual(calls, ["good", "bad"])
        bare = {k: v for k, v in os.environ.items() if not k.startswith("CRUCIBLE_")}
        with mock.patch.dict(os.environ, bare, clear=True):
            self.assertEqual(doctor.default_models(), [*V.pick_models(set()), V.cheap_model()])
        with mock.patch.dict(os.environ, dict(bare, CRUCIBLE_VERIFY_CHEAP="none"), clear=True):
            self.assertEqual(len(doctor.default_models()), 2)

    def test_live_probe_does_not_fall_back(self):
        from unittest import mock
        from crucible import doctor
        once = mock.Mock(side_effect=U.Failed("model call failed: You've hit your usage limit"))
        fable = U.MODELS["fable"]
        with mock.patch.object(U, "_claude_once", once), mock.patch.dict(os.environ, {"CRUCIBLE_FABLE_FALLBACK": "opus"}):
            rows = doctor.live([fable])
        self.assertEqual([c.args[1] for c in once.call_args_list], [fable])          # asked once, never as Opus
        self.assertEqual(rows[0][0], "warn")                                         # reviews still run, on Opus
        self.assertIn("move its calls to claude-opus-5-5", rows[0][2])
        for off in ("off", "fable"):                                               # no fallback, or onto itself
            with mock.patch.object(U, "_claude_once", once), mock.patch.dict(os.environ, {"CRUCIBLE_FABLE_FALLBACK": off}):
                self.assertEqual(doctor.live([fable])[0][0], "fail")
        kw = dict(zip(("prompt", "model", "schema", "cwd", "budget", "tools", "effort", "timeout", "kind"),
                      once.call_args.args))
        self.assertEqual((kw["tools"], kw["effort"], kw["budget"]), (None, "low", None))
        once.reset_mock()
        with mock.patch.object(U, "_claude_once", once), mock.patch.dict(os.environ, {"CRUCIBLE_FABLE_FALLBACK": "opus"}):
            # claude() itself still falls back
            with self.assertRaises(U.Failed):
                U.claude("p", fable, {}, ".", tools=None)
        self.assertEqual([c.args[1] for c in once.call_args_list], [fable, U.MODELS["opus"]])

    def test_help_is_read_once_and_not_after_a_failed_version(self):
        from crucible import doctor
        cmds = []
        good = dict(self.GOOD, **{"claude --help": (0, self.HELP)})

        def run(cmd, env=None, timeout=30):
            cmds.append(" ".join(cmd))
            return good.get(" ".join(cmd), (127, ""))
        doctor.check(run=run, which=lambda p: "/bin/" + p, env={}, home=tempfile.mkdtemp())
        self.assertEqual(cmds.count("claude --help"), 1)
        cmds.clear(); good["claude --version"] = (1, "boom")
        doctor.check(run=run, which=lambda p: "/bin/" + p, env={}, home=tempfile.mkdtemp())
        self.assertNotIn("claude --help", cmds)


class TestFieldReads(unittest.TestCase):
    """fieldreads: a field the change reads that nothing writes, beside a similar name the change writes and nothing
    reads (R6 apilix #26: the form stores `accessKeyId`, the adapter reads `config.keyId`)."""
    FORM = ("export const FIELDS = [\n  { key: 'bucket', label: 'Bucket' },\n"
            "  { key: 'accessKeyId', label: 'Access Key ID', secret: true },\n];\n")
    ADAPTER = ("export function presign(config: Record<string, string>) {\n  return sign({\n"
               "    bucket: config.bucket,\n    keyId: config.keyId,\n  });\n}\n")

    def _rows(self, new, base=None, paths=None):
        from crucible import fieldreads
        d = make_repo(base or {"README.md": "x\n"}, new)
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        return d, files, fieldreads.mismatches(d, files, lambda p: V.git_blob(d, "fix", p), paths)

    def test_the_apilix_pair_is_listed_with_both_ends(self):
        from crucible import fieldreads
        d, files, rows = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": self.ADAPTER})
        self.assertEqual(rows, [("src/s3.ts", 4, "config.keyId", [("accessKeyId", "src/Form.tsx", 3)])])
        note = V.fields_note(d, "fix", files, {"files": ["src/s3.ts"]})
        self.assertIn("read config.keyId at src/s3.ts:4: keyId: config.keyId,", note)
        self.assertIn("written accessKeyId at src/Form.tsx:3:", note)
        self.assertIn("a finding at the read, naming the write as also_at", note)
        self.assertEqual(V.fields_note(d, "fix", files, {"files": ["src/Form.tsx"]}), "")  # another pass's read
        self.assertEqual(fieldreads.note([]), "")

    def test_the_switch_leaves_the_note_out(self):
        from unittest import mock
        d, files, _ = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": self.ADAPTER})
        with mock.patch.dict(os.environ, {"CRUCIBLE_NO_FIELD_READS": "1"}):
            self.assertEqual(V.fields_note(d, "fix", files, {"files": ["src/s3.ts"]}), "")
        with mock.patch.dict(os.environ, {"CRUCIBLE_NO_FIELD_READS": "0"}):
            self.assertIn("read config.keyId", V.fields_note(d, "fix", files, {"files": ["src/s3.ts"]}))

    def test_each_falsifier_silences_the_pair(self):
        # (change files, checkout files): the last three sit in the checkout, so the git grep is what silences them
        cases = {
            "the reader uses the writer's name": (
                {"src/s3.ts": self.ADAPTER.replace("config.keyId", "config.accessKeyId")}, {}),
            "same words, another case (a serializer's job)": (
                {"src/Form.tsx": self.FORM.replace("accessKeyId", "key_id")}, {}),
            "the read is in a test": ({"tests/s3.test.ts": self.ADAPTER, "src/s3.ts": None}, {}),
            "the change writes the read name": ({"src/defaults.ts": "export const D = { keyId: '' };\n"}, {}),
            "the checkout writes the read name": ({}, {"src/defaults.ts": "export const D = { keyId: '' };\n"}),
            "the checkout reads the written name": ({}, {"src/show.ts": "export const s = (c) => c.accessKeyId;\n"}),
            "the checkout defines it as a property": ({}, {"src/cfg.py": "class C:\n    @property\n"
                                                                       "    def keyId(self):\n        return 1\n"}),
            "the checkout defines it as a getter": ({}, {"src/cfg.ts": "class C {\n  get keyId() {\n"
                                                                    "    return 1;\n  }\n}\n"}),
            "the checkout defines it as a method": ({}, {"src/cfg.ts": "class C {\n  keyId(): string {\n"
                                                                    "    return '';\n  }\n}\n"}),
            "the checkout reads it with getattr": ({}, {"src/show.py": "def s(c):\n"
                                                                    "    return getattr(c, 'accessKeyId')\n"}),
            "the checkout destructures it in a parameter": ({}, {"src/show.ts": "export const s = ({ accessKeyId }: C) "
                                                                             "=> accessKeyId;\n"}),
            "the checkout destructures it over lines": ({}, {"src/show.ts": "export function s(c) {\n  const {\n"
                                                                         "    accessKeyId,\n    region,\n  } = c;\n}\n"}),
            "the change writes it and reads it on one line": (
                {"src/copy.ts": "export const copy = (c) => saveConfig({ accessKeyId: c.accessKeyId });\n"}, {}),
            "the change renames it in a destructure": (
                {"src/copy.ts": "export function f(c) {\n  const { accessKeyId: id } = c;\n  return id;\n}\n"}, {}),
            "the checkout destructures it": ({}, {"src/show.ts": "export const s = (c) => {\n"
                                                                 "  const { accessKeyId, b } = c;\n};\n"}),
        }
        for why, (extra, base) in cases.items():
            new = {"src/Form.tsx": self.FORM, "src/s3.ts": self.ADAPTER, **extra}
            _, _, rows = self._rows({k: v for k, v in new.items() if v is not None}, base=base or None)
            self.assertEqual(rows, [], why)

    def test_a_read_one_link_after_this_or_self(self):
        cls = ("export class S3 {\n  presign() {\n    return sign({ keyId: this.config.keyId });\n  }\n}\n")
        _, _, rows = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": cls})
        self.assertEqual([r[2] for r in rows], ["config.keyId"])
        deep = cls.replace("this.config.keyId", "this.store.config.keyId")
        _, _, rows = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": deep})
        self.assertEqual(rows, [])                       # deeper chains are left out on purpose
        py = ("class Client:\n    def make(self):\n        return S3(self.cfg[\"api_key\"])\n")
        settings = 'def save(key):\n    return {"openai_api_key": key}\n'
        _, _, rows = self._rows({"app/settings.py": settings, "app/client.py": py})
        self.assertEqual([r[2] for r in rows], ["cfg.api_key"])
        _, _, rows = self._rows({"app/settings.py": settings,
                                 "app/client.py": py.replace("self.cfg", "self.app.cfg")})
        self.assertEqual(rows, [])

    def test_a_rename_on_the_read_line_and_an_imported_receiver_are_not_pairs(self):
        # 1,047-commit replay: `gameImageUrl: gameData.game_image` maps one name to another on purpose, and
        # `ts.ModuleResolutionKind` reads a module the file imports
        _, _, rows = self._rows({"src/map.ts": "export const g = (gameData) => ({\n  gameImageUrl: gameData.imageUrl,\n"
                                               "});\n"})
        self.assertEqual(rows, [])
        _, _, rows = self._rows({"build.mjs": "import * as ts from 'typescript';\nconst o = {\n"
                                              "  resolutionKind: ts.ModuleResolutionKind,\n};\n",
                                 "cfg.mjs": "export const c = { defaultModuleResolutionKind: 1 };\n"})
        self.assertEqual(rows, [])
        _, _, rows = self._rows({"build.mjs": "const o = {\n  resolutionKind: opts.ModuleResolutionKind,\n};\n",
                                 "cfg.mjs": "export const c = { defaultModuleResolutionKind: 1 };\n"})
        self.assertEqual(len(rows), 1)                    # the same read off a plain object is a pair

    def test_python_dict_reads(self):
        settings = 'def save(key):\n    return {"openai_api_key": key, "model": "m"}\n'
        for read in ('    return Client(cfg["api_key"])\n', '    return Client(cfg.get("api_key"))\n'):
            _, _, rows = self._rows({"app/settings.py": settings, "app/client.py": "def make(cfg):\n" + read})
            self.assertEqual(rows, [("app/client.py", 2, "cfg.api_key", [("openai_api_key", "app/settings.py", 2)])],
                             read)
        _, _, rows = self._rows({"app/settings.py": settings,
                                 "app/client.py": 'def make(cfg):\n    return Client(cfg["api_key"])\n'},
                                base={"app/load.py": 'def load(c, k):\n    c["api_key"] = k\n'})
        self.assertEqual(rows, [])                       # the checkout writes api_key
        # self-review 3: a declaration of the written name (a dataclass field, an interface member) is not its reader
        for path, decl, read in (
                ("app/model.py", "@dataclass\nclass S3:\n    access_key_id: str\n",
                 ("app/client.py", "def make(cfg):\n    return sign(cfg.key_id)\n")),
                ("src/types.ts", "export interface S3 {\n  accessKeyId: string,\n  region\n}\n",
                 ("src/s3.ts", self.ADAPTER)),
                ("src/form.ts", "export const save = (k) => saveConfig({ accessKeyId: k });\n",
                 ("src/s3.ts", self.ADAPTER))):
            _, _, rows = self._rows({path: decl, read[0]: read[1]})
            self.assertEqual(len(rows), 1, path)
        _, _, rows = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": self.ADAPTER},
                                base={"src/types.ts": "export interface S3 {\n  accessKeyId: string,\n}\n"})
        for decl in ("export interface S3 {\n  accessKeyId: string,\n}\n",
                     "export const save = (k) => saveConfig({ accessKeyId: k });\n",
                     "export const f = (c: { accessKeyId: string }) => c;\n"):
            _, _, rows = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": self.ADAPTER},
                                    base={"src/types.ts": decl})
            self.assertEqual(len(rows), 1, decl)          # nor is one already in the checkout

    def test_similar_names(self):
        from crucible import fieldreads
        for a, b, want in (("keyId", "accessKeyId", True), ("api_key", "openai_api_key", True),
                           ("userName", "user_name_display", True), ("userId", "user_id", False),
                           ("code", "returncode", False), ("keyId", "keyIdentity", False),
                           ("status", "statusText", False), ("keyId", "keyId", False)):
            self.assertEqual(fieldreads.similar(a, b), want, (a, b))

    def test_fields_note_never_stops_a_review(self):
        from unittest import mock
        _, files, _ = self._rows({"src/Form.tsx": self.FORM, "src/s3.ts": self.ADAPTER})
        with mock.patch.object(V.fieldreads, "mismatches", side_effect=OSError("git grep failed")):
            self.assertEqual(V.fields_note("/nonexistent", "fix", files, {"files": ["src/s3.ts"]}), "")


class TestMentions(unittest.TestCase):
    """mentions: readers of a value the change removed, replaced or moved, and repo paths it names that don't exist
    (TRAIN entebus #32: the old id format 'COMP-001' still compared elsewhere; agent-orchestrator #4/#17: a moved
    script still running $REPO_ROOT/packages/agent-orchestrator/bin/ao.js)."""

    def setUp(self):
        from unittest import mock
        p = mock.patch.dict(os.environ, {"CRUCIBLE_MENTIONS": "1"})
        p.start(); self.addCleanup(p.stop)

    def _note(self, base, new, paths=None):
        d = make_repo(base, new)
        files = D.parse(sh(d, "git", "diff", "-M", "main..fix") + "\n")
        return d, files, V.mentions_note(d, "fix", files, {"files": paths or [f["path"] for f in files]})

    def test_a_replaced_id_format_lists_its_readers(self):
        d, files, note = self._note(
            {"src/data.ts": "export const C = [\n  { id: 'COMP-001' },\n  { id: 'COMP-002' },\n  { id: 'COMP-003' },\n];\n",
             "src/pages/ops.ts": "const rows = [{ companyId: 'COMP-001' }];\nrows.filter(o => o.companyId === id);\n"},
            {"src/data.ts": "export const C = api.map(x => ({ id: `COMP-${x.id}`, apiId: x.id }));\n"})
        self.assertIn("src/pages/ops.ts:1: const rows = [{ companyId: 'COMP-001' }];  [COMP-001]", note)
        self.assertIn("removed, replaced or moved (COMP-001, COMP-002)", note)   # one format: two samples
        self.assertNotIn("COMP-003", note)
        self.assertIn("a finding at THAT file and line", note)

    def test_a_value_the_change_still_carries_is_not_listed(self):
        _, _, note = self._note({"a.py": "URL = '/api/v1/users'\n", "b.py": "get('/api/v1/users')\n"},
                                {"a.py": "USERS_URL = '/api/v1/users'\n"})
        self.assertEqual(note, "")

    def test_a_moved_file_lists_what_still_names_its_old_path(self):
        script = "#!/bin/sh\necho ok\n"
        _, _, note = self._note({"scripts/ao-doctor.sh": script, "docs/guide.html": "<li>scripts/ao-doctor.sh</li>\n",
                                 "pkg/cli/index.ts": "x\n", "ci.env": "bash $REPO_ROOT/scripts/ao-doctor.sh\n",
                                 "Makefile": "doctor:\n\tbash $(ROOT)/scripts/ao-doctor.sh\n\t./scripts/ao-doctor.sh\n",
                                 "vendorish.txt": "see other/scripts/ao-doctor.sh\n"},
                                {"scripts/ao-doctor.sh": None, "pkg/cli/assets/ao-doctor.sh": script})
        self.assertIn("docs/guide.html:1: <li>scripts/ao-doctor.sh</li>  [scripts/ao-doctor.sh]", note)
        self.assertIn("ci.env:1: bash $REPO_ROOT/scripts/ao-doctor.sh", note)    # under a checkout root
        self.assertIn("Makefile:2: bash $(ROOT)/scripts/ao-doctor.sh", note)
        self.assertIn("Makefile:3: ./scripts/ao-doctor.sh", note)
        self.assertNotIn("vendorish.txt", note)                                   # another directory's scripts/

    def test_nested_and_braced_roots_name_a_moved_path(self):
        script = "#!/bin/sh\necho ok\n"
        _, _, note = self._note({"scripts/ao-doctor.sh": script, "pkg/x.ts": "x\n",
                                 "tools/ci/run.sh": "bash ../../scripts/ao-doctor.sh\nsh ${REPO_ROOT}/scripts/ao-doctor.sh\n"
                                                    "cp $HOME/scripts/ao-doctor.sh .\n"},
                                {"scripts/ao-doctor.sh": None, "pkg/ao-doctor.sh": script})
        self.assertIn("tools/ci/run.sh:1: bash ../../scripts/ao-doctor.sh", note)
        self.assertIn("tools/ci/run.sh:2: sh ${REPO_ROOT}/scripts/ao-doctor.sh", note)
        self.assertNotIn("tools/ci/run.sh:3", note)                               # $HOME isn't the checkout

    def test_non_ascii_names_are_read_unquoted(self):
        from crucible import mentions
        script = "#!/bin/sh\necho ok\n"
        d = make_repo({"docs/caf\u00e9.md": "x\n", "scripts/caf\u00e9.sh": script, "docs/gu\u00efde.html": "scripts/caf\u00e9.sh\n"},
                      {"scripts/caf\u00e9.sh": None, "tools/caf\u00e9.sh": script,
                       "tools/run.sh": 'cat "docs/caf\u00e9.md"\ncat "docs/gone.md"\n'})
        files = D.parse(sh(d, "git", "diff", "-M", "main..fix") + "\n")
        self.assertIn("scripts/caf\u00e9.sh", mentions.changed_values(files))   # the rename header, unquoted
        lines, _ = mentions.readers(d, mentions.changed_values(files))
        self.assertEqual(lines, ["docs/gu\u00efde.html:1: scripts/caf\u00e9.sh  [scripts/caf\u00e9.sh]"])
        got = mentions.missing_paths(d, files, lambda p: V.git_blob(d, "fix", p))
        self.assertEqual(got, ['tools/run.sh:2: cat "docs/gone.md"  [docs/gone.md]'])

    def test_a_moved_script_naming_a_missing_repo_path_is_listed_in_each_file(self):
        body = 'if [ ! -f "$REPO_ROOT/packages/old-name/bin/ao.js" ]; then exit 1; fi\nnode "$REPO_ROOT/packages/ao/bin/ao.js"\n'
        _, _, note = self._note({"scripts/doctor.sh": body, "scripts/update.sh": body + "# update\n",
                                 "packages/ao/bin/ao.js": "x\n"},
                                {"scripts/doctor.sh": None, "scripts/update.sh": None,
                                 "packages/cli/doctor.sh": body, "packages/cli/update.sh": body + "# update\n"})
        self.assertIn("packages/cli/doctor.sh:1:", note)
        self.assertIn("packages/cli/update.sh:1:", note)                          # once per naming file
        self.assertIn("[packages/old-name/bin/ao.js]", note)
        self.assertNotIn("[packages/ao/bin/ao.js]", note)                         # that one exists

    def test_missing_path_falsifiers(self):
        from crucible import mentions
        base = {"src/lib/foo.ts": "x\n", "src/app/x.ts": "x\n", "README.md": "x\n", "lib/other.ts": "x\n"}
        new = {"src/run.sh": "\n".join([
            'cp "${RUNNER_TEMP}/src/gone/a.js" .',        # a runtime root, not the checkout
            'node "src/lib/foo"',                         # a module stem: src/lib/foo.ts
            '# see src/gone/b.js',                        # a comment
            'cat "src/app/x.ts"',                         # exists
            'cat "lib/foo.ts"',                           # exists from the file's own directory (src/)
            'M="src/models/$(V)/m.bin"',                  # built at runtime
            'P="src/plans/epic-XXXX/a.md"',               # a placeholder
            'Q="nope/a/b.js"',                            # top directory not in the checkout
            'S="src/pack-$V.bin"',                        # built at runtime
            'T="src/original data/x"',                    # a name with a space: not read as src/original
            'R="src/gone"']) + "\n",
            "docs/howto.md": "run `src/gone/c.js`\n",     # prose
            "src/__tests__/a.test.ts": "const p = 'src/gone/d.js';\n"}  # a test's fake path
        d = make_repo(base, new)
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        got = mentions.missing_paths(d, files, lambda p: V.git_blob(d, "fix", p))
        self.assertEqual(got, ['src/run.sh:11: R="src/gone"  [src/gone]'])

    def test_value_falsifiers(self):
        from crucible import mentions
        old = "\n".join([
            "import x from 'src/lib/helpers';",           # an import: a module, not a value
            "const a = './rel/path/x';",                  # relative
            "const b = '/etc/app/conf';",                 # outside the checkout
            "const c = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY';",   # a key
            "const t = 'text/plain';",                    # a MIME type
            "const e = 'plans/epic-XXXX/a.md';",          # a placeholder
            "const r = '/company/dashboard';"]) + "\n"
        f = D.parse(sh(make_repo({"src/a.ts": old}, {"src/a.ts": "const r = 1;\n"}), "git", "diff", "main..fix") + "\n")
        self.assertEqual(list(mentions.changed_values(f)), ["/company/dashboard"])
        t = D.parse(sh(make_repo({"tests/a.py": "P = 'src/x/y.py'\n"}, {"tests/a.py": "P = 1\n"}),
                       "git", "diff", "main..fix") + "\n")
        self.assertEqual(mentions.changed_values(t), {})                         # a test's fixture string

    def test_quantifier_bounds_are_pinned(self):
        """STR_RX's {3,200} (each quote kind) and ID_RX's {1,9} prefix and \\d{2,} digits, at the bound and one past."""
        from crucible import mentions
        for q in "'\"`":
            self.assertEqual(mentions._strings(f"x({q}abc{q}, {q}ab{q})"), ["abc"])           # 3 in, 2 out
            p200, p201 = "src/" + "x" * 196, "src/" + "x" * 197
            self.assertEqual(mentions._strings(f"a = {q}{p200}{q}; b = {q}{p201}{q}"), [p200])
        # through changed_values: no value is shorter than 5 (AB-01), so STR_RX's lower bound is only seen above
        ids = ["AB-01", "A-01", "ABCDEFGHIJ-01", "ABCDEFGHIJK-01", "ABCDE-1",
               "src/" + "y" * 196, "src/" + "y" * 197]
        old = "".join(f"v{i} = '{s}'\n" for i, s in enumerate(ids))
        f = D.parse(sh(make_repo({"src/a.py": old}, {"src/a.py": "v = 1\n"}), "git", "diff", "main..fix") + "\n")
        # a 2- and a 10-letter prefix with 2 digits; not a 1- or 11-letter prefix, nor 1 digit; a 200-char path, not 201
        self.assertEqual(sorted(mentions.changed_values(f)), sorted(["AB-01", "ABCDEFGHIJ-01", "src/" + "y" * 196]))

    def test_reader_caps(self):
        from crucible import mentions
        many = {f"m{i}/f.ts": "go('/route/one')\n" for i in range(9)}
        some = {f"s{i}.ts": "go('/route/two')\n" * 2 for i in range(3)}        # 6 lines in 3 files: summarized
        d = make_repo(dict(many, **some, **{"r.ts": "go('/route/three/x')\n"}), {"z.ts": "y\n"})
        lines, picked = mentions.readers(d, {"/route/one": "", "/route/two": "", "/route/three": ""})
        self.assertEqual(lines, ["(used too often to list; search them if the change alters what they mean: "
                                 "/route/one (9 lines in 9 files), /route/two (6 lines in 3 files))"])
        # /route/three/x isn't /route/three; a value read everywhere is still counted, never silently left out
        self.assertEqual(set(picked), {"/route/one", "/route/two", "/route/three"})

    def test_switch_and_failure_leave_the_note_out(self):
        from unittest import mock
        base = {"a.py": "URL = '/api/v1/users'\n", "b.py": "get('/api/v1/users')\n"}
        d = make_repo(base, {"a.py": "URL = '/api/v2/users'\n"})
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        with mock.patch.dict(os.environ, {"CRUCIBLE_MENTIONS": "1"}):
            self.assertIn("b.py:1: get('/api/v1/users')", V.mentions_note(d, "fix", files, {"files": ["a.py"]}))
            self.assertEqual(V.mentions_note(d, "fix", files, {"files": ["b.py"]}), "")   # another pass's file
            self.assertEqual(V.mentions_note("/nonexistent", "fix", files, {"files": ["a.py"]}), "")
        for off in ({"CRUCIBLE_MENTIONS": "0"}, {}):                              # off by default
            with mock.patch.dict(os.environ, off):
                if not off:
                    os.environ.pop("CRUCIBLE_MENTIONS", None)
                self.assertEqual(V.mentions_note(d, "fix", files, {"files": ["a.py"]}), "")
        # a line the change adds that names the old value unquoted (a comment) is the author's, not a reader
        d = make_repo(base, {"a.py": "# was /api/v1/users\nURL = '/api/v2/users'\n"})
        files = D.parse(sh(d, "git", "diff", "main..fix") + "\n")
        note = V.mentions_note(d, "fix", files, {"files": ["a.py"]})
        self.assertIn("b.py:1:", note)
        self.assertNotIn("a.py:1:", note)


class TestSecondSeat(unittest.TestCase):
    """CRUCIBLE_SEATS=2: an independent second first look, unioned before verification (eval/NOTES 2026-11-25: R7 ∪ R8
    on the held-out 50, high F1 58.3/55.6 -> 69.6 at high precision 96.2)."""

    @staticmethod
    def _f(title, line, severity="important", file="a.py", problem="p"):
        return {"severity": severity, "file": file, "line": line, "title": title, "problem": problem,
                "caused_by_this_change": True, "reachable_in_real_use": True, "wrong_if": "w", "fix": "x"}

    def _run(self, seat2_out=(), env=None, budget=None, nits=None, passes=1, seat2_cost=0.0, seat2_error=None,
             review_cost=0.0, repo_files=None, review_out=None, draft=None, on_call=None, no_exec=False):
        """-> (review.json, calls). The first seat raises "division by zero in f" (a.py:1) and "unclosed socket in g"
        (a.py:5); the second seat raises `seat2_out`. Each call costs what it says, cut at its budget like the CLI."""
        from unittest import mock
        repo = make_repo(*(repo_files or ({"a.py": "x = 1\n"},
                                          {"a.py": "x = 2\n" + "".join(f"y{i} = {i}\n" for i in range(30))})))
        calls = []

        def spend(budget, c):
            if budget is not None:
                r = budget.remaining()
                c = c if r is None else min(c, r)
                budget.add(c)
            return c

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            kind = kw.get("kind")
            calls.append({"kind": kind, "model": model, "schema": schema, "prompt": prompt, "tools": kw.get("tools", "default"),
                          "effort": kw.get("effort", "high")})
            if budget and budget.exhausted():
                raise U.Failed(U.BUDGET_EXHAUSTED)
            if on_call is not None:                    # a test's own answer for this call, or None for the default
                got = on_call(prompt, model, schema, kind)
                if got is not None:
                    return got[0], spend(budget, got[1])
            if kind == "seat2":
                if seat2_error:
                    raise U.Failed(seat2_error)
                return {"summary": "s2", "findings": [dict(f) for f in seat2_out]}, spend(budget, seat2_cost)
            if kind == "review":
                out = {"summary": "s", "findings": [dict(f) for f in review_out] if review_out is not None else
                       [self._f("division by zero in f", 1), self._f("unclosed socket in g", 5, "medium")]}
                if "nits" in schema["properties"]:
                    out["nits"] = []
                return out, spend(budget, review_cost)
            if kind == "bug_sweep":
                return {"findings": []}, 0.0
            if kind == "nit_sweep":
                return {"nits": []}, 0.0
            if "verdicts" in schema["properties"]:
                return {"verdicts": []}, 0.0
            return {"keep": True, "severity": "important", "method": "read", "actions": "", "evidence": "e",
                    "confidence": "high"}, spend(budget, 0.01)
        home = tempfile.mkdtemp(prefix="crucible-home-")
        real_chunk = V.diff_mod.chunk

        def chunk(files, *a, **kw):                    # passes > 1: that many copies of each pass, told apart
            chunks, unc = real_chunk(files, *a, **kw)
            if passes == 1:
                return chunks, unc
            return [dict(c, text=c["text"] + f"\n# pass {i}") for c in chunks for i in range(passes)], unc
        base_env = {"CRUCIBLE_CACHE": os.path.join(home, "c")}
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake), \
                mock.patch.object(V.diff_mod, "chunk", chunk), \
                mock.patch.dict(os.environ, dict(base_env, **(env or {}))):
            for k in ("CRUCIBLE_SEATS", "CRUCIBLE_SEAT2_MODEL", "CRUCIBLE_SEAT2_ORDER", "CRUCIBLE_SEAT2_SHARE",
                      "CRUCIBLE_REVIEW_MODEL", "CRUCIBLE_BUG_SWEEP", "CRUCIBLE_RECALL_FIRST", "CRUCIBLE_VERIFY_BATCH",
                      "CRUCIBLE_DROP_AUDIT_MODEL", "CRUCIBLE_FIRST_PASS", "CRUCIBLE_NITS_SWEEP"):
                if k not in (env or {}):
                    os.environ.pop(k, None)
            dpath = None
            if draft is not None:
                dpath = os.path.join(home, "PR_DRAFT.md")
                with open(dpath, "w", encoding="utf-8") as fh:
                    fh.write(draft)
            d = V.run_review(repo, "main", budget_usd=budget, offline=True, skip_checks=True, log=lambda *_: None,
                             nits=nits, draft=dpath, no_exec=no_exec)
            return U.read_json(os.path.join(d, "review.json")), calls

    def test_same_claim_is_the_union_rule(self):
        a = self._f("Off-by-one in the page loop drops the last item", 10)
        self.assertTrue(V.same_claim(a, dict(a, line=13)))                       # within 3 lines
        self.assertFalse(V.same_claim(a, dict(a, line=14)))                      # 4 apart
        self.assertFalse(V.same_claim(a, dict(a, file="b.py")))
        self.assertTrue(V.same_claim(a, self._f("Off by one in page loop drops last item", 11, problem="other")))
        self.assertTrue(V.same_claim(a, self._f("`page` loop off-by-one drops the last item (same flaw as b.py:3)", 9)))
        self.assertFalse(V.same_claim(a, self._f("Token logged at info level", 10)))   # another claim at the line
        # restatements that swap one word, from the TRAIN union (all 23 such merges there were the same claim)
        for x, y in (("max_vtt_ms guard can never trigger", "max_vtt_ms check can never trigger"),
                     ("relicense has no change-log entry and no version bump",
                      "license change has no change-log entry and no version bump"),
                     ("regenerate failure shows the setup error message",
                      "regeneration failure shows the setup error message"),
                     ("broken doc comment", "doc comment damaged")):
            self.assertTrue(V.same_claim(self._f(x, 10), self._f(y, 13, problem="q")), (x, y))
        # the accepted trade-off: parallel wording about two subjects merges (as under `similar`); the boundary is the
        # title rule itself, so titles that share less stay apart
        self.assertTrue(V.same_claim(self._f("Missing validation for port", 10), self._f("Missing validation for host", 11)))
        self.assertTrue(V.similar(self._f("Missing validation for port", 10), self._f("Missing validation for host", 11)))
        self.assertFalse(V.same_claim(self._f("Unchecked port value", 10), self._f("Unvalidated host string", 11)))
        self.assertFalse(V.same_claim(self._f("", 10), self._f("", 10, problem="q")))     # no titles: text only
        self.assertFalse(V.same_claim(self._f("the", 10), self._f("a", 10, problem="q")))  # stopwords only
        self.assertTrue(V.same_claim(dict(a, title="x"), dict(a, title="x")))         # the same text
        self.assertTrue(V.same_claim(dict(a, line=20, end_line=30), dict(a, line=33)))  # a range, within 3 of its end
        self.assertFalse(V.same_claim(dict(a, line=20, end_line=30), dict(a, line=34)))
        # a title is compared up to its first ": " (the union compared "title: problem" messages that way)
        self.assertTrue(V.same_claim(self._f("Race: counter lost under load", 4), self._f("Race: other words", 4)))

    def test_dedupe_keeps_the_first_seats_item_and_tags_both(self):
        s1 = dict(self._f("Off-by-one in the page loop drops the last item", 10, "medium"), source="review", seat=1)
        s2 = dict(self._f("page loop off by one: final element is lost", 13, "critical"), source="review", seat=2)
        other = dict(self._f("Token logged at info level", 10), source="review", seat=2)
        self.assertFalse(V.similar(s1, s2))                                     # only the union rule merges them
        out = V.dedupe([s2, other, s1])
        self.assertEqual([f["title"] for f in out], [s1["title"], other["title"]])
        self.assertEqual((out[0]["seat"], out[0]["seats"], out[0]["severity"]), (1, [1, 2], "critical"))
        self.assertEqual(out[0]["merged"][0]["seat"], 2)
        self.assertNotIn("seats", out[1])
        # two items of one seat merged by similar() are that seat's alone, not "both seats"
        a1 = dict(self._f("division by zero in f", 1), source="review", seat=1)
        out = V.dedupe([a1, dict(a1, line=2)])
        self.assertEqual(len(out), 1); self.assertNotIn("seats", out[0])
        out = V.dedupe([dict(a1), dict(a1, line=2), dict(a1, seat=2, line=3), dict(a1, seat=2, line=4)])
        self.assertEqual(out[0]["seats"], [1, 2])
        # within one seat, and with seats off, the rule is the old one: these two stay apart
        self.assertEqual(len(V.dedupe([dict(s1), dict(s2, seat=1)])), 2)
        out = V.dedupe([dict(self._f(s1["title"], 10), source="review"), dict(self._f(s2["title"], 13), source="review")])
        self.assertEqual(len(out), 2)
        self.assertFalse([f for f in out if {"seat", "seats", "merged"} & set(f)])

    def test_off_by_default_nothing_changes(self):
        r0, c0 = self._run(seat2_out=[self._f("lock held across await", 20)], budget=5.0, nits=True)
        r1, c1 = self._run(env={"CRUCIBLE_SEATS": "1"}, budget=5.0, nits=True)
        for r, calls in ((r0, c0), (r1, c1)):
            self.assertNotIn("seats", r); self.assertNotIn("seats", r["inputs"])
            self.assertNotIn("seat2", [c["kind"] for c in calls])
            self.assertFalse([f for f in r["findings"] + r["dropped"] if "seat" in f or "seats" in f])
            self.assertNotIn("Second seat", V.report(r, {}))
            self.assertIn("bug_sweep", [c["kind"] for c in calls])            # the bug sweep still runs
        same = TestRecallFirst.same                    # each run's repo, also a temp name holding "__"
        self.assertEqual([same(c) for c in c0], [same(c) for c in c1])
        # with two seats, the first seat's prompts are the same (cache keys unchanged)
        _r2, c2 = self._run(env={"CRUCIBLE_SEATS": "2"}, budget=5.0, nits=True)
        self.assertEqual([same(c) for c in c0 if c["kind"] == "review"], [same(c) for c in c2 if c["kind"] == "review"])

    def test_second_seat_reads_independently_and_is_unioned_before_verification(self):
        restated = self._f("Division by zero when f is called with 0", 2)
        new = self._f("lock held across await", 20)
        r, calls = self._run(seat2_out=[restated, new], env={"CRUCIBLE_SEATS": "2"}, budget=5.0, nits=True,
                             seat2_cost=0.2)
        s2 = [c for c in calls if c["kind"] == "seat2"]
        self.assertEqual(len(s2), 1)
        self.assertEqual(s2[0]["model"], U.MODELS["sonnet"]); self.assertEqual(r["review_model"], U.MODELS["opus"])
        self.assertIs(s2[0]["schema"], V.FINDINGS_SCHEMA)                     # findings only
        p = s2[0]["prompt"]
        self.assertIn(V.LENS_NOTE, p); self.assertNotIn("House style.", p)    # no house-style or description section
        self.assertNotIn("division by zero in f", p); self.assertNotIn("unclosed socket", p)   # nothing seat 1 raised
        kinds = [c["kind"] for c in calls]
        self.assertGreater(kinds.index("seat2"), max(i for i, k in enumerate(kinds) if k == "review"))
        self.assertLess(kinds.index("seat2"), kinds.index("verify"))
        self.assertNotIn("bug_sweep", kinds)                                  # off: the seat pays for it
        self.assertIn("second review seat", r["bug_sweep"]["skipped"])
        by = {f["title"]: f for f in r["findings"]}
        self.assertEqual(by["division by zero in f"]["seats"], [1, 2])        # the first seat's wording stays
        self.assertNotIn("Division by zero when f is called with 0", by)
        self.assertEqual(by["lock held across await"]["seat"], 2)
        self.assertEqual(by["unclosed socket in g"]["seat"], 1)
        self.assertTrue(all(f["verification"]["status"] == "verified" for f in r["findings"] if f["source"] == "review"))
        st = r["seats"]
        self.assertEqual((st["n"], st["model"], st["order"], st["cap_usd"]), (2, U.MODELS["sonnet"], "reversed", 1.5))
        self.assertEqual((st["passes"], st["of"], st["failed"], st["raised"], st["new"]), (1, 1, 0, 2, 1))
        self.assertEqual(st["kept"], {"seat1": 1, "seat2": 1, "both": 1})
        self.assertAlmostEqual(st["cost_usd"], 0.2)
        self.assertAlmostEqual(r["cost_review_usd"], 0.2)                    # a review call: booked as review cost
        self.assertEqual(r["inputs"]["seats"], 2)
        self.assertIn("Second seat (claude-sonnet-5-5, reversed file order): 1 of 1 pass(es), 2 finding(s) raised, "
                      "1 new after dedupe; kept: 1 only it raised, 1 raised by both seats", V.report(r, {}))
        # an explicit CRUCIBLE_BUG_SWEEP=1 still runs the sweep beside the seat
        _r, calls = self._run(env={"CRUCIBLE_SEATS": "2", "CRUCIBLE_BUG_SWEEP": "1"}, budget=5.0, nits=True)
        self.assertIn("bug_sweep", [c["kind"] for c in calls])

    def test_seat_model_and_order_are_configurable(self):
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2", "CRUCIBLE_SEAT2_MODEL": "opus", "CRUCIBLE_SEAT2_ORDER": "same"})
        self.assertEqual(next(c["model"] for c in calls if c["kind"] == "seat2"), U.MODELS["opus"])
        self.assertEqual((r["seats"]["order"], r["seats"]["cap_usd"]), ("same", None))   # no budget: no cap
        with _mock.patch.dict(os.environ, {"CRUCIBLE_SEAT2_MODEL": "sonnet"}):
            self.assertEqual(V.seat2_model(U.MODELS["opus"], [U.MODELS["sonnet"]]), U.MODELS["opus"])  # never the author's
            self.assertEqual(V.seat2_model(U.MODELS["opus"], []), U.MODELS["sonnet"])
        with _mock.patch.dict(os.environ, {"CRUCIBLE_SEAT2_MODEL": "claude-x-1"}):
            self.assertEqual(V.seat2_model(U.MODELS["opus"]), "claude-x-1")
        for v, want in (("", 1), ("1", 1), ("2", 2), ("3", 2), ("x", 1)):
            with _mock.patch.dict(os.environ, {"CRUCIBLE_SEATS": v}):
                self.assertEqual(V.seats(), want, v)

    def test_reversed_chunk(self):
        texts = {"a.py": "diff --git a/a.py b/a.py\n+a", "b.py": "diff --git a/b.py b/b.py\n+b"}
        ch = {"files": ["a.py", "b.py"], "text": texts["a.py"] + "\n" + texts["b.py"] + "\n"}
        r = V.reversed_chunk(ch, texts)
        self.assertEqual(r["files"], ["b.py", "a.py"])
        self.assertEqual(r["text"], texts["b.py"] + "\n" + texts["a.py"] + "\n")
        self.assertEqual(ch["files"], ["a.py", "b.py"])                       # the first seat's pass is untouched
        one = {"files": ["a.py"], "text": "diff --git a/a.py b/a.py\n@@ -1 +1 @@\n+part"}
        self.assertIs(V.reversed_chunk(one, texts), one)                     # a file split over passes: as is
        odd = dict(ch, text=ch["text"] + "# extra")
        self.assertIs(V.reversed_chunk(odd, texts), odd)                     # not exactly its files' texts: as is
        # through run_review: a two-file pass reaches the second seat reversed
        files = ({"a.py": "x = 1\n", "b.py": "y = 1\n"}, {"a.py": "x = 2\n", "b.py": "y = 2\n"})
        _r, calls = self._run(env={"CRUCIBLE_SEATS": "2"}, repo_files=files)
        p1 = next(c["prompt"] for c in calls if c["kind"] == "review")
        p2 = next(c["prompt"] for c in calls if c["kind"] == "seat2")
        self.assertLess(p1.index("diff --git a/a.py"), p1.index("diff --git a/b.py"))
        self.assertGreater(p2.index("diff --git a/a.py"), p2.index("diff --git a/b.py"))
        self.assertIn("This pass covers: b.py, a.py", p2)

    def test_budget_cap_and_skips(self):
        # 4 passes, each seat-2 call $0.60, $5 budget: the cap is $1.50, so passes 1-2 spend $1.20, the third gets the
        # $0.30 left (the CLI cuts it there), and the fourth is never called
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2"}, budget=5.0, passes=4, seat2_cost=0.6)
        st = r["seats"]
        self.assertEqual(sum(c["kind"] == "seat2" for c in calls), 3)
        self.assertEqual((st["passes"], st["of"], st["stopped"]), (3, 4, 1))
        self.assertLessEqual(st["cost_usd"], 1.5 + 1e-9); self.assertAlmostEqual(st["cost_usd"], 1.5)
        self.assertEqual(st["cap_usd"], 1.5)
        r, _ = self._run(env={"CRUCIBLE_SEATS": "2", "CRUCIBLE_SEAT2_SHARE": "0.5"}, budget=5.0, passes=4, seat2_cost=0.6)
        self.assertEqual(r["seats"]["cap_usd"], 2.5)
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2", "CRUCIBLE_SEAT2_SHARE": "0.05"}, budget=5.0, nits=True)
        self.assertIn("CRUCIBLE_SEAT2_SHARE", r["seats"]["skipped"]); self.assertNotIn("seat2", [c["kind"] for c in calls])
        self.assertIn("Second seat skipped:", V.report(r, {}))
        self.assertIn("bug_sweep", [c["kind"] for c in calls])               # a skipped seat took nothing: the sweep runs
        # the first seat's passes spent nearly everything: nothing left for the seat after its findings' verification
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2"}, budget=1.0, review_cost=0.6)
        self.assertIn("first seat's verification", r["seats"]["skipped"]); self.assertNotIn("seat2", [c["kind"] for c in calls])
        # the seat leaves verification money for the first seat's 4 findings and SEAT_NEW_EST of its own
        new = [self._f("lock held across await", 20, "medium"), self._f("retry loop never sleeps", 25, "medium")]
        r, calls = self._run(seat2_out=new, env={"CRUCIBLE_SEATS": "2"}, budget=3.0, review_cost=0.5, passes=2,
                             seat2_cost=5.0)
        self.assertGreater(r["seats"]["passes"], 0)
        self.assertLessEqual(r["seats"]["cost_usd"], 3.0 - 1.0 - (4 + V.SEAT_NEW_EST) * V.BUG_SWEEP_VERIFY_EST_USD + 1e-9)
        self.assertTrue(all(f["verification"]["status"] == "verified" for f in r["findings"] if f["source"] == "review"))
        self.assertTrue([f for f in r["findings"] if f.get("seat") == 2])
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2", "CRUCIBLE_SMALL_TIER": "1"}, budget=5.0)
        self.assertEqual(r["seats"], {"n": 2, "skipped": "small tier"})

    def test_seat_spend_does_not_switch_the_nit_sweep_off(self):
        # $5 budget: the first seat's pass $1.00, the seat's $1.50 ($2.50 in all, over half only with the seat counted)
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2"}, budget=5.0, nits=True, review_cost=1.0, seat2_cost=1.6)
        self.assertAlmostEqual(r["seats"]["cost_usd"], 1.5)
        self.assertIn("nit_sweep", [c["kind"] for c in calls])
        self.assertNotIn("skipped", r["nit_sweep"])

    def test_seat_restating_a_carried_finding_is_dropped(self):
        """An incremental round: the seat isn't told what was carried, so its rewording of a carried finding goes by
        same_claim, as against the first seat."""
        from unittest import mock
        repo = make_repo({"a.py": "x = 1\n", "b.py": "y = 1\n"},
                         {"a.py": "x = 2\n" + "".join(f"z{i} = {i}\n" for i in range(20)), "b.py": "y = 1\n"})
        carried = self._f("Off-by-one in the page loop drops the last item", 10)
        restated = self._f("page loop off by one: final element is lost", 13)
        state = {"round": 1}

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            kind = kw.get("kind")
            if kind == "review":
                return {"summary": "s", "findings": [dict(carried)] if state["round"] == 1 else []}, 0.0
            if kind == "seat2":
                return {"summary": "s", "findings": [dict(restated)] if state["round"] == 2 else []}, 0.0
            return {"keep": True, "severity": "important", "method": "read", "actions": "", "evidence": "e",
                    "confidence": "high"}, 0.0
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake), \
                mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c"), "CRUCIBLE_SEATS": "2"}):
            V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            open(os.path.join(repo, "b.py"), "w").write("y = 2\n")
            sh(repo, "git", "commit", "-qam", "more")
            state["round"] = 2
            d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            r = U.read_json(os.path.join(d, "review.json"))
        self.assertEqual(r["incremental"]["carried"], 1)
        self.assertEqual(r["seats"]["raised"], 1)
        self.assertEqual([f["title"] for f in r["findings"]], [carried["title"]])

    def test_a_failed_seat_pass_leaves_the_review_whole(self):
        r, calls = self._run(env={"CRUCIBLE_SEATS": "2"}, budget=5.0, seat2_error="overloaded")
        self.assertEqual(r["status"], "done")
        self.assertTrue(r["coverage"]["complete"])
        self.assertEqual((r["seats"]["passes"], r["seats"]["failed"]), (0, 1))
        self.assertEqual(len(r["seats"]["errors"]), 1); self.assertIn("overloaded", r["seats"]["errors"][0])   # eval reads it
        self.assertEqual(sorted(f["title"] for f in r["findings"] if f["source"] == "review"),
                         ["division by zero in f", "unclosed socket in g"])
        self.assertNotIn("failed", r["summary"])

    def test_seat_pass_is_cached(self):
        from unittest import mock
        home = tempfile.mkdtemp(prefix="crucible-home-")
        seen = []

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            seen.append(kw.get("kind"))
            return {"summary": "", "findings": [self._f("x", 1)]}, 0.1
        passes = [({"files": ["a.py"], "text": "D1"}, "", ""), ({"files": ["a.py"], "text": "D2"}, "", "")]
        pf = lambda ch, docs, since: (ch["text"], ch["text"])
        with mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": os.path.join(home, "c")}), mock.patch.object(V, "claude", fake):
            got, st = V.second_seat(passes, pf, "m", U.Budget(None), ".", log=lambda *_: None)
            self.assertEqual((len(seen), st["passes"], len(got)), (2, 2, 2))
            self.assertTrue(all(f["seat"] == 2 and f["source"] == "review" for f in got))
            got, st = V.second_seat(passes, pf, "m", U.Budget(None), ".", log=lambda *_: None)
            self.assertEqual((len(seen), st["passes"], len(got)), (2, 2, 2))            # from the cache
            V.second_seat(passes, pf, "m", U.Budget(None), ".", fresh=True, log=lambda *_: None)
            self.assertEqual(len(seen), 4)                                              # --fresh bypasses it
            V.second_seat(passes, pf, "other", U.Budget(None), ".", log=lambda *_: None)
            self.assertEqual(len(seen), 6)                                              # keyed on the model too

    def test_a_one_seat_review_is_redone_with_two(self):
        prev = {"status": "done", "inputs": {"base": "b", "draft": None, "draft_sha": None}}
        self.assertIsNone(V.stale_inputs(prev, dict(prev["inputs"])))
        self.assertIn("one seat", V.stale_inputs(prev, dict(prev["inputs"], seats=2)))
        self.assertIsNone(V.stale_inputs(dict(prev, inputs=dict(prev["inputs"], seats=2)), dict(prev["inputs"])))


class TestSinglePass(unittest.TestCase):
    """CRUCIBLE_FIRST_PASS=single: the first pass is one review call over the whole change, with SINGLE_ANGLES and no
    house-style section, and both sweeps are off unless forced. fb-s1 spent 54% of $3.78/PR in the chunked pass
    against $0.57 for a whole plain single-context review (eval/NOTES 2026-12-04, per-stage cost)."""
    _f = staticmethod(TestSecondSeat._f)
    _run = TestSecondSeat._run
    DRAFT = "# Retry uploads on 503\n\nUploads now retry up to 3 times on a 503, with backoff.\n"
    # three files whose diff is over one 45k-char chunk, so the default review makes more than one pass
    BIG = ({"a.py": "x = 1\n", "b.py": "y = 1\n", "c.py": "z = 1\n"},
           {"a.py": "".join(f"a{i} = {i}  # {'p' * 60}\n" for i in range(400)),
            "b.py": "".join(f"b{i} = {i}  # {'q' * 60}\n" for i in range(400)),
            "c.py": "z = 2\n"})

    @staticmethod
    def _files(n, size, binary=()):
        return [{"path": f"src/f{i}.py" if i % 2 else f"tests/test_f{i}.py", "text": f"diff {i}\n" + "+" * size,
                 "binary": i in binary, "added": i == 0} for i in range(n)]

    def test_single_chunk_inlines_a_small_diff_and_indexes_a_big_one(self):
        files = self._files(3, 100, binary=(2,))
        chunks, unc = V.single_chunk(files, "b" * 40, "h" * 40)
        self.assertEqual(unc, [])
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["files"], ["tests/test_f0.py", "src/f1.py"])       # the binary file is left out
        self.assertIn("diff 0", chunks[0]["text"]); self.assertIn("diff 1", chunks[0]["text"])
        big = self._files(4, 30000)
        (ch,), unc = V.single_chunk(big, "b" * 40, "h" * 40)
        self.assertEqual(unc, [])
        self.assertEqual(len(ch["files"]), 4)                                          # every file is in the one pass
        self.assertNotIn("+" * 1000, ch["text"])                                       # but no diff text is inlined
        self.assertIn("git diff bbbbbbbbbbbb hhhhhhhhhhhh -- <path>", ch["text"])
        order = [ln.split(" ")[1] for ln in ch["text"].splitlines() if ln.startswith("- ")]
        self.assertEqual(order, sorted((f["path"] for f in big), key=V.diff_mod.review_rank))
        self.assertIn("new file", ch["text"])
        self.assertEqual(V.single_chunk(self._files(1, 10, binary=(0,)), "b" * 40, "h" * 40), ([], []))

    def test_off_by_default_nothing_changes(self):
        for nits in (None, True):
            r0, c0 = self._run(budget=5.0, nits=nits, draft=self.DRAFT, repo_files=self.BIG)
            r1, c1 = self._run(env={"CRUCIBLE_FIRST_PASS": "chunked"}, budget=5.0, nits=nits, draft=self.DRAFT,
                               repo_files=self.BIG)
            self.assertEqual([TestRecallFirst.same(c) for c in c0], [TestRecallFirst.same(c) for c in c1])
            for r, calls in ((r0, c0), (r1, c1)):
                self.assertNotIn("first_pass", r)
                self.assertNotIn("first_pass", r["inputs"])
                rev = [c for c in calls if c["kind"] == "review"]
                self.assertGreater(len(rev), 1)                                        # chunked: several passes
                self.assertTrue(all("House style." in c["prompt"] for c in rev))
            if nits:
                self.assertTrue([c for c in c0 if c["kind"] == "bug_sweep"])          # the sweeps run by default

    def test_on_one_call_with_the_angles_and_no_sweeps(self):
        r, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single"}, budget=5.0, nits=True, draft=self.DRAFT,
                             repo_files=self.BIG)
        self.assertEqual(r["first_pass"], "single")
        self.assertEqual(r["inputs"]["first_pass"], "single")
        rev = [c for c in calls if c["kind"] == "review"]
        self.assertEqual(len(rev), 1)
        p = rev[0]["prompt"]
        self.assertIn(V.SINGLE_ANGLES, p)
        self.assertIn(V.CAP_SENTENCE, p)
        self.assertIn("Retry uploads on 503", p)
        self.assertIn('Second tier, "nits"', p)                                        # --nits still asks for nits
        self.assertNotIn("House style.", p)
        self.assertIn("Repeat mistakes to watch for", p)              # memory.md, as chunked
        self.assertIs(rev[0]["schema"], V.FINDINGS_NITS_SCHEMA)
        self.assertEqual(r["coverage"]["files"], 3); self.assertTrue(r["coverage"]["complete"])
        self.assertEqual([c["files"] for c in r["coverage"]["chunks"]], [["a.py", "b.py", "c.py"]])
        self.assertFalse([c for c in calls if c["kind"] in ("bug_sweep", "nit_sweep")])
        self.assertIn("single-context first pass", r["bug_sweep"]["skipped"])
        self.assertIn("single-context first pass", r["nit_sweep"]["skipped"])
        self.assertTrue(r["findings"] + r["dropped"])                                  # its findings were verified
        self.assertTrue([c for c in calls if c["kind"] not in ("review",)])
        # without --nits the prompt has no nit tier and the plain schema
        _, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single"}, budget=5.0, repo_files=self.BIG)
        rev = [c for c in calls if c["kind"] == "review"]
        self.assertEqual(len(rev), 1)
        self.assertNotIn('Second tier, "nits"', rev[0]["prompt"])
        self.assertIs(rev[0]["schema"], V.FINDINGS_SCHEMA)

    def test_a_forced_sweep_still_runs(self):
        r, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single", "CRUCIBLE_BUG_SWEEP": "1",
                                  "CRUCIBLE_NITS_SWEEP": "1"}, budget=5.0, nits=True, repo_files=self.BIG)
        self.assertTrue([c for c in calls if c["kind"] == "bug_sweep"])
        self.assertTrue([c for c in calls if c["kind"] == "nit_sweep"])

    def test_recall_first_is_ignored_and_the_notes_are_skipped(self):
        from unittest import mock
        with mock.patch.object(V, "docs_note", side_effect=AssertionError("note built")), \
                mock.patch.object(V, "callers_note", side_effect=AssertionError("note built")):
            r, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single", "CRUCIBLE_RECALL_FIRST": "1"}, budget=5.0,
                                 nits=True, draft=self.DRAFT, repo_files=self.BIG)
        self.assertNotIn("recall_first", r)
        rev = [c for c in calls if c["kind"] == "review"]
        self.assertEqual(len(rev), 1)
        self.assertIn(V.CAP_SENTENCE, rev[0]["prompt"])
        self.assertNotIn(V.RECALL_SENTENCE, rev[0]["prompt"])
        self.assertEqual(rev[0]["schema"]["properties"]["findings"]["maxItems"], 10)

    def test_an_indexed_pass_is_on_record_and_in_the_report(self):
        r, _ = self._run(env={"CRUCIBLE_FIRST_PASS": "single"}, budget=5.0, repo_files=self.BIG)   # 60,663 chars
        self.assertEqual(r["coverage"]["indexed"], ["a.py", "b.py", "c.py"])
        self.assertTrue(r["coverage"]["chunks"][0]["indexed"])
        self.assertIn("3 file(s) shown as an index", V.report(r, {}))
        # a cache hit (a --force re-run of the same commit) keeps it: the pass's chunk is the same index
        from unittest import mock
        real = V.cache_hit
        with mock.patch.object(V, "cache_hit", lambda key, budget, kind="other":
                               {"summary": "s", "findings": []} if kind == "review" else real(key, budget, kind)):
            r, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single"}, budget=5.0, repo_files=self.BIG)
        self.assertFalse([c for c in calls if c["kind"] == "review"])
        self.assertTrue(r["coverage"]["chunks"][0]["cached"])
        self.assertEqual(r["coverage"]["indexed"], ["a.py", "b.py", "c.py"])
        r, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single"}, budget=5.0)          # a small diff is inlined
        self.assertIn("y29 = 29", [c for c in calls if c["kind"] == "review"][0]["prompt"])
        self.assertNotIn("indexed", r["coverage"])
        self.assertNotIn("shown as an index", V.report(r, {}))

    def test_the_second_seat_keeps_its_brief(self):
        r, calls = self._run(env={"CRUCIBLE_FIRST_PASS": "single", "CRUCIBLE_SEATS": "2"}, budget=5.0,
                             repo_files=self.BIG)
        s2 = [c for c in calls if c["kind"] == "seat2"]
        self.assertTrue(s2)
        self.assertTrue(all("This pass covers" in c["prompt"] and V.SINGLE_ANGLES not in c["prompt"] for c in s2))

    def test_sweeps_follow_the_round_not_the_env(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"CRUCIBLE_FIRST_PASS": "single", "CRUCIBLE_NITS_SWEEP": "auto",
                                          "CRUCIBLE_BUG_SWEEP": "auto"}):
            self.assertIsNone(V.sweep_skip_reason(5.0, 0.1, 4.0))                  # an incremental (chunked) round
            self.assertIsNone(V.bug_sweep_skip_reason(5.0, 0.1, 4.0))
            self.assertIn("single-context", V.sweep_skip_reason(5.0, 0.1, 4.0, single=True))
            self.assertIn("single-context", V.bug_sweep_skip_reason(5.0, 0.1, 4.0, single=True))

    def test_a_stored_review_is_not_reused_across_the_knob(self):
        old = {"status": "done", "inputs": {"base": "b", "draft": None, "draft_sha": None}}
        self.assertIn("CRUCIBLE_FIRST_PASS=single now",
                      V.stale_inputs(old, dict(old["inputs"], first_pass="single")))
        self.assertIn("CRUCIBLE_FIRST_PASS=chunked now",
                      V.stale_inputs(dict(old, inputs=dict(old["inputs"], first_pass="single")), old["inputs"]))


class TestReviewEffort(unittest.TestCase):
    """CRUCIBLE_REVIEW_EFFORT: the first pass's reasoning effort (default high). cp-s1's single pass at effort high was
    $1.00 of $1.64/PR (eval/NOTES 2026-12-05); only the first-pass review calls change."""
    _f = staticmethod(TestSecondSeat._f)
    _run = TestSecondSeat._run

    def test_unset_or_high_changes_nothing(self):
        r0, c0 = self._run(budget=5.0, nits=True, repo_files=TestSinglePass.BIG)
        r1, c1 = self._run(env={"CRUCIBLE_REVIEW_EFFORT": "High "}, budget=5.0, nits=True, repo_files=TestSinglePass.BIG)
        self.assertEqual([TestRecallFirst.same(c) for c in c0], [TestRecallFirst.same(c) for c in c1])
        for r, calls in ((r0, c0), (r1, c1)):
            self.assertEqual(r["status"], "done")
            self.assertNotIn("review_effort", r)
            self.assertNotIn("review_effort", r["inputs"])
            self.assertTrue(all(c["effort"] == "high" for c in calls if c["kind"] == "review"))
        # the default key is the one stored before the knob: sha256(model + NUL + prompt)
        import hashlib
        self.assertEqual(V.pass_key("m", "p"), hashlib.sha256(b"m\0p").hexdigest()[:32])
        self.assertEqual(V.pass_key("m", "p", "high"), V.pass_key("m", "p"))
        self.assertNotEqual(V.pass_key("m", "p", "medium"), V.pass_key("m", "p"))
        self.assertNotEqual(V.pass_key("m", "p", "medium"), V.pass_key("m", "p", "low"))

    def test_medium_reaches_only_the_review_calls(self):
        for env in ({"CRUCIBLE_REVIEW_EFFORT": "medium"},
                    {"CRUCIBLE_REVIEW_EFFORT": "medium", "CRUCIBLE_FIRST_PASS": "single"}):
            r, calls = self._run(env=env, budget=5.0, nits=True, repo_files=TestSinglePass.BIG)
            self.assertEqual(r["status"], "done")
            self.assertEqual(r["review_effort"], "medium")
            self.assertEqual(r["inputs"]["review_effort"], "medium")
            rev = [c for c in calls if c["kind"] == "review"]
            self.assertTrue(rev)
            self.assertTrue(all(c["effort"] == "medium" for c in rev))
            others = [c for c in calls if c["kind"] != "review"]
            self.assertTrue(others)                                                # verification etc. still ran
            self.assertFalse([c["kind"] for c in others if c["effort"] == "medium" and c["kind"] != "nit_sweep"])

    def test_seats_sweeps_and_verification_keep_their_effort(self):
        for env in ({"CRUCIBLE_REVIEW_EFFORT": "low", "CRUCIBLE_SEATS": "2", "CRUCIBLE_NITS_SWEEP": "1"},
                    {"CRUCIBLE_REVIEW_EFFORT": "low", "CRUCIBLE_SEATS": "2", "CRUCIBLE_FIRST_PASS": "single",
                     "CRUCIBLE_BUG_SWEEP": "1", "CRUCIBLE_NITS_SWEEP": "1"}):
            r, calls = self._run(env=env, budget=5.0, nits=True, repo_files=TestSinglePass.BIG)
            self.assertEqual(r["status"], "done")
            kinds = {c["kind"] for c in calls}
            self.assertTrue({"review", "seat2", "nit_sweep", "verify"} <= kinds, kinds)   # the bug sweep yields to a seat
            self.assertTrue(all(c["effort"] == "low" for c in calls if c["kind"] == "review"))
            self.assertFalse([c["kind"] for c in calls if c["kind"] != "review" and c["effort"] == "low"])

    def test_a_cached_high_pass_does_not_serve_a_medium_run(self):
        from unittest import mock
        real, seen = V.pass_key, []

        def spy(model, key_prompt, effort="high"):
            seen.append((effort, real(model, key_prompt, effort), real(model, key_prompt)))
            return seen[-1][1]
        for env, want in ((None, "high"), ({"CRUCIBLE_REVIEW_EFFORT": "medium"}, "medium"),
                          ({"CRUCIBLE_REVIEW_EFFORT": "low", "CRUCIBLE_FIRST_PASS": "single"}, "low")):
            seen.clear()
            with mock.patch.object(V, "pass_key", spy):
                r, _ = self._run(env=env, budget=5.0)
            self.assertEqual(r["status"], "done")
            self.assertTrue(seen)
            for effort, key, default_key in seen:                  # every review pass's key carries the effort
                self.assertEqual(effort, want)
                self.assertEqual(key == default_key, want == "high")

    def test_a_bad_value_stops_the_review(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"CRUCIBLE_REVIEW_EFFORT": "mediun"}):
            with self.assertRaises(U.Failed) as e:
                V.review_effort()
        self.assertIn("low, medium, high", str(e.exception))
        with self.assertRaises(U.Failed):
            self._run(env={"CRUCIBLE_REVIEW_EFFORT": "max"}, budget=5.0)

    def test_a_stored_review_is_not_reused_across_the_knob(self):
        old = {"status": "done", "inputs": {"base": "b", "draft": None, "draft_sha": None}}
        self.assertIsNone(V.stale_inputs(old, dict(old["inputs"])))
        self.assertIn("CRUCIBLE_REVIEW_EFFORT=medium now", V.stale_inputs(old, dict(old["inputs"], review_effort="medium")))
        self.assertIn("effort medium (CRUCIBLE_REVIEW_EFFORT=high now",
                      V.stale_inputs(dict(old, inputs=dict(old["inputs"], review_effort="medium")), old["inputs"]))


class TestRecallFirst(unittest.TestCase):
    """CRUCIBLE_RECALL_FIRST=1: the first seat is asked for every supportable problem (no "at most 10", no maxItems,
    no "an empty list is a good answer", two flaws at one line are two), and checks the PR's title and body as a spec
    in every pass. 9 of TRAIN's 13 missed high items were never raised (eval/NOTES 2026-11-24)."""
    _f = staticmethod(TestSecondSeat._f)
    _run = TestSecondSeat._run
    DRAFT = "# Retry uploads on 503\n\nUploads now retry up to 3 times on a 503, with backoff. No behaviour change otherwise.\n"
    # the prompt shows the project as its slug, where a temp dir's "__" reads as "/" (crucible-repo-ab__cd ->
    # crucible-repo-ab/cd), so the random suffix may hold slashes: ~1 run in 200 failed on it (eval/NOTES 2026-11-27)
    same = staticmethod(lambda c: re.sub(r"\b[0-9a-f]{7,40}\b", "H", re.sub(r"crucible-(repo|home)-[\w/]*", "R",
                                                                             c["prompt"])))

    def test_off_by_default_prompts_and_schema_unchanged(self):
        for nits in (None, True):
            r0, c0 = self._run(budget=5.0, nits=nits, draft=self.DRAFT)
            r1, c1 = self._run(env={"CRUCIBLE_RECALL_FIRST": "0"}, budget=5.0, nits=nits, draft=self.DRAFT)
            self.assertEqual([self.same(c) for c in c0], [self.same(c) for c in c1])
            for r, calls in ((r0, c0), (r1, c1)):
                self.assertNotIn("recall_first", r)
                rev = [c for c in calls if c["kind"] == "review"]
                self.assertTrue(rev)
                for c in rev:
                    self.assertIn(V.CAP_SENTENCE, c["prompt"])
                    self.assertNotIn("What the PR says it does", c["prompt"])
                    self.assertIs(c["schema"], V.FINDINGS_NITS_SCHEMA if nits else V.FINDINGS_SCHEMA)
                    self.assertEqual(c["schema"]["properties"]["findings"]["maxItems"], 10)

    def test_on_lifts_the_cap_and_checks_the_spec_in_every_pass(self):
        r, calls = self._run(env={"CRUCIBLE_RECALL_FIRST": "1"}, budget=5.0, nits=True, passes=2, draft=self.DRAFT)
        self.assertEqual(r["recall_first"], {"cut_passes": 0, "cut_findings": 0})
        rev = [c for c in calls if c["kind"] == "review"]
        self.assertEqual(len(rev), 2)
        for c in rev:
            p = c["prompt"]
            self.assertNotIn(V.CAP_SENTENCE, p)
            self.assertNotIn("An empty list is a good answer", p)
            self.assertIn("two different flaws at the same line are two", p)
            self.assertNotIn("maxItems", c["schema"]["properties"]["findings"])
            self.assertEqual(c["schema"]["properties"]["nits"]["maxItems"], V.NITS_MAX_PER_PASS)   # the rest is kept
            # the description is in every pass (pass 2 used to see "(reviewed in pass 1)" only), after the rules
            self.assertIn("Retry uploads on 503", p[p.index("What the PR says it does"):p.index("Commits in this change:")])
            self.assertLess(p.index("Project rules:"), p.index("What the PR says it does"))
        self.assertNotIn("Retry uploads on 503", rev[1]["prompt"].split("What the PR says it does")[0])
        self.assertEqual(V.FINDINGS_SCHEMA["properties"]["findings"]["maxItems"], 10)      # module schemas untouched
        self.assertEqual(V.FINDINGS_NITS_SCHEMA["properties"]["findings"]["maxItems"], 10)

    def test_on_keeps_more_than_ten_findings_up_to_the_guard(self):
        many = [self._f(f"distinct flaw {chr(97 + i % 26)}{i} in handler{i}", 3 * i + 1, "medium")
                for i in range(V.RECALL_FINDINGS_MAX + 5)]
        n = lambda r: sum(f.get("source") == "review" for f in r["findings"] + r["dropped"])
        r_off, _ = self._run(budget=None, review_out=many, repo_files=self.BIG)
        r_on, _ = self._run(env={"CRUCIBLE_RECALL_FIRST": "1"}, budget=None, review_out=many, repo_files=self.BIG)
        self.assertEqual(n(r_off), 10)
        self.assertEqual(n(r_on), V.RECALL_FINDINGS_MAX)
        self.assertEqual(r_on["recall_first"], {"cut_passes": 1, "cut_findings": 5})    # the cut is on record
        # a critical written last survives the cut; the dropped are the least severe
        late = many + [self._f("critical flaw written last", 150, "critical")]
        r_late, _ = self._run(env={"CRUCIBLE_RECALL_FIRST": "1"}, budget=None, review_out=late, repo_files=self.BIG)
        self.assertIn("critical flaw written last", [f["title"] for f in r_late["findings"] + r_late["dropped"]])
        self.assertEqual(r_late["recall_first"], {"cut_passes": 1, "cut_findings": 6})
        # within a grade the written order stands: the survivors are the critical plus the first 39 mediums written
        kept = {f["title"] for f in r_late["findings"] + r_late["dropped"] if f.get("source") == "review"}
        self.assertEqual(kept, {"critical flaw written last"} | {f["title"] for f in many[:V.RECALL_FINDINGS_MAX - 1]})

    def test_an_incremental_round_does_not_carry_across_the_knob(self):
        from unittest import mock
        repo = make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
        home = tempfile.mkdtemp(prefix="crucible-home-")

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            if kw.get("kind") == "review":
                return {"summary": "s", "findings": [self._f("division by zero in f", 1)]}, 0.0
            return {"keep": True, "severity": "important", "method": "read", "actions": "", "evidence": "e",
                    "confidence": "high"}, 0.0

        def run(knob):
            with mock.patch.dict(os.environ, {"CRUCIBLE_RECALL_FIRST": knob, "CRUCIBLE_CACHE": os.path.join(home, "c")}):
                d = V.run_review(repo, "main", offline=True, skip_checks=True, log=lambda *_: None)
            return U.read_json(os.path.join(d, "review.json"))
        with mock.patch.object(V, "HOME", home), mock.patch.object(U, "HOME", home), mock.patch.object(V, "claude", fake):
            run("0")
            for knob, carried in (("0", True), ("1", False), ("1", True), ("0", False)):
                with open(os.path.join(repo, "a.py"), "a") as fh:
                    fh.write(f"y = '{knob}{carried}'\n")
                U.git(repo, "commit", "-qam", "more")
                r = run(knob)
                self.assertEqual(bool((r.get("incremental") or {}).get("from")), carried, (knob, carried))

    BIG = ({"a.py": "x = 1\n"}, {"a.py": "".join(f"y{i} = {i}\n" for i in range(200))})

    def test_no_description_no_spec_block(self):
        _r, calls = self._run(env={"CRUCIBLE_RECALL_FIRST": "1"}, budget=5.0)
        for c in (c for c in calls if c["kind"] == "review"):
            self.assertNotIn("What the PR says it does", c["prompt"])
            self.assertIn("Report EVERY problem", c["prompt"])

    def test_second_seat_brief_is_not_changed(self):
        _r0, c0 = self._run(env={"CRUCIBLE_SEATS": "2"}, budget=5.0, nits=True, draft=self.DRAFT)
        _r1, c1 = self._run(env={"CRUCIBLE_SEATS": "2", "CRUCIBLE_RECALL_FIRST": "1"}, budget=5.0, nits=True,
                            draft=self.DRAFT)
        s0 = [self.same(c) for c in c0 if c["kind"] == "seat2"]
        self.assertTrue(s0)
        self.assertEqual(s0, [self.same(c) for c in c1 if c["kind"] == "seat2"])
        self.assertIs([c for c in c1 if c["kind"] == "seat2"][0]["schema"], V.FINDINGS_SCHEMA)

    def test_a_stored_review_is_not_reused_across_the_knob(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"CRUCIBLE_RECALL_FIRST": "0"}):
            off = V.review_inputs(".", "b", lens=True)
        with mock.patch.dict(os.environ, {"CRUCIBLE_RECALL_FIRST": "1"}):
            on = V.review_inputs(".", "b", lens=True)
        self.assertNotIn("recall_first", off)                         # stored reviews from before still match
        self.assertTrue(on["recall_first"])
        done = lambda inp: {"status": "done", "inputs": inp}
        self.assertIn("CRUCIBLE_RECALL_FIRST=1", V.stale_inputs(done(off), on))
        self.assertIn("CRUCIBLE_RECALL_FIRST=0", V.stale_inputs(done(on), off))   # another brief: not a superset
        self.assertIsNone(V.stale_inputs(done(on), dict(on)))
        self.assertIsNone(V.stale_inputs(done(off), dict(off)))

    def test_spec_survives_lens_prompt_and_braces(self):
        ch = {"files": ["a.py"], "text": "+x"}
        args = ("o__r", "a" * 40, "b" * 40, ch, "R", "M", "F", "L", ["a.py"])
        p = V.review_prompt(*args, recall=True, spec="# Fix {name} lookup\n\nbody")
        self.assertIn("# Fix {name} lookup", p)
        self.assertIn("What the PR says it does", V.lens_prompt(p))
        long = V.review_prompt(*args, recall=True, spec="x" * (V.RECALL_SPEC_CHARS + 500))
        self.assertIn("x" * V.RECALL_SPEC_CHARS, long); self.assertNotIn("x" * (V.RECALL_SPEC_CHARS + 1), long)
        self.assertEqual(V.review_prompt(*args), V.review_prompt(*args, spec="ignored when recall is off"))


class TestVerifyBatch(unittest.TestCase):
    """CRUCIBLE_VERIFY_BATCH=1 (focus item d): the review's findings are verified a batch per call and kept unless
    disproved with cited code; a second model audits the drops and restores the ones that rest on a doubt."""
    _f = staticmethod(TestSecondSeat._f)
    _run = TestSecondSeat._run
    same = staticmethod(TestRecallFirst.same)

    @staticmethod
    def _v(i, keep, severity="important", counter="", disproof="none", confidence="high"):
        return {"index": i, "keep": keep, "severity": severity, "confidence": confidence, "method": "read",
                "disproof": disproof, "counter_evidence": counter, "evidence": f"e{i}"}

    def _answer(self, verdicts, audits=None, audit_error=None):
        """on_call: the batched verifier answers by the claim titles in its prompt (verdicts: title -> (keep, sev,
        counter)); the drop audit restores the titles in `audits`."""
        def on_call(prompt, model, schema, kind):
            if schema is V.AUDIT_SCHEMA:
                if audit_error:
                    raise U.Failed(audit_error)
                rows = re.findall(r"^\[(\d+)\] (.*?) \(at ", prompt, re.M)
                return {"audits": [{"index": int(i), "restore": t in (audits or ()), "reason": f"doubt {t}"}
                                   for i, t in rows]}, 0.02
            if schema in (V.BATCH_VERDICTS_SCHEMA, V.BATCH_VERDICTS_SITES_SCHEMA):
                rows = re.findall(r"^\[(\d+)\] (.*?) \(at ", prompt, re.M)
                return {"verdicts": [self._v(int(i), *verdicts[t]) for i, t in rows if t in verdicts]}, 0.05
            return None
        return on_call

    def test_off_by_default_nothing_changes(self):
        r0, c0 = self._run(budget=5.0, nits=True)
        r1, c1 = self._run(env={"CRUCIBLE_VERIFY_BATCH": "0"}, budget=5.0, nits=True)
        self.assertEqual([self.same(c) for c in c0], [self.same(c) for c in c1])
        for r, calls in ((r0, c0), (r1, c1)):
            self.assertNotIn("verify_batch", r); self.assertNotIn("verify_batch", r["inputs"])
            self.assertFalse([c for c in calls if c["schema"] in (V.BATCH_VERDICTS_SCHEMA, V.AUDIT_SCHEMA)])
            self.assertEqual(sum(c["kind"] == "verify" for c in calls), 2)           # one per finding, as before
            self.assertNotIn("kept unless disproved", V.report(r, {}))

    def test_on_keeps_unless_disproved_and_audits_the_drops(self):
        many = [self._f("division by zero in f", 1, problem="the reviewer's long argument"),
                self._f("unclosed socket in g", 5, "medium"),
                self._f("race on the counter", 9),
                self._f("missing timeout on fetch", 12),
                self._f("token logged at info", 15, "medium")]
        ans = {"division by zero in f": (True, "critical"),
               "unclosed socket in g": (True, "low"),
               "race on the counter": (False, "important", "Could not reproduce; other handlers do the same."),
               "missing timeout on fetch": (False, "medium", "a.py:3 sets timeout=5 on the session, so every fetch has one",
                                            "line"),
               "token logged at info": (False, "medium", "ran `python3 -c 'import a; a.log()'`: the token prints redacted",
                                        "command")}
        r, calls = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=None, review_out=many,
                             on_call=self._answer(ans, audits=("missing timeout on fetch",)))
        vb_calls = [c for c in calls if c["schema"] is V.BATCH_VERDICTS_SCHEMA]
        self.assertEqual(len(vb_calls), 1)                                   # five claims, one call
        self.assertFalse([c for c in calls if c["kind"] == "verify" and c not in vb_calls])
        p = vb_calls[0]["prompt"]
        self.assertEqual((vb_calls[0]["model"], vb_calls[0]["tools"]), (U.MODELS["sonnet"], U.TOOLS_RUN))
        self.assertIn("keep = false only when you found concrete counter-evidence", p)
        self.assertNotIn("the reviewer's long argument", p)                  # claim and test only, as one per call
        self.assertIn("[4] token logged at info (at a.py:15", p)
        by = {f["title"]: f for f in r["findings"]}
        self.assertEqual((by["division by zero in f"]["severity"], by["division by zero in f"]["verification"]["status"]),
                         ("critical", "verified"))
        self.assertEqual(by["unclosed socket in g"]["severity"], "low")       # its honest severity
        race = by["race on the counter"]["verification"]                      # a "no" that cites nothing: a doubt
        self.assertEqual((race["status"], race["counter_evidence"]), ("disputed", ans["race on the counter"][2]))
        self.assertNotIn("audit", race)
        audit = [c for c in calls if c["schema"] is V.AUDIT_SCHEMA]
        self.assertEqual(len(audit), 1)
        self.assertEqual((audit[0]["model"], audit[0]["tools"], audit[0]["kind"]), (U.MODELS["opus"], None, "drop_audit"))
        self.assertIn("missing timeout on fetch", audit[0]["prompt"]); self.assertNotIn("race on the counter", audit[0]["prompt"])
        restored = by["missing timeout on fetch"]
        self.assertEqual((restored["verification"]["status"], restored["severity"]), ("disputed", "medium"))
        self.assertEqual(restored["verification"]["audit"], {"model": U.MODELS["opus"], "reason": "doubt missing timeout on fetch"})
        self.assertEqual([f["title"] for f in r["dropped"]], ["token logged at info"])
        self.assertEqual(r["dropped"][0]["verification"]["status"], "dropped")
        vb = r["verify_batch"]
        self.assertEqual({k: vb[k] for k in ("model", "calls", "verified", "disputed", "dropped", "unverified")},
                         {"model": U.MODELS["sonnet"], "calls": 1, "verified": 2, "disputed": 2, "dropped": 1, "unverified": 0})
        self.assertEqual({k: vb["audit"][k] for k in ("model", "audited", "restored")}, {"model": U.MODELS["opus"], "audited": 2, "restored": 1})
        self.assertAlmostEqual(vb["cost_usd"], 0.07); self.assertAlmostEqual(vb["audit"]["cost_usd"], 0.02)
        self.assertTrue(r["inputs"]["verify_batch"])
        self.assertIn("Verified in batches, kept unless disproved (claude-sonnet-5-5, 1 call(s)): 2 verified, 2 disputed "
                      "(kept), 1 dropped, 0 unverified; drop audit (claude-opus-5-5): 1 of 2 restored", V.report(r, {}))
        self.assertFalse([f for f in r["findings"] if V.verify_failed(f)])     # nothing here needs a re-run

    def test_a_missing_verdict_or_failed_audit_fails_closed(self):
        many = [self._f("division by zero in f", 1), self._f("missing timeout on fetch", 12)]
        ans = {"missing timeout on fetch": (False, "medium", "a.py:3 sets timeout=5", "line")}
        r, _ = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=None, review_out=many,
                         on_call=self._answer(ans, audit_error="model call failed: boom"))
        by = {f["title"]: f for f in r["findings"]}
        v = by["division by zero in f"]["verification"]                       # no verdict for it: kept, retryable
        self.assertEqual((v["status"], v["reason"]), ("unverified", "no verdict returned for this claim"))
        self.assertTrue(V.verify_retryable(by["division by zero in f"]))
        self.assertEqual(r["dropped"], [])                                    # the audit failed: kept, disputed
        t = by["missing timeout on fetch"]
        self.assertEqual((t["verification"]["status"], t["severity"]), ("disputed", "medium"))
        self.assertIn("the audit failed: model call failed: boom", t["verification"]["audit"]["reason"])
        self.assertIn("boom", r["verify_batch"]["audit"]["error"])
        self.assertEqual((r["verify_batch"]["unverified"], r["verify_batch"]["disputed"], r["verify_batch"]["dropped"]),
                         (1, 1, 0))
        self.assertIn("(failed: model call failed: boom)", V.report(r, {}))

    def test_batches_of_six_blocking_first_under_a_limit(self):
        many = [self._f(f"distinct flaw {chr(97 + i)}{i} in handler{i}", 3 * i + 1, "important" if i % 2 else "medium")
                for i in range(9)]
        ans = {f["title"]: (True, f["severity"]) for f in many}
        r, calls = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=5.0, review_out=many, on_call=self._answer(ans))
        vb = [c["prompt"] for c in calls if c["schema"] is V.BATCH_VERDICTS_SCHEMA]
        self.assertEqual(len(vb), 2)                                           # 4 important, 5 medium: apart
        self.assertEqual([len(re.findall(r"^\[\d+\] ", p, re.M)) for p in vb], [4, 5])
        self.assertIn("proposed severity important", vb[0]); self.assertNotIn("proposed severity medium", vb[0])
        self.assertEqual(r["verify_batch"]["calls"], 2)
        self.assertEqual(len(r["findings"]), 9)
        r2, calls2 = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=None, review_out=many, on_call=self._answer(ans))
        self.assertEqual(sorted(len(re.findall(r"^\[\d+\] ", c["prompt"], re.M)) for c in calls2   # run in parallel
                                if c["schema"] is V.BATCH_VERDICTS_SCHEMA), [3, 6])   # no limit: by file and line only

    def test_no_exec_reads_only_and_a_claimed_run_is_a_read(self):
        def on_call(prompt, model, schema, kind):
            if schema is V.BATCH_VERDICTS_SCHEMA:
                return {"verdicts": [dict(self._v(i, True), method="executed") for i in range(2)]}, 0.0
            return None
        r, calls = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=None, on_call=on_call, no_exec=True)
        c = next(c for c in calls if c["schema"] is V.BATCH_VERDICTS_SCHEMA)
        self.assertEqual(c["tools"], U.TOOLS_READ)
        self.assertIn(V.NO_EXEC_NOTE, c["prompt"]); self.assertNotIn("npx vitest", c["prompt"])
        self.assertEqual({f["verification"]["method"] for f in r["findings"] if f["source"] == "review"}, {"read"})

    def test_citation_rule(self):
        v = lambda kind, text: self._v(0, False, counter=text, disproof=kind)
        for kind, text in (("line", "a.py:3 sets timeout=5"), ("line", "see src/x/y.ts:120"),
                           ("command", "`python3 -c 'import a'` prints 5"), ("command", "`grep -rn fetch_all src`: none"),
                           ("command", "ran `npm test`: 12 passing"), ("line", "could not run it, but a.py:3 sets timeout=5")):
            self.assertTrue(V.cited(v(kind, text)), (kind, text))
        # a doubt (declared or not), and a declared kind without the citation it needs: a name in backticks is not a
        # command, and nothing at all is a doubt
        for kind, text in (("none", "a.py:3 sets timeout=5"), ("none", "Could not reproduce."), (None, "a.py:3"),
                           ("line", "Other handlers do the same; predates this change."), ("line", "`a.py` handles it"),
                           ("command", "could not run anything"), ("command", "ran it: no output"), ("command", ""),
                           ("command", "Other handlers do the same (see `handlers`), predates this change"),
                           ("command", "`foo` is pre-existing"), ("command", "couldn't run `pytest` here"),
                           ("command", "It ran out of time; `retry_loop` already handles it"),
                           ("command", "`foo` is pre-existing and `bar` too"), ("command", "see `a`, then `b`"),
                           ("line", ""), ("bogus", "a.py:3 `x y`")):
            self.assertFalse(V.cited(v(kind, text)), (kind, text))
        self.assertFalse(V.cited(None)); self.assertFalse(V.cited({}))

    def test_audit_answers_by_index(self):
        from unittest import mock
        items = [(dict(self._f(t, n), id=t), self._v(n, False, counter="a.py:3", disproof="line"))
                 for n, t in enumerate(("a", "b", "c"))]
        for audits, want in (([{"index": 0, "restore": True, "reason": ""}, {"index": 1, "restore": False, "reason": "r"},
                               {"index": 2, "restore": False, "reason": "r"}], {0: ""}),
                             ([{"index": 1, "restore": False, "reason": "r"}],      # 0 and 2 unanswered: restored
                              {0: "the audit gave no answer for this claim", 2: "the audit gave no answer for this claim"}),
                             ([{"index": 7, "restore": False, "reason": "r"}, {"index": 0, "restore": False, "reason": "r"},
                               {"index": 1, "restore": False, "reason": "r"}, {"index": 2, "restore": False, "reason": "r"}],
                              {})):
            with mock.patch.object(V, "claude", lambda *a, **kw: ({"audits": audits}, 0.0)):
                self.assertEqual(V.audit_drops(items, ".", U.Budget(None), "m", fresh=True), (want, None))
        # end to end: a restore with an empty reason is kept, with a reason that doesn't say the audit failed
        def on_call(prompt, model, schema, kind):
            if schema is V.AUDIT_SCHEMA:
                return {"audits": [{"index": 0, "restore": True, "reason": ""}]}, 0.0
            if schema is V.BATCH_VERDICTS_SCHEMA:
                return {"verdicts": [self._v(0, False, counter="a.py:3 sets it", disproof="line")]}, 0.0
            return None
        r, _ = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=None, review_out=[self._f("missing timeout", 12)],
                         on_call=on_call)
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["findings"][0]["verification"]["audit"]["reason"], "restored by the audit")

    def test_a_doubt_declared_as_a_disproof_needs_the_audit_to_agree(self):
        """The code can't read prose: a doubt the verifier labels "command" with a real command in it reaches the
        audit, which restores it; without an audit answer it is kept. Only the audit's "no" drops it."""
        many = [self._f("missing timeout on fetch", 12)]
        doubt = (False, "important", "ran `pytest tests/test_a.py`: passed; could not reproduce the hang", "command")
        for audits, err, status in ((("missing timeout on fetch",), None, "disputed"), ((), "model call failed: x", "disputed"),
                                    ((), None, "dropped")):
            r, _ = self._run(env={"CRUCIBLE_VERIFY_BATCH": "1"}, budget=None, review_out=many,
                             on_call=self._answer({"missing timeout on fetch": doubt}, audits=audits, audit_error=err))
            f = (r["findings"] + r["dropped"])[0]
            self.assertEqual(f["verification"]["status"], status, (audits, err))
            self.assertEqual(f["verification"]["disproof"], "command")

    def test_a_short_answer_is_not_cached(self):
        from unittest import mock
        f = lambda t, ln: dict(self._f(t, ln), id=t)
        items = [(f("division by zero in f", 1), "code"), (f("missing timeout", 4), "code")]
        seen = []

        def fake(prompt, model, schema, cwd, budget=None, *a, **kw):
            seen.append(kw.get("kind"))
            if schema is V.AUDIT_SCHEMA:
                return {"audits": [{"index": 0, "restore": False, "reason": "r"}]}, 0.0
            return {"verdicts": [self._v(0, True)]}, 0.0                     # [1] has no verdict
        home = tempfile.mkdtemp(prefix="crucible-home-")
        with mock.patch.object(V, "claude", fake), mock.patch.dict(os.environ, {"CRUCIBLE_CACHE": home}):
            for _ in range(2):
                out = V.verify_batched(items, ".", U.Budget(None), "m")
                self.assertEqual([v is None for _, v, _ in out], [False, True])
            self.assertEqual(seen, ["verify", "verify"])                      # asked again, not replayed
            drops = [(items[0][0], self._v(0, False)), (items[1][0], self._v(1, False))]
            for _ in range(2):
                V.audit_drops(drops, ".", U.Budget(None), "m")
            self.assertEqual(seen[2:], ["drop_audit", "drop_audit"])
            # a full answer is cached
            seen.clear()
            full = lambda prompt, model, schema, cwd, budget=None, *a, **kw: (seen.append(1) or
                                                                             {"verdicts": [self._v(0, True), self._v(1, True)]}, 0.0)
            with mock.patch.object(V, "claude", full):
                V.verify_batched(items, ".", U.Budget(None), "m2"); V.verify_batched(items, ".", U.Budget(None), "m2")
            self.assertEqual(seen, [1])

    def test_audit_model_and_stored_reviews(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"CRUCIBLE_DROP_AUDIT_MODEL": ""}):
            self.assertEqual(V.audit_model(U.MODELS["opus"], U.MODELS["sonnet"]), U.MODELS["opus"])
            self.assertEqual(V.audit_model(U.MODELS["sonnet"], U.MODELS["sonnet"]), U.MODELS["opus"])
            self.assertEqual(V.audit_model(U.MODELS["sonnet"], U.MODELS["sonnet"], {U.MODELS["opus"]}), U.MODELS["fable"])
        with mock.patch.dict(os.environ, {"CRUCIBLE_DROP_AUDIT_MODEL": "haiku"}):
            self.assertEqual(V.audit_model(U.MODELS["opus"], U.MODELS["sonnet"]), U.MODELS["haiku"])
        with mock.patch.dict(os.environ, {"CRUCIBLE_VERIFY_BATCH": "0"}):
            off = V.review_inputs(".", "b", lens=True)
        with mock.patch.dict(os.environ, {"CRUCIBLE_VERIFY_BATCH": "1"}):
            on = V.review_inputs(".", "b", lens=True)
        self.assertNotIn("verify_batch", off)
        done = lambda inp: {"status": "done", "inputs": inp}
        self.assertIn("CRUCIBLE_VERIFY_BATCH=1", V.stale_inputs(done(off), on))
        self.assertIn("CRUCIBLE_VERIFY_BATCH=0", V.stale_inputs(done(on), off))
        self.assertIsNone(V.stale_inputs(done(on), dict(on)))


class TestBoundPins(unittest.TestCase):
    """Each bounded quantifier {m,n} that no other test held: an input at the bound and one past it, through the code
    that uses it, so moving a bound by one fails a test (eval/replays/bound_mutants.py runs those mutants). Left out,
    as equivalent on any input the code can get: readiness._ci_writers' `>{1,2}` (an unanchored search finds `>` or
    `>>` inside `>>>` either way), callsites' `\\.{0,3}` upper side (a JS rest is three dots), NAME_RX's lower side
    (_names drops names under 6 characters), and the lower sides of RESULT_RX's two gaps and ABSENCE_RX's gap (a \\b
    on each side needs a gap of 1). With those 7 left, 85 of the 92 one-step mutants are killed (eval/NOTES 11-29)."""

    def test_sha_prefix_takes_a_full_40_hex_sha(self):
        from crucible import cli
        self.assertEqual(cli._sha_prefix("A" * 40), "a" * 40)

    def test_a_fence_indented_three_spaces_is_a_fence_four_is_not(self):
        self.assertEqual(R._unfenced(["   ```", "code", "   ```", "after"]), [3])
        self.assertEqual(R._unfenced(["    ```", "x"]), [0, 1])          # 4 spaces: indented code, not a fence

    def test_names_six_to_sixty_one_characters(self):
        long = "a_" + "b" * 59                                              # 61 characters
        self.assertEqual(V._names({"title": f"`get_id` and `{long}` and `{long}c`"}), {"get_id", long})

    def test_text_ref_extension_of_one_to_ten_characters(self):
        g = lambda s: (m := V.TEXT_REF_RX.search(s)) and m.group(1)
        self.assertEqual(g("see main.c:12"), "main.c")
        self.assertEqual(g("see app.properties:3"), "app.properties")
        self.assertIsNone(g("see app.propertiesx:3"))

    def test_tally_allows_zero_to_two_words_before_findings(self):
        t = lambda s: bool(V._TALLY_RX.search(s))
        self.assertTrue(t("There are no findings."))
        self.assertTrue(t("No real blocking findings."))
        self.assertFalse(t("No real new blocking findings."))

    def test_issue_ref_gap_of_zero_to_twenty_characters(self):
        forms = S.body_stats(["Fixes#12", "Fixes " + "x" * 18 + " #12", "Fixes " + "x" * 19 + " #12"])["issue_ref_forms"]
        self.assertEqual(sorted(forms), ["fixes xxxxxxxxxxxxxxxxxx #N", "fixes#N"])

    def test_notes_section_heading_levels_one_to_six(self):
        m = lambda s: bool(S._NOTES_SECTION_RX.match(s))
        self.assertEqual([m(s) for s in ("# Notes", "###### Notes", "####### Notes", " Notes")], [True, True, False, False])

    def test_bold_lead_label_of_one_to_forty_characters(self):
        m = lambda s: bool(S._BOLD_LEAD_RX.match(s))
        self.assertEqual([m(f"**{x}** text") for x in ("A", "a" * 40, "a" * 41, "")], [True, True, False, False])

    def test_result_in_prose_gaps_sixty_and_thirty(self):
        ev = S.has_testing_evidence
        self.assertTrue(ev("On main " + "x" * 58 + " fails"))              # 60 characters between main and fails
        self.assertFalse(ev("On main " + "x" * 59 + " fails"))
        self.assertTrue(ev("It fails " + "x" * 28 + " on main"))            # 30 between fails and on
        self.assertFalse(ev("It fails " + "x" * 29 + " on main"))




class TestAnswerAfterCommit(unittest.TestCase):
    """DRG-283: `crucible answer` after committing the fix lands on the parent's review instead of refusing."""

    def _setup(self):
        from crucible import cli
        repo = make_repo({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
        project, parent = U.project_key(repo), sh(repo, "git", "rev-parse", "HEAD")
        d = os.path.join(V.HOME, "reviews", project, parent)
        os.makedirs(d, exist_ok=True)
        U.write_json(os.path.join(d, "review.json"), {"status": "done", "findings": [
            {"id": "f-1-x", "severity": "low"}], "coverage": {"complete": True}, "checks": {}})
        open(os.path.join(repo, "a.py"), "w").write("x = 3\n")
        sh(repo, "git", "commit", "-qam", "fix")
        return cli, repo, d

    def _answer(self, cli, repo, fid, any_branch=False, disposition="fixed"):
        import argparse, contextlib, io
        a = argparse.Namespace(id=fid, disposition=disposition, note="in the next commit", repo=repo, any_branch=any_branch)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_answer(a)
        return out.getvalue()

    def test_answer_lands_on_first_parent_review(self):
        cli, repo, d = self._setup()
        out = self._answer(cli, repo, "f-1-x")
        self.assertIn("HEAD~1", out)
        self.assertEqual(U.read_json(os.path.join(d, "answers.json"))["f-1-x"]["disposition"], "fixed")

    def test_answer_recomputes_the_stored_verdict(self):
        """Check-in 2026-12-12 21:00 ET: 377bc85 stored `verdict` at write only, so an answer left it stale. Answering
        the last open finding turns the stored verdict GREEN; a record from before 377bc85 gains the field."""
        cli, repo, d = self._setup()
        self.assertNotIn("verdict", U.read_json(os.path.join(d, "review.json")))
        self._answer(cli, repo, "f-1-x")
        rev = U.read_json(os.path.join(d, "review.json"))
        self.assertEqual(rev["verdict"], "GREEN")
        self.assertEqual(rev["findings"], [{"id": "f-1-x", "severity": "low"}])   # nothing else rewritten

    def test_stored_verdict_follows_a_blocking_answer_both_ways(self):
        """Self-review CR-997c29ce: a blocking finding answered `deferred` keeps the stored verdict NOT_GREEN, `fixed`
        turns it GREEN, and an answer that leaves the verdict as it is does not rewrite review.json."""
        from unittest import mock
        cli, repo, d = self._setup()
        p = os.path.join(d, "review.json")
        rev = U.read_json(p)
        rev["findings"] = [{"id": "f-1-x", "severity": "important"}]
        U.write_json(p, rev)
        self._answer(cli, repo, "f-1-x", disposition="deferred")
        self.assertEqual(U.read_json(p)["verdict"], "NOT_GREEN")
        self._answer(cli, repo, "f-1-x")
        self.assertEqual(U.read_json(p)["verdict"], "GREEN")
        with mock.patch.object(cli, "write_json", wraps=U.write_json) as w:
            self._answer(cli, repo, "f-1-x", disposition="refuted")       # still GREEN: answers.json only
        self.assertEqual([os.path.basename(c.args[0]) for c in w.call_args_list], ["answers.json"])

    def test_answer_waits_for_a_running_review_of_that_commit(self):
        """Self-review CR-c3c8daca: answer now rewrites review.json, and run_review's final write of the same file
        would race it. While run_review's lock on the commit is held, answer refuses and writes nothing."""
        import fcntl
        cli, repo, d = self._setup()
        before = open(os.path.join(d, "review.json")).read()
        with open(os.path.join(d, ".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(SystemExit) as e:
                self._answer(cli, repo, "f-1-x")
        self.assertIn("is running", str(e.exception.code))
        self.assertFalse(os.path.exists(os.path.join(d, "answers.json")))
        self.assertEqual(open(os.path.join(d, "review.json")).read(), before)
        self._answer(cli, repo, "f-1-x")                                   # lock released: it goes through
        self.assertEqual(U.read_json(os.path.join(d, "review.json"))["verdict"], "GREEN")

    def test_two_answers_at_once_both_land(self):
        """Self-review of 3cd9694 (dropped as pre-existing, fixed anyway): answers.json was read before the lock, so
        an answer written by another `crucible answer` in between was overwritten. It is re-read under the lock."""
        from unittest import mock
        from crucible import review as R
        cli, repo, _ = self._setup()
        d = os.path.join(V.HOME, "reviews", U.project_key(repo), sh(repo, "git", "rev-parse", "HEAD"))
        os.makedirs(d, exist_ok=True)     # HEAD's own review: answers.json is read once, by load()
        p = os.path.join(d, "review.json")
        U.write_json(p, {"status": "done", "coverage": {"complete": True}, "checks": {},
                         "findings": [{"id": "f-1-x", "severity": "low"}, {"id": "f-2-y", "severity": "low"}]})
        real_load = R.load

        def load_then_other_answer(r):   # the other answer lands after this one read answers.json
            out = real_load(r)
            U.write_json(os.path.join(d, "answers.json"), {"f-2-y": {"disposition": "refuted", "note": "o"}})
            return out
        with mock.patch.object(R, "load", load_then_other_answer):
            self._answer(cli, repo, "f-1-x")
        self.assertEqual(sorted(U.read_json(os.path.join(d, "answers.json"))), ["f-1-x", "f-2-y"])
        self.assertEqual(U.read_json(p)["verdict"], "GREEN")

    def test_two_answers_at_once_both_land_on_an_ancestor(self):
        """Self-review CR-97f6ca92: the same race on the ancestor path (the review is HEAD~1's): another answer written
        after the ancestor lookup is kept."""
        from unittest import mock
        cli, repo, d = self._setup()
        p = os.path.join(d, "review.json")
        rev = U.read_json(p)
        rev["findings"].append({"id": "f-2-y", "severity": "low"})
        U.write_json(p, rev)
        real = cli._answer_ancestor

        def found_then_other_answer(*a, **kw):
            out = real(*a, **kw)
            U.write_json(os.path.join(d, "answers.json"), {"f-2-y": {"disposition": "refuted", "note": "o"}})
            return out
        with mock.patch.object(cli, "_answer_ancestor", found_then_other_answer):
            self._answer(cli, repo, "f-1-x")
        self.assertEqual(sorted(U.read_json(os.path.join(d, "answers.json"))), ["f-1-x", "f-2-y"])
        self.assertEqual(U.read_json(p)["verdict"], "GREEN")

    def test_answer_rereads_a_review_that_finished_meanwhile(self):
        """CR-c3c8daca's other half: a review that finished between the read and the lock is re-read under the lock.
        If it no longer has the finding, nothing is written; if it does, its record (not the old one) is kept."""
        from unittest import mock
        cli, repo, d = self._setup()
        p = os.path.join(d, "review.json")
        newer = dict(U.read_json(p), findings=[{"id": "f-2-y", "severity": "low"}], summary="newer round")
        orig, calls = cli.read_json, {"n": 0}

        def later(path, *a, **kw):       # the ancestor lookup reads the old record; the read under the lock, a newer one
            if path == p:
                calls["n"] += 1
                if calls["n"] > 1:
                    return newer
            return orig(path, *a, **kw)
        with mock.patch.object(cli, "read_json", later):
            with self.assertRaises(SystemExit) as e:
                self._answer(cli, repo, "f-1-x")
        self.assertIn("changed while answering", str(e.exception.code))
        self.assertEqual(calls["n"], 2)
        self.assertFalse(os.path.exists(os.path.join(d, "answers.json")))
        newer["findings"].append({"id": "f-1-x", "severity": "low"})
        calls["n"] = 0
        with mock.patch.object(cli, "read_json", later):
            self._answer(cli, repo, "f-1-x")
        rev = U.read_json(p)
        self.assertEqual(rev["summary"], "newer round")                    # the newer record, with the new verdict
        self.assertEqual(rev["verdict"], "NOT_GREEN")                      # f-2-y is unanswered

    def test_unknown_finding_still_refuses(self):
        cli, repo, d = self._setup()
        with self.assertRaises(SystemExit) as e:
            self._answer(cli, repo, "f-9-nope")
        self.assertIn("no stored review of", str(e.exception.code))
        self.assertFalse(os.path.exists(os.path.join(d, "answers.json")))

    def _review(self, repo, rev, ids):
        d = os.path.join(V.HOME, "reviews", U.project_key(repo), sh(repo, "git", "rev-parse", rev))
        os.makedirs(d, exist_ok=True)
        U.write_json(os.path.join(d, "review.json"), {"status": "done", "findings": [
            {"id": i, "severity": "low"} for i in ids], "coverage": {"complete": True}, "checks": {}})
        return d

    def _commit(self, repo, k):
        open(os.path.join(repo, "a.py"), "w").write(f"x = {k}\n")
        sh(repo, "git", "commit", "-qam", f"c{k}")

    def test_nearest_ancestor_with_the_id_wins(self):
        cli, repo, d2 = self._setup()            # f-1-x review, then the fix commit
        self._commit(repo, 4)
        d1 = self._review(repo, "HEAD~1", ["f-2-y"])   # the fix commit's review lacks the id
        self._commit(repo, 5)                    # now: HEAD~2 reviewed without f-1-x, HEAD~3 with it
        out = self._answer(cli, repo, "f-1-x")
        self.assertIn("(HEAD~3)", out)
        self.assertIn("not HEAD", out)
        self.assertFalse(os.path.exists(os.path.join(d1, "answers.json")))
        self.assertIn("f-1-x", U.read_json(os.path.join(d2, "answers.json")))

    def test_review_past_the_bound_needs_the_store_search(self):
        from crucible import cli
        cli_, repo, d = self._setup()            # review at HEAD~1
        for k in range(cli.ANSWER_ANCESTORS - 1):
            self._commit(repo, 10 + k)           # review at HEAD~ANSWER_ANCESTORS: still in reach
        self.assertIn(f"(HEAD~{cli.ANSWER_ANCESTORS})", self._answer(cli_, repo, "f-1-x"))
        os.remove(os.path.join(d, "answers.json"))
        self._commit(repo, 99)                   # one more: past the bound, so only the store search reaches it
        out = self._answer(cli_, repo, "f-1-x")
        self.assertIn(f"not on HEAD's last {cli.ANSWER_ANCESTORS} first-parent commits", out)
        self.assertIn("f-1-x", U.read_json(os.path.join(d, "answers.json")))

    def test_rebased_off_the_line_finds_the_stored_review(self):
        # 12-03 21:00 ET: the finding was on a pre-rebase commit; HEAD's first-parent line never contains it
        cli, repo, d = self._setup()              # review of the parent, then a fix commit
        old = sh(repo, "git", "rev-parse", "HEAD~1")
        branch = sh(repo, "git", "rev-parse", "--abbrev-ref", "HEAD")
        U.write_json(os.path.join(U.project_dir(U.project_key(repo)), "branches.json"), {branch: [old]})
        sh(repo, "git", "reset", "-q", "--hard", "HEAD~1")
        open(os.path.join(repo, "a.py"), "w").write("x = 7\n")
        sh(repo, "git", "commit", "-q", "--amend", "-am", "rewritten")   # the reviewed commit is now off HEAD's line
        out = self._answer(cli, repo, "f-1-x")
        self.assertIn("(this branch: not on HEAD's last", out)
        self.assertNotIn("newest of", out)
        self.assertEqual(U.read_json(os.path.join(d, "answers.json"))["f-1-x"]["disposition"], "fixed")

    def _stored(self, repo, sha, fid, **rec):
        p = os.path.join(V.HOME, "reviews", U.project_key(repo), sha)
        os.makedirs(p, exist_ok=True)
        U.write_json(os.path.join(p, "review.json"), {"status": "done", "findings": [{"id": fid, "severity": "low"}],
                                                      "coverage": {"complete": True}, "checks": {}, **rec})
        return p

    def test_store_search_takes_the_newest_review(self):
        cli, repo, d = self._setup()
        older = self._stored(repo, "a" * 40, "f-3-z", finished="2026-12-01T10:00:00")
        newer = self._stored(repo, "b" * 40, "f-3-z", started="2026-12-02T09:00:00")     # no `finished`: `started`
        failed = self._stored(repo, "c" * 40, "f-3-z", finished="2026-12-03T10:00:00", status="failed")
        with self.assertRaises(SystemExit) as e:                 # another branch's review: refused without the flag
            self._answer(cli, repo, "f-3-z")
        self.assertIn("--any-branch", str(e.exception.code))
        self.assertFalse(os.path.exists(os.path.join(newer, "answers.json")))
        out = self._answer(cli, repo, "f-3-z", any_branch=True)
        self.assertIn("(ANOTHER BRANCH: not on", out)
        self.assertIn("newest of 2 stored reviews", out)          # the failed one doesn't count
        self.assertIn("f-3-z", U.read_json(os.path.join(newer, "answers.json")))
        for p in (older, failed):
            self.assertFalse(os.path.exists(os.path.join(p, "answers.json")))

    def test_detached_head_says_so(self):
        # self-review review171: detached checkouts share one history key, so the branch can't be told
        cli, repo, d = self._setup()
        self._stored(repo, "a" * 40, "f-3-z", finished="2026-12-01T10:00:00")
        sh(repo, "git", "checkout", "-q", "--detach")
        with self.assertRaises(SystemExit) as e:                 # may be another PR's head: needs consent (review172)
            self._answer(cli, repo, "f-3-z")
        self.assertIn("detached HEAD", str(e.exception.code))
        self.assertIn("(detached HEAD: not on", self._answer(cli, repo, "f-3-z", any_branch=True))

    def test_branch_history_outranks_a_newer_ancestor(self):
        # review172: a merged PR's review is HEAD's ancestor too, but this branch's own review takes the answer
        cli, repo, d = self._setup()
        merged = sh(repo, "git", "rev-parse", "HEAD")             # stands in for a merged PR's commit
        mine = self._stored(repo, "a" * 40, "f-3-z", finished="2026-12-01T10:00:00")
        anc = self._stored(repo, merged, "f-3-z", finished="2026-12-02T10:00:00")
        self._commit(repo, 5)
        for k in range(cli.ANSWER_ANCESTORS):
            self._commit(repo, 20 + k)                           # push the ancestor past the first-parent bound
        branch = sh(repo, "git", "rev-parse", "--abbrev-ref", "HEAD")
        U.write_json(os.path.join(U.project_dir(U.project_key(repo)), "branches.json"), {branch: ["a" * 40]})
        self.assertIn("(this branch: not on", self._answer(cli, repo, "f-3-z"))
        self.assertIn("f-3-z", U.read_json(os.path.join(mine, "answers.json")))
        self.assertFalse(os.path.exists(os.path.join(anc, "answers.json")))

    def test_store_search_prefers_this_branchs_review(self):
        # self-review review170: ids are file + title, so another branch's review can share one; the newer one there
        # must not take the answer meant for this branch's
        cli, repo, d = self._setup()
        mine = self._stored(repo, "a" * 40, "f-3-z", finished="2026-12-01T10:00:00")
        other = self._stored(repo, "b" * 40, "f-3-z", finished="2026-12-02T10:00:00")
        branch = sh(repo, "git", "rev-parse", "--abbrev-ref", "HEAD")
        U.write_json(os.path.join(U.project_dir(U.project_key(repo)), "branches.json"),
                     {branch: ["a" * 40], "other": ["b" * 40]})
        out = self._answer(cli, repo, "f-3-z")
        self.assertIn("(this branch: not on", out)
        self.assertIn("f-3-z", U.read_json(os.path.join(mine, "answers.json")))
        self.assertFalse(os.path.exists(os.path.join(other, "answers.json")))

    def test_head_review_without_the_id_looks_further(self):
        cli, repo, d = self._setup()
        self._review(repo, "HEAD", ["f-2-y"])     # HEAD reviewed, but the finding was on its parent
        out = self._answer(cli, repo, "f-1-x")
        self.assertIn("HEAD's review has no finding f-1-x", out)
        self.assertIn("(HEAD~1)", out)
        self.assertIn("f-1-x", U.read_json(os.path.join(d, "answers.json")))

    def test_failed_head_review_is_named(self):
        cli, repo, d = self._setup()
        h = os.path.join(V.HOME, "reviews", U.project_key(repo), sh(repo, "git", "rev-parse", "HEAD"))
        os.makedirs(h, exist_ok=True)
        U.write_json(os.path.join(h, "review.json"), {"status": "failed", "findings": []})
        out = self._answer(cli, repo, "f-1-x")
        self.assertIn("HEAD's review is failed", out)


class TestStage1Claims(unittest.TestCase):
    """eval/replays/stage1.py claims(): gained/lost high items grouped by the finding that credits them (11-30 seat
    addendum: katana's 4 lost items were one also_at finding)."""
    @staticmethod
    def _mod():
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays", "stage1.py")
        spec = importlib.util.spec_from_file_location("rb_stage1", p)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_items_sharing_a_finding_are_one_claim(self):
        m = self._mod()
        rev = {"findings": [{"title": "Cache read unsynced", "severity": "high"}], "nits": []}
        cands = [{"message": "[high] Cache read unsynced: p", "covered_golden_indices": [21, 22]},
                 {"message": "[high] Cache read unsynced (same flaw as above)", "covered_golden_indices": [26, 31]}]
        got = m.claims([(90, 21), (90, 22), (90, 26), (90, 31)], {90: {"review": rev, "cands": cands}})
        self.assertEqual(got, [(90, [21, 22, 26, 31], "Cache read unsynced")])

    def test_separate_findings_stay_apart_and_bridges_merge(self):
        m = self._mod()
        # "A" is a prefix of "AB": the longest title wins, so the two rows are two findings.
        rev = {"findings": [{"title": "A", "severity": "high"}, {"title": "AB", "severity": "high"},
                            {"title": "C", "severity": "low"}], "nits": []}
        cands = [{"message": "[high] A: x", "covered_golden_indices": [1]},
                 {"message": "[high] AB: y", "covered_golden_indices": [3]},
                 {"message": "[low] C: z", "covered_golden_indices": [4]},
                 {"message": "unmatched row", "covered_golden_indices": [5]}]
        st = {7: {"review": rev, "cands": cands}}
        self.assertEqual(m.claims([(7, 1), (7, 3), (7, 4), (7, 5)], st),
                         [(7, [1], "A"), (7, [3], "AB"), (7, [4], "C"), (7, [5], "unmatched row")])
        # item 2 is credited by both A and AB, so it bridges 1 and 3 into one claim, in any order
        cands.append({"message": "[high] A: again", "covered_golden_indices": [2]})
        cands.append({"message": "[high] AB: again", "covered_golden_indices": [2]})
        for order in ([(7, 1), (7, 3), (7, 2)], [(7, 2), (7, 1), (7, 3)]):
            self.assertEqual(m.claims(order, st), [(7, [1, 2, 3], "A")])

    def test_other_prs_never_merge_and_no_review_falls_back(self):
        m = self._mod()
        c = [{"message": "[high] Same title: p", "covered_golden_indices": [0]}]
        rev = {"findings": [{"title": "Same title", "severity": "high"}]}
        got = m.claims([(1, 0), (2, 0), (3, 9)], {1: {"review": rev, "cands": c}, 2: {"review": rev, "cands": c},
                                                3: {"review": None, "cands": []}})
        self.assertEqual(got, [(1, [0], "Same title"), (2, [0], "Same title"), (3, [9], "#9")])



class TestListPrice(unittest.TestCase):
    """eval/replays/list_price.py: stored tokens priced at 2.1.319's OAuth rates reproduce the logged cost, and at list
    a Fable call costs 4x its logged output/input/write and 2x its cache read (eval/NOTES 2026-12-06, the cost probe)."""

    def setUp(self):
        import importlib.util, tempfile
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t, True)
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays", "list_price.py")
        spec = importlib.util.spec_from_file_location("list_price", p); self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)

    def put(self, run, key, doc):
        d = os.path.join(self.t, f".try-agent-{run}", "out", key); os.makedirs(d, exist_ok=True)
        json.dump(doc, open(os.path.join(d, "review.json"), "w"))

    def test_reprices_fable_and_leaves_opus_and_lists_missing(self):
        import contextlib, io
        fab = {"input": 54, "output": 46823, "cache_read": 2470726, "cache_creation": 121861}   # cp-s1's first stored pass
        son = {"input": 18, "output": 2218, "cache_read": 200500, "cache_creation": 9619}
        self.put("f", "o_r_1-a", {"cost_usd": 1.2836, "tokens_review": {"by_model": {"claude-fable-5-2": fab}},
                                  "tokens_verify": {"by_model": {"claude-sonnet-5-5": son}}})
        self.put("f", "o_r_2-b", {"cost_usd": 1.0, "tokens_review": {"by_model": {"claude-fable-5-2": fab}, "cached_calls": 1}})
        self.put("f", "o_r_3-c", {"cost_usd": 1.0, "tokens_review": {"by_model": {"gpt-x": fab}}})
        self.put("f", "sealed_1", {"cost_usd": 1.0})
        self.put("o", "o_r_1-a", {"cost_usd": 2.4057, "tokens_review": {"by_model": {"claude-opus-5-5": fab}}})
        rows, missing = self.m.read_run(self.t, "f", {"sealed_1"})
        self.assertEqual(missing, ["o_r_2-b", "o_r_3-c", "sealed"])          # cached, unknown model, sealed: never 0
        pr, logged, cli, lst, fable = rows[0]
        self.assertAlmostEqual(cli, logged, places=3)                          # the CHECK: CLI rates give the logged $
        self.assertAlmostEqual(fable, (54 * 8 + 46823 * 40 + 121861 * 16 + 2470726 * 0.2) / 1e6, places=6)
        self.assertAlmostEqual(lst - fable, 0.0807, places=3)                  # Sonnet's share doesn't move
        (_, logged, cli, lst, _), = self.m.read_run(self.t, "o")[0]
        self.assertAlmostEqual(cli, lst); self.assertAlmostEqual(cli, logged, places=3)   # Opus is priced right already
        os.makedirs(os.path.join(self.t, "corpus", "heldout50"))
        json.dump({"keys": ["sealed_1"]}, open(os.path.join(self.t, "corpus", "heldout50", "SEAL.json"), "w"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.m.main(["f", "o", "none", "--root", self.t])
        s = buf.getvalue()
        self.assertIn("0/1", s); self.assertIn("missing", s); self.assertIn("none ", s)
        self.assertNotIn("sealed_1", s); self.assertIn("o_r_3-c,sealed", s)

    def test_prices_a_builtin_runs_tokens_block_from_the_adapter(self):
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location(
            "cr_to_findings_lp", os.path.join(root, "bench", "reviewbench", "coderev", "cr_to_findings.py"))
        a = importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
        use = {"inputTokens": 10, "outputTokens": 20000, "cacheReadInputTokens": 900000, "cacheCreationInputTokens": 60000}
        tok = a.tokens_of({"modelUsage": {"claude-fable-5-2": use}, "num_turns": 9}, [])
        cli = (10 * 2 + 20000 * 10 + 60000 * 4 + 900000 * 0.1) / 1e6                # Sonnet's rates, as 2.1.319 logs it
        self.put("b", "o_r_1-a", {"cost_usd": round(cli, 4), "tokens": tok, "findings": []})
        self.put("b", "o_r_2-b", {"cost_usd": 0.5, "findings": []})                  # converted before 12-06: no tokens
        rows, missing = self.m.read_run(self.t, "b")
        self.assertEqual(missing, ["o_r_2-b"])                                         # missing, never 0
        (_, logged, c, lst, fable), = rows
        self.assertAlmostEqual(c, logged, places=3)
        self.assertAlmostEqual(lst, (10 * 8 + 20000 * 40 + 60000 * 16 + 900000 * 0.2) / 1e6, places=6)
        self.assertAlmostEqual(fable, lst)
        # a crucible run's own blocks win over a stray `tokens` block, so nothing is counted twice
        self.put("c", "o_r_1-a", {"cost_usd": 1.0, "tokens": tok,
                                  "tokens_review": {"by_model": {"claude-opus-5-5": {"output": 50000}}}})
        (_, _, c2, _, _), = self.m.read_run(self.t, "c")[0]
        self.assertAlmostEqual(c2, 1.0)

    def test_swap_prices_one_models_tokens_as_anothers(self):
        import contextlib, io
        fab = {"input": 100, "output": 30000, "cache_read": 1000000, "cache_creation": 100000}
        son = {"output": 1000}
        self.put("s", "o_r_1-a", {"cost_usd": 1.0, "tokens_review": {"by_model": {"claude-fable-5-2": fab}},
                                  "tokens_verify": {"by_model": {"claude-sonnet-5-5": son}}})
        (_, _, _, lst, fable, sw), = self.m.read_run(self.t, "s", swap=("claude-fable-5-2", "claude-opus-5-5"))[0]
        opus = (100 * 4 + 30000 * 20 + 100000 * 8 + 1000000 * 0.2) / 1e6
        self.assertAlmostEqual(sw, lst - fable + opus, places=6)                     # Sonnet's share is untouched
        (_, _, _, _, _, same), = self.m.read_run(self.t, "s", swap=("claude-sonnet-5-5", "claude-fable-5-2"))[0]
        self.assertAlmostEqual(same, lst + 1000 * 30 / 1e6, places=6)                # merged into Fable's own tokens
        self.assertEqual(len(self.m.read_run(self.t, "s")[0][0]), 5)                 # no swap: the row shape is unchanged
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.m.main(["s", "--root", self.t, "--swap", "claude-fable-5-2=claude-opus-5-5"])
        self.assertIn("swap list $/PR", buf.getvalue()); self.assertIn(f"{lst - fable + opus:.2f}", buf.getvalue())
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.m.main(["s", "--root", self.t, "--swap", "claude-fable-5-2=gpt-x"])


class TestCreditSourceTag(unittest.TestCase):
    """eval/replays/credit_source.py tag(): the review.json `stage` field first, the old flags for stored runs."""
    def test_stage_first_flags_for_older_runs(self):
        import importlib.util, sys as _sys
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        _sys.path.insert(0, d)
        try:
            spec = importlib.util.spec_from_file_location("rb_credit", os.path.join(d, "credit_source.py"))
            m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        finally:
            _sys.path.remove(d)
        self.assertEqual(m.tag({"stage": "first", "stages": ["first", "sweep"], "source": "review"}), "first+sweep")
        self.assertEqual(m.tag({"stage": "seat2", "seat": 2, "source": "review"}), "seat2")
        self.assertEqual(m.tag({"bug_sweep": True, "source": "review"}), "sweep")        # a stored run, no stage
        self.assertEqual(m.tag({"source": "review", "seat": 1, "seats": [1, 2]}), "both")
        self.assertEqual(m.tag({"source": "nit"}), "nit")
        self.assertEqual(m.tag({"source": "review"}), "review")


class TestRoundsReach(unittest.TestCase):
    """eval/replays/rounds_reach.py reach(): a credit counts for a sample only when its candidate joins to that
    sample's item (and, for a seat, an item that seat raised); unmatched and other-seat credits reach nothing."""
    def _mod(self):
        import importlib.util, sys as _sys
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        _sys.path.insert(0, d)
        try:
            spec = importlib.util.spec_from_file_location("rb_rounds", os.path.join(d, "rounds_reach.py"))
            m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        finally:
            _sys.path.remove(d)
        return m

    def test_reach_join_and_seat(self):
        m = self._mod()
        rev = {"findings": [{"title": "Cache read unsynced", "severity": "high", "seat": 2, "source": "review"},
                            {"title": "Both saw it", "severity": "medium", "seat": 1, "seats": [1, 2]}],
               "nits": [{"title": "Nit here", "severity": "low", "source": "nit"}]}
        c = lambda msg, idx: {"message": msg, "covered_golden_indices": idx}
        cands = [c("[high] Cache read unsynced: the impl reads it", [4]), c("[medium] Both saw it: x", [7]),
                 c("[low] Nit here: y", [9]), c("[high] Not in the review: z", [11])]
        self.assertEqual(m.reach(cands, rev, [4], seat=2), (True, ["seat2"]))
        self.assertEqual(m.reach(cands, rev, [4], seat=1), (False, ["other seat"]))
        self.assertEqual(m.reach(cands, rev, [7], seat=1), (True, ["both"]))      # a merged claim counts for each seat
        self.assertEqual(m.reach(cands, rev, [9, 10]), (True, ["nit"]))
        self.assertEqual(m.reach(cands, rev, [11]), (False, ["unmatched"]))        # credited, but joins to no item
        self.assertEqual(m.reach(cands, rev, [5]), (False, []))
        self.assertEqual(m.covered(cands), {4, 7, 9, 11})

    def test_targets_are_flaws_neither_r8_round_credits(self):
        m = self._mod()
        fl = [("a", [1], "credited by r8base", "sure"), ("a", [2, 3], "credited by r8train on one index", "sure"),
              ("a", [4], "credited by neither", "sure"), ("b", [0], "not a stage-1 PR", "sure"),
              ("c", [5], "rf-s1 only: still in T", "sure")]
        cov = lambda *i: [{"covered_golden_indices": list(i)}]
        runs = {"r8base": {"a": cov(1)}, "r8train": {"a": cov(3), "c": cov(9)}, "rf-s1": {"c": cov(5)}}
        self.assertEqual(m.targets(fl, ["a", "c"], runs),
                         [("a", [4], "credited by neither"), ("c", [5], "rf-s1 only: still in T")])

    def test_budget_reclass_only_new_missing_files(self):
        m = self._mod()
        rev = {"coverage": {"missing": ["x.py", "y.py"]}}
        rev0 = {"coverage": {"missing": ["y.py"]}}
        self.assertEqual(m.budget_reclass("file", {"x.py"}, rev, rev0), "budget")   # missing only in seat-s1
        self.assertEqual(m.budget_reclass("none", {"y.py"}, rev, rev0), "none")     # r8base missed it too
        self.assertEqual(m.budget_reclass("near", {"x.py"}, rev, rev0), "near")     # an item was at the line
        self.assertEqual(m.budget_reclass("file", {"x.py"}, rev, {}), "budget")

    def test_tag_near_seat_sets(self):
        m = self._mod()
        rev = {"findings": [{"title": "Seat one claim", "seat": 1}], "nits": [{"title": "A nit", "source": "nit"}],
               "dropped": [{"title": "Twin", "seat": 1}, {"title": "Twin", "seat": 2}]}
        near = ["near:a.py:3 Seat one claim", "near:a.py:4 A nit", "dnear:a.py:5 Twin", "near:a.py:6 Unknown"]
        self.assertEqual(m.tag_near(near, rev), ["near:a.py:3 Seat one claim seats=[1]", "near:a.py:4 A nit seats=[]",
                                                 "dnear:a.py:5 Twin seats=?", "near:a.py:6 Unknown seats=?"])
        x = [{"file": "a.py", "start_line": 3, "end_line": 3}]                      # a note in where()'s own format
        notes = m.where(x, {"findings": [{"file": "a.py", "line": 3, "title": "Seat one claim", "seat": 1}]})[1]
        self.assertEqual(m.tag_near(notes, rev), ["near:a.py:3 Seat one claim seats=[1]"])


class TestFlawsReach(unittest.TestCase):
    """eval/replays/flaws_reach.py: the committed flaw grouping loads, and where() ranks kept-near over dropped-near
    over same-file over budget."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_flaws", os.path.join(d, "flaws_reach.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_tsv_is_22_flaws_over_30_items(self):
        fl = self._mod().flaws()
        self.assertEqual(len(fl), 22)
        self.assertEqual(sum(len(i) for _, i, _, _ in fl), 30)
        self.assertEqual(len({(k, i) for k, idx, _, _ in fl for i in idx}), 30)   # no item in two flaws

    def test_where_ranks(self):
        m = self._mod()
        x = [{"file": "a.py", "start_line": 10, "end_line": 12}]
        far = {"file": "a.py", "line": 40, "title": "far"}
        near = {"file": "a.py", "line": 14, "title": "near"}
        site = {"file": "b.py", "line": 1, "title": "via site", "also_at": [{"file": "a.py", "line": 8}]}
        self.assertEqual(m.where(x, {"findings": [far], "dropped": [near]})[0], "dnear")
        self.assertEqual(m.where(x, {"findings": [site], "dropped": [near]})[0], "near")
        self.assertEqual(m.where(x, {"nits": [far]})[0], "file")
        self.assertEqual(m.where(x, {"coverage": {"missing": ["a.py"]}})[0], "budget")
        self.assertEqual(m.where(x, {"findings": [{"file": "c.py", "line": 11}]})[0], "none")

    def test_main_refuses_sealed_and_marks_cells(self):
        import io, contextlib, tempfile
        m = self._mod()
        with tempfile.TemporaryDirectory() as rb:
            os.makedirs(f"{rb}/corpus/heldout50"); os.makedirs(f"{rb}/corpus/final84"); os.makedirs(f"{rb}/golden")
            for run in ("ra", "rb"):
                os.makedirs(f"{rb}/runs/{run}/scoring")
            tsv = os.path.join(rb, "flaws.tsv")
            with open(tsv, "w") as f:
                f.write("pr_key\tindices\tflaw\tconfidence\nx_P-1\t0\tthe flaw\tsure\n")
            with open(f"{rb}/golden/x_P-1.json", "w") as f:
                json.dump({"findings": [{"file": "a.py", "start_line": 1, "end_line": 2}]}, f)
            def seal(keys, split="final84"):
                for n in ("heldout50", "final84"):
                    with open(f"{rb}/corpus/{n}/SEAL.json", "w") as f:
                        json.dump({"keys": keys if n == split else []}, f)
            with open(f"{rb}/runs/ra/scoring/results.details.json", "w") as f:
                json.dump([{"pr_key": "x_P-1", "candidate_findings": [{"covered_golden_indices": [0]}]}], f)
            with open(f"{rb}/runs/rb/scoring/results.details.json", "w") as f:
                json.dump([], f)
            m.B = rb
            real = m.flaws
            m.flaws = lambda: real(tsv)
            seal([])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["ra", "rb"])
            row = out.getvalue().splitlines()[0].split()
            self.assertEqual(row[2:4], ["C", "-"])          # credited in ra; rb has no result for the PR
            for split in ("heldout50", "final84"):          # either seal refuses
                seal(["x_P-1"], split)
                with self.subTest(split=split), self.assertRaises(SystemExit):
                    with contextlib.redirect_stdout(io.StringIO()):
                        m.main(["ra"])

    def test_first_missed_is_earliest_dated_miss(self):
        """Fixture runs listed out of date order: first_missed picks the earliest-dated non-C, non-'-' cell; a flaw
        credited everywhere gives '-'; a run with no review.json falls back to its results.details.json mtime."""
        import io, contextlib, tempfile
        m = self._mod()
        with tempfile.TemporaryDirectory() as rb:
            os.makedirs(f"{rb}/corpus/heldout50"); os.makedirs(f"{rb}/corpus/final84"); os.makedirs(f"{rb}/golden")
            for n in ("heldout50", "final84"):
                with open(f"{rb}/corpus/{n}/SEAL.json", "w") as f:
                    json.dump({"keys": []}, f)
            tsv = os.path.join(rb, "flaws.tsv")
            with open(tsv, "w") as f:
                f.write("pr_key\tindices\tflaw\tconfidence\nx_P-1\t0\tmissed flaw\tsure\nx_P-1\t1\tkept flaw\tsure\n")
            with open(f"{rb}/golden/x_P-1.json", "w") as f:
                json.dump({"findings": [{"file": "a.py", "start_line": 10, "end_line": 10},
                                        {"file": "b.py", "start_line": 1, "end_line": 1}]}, f)
            # run -> (started, covered indices, kept findings); rlate is listed first but dated last
            spec = {"rlate": ("2026-11-25T10:00:00", [1], []),
                    "rcred": ("2026-11-20T09:00:00", [0, 1], []),
                    "rmid": ("2026-11-22T08:00:00", [1], [{"file": "a.py", "line": 11, "title": "other"}])}
            for run, (started, cov, kept) in spec.items():
                os.makedirs(f"{rb}/runs/{run}/scoring"); os.makedirs(f"{rb}/.try-agent-{run}/out/x_P-1")
                with open(f"{rb}/runs/{run}/scoring/results.details.json", "w") as f:
                    json.dump([{"pr_key": "x_P-1", "candidate_findings": [{"covered_golden_indices": cov}]}], f)
                with open(f"{rb}/.try-agent-{run}/out/x_P-1/review.json", "w") as f:
                    json.dump({"started": started, "findings": kept}, f)
            m.B = rb
            real = m.flaws
            m.flaws = lambda: real(tsv)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["rlate", "rcred", "rmid"])
            lines = out.getvalue().splitlines()
            self.assertEqual(lines[0].split()[2:6], ["none", "C", "near", "rmid@2026-11-22"])
            self.assertEqual(lines[2].split()[2:6], ["C", "C", "C", "-"])   # lines[1] is rmid's near note
            self.assertIn("rlate 2026-11-25T10:00:00", lines[-1])
            os.makedirs(f"{rb}/runs/rnone/scoring")                        # no review.json: mtime fallback
            p = f"{rb}/runs/rnone/scoring/results.details.json"
            with open(p, "w") as f:
                json.dump([], f)
            os.utime(p, (1764000000, 1764000000))
            import datetime
            self.assertEqual(m.run_date("rnone"),
                             datetime.datetime.fromtimestamp(1764000000).isoformat(timespec="seconds"))


class TestAnchorsTrain(unittest.TestCase):
    """eval/replays/anchors_train.py (the assumption-anchor upper bound, pre-registered in eval/NOTES 2026-12-01 1c00714):
    which anchors a changed line yields, and what each resolver attaches on a small repo."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_anchors", os.path.join(d, "anchors_train.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def _files(self, path, added):
        return [{"path": path, "hunks": [{"lines": [("+", t, None, n) for n, t in added]}]}]

    def test_anchors_kinds_order_and_skips(self):
        m = self._mod()
        files = self._files("src/a.ts", [(1, 'if (ok) { goTo(`/company/dashboard?id=${id}`); }'),
                                         (2, "// commentCall(z)"), (3, "function helper(a) { return fetchAll(a); }")])
        an = m.anchors(files)
        self.assertIn(("call", "goTo", "src/a.ts"), an)
        self.assertIn(("string", "/company/dashboard?id=${id}", "src/a.ts"), an)
        self.assertIn(("call", "fetchAll", "src/a.ts"), an)
        self.assertNotIn("helper", [v for k, v, _ in an if k == "call"])        # the PR's own definition
        self.assertNotIn("commentCall", [v for _, v, _ in an])                  # comment line
        self.assertNotIn("company", [v for k, v, _ in an if k == "ident"])      # string contents aren't identifiers
        self.assertLess(an.index(("call", "goTo", "src/a.ts")), an.index(("call", "fetchAll", "src/a.ts")))

    def test_route_segments_and_path_shape(self):
        m = self._mod()
        self.assertEqual(m.route_segments("/company/dashboard?id=${x}"), ["company", "dashboard"])
        self.assertEqual(m.route_segments("/company"), [])
        self.assertEqual(m.route_segments("https://x.io/a/b"), [])
        self.assertTrue(m.looks_like_path("packages/x/bin/ao.js"))
        self.assertFalse(m.looks_like_path("a / b"))
        self.assertFalse(m.looks_like_path("/abs/path.js"))
        self.assertEqual(m.bases_of("export class Omni extends Base<Ent> implements IThing {"), ["Base", "Ent", "IThing"])

    def test_bound_on_a_repo(self):
        m = self._mod()
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        def w(p, t):
            os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
            with open(os.path.join(root, p), "w") as fh:
                fh.write(t)
        w("lib/store.go", "package lib\n\nfunc Save(x int) bool {\n\tif x == 0 {\n\t\treturn false\n\t}\n\treturn true\n}\n")
        w("cmd/peer.go", "package cmd\n" + "\n" * 20 + "// delete first, then recreate\nDelete(k)\nSave(k)\n")
        w("src/routes/company/dashboard/page.ts", "const id = url.searchParams.get('id');\nif (id === 'COMP-001') {}\n")
        w("src/ent.ts", "export class Child extends Parent {}\n")
        w("src/parent.ts", "export class Parent {\n  @PrimaryColumn() guid: string;\n}\n")
        w("vendor/x/store.go", "func Save(x int) bool { return true }\n")
        subprocess.run(["git", "init", "-q", root], check=True)
        subprocess.run(["git", "-C", root, "add", "-A"], check=True)
        files = self._files("src/new.ts", [(1, "if (Save(n)) { go('/company/dashboard?id=' + raw) }"),
                                           (2, "const e: Child = make('bin/gone.js', 'COMP-001');")])
        an, got, missing, text = m.bound_pr(root, files)
        why = lambda p, no: got.get((p, no), set())
        self.assertIn(("Save", "R-def"), why("lib/store.go", 5))               # callee body: the early return
        self.assertIn(("Save", "R-peer"), why("cmd/peer.go", 22))              # the peer's comment, 15 lines up
        self.assertTrue(any(r == "R-route" for _, r in why("src/routes/company/dashboard/page.ts", 2)))
        self.assertIn(("COMP-001", "R-readers"), why("src/routes/company/dashboard/page.ts", 2))
        self.assertIn(("Child->Parent", "R-type"), why("src/parent.ts", 2))   # one hop through the base list
        self.assertEqual(missing, ["bin/gone.js"])
        self.assertFalse(any(p.startswith("vendor/") for p, _ in got))
        self.assertEqual(m.reach(an, got, missing, text, None, None), set())    # AO's fact is a different path
        self.assertTrue(m.reach(an, got, missing, text, lambda p: p == "lib/store.go", lambda n, t: n == 5))

    def test_gate_loci_match_registration(self):
        m = self._mod()
        g = {flaw: (k, p, l) for k, flaw, p, l in m.GATE}
        self.assertEqual(len(g), 6)
        _, p, l = g["mississippi #20 (strict)"]
        self.assertFalse(p("docs/Docusaurus/x/spring-sample/a.md"))
        self.assertFalse(p("samples/Spring/Program.cs"))
        self.assertFalse(p("src/Inlet.Server.Generators/G.cs"))
        self.assertTrue(p("src/Inlet.Runtime/Planner.cs") and l(1, "if (x is ManualOnly)"))
        self.assertIsNone(g["AO [4,17]"][1])
        with unittest.mock.patch.object(m, "AO_PATH", "never/this.js"):
            self.assertTrue(m.reach([], {}, ["packages/agent-orchestrator/bin/ao.js"], {}, None, None))


class TestAssumeCheck(unittest.TestCase):
    """eval/replays/assume_check.py (the paid assumption check, pre-registered in eval/NOTES 2026-12-01): the fixed
    prompt, the cut, target normalising and the capped resolvers on a small repo. No model call."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_assume", os.path.join(d, "assume_check.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_prompt_cut_and_norm(self):
        m = self._mod()
        text, cut = m.build_input({"title": "T", "body": None}, "x" * (m.CUT + 7))
        self.assertEqual(cut, 7)
        self.assertTrue(text.startswith(m.PROMPT) and "PR title: T" in text)
        self.assertEqual(m.SCHEMA["properties"]["assumptions"]["maxItems"], 25)
        self.assertEqual(m.norm("`svc.ProcessDesigner(asm)`", "callee"), "ProcessDesigner")
        self.assertEqual(m.norm("Foo::Bar", "peers"), "Bar")
        self.assertEqual(m.norm("new Thing<T>()", "type"), "Thing")
        self.assertEqual(m.norm("'COMP-001'", "readers"), "COMP-001")

    def test_capped_resolvers_on_a_repo(self):
        m = self._mod()
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        def w(p, t):
            os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
            with open(os.path.join(root, p), "w") as fh:
                fh.write(t)
        w("lib/store.go", "package lib\n\nfunc Save(x int) bool {\n\treturn x != 0\n}\n")
        for i in range(5):                                       # 5 peer files: only the first 3 are attached
            w(f"cmd/p{i}.go", "package cmd\n" + "\n" * 20 + f"// peer {i}\nSave(k)\nSave(k)\n")
        for i in range(4):
            w(f"src/routes/company/dashboard/p{i}.ts", "if (id === 'COMP-001') {}\n" * 3)
        w("src/ent.ts", "export class Child extends Parent {}\n")
        w("src/parent.ts", "export class Parent {\n  guid: string;\n}\n")
        subprocess.run(["git", "init", "-q", root], check=True)
        subprocess.run(["git", "-C", root, "add", "-A"], check=True)
        files = [{"path": "src/new.ts", "hunks": [{"lines": [("+", "Save(n)", None, 1)]}]}]
        items = [{"kind": "callee", "target": "Save()"}, {"kind": "peers", "target": "lib.Save"},
                 {"kind": "readers", "target": "COMP-001"}, {"kind": "path", "target": "bin/gone.js"},
                 {"kind": "path", "target": "/company/dashboard?id=${x}"}, {"kind": "type", "target": "Child"},
                 {"kind": "path", "target": "lib/store.go"}]
        got, facts, text = m.resolve(root, files, items)
        on = lambda i: {p for (p, _), w in got.items() if i in w}
        self.assertIn(("lib/store.go", 4), {k for k, w in got.items() if 0 in w})     # callee body
        self.assertEqual(on(1), {"cmd/p0.go", "cmd/p1.go", "cmd/p2.go"})              # 3 peer files of 5, path order
        self.assertEqual(sum(1 for w in got.values() if 1 in w), 3 * 18)               # one site per file, 15+1+2
        self.assertEqual(on(2), {"src/routes/company/dashboard/p0.ts", "src/routes/company/dashboard/p1.ts"})  # 5 sites
        self.assertEqual(facts, {3: "bin/gone.js"})                                    # an existing path is no fact
        self.assertEqual(on(4), {f"src/routes/company/dashboard/p{i}.ts" for i in range(3)})  # route: 3 of 4
        self.assertIn("src/parent.ts", on(5))                                          # type: one hop to the base
        # same directory as a changed file first: a change in cmd/p3.go puts its directory's peers ahead of lib/
        self.assertEqual(m.ordered(["a/x.go", "cmd/p4.go", "b/y.go"], ["cmd/p3.go"]), ["cmd/p4.go", "a/x.go", "b/y.go"])

    def test_hits_bar_and_ao(self):
        m = self._mod()
        text = {"f.cs": ["a", "b", "c"]}
        got = {("f.cs", 2): {0, 4}, ("f.cs", 3): {1}}
        self.assertEqual(m.hits(lambda p: p == "f.cs", lambda n, t: n == 2, got, {}, text), {0, 4})
        self.assertEqual(m.hits(None, None, got, {2: "x/packages/agent-orchestrator/bin/ao.js", 3: "bin/other.js"},
                                text), {2})
        rows = [({1}, 10, None), ({2}, 1500, None), ({3}, 1501, None), (set(), 5, None), (set(), 0, None), ({1}, 1, None)]
        self.assertEqual(m.bar(rows)[0::2], (3, "MET"))                 # 1501 lines doesn't count
        self.assertEqual(m.bar(rows[:2] + rows[3:5])[0::2], (2, "NOT MET"))
        n, bad, verdict = m.bar(rows[:5] + [(set(), 0, "timed out")])
        self.assertEqual((n, bad), (2, 1))
        self.assertTrue(verdict.startswith("INCOMPLETE"))               # a failed call is not "not reached"

    def test_score_refuses_a_sealed_gate_key_first(self):
        m = self._mod()
        rb = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, rb, ignore_errors=True)
        for name, keys in (("heldout50", []), ("final84", [m.A.GATE[3][0]])):
            os.makedirs(os.path.join(rb, "corpus", name))
            with open(os.path.join(rb, "corpus", name, "SEAL.json"), "w") as fh:
                json.dump({"keys": keys}, fh)
        with unittest.mock.patch.dict(os.environ, {"RB": rb}), unittest.mock.patch.object(m, "OUT", os.path.join(rb, "missing.json")):
            with self.assertRaises(SystemExit) as cm:
                m.score("r8train")                    # no manifest and no data file: refused before reading either
        self.assertIn("is sealed", str(cm.exception))

    def test_ask_keeps_stored_writes_each_call_and_counts_failures(self):
        import contextlib, io
        m = self._mod()
        from crucible import util
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        for k, *_ in m.A.GATE:
            os.makedirs(os.path.join(d, k))
            with open(os.path.join(d, k, "pr.json"), "w") as fh:
                json.dump({"title": "t", "body": "b"}, fh)
            with open(os.path.join(d, k, "diff.patch"), "w") as fh:
                fh.write("diff")
        out = os.path.join(d, "out.json")
        first = m.A.GATE[0][0]
        with open(out, "w") as fh:
            json.dump({"model": "x", "effort": "medium", "prs": {first: {"flaw": "f", "cut_chars": 0, "cost_usd": 0.1,
                                                                          "error": None, "assumptions": [{}]}}}, fh)
        calls, seen = [], []
        def fake(prompt, model, schema, cwd, budget, **kw):
            calls.append(1)
            seen.append(len(json.load(open(out))["prs"]))            # the file grows call by call
            if len(calls) == 2:
                raise util.Failed("model call timed out after 900s")
            budget.add(0.2)
            return {"assumptions": [{"target": "x", "kind": "callee", "why": "w"}]}, 0.2
        with unittest.mock.patch.object(m, "OUT", out), unittest.mock.patch.object(util, "claude", fake), \
                contextlib.redirect_stdout(io.StringIO()) as so:
            m.ask(d)
        rec = json.load(open(out))["prs"]
        self.assertEqual(len(calls), 5)                               # the stored error-free PR is not asked again
        self.assertEqual(seen, [1, 2, 3, 4, 5])
        self.assertEqual(rec[first]["assumptions"], [{}])
        self.assertEqual(sum(1 for r in rec.values() if r["error"]), 1)
        self.assertIn("spent over all runs $1.40", so.getvalue())     # 0.10 kept + 4 x 0.20 + the failed call at 0.50
        failed = next(r for r in rec.values() if r["error"])
        self.assertEqual((failed["cost_usd"], failed.get("cost_estimated")), (0.5, True))
        # retries add to the ledger, never replace: three more failed retries of that PR cost 0.50 each
        def always_fail(*a, **kw):
            calls.append(1)
            raise util.Failed("model call timed out after 900s")
        for want in (1.9, 2.4, 2.9):
            with unittest.mock.patch.object(m, "OUT", out), unittest.mock.patch.object(util, "claude", always_fail), \
                    contextlib.redirect_stdout(io.StringIO()):
                m.ask(d)
            self.assertEqual(json.load(open(out))["spent_usd"], want)
        # $2.90 spent: one more $0.50 call would pass $3, so the next run, and a --force run, stop before any call
        calls.clear()
        for force in (False, True):
            with unittest.mock.patch.object(m, "OUT", out), unittest.mock.patch.object(util, "claude", always_fail), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                m.ask(d, force)
        self.assertEqual(calls, [])
        # --force with room for one call: it re-asks the first PR, writes, then stops; the others' records survive
        data = json.load(open(out))
        data["spent_usd"] = 2.4
        with open(out, "w") as fh:
            json.dump(data, fh)
        with unittest.mock.patch.object(m, "OUT", out), unittest.mock.patch.object(util, "claude", always_fail), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            m.ask(d, True)
        after = json.load(open(out))
        self.assertEqual((len(calls), after["spent_usd"], len(after["prs"])), (1, 2.9, 6))
        self.assertTrue(after["prs"][first]["error"])                   # re-asked (and failed)
        self.assertEqual(sum(1 for r in after["prs"].values() if r["assumptions"]), 4)  # the 4 good ones kept

    def test_score_marks_an_absent_pr_incomplete(self):
        import contextlib, io
        m = self._mod()
        rows = [({1}, 1, None)] * 3 + [(set(), 0, "absent")]
        self.assertTrue(m.bar(rows)[2].startswith("INCOMPLETE"))       # 3 reached, but one PR never asked
        rb = tempfile.mkdtemp()                                       # score() itself, on a data file with no PRs
        self.addCleanup(shutil.rmtree, rb, ignore_errors=True)
        for name in ("heldout50", "final84"):
            os.makedirs(os.path.join(rb, "corpus", name))
            with open(os.path.join(rb, "corpus", name, "SEAL.json"), "w") as fh:
                json.dump({"keys": []}, fh)
        with open(os.path.join(rb, "corpus", "manifest.json"), "w") as fh:
            json.dump([], fh)
        with open(os.path.join(rb, "out.json"), "w") as fh:
            json.dump({"model": "x", "effort": "medium", "prs": {}}, fh)
        with unittest.mock.patch.dict(os.environ, {"RB": rb}), \
                unittest.mock.patch.object(m, "OUT", os.path.join(rb, "out.json")), \
                contextlib.redirect_stdout(io.StringIO()) as so:
            m.score("r8train")
        self.assertEqual(sum(ln.endswith(" absent") for ln in so.getvalue().splitlines()), 6)
        self.assertIn("bar: 0 of 6 reached within 1500 lines (bar >= 3): INCOMPLETE", so.getvalue())


class TestSiteCheck(unittest.TestCase):
    """eval/replays/site_check.py (the paid site-revisit check, pre-registered in eval/NOTES 2026-12-01): the fixed
    prompt, sites (10-line windows, severity then diff order, cap 12), the regexes, the ledger cap. No model call."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_site", os.path.join(d, "site_check.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_sites_group_order_and_cap(self):
        m = self._mod()
        diff = "diff --git a/b.py b/b.py\n@@\ndiff --git a/a.py b/a.py\n@@\n"
        f = lambda sev, file, line, t="t": {"severity": sev, "file": file, "line": line, "title": t}
        rv = {"findings": [f("low", "a.py", 3), f("important", "a.py", 40), f("medium", "PR_DRAFT.md", 1),
                           f("medium", "a.py", 9, "same window")],
              "nits": [f("low", "b.py", 15), f("low", "b.py", 25)]}
        ss = m.sites(rv, diff)
        self.assertEqual([(s["file"], s["line"], s["severity"]) for s in ss],
                         [("a.py", 40, "important"), ("a.py", 3, "medium"), ("PR_DRAFT.md", 1, "medium"),
                          ("b.py", 15, "low"), ("b.py", 25, "low")])          # a.py:3 and :9 share a window
        self.assertEqual(len(ss[1]["items"]), 2)
        many = {"findings": [f("low", "a.py", 10 * i) for i in range(20)], "nits": []}
        self.assertEqual(len(m.sites(many, diff)), m.MAX_SITES)
        text = m.build_input({"title": "T", "body": None}, "DIFF", ss)
        self.assertTrue(text.startswith(m.PROMPT) and "PR title: T" in text and text.endswith("DIFF"))
        self.assertIn("- a.py:9 [medium] same window", text)
        self.assertNotIn("nestjs", m.PROMPT.lower())
        self.assertTrue(m.in_sites([("a.py", 41, 41)], ss))
        self.assertFalse(m.in_sites([("a.py", 60, 70)], ss))                 # 40-49 window ends 3 lines short

    def test_regexes_and_repeats(self):
        m = self._mod()
        g = {x[2]: x for x in m.GATE}
        self.assertEqual(len(m.GATE), 6)
        hit = lambda flaw, title, body="": m.regex_hit({"title": title, "body": body}, *g[flaw][4:])
        self.assertTrue(hit("nestjs-yalc #0", "Upsert drops the GUID", "the caller-provided key is lost"))
        self.assertFalse(hit("nestjs-yalc #0", "Upsert drops the GUID"))      # both halves needed
        self.assertTrue(hit("hm-cupano #0", "ctx.execute uses the default timeout"))
        self.assertTrue(hit("dotnet/android #0", "Designer is not rewritten"))
        ss = [{"file": "a.py", "line": 3, "items": [("low", 3, "Raw Error instead of the helper")]}]
        self.assertTrue(m.repeats({"file": "a.py", "line": 6, "title": "Raw Error, not the helper"}, ss))
        self.assertFalse(m.repeats({"file": "a.py", "line": 9, "title": "Raw Error, not the helper"}, ss))

    def test_ask_stops_at_the_cap_and_score_counts_missing_as_not_raised(self):
        import contextlib, io
        m = self._mod()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        out = os.path.join(d, "out.json")
        with open(out, "w") as fh:
            json.dump({"model": "x", "effort": "high", "spent_usd": m.TOTAL - m.PER_CALL + 0.01, "prs": {}}, fh)
        with unittest.mock.patch.object(m, "OUT", out), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                m.ask(d, d)                               # refused before any input is read or call made
        self.assertIn("cap", str(cm.exception))
        k = m.GATE[0][0]
        data = {"spent_usd": 6.0, "prs": {k: {"error": None, "cost_usd": 1.0, "sites": [], "claims": [
            {"file": "x", "line": 1, "title": "guid is never supplied", "body": ""}]},
            m.GATE[1][0]: {"error": "timed out", "cost_usd": 1.5}}}
        with contextlib.redirect_stdout(io.StringIO()) as so:
            raised, mean = m.score(data)
        self.assertEqual((raised, mean), ([m.GATE[0][2]], 1.0))
        self.assertIn("not raised", so.getvalue())


class TestTestgapProbe(unittest.TestCase):
    """eval/replays/testgap_probe.py (stage B of the test-gap probe, pre-registered in eval/NOTES 2026-12-02): the
    fixed prompt, picking the gate-A finding from any pool, the draft title, the ledger cap, score. No model call."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_testgap", os.path.join(d, "testgap_probe.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_prompt_pick_and_input(self):
        m = self._mod()
        self.assertEqual(len(m.GATE), 5)
        for word in ("rustnet", "colyseus", "gitpython", "designer", "golden", "stun"):
            self.assertNotIn(word, m.PROMPT.lower())
        rv = {"findings": [{"title": "Other"}], "dropped": [{"title": "Skill is not registered in SkillGroupRegistry "
                                                                      "and has no tests", "file": "S.md", "line": 1,
                                                             "problem": "P"}]}
        pool, f = m.pick(rv, m.GATE[1][4])
        self.assertEqual(pool, "dropped")
        self.assertEqual(m.pick(rv, r"^nothing"), (None, None))
        text = m.build_input(f, "T", None, "DIFF")
        self.assertTrue(text.startswith(m.PROMPT) and text.endswith("DIFF"))
        self.assertIn("The flagged path: S.md:1\nReviewer's finding: Skill is not registered", text)
        self.assertEqual(m.draft_title_body("x\n**Title:** fix(a): b\n\nbody")[0], "fix(a): b")
        self.assertEqual(m.draft_title_body("# Heading\nbody")[0], "Heading")
        self.assertEqual(m.draft_title_body("## Summary\nbody")[0], "")

    def test_ask_stops_at_the_cap_and_score(self):
        import contextlib, io
        m = self._mod()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        out = os.path.join(d, "out.json")
        with open(out, "w") as fh:
            json.dump({"model": "x", "effort": "high", "spent_usd": m.TOTAL - m.PER_CALL + 0.01, "rows": {}}, fh)
        with unittest.mock.patch.object(m, "OUT", out), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                m.ask(d, d)                               # refused before any input is read or call made
        self.assertIn("cap", str(cm.exception))
        fin = {"file": "a", "line": 1, "title": "t"}
        data = {"spent_usd": 2.5, "rows": {
            "U01": {"error": None, "cost_usd": 0.5, "finding": fin, "finding_pool": "findings", "claims": [
                {"file": "a", "line": 2, "title": "capped prefix accepted", "body": "b"}]},
            "U12": {"error": "timed out", "cost_usd": 1.0}, "U16": {"error": None, "cost_usd": 1.0, "finding": fin,
                                                                   "finding_pool": "nits", "claims": []}}}
        with contextlib.redirect_stdout(io.StringIO()) as so:
            mean = m.score(data)
        self.assertAlmostEqual(mean, 2.5 / 3)             # 3 calls made (the failed one counts), 2 rows absent
        self.assertIn("capped prefix accepted", so.getvalue())
        self.assertEqual(so.getvalue().count(": absent: not raised"), 2)
        self.assertIn("ERROR timed out: not raised", so.getvalue())

    def test_ask_keeps_stored_rows_charges_failures_and_force_reasks(self):
        import contextlib, io
        m = self._mod()
        from crucible import util
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        out = os.path.join(d, "out.json")
        first = m.GATE[0][0]
        with open(out, "w") as fh:
            json.dump({"model": "x", "effort": "high", "spent_usd": 0.1, "rows": {first: {
                "error": None, "cost_usd": 0.1, "claims": [{"title": "kept"}]}}}, fh)
        fin = {"file": "a", "line": 1, "title": "t", "problem": "p"}
        calls, seen = [], []
        def run(force=False):
            with unittest.mock.patch.object(m, "OUT", out), unittest.mock.patch.object(util, "claude", fake), \
                    unittest.mock.patch.object(m, "inputs", lambda row, a, b: (d, "h", "findings", fin, "T", "B", "D")), \
                    contextlib.redirect_stdout(io.StringIO()) as so:
                m.ask(d, d, force)
            return so.getvalue()
        def fake(prompt, model, schema, cwd, budget, **kw):
            calls.append(kw.get("label"))
            seen.append(len(json.load(open(out))["rows"]))           # the file grows call by call
            if len(calls) == 2:
                raise util.Failed("model call timed out")
            budget.add(0.2)
            return {"path_correct": True, "claims": []}, 0.2
        printed = run()
        rec = json.load(open(out))
        self.assertEqual(calls, [r[0] for r in m.GATE[1:]])          # the stored error-free row is not asked again
        self.assertEqual(seen, [1, 2, 3, 4])
        self.assertEqual(rec["rows"][first]["claims"], [{"title": "kept"}])
        failed = rec["rows"][m.GATE[2][0]]
        self.assertEqual((failed["cost_usd"], failed.get("cost_estimated")), (m.PER_CALL, True))
        self.assertAlmostEqual(rec["spent_usd"], 0.1 + 3 * 0.2 + m.PER_CALL)
        self.assertIn("spent over all runs $1.70", printed)
        calls.clear()
        run()                                                         # only the failed row is asked again
        self.assertEqual(calls, [m.GATE[2][0]])
        calls.clear()
        run(force=True)                                               # --force re-asks every row, ledger only grows
        self.assertEqual(calls, [r[0] for r in m.GATE])               # its 2nd call fails again, charged PER_CALL
        self.assertAlmostEqual(json.load(open(out))["spent_usd"], 0.1 + 4 * 0.2 + m.PER_CALL + 4 * 0.2 + m.PER_CALL)


class TestReviewWork(unittest.TestCase):
    """eval/replays/review_work.py looks(): the reads/greps columns from a review's tool_trace. The first entry is the
    one recorded in the pest 1877ca5b review (2026-12-01): a sed read, a grep and a cat of the same call, then git log,
    git diff --stat and cargo test, which are not reads or searches."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_review_work", os.path.join(d, "review_work.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    RECORDED = {"kind": "review", "model": "claude-opus-5-5", "n_calls": 2, "label": "pass 1: meta/src/parser.rs", "calls": [
        {"tool": "Bash", "arg": "sed -n 360,380p meta/src/parser.rs && grep -n \"leading\\|choice_operator\" meta/src/parser.rs"
                                " | head -30 && git log --format='%H %s%n%b' 03e6e14..HEAD && cat PR_BODY.md | head -5"},
        {"tool": "Bash", "arg": "git diff 7694ff5 HEAD --stat && timeout 550 cargo test --all 2>&1 | grep -E \"^test result\""}]}

    def test_recorded_entry(self):
        m = self._mod()
        self.assertEqual(m.looks({"tool_trace": [self.RECORDED]}), (2, 1, False))

    def test_counts_per_call_and_native_tools(self):
        m = self._mod()
        other = {"kind": "verify", "calls": [{"tool": "Read", "arg": "meta/src/parser.rs", "lines": "1+40"},
                                             {"tool": "Grep", "arg": "PEEK", "path": "meta/src"},
                                             {"tool": "Glob", "arg": "*.pest", "path": "grammars"}]}
        self.assertEqual(m.looks({"tool_trace": [self.RECORDED, other]}), (3, 2, False))   # parser.rs read again: counted

    def test_no_trace_empty_trace_and_truncated(self):
        m = self._mod()
        self.assertIsNone(m.looks({"tokens_by_kind": {"review": {"calls": 3}}}))      # stored before tool_trace existed
        self.assertEqual(m.looks({"tool_trace": []}), (0, 0, False))                  # every call tool-less or cached
        self.assertEqual(m.looks({"tool_trace": [dict(self.RECORDED, n_calls=60, truncated=True)]}), (2, 1, True))

    def test_table_cells(self):
        import contextlib, io
        rec = {"status": "done", "started": "2026-12-01T12:00:00+00:00", "finished": "2026-12-01T12:01:00+00:00",
               "tokens_by_kind": {"review": {"calls": 2, "output": 10}}}
        with tempfile.TemporaryDirectory() as root:
            for sha, extra in (("a" * 40, {"tool_trace": [self.RECORDED]}), ("b" * 40, {}),
                               ("c" * 40, {"tool_trace": [dict(self.RECORDED, truncated=True)]})):
                os.makedirs(os.path.join(root, "o__r", sha))
                with open(os.path.join(root, "o__r", sha, "review.json"), "w") as f:
                    json.dump(dict(rec, sha=sha, **extra), f)
            with _mock.patch.dict(os.environ, {"CRUCIBLE_REVIEWS": root}):
                m = self._mod()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["review_work.py", "2026-12-01", "2026-12-01"])
        rows = {ln.split(" | ")[2]: ln for ln in out.getvalue().splitlines() if ln.startswith("| 2026")}
        self.assertTrue(rows["aaaaaaaa"].endswith("| 10 | 2 | 1 |"))
        self.assertTrue(rows["bbbbbbbb"].endswith("| 10 | - | - |"))
        self.assertTrue(rows["cccccccc"].endswith("| 10 | 2+ | 1+ |"))
        self.assertIn("| out_tok | reads | greps |", out.getvalue())

    def test_p90_nearest_rank(self):
        m = self._mod()
        self.assertEqual(m.p90([7]), 7)
        self.assertEqual(m.p90([30, 10, 20]), 30)                    # ceil(2.7) = 3rd smallest
        self.assertEqual(m.p90(list(range(10, 101, 10))), 90)       # ceil(9.0) = 9th of 10
        self.assertEqual(m.p90(list(range(1, 12))), 10)             # ceil(9.9) = 10th of 11, an observed value
        self.assertEqual(m.p90([5] * 9 + [500]), 5)                 # one slow review in 10 is above the p90
        self.assertEqual(m.tail([5] * 9 + [500]), "p90 5 s")
        self.assertEqual(m.tail([5] * 8 + [500]), "max 500 s")      # n < 10: nearest rank is the max, so say so

    def test_summary_prints_p90_beside_median(self):
        import contextlib, io
        with tempfile.TemporaryDirectory() as root:
            for i, wall in enumerate([60, 60, 60, 60, 60, 60, 60, 60, 300, 900]):   # flat median, a long tail
                sha = f"{i:040d}"
                os.makedirs(os.path.join(root, "o__r", sha))
                with open(os.path.join(root, "o__r", sha, "review.json"), "w") as f:
                    json.dump({"status": "done", "sha": sha, "started": "2026-12-01T12:00:00+00:00",
                               "finished": f"2026-12-01T12:{wall // 60:02d}:{wall % 60:02d}+00:00"}, f)
            with _mock.patch.dict(os.environ, {"CRUCIBLE_REVIEWS": root}):
                m = self._mod()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["review_work.py", "2026-12-01", "2026-12-01"])
        self.assertIn("upstream: n=10, median wall 60 s (p90 300 s), median $0.00", out.getvalue())
        self.assertIn("self: no reviews in the window.", out.getvalue())

    def test_summary_prints_max_below_ten(self):
        import contextlib, io
        with tempfile.TemporaryDirectory() as root:
            for i, wall in enumerate([60] * 8 + [900]):                   # 9 reviews: nearest-rank p90 is the max
                sha = f"{i:040d}"
                os.makedirs(os.path.join(root, "o__crucible", sha))
                with open(os.path.join(root, "o__crucible", sha, "review.json"), "w") as f:
                    json.dump({"status": "done", "sha": sha, "started": "2026-12-01T12:00:00+00:00",
                               "finished": f"2026-12-01T12:{wall // 60:02d}:{wall % 60:02d}+00:00"}, f)
            with _mock.patch.dict(os.environ, {"CRUCIBLE_REVIEWS": root}):
                m = self._mod()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["review_work.py", "2026-12-01", "2026-12-01"])
        line = next(ln for ln in out.getvalue().splitlines() if ln.startswith("self: n="))
        self.assertIn("median wall 60 s (max 900 s)", line)
        self.assertNotIn("p90", line)

    def _by_build_run(self, specs, argv):
        """specs: (crucible_sha or None, finish minute, wall seconds) per review -> main()'s stdout."""
        import contextlib, datetime as dt, io
        with tempfile.TemporaryDirectory() as root:
            for i, (stamp, minute, wall) in enumerate(specs):
                sha = f"{i:040d}"
                os.makedirs(os.path.join(root, "o__r", sha))
                fin = dt.datetime(2026, 12, 1, 12, minute, tzinfo=dt.timezone.utc)
                rec = {"status": "done", "sha": sha, "started": (fin - dt.timedelta(seconds=wall)).isoformat(),
                       "finished": fin.isoformat()}
                if stamp is not None:
                    rec["crucible_sha"] = stamp
                with open(os.path.join(root, "o__r", sha, "review.json"), "w") as f:
                    json.dump(rec, f)
            with _mock.patch.dict(os.environ, {"CRUCIBLE_REVIEWS": root}):
                m = self._mod()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(argv)
        return out.getvalue()

    def test_by_build_splits_by_stamp_not_clock(self):
        new, old = "b" * 40, "a" * 40
        # the old build's last review finishes AFTER the new build's first: a clock split would mix them
        specs = [(old, 1 + i, 100) for i in range(10)] + [(new, 5 + i, 40) for i in range(10)] + \
                [(new + "-dirty", 30, 500), ("v0.9.0", 31, 70), (None, 32, 999), (None, 33, 999)]
        out = self._by_build_run(specs, ["review_work.py", "--by-build", "2026-12-01", "2026-12-01"])
        lines = out.splitlines()
        i = lines.index("upstream by build (crucible_sha):")
        self.assertEqual(lines[i + 1:i + 6], [
            "  aaaaaaa: n=10, median wall 100 s (p90 100 s)",              # first-finished order, no verdict note at n=10
            "  bbbbbbb: n=10, median wall 40 s (p90 40 s)",
            "  bbbbbbb-dirty: n=1, median wall 500 s (max 500 s), n<10, no verdict",   # not the commit's code: apart
            "  v0.9.0: n=1, median wall 70 s (max 70 s), n<10, no verdict",
            "  unstamped (no crucible_sha, counted in no build): 2"])
        self.assertIn("upstream: n=24,", out)                              # the group line still counts every review

    def test_by_build_off_by_default_and_usage(self):
        out = self._by_build_run([("a" * 40, 1, 60)], ["review_work.py", "2026-12-01", "2026-12-01"])
        self.assertNotIn("by build", out)
        out = self._by_build_run([("a" * 40, 1, 60)], ["review_work.py", "2026-12-01", "2026-12-01", "--by-build"])
        self.assertIn("  aaaaaaa: n=1,", out)                               # the flag may come after the days
        for bad in (["review_work.py", "--by-bild", "2026-12-01", "2026-12-01"], ["review_work.py", "--by-build", "2026-12-01"]):
            with self.assertRaises(SystemExit) as cm:
                self._by_build_run([], bad)
            self.assertIn("--by-build", str(cm.exception.code))


class TestTraceFiles(unittest.TestCase):
    """eval/replays/trace_files.py: one tool_trace call -> the checkout files it looked at, shell calls included. The
    Bash args below are shapes recorded in real tool_traces (11-30/12-01 reviews), paths shortened."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_trace_files", os.path.join(d, "trace_files.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def _bash(self, m, arg):
        return [(h["path"], h["how"], h.get("lines")) for h in m.looked_at({"tool": "Bash", "arg": arg})]

    def test_native_tools(self):
        m = self._mod()
        self.assertEqual(m.looked_at({"tool": "Read", "arg": "src/a.go", "lines": "40+20"}),
                         [{"path": "src/a.go", "how": "read", "lines": "40-59"}])
        self.assertEqual(m.looked_at({"tool": "Grep", "arg": "CreateCredential", "path": "pkg/api"}),
                         [{"path": "pkg/api", "how": "grep", "pattern": "CreateCredential"}])
        self.assertEqual(m.looked_at({"tool": "Grep", "arg": "x"})[0]["path"], ".")
        self.assertEqual(m.looked_at({"tool": "Read", "arg": ".../notes.md"}), [])      # outside the checkout
        self.assertEqual(m.looked_at({"tool": "StructuredOutput", "arg": "{}"}), [])

    def test_readers_with_lines_pipes_and_redirects(self):
        m = self._mod()
        self.assertEqual(self._bash(m, "cat src/f.js && sed -n 230,340p src/S.js && cat src/E.js | head -150"),
                         [("src/f.js", "read", None), ("src/S.js", "read", "230-340"), ("src/E.js", "read", None)])
        self.assertEqual(self._bash(m, "awk 'NR<=6160 && /^class /{c=$0} END{print c}' tests/test_core.py"),
                         [("tests/test_core.py", "read", None)])
        self.assertEqual(self._bash(m, "head -n 40 a.py; tail -20 b.py; sed -n '14,$p' c.js > $D/body.js"),
                         [("a.py", "read", None), ("b.py", "read", None), ("c.js", "read", "14-$")])

    def test_greps_paths_and_pipe_stdin(self):
        m = self._mod()
        self.assertEqual(self._bash(m, 'grep -rn "detectFeatures\\|ANISOTROPY" src docs README.md 2>/dev/null | grep -v "RNG"'),
                         [("src", "grep", None), ("docs", "grep", None), ("README.md", "grep", None)])
        self.assertEqual(self._bash(m, "grep -rln \"x\" --include=*.js ."), [(".", "grep", None)])
        self.assertEqual(self._bash(m, "rg -n ManualOnly src/Inlet -g '*.cs'"), [("src/Inlet", "grep", None)])
        self.assertEqual(self._bash(m, "rg ManualOnly"), [(".", "grep", None)])           # rg is recursive
        self.assertEqual(self._bash(m, "grep -n foo"), [])                                 # stdin, no file
        self.assertEqual(self._bash(m, "grep -e '-x' -n a.c"), [("a.c", "grep", None)])
        self.assertEqual(m.looked_at({"tool": "Bash", "arg": "grep -n Foo a.c"})[0]["pattern"], "Foo")

    def test_git_reads(self):
        m = self._mod()
        self.assertEqual(self._bash(m, 'git -C . show HEAD:README.md | grep -n "x"'), [("README.md", "read", None)])
        self.assertEqual(self._bash(m, "git diff aa646d0 HEAD -- src/L.js src/S.js"),          # changes only
                         [("src/L.js", "probe", None), ("src/S.js", "probe", None)])
        self.assertEqual(self._bash(m, "git log --oneline -- pkg/a.go"), [("pkg/a.go", "probe", None)])
        self.assertFalse(m.covers({"path": "pkg/a.go", "how": "probe"}, "pkg/a.go"))
        # REV:path is from the repository root unless ./ or ../ (gitrevisions), whatever the cwd (review116)
        self.assertEqual(self._bash(m, "git -C sub show HEAD:a.py; cd sub && git show HEAD:./b.py"),
                         [("a.py", "read", None), ("sub/b.py", "read", None)])
        self.assertEqual(self._bash(m, "git grep -n Foo HEAD"), [(".", "grep", None)])             # a rev, not a path
        self.assertEqual(self._bash(m, "git grep -n Foo HEAD~2 main..topic src"), [("src", "grep", None)])
        self.assertEqual(self._bash(m, "git grep -n -e Foo HEAD main -- lib"), [("lib", "grep", None)])   # review118
        self.assertEqual(self._bash(m, "git grep Foo src/../lib ../x"), [("lib", "grep", None)])     # paths, not ranges
        self.assertEqual(self._bash(m, "git grep -n -e Foo HEAD src"), [("src", "grep", None)])     # review119
        self.assertEqual(self._bash(m, "git grep -e Foo lib"), [("lib", "grep", None)])
        self.assertEqual(self._bash(m, "git grep Foo HEAD:lib"), [("lib", "grep", None)])
        self.assertEqual(self._bash(m, "git grep Foo HEAD~1..HEAD a...b"), [(".", "grep", None)])
        for pat in ("^class Foo", "a..b", "foo~bar", "deadbeef", "HEAD"):    # a pattern is never a rev (review117)
            with self.subTest(pat=pat):
                got = m.looked_at({"tool": "Bash", "arg": f'git grep -n "{pat}" src/'})
                self.assertEqual([(h["path"], h["pattern"]) for h in got], [("src", pat)])
        self.assertEqual(self._bash(m, "git grep -n Foo origin/main -- lib"), [("lib", "grep", None)])
        self.assertEqual(self._bash(m, "git blame -L 1,9 src/x.c"), [("src/x.c", "read", None)])
        self.assertEqual(self._bash(m, "git grep -n Foo -- lib"), [("lib", "grep", None)])
        self.assertEqual(self._bash(m, "git log --oneline 684e124..HEAD"), [])

    def test_cd_outside_heredoc_and_cut_arg(self):
        m = self._mod()
        self.assertEqual(self._bash(m, "cd sub && cat ../a.py ../../x.py && cd /tmp && cat b.py"),
                         [("a.py", "read", None)])
        self.assertEqual(self._bash(m, "cd /tmp && python3 -I - <<'EOF'\nimport json\nopen('src/a.py')\nEOF"), [])
        self.assertEqual(self._bash(m, "cat /etc/hosts ~/x .../y"), [])
        cut = "cat " + "d/" * 96 + "half"                  # exactly the 200-char cap: the last token may be cut
        self.assertEqual(len(cut), 200)
        self.assertEqual(self._bash(m, cut), [])
        self.assertEqual(self._bash(m, "cat 'unbalanced.py"), [("unbalanced.py", "read", None)])

    def test_lexer_review116_shapes(self):
        """Each shape self-review review116 found the shlex version got wrong."""
        m = self._mod()
        self.assertEqual(self._bash(m, "cat a.py\ncat b.py"), [("a.py", "read", None), ("b.py", "read", None)])
        self.assertEqual(self._bash(m, "cd sub\ncat a.py;\ncat b.py"), [("sub/a.py", "read", None), ("sub/b.py", "read", None)])
        self.assertEqual(self._bash(m, "(cd sub && cat a.py); cat b.py"), [("sub/a.py", "read", None), ("b.py", "read", None)])
        self.assertEqual(self._bash(m, "if grep -q x a.py; then cat b.py; fi"), [("a.py", "grep", None), ("b.py", "read", None)])
        self.assertEqual(self._bash(m, "for f in a b; do cat $f; done; { cat c.py; }"), [("c.py", "read", None)])
        self.assertEqual(self._bash(m, 'grep -rn "operator<<" src'), [("src", "grep", None)])
        self.assertEqual(m.looked_at({"tool": "Bash", "arg": 'grep -rn "operator<<" src'})[0]["pattern"], "operator<<")
        self.assertEqual(self._bash(m, 'grep -n "x > y" src/a.py'), [("src/a.py", "grep", None)])
        self.assertEqual(m.looked_at({"tool": "Bash", "arg": 'grep -n "x > y" a.py'})[0]["pattern"], "x > y")
        self.assertEqual(self._bash(m, "cat < src/a.py; wc -l<b.py"), [("src/a.py", "read", None), ("b.py", "read", None)])
        self.assertEqual(self._bash(m, "cat src/a.py>/tmp/o 2>&1"), [("src/a.py", "read", None)])
        self.assertEqual(self._bash(m, 'grep foo <<< "$x" src/a.c'), [("src/a.c", "grep", None)])
        self.assertEqual(self._bash(m, "cat <<EOF > /dev/null\nsrc/fake.py\nEOF\nsed -n 1,5p src/a.c"),
                         [("src/a.c", "read", "1-5")])
        self.assertEqual(m.looked_at({"tool": "Bash", "arg": 'grep -rn "a\\|b" .'})[0]["pattern"], "a\\|b")
        self.assertEqual(m.looked_at({"tool": "Read", "arg": "a.py", "lines": "40+20"})[0]["lines"], "40-59")
        self.assertEqual(m.looked_at({"tool": "Read", "arg": "a.py", "lines": "40+"})[0]["lines"], "40-$")
        self.assertEqual(m.ARG_CAP, U.TRACE_ARG_CHARS)

    def test_lists_never_cover_contents(self):
        m = self._mod()
        self.assertEqual(self._bash(m, "find . -path ./node_modules -prune -o -iname '*draft*' -print; ls src"),
                         [(".", "list", None), ("src", "list", None)])
        self.assertFalse(m.covers({"path": ".", "how": "list"}, "src/a.go"))
        self.assertTrue(m.covers({"path": ".", "how": "grep"}, "src/a.go"))
        self.assertTrue(m.covers({"path": "src", "how": "grep"}, "src/a.go"))
        self.assertFalse(m.covers({"path": "src", "how": "grep"}, "srcx/a.go"))
        self.assertTrue(m.covers({"path": "test*", "how": "grep"}, "tests/t.py"))
        self.assertEqual(m.files_looked([{"calls": [{"tool": "Bash", "arg": "cat a.py; grep -n x a.py"},
                                                    {"tool": "Read", "arg": "a.py"}]}]), {"a.py": ["grep", "read"]})


    def test_main_kind_filter_and_cut_marks(self):
        import contextlib, io
        m = self._mod()
        cut = "grep -rn foo " + "x" * (m.ARG_CAP - 13)
        self.assertEqual(len(cut), m.ARG_CAP)
        d = {"tool_trace": [
            {"kind": "review", "model": "o", "n_calls": 200, "truncated": True, "label": "pass 1: a.go",
             "calls": [{"tool": "Read", "arg": "a.go"}, {"tool": "Bash", "arg": cut}]},
            {"kind": "verify", "model": "o", "n_calls": 1, "timed_out": True,
             "calls": [{"tool": "Read", "arg": "b.go"}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            f = os.path.join(tmp, "review.json")
            with open(f, "w") as fh:
                json.dump(d, fh)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["--kind", "review", f])
            text = out.getvalue()
            self.assertIn("-- review n_calls=200 TRUNCATED | pass 1: a.go", text)
            self.assertIn("read a.go", text)
            self.assertNotIn("b.go", text)                  # the verify entry is filtered out
            self.assertEqual(text.count(" CUT"), 1)          # only the arg at the cap
            self.assertNotIn("x" * 80, text)                 # 70-char preview by default
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["--wide", f])
            text = out.getvalue()
            self.assertIn("x" * 80, text)
            self.assertIn("-- verify n_calls=1 TIMED_OUT", text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                m.main(["--kind", "reveiw", f])             # a typo or an untraced pass must say so, not print nothing
            self.assertIn("NO ENTRY of kind 'reveiw' (kinds present: review, verify)", out.getvalue())
            for untraced in ({}, {"tool_trace": []}):        # an old image or tracing off: no trace at all
                with open(f, "w") as fh:
                    json.dump(untraced, fh)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    m.main(["--kind", "review", f])
                self.assertIn("NO ENTRY of kind 'review' (kinds present: none, no tool_trace)", out.getvalue())
            for bad in (["--kind"], ["--kind", "--wide", f], ["--kind", f]):    # a missing kind must not print all
                with self.assertRaises(SystemExit) as cm, contextlib.redirect_stdout(io.StringIO()):
                    m.main(bad)
                self.assertIn("usage", str(cm.exception.code))


class TestSliceTrain(unittest.TestCase):
    """eval/replays/slice_train.py (lever 1, pre-registered b366890): which names count as calls and definitions, and
    what one PR's slice attaches."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_slice", os.path.join(d, "slice_train.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_defined_name(self):
        m = self._mod()
        for line, want in [("def load_designer(self, x):", "load_designer"),
                           ("func (s *Srv) CreateCredential(ctx context.Context) error {", "CreateCredential"),
                           ("export async function upsertRef<T>(a: T) {", "upsertRef"),
                           ("const fetchAll = async (q) => {", "fetchAll"),
                           ("\t\tinternal override bool ProcessAssemblyDesigner (AssemblyDefinition a)", "ProcessAssemblyDesigner"),
                           ("  async createEntity(input: Partial<T>): Promise<T> {", "createEntity"),
                           ("    return this.createEntity(input,", None),          # a statement, not a head
                           ("    var x = Resolve (name,", None),
                           ("  if (fixLegacyStep.ProcessAssemblyDesigner (assembly)) {", None),
                           ("    Log.LogDebugMessage ($\"x\");", None)]:
            with self.subTest(line=line):
                self.assertEqual(m.defined_name(line), want)

    def _files(self, path, added):
        return [{"path": path, "hunks": [{"lines": [("+", t, None, n) for n, t in added]}]}]

    def test_calls_skip_keywords_comments_short_and_own(self):
        m = self._mod()
        files = self._files("src/a.ts", [(1, "if (ok(x)) { doThing(new Widget(y)); }"),
                                         (2, "// commented(z)"), (3, "function helper(a) { return fetchAll(a); }"),
                                         (4, "helper(1); doThing(2);")])
        self.assertEqual(list(m.calls(files)), ["doThing", "Widget", "fetchAll"])   # ok: <= 2 chars; helper: own

    def test_slice_attaches_defs_and_peers_ranked_and_capped(self):
        import tempfile, subprocess
        m = self._mod()
        with tempfile.TemporaryDirectory() as root:
            def w(p, body):
                os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
                open(os.path.join(root, p), "w").write(body)
            w("src/a.py", "x = 1\nresult = compute(x)\n")
            w("src/lib.py", "".join(f"# pad {i}\n" for i in range(40)) + "def compute(v):\n    if v is None:\n        return 0\n")
            w("src/b.py", "".join(f"# b {i}\n" for i in range(20)) + "y = compute(2)\n")
            w("other/c.py", "z = compute(3)\n")
            w("other/d.py", "z = compute(4)\n")
            w("other/e.py", "z = compute(5)\n")
            w("node_modules/x/f.py", "def compute(v):\n    pass\n")
            subprocess.run(["git", "init", "-q", root], check=True)
            subprocess.run(["git", "-C", root, "add", "-A"], check=True)
            got = m.slice_pr(root, self._files("src/a.py", [(2, "result = compute(x)")]))
            self.assertIn(("src/lib.py", 41), got)                  # the definition line
            self.assertIn(("src/lib.py", 43), got)                  # within the 29 after it
            self.assertNotIn(("node_modules/x/f.py", 1), got)       # vendored: skipped
            self.assertNotIn(("src/a.py", 2), got)                  # the call itself is no peer
            self.assertIn(("src/b.py", 6), got)                     # same-dir peer: 15 lines before its call at :21
            self.assertNotIn(("src/b.py", 5), got)
            peers = {p for p, _ in got if p.startswith("other/")}
            self.assertEqual(peers, {"other/c.py", "other/d.py"})   # 3 distinct peer files, src/b.py first
            m.CAP = 5
            self.assertEqual(len(m.slice_pr(root, self._files("src/a.py", [(2, "result = compute(x)")]))), 5)

    def test_reached_and_unreachable_locus(self):
        m = self._mod()
        got = {("a.cs", 88): "if (x == null) return false;", ("b.cs", 3): "ManualOnly"}
        self.assertTrue(m.reached(got, lambda p: p == "a.cs", lambda n, t: 87 <= n <= 90))
        self.assertFalse(m.reached(got, lambda p: p == "a.cs", lambda n, t: 91 <= n <= 95))
        self.assertTrue(m.reached(got, lambda p: p != "gen.cs", lambda n, t: "ManualOnly" in t))
        self.assertFalse(m.reached(got, None, None))                # AO: no line to attach
        self.assertEqual(len(m.GATE), 6)

    def test_main_refuses_sealed_and_marks_absent_gate_prs(self):
        import io, contextlib, tempfile
        from unittest import mock
        m = self._mod()
        with tempfile.TemporaryDirectory() as rb:
            for d in ("corpus/heldout50", "corpus/final84", "runs/ra/scoring"):
                os.makedirs(f"{rb}/{d}")
            with open(f"{rb}/corpus/manifest.json", "w") as f:
                json.dump([], f)
            def run(results, sealed_in=None):
                for n in ("heldout50", "final84"):
                    with open(f"{rb}/corpus/{n}/SEAL.json", "w") as f:
                        json.dump({"keys": ["x_1-a"] if n == sealed_in else []}, f)
                with open(f"{rb}/runs/ra/scoring/results.details.json", "w") as f:
                    json.dump(results, f)
                out = io.StringIO()
                with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {"RB": rb}):
                    m.main("ra")
                return out.getvalue()
            for split in ("heldout50", "final84"):          # either seal refuses, before any checkout
                with self.subTest(split=split), self.assertRaises(SystemExit):
                    run([{"pr_key": "x_1-a"}], split)
            out = run([])                                   # a run without the gate PRs: absent, not "-"
            self.assertEqual(out.count(" absent"), len(m.GATE) + len(m.FLAKY))
            self.assertIn("gate: 0 of 6", out)


class TestPriorOpen(unittest.TestCase):
    """A full round re-verifies the previous round's unanswered findings whose cited lines are still in the file
    (eval/NOTES 2026-12-02, "vanished on a full re-review")."""

    def test_find_window(self):
        old = "a\nb\nc\nd\ne\nf\n"
        self.assertEqual(V.find_window(old, "x\ny\n" + old, 3), 5)            # moved down by two lines
        self.assertEqual(V.find_window(old, "x\n  a\n\tb\nc\n d\ne\n", 3), 4)  # re-indented: still the same lines
        self.assertEqual(V.find_window(old, "a\nb\nC\nd\ne\n", 3), None)     # the cited line changed
        self.assertEqual(V.find_window(old, "a\nb\nc\nd\nZ\n", 3), None)     # a line in the window changed
        self.assertEqual(V.find_window(old, old + old, 3), None)                  # twice: ambiguous
        self.assertEqual(V.find_window(old, old, 1), 1)                           # file edge: a shorter window
        self.assertEqual(V.find_window("}\n\n\n", "}\n\n\n", 1), None)      # one non-blank line matches anywhere
        self.assertEqual(V.find_window(old, old, 0), None)
        self.assertEqual(V.find_window(old, old, 99), None)

    def test_reopen_prior(self):
        old = {"a.py": "def f(x):\n    y = x + 1\n    return y\n", "t.py": "def test():\n    assert f(1) == 2\n"}
        new = {"a.py": "import os\n\ndef f(x):\n    y = x + 1\n    return y\n", "t.py": "def test():\n    assert f(1) == 3\n"}
        fs = [{"id": "CR-1", "source": "review", "file": "a.py", "line": 2, "title": "Off by one in f", "severity": "low"},
              {"id": "CR-2", "source": "review", "file": "a.py", "line": 2, "title": "f rounds wrong", "severity": "low"},
              {"id": "CR-3", "source": "review", "file": "t.py", "line": 2, "title": "Wrong expected value"},
              {"id": "CR-4", "source": "review", "file": "a.py", "line": 2, "title": "No test for the overflow case"},
              {"id": "CR-5", "source": "style", "file": "a.py", "line": 2, "title": "Line too long"},
              {"id": "CR-6", "source": "review", "file": "PR_DRAFT.md", "line": 1, "title": "Body overstates"},
              {"id": "CR-7", "source": "review", "file": "a.py", "line": 2, "title": "Doubted", "severity": "low",
               "non_blocking": V.DOUBT_CAP, "capped_from": "medium",
               "verification": {"status": "disputed"}}]
        out = V.reopen_prior(fs, {"CR-2"}, "c" * 40, lambda p: old.get(p, ""), lambda p: new.get(p, ""))
        # CR-2 answered, CR-3's line changed, CR-4 an absence finding, CR-5 not a model finding, CR-6 not in git
        self.assertEqual([f["id"] for f in out], ["CR-1", "CR-7"])
        self.assertEqual({(f["line"], f["reverified_from"], f["prior_open"]) for f in out}, {(4, "c" * 10, True)})
        self.assertEqual(out[1]["severity"], "medium")                 # an earlier round's doubt cap is undone (new_code)
        self.assertNotIn("non_blocking", out[1])

    def test_full_round_after_a_rebase_reverifies_the_unanswered_finding(self):
        with tempfile.TemporaryDirectory() as d:
            repo, home = os.path.join(d, "r"), os.path.join(d, "home")
            os.makedirs(os.path.join(repo, "src"))
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            w = lambda p, t: open(os.path.join(repo, p), "w").write(t)
            g("init", "-q", "-b", "main"); w("src/a.js", "export const a = 1;\n"); w("src/b.js", "export const b = 1;\n")
            g("add", "-A"); g("commit", "-qm", "base"); g("checkout", "-qb", "x")
            w("src/b.js", "export const b = 1;\nexport function g() { return 2; }\n")
            g("commit", "-qam", "add g")
            raise_it = [True]
            verified = []

            def fake(prompt, model, schema, cwd, budget=None, tools=None, effort="high", timeout=1500, kind="other", label=None):
                if "findings" in schema["properties"]:
                    found = [{"severity": "medium", "file": "src/b.js", "line": 2, "title": "g returns a constant",
                              "problem": "callers expect the input back", "caused_by_this_change": True,
                              "reachable_in_real_use": True, "wrong_if": "callers want 2", "fix": "return x"}] \
                        if raise_it[0] and "export function g" in prompt else []
                    return {"summary": "s", "findings": found}, 0.01
                verified.append(prompt)
                return {"keep": True, "severity": "medium", "method": "read", "actions": "read", "evidence": "seen",
                        "confidence": "high"}, 0.001

            olds = (V.HOME, U.HOME, V.claude, os.environ.get("CRUCIBLE_CACHE"), os.environ.get("CRUCIBLE_PRIOR_OPEN"))
            V.HOME = U.HOME = home
            os.environ["CRUCIBLE_CACHE"] = os.path.join(home, "cache")
            os.environ.pop("CRUCIBLE_PRIOR_OPEN", None)
            V.claude = fake
            run = lambda **kw: U.read_json(os.path.join(V.run_review(repo, "main", offline=True, skip_checks=True,
                                                                     no_tiers=True, log=lambda *_: None, **kw), "review.json"))
            try:
                r1 = run()
                self.assertEqual([f["title"] for f in r1["findings"]], ["g returns a constant"])
                # main moves on (a.js) and the branch is rebased: a new merge-base, so the next round is a full one,
                # and this time the pass doesn't raise the finding again
                g("checkout", "-q", "main"); w("src/a.js", "export const a = 2;\n"); g("commit", "-qam", "main moves")
                g("checkout", "-q", "x"); g("rebase", "-q", "main")
                raise_it[0] = False
                verified.clear()
                r2 = run()
                self.assertEqual(r2["status"], "done", r2.get("reason"))
                self.assertNotIn("incremental", r2)
                self.assertEqual(r2.get("prior_open"), {"from": r1["sha"], "reverified": 1})
                kept = [f for f in r2["findings"] if f["title"] == "g returns a constant"]
                self.assertEqual(len(kept), 1)
                self.assertEqual((kept[0]["line"], kept[0]["prior_open"], kept[0]["reverified_from"]), (2, True, r1["sha"][:10]))
                self.assertEqual(kept[0]["verification"]["status"], "verified")
                self.assertEqual(len(verified), 1)                    # verified again at HEAD, not carried
                self.assertIn(f"1 unanswered finding(s) from `{r1['sha'][:10]}` re-verified", V.report(r2, {}))
                # the kill switch: a --full re-run of the same commit with it off starts from nothing again
                os.environ["CRUCIBLE_PRIOR_OPEN"] = "0"
                r3 = run(full=True, force=True)
                self.assertNotIn("prior_open", r3)
                self.assertEqual(r3["findings"], [])
                # an answered finding isn't reopened
                os.environ.pop("CRUCIBLE_PRIOR_OPEN")
                U.write_json(os.path.join(home, "reviews", "r", r1["sha"], "answers.json"),
                             {r1["findings"][0]["id"]: {"disposition": "deferred", "note": "later"}})
                U.write_json(os.path.join(home, "projects", "r", "branches.json"), {"x": [r1["sha"]]})
                r4 = run(full=True, force=True)
                self.assertNotIn("prior_open", r4)
            finally:
                V.HOME, U.HOME, V.claude = olds[0], olds[1], olds[2]
                for k, v in (("CRUCIBLE_CACHE", olds[3]), ("CRUCIBLE_PRIOR_OPEN", olds[4])):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class TestPriorOpenLog(unittest.TestCase):
    """eval/replays/prior_open_log.py: a replay of CRUCIBLE_PRIOR_OPEN's pick must use the history as at run time."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        sys.path.insert(0, d)
        try:
            spec = importlib.util.spec_from_file_location("rb_polog", os.path.join(d, "prior_open_log.py"))
            m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        finally:
            sys.path.remove(d)
        return m

    def test_runtime_prior_skips_later_and_unfinished(self):
        m = self._mod()
        recs = {"a": {"status": "done", "finished": "2026-12-02T10:00"},
                "b": {"status": "failed", "finished": "2026-12-02T11:00"},
                "c": {"status": "done", "started": "2026-12-02T12:00"},
                "d": {"status": "done", "finished": "2026-12-02T13:00"}}
        hist = ["a", "b", "c", "d"]
        # c's round: d finished after it started (not done then), b failed, so a; prior_open today would take d
        self.assertEqual(m.runtime_prior(hist, "c", "2026-12-02T12:00", recs), "a")
        # a re-review of c that started after d finished: d counts though it sits after c's slot (not cut at sha)
        self.assertEqual(m.runtime_prior(hist, "c", "2026-12-02T14:00", recs), "d")
        self.assertIsNone(m.runtime_prior(hist, "a", "2026-12-02T09:00", recs))
        # a prior listed earlier but finished after this round started was not there yet
        self.assertIsNone(m.runtime_prior(["a", "c"], "c", "2026-12-02T09:30", recs))

    def test_rows_replays_and_counts_unreplayed_apart(self):
        m = self._mod()
        with tempfile.TemporaryDirectory() as h:
            repo = os.path.join(h, "repo")
            os.makedirs(repo)
            g = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                          check=True, capture_output=True, text=True).stdout.strip()
            g("init", "-q")
            code = "".join(f"line{i}\n" for i in range(20))
            open(os.path.join(repo, "f.py"), "w").write(code)
            g("add", "f.py"); g("commit", "-qm", "a"); a = g("rev-parse", "HEAD")
            open(os.path.join(repo, "f.py"), "w").write("new\n" + code)
            g("commit", "-qam", "b"); b = g("rev-parse", "HEAD")
            gone = "f" * 40
            fnd = {"id": "1", "source": "review", "title": "wrong value", "file": "f.py", "line": 10}
            recs = {a: {"status": "done", "started": "2026-12-02T10:00", "finished": "2026-12-02T10:05",
                        "findings": [fnd]},
                    b: {"status": "done", "started": "2026-12-02T11:00", "finished": "2026-12-02T11:05"},
                    gone: {"status": "done", "started": "2026-12-02T09:00", "finished": "2026-12-02T09:05"}}
            recs["c" * 40] = {"status": "done", "started": "2026-12-02T12:00", "finished": "2026-12-02T12:05"}
            recs["d" * 40] = {"status": "done", "started": "2026-12-02T13:00", "finished": "2026-12-02T13:05",
                              "incremental": {"from": "c" * 40}}
            for p, hist in (("p", [a, b]), ("q", [gone, b]), ("r", [a, b]), ("s", [b]), ("t", [a, "c" * 40]),
                            ("u", ["c" * 40, "d" * 40])):
                os.makedirs(os.path.join(h, "projects", p))
                U.write_json(os.path.join(h, "projects", p, "branches.json"), {"x": hist})
                for sha in hist:
                    os.makedirs(os.path.join(h, "reviews", p, sha))
                    U.write_json(os.path.join(h, "reviews", p, sha, "review.json"), recs[sha])
            clones = {k: repo for k in "pqstu"}
            got = {r[0] + r[2][:1]: r for r in m.rows("2026-12-02T10:30", h, clones)}
            self.assertEqual(sorted(got), ["p" + b[0], "q" + b[0], "r" + b[0], "s" + b[0], "tc", "uc", "ud"])
            self.assertEqual((got["s" + b[0]][5], got["s" + b[0]][6]), (0, ""))          # first round: no prior
            self.assertEqual((got["tc"][5], got["tc"][6]), (None, "round not in clone"))
            self.assertEqual((got["ud"][3], got["ud"][5]), ("incremental", None))
            got = {k[0]: v for k, v in got.items() if k[0] in "pqr"}
            self.assertEqual((got["p"][4], got["p"][5]), (a, 1))         # window moved one line, reopened
            self.assertEqual((got["q"][5], got["q"][6]), (None, "prior not in clone"))
            self.assertEqual((got["r"][5], got["r"][6]), (None, "no clone"))
            self.assertIn("reopened (replayed) 1; full rounds not replayed (not counted) 2",
                          m.summary(list(got.values()), "x"))


class TestHoldsNotCaused(unittest.TestCase):
    """eval/replays/holds_not_caused.py: the rule behind NOTES' 292 / 46 / 74, kept as first run, flaws beside it."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_holds", os.path.join(d, "holds_not_caused.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_counts_entries_unique_ids_gate_and_cut(self):
        m = self._mod()
        nc = "not caused by this change"
        d = lambda i, ev, nb=None: {"id": i, "non_blocking": nb, "verification": {"evidence": ev}}
        recs = {("o__r", "a"): {"started": "2026-12-01T10:00:00", "dropped": [
                    d("1", "The claim holds, but it predates the range.", nc),
                    d("2", "The claim is really about line 9. Not caused by this change.", nc),
                    d("3", "Wrong line.", nc)]},
                ("o__r", "b"): {"started": "2026-12-01T11:00:00", "dropped": [d("1", "Claim holds; pre-existing.", nc)]},
                ("o__r", "c"): {"started": "2026-12-03T00:00:00", "dropped": [d("9", "pre-existing")]},
                ("JROtto5__crucible", "s"): {"started": "2026-12-01T10:00:00", "dropped": [d("1", "not a regression")]}}
        with tempfile.TemporaryDirectory() as h:
            for (proj, sha), r in recs.items():
                os.makedirs(os.path.join(h, "reviews", proj, sha))
                U.write_json(os.path.join(h, "reviews", proj, sha, "review.json"), dict(r, repo=proj))
            c = m.count(h, before="2026-12-02T00:00:00")
            up = lambda k: c["upstream", k]
            self.assertEqual((up("dropped"), up("dropped unique"), up("causal"), up("causal unique")), (4, 3, 3, 2))
            # "is really" matches the registered rule, not the word-bounded one
            self.assertEqual((up("holds"), up("holds unique"), up("holds_wb"), up("holds_wb unique")), (3, 2, 2, 1))
            # declared is gated on the causal pattern; declared_any is the field alone
            self.assertEqual((up("declared"), up("declared_any"), up("declared_any unique")), (3, 4, 3))
            self.assertEqual((c["self", "dropped"], c["self", "causal"]), (1, 1))
            self.assertEqual(m.count(h)["upstream", "dropped"], 5)
            # no "even if" in these records, so the third gate keeps what the word-bounded one keeps
            self.assertEqual((up("holds_gated"), up("holds_gated unique")), (2, 1))

    def test_even_if_gate_is_per_sentence_and_per_match(self):
        m = self._mod()
        self.assertFalse(m.unconditional_hold("Even if the gap is real, the change didn't cause it."))
        self.assertTrue(m.unconditional_hold("Even if unused. The claim holds, but it predates the range."))
        # a later unconditional match in the same text still counts
        self.assertTrue(m.unconditional_hold("Even if this is real, x; the defect holds and is pre-existing."))
        self.assertFalse(m.unconditional_hold("The claim is really about line 9."))
        # a dot inside a file name or a number doesn't end the sentence
        self.assertFalse(m.unconditional_hold("Even if the gap in util.py:38 is real, it is pre-existing."))
        d = lambda i, ev: {"id": i, "verification": {"evidence": ev}}
        with tempfile.TemporaryDirectory() as h:
            os.makedirs(os.path.join(h, "reviews", "o__r", "a"))
            U.write_json(os.path.join(h, "reviews", "o__r", "a", "review.json"), {"repo": "o__r", "dropped": [
                d("1", "Even if the gap is real, it is pre-existing."), d("2", "The claim holds; pre-existing.")]})
            c = m.count(h)
            self.assertEqual((c["upstream", "holds_wb"], c["upstream", "holds_gated"]), (2, 1))


class TestKeepConfirmed(unittest.TestCase):
    """eval/replays/keep_confirmed.py: the pre-registered reach replay of keeping confirmed-mechanism drops."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_keepconf", os.path.join(d, "keep_confirmed.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_confirmed_wording_and_even_if_gate(self):
        m = self._mod()
        self.assertTrue(m.confirmed("Mechanism is accurate but does not survive the falsification test."))
        self.assertTrue(m.confirmed("The mechanism holds; unsupported platform."))
        self.assertTrue(m.confirmed("The claim holds, but it predates the range."))
        self.assertTrue(m.confirmed("The defect is confirmed by reading."))
        self.assertFalse(m.confirmed("The claim is really about line 9."))
        self.assertFalse(m.confirmed("The mechanism is not accurate."))
        self.assertFalse(m.confirmed("Even if the mechanism is accurate in util.py:38, it is unreachable."))
        self.assertTrue(m.confirmed("Even if unused. The mechanism is real here."))
        self.assertFalse(m.confirmed(None))
        # the printed reason starts at the confirming match, not at an earlier gated one
        x = {"verification": {"evidence": "Even if the cache is cold, the claim holds once. The mechanism is accurate."}}
        self.assertEqual(m.reason(x), "mechanism is accurate.")

    def test_upstream_dedupes_skips_self_and_nits_and_rates_per_review(self):
        m = self._mod()
        d = lambda i, ev, nb=None: {"id": i, "title": "t" + i, "file": "f.py", "line": 3, "severity": "low",
                                    "non_blocking": nb, "verification": {"evidence": ev}}
        recs = {("o__r", "a"): {"dropped": [d("2", "Wrong line."), d("1", "Mechanism is real, but intended.")],
                                "nits_dropped": [d("9", "The claim holds.")]},
                ("o__r", "b"): {"dropped": [d("1", "Mechanism is real, but intended.")]},
                ("o__r", "c"): {"dropped": [d("3", "The claim holds.", "not caused by this change")]},
                ("JROtto5__crucible", "s"): {"dropped": [d("4", "The claim holds.")]}}
        with tempfile.TemporaryDirectory() as h:
            for (proj, sha), r in recs.items():
                os.makedirs(os.path.join(h, "reviews", proj, sha))
                U.write_json(os.path.join(h, "reviews", proj, sha, "review.json"), dict(r, repo=proj))
            n, rows = m.upstream(h)
        self.assertEqual(n, 3)   # the self review is not read
        self.assertEqual([(r["key"], r["id"]) for r in rows], [("o__r", "1"), ("o__r", "3")])
        self.assertEqual(rows[0]["why"], "Mechanism is real, but intended.")
        self.assertEqual(rows[1]["why"], "not caused by this change")

    def test_train_tags_missed_high_files_and_refuses_sealed(self):
        m = self._mod()
        with tempfile.TemporaryDirectory() as rb:
            def put(rel, obj):
                os.makedirs(os.path.dirname(os.path.join(rb, rel)), exist_ok=True)
                U.write_json(os.path.join(rb, rel), obj)
            put("corpus/heldout50/SEAL.json", {"keys": ["sealed_pr"]})
            put("corpus/final84/SEAL.json", {"keys": []})
            put("golden/p.json", {"findings": [{"tp_fp": "tp", "severity": "high", "file": "a.cs"},
                                               {"tp_fp": "tp", "severity": "high", "file": "b.cs"},
                                               {"tp_fp": "tp", "severity": "low", "file": "a.cs"}]})
            put("runs/x/scoring/results.details.json",
                [{"pr_key": "p", "candidate_findings": [{"covered_golden_indices": [1]}]}])
            ev = {"evidence": "Mechanism is accurate but unsupported."}
            put(".try-agent-x/out/p/review.json", {"dropped": [{"id": "1", "file": "a.cs", "verification": ev},
                                                               {"id": "2", "file": "b.cs", "verification": ev}]})
            n, rows = m.train(rb, ["x"])
            self.assertEqual(n, 1)
            # #0 is a missed high item in a.cs; #1 (b.cs) is covered and #2 is low, so neither tags
            self.assertEqual([(r["key"], r["id"], r["tag"]) for r in rows],
                             [("x/p", "1", "missed-file #0"), ("x/p", "2", "")])
            put("runs/y/scoring/results.details.json", [{"pr_key": "sealed_pr", "candidate_findings": []}])
            with self.assertRaises(AssertionError):
                m.train(rb, ["y"])


class TestVanishSplit(unittest.TestCase):
    """eval/replays/vanish_split.py: the pre-registered split of findings that vanish into a full re-review."""
    def _mod(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_vanish", os.path.join(d, "vanish_split.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_classify_and_why(self):
        m = self._mod()
        old = "a\nb\nc\nd\ne\n"
        self.assertEqual(m.classify(old, "z\n  a\nb\nc\nd\ne\n", 3), "untouched")
        self.assertEqual(m.classify(old, "a\nb\nX\nd\ne\n", 3), "touched")
        self.assertEqual(m.classify(old, None, 3), "gone")
        self.assertEqual((m.classify(None, old, 3), m.classify(old, old, None)), ("unknown", "unknown"))
        self.assertEqual(m.why_full({"base": "1"}, {"base": "2"}), "base")
        self.assertEqual(m.why_full({"base": "1", "coverage": {"complete": False}}, {"base": "1"}), "incomplete")
        self.assertEqual(m.why_full({"base": "1", "coverage": {"complete": True}, "budget_exhausted": True}, {"base": "1"}),
                         "incomplete")
        self.assertEqual(m.why_full({"base": "1", "coverage": {"complete": True}}, {"base": "1"}), "other")

    def test_vanished_selects_full_rounds_only(self):
        m = self._mod()
        with tempfile.TemporaryDirectory() as h:
            for sub in ("projects/p", "reviews/p/a", "reviews/p/b", "reviews/p/c"):
                os.makedirs(os.path.join(h, sub))
            U.write_json(os.path.join(h, "projects", "p", "branches.json"), {"x": ["a", "b", "c"]})
            f = lambda i, t: {"id": i, "title": t, "file": "f.py", "line": 1}
            recs = {"a": {"status": "done", "findings": [f("1", "one"), f("2", "two"), f("3", "three"), f("4", "four")]},
                    "b": {"status": "done", "findings": [f("1x", "one")], "dropped": [f("2", "x")]},
                    "c": {"status": "done", "incremental": {"from": "b"}, "findings": []}}
            for k, r in recs.items():
                U.write_json(os.path.join(h, "reviews", "p", k, "review.json"), r)
            U.write_json(os.path.join(h, "reviews", "p", "b", "answers.json"), {"3": {"disposition": "fixed"}})
            # a->b (full): 1 kept by title, 2 refuted at b, 3 answered, 4 vanished; b->c is incremental: not counted
            self.assertEqual([x[3]["id"] for x in m.vanished(h)], ["4"])

    def test_split_reads_both_blobs_and_report_hides_home(self):
        import contextlib, io
        m = self._mod()
        a, b = {"sha": "a" * 40, "base": "1"}, {"sha": "b" * 40, "base": "2"}
        old, new = "x\ny\nz\n", "w\nx\ny\nz\n"
        blobs = {("a" * 40, "f.py"): old, ("b" * 40, "f.py"): new, ("a" * 40, "g.py"): old, ("b" * 40, "g.py"): None,
                 ("a" * 40, "h.py"): m.MISSING, ("b" * 40, "h.py"): new}
        home = os.path.expanduser("~")
        rows = [("p__q", a, b, {"file": "f.py", "line": 2, "title": "t", "severity": "low"}),
                ("p__q", a, b, {"file": "g.py", "line": 2, "title": "No test for g"}),
                ("p__q", a, b, {"file": "h.py", "line": 2, "title": "t"}),
                ("JROtto5__x", a, b, {"file": home + "/d/PR_DRAFT.md", "line": 1, "title": "t"})]
        out = m.split(rows, read=lambda proj, sha, path: blobs.get((sha, path)))
        self.assertEqual([(r["code"], r["absence"], r["why"]) for r in out],
                         [("untouched", False, "base"), ("gone", True, "base"), ("unknown", False, "base"),
                          ("unknown", False, "base")])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            m.report(out, verbose=True)
        self.assertIn("untouched 1/1 = 100%", buf.getvalue())
        self.assertNotIn(home + "/", buf.getvalue())
        self.assertIn("~/d/PR_DRAFT.md:1", buf.getvalue())

    def test_shipped_rule_and_blob_from_a_clone(self):
        m = self._mod()
        old = "a\nb\nc\nd\ne\nf\ng"
        twice = old + "\n" + old
        self.assertEqual(m.classify(old, twice, 4), "untouched")              # registered: any match
        self.assertEqual(m.classify(old, twice, 4, shipped=True), "touched")  # shipped: twice is ambiguous
        self.assertEqual(m.classify(old, "z\n" + old, 4, shipped=True), "untouched")
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            g = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, env=env).stdout.decode().strip()
            g("init", "-q"); open(os.path.join(d, "f.py"), "w").write("a\n"); g("add", "f.py"); g("commit", "-qm", "c")
            sha = g("rev-parse", "HEAD")
            m.CLONES["p__q"] = d
            m._cache.clear()
            self.assertEqual(m.blob("p__q", sha, "f.py"), "a\n")
            self.assertIsNone(m.blob("p__q", sha, "gone.py"))                       # the commit is there, the file isn't


class TestHaikuVerifyReplay(unittest.TestCase):
    """eval/replays/haiku_verify_replay.py: Haiku's first-tier verdict read as the only tier follows run_review's
    last-tier rule (a low-confidence or salvaged "no" is kept, as disputed or unverified), and a candidate whose
    "[sev] title" fits two items is flagged ambiguous (self-review of 8d7801b)."""
    def _m(self):
        import importlib.util, sys as _sys
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        _sys.path.insert(0, d)
        try:
            spec = importlib.util.spec_from_file_location("rb_hk", os.path.join(d, "haiku_verify_replay.py"))
            m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        finally:
            _sys.path.remove(d)
        return m

    def test_last_tier_rule(self):
        m = self._m()
        f = lambda **v: {"title": "t", "verification": {"tiers": [v]}}
        rev = {"findings": [f(keep=False, confidence="high"), f(keep=False, confidence="medium"),
                            f(keep=False, confidence="low"), f(keep=False, confidence="high", salvaged=True),
                            f(keep=True, confidence="high"), {"title": "scanner", "verification": {}}]}
        self.assertEqual([rev["findings"].index(x) for x in m.haiku_drops(rev)], [0, 1])

    def test_ambiguous_title(self):
        m = self._m()
        a, b = {"severity": "low", "title": "Same"}, {"severity": "low", "title": "Same"}
        self.assertTrue(m.ambiguous("[low] Same: x", [a, b]))
        self.assertFalse(m.ambiguous("[low] Same longer: x", [a, {"severity": "low", "title": "Same longer"}]))  # longest wins
        self.assertFalse(m.ambiguous("[low] Same: x", [a, {"severity": "medium", "title": "Same"}]))

    def test_ties_dropped(self):
        m = self._m()
        kept, dropped = {"severity": "low", "title": "Same"}, {"severity": "low", "title": "Same"}
        other = {"severity": "low", "title": "Other"}
        self.assertTrue(m.ties_dropped("[low] Same: x", [kept, dropped], [dropped]))
        self.assertFalse(m.ties_dropped("[low] Same: x", [kept, dropped], [other]))      # tie, nothing of it dropped
        self.assertFalse(m.ties_dropped("[low] Other: x", [kept, other], [other]))        # dropped, but no tie


class TestPassReads(unittest.TestCase):
    """eval/replays/pass_reads.py: a traced shell command is split into segments outside quotes, only read-only
    segments are re-run, and each one's output is put in a class (rediff/changed/other/search)."""
    def _m(self):
        import importlib.util
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "replays")
        spec = importlib.util.spec_from_file_location("rb_pr", os.path.join(d, "pass_reads.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_split_segments(self):
        m = self._m()
        self.assertEqual(m.split_segments("cd a && cat -n x; grep -n \"a;b\" y | head"),
                         ["cd a", "cat -n x", 'grep -n "a;b" y | head'])
        self.assertEqual(m.split_segments("sed -n 1,2p f\nls"), ["sed -n 1,2p f", "ls"])

    def test_safe_segment(self):
        m = self._m()
        ok = lambda s: m.safe_segment(s)[0]
        self.assertTrue(ok("cat -n src/a.rs src/b.rs"))
        self.assertTrue(ok("grep -rn foo src 2>/dev/null | head -20"))
        self.assertTrue(ok("git diff d541a92be2f2 fbdecd6bd0b3 -- Cargo.toml"))
        self.assertTrue(ok("git -C . ls-files PR_DRAFT.md"))
        self.assertTrue(ok("sed -n 98,142p README.md"))
        self.assertTrue(ok("find src -name '*.ts' -type f"))
        self.assertTrue(ok("grep -rn foo src 2>&1 | sort | uniq -c"))
        self.assertTrue(ok("grep -rn foo src | sort -t: -k2,2n -u"))
        for bad in ("git diff -- a.rs", "git checkout x", "sed -i s/a/b/ f", "find . -delete", "find / -name x",
                    "cat ../x", "cat x > y", "echo $(id)", "node a.js", "curl -s http://x", "cat /etc/passwd",
                    # self-review review195: forms that write or run despite a read-only command name
                    "sed -n '1e id' f", "sed 'w out' f", "sed -n 1p -i f", "sort -o x f", "git diff HEAD --output=x",
                    "git log HEAD --output=x", "git grep -Oid x", "git grep --open-files-in-pager=id x",
                    "git diff --ext-diff HEAD", "git diff --textconv HEAD", "git -c core.pager=id show HEAD",
                    "find . -fprintf x %p", "find . -fls x", "cat a.rs & touch pwn", "cat a.rs &node x.js",
                    "uniq src/a.rs pwn", "cat a.rs | uniq - pwn", "sort -fo pwn f", "sort --out=pwn f",
                    "sort --comp=prog f", "sort f", "sort", "uniq -c"):
            self.assertFalse(ok(bad), bad)

    def test_classify(self):
        m = self._m()
        c = lambda s, inline=True: m.classify(m.safe_segment(s)[1], {"src/a.rs"}, inline)
        self.assertEqual(c("git diff abc1234 def5678 -- src/a.rs"), "rediff")
        self.assertEqual(c("git diff abc1234 def5678 -- src/a.rs", False), "diff")
        self.assertEqual(c("git diff --stat abc1234 def5678"), "other")
        self.assertEqual(c("git show abc1234"), "rediff")
        self.assertEqual(c("git log -p abc1234..HEAD"), "rediff")
        self.assertEqual(c("git show --stat HEAD"), "other")
        self.assertEqual(c("git show abc1234:src/b.rs"), "other")
        for quiet in ("git diff --name-only abc1234 HEAD", "git show -s abc1234", "git show --no-patch HEAD",
                      "git diff --numstat abc1234 HEAD", "git diff --stat=120 abc1234 HEAD", "git diff --raw abc1234 HEAD",
                      "git diff --stat-width=80 abc1234 HEAD", "git diff --dirstat=files abc1234 HEAD",
                      "git diff --shortstat abc1234 HEAD", "git diff --name-status abc1234 HEAD",
                      "git diff --summary abc1234 HEAD", "git diff --compact-summary abc1234 HEAD",
                      "git diff --check abc1234 HEAD", "git diff --quiet abc1234 HEAD", "git diff --exit-code abc1234 HEAD",
                      "git diff --dirstat-by-file abc1234 HEAD", "git diff --cumulative abc1234 HEAD"):
            self.assertEqual(c(quiet), "other", quiet)
        self.assertEqual(c("git diff --stat --patch abc1234 HEAD"), "rediff")
        self.assertEqual(c("git log -p --stat abc1234..HEAD"), "rediff")
        self.assertEqual(c("git diff --stat -p abc1234 HEAD"), "rediff")
        self.assertEqual(c("git diff --name-only --patch abc1234 HEAD"), "rediff")
        self.assertEqual(c("cat -n src/a.rs"), "changed")
        self.assertEqual(c("sed -n 1,9p src/b.rs"), "other")
        self.assertEqual(c("grep -rn foo src"), "search")
        self.assertEqual(c("grep -n foo src/a.rs"), "changed")
        self.assertEqual(c("ls src"), "search")

    def test_measure_call_never_runs_hostile_input(self):
        """measure_call on a real temp tree: a Read window and a Glob are sized, `cd x && cat y` follows the cd, and a
        hostile Glob or Bash string is counted as unmeasured or expanded in Python, never run (review195)."""
        import tempfile
        m = self._m()
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "src"))
            with open(os.path.join(root, "src", "a.rs"), "w") as fh:
                fh.write("one\ntwo\nthree\n")
            env = {"PATH": "/usr/bin:/bin", "HOME": root}
            mc = lambda c: m.measure_call(c, root, env, {"src/a.rs"}, True)
            self.assertEqual(mc({"tool": "Read", "arg": "src/a.rs", "lines": "2+1"}), [("changed", len("2\ttwo") + 1)])
            self.assertEqual(mc({"tool": "Read", "arg": "../etc/passwd"}), [("unmeasured", None)])
            self.assertEqual(mc({"tool": "Glob", "arg": "**/*.rs"}), [("search", len("src/a.rs") + 1)])
            self.assertEqual(mc({"tool": "Bash", "arg": "cd src && cat a.rs"}), [("changed", len("one\ntwo\nthree\n"))])
            for hostile in ({"tool": "Glob", "arg": "*.rs; touch pwn1"}, {"tool": "Glob", "arg": "$(touch pwn2)"},
                            {"tool": "Bash", "arg": "sed -n '1e touch pwn3' src/a.rs"},
                            {"tool": "Bash", "arg": "cat src/a.rs; sort -o pwn4 src/a.rs"},
                            {"tool": "Bash", "arg": "cat src/a.rs & touch pwn5"}):
                mc(hostile)
            self.assertEqual(sorted(os.listdir(root)), ["src"])
            self.assertEqual(os.listdir(os.path.join(root, "src")), ["a.rs"])

    def test_reruns_close_stdin(self):
        """A re-run reader with no file (`wc`, `cat -`, a Grep) must not read the replay's own stdin (review199)."""
        import tempfile
        from unittest import mock
        m = self._m()
        seen = []
        real = m.subprocess.run
        def spy(*a, **kw):
            seen.append(kw.get("stdin"))
            return real(*a, **kw)
        with tempfile.TemporaryDirectory() as root, mock.patch.object(m.subprocess, "run", spy):
            m.measure_call({"tool": "Bash", "arg": "wc"}, root, {"PATH": "/usr/bin:/bin"}, set(), True)
            m.measure_call({"tool": "Grep", "arg": "x"}, root, {"PATH": "/usr/bin:/bin"}, set(), True)
        self.assertEqual(seen, [m.subprocess.DEVNULL] * 2)

    def test_read_chars(self):
        m = self._m()
        self.assertEqual(m.read_chars("ab\ncd"), len("1\tab") + 1 + len("2\tcd") + 1)
        self.assertEqual(m.read_chars("a\nb\nc", "2+1"), len("2\tb") + 1)


class TestReleaseNote(unittest.TestCase):
    """CRUCIBLE_RELEASE_NOTE=1 points a claim about what a release ships at the repo's release path (cr-w47's FP shape)."""
    CLAIM = {"severity": "high", "file": "package.json", "line": 3, "title": "Version bump leaves dist/ stale",
             "wrong_if": "a publish from this commit ships the new code", "problem": "p"}

    def repo(self, workflows=None, scripts=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name, text in (workflows or {}).items():
            os.makedirs(os.path.join(d, ".github/workflows"), exist_ok=True)
            with open(os.path.join(d, ".github/workflows", name), "w") as fh:
                fh.write(text)
        if scripts is not None:
            with open(os.path.join(d, "package.json"), "w") as fh:
                json.dump({"name": "x", "scripts": scripts}, fh)
        return d

    def test_off_by_default(self):
        d = self.repo({"publish.yml": "run: npm publish"})
        with _mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRUCIBLE_RELEASE_NOTE", None)
            self.assertEqual(V.release_note(self.CLAIM, d), "")

    def test_fires_on_cue_with_release_files(self):
        d = self.repo({"ci.yml": "run: npm test", "publish.yml": "on: push\n  run: npm run build && npm publish",
                       "notes.md": "publish"}, scripts={"prepublishOnly": "npm run build", "test": "x"})
        with _mock.patch.dict(os.environ, {"CRUCIBLE_RELEASE_NOTE": "1"}):
            note = V.release_note(self.CLAIM, d)
            self.assertIn("(package.json, .github/workflows/publish.yml)", note)
            self.assertNotIn("ci.yml", note)                       # a workflow that doesn't publish isn't named
            self.assertNotIn("notes.md", note)                     # nor a non-YAML file
            # no cue in the claim, or no release file in the repo: nothing
            plain = dict(self.CLAIM, title="Off-by-one in loop", wrong_if="the loop visits every item", problem="")
            self.assertEqual(V.release_note(plain, d), "")
            self.assertEqual(V.release_note(self.CLAIM, self.repo({"ci.yml": "run: npm test"}, scripts={"test": "x"})), "")
            # a package.json with no publish hook, or one that isn't JSON, adds nothing and doesn't raise
            bad = self.repo()
            with open(os.path.join(bad, "package.json"), "w") as fh:
                fh.write("{not json")
            self.assertEqual(V.release_files(bad), [])

    def test_cue(self):
        cue = lambda x: bool(V.RELEASE_CUE.search(x) and V.RELEASE_ARTIFACT_CUE.search(x))
        hit = ("npm publish ships the old bundle", "a publish leaves the stale dist output", "the wheel built for PyPI",
               "the release workflow uploads stale artifacts", "lib/dist/index.js is not rebuilt before publishing")
        miss = ("the user is redirected to a distant host", "release the lock", "the docs published for this API are stale",
                "TOML tab: pyproject needs the wheel env", "the bundle size grows", "published events are dropped")
        for x in hit:
            self.assertTrue(cue(x), x)
        for x in miss:
            self.assertFalse(cue(x), x)

    def test_cr_w47_claim(self):
        """The claim this was built for, as eval/NOTES 2026-12-05 quotes it (cr-w47, flatten-js #244)."""
        f = {"title": "Hand version bump to 1.6.10 leaves dist/ stale",
             "wrong_if": "the bundles at this commit already contain the fix",
             "problem": "the hand bump to 1.6.10 leaves dist/ stale, so a publish from this commit would ship the old code"}
        d = self.repo({"publish.yml": "on:\n  push:\n    tags: ['v*']\njobs:\n  p:\n    steps:\n"
                                      "      - run: npm run -s build\n      - run: npm publish"})
        with _mock.patch.dict(os.environ, {"CRUCIBLE_RELEASE_NOTE": "1"}):
            self.assertIn(".github/workflows/publish.yml", V.release_note(f, d))

    def test_other_ci_and_cap(self):
        d = self.repo({f"w{i}.yml": "- name: publish test results" for i in range(7)},
                      scripts={"prepack": "npm run build"})
        for rel, text in ((".gitlab/release.yml", "release:\n  script: twine upload"),
                          (".circleci/config.yml", "run: cargo publish"), (".circleci/notes.json", "publish"),
                          (".gitlab-ci.yml", "deploy:\n  script: npm publish")):
            os.makedirs(os.path.dirname(os.path.join(d, rel)) or d, exist_ok=True)
            with open(os.path.join(d, rel), "w") as fh:
                fh.write(text)
        got = V.release_files(d)
        self.assertEqual(len(got), V.MAX_RELEASE_FILES)
        self.assertEqual(got[0], "package.json")                   # kept ahead of the cap
        self.assertEqual(got[1:], [f".github/workflows/w{i}.yml" for i in range(5)])
        os.remove(os.path.join(d, "package.json"))
        for i in range(7):
            os.remove(os.path.join(d, ".github/workflows", f"w{i}.yml"))
        self.assertEqual(V.release_files(d), [".gitlab/release.yml", ".circleci/config.yml", ".gitlab-ci.yml"])
        with open(os.path.join(d, "package.json"), "w") as fh:                       # scripts not a dict: ignored
            json.dump({"scripts": ["prepack"]}, fh)
        self.assertNotIn("package.json", V.release_files(d))

    def test_prompts(self):
        d = self.repo({"release.yml": "- run: npx goreleaser"})
        with _mock.patch.dict(os.environ, {"CRUCIBLE_RELEASE_NOTE": "1"}):
            note = V.release_note(self.CLAIM, d)
            self.assertTrue(note)
            plain = V.verify_prompt(self.CLAIM, "code")
            self.assertEqual(V.verify_prompt(self.CLAIM, "code", release=""), plain)   # "" is byte-identical
            with_note = V.verify_prompt(self.CLAIM, "code", release=note)
            self.assertEqual(with_note.replace(note, ""), plain)
            both = V.verify_prompt(dict(self.CLAIM, also_at=["b.json:1"]), "code", release=note)
            self.assertIn("only the sites where it holds. " + note, both)
            self.assertIn(note, V.batch_verify_prompt([(self.CLAIM, "code")], repo=d))
            self.assertNotIn(note, V.batch_verify_prompt([(self.CLAIM, "code")]))
            self.assertEqual(V.batch_verify_prompt([(dict(self.CLAIM, title="t", wrong_if="w"), "code")], repo=d),
                             V.batch_verify_prompt([(dict(self.CLAIM, title="t", wrong_if="w"), "code")]))

    def test_tiered_passes_repo(self):
        d = self.repo({"publish.yml": "npm publish"})
        seen = []

        def fake(prompt, model, schema, *a, **kw):
            seen.append(prompt)
            return {"keep": False, "severity": "high", "method": "read", "actions": "", "evidence": "e",
                    "confidence": "high"}, 0.0
        with _mock.patch.object(V, "claude", fake), \
                _mock.patch.dict(os.environ, {"CRUCIBLE_CACHE_VERIFY": "0", "CRUCIBLE_RELEASE_NOTE": "1"}):
            V.verify_tiered(self.CLAIM, "code", d, U.Budget(None), ["m"])
        self.assertIn(".github/workflows/publish.yml", seen[0])


class TestKnobs(unittest.TestCase):
    """crucible/knobs.py: a review stops before any model work on a setting value its parser gives no meaning to, so an
    eval arm can't run the default under the arm's name (the peer reviewer 12-06 §3, "a bad value fails closed")."""
    _f = staticmethod(TestSecondSeat._f)

    def test_table_matches_the_names_the_code_reads(self):
        from crucible import knobs
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "crucible")
        read = set()
        for fn in os.listdir(src):
            if fn.endswith(".py") and fn != "knobs.py":
                with open(os.path.join(src, fn), encoding="utf-8") as fh:
                    read |= set(re.findall(r"\bCRUCIBLE_[A-Z0-9_]+", fh.read()))
        self.assertEqual(read, set(knobs.KNOBS) | knobs.PLAIN)    # a new knob goes in the table; a removed one leaves it

    def test_values_that_used_to_run_the_default_are_refused(self):
        from crucible import knobs
        for name, value in (("CRUCIBLE_MENTIONS", "true"),          # parsed `== "1"`: was off (or ran with a blank model)
                            ("CRUCIBLE_MENTIONS", "1 "),            # raw compare: was off
                            ("CRUCIBLE_RECALL_FIRST", "on"),        # parsed `in ("1","true","yes")`: was off
                            ("CRUCIBLE_FIRST_PASS", "singel"),      # was chunked
                            ("CRUCIBLE_SEATS", "opus,sonnet"),      # the research notes' spelling: was 1 seat
                            ("CRUCIBLE_SEATS", "2.0"), ("CRUCIBLE_PASS_JOBS", "two"),
                            ("CRUCIBLE_SMALL_TIER", "true"),        # was off
                            ("CRUCIBLE_REVIEW_EFFORT", "mediun"), ("CRUCIBLE_NITS_DROP", "all"),
                            ("CRUCIBLE_NITS_MIN_CONFIDENCE", "low"), ("CRUCIBLE_SEAT2_ORDER", "backwards"),
                            ("CRUCIBLE_BUG_SWEEP", "maybe"), ("CRUCIBLE_SEAT2_SHARE", "a third"),
                            ("CRUCIBLE_NITS_MAX_USD", "$1"), ("CRUCIBLE_BUG_SWEEP_USD", "nan"),
                            ("CRUCIBLE_AI_ATTRIBUTION", "expectd"), ("CRUCIBLE_PASS_USD_EST", "inf"),
                            ("CRUCIBLE_NITS_SWEEP_USD", "nan"), ("CRUCIBLE_SEAT2_SHARE", "nan"),
                            ("CRUCIBLE_NITS_MAX_USD", "inf"),       # unbudgeted: `--max-budget-usd inf`, refused by the CLI
                            ("CRUCIBLE_BUG_SWEEP_USD", "Infinity"),
                            ("CRUCIBLE_NITS_VERIFY_MODEL", ""),     # get(..., default): "" went to the CLI as the model
                            ("CRUCIBLE_ROUTE_DOCS_MODEL", " "),
                            ("CRUCIBLE_REVIEW_MODEL", " "), ("CRUCIBLE_VERIFY_MODEL", "\t"),   # `get() or default`: " " is
                            ("CRUCIBLE_SEAT2_MODEL", " "), ("CRUCIBLE_VERIFY_CHEAP", "  ")):    # truthy, a blank model
            self.assertIsNotNone(knobs.problem(name, value), (name, value))

    def test_every_value_our_runs_set_is_accepted(self):
        from crucible import knobs
        for name, value in (("CRUCIBLE_SEATS", "2"), ("CRUCIBLE_SEATS", "1"), ("CRUCIBLE_RECALL_FIRST", "1"),
                            ("CRUCIBLE_MENTIONS", "1"), ("CRUCIBLE_FIRST_PASS", "single"), ("CRUCIBLE_FIRST_PASS", ""),
                            ("CRUCIBLE_REVIEW_EFFORT", "medium"), ("CRUCIBLE_REVIEW_EFFORT", "High "),
                            ("CRUCIBLE_VERIFY_MODEL", "claude-haiku-5-5"), ("CRUCIBLE_NITS_VERIFY_MODEL", "claude-haiku-5-5"),
                            ("CRUCIBLE_REVIEW_MODEL", "claude-fable-5-2"), ("CRUCIBLE_VERIFY_MODEL", "strong"),
                            ("CRUCIBLE_SEAT2_MODEL", "opus[1m]"), ("CRUCIBLE_VERIFY_MODEL", ""),
                            ("CRUCIBLE_VERIFY_CHEAP", "none"), ("CRUCIBLE_FABLE_FALLBACK", "off"),
                            ("CRUCIBLE_FABLE_FALLBACK", ""), ("CRUCIBLE_NITS_SWEEP", "0"), ("CRUCIBLE_BUG_SWEEP", "1"),
                            ("CRUCIBLE_BUG_SWEEP", "auto"), ("CRUCIBLE_VERIFY_BATCH", "1"), ("CRUCIBLE_TOOL_TRACE", "0"),
                            ("CRUCIBLE_CATALOG_DIGEST", "0"), ("CRUCIBLE_NITS_DROP", "any"), ("CRUCIBLE_ROUTE", "false"),
                            ("CRUCIBLE_NITS_MIN_CONFIDENCE", "medium"), ("CRUCIBLE_SEAT2_ORDER", "same"),
                            ("CRUCIBLE_SEAT2_SHARE", "0.2"), ("CRUCIBLE_PRIOR_OPEN", "0"), ("CRUCIBLE_NO_EXEC", "1"),
                            ("CRUCIBLE_NO_TOOLS_CACHE", "1"), ("CRUCIBLE_NO_FIELD_READS", "1"), ("CRUCIBLE_RELEASE_NOTE", "1"),
                            ("CRUCIBLE_SMALL_TIER", " 0"), ("CRUCIBLE_CACHE_VERIFY", "0"), ("CRUCIBLE_NITS_MAX_USD", ""),
                            ("CRUCIBLE_PASS_USD_EST", "0.4"), ("CRUCIBLE_AI_ATTRIBUTION", "expected"), ("CRUCIBLE_NITS", "yes"),
                            # numbers the parsers clamp keep their meaning: 0 seats is one, -1 USD is 0, 1.5 is a share of 1
                            ("CRUCIBLE_SEATS", "0"), ("CRUCIBLE_PASS_JOBS", "-2"), ("CRUCIBLE_NITS_MAX_USD", "-1"),
                            ("CRUCIBLE_SEAT2_SHARE", "1.5"), ("CRUCIBLE_PASS_USD_EST", "-0.5"),
                            ("CRUCIBLE_FABLE_FALLBACK", " "), ("CRUCIBLE_DROP_AUDIT_MODEL", "  ")):   # stripped: off/default
            self.assertIsNone(knobs.problem(name, value), (name, value))

    def test_an_accepted_on_off_value_parses_as_before(self):
        """The sets only refuse: for the parsers that read on/off, an accepted value means what it meant."""
        from unittest import mock
        from crucible import knobs, util as _u
        for name, fn, meant in (("CRUCIBLE_FABLE_FALLBACK", _u.fable_fallback, None),   # blank: off / the default
                                ("CRUCIBLE_DROP_AUDIT_MODEL", lambda: V.audit_model("r", "v"), "r")):
            self.assertIsNone(knobs.problem(name, "  "))
            with mock.patch.dict(os.environ, {name: "  "}):
                self.assertEqual(fn(), meant)
        probes = ("", "0", "1", "true", "yes", "no", "false", "off", "on", " 1", "1 ", "TRUE")
        from crucible import knobs
        cases = (("CRUCIBLE_RECALL_FIRST", V.recall_first, lambda v: v.strip().lower() in ("1", "true", "yes")),
                 ("CRUCIBLE_VERIFY_BATCH", V.verify_batch_on, lambda v: v.strip().lower() in ("1", "true", "yes")),
                 ("CRUCIBLE_NITS", V.nits_enabled, lambda v: v.strip().lower() in ("1", "true", "yes")),
                 ("CRUCIBLE_PRIOR_OPEN", V.prior_open_on, lambda v: v != "0"),
                 ("CRUCIBLE_SMALL_TIER", V.small_tier_enabled, lambda v: v.strip() == "1"))
        for name, fn, meant in cases:
            for p in probes:
                if knobs.problem(name, p) is None:
                    with mock.patch.dict(os.environ, {name: p}):
                        self.assertEqual(bool(fn()), meant(p), (name, p))
        self.assertIsNotNone(knobs.problem("CRUCIBLE_RECALL_FIRST", "on"))   # the one a reader would take as on
        for name, fn, want in (("CRUCIBLE_SEATS", V.seats, {"0": 1, "-1": 1, "3": 2, " 2": 2}),
                               ("CRUCIBLE_PASS_JOBS", V.pass_jobs, {"0": 1, "-2": 1, "5": 5}),
                               ("CRUCIBLE_SEAT2_SHARE", V.seat2_share, {"1.5": 1.0, "-0.1": 0.0, "0.2": 0.2, "inf": 1.0}),
                               ("CRUCIBLE_NITS_MAX_USD", V.nits_cap_usd, {"-1": 0.0, "0.4": 0.4}),
                               ("CRUCIBLE_NITS_SWEEP_USD", V.sweep_cap_usd, {"-1": 0.0, "0.3": 0.3}),
                               ("CRUCIBLE_BUG_SWEEP_USD", V.bug_sweep_cap_usd, {"-1": 0.0, "0.2": 0.2}),
                               ("CRUCIBLE_PASS_USD_EST", lambda: V.pass_rate_usd("claude-opus-5-5")[0],
                                {"-0.5": 0.0, " 0.25 ": 0.25})):
            for p, meant in want.items():         # an accepted number is clamped as before, never the fallback's guess
                self.assertIsNone(knobs.problem(name, p), (name, p))
                with mock.patch.dict(os.environ, {name: p}):
                    self.assertEqual(fn(), meant, (name, p))

    def test_check_lists_bad_values_and_warns_on_unknown_names(self):
        from crucible import knobs
        bad, unknown = knobs.check({"CRUCIBLE_MENTIONS": "true", "CRUCIBLE_SEATS": "2", "CRUCIBLE_HOME": "/x",
                                    "CRUCIBLE_URL": "https://crucible.example", "PATH": "/bin"})
        self.assertEqual(len(bad), 1)
        self.assertIn("CRUCIBLE_MENTIONS='true'", bad[0])
        self.assertEqual(unknown, ["CRUCIBLE_URL is not a setting crucible reads (ignored)"])
        self.assertEqual(knobs.check({}), ([], []))

    def test_a_review_stops_before_any_model_call(self):
        calls = []
        orig = TestSecondSeat._run

        def run(env):
            try:
                return orig(self, env=env, budget=5.0, on_call=lambda *a: calls.append(a))
            except U.Failed as e:
                return e
        e = run({"CRUCIBLE_FIRST_PASS": "singel", "CRUCIBLE_MENTIONS": "true"})
        self.assertIsInstance(e, U.Failed)
        self.assertIn("CRUCIBLE_FIRST_PASS='singel'", str(e))
        self.assertIn("CRUCIBLE_MENTIONS='true'", str(e))
        self.assertEqual(calls, [])
        r, _ = run({"CRUCIBLE_REVIEW_EFFORT": "medium", "CRUCIBLE_SOMETHING": "1"})   # an unknown name is only a note
        self.assertEqual(r["status"], "done")
        self.assertTrue(calls)

    def test_doctor_names_them(self):
        from crucible import doctor
        rows = doctor.check(run=lambda *a, **k: (127, ""), which=lambda p: None, home=tempfile.mkdtemp(),
                            env={"CRUCIBLE_SEATS": "opus,sonnet", "CRUCIBLE_URL": "x"})
        got = [(s, d) for s, w, d in rows if w == "setting"]
        self.assertEqual([s for s, _ in got], ["fail", "warn"])
        self.assertIn("CRUCIBLE_SEATS='opus,sonnet'", got[0][1])
        self.assertFalse([w for s, w, d in doctor.check(run=lambda *a, **k: (127, ""), which=lambda p: None,
                                                        home=tempfile.mkdtemp(), env={}) if w == "setting"])


class TestEffortProbeStub(unittest.TestCase):
    """bench/reviewbench/effort_probe/stub.py: the stand-in API the probe points a CLI at. It must print exactly what
    the request asked the model for (effort, thinking, max_tokens) and never answer 2xx, so no probe can turn into a run."""

    def setUp(self):
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bench", "reviewbench",
                         "effort_probe", "stub.py")
        spec = importlib.util.spec_from_file_location("effort_probe_stub", p)
        self.m = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.m)

    def test_record_keeps_the_effort_fields_and_drops_the_rest(self):
        body = {"model": "claude-fable-5-2", "max_tokens": 32000, "output_config": {"effort": "medium"},
                "thinking": {"type": "adaptive"}, "messages": [{"role": "user", "content": "secret prompt"}]}
        line = self.m.record("/v1/messages?beta=true", json.dumps(body).encode())
        self.assertTrue(line.startswith("REQ "))
        rec = json.loads(line[4:])
        self.assertEqual(rec, {"model": "claude-fable-5-2", "max_tokens": 32000, "output_config": {"effort": "medium"},
                               "thinking": {"type": "adaptive"}, "path": "/v1/messages?beta=true"})
        # a request without effort says so by the field's absence, and a body that isn't a JSON object is only a path
        self.assertNotIn("output_config", json.loads(self.m.record("/x", b'{"model": "m"}')[4:]))
        self.assertEqual(json.loads(self.m.record("/x", b"not json")[4:]), {"path": "/x"})
        self.assertEqual(json.loads(self.m.record("/x", b"[1, 2]")[4:]), {"path": "/x"})

    def test_server_logs_the_request_and_refuses_it(self):
        import io, threading, urllib.error, urllib.request
        from http.server import HTTPServer
        srv = HTTPServer(("127.0.0.1", 0), self.m.Handler)
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        out = io.StringIO()
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/v1/messages",
                                     data=json.dumps({"model": "m", "output_config": {"effort": "low"}}).encode(),
                                     headers={"content-type": "application/json"})
        with _mock.patch("sys.stdout", out), self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 400)
        self.assertIn("error", json.loads(cm.exception.read()))
        self.assertEqual(json.loads(out.getvalue().strip()[4:]),
                         {"model": "m", "output_config": {"effort": "low"}, "path": "/v1/messages"})



class TestCostProbeStub(unittest.TestCase):
    """bench/reviewbench/cost_probe/stub.py: the stand-in API cost_probe points a CLI at. The model under test gets the
    probe's usage, every other model zero (so the CLI's side calls add $0), on the streamed and the plain path alike."""

    def setUp(self):
        import importlib.util, threading
        from http.server import HTTPServer
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bench", "reviewbench",
                         "cost_probe", "stub.py")
        spec = importlib.util.spec_from_file_location("cost_probe_stub", p)
        self.m = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.m)
        self.m.USAGE.update(input_tokens=1, output_tokens=2, cache_creation_input_tokens=3, cache_read_input_tokens=4)
        srv = HTTPServer(("127.0.0.1", 0), self.m.Handler)
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(self, path, body):
        import io, urllib.request
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers={"content-type": "application/json"})
        with _mock.patch("sys.stdout", io.StringIO()), urllib.request.urlopen(req, timeout=10) as r:
            return r.headers.get("content-type"), r.read().decode()

    def test_target_model_gets_the_usage_and_others_get_zero(self):
        want = {"input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 3, "cache_read_input_tokens": 4}
        with _mock.patch.dict(os.environ, {"TARGET": "claude-fable-5-2"}):
            ctype, out = self.post("/v1/messages", {"model": "claude-fable-5-2"})
            self.assertEqual((ctype, json.loads(out)["usage"]), ("application/json", want))
            _, out = self.post("/v1/messages", {"model": "claude-haiku-5-5"})
            self.assertEqual(set(json.loads(out)["usage"].values()), {0})
            ctype, out = self.post("/v1/messages?beta=true", {"model": "claude-fable-5-2", "stream": True})
            self.assertEqual(ctype, "text/event-stream")
            events = [json.loads(l[6:]) for l in out.splitlines() if l.startswith("data: ")]
            self.assertEqual([e["type"] for e in events][0], "message_start")
            start, delta = events[0]["message"]["usage"], next(e for e in events if e["type"] == "message_delta")["usage"]
            # the CLI takes input and cache fields from message_start and output from message_delta
            self.assertEqual({**start, "output_tokens": delta["output_tokens"]}, want)
            self.assertEqual(start["output_tokens"], 0)
            self.assertEqual(json.loads(self.post("/v1/messages/count_tokens", {"model": "x"})[1]), {"input_tokens": 1})


if __name__ == "__main__":
    unittest.main()
