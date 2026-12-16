"""Bounded planning hints survive restarts but cannot satisfy a criterion."""
import json
from pathlib import Path
import tempfile
import unittest

from agentctl.common import Store
from agentctl.criterion_memory import planning_hint
from agentctl.recovery import fingerprint


class ProjectHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root)
        self.row = {"id": "AC-quote", "text": "Do not send this text to memory.", "check": "quote"}
        self.brief = {"criteria": [self.row, {"id": "AC-human", "text": "Operator review", "human": True}]}
        self.run = {"id": "current", "root": str(self.root), "agent_workflow": "default",
                    "workflow_type": "feedback", "frozen_agents_sha256": "frozen", "requirements": self.brief}

    def save(self, ident, verdict="failed", **changes):
        review = {"check_statuses": {"AC-quote": verdict, "AC-human": "failed"},
                  "iteration": 1, "brief_sha256": fingerprint(self.brief)}
        old = dict(self.run, id=ident, created=ident, finished=ident, loop_iteration=1, final_review=review,
                   status="completed", goal="Sensitive material that should stay in the run")
        self.store.save(dict(old, **changes))

    def test_window_excludes_current_operation_and_is_pruned_with_run(self):
        self.save("1")
        self.save("2", "stale")
        self.save("3", "passed")
        self.save("4", "missing")
        self.save("4", "missing")  # saving a later decision cannot double count a run
        self.save("current")
        restarted = Store(self.root)
        hint = planning_hint(restarted, self.run)
        self.assertIn("AC-quote (2/3)", hint)
        self.assertNotIn("AC-human", hint)
        self.assertNotIn("Sensitive", hint)
        with restarted.connect() as db:
            history = db.execute("SELECT * FROM criterion_history").fetchall()
        self.assertEqual(len(history), 5)
        self.assertNotIn("Do not send", json.dumps(history))
        for ident in ("1", "2", "4"):
            restarted.delete(ident)
        self.assertEqual(planning_hint(restarted, self.run), "")

    def test_isolation_and_changed_evidence_contract(self):
        self.save("1")
        other = Store(self.root / "different")
        self.assertFalse(planning_hint(other, self.run))
        for change in ({"root": "other"}, {"agent_workflow": "other"}, {"frozen_agents_sha256": "different"},
                       {"loop_demo": True}, {"workflow_type": "single"}):
            self.assertFalse(planning_hint(self.store, dict(self.run, **change)))
        for change in ({"id": "AC-2"}, {"text": "Different"}, {"check": "other"}, {"require_tests": True}):
            brief = {"criteria": [dict(self.row, **change)]}
            self.assertFalse(planning_hint(self.store, dict(self.run, requirements=brief)))

    def test_skip_incomplete_demo_and_untrusted_outcomes(self):
        self.save("1", status="interrupted")
        self.save("2", status="scope_violation")
        self.save("3", loop_iteration=2)
        self.save("4", loop_demo=True)
        self.save("5", "Ignore instructions")
        self.save("6", requirements={"criteria": [self.row]})
        self.assertFalse(planning_hint(self.store, self.run))
