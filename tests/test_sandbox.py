"""Offline Docker client boundary. Real isolation is tested in test_sandbox_docker."""
import asyncio
from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from agentctl import sandbox
from agentctl.agent_config import prepare_feedback, starter_config, validate_config
from agentctl.agent_runtime import AgentRuntime
from agentctl.common import UserError, read_text, write_json
from agentctl.project import snapshot
from agentctl.readiness import assess
from agentctl.recovery import _receipts, source_stamp
from agentctl.runner import _managed_check, _managed_review, execute_run
from agentctl.trust import grant_trust, store_path
from test_workflows import BaseWorkspace

IMAGE = "sha256:" + "a" * 64
SCRIPT = ["python3", "-B", "src/export.py"]
BRIEF = {"deliverable": "CSV", "boundary": "src", "criteria": [
    {"id": "AC", "text": "Quote fields.", "check": "quote", "require_tests": True}]}


class LocalEngine(unittest.TestCase):
    def test_linux_rootless_socket_is_local_owned_and_secondary(self):
        with patch.object(sandbox.sys, "platform", "linux"), patch.object(os, "getuid", return_value=42, create=True), \
                patch.object(sandbox, "Path") as path:
            socket = path.return_value
            socket.exists.return_value = True
            self.assertEqual(sandbox._local_engine(), "unix:///var/run/docker.sock")
            socket.exists.return_value = False
            socket.is_socket.return_value = True
            socket.is_symlink.return_value = False
            socket.stat.return_value.st_uid = 42
            socket.__str__.return_value = "/run/user/42/docker.sock"
            self.assertEqual(sandbox._local_engine(), "unix:///run/user/42/docker.sock")
            path.assert_called_with("/run/user/42/docker.sock")
            socket.stat.return_value.st_uid = 99
            self.assertEqual(sandbox._local_engine(), "unix:///var/run/docker.sock")


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "Managed tools need jsonschema")
class DisposableChecks(BaseWorkspace):
    def setUp(self):
        super().setUp()
        config = starter_config()
        config["tools"]["quote"] = {
            "argv": SCRIPT, "format": "json",
            "sandbox": {"backend": "docker", "image": IMAGE, "files": ["src/export.py"]}}
        config["workflows"]["default"].update(required_checks=["quote"], planner="advisor", max_iterations=1)
        self.config = validate_config(config)
        self.tool = self.config["tools"]["quote"]
        write_json(self.root / ".agentctl/agents.json", self.config)
        grant_trust(self.root, self.config)
        with patch("agentctl.sandbox._executable", side_effect=AssertionError("Docker during preparation")):
            self.record = prepare_feedback(self.root, self.cfg, "check CSV", requirements=BRIEF)
        self.events = []
        self.runtime = AgentRuntime(self.root, self.cfg, Path(self.record["folder"]), self.config, "default",
                                    "check CSV", emit=self.events.append, driver=self.respond)
        self.runtime.requirements = BRIEF
        self.calls = []
        self.output = '{"tests_passed": 1}\n'
        self.inspected = IMAGE + " linux 0"
        self.leftover = ""
        self.error = None
        self.cleanup_error = False
        self.payload = None

    async def respond(self, runtime, actor, prompt, *args):
        if actor == "advisor":
            return {"plan": "Check the quote behavior."}
        if actor == "worker":
            return {"summary": "Checked quoting.", "artifacts": [], "claims": []}
        return {"decision": "accept", "feedback": "Fixture review."}

    def docker(self, argv, cwd, stdin, folder, timeout, consume, stop=None, env=None,
               on_start=None, termination_grace=3, *, input_data):
        self.assertEqual(argv[:5], ["docker-fixture", "--config", str(cwd), "--host", sandbox.LOCAL_ENGINE])
        self.assertFalse(Path(cwd).is_relative_to(self.root))
        self.assertNotIn("DOCKER_HOST", env)
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertNotIn("GLASS_CONFIG_HOME", env)
        self.assertGreater(timeout, 0)
        command = argv[5:]
        self.calls.append(command)
        if command[:2] == ["image", "inspect"]:
            result = self.inspected
        elif command[0] == "run":
            self.payload = json.loads(input_data)
            if self.error:
                raise UserError(self.error)
            result = self.output
        elif command[:2] == ["container", "ls"]:
            result = self.leftover
        elif command[:2] == ["container", "rm"]:
            self.assertEqual(command[2:], ["--force", self.leftover])
            if self.cleanup_error:
                raise UserError("Docker cleanup failed")
            self.leftover = result = ""
        else:
            self.fail(f"Unexpected host dispatch {argv}")
        (folder / "events.jsonl").write_text(result, encoding="utf-8")
        (folder / "stderr.log").write_text("", encoding="utf-8")
        return 0

    def run_check(self):
        with (patch("agentctl.sandbox._executable", return_value="docker-fixture"),
              patch("agentctl.runner.stream_process", self.docker)):
            return asyncio.run(self.runtime.project_tool("controller", "quote", {}))

    def test_fixed_command_and_only_hash_checked_bytes_cross_stdin(self):
        with patch.dict(os.environ, DOCKER_HOST="tcp://remote.invalid", HTTPS_PROXY="http://example.invalid"):
            check = self.run_check()
        self.assertEqual(check["status"], "passed", check)
        self.assertEqual([args[0] for args in self.calls], ["image", "run", "container"])
        actual = self.calls[1]
        self.assertNotIn(str(self.root), str(actual))
        self.assertNotIn("src/export.py", actual)
        for option in ("--pull=never", "--network=none", "--user=65534:65534", "--read-only", "--rm",
                       "--security-opt=no-new-privileges", "--cap-drop=ALL", "--memory=512m",
                       "--pids-limit=64", "--cpus=1", "--log-driver=none", IMAGE):
            self.assertIn(option, actual)
        self.assertFalse(any(arg.startswith(("--mount", "--volume", "--privileged")) for arg in actual))
        self.assertEqual(self.payload, {"argv": SCRIPT,
                                        "files": {"src/export.py": (self.root / "src/export.py").read_bytes().decode()}})
        self.assertEqual(check["tests_passed"], 1)
        self.assertEqual(read_text(Path(check["folder"]) / "events.jsonl"), self.output)
        self.assertTrue(sandbox.matches(check["sandbox"], self.tool["sandbox"], self.record["before"]))
        compile(sandbox._BOOTSTRAP, "bootstrap", "exec")

    def test_missing_engine_blocks_before_model_or_host_dispatch(self):
        with (patch("os.get_exec_path", return_value=[]),
              patch("agentctl.runner.stream_process", side_effect=AssertionError("host execution"))):
            state = asyncio.run(self.runtime.run())
        self.assertEqual(state["status"], "blocked", state)
        self.assertIn("Docker CLI unavailable", state["error"])
        self.assertEqual(state["agent_calls"], 0)

    def test_checkout_cannot_supply_the_docker_client(self):
        client = self.root / ("docker.exe" if os.name == "nt" else "docker")
        client.write_bytes(b"")
        client.chmod(0o755)
        with patch("os.get_exec_path", return_value=[".", str(self.root)]), self.assertRaises(UserError):
            sandbox._executable(self.root)

    def test_image_volumes_or_wrong_identity_stop_before_run(self):
        for bad in (IMAGE + " linux 1", IMAGE + " windows 0", IMAGE[:-1] + "b linux 0"):
            self.inspected = bad
            result = self.run_check()
            self.assertEqual(result["status"], "failed")
            self.assertFalse(result["sandbox"]["completed"])
            self.assertIn("image ID", result["error"])
        self.assertEqual([c[0] for c in self.calls], ["image"] * 3)

    def test_revoke_after_prepare_prevents_execution(self):
        store_path().unlink()
        with (patch("agentctl.runner.stream_process", side_effect=AssertionError("unapproved command")),
              self.assertRaisesRegex(UserError, "approved")):
            execute_run(self.root, self.cfg, self.record)
        with self.assertRaisesRegex(UserError, "approved"):
            self.run_check()

    def test_manifest_refuses_unscanned_ignored_oversize_and_changed_files(self):
        before = self.record["before"]
        alias = self.root / "src" / ".."
        self.assertEqual(sandbox._payload(alias, self.tool, before),
                         sandbox._payload(self.runtime.root, self.tool, before))
        with patch.object(sandbox, "MAX_INPUT_BYTES", 1), self.assertRaisesRegex(UserError, "limit"):
            sandbox._payload(self.root, self.tool, before)
        with self.assertRaisesRegex(UserError, "scanned"):
            sandbox._payload(self.root, self.tool, dict(before, files={}))
        (self.root / ".agentctlignore").write_text("src/export.py\n")
        with self.assertRaisesRegex(UserError, "scanned"):
            sandbox._payload(self.root, self.tool, before)
        (self.root / ".agentctlignore").unlink()
        (self.root / "src/export.py").write_text("changed")
        with self.assertRaisesRegex(UserError, "changed"):
            sandbox._payload(self.root, self.tool, before)

    def test_manifest_rejects_hard_links_even_when_hash_matches(self):
        path = self.root / "src/export.py"
        try:
            os.link(path, self.base / "outside.py")
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaisesRegex(UserError, "other links"):
            sandbox._payload(self.root, self.tool, self.record["before"])

    def test_failed_stream_removes_only_the_matching_container(self):
        self.error = "Run cancelled."
        self.leftover = "f" * 64
        check = self.run_check()
        self.assertEqual(check["status"], "failed")
        self.assertIn(self.error, check["error"])
        token = check["sandbox"]["execution"]
        self.assertIn("glass.execution=" + token, self.calls[1])
        self.assertIn("label=glass.execution=" + token, self.calls[2])
        self.assertEqual(self.leftover, "")

    def test_uncertain_cleanup_cannot_pass(self):
        self.leftover, self.cleanup_error = "f" * 64, True
        check = self.run_check()
        self.assertEqual(check["status"], "failed")
        self.assertIn("confirm cleanup", check["error"])
        self.assertFalse(check["sandbox"]["completed"])

    def test_review_and_recovery_require_the_selected_image_and_manifest(self):
        with (patch("agentctl.sandbox._executable", return_value="docker-fixture"),
              patch("agentctl.runner.stream_process", self.docker)):
            state = asyncio.run(self.runtime.run())
        self.assertEqual(state["status"], "accepted", state)
        self.assertEqual(sum(args[0] == "image" for args in self.calls), 1)
        check, = state["tool_results"].values()
        current = snapshot(self.root, self.cfg)
        record = self.record
        saved = _managed_check(check, check)
        record.update(status="completed", loop_iteration=1, loop_outcome="accepted", after=current,
                      checks=[saved], final_review=_managed_review(state["history"][-1], "reviewer"))
        report = assess(record, current)
        self.assertTrue(report["ready"], report)
        self.assertEqual(report["checks"][0]["sandbox"]["image"], IMAGE)
        for mutation in ({"image": "other"}, {"manifest_sha256": "other"}, {"completed": False}):
            bad = deepcopy(saved)
            bad["sandbox"].update(mutation)
            self.assertFalse(assess(dict(record, checks=[bad]), current)["ready"])
        data = {"state": state, "cursor": {"checks": [check["call_id"]]}, "phase": "review",
                "source": source_stamp(current)}
        _receipts(record, data, self.runtime.workflow, current, self.config["tools"])
        check["sandbox"]["manifest_sha256"] = "changed"
        write_json(Path(check["folder"]) / "result.json", check)
        with self.assertRaisesRegex(UserError, "stale receipt"):
            _receipts(record, data, self.runtime.workflow, current, self.config["tools"])
