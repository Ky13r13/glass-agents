import sys
import unittest
from unittest.mock import patch

from agentctl.agent_config import initialize_agents, starter_config
from agentctl.common import Store
from agentctl.delegation import InvalidPeerTask
from test_agents import BRIEF, RuntimeWorkspace, fake_sdk


class PlanLimits(unittest.TestCase):
    def test_cancellation_releases_stalled_inline_request(self):
        import asyncio
        from pathlib import Path
        import threading
        from unittest.mock import Mock
        from agentctl.codex_plan import codex_plan
        from agentctl.common import UserError

        runtime = Mock(root=Path.cwd(), loop_folder=Path.cwd(), cfg={"codex_bin": "codex"},
                       stop=threading.Event(), state={"usage": {}})
        runtime.agent_spec.return_value = {}
        terminated = threading.Event()
        released = []

        def write(data):
            if b"turn/start" in data:
                # The server stopped reading. Only process teardown unblocks stdin.
                runtime.stop.set()
                released.append(terminated.wait(5))

        def incoming(proc, check):
            yield {"id": 1}
            yield {"id": 2, "result": {"thread": {"id": "t"}, "sandbox": {"type": "readOnly"},
                                       "model": "fixture"}}
            self.assertTrue(runtime.stop.wait(5))
            check()

        with patch("agentctl.codex_plan.write_text"), patch("agentctl.codex_plan.managed_process") as process, \
                patch("agentctl.codex_plan.messages", incoming):
            proc = Mock()
            proc.stdin.write.side_effect = write
            process.return_value.__enter__.return_value = (proc, lambda grace: terminated.set())
            with self.assertRaisesRegex(UserError, "planning cancelled"):
                asyncio.run(codex_plan(runtime, "lead", "x" * 120000, "fixture"))
        self.assertEqual(released, [True])

    def test_long_plan_and_concise_error(self):
        from agentctl.agent_config import validate_value
        from agentctl.common import UserError
        from agentctl.plan_repair import PLAN_SCHEMA

        plan = "Inspect public references.\n" * 150
        validate_value({"plan": plan}, PLAN_SCHEMA)
        validate_value({"plan": "x" * 12000}, PLAN_SCHEMA)
        with self.assertRaisesRegex(UserError, "12001.*12000") as error:
            validate_value({"plan": "x" * 12001}, PLAN_SCHEMA)
        self.assertLess(len(str(error.exception)), 200)

    def test_long_plan_step_repair(self):
        import asyncio
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from agentctl.plan_repair import PlanBlocked, repair_step

        blocker = {"step": 1, "evidence": [{}], "assumption": "missing reference"}
        with tempfile.TemporaryDirectory() as folder, patch("agentctl.plan_repair.check_blocker"), \
                patch("agentctl.plan_repair.request_plan", return_value="Check public data."):
            rt = Mock(loop_folder=Path(folder), workflow={"planner": "lead"})
            rt.agent_spec.return_value = {"write_scope": ["**"]}
            rt.state = {"plan": "Check data.\n" + "a" * 4000, "active_blocker": blocker}
            asyncio.run(repair_step(rt, blocker))
            self.assertEqual(rt.state["plan"], "Check public data.\n" + "a" * 4000)
            original = "a\n" + "b" * 11998
            rt.state = {"plan": original, "active_blocker": blocker}
            with self.assertRaisesRegex(PlanBlocked, "12000"):
                asyncio.run(repair_step(rt, blocker))
            self.assertEqual(rt.state["plan"], original)


