"""Offline planned CSV workflow with real check commands and a scripted reviewer."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from agentctl.agent_config import starter_config
from agentctl.common import Store, read_text, write_json
from agentctl.runner import stream_process
from test_workflows import BaseWorkspace


# Substitute only the provider in the child. The planner deliberately suggests
# the wrong check and the reviewer accepts even when evidence is missing.
SCRIPTED_WORKER = """
from agentctl import claude_bridge, feedback_worker

async def respond(runtime, actor, prompt, *args):
    assert all(ident in prompt for ident in ("AC-comma", "AC-quote", "AC-source", "AC-human"))
    if actor == "advisor":
        if runtime.criterion_history:
            assert runtime.criterion_history in prompt
        return {"plan": "Inspect embedded quote handling [AC-quote -> comma]"}
    if actor == "worker":
        return {"summary": "Inspected CSV escaping.", "artifacts": [], "claims": [
            {"criterion_id": "AC-source", "finding": "Exporter entry point", "path": "src/export.py", "line": 1}]}
    assert actor == "reviewer"
    return {"decision": "accept", "feedback": "Looks good."}

claude_bridge.sdk_call = respond
raise SystemExit(feedback_worker.main())
"""

CSV_CHECK = """
import json, sys
from src.export import export_csv

case = sys.argv[1]
if case == "empty":
    print(json.dumps({"tests_passed": 0}))
else:
    value, expected = {"comma": ('x,y', '"x,y"'), "quote": ('x"y', '"x""y"')}[case]
    passed = export_csv(value) == expected
    print(json.dumps({"tests_passed": int(passed)}))
    raise SystemExit(0 if passed else 1)
"""


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "Managed tools need jsonschema")
class CriterionFlow(BaseWorkspace):
    def run_csv(self, *, broken=False, empty=False, iterations=1):
        body = "value" if broken else """value.replace('"', '""')"""
        (self.root / "src/export.py").write_text(f"""def export_csv(value):
    return '"' + {body} + '"'
