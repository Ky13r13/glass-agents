"""Offline edit protocol checks and an opt-in real writer/check Docker handoff."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from agentctl import sandbox
from agentctl.common import UserError, digest, new_id


IMAGE = os.environ.get("GLASS_TEST_DOCKER_IMAGE")
SOURCE = "src/value.py"
BEFORE = "value = 0\r\n# aaa\r\n"
AFTER = "value = 2\r\n# café\r\n"
EDITS = [{"path": SOURCE, "find": "0\n", "replace": "1\n"},
         {"path": SOURCE, "find": "1\n# aaa", "replace": "2\n# café"}]


class WriterFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.files = {SOURCE: BEFORE, "check.py": (
            "from pathlib import Path\n"
            f"assert Path({SOURCE!r}).read_bytes() == {AFTER.encode()!r}\n"
            "print('checked')\n")}
        for name, text in self.files.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(text.encode())
        self.observed = {"files": {name: digest(text) for name, text in self.files.items()}}
        self.spec = {"argv": ["python3", "-B", "check.py"], "sandbox": {
            "backend": "docker", "image": IMAGE or "sha256:" + "c" * 64, "files": list(self.files)}}
        self.operation, self.stop, self.inspected = new_id(), threading.Event(), set()
        self.writer, self.check = self.root / "writer", self.root / "check"
        self.writer.mkdir()
        self.check.mkdir()
        self.written, self.verified = {}, {}

    def write(self, edits=EDITS, writable=(SOURCE,)):
        return sandbox.run_writer(self.root, self.operation, self.spec, self.observed, self.writer, 30, self.stop,
                                  self.written, self.inspected, writable=writable, edits=edits)

    def verify(self, changed):
        return sandbox.run_check(self.root, self.operation, self.spec, self.observed, self.check, 30, self.stop,
                                 None, self.verified, self.inspected, overrides=changed)


class WriterProtocol(WriterFixture):
    def setUp(self):
        super().setUp()
        self.inspected.add(self.spec["sandbox"]["image"])
        self.enterContext(patch("agentctl.sandbox._executable", return_value="docker-fixture"))
        self.enterContext(patch("agentctl.runner.stream_process", self.docker))
        self.reply, self.code, self.requests = None, 0, []

    def docker(self, argv, cwd, stdin, folder, timeout, consume, *args, input_data, **kwargs):
        self.assertEqual(argv[0], "docker-fixture")
        command = argv[5]
        if command == "container":
            self.assertEqual(argv[6], "ls")
            (folder / "events.jsonl").write_bytes(b"")
            return 0
        self.assertEqual(command, "run")
        self.assertIn("--network=none", argv)
        self.assertIn("--read-only", argv)
        self.assertIn("--user=65534:65534", argv)
        self.requests.append(json.loads(input_data))
        program = argv[argv.index("-c") + 1]
        if folder == self.check:
            self.assertEqual(program, sandbox._BOOTSTRAP)
            return 0
        self.assertNotIn("subprocess", program)
        self.assertNotIn("argv", self.requests[-1])
        self.assertEqual(program, sandbox._ISOLATION + sandbox._STAGE + sandbox._EDIT)
        if self.reply is not None:
            (folder / "events.jsonl").write_bytes(self.reply)
            return self.code

        # Exercise the fixed text interpreter in an empty test directory.
        # Never execute a supplied script or command in this offline test.
        helper = ("import json, sys\nfrom pathlib import Path\n"
                  "def require(ok, description):\n"
                  "    if not ok: sys.exit(125)\n")
        with tempfile.TemporaryDirectory() as target:
            proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", helper + sandbox._STAGE + sandbox._EDIT],
                                  cwd=target, input=input_data, capture_output=True, timeout=10)
            if proc.returncode == 0:
                self.assertEqual((Path(target) / SOURCE).read_bytes(), AFTER.encode())
        (folder / "events.jsonl").write_bytes(proc.stdout)
        (folder / "stderr.log").write_bytes(proc.stderr)
        return proc.returncode

    def test_sequential_edits_preserve_crlf_and_check_only_candidate_bytes(self):
        self.assertEqual(sandbox.read_inputs(self.root, self.spec, self.observed), self.files)
        changed = self.write()
        self.assertEqual(changed, {SOURCE: AFTER})
        self.assertEqual(self.verify(changed), 0)
        self.assertEqual(self.requests[0]["files"], self.files)
        self.assertEqual(self.requests[1], {"files": {**self.files, SOURCE: AFTER}, "argv": self.spec["argv"]})
        self.assertNotEqual(self.written["execution"], self.verified["execution"])
        self.assertTrue(self.written["completed"])
        policy = self.spec["sandbox"]
        self.assertEqual(self.written["manifest_sha256"], sandbox.manifest_digest(policy, self.observed))
        self.assertFalse(sandbox.matches(self.written, policy, self.observed))
        self.assertFalse(sandbox.matches(self.verified, policy, self.observed))
        candidate = {"files": {**self.observed["files"], SOURCE: digest(AFTER)}}
        self.assertTrue(sandbox.matches(self.verified, policy, candidate))
        self.assertEqual((self.root / SOURCE).read_bytes(), BEFORE.encode())

    def test_missing_overlapping_and_noop_matches_fail_in_the_writer(self):
        for needle, replacement in [("missing", "x"), ("aa", "x"), ("0\n", "0\r\n")]:
            with self.subTest(needle=needle), self.assertRaisesRegex(UserError, "exit 125"):
                self.write([{"path": SOURCE, "find": needle, "replace": replacement}])
            self.assertFalse(self.written["completed"])

    def test_scope_and_input_changes_stop_before_dispatch(self):
        for edits, writable in [(EDITS, ["unknown.py"]), (EDITS, [SOURCE, SOURCE]),
                                ([dict(EDITS[0], path="check.py")], [SOURCE]),
                                ([dict(EDITS[0], argv=["ignored"])], [SOURCE])]:
            with self.assertRaises(UserError):
                self.write(edits, writable)
        for overrides in ({"extra.py": "text"}, {SOURCE: None}, {SOURCE: "x" * (256 * 1024 + 1)}):
            with self.assertRaises(UserError):
                self.verify(overrides)
        (self.root / SOURCE).write_bytes(b"unexpected edit\n")
        with self.assertRaisesRegex(UserError, "changed after"):
            self.verify({SOURCE: AFTER})
        with self.assertRaisesRegex(UserError, "changed after"):
            self.write()
        self.assertFalse(self.requests)

    def test_malformed_duplicate_out_of_scope_and_nonzero_results_fail(self):
        for reply in [b"not JSON", b'{"src/value.py":"\xff"}', b"{}", b'{"check.py":"x"}',
                      b'{"src/value.py":"x","src/value.py":"y"}', b'{"src/value.py":false}',
                      json.dumps({SOURCE: BEFORE}).encode()]:
            self.reply = reply
            with self.subTest(reply=reply), self.assertRaises(UserError):
                self.write()
            self.assertFalse(self.written["completed"])
        self.reply, self.code = json.dumps({SOURCE: AFTER}).encode(), 7
        with self.assertRaisesRegex(UserError, "exit 7"):
            self.write()
        self.assertFalse(self.written["completed"])


@unittest.skipUnless(IMAGE, "Set GLASS_TEST_DOCKER_IMAGE to a trusted local Python 3 image ID")
class DockerWriter(WriterFixture):
    def test_writer_and_independent_check_use_separate_disposable_containers(self):
        changed = self.write()
        self.assertEqual(changed, {SOURCE: AFTER})
        self.assertEqual(self.verify(changed), 0, (self.check / "stderr.log").read_text())
        self.assertEqual((self.check / "events.jsonl").read_text().strip(), "checked")
        self.assertNotEqual(self.written["execution"], self.verified["execution"])
        self.assertNotEqual(self.written["manifest_sha256"], self.verified["manifest_sha256"])
        self.assertEqual(sandbox.read_inputs(self.root, self.spec, self.observed), self.files)