class PlanningTests(RuntimeWorkspace):
    def test_cli_prompts_only_for_missing_requirements_and_freezes_answers(self):
        initialize_agents(self.root)
        with patch("sys.stdin.isatty", return_value=True), patch(
                "builtins.input", side_effect=[BRIEF["boundary"], BRIEF["acceptance"]]) as ask:
            rc, _, err = self.cli("agents", "run", "Inspect exports", "--prepare-only",
                                  "--deliverable", BRIEF["deliverable"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(Store(self.root).get()["requirements"], BRIEF)

    def test_missing_acceptance_blocks_even_prerequisite_calls(self):
        rt = self.make_runtime()
        rt.workflow.update(planner="worker", prerequisites=["advisor"])
        rt.requirements = dict(BRIEF, acceptance=" ")
        state = self.run_async(rt.run())
        self.assertEqual(state["agent_calls"], 0)
        self.assertIn("observable result", state["error"])

    def test_planner_question_stops_build(self):
        async def ask(*args):
            return {"plan": "CLARIFY: Which export format should the report cover?"}

        rt = self.make_runtime(driver=ask)
        rt.workflow["planner"] = "advisor"
        rt.requirements = BRIEF
        state = self.run_async(rt.run())
        self.assertEqual(state["agent_calls"], 1)
        self.assertIn("Which export format", state["error"])
        self.assertFalse((rt.loop_folder / "plan.md").exists())

    def test_claude_plan_then_build_reuses_plan_after_review(self):
        rt = self.make_runtime(driver=None)
        rt.requirements = BRIEF
        rt.workflow["planner"] = "worker"
        module = fake_sdk()
        calls = []
        plan = "Update the CSV exporter and run its quoting check."

        async def respond(client):
            self.assertTrue(client.prompt.startswith("INPUT:"))
            self.assertIn("\nOUTPUT:", client.prompt)
            self.assertIn(BRIEF["acceptance"], client.prompt)
            options = client.options
            phase = getattr(options, "permission_mode", None)
            calls.append(phase)
            if phase == "plan":
                names = [tool.name for tool in options.mcp_servers["agentctl"]["tools"]]
                self.assertFalse({"write_file", "call_agent"}.intersection(names))
                result = {"plan": plan}
            else:
                self.assertIn(plan, client.prompt)
                if "decision" in options.output_format["schema"]["properties"]:
                    result = {"decision": "accept" if len(calls) == 5 else "revise", "feedback": "Check quoting."}
                else:
                    self.assertIn("write_file", [t.name for t in options.mcp_servers["agentctl"]["tools"]])
                    result = {"summary": "Changed CSV quoting.", "artifacts": [], "claims": []}
            yield module.ResultMessage(structured_output=result)

        module.ClaudeSDKClient.receive_response = respond
        with patch.dict(sys.modules, {"claude_agent_sdk": module}):
            state = self.run_async(rt.run())
        self.assertEqual((state["status"], calls), ("accepted", ["plan", None, None, None, None]))
        self.assertEqual((rt.loop_folder / "plan.md").read_text(), plan)

    def test_planned_delegation_requires_a_deliverable_before_dispatch(self):
        async def report(*args):
            return {"summary": "Located function", "artifacts": [], "claims": []}
        rt = self.make_runtime(driver=report)
        rt.requirements = BRIEF
        rt.workflow["planner"] = "advisor"
        for brief in ("Inspect CSV", "INPUT: Inspect CSV\nOUTPUT:  "):
            with self.assertRaisesRegex(InvalidPeerTask, "expected result"):
                self.run_async(rt.call_agent("advisor", brief, stack=("worker",)))
        with self.assertRaisesRegex(InvalidPeerTask, "completion condition"):
            self.run_async(rt.call_agent("advisor", "INPUT: Inspect CSV\nOUTPUT: Cite the function.", stack=("worker",)))
        self.assertEqual(rt.state["agent_calls"], 0)
        brief = "INPUT: Inspect CSV\nOUTPUT: Cite the quoting function.\nACCEPTANCE: Identify its path and symbol."
        self.run_async(rt.call_agent("advisor", brief, stack=("worker",)))
        self.assertEqual(next(iter(rt.state["agent_activity"].values()))["task"], brief)

    def test_invalid_plan_stops_before_worker(self):
        async def blank(*args):
            return {"plan": "  "}

        rt = self.make_runtime(driver=blank)
        rt.requirements = BRIEF
        rt.workflow["planner"] = "advisor"
        state = self.run_async(rt.run())
        self.assertEqual((state["status"], state["agent_calls"]), ("failed", 1))
        self.assertFalse((rt.loop_folder / "plan.md").exists())

    def test_codex_native_plan_protocol(self):
        config = starter_config()
        config["agents"]["advisor"]["backend"] = "codex"
        config["workflows"]["default"]["planner"] = "advisor"
        rt = self.make_runtime(config=config, driver=None)
        rt.requirements = BRIEF
        self.fake.write_text("""#!/usr/bin/env python3
import json, sys
def receive():
    return json.loads(input())
def send(**fields):
    print(json.dumps(fields), flush=True)
assert sys.argv[1] == "app-server"
assert receive()["params"]["capabilities"]["experimentalApi"]
send(id=1, result={})
assert receive()["method"] == "initialized"
req = receive()
assert req["method"] == "thread/start" and req["params"]["sandbox"] == "read-only"
send(id=2, result={"thread":{"id":"fixture"}, "model":"configured", "sandbox":{"type":"readOnly"}})
req = receive()
assert req["method"] == "turn/start"
assert req["params"]["collaborationMode"]["mode"] == "plan"
assert req["params"]["input"][0]["text"].startswith("INPUT:")
assert "Inspection report" in req["params"]["input"][0]["text"]
assert "Project source only" in req["params"]["input"][0]["text"]
assert "Planning role:" in req["params"]["input"][0]["text"]
assert "plan-request-" not in req["params"]["input"][0]["text"]
assert "<proposed_plan>" in req["params"]["input"][0]["text"]
send(id=3, result={"turn":{"id":"turn"}})
send(method="item/completed", params={"threadId":"fixture", "turnId":"turn",
     "item":{"type":"plan", "text":"Check CSV quoting."}})
send(method="turn/completed", params={"threadId":"fixture", "turn":{"id":"turn","status":"completed"}})
""")
        with patch("agentctl.codex_plan.provider_argv", return_value=[sys.executable, str(self.fake)]):
            self.run_async(rt.prepare_build())
        self.assertEqual(rt.state["plan"], "Check CSV quoting.")

    def test_codex_turn_diagnostics_and_retry_limit(self):
        from unittest.mock import Mock
        from agentctl.codex_plan import codex_plan
        from agentctl.common import UserError

        for status, items, expected in [
            ("completed", ["agentMessage", "plan"], None),
            ("completed", ["agentMessage", "agentMessage"], "two turns"),
            ("failed", ["agentMessage"], "provider failure"),
            ("interrupted", ["agentMessage"], "interrupted"),
        ]:
            with self.subTest(status=status, items=items):
                rt = self.make_runtime()
                events = [{"id": 1}, {"id": 2, "result": {"thread": {"id": "t"},
                           "sandbox": {"type": "readOnly"}, "model": "fixture"}}]
                for i, kind in enumerate(items, 3):
                    turn = {"id": str(i), "status": status}
                    if status == "failed":
                        turn["error"] = {"message": "provider failure"}
                    events.extend([
                        {"id": i, "result": {"turn": turn}},
                        {"method": "item/completed", "params": {"threadId": "t", "turnId": str(i),
                         "item": {"type": kind, "text": "Check quoting."}}},
                        {"method": "turn/completed", "params": {"threadId": "t", "turn": turn}},
                    ])
                proc = Mock()
                with patch("agentctl.codex_plan.managed_process") as process, patch(
                        "agentctl.codex_plan.messages", return_value=(e for e in events)), patch.object(
                        rt, "report_model"), patch.object(rt, "emit") as emit:
                    process.return_value.__enter__.return_value = (proc, Mock())
                    call = codex_plan(rt, "advisor", "Plan", "fixture")
                    if expected:
                        with self.assertRaisesRegex(UserError, expected):
                            self.run_async(call)
                    else:
                        self.assertEqual(self.run_async(call), {"plan": "Check quoting."})
                    self.assertEqual(proc.stdin.write.call_count, 3 + len(items))
                    self.assertEqual([c.kwargs["item_types"] for c in emit.call_args_list],
                                     [[kind] for kind in items])