""")
        config = starter_config()
        config["workflows"]["default"].update(planner="advisor", required_checks=["comma", "quote"],
                                                max_iterations=iterations, timeout_seconds=60)
        for name in ("comma", "quote"):
            case = "empty" if empty and name == "quote" else name
            config["tools"][name] = {"format": "json", "argv": [sys.executable, "-B", "-c", CSV_CHECK, case]}
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        criteria = self.root / "criteria.json"
        write_json(criteria, [
            {"id": "AC-comma", "text": "Keep commas inside a field.", "check": "comma", "require_tests": True},
            {"id": "AC-quote", "text": "Double embedded quotes.", "check": "quote", "require_tests": True},
            {"id": "AC-source", "text": "Locate the exporter.", "source": "src/export.py"},
            {"id": "AC-human", "text": "Confirm spreadsheet import.", "human": True},
        ])

        def launch(argv, *args, **kwargs):
            self.assertEqual(argv[1:], ["-m", "agentctl.feedback_worker"])
            return stream_process([argv[0], "-c", SCRIPTED_WORKER], *args, **kwargs)

        with patch("agentctl.runner.stream_process", launch):
            rc, output, error = self.cli("agents", "run", "Check CSV", "--deliverable", "CSV exporter",
                                         "--boundary", "src/export.py", "--criteria", str(criteria))
        self.assertEqual(rc, int(broken or empty), error + output)
        record = Store(self.root).get()
        self.assertEqual(record["final_review"]["decision"], "accept")
        self.assertEqual(record["final_review"]["accepted"], not (broken or empty))
        return record

    def evidence(self, run_id, *, ready=False):
        with patch("agentctl.runner.stream_process", side_effect=AssertionError("Unexpected dispatch")):
            rc, output, error = self.cli("readiness", run_id, "--json")
        self.assertEqual(rc, int(not ready), error + output)
        report = json.loads(output)
        self.assertEqual(report["ready"], ready)
        return {entry["id"]: entry for entry in report["criteria"]}

    def decide(self, run_id, criterion, action, note, expected=0):
        with patch("agentctl.runner.stream_process", side_effect=AssertionError("Unexpected dispatch")):
            rc, output, error = self.cli("decide", run_id, criterion, action, "--note", note)
        self.assertEqual(rc, expected, error + output)
        return error

    def test_passing_comma_check_cannot_mask_quote_failure_or_empty_suite(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                record = self.run_csv(broken=not empty, empty=empty)
                self.assertEqual([c["exit_code"] for c in record["checks"]], [0, 0 if empty else 1])
                rows = self.evidence(record["id"])
                self.assertEqual(rows["AC-comma"]["status"], "passed")
                self.assertEqual(rows["AC-quote"]["status"], "failed")
                self.assertEqual(rows["AC-quote"]["proposal"], "comma")
                self.assertEqual(rows["AC-quote"]["tool"], "quote")
                handoff = read_text(self.root / ".agentctl/HANDOFF.md")
                for criterion in ("AC-comma", "AC-quote", "AC-source", "AC-human"):
                    self.assertIn(criterion, handoff)
                for criterion, check in zip(("AC-comma", "AC-quote"), record["checks"], strict=True):
                    self.assertEqual(rows[criterion]["check_ids"], [check["call_id"]])
                    self.assertIn(check["call_id"], handoff)

    def test_unchanged_zero_passes_stops_after_one_retry(self):
        record = self.run_csv(empty=True, iterations=5)
        self.assertEqual(record["loop_outcome"], "blocked")
        self.assertEqual(record["loop_iteration"], 2)
        self.assertIn("AC-quote", record["error"])
        self.assertEqual(len(record["checks"]), 4)

    def test_planner_learns_from_previous_failure_and_both_checks_run_again(self):
        first = self.run_csv(broken=True)
        second = self.run_csv()
        request = json.loads(read_text(Path(second["folder"]) / "feedback-request.json"))
        self.assertIn("AC-quote (1/1)", request["criterion_history"])
        self.assertNotIn("AC-comma", request["criterion_history"])
        self.assertEqual([c["exit_code"] for c in second["checks"]], [0, 0])
        self.assertTrue({c["call_id"] for c in first["checks"]}.isdisjoint(c["call_id"] for c in second["checks"]))
        self.assertEqual(self.evidence(second["id"])["AC-human"]["status"], "pending")

    def test_human_decision_is_explicit_and_expires_with_the_source(self):
        run_id = self.run_csv()["id"]
        rows = self.evidence(run_id)
        source = rows["AC-source"]
        self.assertEqual((source["status"], source["path"], source["line"]), ("inspect", "src/export.py", 1))
        self.assertEqual(rows["AC-human"]["status"], "pending")
        self.decide(run_id, "AC-quote", "--approve", "Override the command.", expected=2)
        self.decide(run_id, "AC-human", "--reject", "Wrong import delimiter.")
        self.assertEqual(self.evidence(run_id)["AC-human"]["status"], "rejected")
        self.decide(run_id, "AC-human", "--approve", "Imported sample CSV.")
        approved = self.evidence(run_id, ready=True)
        self.assertEqual(approved["AC-human"]["status"], "approved")
        self.assertEqual(approved["AC-human"]["note"], "Imported sample CSV.")
        self.assertIn(approved["AC-human"]["decision_id"], read_text(self.root / ".agentctl/HANDOFF.md"))
        store = Store(self.root)
        original = store.get(run_id)
        decisions = original["criterion_decisions"]
        for changed in (decisions[::-1], decisions[:-1]):
            store.save(dict(original, criterion_decisions=changed))
            self.assertEqual(self.evidence(run_id)["AC-human"]["status"], "stale")
        store.save(original)
        (self.root / "src/export.py").write_text("# different implementation\n")
        self.decide(run_id, "AC-human", "--approve", "Old import.", expected=2)
        history = Store(self.root).get(run_id)["criterion_decisions"]
        self.assertEqual([d["decision"] for d in history], ["rejected", "approved"])
        stale = self.evidence(run_id)
        for criterion in ("AC-source", "AC-comma", "AC-quote", "AC-human"):
            self.assertEqual(stale[criterion]["status"], "stale")

    def test_approval_does_not_survive_missing_or_changed_evidence(self):
        record = self.run_csv()
        run_id, folder = record["id"], Path(record["folder"])
        # A damaged optional handoff must not make a saved decision look unsuccessful.
        (self.root / ".agentctl/handoff.json").write_text("{")
        warning = self.decide(run_id, "AC-human", "--approve", "Imported sample CSV.")
        self.assertIn("Decision saved", warning)
        initial = self.evidence(run_id, ready=True)

        receipt = folder / "loop/tools" / initial["AC-quote"]["check_ids"][0] / "result.json"
        original = receipt.read_bytes()
        check = json.loads(original)
        check["result"]["tests_passed"] = 0  # Leave normalized metadata and exit status intact.
        write_json(receipt, check)
        changed = self.evidence(run_id)
        self.assertEqual(changed["AC-quote"]["status"], "missing")
        self.assertEqual(changed["AC-comma"]["status"], "passed")
        receipt.unlink()
        self.assertEqual(self.evidence(run_id)["AC-quote"]["status"], "missing")
        receipt.write_bytes(original)

        frozen = folder / "agents-config.json"
        original = frozen.read_bytes()
        config = json.loads(original)
        config["tools"]["quote"]["argv"][-1] = "comma"
        write_json(frozen, config)
        self.assertEqual(self.evidence(run_id)["AC-quote"]["status"], "stale")
        frozen.write_bytes(original)
        self.evidence(run_id, ready=True)

        store = Store(self.root)
        saved = store.get(run_id)
        saved["criterion_decisions"][0]["note"] = "Changed after review."
        store.save(saved)
        self.assertEqual(self.evidence(run_id)["AC-human"]["status"], "stale")
        self.decide(run_id, "AC-human", "--approve", "Ignore the changed history.", expected=2)
