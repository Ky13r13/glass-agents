"""Offline provider fixtures exercising Glass handoffs and their boundaries."""
import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import patch

from agentctl.agent_config import ask_config, prepare_feedback, starter_config, validate_config
from agentctl.agent_runtime import AgentRuntime, BudgetReached, read_mail
from agentctl.common import UserError, new_id, write_json
from agentctl.runner import execute_run
from test_agents import RuntimeWorkspace, fake_sdk
from test_workflows import LocalWorkspace


CLI_FIXTURE = r'''#!/usr/bin/env python3
import json
from pathlib import Path
import sys

def argument(flag):
    return sys.argv[sys.argv.index(flag) + 1]

if "--help" in sys.argv:
    print("--standalone")
    sys.exit(0)
codex = "--output-schema" in sys.argv
packet = sys.stdin.read() if codex else Path(argument("--file")).read_text()
contract = packet.split("## Managed role and response contract\n", 1)[1]
assert "Read the full role and response contract in " not in contract
if codex:
    assert argument("--sandbox") == "read-only"
    schema = json.loads(Path(argument("--output-schema")).read_text())
    if "Your name: reviewer\n" in contract:
        if "Turn 1." in contract:
            response = {"turn": {"read_skill": {"name": "python-patterns"}}}
        else:
            assert "Python Development Patterns" in contract
            response = {"turn": {"final": {"decision": "accept", "feedback": "Checked the received evidence."}}}
    elif "Turn 1." in contract:
        assert "Assigned by: worker\n" in contract and "Which text should I use?" in contract
        assert packet.splitlines()[0] == "INPUT: Which text should I use?"
        assert "turn" in schema["properties"]
        response = {"turn": {"send_message": {"agent": "worker", "message": "Use lowercase."}}}
    else:
        assert '"queued"' in contract
        response = {"turn": {"final": {"summary": "Write cobalt.", "artifacts": []}}}
    Path(argument("--output-last-message")).write_text(json.dumps(response))
    print(json.dumps({"type": "turn.completed", "model": "gpt-fixture", "usage": {"output_tokens": 2}}))
else:
    print(json.dumps({"type": "step_start"}))
    print(json.dumps({"type": "text", "part": {"text": "Inspecting the role contract."}}))
    print(json.dumps({"type": "step_finish", "part": {"reason": "tool-calls"}}))
    print(json.dumps({"type": "step_start"}))
    if "Turn 1." in contract:
        response = {"turn": {"call_agent": {"agent": "advisor", "task": "Which text should I use?",
                                            "decision": {"choice": "delegate", "route": "auto",
                                                         "reason": "The advisor can choose the wording."}}}}
    else:
        assert "Write cobalt." in contract and "Use lowercase." in contract
        Path("note.txt").write_text("cobalt\n")
        response = {"turn": {"final": {"summary": "Wrote the requested note.", "artifacts": ["note.txt"]}}}
    print(json.dumps({"type": "text", "part": {"text": json.dumps(response)}}))
    print(json.dumps({"type": "step_finish", "part": {"reason": "stop", "tokens": {"output": 3}, "cost": 0.01}}))
'''


