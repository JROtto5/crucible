"""Guard: no tracked text file names the private tools this project was compared against.

Notes, changelogs and code comments credit outside reviewers generically ("the peer reviewer", "a partner team",
"the build host"). The names are built at runtime so this file does not match itself.
"""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORBIDDEN = [
    re.compile("bla" + "ze", re.IGNORECASE),                # substring, any case
    re.compile(r"\b" + "ar" + "mor" + r"\b", re.IGNORECASE),  # whole word, any case
]


def tracked_files():
    r = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True)
    if r.returncode != 0:
        return None
    return [p for p in r.stdout.decode("utf-8", "replace").split("\0") if p]


class NoInternalNamesTests(unittest.TestCase):
    def test_no_tracked_text_file_names_them(self):
        files = tracked_files()
        if files is None:
            self.skipTest("not a git checkout")
        hits = []
        for rel in files:
            path = os.path.join(ROOT, rel)
            if not os.path.isfile(path):
                continue
            with open(path, "rb") as fh:
                data = fh.read()
            if b"\0" in data:                                   # binary
                continue
            text = data.decode("utf-8", "replace")
            for n, line in enumerate(text.splitlines(), 1):
                if any(p.search(line) for p in FORBIDDEN):
                    hits.append(f"{rel}:{n}")
            if any(p.search(rel) for p in FORBIDDEN):
                hits.append(rel)
        self.assertEqual(hits, [], "internal names found; use generic wording (see this file's docstring)")

    def test_the_patterns_match_what_they_must(self):
        self.assertTrue(FORBIDDEN[0].search("x " + "BLA" + "ZE 2 y"))
        self.assertTrue(FORBIDDEN[1].search("lent by " + "AR" + "MOR,"))
        self.assertIsNone(FORBIDDEN[1].search("arm" + "ored"))


if __name__ == "__main__":
    unittest.main()
