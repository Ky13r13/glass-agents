"""Implicit continuation should follow operator work, not internal provider turns."""
import json
from pathlib import Path

from agentctl.common import Store, UserError
from agentctl.runner import checkpoint, prepare_run
from agentctl.workflows import prepare_template
from test_workflows import BaseWorkspace


class LatestTask(BaseWorkspace):
    def peer_turn(self, parent):
        peer = prepare_run(self.root, self.cfg, "Internal peer assignment", permission="read-only", parent=parent)
        peer.pop("run_kind")  # Older records can only be recognized by the output schema.
        peer["output_schema_file"] = str(Path(peer["folder"]) / "output-schema.json")
        Store(self.root).save(peer)
        return peer

    def test_implicit_checkpoint_uses_controller_and_explicit_id_is_respected(self):
        task = prepare_template(self.root, self.cfg, "bugfix", "Fix CSV quoting")
        peer = self.peer_turn(task["id"])
        handoff = self.root / ".agentctl/handoff.json"
        self.assertEqual(Store(self.root).get()["id"], peer["id"])
        rc, _, err = self.cli("checkpoint")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(handoff.read_text())["run_id"], task["id"])
        rc, _, err = self.cli("checkpoint", "--run", peer["id"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(handoff.read_text())["run_id"], peer["id"])

    def test_resume_without_handoff_keeps_a_followup_with_a_parent(self):
        task = prepare_run(self.root, self.cfg, "Original task")
        followup = prepare_run(self.root, self.cfg, "Follow-up task", parent=task["id"])
        self.peer_turn(followup["id"])
        rc, _, err = self.cli("resume", "--prepare-only")
        self.assertEqual(rc, 0, err)
        latest = Store(self.root).get()
        self.assertEqual(latest["parent"], followup["id"])
        self.assertEqual(latest["objective"], followup["goal"])

    def test_orphaned_peer_cannot_become_the_default_task(self):
        self.peer_turn("deleted-parent")
        with self.assertRaisesRegex(UserError, "No matching task"):
            checkpoint(self.root, self.cfg)
        self.assertFalse((self.root / ".agentctl/handoff.json").exists())

    def test_interruption_before_the_peer_schema_is_written_still_skips_the_peer(self):
        task = prepare_run(self.root, self.cfg, "Operator goal")
        peer = prepare_run(self.root, self.cfg, "Inspect one file", parent=task["id"],
                           permission="read-only", managed_contract="Return JSON.")
        self.assertEqual(peer["run_kind"], "peer")
        self.assertEqual(Store(self.root).latest_task()["id"], task["id"])