class NativePeers(RuntimeWorkspace):
    """The one-operation-per-turn protocol: used for Ollama, tool_transport "turns", and when mcp is not installed."""

    def setUp(self):
        super().setUp()
        bridge = patch("agentctl.tool_broker.bridge_available", return_value=False)
        bridge.start()
        self.addCleanup(bridge.stop)

    def test_large_inline_contract_reaches_writer_and_reviewer(self):
        fixture = self.base / "peer.py"
        fixture.write_text(r'''
import json, sys
from pathlib import Path
packet = sys.stdin.buffer.read().decode("utf-8")
assert "Read the full role and response contract in " not in packet
assert "## Managed role and response contract" in packet
assert "end of role" in packet
scope = sys.argv[sys.argv.index("--sandbox") + 1]
if "Your name: worker" in packet:
    assert scope == "workspace-write"
    Path("demo.txt").write_text("built")
    answer = {"summary": "Created demo.", "artifacts": ["demo.txt"]}
else:
    assert scope == "read-only" and "Your name: reviewer" in packet
    assert "Created demo." in packet and Path("demo.txt").read_text() == "built"
    answer = {"decision": "accept", "feedback": "Saw demo.txt"}
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(answer))
print(json.dumps({"type": "turn.completed", "usage": {"output_tokens": 5}}))
''', encoding="utf-8")
        config = starter_config()
        for role in config["agents"].values():
            role.update(backend="codex", skills=[], peers=[], instructions="Review. " * 1400 + "end of role")
        cfg = dict(self.cfg, _demo_script=str(fixture), codex_bin=sys.executable)
        folder = self.root / ".agentctl" / "runs" / new_id()
        folder.mkdir(parents=True)
        rt = AgentRuntime(self.root, cfg, folder, validate_config(config), "default", "Build. " * 1250)
        rt.context = "Context " * 850
        state = self.run_async(rt.run())
        self.assertEqual(state["status"], "accepted", state["error"])
        self.assertEqual((self.root / "demo.txt").read_text(), "built")
        self.assertFalse(list(rt.loop_folder.glob("peer-task-*")))

    def test_repeated_contract_access_failure_stops_revisions(self):
        async def driver(rt, actor, prompt, stack, reviewer):
            if reviewer:
                return {"decision": "revise", "feedback": "Access denied to the peer-task file."}
            return {"summary": "Could not read role.", "artifacts": []}
        rt = self.make_runtime(driver=driver)
        rt.workflow["max_iterations"] = 5
        state = self.run_async(rt.run())
        self.assertEqual((state["status"], state["iteration"]), ("blocked", 2))
        self.assertIn("inaccessible Glass instructions", state["error"])

    def test_auto_writer_exits_before_peer_and_controller_reviews(self):
        fixture = self.base / "sequential.py"
        fixture.write_text(r'''
import json, sys
from pathlib import Path
packet = sys.stdin.buffer.read().decode("utf-8")
scope = sys.argv[sys.argv.index("--sandbox") + 1]
if "Your name: worker" in packet:
    assert scope == "workspace-write"
    assert "Glass automatically invokes independent reviewer reviewer" in packet
    assert "mcp_servers.glass" not in str(sys.argv)
    if "Turn 1." in packet:
        Path("draft.txt").write_text("initial")
        answer = {"turn": {"call_agent": {"agent": "advisor", "task": "Inspect draft.txt"}}}
    else:
        assert "Verified draft" in packet
        Path("draft.txt").write_text("finished")
        answer = {"turn": {"final": {"summary": "Ready for review", "artifacts": ["draft.txt"]}}}
elif "Your name: advisor" in packet:
    assert scope == "read-only" and Path("draft.txt").read_text() == "initial"
    answer = {"summary": "Verified draft", "artifacts": []}
else:
    assert scope == "read-only" and "Your name: reviewer" in packet
    assert Path("draft.txt").read_text() == "finished"
    answer = {"decision": "accept", "feedback": "Inspected result"}
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(answer))
print(json.dumps({"type": "turn.completed", "usage": {"output_tokens": 5}}))
''', encoding="utf-8")
        config = starter_config()
        for role in config["agents"].values():
            role.update(backend="codex", skills=[])
        rt = self.make_runtime(config=config, driver=None)
        rt.cfg.update(_demo_script=str(fixture), codex_bin=sys.executable)
        with patch("agentctl.tool_broker.bridge_available", return_value=True):
            state = self.run_async(rt.run())
        self.assertEqual(state["status"], "accepted", state["error"])
        self.assertFalse(state["integrity_failure"])
        self.assertEqual(state["agent_calls"], 3)

    def test_two_clis_exchange_mail_delegate_and_use_the_result_before_checked_review(self):
        self.fake.write_text(CLI_FIXTURE)
        self.cfg["opencode_bin"] = str(self.fake)
        config = starter_config()
        # This run's controller is a subprocess, so select the turn protocol through configuration.
        config["agents"]["worker"].update(backend="opencode", write_scope=["note.txt"], tool_transport="turns")
        config["agents"]["advisor"].update(backend="codex", peers=["worker"], tool_transport="turns")
        config["agents"]["reviewer"].update(backend="codex", skills=["python-patterns"], tool_transport="turns")
        check = "from pathlib import Path; assert Path('note.txt').read_text() == 'cobalt\\n'"
        config["tools"]["note"] = {"argv": [sys.executable, "-c", check]}
        config["workflows"]["default"]["required_checks"] = ["note"]
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        record = prepare_feedback(self.root, self.cfg, "Write the advisor's text in note.txt")
        record = execute_run(self.root, self.cfg, record, quiet=True)
        folder = Path(record["folder"])
        state = json.loads((folder / "loop/state.json").read_text())
        self.assertEqual(record["loop_outcome"], "accepted", state["error"])
        self.assertEqual(record["checks"][0]["exit_code"], 0)
        self.assertEqual(record["usage"]["output_tokens"], 14)
        self.assertEqual({call["reported_model"] for call in record["agent_activity"].values()
                          if call["backend"] == "codex"}, {"gpt-fixture"})
        self.assertAlmostEqual(record["reported_cost_usd"], .02)
        self.assertEqual(state["agent_calls"], 3)
        self.assertEqual(state["tool_calls"], 4)
        self.assertEqual(read_mail(folder, "worker")[0]["from"], "advisor")
        events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
        links = [(e["actor"], e["turn"]) for e in events if e["type"] == "agentctl.peer.link"]
        self.assertEqual(links, [("worker", 1), ("advisor", 1), ("advisor", 2), ("worker", 2), ("reviewer", 1), ("reviewer", 2)])
        self.assertTrue(any(e.get("actor") == "advisor" and e.get("parent") == "worker" for e in events))

    def test_delegated_command_only_role_can_run_its_assigned_tool(self):
        config = starter_config()
        config["tools"] = {name: {"argv": [sys.executable, "-c", "print('fixture evidence')"]}
                           for name in ("check", "other")}
        config["agents"]["advisor"].update(backend="codex", skills=[], project_tools=["check"])
        runtime = self.make_runtime(driver=None, config=config)
        async def turn(rt, actor, goal, contract, schema, number, call_id):
            self.assertEqual(actor, "advisor")
            self.assertEqual(goal, "Check it")
            self.assertIn("project_check", json.dumps(schema))
            self.assertNotIn("project_other", json.dumps(schema))
            if number == 1:
                action = {"project_check": {"input_json": "{}"}}
            else:
                self.assertIn("fixture evidence", contract)
                action = {"final": {"summary": "Checked", "artifacts": []}}
            path = self.base / "response.json"
            write_json(path, {"turn": action})
            return path
        with patch("agentctl.native_peer.run_turn", side_effect=turn):
            result = asyncio.run(runtime.tool("worker", "call_agent", {"agent": "advisor", "task": "Check it"}, ("worker",)))
        self.assertIn("Checked", str(result))
        evidence, = runtime.state["tool_results"].values()
        self.assertEqual((evidence["actor"], evidence["tool"], evidence["exit_code"]), ("advisor", "check", 0))

    def test_default_native_turns_continue_past_twelve(self):
        config = starter_config()
        config["agents"]["worker"].update(backend="codex", tool_transport="turns")
        rt = self.make_runtime(driver=None, config=config)
        answer = self.base / "answer.json"

        async def turn(runtime, actor, goal, contract, schema, number, call_id):
            action = ({"final": {"summary": "Finished", "artifacts": []}} if number == 14
                      else {"list_agents": {}})
            write_json(answer, {"turn": action})
            return answer

        with patch("agentctl.native_peer.run_turn", side_effect=turn) as run:
            result = asyncio.run(rt.call_agent("worker", "Inspect"))
        self.assertEqual(run.call_count, 14)
        self.assertEqual(result["summary"], "Finished")

    def test_invalid_actions_and_exhausted_turns_have_no_peer_side_effects(self):
        config = starter_config()
        config["agents"]["advisor"].update(backend="codex", peers=["worker"])
        forbidden = {"turn": {"send_message": {"agent": "reviewer", "message": "Hello"}}}
        wider = {"turn": {"call_agent": {"agent": "worker", "task": "Write a file"}}}
        allowed = {"turn": {"send_message": {"agent": "worker", "message": "Hello"}}}
        for raw, limit, error in [("plain text", 2, UserError), (json.dumps(forbidden), 2, UserError),
                                  (json.dumps(wider), 2, UserError), (json.dumps(allowed), 1, BudgetReached)]:
            with self.subTest(raw=raw):
                runtime = self.make_runtime(driver=None, config=config)
                runtime.workflow["max_turns_per_agent"] = limit
                answer = self.base / "answer.json"
                answer.write_text(raw)
                with patch("agentctl.native_peer.run_turn", return_value=answer), self.assertRaises(error):
                    asyncio.run(runtime.call_agent("advisor", "Report back"))
                self.assertEqual(read_mail(runtime.folder), [])
                self.assertEqual(runtime.state["agent_calls"], 1)

    def test_narrowing_caller_never_expands_peer_write_scope(self):
        config = starter_config()
        config["agents"]["advisor"]["write_scope"] = ["src/one.py"]
        narrowed = ask_config(config, "worker", folder="src")
        self.assertEqual(narrowed["agents"]["advisor"]["write_scope"], ["src/one.py"])
        config["agents"]["worker"]["write_scope"] = ["src/?.py"]
        with self.assertRaises(UserError):
            ask_config(config, "worker", scopes=["src/*.py"])
        config["agents"]["worker"]["write_scope"] = ["src/*.py"]
        narrowed = ask_config(config, "worker", scopes=["src/export*.py"])
        self.assertEqual(narrowed["agents"]["worker"]["write_scope"], ["src/export*.py"])


    def test_turn_protocol_returns_oversized_assignment_to_the_lead(self):
        from agentctl.delegation import PEER_TASK_LIMIT

        config = starter_config()
        config["agents"]["worker"].update(backend="codex", skills=[])
        rt = self.make_runtime(driver=None, config=config)
        answer = self.base / "answer.json"

        async def turn(runtime, actor, goal, contract, schema, number, call_id):
            self.assertEqual(actor, "worker")
            if number == 1:
                action = {"call_agent": {"agent": "advisor", "task": "x" * (PEER_TASK_LIMIT + 1)}}
            else:
                self.assertEqual(number, 2)
                self.assertIn("call_agent rejected", contract)
                self.assertIn("send one focused slice", contract)
                action = {"final": {"summary": "Kept the work.", "artifacts": []}}
            write_json(answer, {"turn": action})
            return answer

        with patch("agentctl.native_peer.run_turn", side_effect=turn):
            result = asyncio.run(rt.call_agent("worker", "Inspect the export"))
        self.assertEqual(result["summary"], "Kept the work.")
        self.assertEqual(rt.state["agent_calls"], 1)


