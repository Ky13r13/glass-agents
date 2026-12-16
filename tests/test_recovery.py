"""Recovery eligibility is checked again when claiming an interrupted run."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from agentctl.common import Store, UserError, lock, read_text, write_json
from agentctl.project import snapshot
from agentctl.recovery import Journal, continue_run, preview
from agentctl.runner import execute_run
from test_recovery_process import crash_at, prepare_demo
from test_workflows import BaseWorkspace


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "Managed tools need jsonschema")
class RecoveryChecks(BaseWorkspace):
    def setUp(self):
        super().setUp()
        self.root, self.cfg, self.record = prepare_demo(self.base / "recovery")
        self.store = Store(self.root)
        self.ident = self.record["id"]
        self.folder = Path(self.record["folder"])

    def start(self):
        self.record.update(status="running")
        return Journal.start(self.root, self.cfg, self.record, 300, self.record["before"])

    def blocked(self, reason, cfg=None):
        cfg = cfg or self.cfg
        with patch("agentctl.runner.execute_run", side_effect=AssertionError("must not dispatch")):
            report = preview(self.root, cfg, self.record)
            self.assertFalse(report["recoverable"], report)
            self.assertIn(reason, " ".join(report["reasons"]).lower())
            with self.assertRaises(UserError):
                continue_run(self.root, cfg, self.ident, quiet=True)
        self.assertEqual(Journal.load(self.root, self.ident).attempt, 1)

    def test_cli_preview_is_read_only_and_reports_pending_action(self):
        journal = self.start()
        with patch("agentctl.runner.stream_process", side_effect=AssertionError("preview launched work")):
            for expected in (0, 1):
                if expected:
                    (self.root / "note.txt").write_text("edited while stopped\n")
                rc, raw, err = self.cli("recover", self.ident, "--json")
                self.assertEqual(rc, expected, err + raw)
                report = json.loads(raw)
                self.assertEqual((report["run_id"], report["phase"]), (self.ident, "prepare"))
                self.assertEqual(report["recoverable"], expected == 0)
                self.assertEqual(self.store.get(self.ident), self.record)
                self.assertEqual(Journal.load(self.root, self.ident).data, journal.data)
        self.blocked("checkout")

    def test_project_definition_scope_and_provider_settings_are_bound(self):
        self.start()
        self.blocked("settings", dict(self.cfg, codex_bin="another-provider"))
        self.store.save(dict(self.record, write_scope=["src/**"]))
        self.blocked("scope")
        self.store.save(self.record)
        for path, reason in [(self.folder / "PACKET.md", "packet"),
                             (self.folder / "agents-config.json", "frozen"),
                             (self.root / ".agentctl/agents.json", "definitions"),
                             (self.root / "AGENTS.md", "guidance")]:
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                self.blocked(reason)
                path.write_bytes(original)

    def test_protected_changes_cannot_be_legitimized_by_a_new_boundary(self):
        journal = self.start()
        (self.root / ".agentctlignore").write_text("new-rule\n")
        journal.ready("worker", {}, {}, snapshot(self.root, self.cfg))
        self.blocked("protected")

    def test_revoking_trust_between_preview_and_claim_stops_dispatch(self):
        self.start()
        self.assertTrue(preview(self.root, self.cfg, self.record)["recoverable"])
        with patch("agentctl.trust.load_store", return_value={"projects": {}}):
            self.blocked("not been approved")

    def test_dashboard_access_cannot_be_silently_dropped(self):
        journal = self.start()
        Journal.mark_access_change(self.root, self.ident)
        journal.save()
        self.blocked("dashboard")

    def test_backward_clock_at_intermediate_transition_cannot_extend_deadline(self):
        journal = self.start()
        with patch("agentctl.recovery.time.time", return_value=journal.data["started"] - 100):
            journal.save()
        self.blocked("clock")

    def test_recovery_cannot_append_to_a_redirected_log(self):
        self.start()
        target = self.base / "unrelated.txt"
        target.write_text("unchanged")
        try:
            (self.folder / "events.jsonl").symlink_to(target)
        except OSError as exc:
            self.skipTest(str(exc))
        self.blocked("linked artifact")
        self.assertEqual(target.read_text(), "unchanged")

    def test_changed_or_missing_receipt_blocks_review(self):
        with crash_at("review"):
            execute_run(self.root, self.cfg, self.record, quiet=True)
        self.assertTrue(preview(self.root, self.cfg, self.record)["recoverable"])
        path, = (self.folder / "loop/tools").glob("*/result.json")
        item = json.loads(read_text(path))
        write_json(path, dict(item, exit_code=0, status="passed"))
        self.blocked("receipt")
        path.unlink()
        self.blocked("receipt")

    def test_no_budget_resets_on_restart(self):
        journal = self.start()
        for key, used, phase in [("tool_calls", 12, "check"), ("agent_calls", 6, "worker"),
                                 ("reported_cost_usd", 10, "worker"), ("history", [{}, {}], "worker")]:
            with self.subTest(limit=key):
                journal.ready(phase, {key: used}, {"checks": []}, self.record["before"])
                self.blocked("budget")
        journal.ready("worker", {}, {}, self.record["before"])
        with patch("agentctl.recovery.time.time", return_value=journal.data["expires"] + 1):
            self.blocked("seconds")

    def test_controller_and_launcher_locks_and_stale_attempts(self):
        journal = self.start()
        for filename in ("operation.lock", "feedback.lock"):
            with self.subTest(lock=filename), lock(self.root / ".agentctl" / filename):
                self.blocked(filename)
        claimant = Journal.load(self.root, self.ident)
        claimant.save(claim=True)
        with self.assertRaises(UserError):
            journal.dispatch("prepare")
        current = Journal.load(self.root, self.ident)
        self.assertEqual(current.attempt, 2)
        self.assertFalse(current.data["in_flight"])

    def test_missing_journal_and_terminal_run_are_ineligible(self):
        self.store.save(dict(self.record, status="interrupted"))
        report = preview(self.root, self.cfg, self.record)
        self.assertFalse(report["recoverable"])
        self.assertIn("journal", report["reasons"][0])
        self.start()
        for status in ("cancelled", "failed", "completed"):
            with self.subTest(status=status):
                self.store.save(dict(self.record, status=status))
                self.blocked(status)
