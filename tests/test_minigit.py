"""Tests for MiniGit. Run with:  python -m unittest discover -s tests -v"""

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from minigit import MiniGitError, Repository  # noqa: E402


class MiniGitTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = Repository.init(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class TestInitAndAdd(MiniGitTestCase):
    def test_init_creates_layout(self):
        self.assertTrue((self.root / ".minigit" / "objects").is_dir())
        self.assertEqual(
            (self.root / ".minigit" / "HEAD").read_text().strip(),
            "ref: refs/heads/main",
        )
        self.assertIsNone(self.repo.head_hash())

    def test_reinit_is_rejected(self):
        with self.assertRaises(MiniGitError):
            Repository.init(self.root)

    def test_add_hashes_content_with_sha1_header(self):
        self.write("hello.txt", "hello world\n")
        self.repo.add(["hello.txt"])
        index = self.repo._read_index()
        expected = hashlib.sha1(b"blob 12\0hello world\n").hexdigest()
        self.assertEqual(index["hello.txt"], expected)
        obj_type, payload = self.repo.read_object(expected)
        self.assertEqual((obj_type, payload), ("blob", b"hello world\n"))

    def test_identical_content_is_stored_once(self):
        self.write("a.txt", "same\n")
        self.write("b.txt", "same\n")
        self.repo.add(["a.txt", "b.txt"])
        index = self.repo._read_index()
        self.assertEqual(index["a.txt"], index["b.txt"])
        objects = list((self.root / ".minigit" / "objects").rglob("*"))
        self.assertEqual(len([p for p in objects if p.is_file()]), 1)

    def test_add_directory_recursively_and_missing_path_errors(self):
        self.write("src/main.py", "print(1)\n")
        self.write("src/util/helper.py", "x = 1\n")
        staged = self.repo.add(["src"])
        self.assertEqual(sorted(staged), ["src/main.py", "src/util/helper.py"])
        with self.assertRaises(MiniGitError):
            self.repo.add(["does-not-exist.txt"])


class TestCommitAndLog(MiniGitTestCase):
    def test_commit_log_parent_chain(self):
        self.write("a.txt", "one\n")
        self.repo.add(["a.txt"])
        first = self.repo.commit("first commit", author="Tester")
        self.write("a.txt", "two\n")
        self.repo.add(["a.txt"])
        second = self.repo.commit("second commit", author="Tester")

        self.assertEqual(second.parent, first.hash)
        self.assertEqual(self.repo.head_hash(), second.hash)
        history = self.repo.log()
        self.assertEqual([c.message for c in history],
                         ["second commit", "first commit"])
        self.assertEqual(history[0].author, "Tester")

    def test_nested_tree_round_trip(self):
        self.write("src/pkg/mod.py", "value = 42\n")
        self.write("README.md", "# demo\n")
        self.repo.add(["."])
        self.repo.commit("nested")
        entries = self.repo.head_tree_entries()
        self.assertEqual(sorted(entries), ["README.md", "src/pkg/mod.py"])

    def test_nothing_to_commit(self):
        with self.assertRaises(MiniGitError):
            self.repo.commit("empty")
        self.write("a.txt", "x\n")
        self.repo.add(["a.txt"])
        self.repo.commit("one")
        with self.assertRaises(MiniGitError):  # same tree as parent
            self.repo.commit("again")

    def test_resolve_head_and_prefix(self):
        self.write("a.txt", "x\n")
        self.repo.add(["a.txt"])
        commit = self.repo.commit("one")
        self.assertEqual(self.repo.resolve("HEAD"), commit.hash)
        self.assertEqual(self.repo.resolve(commit.hash[:7]), commit.hash)
        with self.assertRaises(MiniGitError):
            self.repo.resolve("deadbeef")


class TestStatusAndDiff(MiniGitTestCase):
    def setUp(self):
        super().setUp()
        self.write("tracked.txt", "line one\nline two\n")
        self.repo.add(["tracked.txt"])
        self.first = self.repo.commit("initial")

    def test_status_clean_then_all_categories(self):
        self.assertTrue(self.repo.status().is_clean())

        self.write("tracked.txt", "line one\nchanged\n")   # modified, unstaged
        self.write("new.txt", "brand new\n")               # untracked
        status = self.repo.status()
        self.assertEqual(status.modified, ["tracked.txt"])
        self.assertEqual(status.untracked, ["new.txt"])
        self.assertEqual(status.staged, [])

        self.repo.add(["tracked.txt"])                     # now staged
        status = self.repo.status()
        self.assertEqual(status.staged, ["tracked.txt"])
        self.assertEqual(status.modified, [])

    def test_status_deleted_and_staging_deletion(self):
        (self.root / "tracked.txt").unlink()
        self.assertEqual(self.repo.status().deleted, ["tracked.txt"])
        self.repo.add(["tracked.txt"])  # stage the deletion
        self.repo.commit("remove tracked")
        self.assertEqual(self.repo.head_tree_entries(), {})

    def test_diff_worktree_vs_head(self):
        self.write("tracked.txt", "line one\nline 2 edited\n")
        self.write("added.txt", "hello\n")
        diff = self.repo.diff_worktree()
        self.assertIn("-line two", diff)
        self.assertIn("+line 2 edited", diff)
        self.assertIn("+hello", diff)

    def test_diff_between_commits(self):
        self.write("tracked.txt", "line one\nline two\nline three\n")
        self.repo.add(["tracked.txt"])
        second = self.repo.commit("add line three")
        diff = self.repo.diff_commits(self.first.hash, second.hash)
        self.assertIn("+line three", diff)
        self.assertEqual(self.repo.diff_commits(second.hash, second.hash), "")


class TestCli(unittest.TestCase):
    def test_end_to_end_via_cli(self):
        project_root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            def run(*args):
                return subprocess.run(
                    [sys.executable, "-m", "minigit", *args],
                    cwd=tmp, capture_output=True, text=True,
                    env={"PYTHONPATH": str(project_root), "PATH": "/usr/bin:/bin"},
                )

            self.assertEqual(run("init").returncode, 0)
            Path(tmp, "notes.txt").write_text("v1\n")
            self.assertEqual(run("add", "notes.txt").returncode, 0)
            result = run("commit", "-m", "first")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("first", run("log").stdout)
            self.assertIn("clean", run("status").stdout)
            Path(tmp, "notes.txt").write_text("v2\n")
            self.assertIn("+v2", run("diff").stdout)


if __name__ == "__main__":
    unittest.main()