class LocalPeer(LocalWorkspace):
    def chat_answer(self, body):
        if len(self.requests) == 1:
            return json.dumps({"turn": {"read_skill": {"name": "python-patterns"}}})
        if len(self.requests) == 2:
            return json.dumps({"turn": {"call_agent": {"agent": "advisor", "task": "Check the CSV interface."}}})
        return json.dumps({"turn": {"final": {"summary": "Received review.", "artifacts": []}}})

    def test_local_agent_calls_sdk_and_receives_both_its_result_and_message(self):
        self.cfg["local_context_budget"] = 3000
        config = starter_config()
        config["agents"]["worker"].update(backend="local", write_scope=[], skills=["python-patterns"])
        config["agents"]["advisor"]["peers"] = ["worker"]
        config["agents"]["advisor"]["skills"] = ["python-patterns"]
        folder = self.root / ".agentctl/runs" / new_id()
        runtime = AgentRuntime(self.root, self.cfg, folder, validate_config(config), "default", "Inspect CSV")

        async def advise(client):
            self.assertIn("Assigned by: worker", client.prompt)
            tools = {tool.name: tool for tool in client.options.mcp_servers["agentctl"]["tools"]}
            skill = await tools["read_skill"].handler({"name": "python-patterns"})
            self.assertIn("Python Development Patterns", skill["content"][0]["text"])
            receipt = await tools["send_message"].handler({"agent": "worker", "message": "Quote fields."})
            self.assertNotIn("is_error", receipt)

        with patch.dict(sys.modules, {"claude_agent_sdk": fake_sdk(advise)}):
            result = asyncio.run(runtime.call_agent("worker", "Get advice on CSV"))
        self.assertEqual(result["summary"], "Received review.")
        self.assertEqual(len(self.requests), 3)
        for request in self.requests:
            self.assertIn("turn", request["format"]["properties"])
            self.assertNotIn("tools", request)
        prompt = self.requests[-1]["messages"][-1]["content"]
        self.assertIn("Return only JSON matching the supplied output schema.", prompt)
        self.assertNotIn('"anyOf"', prompt)
        self.assertIn("Python Development Patterns", prompt)
        self.assertIn("SDK result", prompt)
        self.assertIn("Quote fields.", prompt)
        self.assertIn("Your task: Get advice on CSV", prompt)
