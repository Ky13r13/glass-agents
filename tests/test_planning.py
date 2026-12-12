import sys
from unittest.mock import patch

from agentctl.agent_config import initialize_agents, starter_config
from agentctl.common import Store
from agentctl.delegation import InvalidPeerTask
from test_agents import BRIEF, RuntimeWorkspace, fake_sdk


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
send(id=3, result={"turn":{"id":"turn"}})
send(method="item/completed", params={"threadId":"fixture", "turnId":"turn",
     "item":{"type":"plan", "text":"Check CSV quoting."}})
send(method="turn/completed", params={"threadId":"fixture", "turn":{"id":"turn","status":"completed"}})
""")
        self.run_async(rt.prepare_build())
        self.assertEqual(rt.state["plan"], "Check CSV quoting.")
