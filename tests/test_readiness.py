"""An accepted workflow and the stricter handoff to a human are separate decisions."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from agentctl.agent_config import prepare_feedback, validate_config
from agentctl.common import Store, write_json
from agentctl.readiness import assess
from agentctl.runner import execute_run
from test_agents import BRIEF
from test_workflows import BaseWorkspace


class ReadinessPolicy(unittest.TestCase):
    def setUp(self):
        self.current = {"fingerprint": "abc", "protected": {}, "files": {}, "observed": {}}
        self.receipt = {"tool": "test", "call_id": "second", "origin": "managed_workflow",
                        "exit_code": 0, "contract_passed": True, "fingerprint": "abc",
                        "source_changed_during_check": False, "argv": ["test"]}
        self.run_record = {
            "id": "run", "backend": "claude-sdk", "workflow_type": "feedback", "objective": "Fix CSV",
            "requirements": BRIEF, "status": "completed", "loop_outcome": "accepted", "loop_iteration": 2,
            "review_policy": {"reviewer": "reader", "required_checks": ["test"]},
            "final_review": {"iteration": 2, "reviewer": "reader", "decision": "accept", "accepted": True,
                             "checks_pass": True, "check_ids": ["second"]},
            "checks": [dict(self.receipt, call_id="first", exit_code=1), self.receipt],
            "after": self.current,
        }

    def test_requires_the_final_review_and_operator_brief(self):
        self.assertTrue(assess(self.run_record, self.current)["ready"])
        for change in [{"requirements": {}}, {"status": "scope_violation"}, {"status": "running"},
                       {"workflow_type": "swarm"}, {"loop_demo": True}, {"loop_outcome": "rejected"},
                       {"review_policy": {}}, {"final_review": {}}, {"loop_iteration": 3}, {"after": {}}]:
            with self.subTest(change=change):
                self.assertFalse(assess(dict(self.run_record, **change), self.current)["ready"])
        for change in [{"reviewer": "worker"}, {"decision": "revise"}, {"accepted": False},
                       {"checks_pass": False}, {"check_ids": ["first"]}, {"check_ids": []}]:
            with self.subTest(change=change):
                review = dict(self.run_record["final_review"], **change)
                self.assertFalse(assess(dict(self.run_record, final_review=review), self.current)["ready"])

    def test_unrelated_checks_cannot_fill_missing_gates(self):
        for change in [{"tool": "lint"}, {"origin": "swarm_apply"}, {"origin": None},
                       {"contract_passed": False}, {"source_changed_during_check": True},
                       {"fingerprint": "old"}, {"exit_code": 1}]:
            with self.subTest(change=change):
                run = dict(self.run_record, checks=[dict(self.receipt, **change)])
                self.assertFalse(assess(run, self.current)["ready"])
        self.run_record["review_policy"]["required_checks"] = []
        self.run_record["final_review"]["check_ids"] = []
        self.assertFalse(assess(self.run_record, self.current)["ready"])

    def test_repeated_tools_require_distinct_unambiguous_receipts(self):
        self.run_record["review_policy"]["required_checks"].append("test")
        self.run_record["final_review"]["check_ids"].append("second")
        self.assertFalse(assess(self.run_record, self.current)["ready"])
        self.run_record["final_review"]["check_ids"][1] = "third"
        third = dict(self.receipt, call_id="third")
        self.run_record["checks"].append(third)
        self.assertTrue(assess(self.run_record, self.current)["ready"])
        self.run_record["checks"].append(third)
        self.assertFalse(assess(self.run_record, self.current)["ready"])

    def test_changed_workspace_or_failed_manual_verification_blocks_handoff(self):
        for change in [{"protected": {"config": "new"}}, {"observed": {"asset": "new"}},
                       {"observed_omitted": 1}, {"fingerprint": "new"}]:
            with self.subTest(change=change):
                self.assertFalse(assess(self.run_record, dict(self.current, **change))["ready"])
        manual = {"argv": ["smoke"], "exit_code": 1, "fingerprint": "abc", "source_changed_during_check": False}
        self.run_record["checks"].append(manual)
        self.assertFalse(assess(self.run_record, self.current)["ready"])
        self.run_record["checks"].append(dict(manual, exit_code=0))
        self.assertTrue(assess(self.run_record, self.current)["ready"])


class ReadinessCLI(BaseWorkspace):
    def test_planned_handoff_uses_real_controller_checks_and_expires_on_edit(self):
        # Use the actual worker process, role protocol and check runner. Only the
        # provider is scripted. No hosted account or local model is involved.
        provider = self.base / "provider.py"
        provider.write_text(r'''
import json, sys
from pathlib import Path
def send(**fields):
    print(json.dumps(fields), flush=True)
if sys.argv[1] == "app-server":
    input()
    send(id=1, result={})
    input()
    input()
    send(id=2, result=dict(thread=dict(id="t"), model="test", sandbox=dict(type="readOnly")))
    input()
    send(id=3, result=dict(turn=dict(id="one")))
    send(method="item/completed", params=dict(threadId="t", turnId="one",
         item=dict(type="plan", text="Inspect the CSV entry point.")))
    send(method="turn/completed", params=dict(threadId="t", turn=dict(id="one", status="completed")))
else:
    packet = sys.stdin.buffer.read().decode()
    if "Your name: builder" in packet:
        answer = dict(summary="Located the entry point.", artifacts=[],
                      claims=[dict(finding="CSV exporter", path="src/export.py", line=1)])
    else:
        assert "Your name: reviewer" in packet
        answer = dict(decision="accept", feedback="The entry point is cited.")
    Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(answer))
    send(type="turn.completed")
''', encoding="utf-8")
        example = Path(__file__).resolve().parents[1] / "examples/agents-engineering.json"
        config = validate_config(json.loads(example.read_text(encoding="utf-8")))
        config["workflows"]["default"]["timeout_seconds"] = 60
        config["tools"]["tests"]["argv"] = [
            sys.executable, "-c", "from pathlib import Path; assert 'def export_csv' in Path('src/export.py').read_text()"]
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        cfg = dict(self.cfg, codex_bin=sys.executable, _demo_script=str(provider))
        rec = prepare_feedback(self.root, cfg, "Inspect CSV", requirements=BRIEF)
        execute_run(self.root, cfg, rec, quiet=True)
        saved = Store(self.root).get(rec["id"])
        self.assertEqual(saved.get("loop_outcome"), "accepted", saved.get("provider_error") or saved.get("error"))
        with patch("agentctl.runner.stream_process", side_effect=AssertionError("readiness must not launch work")):
            rc, raw, err = self.cli("readiness", rec["id"], "--json")
            self.assertEqual(rc, 0, err + raw)
            result = json.loads(raw)
            self.assertEqual(result["checks"], [{"tool": "tests", "call_id": saved["checks"][0]["call_id"],
                                                 "status": "passed"}])
            self.assertEqual(result["requirements"], BRIEF)
            self.assertTrue(result["ready"])
            (self.root / "src/export.py").write_text("# changed\n")
            rc, text, err = self.cli("readiness", rec["id"])
            self.assertEqual(rc, 1, err)
            self.assertIn("Not ready for human review", text)
            self.assertIn("tests: stale", text)
            self.assertEqual(Store(self.root).get(rec["id"]), saved)
