"""Exact isolated edits and explicit Git integration on disposable repositories."""
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agentctl.common import UserError
from agentctl.proposal_patch import MAX_FILE, MAX_FRAGMENT, check_patch, make_patch, replay, validate_writable


def edit(path="code.py", old="a", new="b"):
    return {"path": path, "find": old, "replace": new}


class Replay(unittest.TestCase):
    def test_ordered_replay_returns_only_changed_files_without_mutating_inputs(self):
        files = {"keep.txt": "untouched", "code.py": "one\r\ntwo\r\n"}
        edits = [edit(old="one\ntwo", new="a\nb"), edit(old="a", new="first")]
        self.assertEqual(replay(files, list(files), edits), {"code.py": "first\r\nb\r\n"})
        self.assertEqual(files["code.py"], "one\r\ntwo\r\n")
        self.assertEqual(edits[0]["find"], "one\ntwo")

    def test_full_plan_replay_is_bounded_by_the_writable_files(self):
        files = {f"zone{i}.py": "v0" for i in range(12)}
        edits = [edit(name, f"v{i}", f"v{i+1}") for name in files for i in range(12)]
        self.assertEqual(replay(files, list(files), edits), dict.fromkeys(files, "v12"))
        extra = edit("zone0.py", "v12", "v13")
        with self.assertRaisesRegex(UserError, "144"):
            replay(files, list(files), edits + [extra])
        with self.assertRaisesRegex(UserError, "12"):
            replay(files, ["zone0.py"], edits[:12] + [extra])

    def test_ambiguous_invalid_or_ineffective_edits(self):
        files = {"code.py": "aaa b c", "other.py": "a"}
        for edits in (None, {}, [], [None], [dict(edit(), shell="extra")], [edit()] * 13,
                      [edit(old="")], [edit(old="aa")], [edit(old="b", new="b")],
                      [edit(old="missing")], [edit(old="b", new="x"), edit(old="x", new="b")],
                      [edit(path="other.py")], [edit(path="../outside")], [edit(path=["code.py"])],
                      [edit(old="b", new=None)], [edit(old="b", new="\x00")],
                      [edit(old="b", new="x" * (MAX_FRAGMENT + 1))]):
            with self.subTest(edits=str(edits)[:65]), self.assertRaises(UserError):
                replay(files, ["code.py"], edits)

    def test_unsafe_paths_and_text_at_preflight(self):
        for name in ("/tmp/abc", "../foo", "a//b", "a\\b", "source\n+++ b/path", ".git/config",
                     ".agentctl/agents.json", "conf/.env", "secrets/notes.txt", "AGENTS.md",
                     "src/agents.override.MD", "nested/claude.md", ".github/workflows/test.yml", "nul.py"):
            with self.subTest(name=name), self.assertRaises(UserError):
                validate_writable({name: "text"}, [name])
        for scope in (None, [], ["missing"], ["code.py", "CODE.py"], ["code.py", "code.py"]):
            with self.subTest(scope=scope), self.assertRaises(UserError):
                validate_writable({"code.py": "a", "CODE.py": "b"}, scope)
        for text in ("a\r\nb\n", "a\rb", "\x00", "\udcef", "\x1b", "\u202e", "api_key='fixture-only'",
                     "é" * (MAX_FILE // 2 + 1)):
            with self.subTest(text=text[:20]), self.assertRaises(UserError):
                validate_writable({"code.py": text}, ["code.py"])

    def test_insertions_checked_after_reconstruction(self):
        with self.assertRaisesRegex(UserError, "credentials"):
            replay({"code.py": "api_X='fixture-only'"}, ["code.py"], [edit(old="X", new="key")])
        with self.assertRaisesRegex(UserError, "limit"):
            replay({"code.py": "X" + "a" * (MAX_FILE - 1)}, ["code.py"], [edit(old="X", new="ZZ")])

    def test_a_reverted_file_cannot_hide_in_a_larger_proposal(self):
        files = {"code.py": "a", "second.py": "a"}
        with self.assertRaisesRegex(UserError, "Each edited file"):
            replay(files, list(files), [edit(), edit("second.py"), edit(old="b", new="a")])

    def test_patch_is_sorted_and_marks_missing_newlines(self):
        old = {"z.txt": "old\n", "a.txt": "one"}
        new = {"z.txt": "new", "a.txt": "two\n"}
        diff = make_patch(old, new)
        self.assertLess(diff.index(b"--- a/a.txt"), diff.index(b"--- a/z.txt"))
        self.assertEqual(diff.count(b"\\ No newline at end of file\n"), 2)
        self.assertEqual(diff, make_patch(old, dict(reversed(new.items()))))
        with patch("agentctl.proposal_patch.MAX_PATCH", 4), self.assertRaisesRegex(UserError, "limit"):
            make_patch(old, new)


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "fixture with spaces"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True,
                              check=True, timeout=15).stdout

    def test_real_git_preserves_bytes_and_index(self):
        old = {
            "src/a with spaces.py": "first\r\nsecond\r\nthird",
            "src/外.txt": "β\n",
            "src/insert.txt": "old",
            "empty.txt": "old\n",
        }
        new = {
            "src/a with spaces.py": "first\r\nchanged\r\nthird",
            "src/外.txt": "⚙",
            "src/insert.txt": "new\n",
            "empty.txt": "",
        }
        (self.root / "src").mkdir()
        for name, text in old.items():
            (self.root / name).write_bytes(text.encode())
        self.git("add", "--", "src")
        index = self.git("ls-files", "--stage")
        diff = make_patch(old, new)
        check_patch(self.root, diff)
        for name, text in old.items():
            self.assertEqual((self.root / name).read_bytes(), text.encode())
        check_patch(self.root, diff, apply=True)
        for name, text in new.items():
            self.assertEqual((self.root / name).read_bytes(), text.encode())
        self.assertEqual(self.git("ls-files", "--stage"), index)

    @unittest.skipIf(os.name == "nt", "POSIX executable bits")
    def test_executable_bit_is_preserved(self):
        path = self.root / "task.py"
        path.write_bytes(b"old\n")
        path.chmod(0o755)
        check_patch(self.root, make_patch({"task.py": "old\n"}, {"task.py": "new\n"}), apply=True)
        self.assertTrue(path.stat().st_mode & stat.S_IXUSR)

    def test_conflict_refuses_entire_patch(self):
        (self.root / "first.py").write_bytes(b"old\n")
        (self.root / "second.py").write_bytes(b"user edit\n")
        diff = make_patch({"first.py": "old\n", "second.py": "old\n"},
                          {"first.py": "new\n", "second.py": "new\n"})
        with self.assertRaisesRegex(UserError, "refused"):
            check_patch(self.root, diff, apply=True)
        self.assertEqual((self.root / "first.py").read_bytes(), b"old\n")
        self.assertEqual((self.root / "second.py").read_bytes(), b"user edit\n")
        with self.assertRaisesRegex(UserError, "root"):
            (self.root / "subfolder").mkdir()
            check_patch(self.root / "subfolder", diff)

    def test_no_checkout_filters_hooks_or_text_conversion(self):
        self.git("config", "filter.fixture.clean", "echo clean > marker; cat")
        self.git("config", "filter.fixture.smudge", "echo smudge > marker; cat")
        self.git("config", "filter.fixture.required", "true")
        (self.root / ".gitattributes").write_bytes(b"*.txt filter=fixture text eol=lf\n")
        path = self.root / "test.txt"
        path.write_bytes(b"one\r\n")
        diff = make_patch({"test.txt": "one\r\n"}, {"test.txt": "two\r\n"})
        with patch.dict(os.environ, GIT_WORK_TREE=str(self.root.parent), GIT_DIR=str(self.root / "wrong")):
            check_patch(self.root, diff)
            check_patch(self.root, diff, apply=True)
        self.assertFalse((self.root / "marker").exists())
        self.assertEqual(path.read_bytes(), b"two\r\n")
