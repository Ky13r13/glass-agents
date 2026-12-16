"""End-to-end isolated proposals. The model response is always a local fixture."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from agentctl.common import digest, lock, write_json
from agentctl.agent_config import starter_config
from agentctl.trust import store_path
from test_workflows import BaseWorkspace


IMAGE = os.environ.get("GLASS_TEST_DOCKER_IMAGE")
SOURCE = "src/value.py"
BEFORE = "def increment(number):\n    return number - 1\n"
AFTER = BEFORE.replace("number - 1", "number + 1")
EDITS = [{"path": SOURCE, "find": "number - 1", "replace": "number + 1"}]
SCRIPT = """from src.value import increment
assert increment(5) == 6
print('{"tests_passed":1}')
"""
REQUEST = ["agents", "propose", "Make increment add one", "--model", "fixture", "--write", SOURCE,
           "--criteria", ".agentctl/criteria.json"]


class ProposalWorkspace(BaseWorkspace):
    def setUp(self):
        super().setUp()
        self.target = self.root / SOURCE
        self.target.write_bytes(BEFORE.encode())
        (self.root / "check.py").write_text(SCRIPT, encoding="utf-8")
        self.config = starter_config()
        self.config["agents"]["worker"]["write_scope"] = ["src"]
        self.config["tools"]["verify"] = {
            "argv": ["python3", "-B", "check.py"], "format": "json",
            "sandbox": {"backend": "docker", "image": IMAGE or "sha256:" + "1"*64,
                        "files": [SOURCE, "check.py"]}}
        self.config["workflows"]["default"]["required_checks"] = ["verify"]
        self.definitions = self.root / ".agentctl/agents.json"
        write_json(self.definitions, self.config)
        write_json(self.root / ".agentctl/criteria.json", [
            {"id": "AC", "text": "Increment adds one", "check": "verify", "require_tests": True}])
        self.approve_commands()
        self.model = self.enterContext(patch("agentctl.local.Ollama.request", return_value={
            "done": True, "done_reason": "stop", "message": {"content": json.dumps({"edits": EDITS})},
            "prompt_eval_count": 120, "eval_count": 20}))

    def propose(self, expected=0):
        rc, raw, error = self.cli(*REQUEST)
        self.assertEqual(rc, expected, error + raw)
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())
        return json.loads(raw)

    def apply(self, result, expected=0):
        rc, raw, error = self.cli("agents", "apply-proposal", result["id"], "--approve", result["approval_sha256"])
        self.assertEqual(rc, expected, error + raw)
        return error if expected == 2 else json.loads(raw)

    def review_cycle(self):
        index = self.root / ".git/index"
        index_before = index.read_bytes() if index.exists() else None
        result = self.propose()
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(result["usage"]["input_tokens"], 120)
        self.assertEqual(result["criteria"][0]["status"], "passed")
        self.assertEqual(result["criteria"][0]["tests_passed"], 1)
        self.assertEqual(result["writer"]["kind"], "writer")
        self.assertIn(b"+    return number + 1", Path(result["patch"]).read_bytes())
        original = result["checks"][0]["sandbox"]
        self.assertNotEqual(original["manifest_sha256"], result["writer"]["manifest_sha256"])
        self.assertNotEqual(original["execution"], result["writer"]["execution"])
        applied = self.apply(result)
        self.assertEqual(applied["status"], "applied")
        self.assertNotEqual(applied["checks"][0]["sandbox"]["execution"], original["execution"])
        self.assertEqual(applied["checks"][0]["sandbox"]["manifest_sha256"], original["manifest_sha256"])
        self.assertEqual(self.target.read_bytes(), AFTER.encode())
        self.assertEqual(index.read_bytes() if index.exists() else None, index_before)
        self.assertIn("already applied", self.apply(result, 2))
        self.model.assert_called_once()


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "Managed tools need jsonschema")
class OfflineWorkspace(ProposalWorkspace):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("agentctl.sandbox._executable", return_value="fixture"))
        self.enterContext(patch("agentctl.runner.stream_process", self.client))
        self.runs = []
        self.passes = 1
        self.writer_reply = {SOURCE: AFTER}

    def client(self, argv, cwd, stdin, folder, timeout, consume, *args, input_data, **kwargs):
        self.assertEqual(argv[0], "fixture")
        result = ""
        if argv[5] == "image":
            result = argv[-1] + " linux 0"
        elif argv[5] == "container":
            self.assertEqual(argv[6], "ls")
        else:
            self.assertEqual(argv[5], "run")
            request = json.loads(input_data)
            self.runs.append(request)
            if "edits" in request:
                self.assertEqual(request["files"][SOURCE], BEFORE)
                result = json.dumps(self.writer_reply)
            elif request["argv"][-1] == "docs.py":
                self.assertEqual(set(request["files"]), {"README.md", "docs.py"})
                result = '{"tests_passed":1}'
            else:
                self.assertEqual(request["files"][SOURCE], AFTER)
                self.assertEqual(request["files"]["check.py"].splitlines(), SCRIPT.splitlines())
                result = json.dumps({"tests_passed": self.passes})
        (folder / "events.jsonl").write_bytes(result.encode())
        (folder / "stderr.log").write_bytes(b"")
        return 0

class OfflineProposal(OfflineWorkspace):
    def test_preview_no_calls_no_new_artifacts_or_project_status(self):
        original = subprocess.Popen
        def safe(argv, *args, **kwargs):
            self.assertNotIn("status", argv)
            return original(argv, *args, **kwargs)
        with patch("subprocess.Popen", safe), patch("agentctl.sandbox._executable", side_effect=AssertionError):
            rc, out, error = self.cli(*REQUEST, "--prepare-only")
        self.assertEqual(rc, 0, error)
        self.assertEqual(json.loads(out)["write"], [SOURCE])
        self.assertTrue(json.loads(out)["commands_approved"])
        self.assertIn("AGENTS.md", json.loads(out)["guidance"])
        self.assertFalse((self.root / ".agentctl/proposals").exists())
        self.model.assert_not_called()

    def test_scope_and_host_checks_rejected_before_dispatch(self):
        self.assertEqual(self.cli(*REQUEST, "--write", "check.py")[0], 2)
        del self.config["tools"]["verify"]["sandbox"]
        write_json(self.definitions, self.config)
        self.approve_commands()
        rc, _, error = self.cli(*REQUEST)
        self.assertEqual(rc, 2)
        self.assertIn("Docker", error)
        self.model.assert_not_called()
        self.assertFalse(self.runs)

    def test_only_reviewed_bytes_reach_checkout_after_independent_recheck(self):
        self.review_cycle()
        self.assertEqual(len(self.runs), 3)

    def test_checks_receive_only_their_approved_inputs(self):
        (self.root / "docs.py").write_text("print('OK')")
        self.config["tools"]["docs"] = {
            "argv": ["python3", "docs.py"],
            "sandbox": {"backend": "docker", "image": "sha256:" + "2"*64, "files": ["docs.py", "README.md"]}}
        self.config["workflows"]["default"]["required_checks"].extend(["docs", "verify"])
        write_json(self.definitions, self.config)
        self.approve_commands()
        report = self.propose()
        self.assertEqual([c["tool"] for c in report["checks"]], ["verify", "docs", "verify"])
        self.assertEqual(len({c["sandbox"]["execution"] for c in report["checks"]}), 3)
        self.assertNotIn("README.md", self.runs[0]["files"])
        self.assertNotIn(SOURCE, self.runs[2]["files"])

    def test_single_workflow_cannot_borrow_a_previous_workers_write_scope(self):
        self.config["workflows"]["default"].update(type="single", agent="advisor")
        write_json(self.definitions, self.config)
        rc, _, error = self.cli(*REQUEST)
        self.assertEqual(rc, 2)
        self.assertIn("permitted source scope", error)
        self.model.assert_not_called()
        self.assertFalse(self.runs)

    def test_replay_disagreement_blocks_verification(self):
        self.writer_reply[SOURCE] = "unrequested = True\n"
        rc, _, error = self.cli(*REQUEST)
        self.assertEqual(rc, 2)
        self.assertIn("independently replayed", error)
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())

    def test_ignored_nested_guidance_invalidates_approval(self):
        guide = self.root / "src/AGENTS.md"
        (self.root / ".gitignore").write_text("src/AGENTS.md\n")
        guide.write_text("Preserve performance.")
        proposal = self.propose()
        guide.write_text("Leave the increment function alone.")
        self.assertIn("guidance", self.apply(proposal, 2))
        self.assertEqual(len(self.runs), 2)
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())

    def test_zero_test_proposal_cannot_be_approved(self):
        self.passes = 0
        failed = self.propose(1)
        self.assertEqual(failed["status"], "checks_failed")
        self.assertNotIn("approval_sha256", failed)
        saved = Path(failed["patch"]).parent / "proposal.json"
        self.assertIn("passing checks", self.apply(dict(failed, approval_sha256=digest(saved.read_bytes())), 2))
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())

    def test_stale_base_changed_patch_and_receipt_are_rejected_before_check(self):
        proposal = self.propose()
        self.assertIn("Approval", self.apply(dict(proposal, approval_sha256="0"*64), 2))
        diff = Path(proposal["patch"])
        original = diff.read_bytes()
        diff.write_bytes(original + b"\n")
        self.assertIn("patch changed", self.apply(proposal, 2))
        diff.write_bytes(original)
        other = self.root / "new.py"
        other.write_text("independent = True")
        self.assertIn("checkout", self.apply(proposal, 2))
        other.unlink()
        receipt = diff.parent / "loop/tools" / proposal["checks"][0]["call_id"] / "result.json"
        receipt.write_text("{}")
        self.assertIn("receipt changed", self.apply(proposal, 2))
        self.assertEqual(len(self.runs), 2)
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())

    def test_failing_recheck_or_revoked_approval_preserves_checkout(self):
        proposal = self.propose()
        self.passes = 0
        self.assertEqual(self.apply(proposal, 1)["status"], "checks_failed")
        store_path().unlink()
        self.assertIn("approved", self.apply(proposal, 2))
        self.assertEqual(len(self.runs), 3)
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())

    def test_exclusive_lock_protects_preview_and_apply(self):
        proposal = self.propose()
        with lock(self.root / ".agentctl/operation.lock"):
            self.assertIn("operation.lock", self.apply(proposal, 2))
            self.assertEqual(self.cli(*REQUEST)[0], 2)
        self.model.assert_called_once()
        self.assertEqual(self.target.read_bytes(), BEFORE.encode())


@unittest.skipUnless(IMAGE, "Set GLASS_TEST_DOCKER_IMAGE to a trusted local Python 3 image ID")
class LiveProposal(ProposalWorkspace):
    def test_real_writer_and_verifier_with_scripted_model(self):
        self.review_cycle()
