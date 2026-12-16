"""Kill the real feedback subprocess at durable boundaries, using offline agents."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from agentctl.agent_config import load_agents, prepare_feedback
from agentctl.common import Store, UserError, load_config, read_text, write_json
from agentctl.feedback_demo import initialize_demo
from agentctl.recovery import continue_run, preview
from agentctl.runner import execute_run, stream_process
from agentctl.trust import grant_trust
from test_workflows import BaseWorkspace


# Install the crash hook only in the child. os._exit skips cleanup, including
# the controller's normal exception handling and final state write.
CRASH_WORKER = """
import os, sys
from agentctl import feedback_demo, feedback_worker
from agentctl.recovery import Journal

target = sys.argv[1]
ready = Journal.ready
driver = feedback_demo.demo_driver

def checkpoint(self, phase, *args, **kwargs):
    result = ready(self, phase, *args, **kwargs)
    between = phase == "check" and target == "between-checks" and self.data["cursor"]["checks"]
    if phase == target or between:
        os._exit(77)
    return result

async def interrupted_driver(runtime, actor, *args, **kwargs):
    result = await driver(runtime, actor, *args, **kwargs)
    if target == "during-write" and actor == "worker":
        os._exit(77)
    return result

Journal.ready = checkpoint
feedback_demo.demo_driver = interrupted_driver
raise SystemExit(feedback_worker.main())
"""


def crash_at(phase):
    def launch(argv, *args, **kwargs):
        assert argv[1:] == ["-m", "agentctl.feedback_worker"]
        return stream_process([argv[0], "-c", CRASH_WORKER, phase], *args, **kwargs)
    return patch("agentctl.runner.stream_process", launch)


def prepare_demo(path, checks=1):
    root = initialize_demo(path).resolve()
    config = root / ".agentctl/agents.json"
    agents = json.loads(read_text(config))
    # The two demo iterations consume exactly these budgets. The final
    # handoff must still work without granting a single extra call.
    agents["workflows"]["default"].update(max_iterations=2, max_agent_calls=6, max_tool_calls=10 + 2 * checks,
                                         required_checks=["check"] * checks)
    write_json(config, agents)
    grant_trust(root, load_agents(root)[0])
    cfg = load_config(root)
    return root, cfg, prepare_feedback(root, cfg, "Fix the note", demo=True)


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "Managed tools need jsonschema")
class RecoveryProcess(BaseWorkspace):
    def outcome(self, root, record):
        self.assertEqual(record["status"], "completed", record.get("provider_error") or record.get("error"))
        self.assertEqual(record["loop_outcome"], "accepted")
        self.assertEqual(record["changes"]["changed"], ["note.txt"])
        self.assertEqual((root / "note.txt").read_text(), "verified\n")
        loop = Path(record["folder"]) / "loop"
        state = json.loads(read_text(loop / "state.json"))
        events = [json.loads(line) for line in read_text(loop / "events.jsonl").splitlines()]
        self.assertEqual([e["input"]["content"] for e in events
                          if e["type"] == "agentctl.tool.started" and e["tool"] == "write_file"],
                         ["draft revision\n", "verified\n"])
        receipts = [e["call_id"] for e in events if e["type"] == "agentctl.project_tool.started"]
        self.assertEqual([c["call_id"] for c in record["checks"]], receipts)
        self.assertEqual([c["exit_code"] for c in record["checks"]], [1, 0])
        self.assertEqual(record["final_review"]["check_ids"], receipts[-1:])
        self.assertTrue(record["final_review"]["accepted"])
        self.assertEqual([entry["required_checks"] for entry in state["history"]], [[cid] for cid in receipts])
        return (state["iteration"], state["agent_calls"], state["tool_calls"],
                [e["actor"] for e in events if e["type"] == "agentctl.agent.started"])

    def test_repeated_crashes_match_uninterrupted_run(self):
        root, cfg, run = prepare_demo(self.base / "uninterrupted")
        expected = self.outcome(root, execute_run(root, cfg, run, quiet=True))
        self.assertEqual(expected[:3], (2, 6, 12))

        root, cfg, run = prepare_demo(self.base / "recovered")
        store = Store(root)
        ident = run["id"]
        for phase in ("worker", "check", "review", "finish"):
            with crash_at(phase):
                if phase == "worker":
                    execute_run(root, cfg, run, quiet=True)
                else:
                    continue_run(root, cfg, ident, quiet=True)
            saved = store.get(ident)
            self.assertEqual(saved["exit_code"], 77, saved.get("provider_error"))
            self.assertEqual(saved["status"], "interrupted")
            report = preview(root, cfg, saved)
            self.assertTrue(report["recoverable"], report)
            self.assertEqual(report["phase"], phase)
            self.assertEqual(store.get(ident), saved)

        # Simulate a launcher that died before draining the last check and
        # decision events. The controller committed both in its journal.
        saved = store.get(ident)
        saved.update(status="running", checks=saved["checks"][:-1])
        saved.pop("final_review")
        last = list(saved["agent_activity"])[-1]
        saved["agent_activity"][last]["status"] = "running"
        store.save(saved)
        result = continue_run(root, cfg, ident, quiet=True)
        self.assertEqual(result["started"], run["started"])
        self.assertEqual((result["operation_id"], result["attempt"]), (ident, 5))
        self.assertEqual(result["agent_activity"][last]["status"], "completed")
        self.assertEqual(self.outcome(root, result), expected)
        self.assertEqual(store.ids(), {ident})
        self.assertIn("Run status: completed", read_text(root / ".agentctl/HANDOFF.md"))
        with self.assertRaises(UserError):
            continue_run(root, cfg, ident, quiet=True)
        self.assertEqual(store.get(ident), result)

    def test_cli_continues_between_two_invocations_of_the_same_command(self):
        self.root, cfg, run = prepare_demo(self.base / "two-checks", checks=2)
        with crash_at("between-checks"):
            execute_run(self.root, cfg, run, quiet=True)
        folder = Path(run["folder"]) / "loop" / "tools"
        first, = folder.iterdir()
        self.assertEqual(preview(self.root, cfg, run)["phase"], "check")
        rc, raw, err = self.cli("recover", run["id"], "--continue", "--json")
        self.assertEqual(rc, 0, err + raw)
        result = json.loads(raw)
        self.assertEqual(result["checks"][0]["call_id"], first.name)
        self.assertEqual([c["exit_code"] for c in result["checks"]], [1, 1, 0, 0])
        self.assertEqual(len(list(folder.iterdir())), 4)
        self.assertEqual(result["final_review"]["check_ids"], [c["call_id"] for c in result["checks"][2:]])

    def test_worker_died_after_write_before_returning_result(self):
        root, cfg, run = prepare_demo(self.base / "uncertain")
        with crash_at("during-write"):
            execute_run(root, cfg, run, quiet=True)
        saved = Store(root).get(run["id"])
        self.assertEqual(saved["exit_code"], 77, saved.get("provider_error"))
        self.assertEqual((root / "note.txt").read_text(), "draft revision\n")
        with patch("agentctl.runner.stream_process", side_effect=AssertionError("must not replay the writer")):
            report = preview(root, cfg, saved)
            self.assertFalse(report["recoverable"])
            self.assertIn("worker", json.dumps(report).lower())
            self.assertTrue(report["reasons"])
            with self.assertRaises(UserError):
                continue_run(root, cfg, saved["id"], quiet=True)
        self.assertEqual(Store(root).get(saved["id"]), saved)
