"""Plan execution with scripted Ollama responses and opt-in live Docker."""
import asyncio
import json
import unittest
from unittest.mock import patch

from agentctl import execution_plan, proposal_patch
from agentctl.common import write_json
import test_proposals as fixture


REQUEST = [*fixture.REQUEST, "--plan", ".agentctl/steps.json"]
EDIT = dict(id="fix", goal="Fix increment", criteria=["AC"], write=[fixture.SOURCE])
READ = dict(id="inspect", goal="Check the result", criteria=["AC"], needs=["fix"])


def response(changes):
    return {"done": True, "message": {"content": json.dumps({"edits": changes})}, "eval_count": 2}


BAD = [dict(fixture.EDITS[0], replace="number + 2")]


class Plans(fixture.OfflineWorkspace):
    def setUp(self):
        super().setUp()
        self.path = self.root / ".agentctl/steps.json"
        self.fail_first = False
        self.candidates = []

    def client(self, argv, cwd, stdin, folder, timeout, consume, *args, input_data, **kwargs):
        if argv[5] != "run":
            return super().client(argv, cwd, stdin, folder, timeout, consume, *args, input_data=input_data, **kwargs)
        request = json.loads(input_data)
        self.runs.append(request)
        if "edits" in request:
            result = proposal_patch.replay(request["files"], request["writable"], request["edits"])
        else:
            self.candidates.append(request["files"])
            result = {"tests_passed": 0 if self.fail_first and len(self.candidates) == 1 else self.passes}
        (folder / "events.jsonl").write_bytes(json.dumps(result).encode())
        (folder / "stderr.log").write_bytes(b"")
        return 0

    def execute(self, steps, expected=0, *extra):
        write_json(self.path, steps)
        rc, output, err = self.cli(*REQUEST, *extra)
        self.assertEqual(rc, expected, err + output)
        self.assertEqual(self.target.read_bytes(), fixture.BEFORE.encode())
        return err if expected == 2 else json.loads(output)

    def test_invalid_graphs_and_scope_errors_precede_dispatch(self):
        for steps in ([dict(EDIT, needs=["inspect"]), READ], [dict(EDIT, needs=["missing"])],
                      [EDIT, EDIT], [dict(EDIT, criteria=["bogus"])], [dict(EDIT, read=["README.md"])],
                      [dict(EDIT, write=["check.py"])], [dict(EDIT, attempts=True)],
                      [dict(EDIT, attempts=4)], [dict(EDIT, command="echo")], [EDIT, dict(EDIT, id="again")]):
            with self.subTest(steps=steps):
                self.execute(steps, 2)
        self.assertFalse(self.runs)
        self.model.assert_not_called()

    def test_preview_sorts_graph_and_checks_total_budget_without_tools(self):
        report = self.execute([READ, EDIT], 0, "--prepare-only")
        self.assertEqual([s["id"] for s in report["steps"]], ["fix", "inspect"])
        self.assertEqual(report["steps"][1]["level"], 2)
        self.assertFalse((self.root / ".agentctl/proposals").exists())
        self.config["workflows"]["default"]["max_tool_calls"] = 3
        write_json(self.definitions, self.config)
        self.assertIn("max_tool_calls", self.execute([READ, EDIT], 2))
        self.assertFalse(self.runs)
        self.model.assert_not_called()

    def test_retry_only_failed_step_then_verify_combined_candidate_and_apply(self):
        self.fail_first = True
        self.model.side_effect = [response(BAD), response(fixture.EDITS)]
        report = self.execute([READ, EDIT])
        self.assertEqual(report["retries"], 1)
        info, = execution_plan.recent(self.root)
        self.assertIn("zero passing tests", info["steps"][0]["attempts"][0][0]["gaps"][0])
        self.assertEqual([len(s["history"]) for s in report["steps"]], [2, 1])
        self.assertIn("last candidate failed", str(self.model.call_args))
        self.assertEqual(len(self.candidates), 4)
        self.assertEqual(self.apply(report)["status"], "applied")
        self.assertEqual(len(self.candidates), 5)
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.target.read_text(), fixture.AFTER)

    def test_failure_keeps_independent_success_and_holds_dependents(self):
        self.fail_first = True
        report = self.execute([EDIT, READ, dict(READ, id="other", needs=[])], 1)
        by_id = {s["id"]: s for s in report["steps"]}
        self.assertEqual(by_id["other"]["status"], "blocked")
        self.assertEqual(by_id["fix"]["status"], "passed")
        self.assertNotIn("approval_sha256", report)

    def test_repeated_candidate_stops_before_second_container(self):
        self.passes = 0
        report = self.execute([dict(EDIT, attempts=3), READ], 1)
        self.assertIn("Repeated", report["reason"])
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(len(self.candidates), 1)
        self.assertEqual(report["steps"][1]["status"], "waiting")

    def test_attempt_limit_and_no_automatic_apply(self):
        self.passes = 0
        report = self.execute([dict(EDIT, attempts=1), READ], 1)
        self.assertIn("Attempt limit", report["reason"])
        self.assertEqual(report["steps"][1]["history"], [])
        self.model.assert_called_once()

    def test_automatic_plan_and_dashboard_exclude_edit_data_and_refuse_damaged_receipts(self):
        rc, out, err = self.cli(*fixture.REQUEST, "--plan", "auto")
        self.assertEqual(rc, 0, err)
        report = json.loads(out)
        view, = execution_plan.recent(self.root)
        self.assertEqual(view["status"], "proposed")
        self.assertNotIn("number + 1", json.dumps(view))
        attempt = report["steps"][0]["history"][0]
        call = attempt["checks"][0]["call_id"]
        self.assertEqual(view["steps"][0]["attempts"][0][0]["id"], call)
        folder = self.root / ".agentctl/proposals" / report["id"]
        (folder / attempt["folder"] / "loop/tools" / call / "result.json").write_text("{}")
        self.assertIn("receipt", self.apply(report, 2))
        self.assertEqual(self.target.read_bytes(), fixture.BEFORE.encode())
        (folder / "progress.json").write_text("[]")
        self.assertEqual(execution_plan.recent(self.root), [])

    def test_two_independent_readers_overlap_and_only_run_once(self):
        original = execution_plan.proposals.Plan.check
        entered = []
        both = asyncio.Event()

        async def check(plan, runtime, changed, conditions=None):
            if not changed:
                entered.append(runtime.folder)
                if len(entered) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 5)
            return await original(plan, runtime, changed, conditions)

        first = dict(READ, needs=[])
        second = dict(first, id="also")
        with patch.object(execution_plan.proposals.Plan, "check", check):
            report = self.execute([dict(EDIT, needs=["inspect", "also"]), first, second])
        self.assertEqual(report["status"], "proposed")
        self.assertEqual(len(set(entered)), 2)
        self.model.assert_called_once()

    def test_multiple_edits_accumulate_and_preserve_prior_work(self):
        second = "src/label.py"
        (self.root / second).write_bytes(b"label = 'before'\n")
        self.config["tools"]["verify"]["sandbox"]["files"].append(second)
        write_json(self.definitions, self.config)
        self.approve_commands()
        self.model.side_effect = [response(fixture.EDITS),
                                  response([dict(path=second, find="before", replace="after")])]
        report = self.execute([EDIT, dict(EDIT, id="label", needs=["fix"], write=[second])],
                              0, "--write", second)
        self.assertEqual(len(self.candidates), 3)
        self.assertEqual(self.candidates[1][fixture.SOURCE], fixture.AFTER)
        self.assertEqual(self.candidates[0][second], "label = 'before'\n")
        self.assertEqual((self.root / second).read_bytes(), b"label = 'before'\n")
        self.assertEqual(self.apply(report)["status"], "applied")
        self.assertEqual((self.root / second).read_bytes(), b"label = 'after'\n")

    def test_final_check_failure_withholds_digest(self):
        self.passes = 1
        original = execution_plan.proposals.finish
        def fail(*args, **kw):
            self.passes = 0
            return original(*args, **kw)
        with patch.object(execution_plan.proposals, "finish", fail):
            report = self.execute([EDIT], 1)
        self.assertEqual(report["status"], "checks_failed")
        self.assertNotIn("approval_sha256", report)


@unittest.skipUnless(fixture.IMAGE, "Needs the trusted Docker image")
class LivePlan(fixture.ProposalWorkspace):
    def test_real_check_failure_then_corrected_proposal_and_apply(self):
        self.model.side_effect = [response(BAD), response(fixture.EDITS)]
        rc, out, err = self.cli(*fixture.REQUEST, "--plan", "auto")
        self.assertEqual(rc, 0, err + out)
        report = json.loads(out)
        self.assertEqual(report["retries"], 1)
        self.assertEqual(self.target.read_bytes(), fixture.BEFORE.encode())
        checks = [attempt["checks"][0] for attempt in report["steps"][0]["history"]]
        self.assertEqual([c["exit_code"] for c in checks], [1, 0])
        self.assertEqual(self.apply(report)["status"], "applied")
        self.assertEqual(self.target.read_text(), fixture.AFTER)
